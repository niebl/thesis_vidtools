from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    if __package__:
        from .Clip import Clip
    else:
        from Clip import Clip

if __package__:
    from .Serializable import *
else:
    from Serializable import *
from open_image_models import create_detector
from retinaface import RetinaFace
import cv2
from tqdm import tqdm
import warnings
import logging
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from io import StringIO

import supervision as sv #for interpolation and extrapolation of detections
from trackers import ByteTrackTracker
import numpy as np
from scipy.interpolate import PchipInterpolator
from collections import defaultdict
from functools import lru_cache
import pandas as pd
from ultralytics import YOLO
from huggingface_hub import hf_hub_download

model_path = hf_hub_download(
    repo_id="wesjos/YOLO-head-detection",
    filename="11n-head.pt",   # or v8s-head.pt, 11m-head.pt
)
head_detection_model = YOLO(model_path)


@contextmanager
def _suppress_open_image_models_output():
    root_logger = logging.getLogger()
    model_logger = logging.getLogger("open_image_models.detection.core.yolo_v9.inference")
    previous_root_level = root_logger.level
    previous_model_level = model_logger.level
    root_logger.setLevel(max(previous_root_level, logging.WARNING))
    model_logger.setLevel(max(previous_model_level, logging.WARNING))
    try:
        with warnings.catch_warnings(), redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            warnings.simplefilter("ignore")
            yield
    finally:
        root_logger.setLevel(previous_root_level)
        model_logger.setLevel(previous_model_level)


class ClipDetections(SerializableCollection):
    items_attribute = "detection_frames"

    def __init__(self, parent: Clip = None, detection_frames=None, oid=None, done=False):
        super().__init__(parent=parent, oid=oid, items_attribute=self.items_attribute)
        self.detection_frames = detection_frames or {}
        self.done = done

    def __tostr__(self):
        return json.dumps({
            "detection_frames": self.detection_frames
        })
    
    @classmethod
    def from_dict(cls, data):
        detection_frames_data = data.get("detection_frames", {})
        oid = data.get("oid")
        detection_frames = {}
        for frame_number, frame_data in detection_frames_data.items():
            frame_number = int(frame_number)
            detection_frame = DetectionFrame.from_dict(frame_data)
            detection_frames[frame_number] = detection_frame
        clip_detections = cls(parent=None, detection_frames=detection_frames, oid=oid, done=data.get("done", False))
        for detection_frame in clip_detections.detection_frames.values():
            detection_frame.parent = clip_detections
        return clip_detections

    def to_dict(self):
        data = self._to_dict(
            exclude_keys=["parent", "peers", "workdir", "verbose", "detection_frames"]
        )
        data["detection_frames"] = {
            frame_number: detection_frame.to_dict() for frame_number, detection_frame in self.detection_frames.items()
        }
        data["done"] = self.done
        return data

    def run_detections(self, frames=None, verbose=False, force=False):
        if self.done:
            return self.detection_frames
        if force:
            self.detection_frames = {}
            self.done = False
        frames = frames or self.parent.clip_to_frames()
        frame_detections = []
        self.run_licenseplate_detections(frames=frames, verbose=verbose)
        self.run_face_detections(frames=frames, verbose=verbose)
        self.done = True
        return self.detection_frames

    def run_licenseplate_detections(self, frames=None, verbose=False):
        with _suppress_open_image_models_output():
            #detector = create_detector("yolo-v9-t-640-license-plate-end2end", conf_thresh=0.075)
            detector = create_detector("yolo-v9-s-608-license-plate-end2end", conf_thresh=0.075)
        frames = frames or self.parent.clip_to_frames()
        frame_detections = []

        for i, frame in enumerate(
                tqdm(frames, desc=f"Running license plate detections on clip {self.parent.oid}", 
                    position=0, leave=False, disable=not verbose)
            ):
            detectionFrame = self.detection_frames.get(i, DetectionFrame(i, parent=self))
            if detectionFrame.frame_number not in self.detection_frames:
                self.detection_frames[detectionFrame.frame_number] = detectionFrame
            with _suppress_open_image_models_output():
                detections = detector.predict(frame)
            frame_detections.append(detections)
            for detected in detections:
                b = detected.bounding_box
                label = "license_plate"
                confidence = detected.confidence
                detection = Detection(
                    b.x1, b.y1, b.x2, b.y2, 
                    label, 
                    confidence, 
                    parent=detectionFrame
                )
                frame_detections.append(detection)
                detectionFrame.detections.append(detection)
        return frame_detections

    def run_face_detections(self, frames=None, verbose=False):
        """Detect head regions and store them as privacy detections."""
        frames = frames if frames is not None else self.parent.clip_to_frames()
        frame_detections = []

        for i, image in enumerate(
            tqdm(
                frames,
                desc=f"Running head detections on clip {self.parent.oid}",
                position=0,
                leave=False,
                disable=not verbose,
            )
        ):
            detection_frame = self.detection_frames.get(i)
            if detection_frame is None:
                detection_frame = DetectionFrame(i, parent=self)
                self.detection_frames[i] = detection_frame

            # Ultralytics returns one Results object per input image; each box
            # gives pixel coordinates and a confidence score for a detected head.
            results = head_detection_model.predict(image, conf=0.3, verbose=False)
            for result in results:
                boxes = result.boxes
                if boxes is None or len(boxes) == 0:
                    continue

                xyxy = boxes.xyxy.cpu().numpy()
                confidences = boxes.conf.cpu().numpy()
                for (x1, y1, x2, y2), confidence in zip(xyxy, confidences):
                    detection = Detection(
                        x1, y1, x2, y2,
                        "head",
                        confidence,
                        parent=detection_frame,
                    )
                    frame_detections.append(detection)
                    detection_frame.detections.append(detection)

            faces = RetinaFace.detect_faces(image, threshold=0.3)
            if isinstance(faces, dict):
                for face in faces.values():
                    x1, y1, x2, y2 = face["facial_area"]
                    detection = Detection(
                        x1, y1, x2, y2,
                        "face",
                        face["score"],
                        parent=detection_frame,
                    )
                    frame_detections.append(detection)
                    detection_frame.detections.append(detection)

        return frame_detections
    
    def render_detections(self, frames=None, output_dir=None, save=True):
        output_dir = output_dir or (self.parent.workdir / "annotated")
        output_dir.mkdir(parents=True, exist_ok=True)
        
        frames = frames or self.parent.clip_to_frames()
        for i, frame in enumerate(frames):
            detectionFrame = self.detection_frames.get(i, None)
            if detectionFrame is not None:
                for detection in detectionFrame.detections:
                    color = (0, 255, 0) if not detection.interpolated else (200, 255, 0)
                    x1, y1, x2, y2 = detection.bbox["x1"], detection.bbox["y1"], detection.bbox["x2"], detection.bbox["y2"]
                    label = detection.label
                    confidence = detection.confidence
                    #draw rectangle
                    cv2.rectangle(frame, (x1, y1), (x2, y2), color, 2)
                    #draw text with background
                    cv2.rectangle(frame, (x1, y1 - 20), (x1 + 100, y1), color, -1)    
                    cv2.putText(frame, 
                            f"{label} ({confidence:.2f})", 
                            (x1, y1 - 10), 
                            cv2.FONT_HERSHEY_SIMPLEX, 
                            0.5, (255, 255, 255), 2
                        )
            if save:
                frame_id = str(i).zfill(6)
                cv2.imwrite(os.path.join(output_dir, f"{frame_id}.png"), frame)
        return frames

    def pixelate_region(self, frame, x1, y1, x2, y2, blocks=12):
        x1, y1, x2, y2 = int(x1), int(y1), int(x2), int(y2)
        x1, y1 = max(0, x1), max(0, y1)
        x2, y2 = min(frame.shape[1], x2), min(frame.shape[0], y2)
        if x2 <= x1 or y2 <= y1:
            return frame
        region = frame[y1:y2, x1:x2]
        h, w = region.shape[:2]
        small = cv2.resize(region, (max(1, w // blocks), max(1, h // blocks)),
                           interpolation=cv2.INTER_LINEAR)
        pixelated = cv2.resize(small, (w, h), interpolation=cv2.INTER_NEAREST)
        frame[y1:y2, x1:x2] = pixelated
        return frame

    def render_pixelated_detections(self, frames=None, output_dir=None, save=True, blocks=12):
        output_dir = output_dir or (self.parent.workdir / "pixelated")
        output_dir.mkdir(parents=True, exist_ok=True)

        frames = frames or self.parent.clip_to_frames()
        for i, frame in enumerate(frames):
            detectionFrame = self.detection_frames.get(i, None)
            if detectionFrame is not None:
                for detection in detectionFrame.detections:
                    x1, y1, x2, y2 = detection.bbox["x1"], detection.bbox["y1"], detection.bbox["x2"], detection.bbox["y2"]
                    center_x = (x1 + x2) / 2
                    center_y = (y1 + y2) / 2
                    half_width = (x2 - x1) * 0.8
                    half_height = (y2 - y1) * 0.8
                    x1 = int(np.floor(center_x - half_width))
                    y1 = int(np.floor(center_y - half_height))
                    x2 = int(np.ceil(center_x + half_width))
                    y2 = int(np.ceil(center_y + half_height))
                    frame = self.pixelate_region(frame, x1, y1, x2, y2, blocks=blocks)
            if save:
                frame_id = str(i).zfill(6)
                cv2.imwrite(os.path.join(output_dir, f"{frame_id}.png"), frame)
        return frames


    def interpolate(self):
        labels = ["license_plate", "face", "head"]
        frames = self.parent.clip_to_frames()

        # Cache only a few adjacent-frame flow pairs to limit memory use on long clips.
        @lru_cache(maxsize=2)
        def flow_pair(frame_index):
            previous_gray = cv2.cvtColor(frames[frame_index], cv2.COLOR_BGR2GRAY)
            current_gray = cv2.cvtColor(frames[frame_index + 1], cv2.COLOR_BGR2GRAY)
            forward = cv2.calcOpticalFlowFarneback(
                previous_gray, current_gray, None,
                pyr_scale=0.5, levels=3, winsize=15, iterations=3,
                poly_n=5, poly_sigma=1.2, flags=0,
            )
            backward = cv2.calcOpticalFlowFarneback(
                current_gray, previous_gray, None,
                pyr_scale=0.5, levels=3, winsize=15, iterations=3,
                poly_n=5, poly_sigma=1.2, flags=0,
            )
            return forward, backward

        def move_box(box, flow):
            x1, y1, x2, y2 = box
            height, width = flow.shape[:2]
            box_width = max(1.0, x2 - x1)
            box_height = max(1.0, y2 - y1)

            # Use the inner part of the box so nearby background motion has less influence.
            left = max(0, int(np.floor(x1 + box_width * 0.2)))
            right = min(width, int(np.ceil(x2 - box_width * 0.2)))
            top = max(0, int(np.floor(y1 + box_height * 0.2)))
            bottom = min(height, int(np.ceil(y2 - box_height * 0.2)))
            if right <= left or bottom <= top:
                left = max(0, int(np.floor(x1)))
                right = min(width, max(left + 1, int(np.ceil(x2))))
                top = max(0, int(np.floor(y1)))
                bottom = min(height, max(top + 1, int(np.ceil(y2))))
            if right <= left or bottom <= top:
                return box

            vectors = flow[top:bottom, left:right].reshape(-1, 2)
            vectors = vectors[np.isfinite(vectors).all(axis=1)]
            if not len(vectors):
                return None
            dx, dy = np.median(vectors, axis=0)
            # Reject erratic or implausibly large motion so another estimator can take over.
            spread = np.median(np.linalg.norm(vectors - [dx, dy], axis=1))
            if (
                spread > max(3.0, 0.75 * max(box_width, box_height))
                or np.hypot(dx, dy) > max(20.0, 2.0 * max(box_width, box_height))
            ):
                return None
            return (x1 + dx, y1 + dy, x2 + dx, y2 + dy)

        def flow_fill_gap(start_frame, end_frame, start_box, end_box):
            """Blend forward and backward flow paths, anchored by observed boxes."""
            if start_frame < 0 or end_frame >= len(frames):
                return {}
            forward_boxes = {start_frame: start_box}
            box = start_box
            for frame_index in range(start_frame, end_frame):
                forward_flow, _ = flow_pair(frame_index)
                box = move_box(box, forward_flow)
                if box is None:
                    return {}
                forward_boxes[frame_index + 1] = box

            backward_boxes = {end_frame: end_box}
            box = end_box
            for frame_index in range(end_frame - 1, start_frame - 1, -1):
                _, backward_flow = flow_pair(frame_index)
                box = move_box(box, backward_flow)
                if box is None:
                    return {}
                backward_boxes[frame_index] = box

            blended = {}
            span = end_frame - start_frame
            for frame_index in range(start_frame + 1, end_frame):
                # Forward flow is strongest near the left anchor; backward near the right.
                weight = (frame_index - start_frame) / span
                blended[frame_index] = tuple(
                    (1 - weight) * forward_value + weight * backward_value
                    for forward_value, backward_value in zip(
                        forward_boxes[frame_index], backward_boxes[frame_index]
                    )
                )
            return blended

        # Remove previous interpolated
        for frame in self.detection_frames.values():
            frame.detections = [
                detection for detection in frame.detections
                if not detection.interpolated
            ]

        frame_numbers = [int(frame_number) for frame_number in self.detection_frames]
        if not frame_numbers:
            return self.detection_frames

        tracker = ByteTrackTracker(
            track_activation_threshold=0.10,   # min confidence to start a new track
            minimum_consecutive_frames=1,      # frames needed to confirm a track
            lost_track_buffer=30,              # max gap before a track is dropped
            minimum_iou_threshold=0.05,              # min IOU to match detections to existing tracks
        )

        tracked_rows = []
        # Keep each confirmed track's last known label and confidence for missed frames.
        track_classes = {}
        track_confidences = {}
        for frame_i in range(min(frame_numbers), max(frame_numbers) + 1):
            frame = self.detection_frames.get(frame_i)
            source_detections = frame.detections if frame is not None else []

            if not source_detections:
                # Advance tracker state even when this frame has no detections.
                detections = sv.Detections.empty()
            else:
                bboxes = np.array([
                    [d.bbox["x1"], d.bbox["y1"], d.bbox["x2"], d.bbox["y2"]]
                    for d in source_detections
                ])
                confidences = np.array([d.confidence for d in source_detections])
                class_ids = np.array([labels.index(d.label) for d in source_detections])
                source_oids = np.array([str(d.oid) for d in source_detections])
                detections = sv.Detections(
                    xyxy=bboxes,
                    confidence=confidences,
                    class_id=class_ids,
                    data={"source_oid": source_oids},
                )

            tracked = tracker.update(detections)
            matched_track_ids = set()
            for i, track_id in enumerate(tracked.tracker_id):
                # Keep untracked detections in their original frames, but don't
                # use them as a trajectory to interpolate.
                if track_id == -1:
                    continue
                track_id = int(track_id)
                matched_track_ids.add(track_id)
                track_classes[track_id] = int(tracked.class_id[i])
                track_confidences[track_id] = float(tracked.confidence[i])
                x1, y1, x2, y2 = tracked.xyxy[i]
                tracked_rows.append({
                    "track_id": track_id,
                    "frame": frame_i,
                    "x1": x1, "y1": y1, "x2": x2, "y2": y2,
                    "confidence": track_confidences[track_id],
                    "class_id": track_classes[track_id],
                    "oid": tracked.data["source_oid"][i],
                    "interpolated": False,
                })

            # ByteTrack returns observed detections only; use live Kalman states
            # to cover frames where an established track was not detected.
            for tracklet in tracker.tracks:
                track_id = int(tracklet.tracker_id)
                if (
                    track_id < 0
                    or track_id in matched_track_ids
                    or track_id not in track_classes
                    or tracklet.time_since_update == 0
                ):
                    continue
                x1, y1, x2, y2 = tracklet.get_state_bbox()
                tracked_rows.append({
                    "track_id": track_id,
                    "frame": frame_i,
                    "x1": x1, "y1": y1, "x2": x2, "y2": y2,
                    "confidence": track_confidences[track_id],
                    "class_id": track_classes[track_id],
                    "oid": None,
                    "interpolated": True,
                })

        if not tracked_rows:
            return self.detection_frames

        # Bound extrapolation and avoid inventing a path across a very long dropout.
        extrapolate_frames = 10
        max_interpolation_gap = 30
        def fill_track(group):
            group = group.sort_values("frame")
            # Only detector observations are authoritative anchors. Kalman rows
            # remain available below as a fallback, not as spline control points.
            observed = group.loc[~group["interpolated"]].sort_values("frame")
            if observed.empty:
                return group.iloc[0:0]
            observed_frames = observed["frame"].to_numpy()
            full_frames = np.arange(
                observed_frames.min() - extrapolate_frames,
                observed_frames.max() + extrapolate_frames + 1
            )
            filled = group.set_index("frame").reindex(full_frames)
            filled["track_id"] = group["track_id"].iloc[0]
            filled["class_id"] = filled["class_id"].ffill().bfill()
            filled["confidence"] = filled["confidence"].ffill().bfill()
            detector_frames = observed["frame"]
            filled["interpolated"] = ~filled.index.isin(detector_frames)

            centers_x = (observed["x1"].to_numpy() + observed["x2"].to_numpy()) / 2
            centers_y = (observed["y1"].to_numpy() + observed["y2"].to_numpy()) / 2
            widths = observed["x2"].to_numpy() - observed["x1"].to_numpy()
            heights = observed["y2"].to_numpy() - observed["y1"].to_numpy()

            observed_values = {
                "center_x": centers_x,
                "center_y": centers_y,
                "width": widths,
                "height": heights,
            }
            smoothed_values = {}
            for name, values in observed_values.items():
                if len(observed_frames) == 1:
                    smoothed_values[name] = values
                    continue
                trend = np.polyval(
                    np.polyfit(observed_frames, values, 1), observed_frames
                )
                residuals = pd.Series(values - trend).rolling(
                    window=5, center=True, min_periods=1
                ).median().to_numpy()
                smoothed_values[name] = trend + residuals

            predicted = {}
            for name, values in smoothed_values.items():
                if len(observed_frames) == 1:
                    # A single observation has no measurable direction of travel.
                    predicted[name] = np.full(len(full_frames), values[0])
                    continue

                curve = PchipInterpolator(observed_frames, values, extrapolate=False)
                prediction = curve(full_frames)
                before = full_frames < observed_frames[0]
                after = full_frames > observed_frames[-1]

                if name.startswith("center_"):
                    # Estimate endpoint motion locally instead of extending a
                    # cubic curve, which can diverge outside the observed span.
                    fit_count = min(5, len(observed_frames))
                    start_slope = np.polyfit(
                        observed_frames[:fit_count], values[:fit_count], 1
                    )[0]
                    end_slope = np.polyfit(
                        observed_frames[-fit_count:], values[-fit_count:], 1
                    )[0]
                    prediction[before] = values[0] + start_slope * (
                        full_frames[before] - observed_frames[0]
                    )
                    prediction[after] = values[-1] + end_slope * (
                        full_frames[after] - observed_frames[-1]
                    )
                else:
                    # Keep box dimensions stable outside observed frames.
                    prediction[before] = values[0]
                    prediction[after] = values[-1]

                predicted[name] = prediction

            predicted_widths = np.maximum(predicted["width"], 1)
            predicted_heights = np.maximum(predicted["height"], 1)
            skipped_gap_frames = set()

            # Flow has priority inside a gap. If flow is unreliable, use a
            # tracker Kalman box when available; otherwise keep the PCHIP fallback.
            kalman_boxes = group.loc[group["interpolated"]].set_index("frame")
            observed_rows = list(observed.iterrows())
            for (_, left), (_, right) in zip(observed_rows, observed_rows[1:]):
                left_frame = int(left["frame"])
                right_frame = int(right["frame"])
                if right_frame - left_frame <= 1:
                    continue
                if right_frame - left_frame > max_interpolation_gap:
                    # Do not bridge long gaps with an unsupported synthetic path.
                    skipped_gap_frames.update(range(left_frame + 1, right_frame))
                    continue
                left_box = (left["x1"], left["y1"], left["x2"], left["y2"])
                right_box = (right["x1"], right["y1"], right["x2"], right["y2"])
                flow_boxes = flow_fill_gap(left_frame, right_frame, left_box, right_box)
                for frame_index in range(left_frame + 1, right_frame):
                    row_index = frame_index - full_frames[0]
                    flow_box = flow_boxes.get(frame_index)
                    if flow_box is None and frame_index in kalman_boxes.index:
                        kalman_row = kalman_boxes.loc[frame_index]
                        flow_box = tuple(
                            kalman_row[name] for name in ("x1", "y1", "x2", "y2")
                        )
                    if flow_box is None:
                        # The PCHIP prediction already in the arrays is the final fallback.
                        continue
                    flow_x1, flow_y1, flow_x2, flow_y2 = flow_box
                    predicted["center_x"][row_index] = (flow_x1 + flow_x2) / 2
                    predicted["center_y"][row_index] = (flow_y1 + flow_y2) / 2
                    predicted_widths[row_index] = max(flow_x2 - flow_x1, 1)
                    predicted_heights[row_index] = max(flow_y2 - flow_y1, 1)

            filled["x1"] = predicted["center_x"] - predicted_widths / 2
            filled["x2"] = predicted["center_x"] + predicted_widths / 2
            filled["y1"] = predicted["center_y"] - predicted_heights / 2
            filled["y2"] = predicted["center_y"] + predicted_heights / 2
            if skipped_gap_frames:
                filled = filled.drop(index=skipped_gap_frames, errors="ignore")

            return filled.reset_index().rename(columns={"index": "frame"})

        df = pd.DataFrame(tracked_rows)
        interpolated_df = df.groupby("track_id", group_keys=False).apply(fill_track)
        # Keep original DetectionFrame/Detection instances (and their OIDs).
        # Add only generated rows from the interpolation result.
        for frame_id, group in interpolated_df.groupby("frame"):
            frame_id = int(frame_id)
            detection_frame = self.detection_frames.get(frame_id)
            if detection_frame is None:
                detection_frame = DetectionFrame(frame_id, parent=self)
                self.detection_frames[frame_id] = detection_frame
            for _, row in group.iterrows():
                if not bool(row["interpolated"]):
                    continue
                detection = Detection(
                    row["x1"], row["y1"], row["x2"], row["y2"],
                    labels[int(row["class_id"])],
                    row["confidence"],
                    parent=detection_frame,
                    interpolated=True
                )
                detection_frame.detections.append(detection)
        return self.detection_frames

    def cleanup(self):
        # Remove detections that are too large
        for frame in self.detection_frames.values():
            frame.detections = [
                detection for detection in frame.detections
                if (detection.bbox["x2"] - detection.bbox["x1"]) < 256 and
                   (detection.bbox["y2"] - detection.bbox["y1"]) < 128
            ]
            # filter head detections that are too big
            frame.detections = [
                detection for detection in frame.detections
                if not (detection.label == "head" and
                        (detection.bbox["x2"] - detection.bbox["x1"]) > 64 and
                        (detection.bbox["y2"] - detection.bbox["y1"]) > 64)
            ]
            # filter head detections that are too high up
            frame.detections = [
                detection for detection in frame.detections
                if not (detection.label == "head" and
                        detection.bbox["y1"] < 64)
            ]

    def __str__(self):
        return json.dumps({
            "detection_frames": self.detection_frames 
        })

    def push(self, value:DetectionFrame):
        self.detection_frames.push(value)

class DetectionFrame(SerializableCollection):
    def __init__(self, frame_number, parent: ClipDetections=None, detections=None, oid=None):
        items_attribute = "detections"
        super().__init__(parent=parent, oid=oid, items_attribute=items_attribute)
        self.frame_number = frame_number
        self.detections = detections or []

    def __str__(self):
        return json.dumps({
            "frame_number": self.frame_number,
            "detections": self.detections
        })

    @classmethod
    def from_dict(cls, data):
        frame_number = int(data.get("frame_number"))
        detections_data = data.get("detections", [])
        oid = data.get("oid") 
        frame = cls(frame_number, oid=oid)
        for detection_data in detections_data:
            detection = Detection.from_dict(detection_data)
            detection.parent = frame
            frame.detections.append(detection)
        return frame
    
    def to_dict(self):
        data = self._to_dict(
            exclude_keys=["parent", "peers", "workdir", "verbose"]
        )
        return data

    def get_index(self):
        return self.parent.detection_frames.index(self)

    def get_next_frame(self):
        return self.parent[self.get_index()+1]
    
    def get_prev_frame(self):
        return self.parent[self.get_index()+1]

class Detection(Serializable):
    def __init__(self, x1, y1, x2, y2, label, confidence, parent:DetectionFrame, interpolated=False, oid=None):
        super().__init__(parent=parent, oid=oid)
        self.bbox = {"x1":int(x1), "y1":int(y1), "x2":int(x2), "y2":int(y2)}
        self.label = label
        self.parent = parent
        self.confidence = float(confidence)
        self.interpolated = interpolated

    def to_dict(self):
        data = self._to_dict(
            exclude_keys=["parent", "peers", "workdir", "verbose"]
        )
        if not self.interpolated:
            data.pop("interpolated")
        return data

    @classmethod
    def from_dict(cls, data):
        bbox = data.get("bbox", {})
        data["x1"] = bbox.get("x1")
        data["y1"] = bbox.get("y1")
        data["x2"] = bbox.get("x2")
        data["y2"] = bbox.get("y2")
        data["parent"] = data.get("parent", None)
        data["interpolated"] = data.get("interpolated", None)
        return cls._from_dict(data)

    def __str__(self):
        return json.dumps({
            "x": self.x,
            "y": self.y,
            "label": self.label 
        })