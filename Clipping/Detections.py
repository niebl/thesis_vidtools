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

import supervision as sv #for interpolation and extrapolation of detections
from trackers import ByteTrackTracker
import numpy as np
from scipy.interpolate import PchipInterpolator
from collections import defaultdict
import pandas as pd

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

    def run_detections(self, frames=None, verbose=False):
        if self.done:
            return self.detection_frames
        frames = frames or self.parent.clip_to_frames()
        frame_detections = []
        self.run_licenseplate_detections(frames=frames, verbose=verbose)
        self.run_face_detections(frames=frames, verbose=verbose)
        self.done = True
        return self.detection_frames

    def run_licenseplate_detections(self, frames=None, verbose=False):
        detector = create_detector("yolo-v9-t-640-license-plate-end2end", conf_thresh=0.10)
        frames = frames or self.parent.clip_to_frames()
        frame_detections = []

        for i, frame in enumerate(
                tqdm(frames, desc=f"Running license plate detections on clip {self.parent.oid}", 
                    position=0, leave=False, disable=not verbose)
            ):
            detectionFrame = self.detection_frames.get(i, DetectionFrame(i, parent=self))
            if detectionFrame.frame_number not in self.detection_frames:
                self.detection_frames[detectionFrame.frame_number] = detectionFrame
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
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
        frames = frames or self.parent.clip_to_frames()
        frame_detections = []

        for i, frame in enumerate(
                tqdm(frames, desc=f"Running face detections on clip {self.parent.oid}", 
                    position=0, leave=False, disable=not verbose)
            ):
            detectionFrame = self.detection_frames.get(i, DetectionFrame(i, parent=self))
            if detectionFrame.frame_number not in self.detection_frames:
                self.detection_frames[detectionFrame.frame_number] = detectionFrame
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                faces = RetinaFace.detect_faces(frame, threshold=0.3)
            for face in faces.values():
                x1, y1, x2, y2 = face["facial_area"]
                confidence = face["score"]
                detection = Detection(
                    x1, y1, x2, y2, 
                    "face", 
                    confidence, 
                    parent=detectionFrame
                )
                frame_detections.append(detection)
                detectionFrame.detections.append(detection)
            self.detection_frames[detectionFrame.frame_number] = detectionFrame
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
        labels = ["license_plate", "face"]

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
            for i, track_id in enumerate(tracked.tracker_id):
                # Keep untracked detections in their original frames, but don't
                # use them as a trajectory to interpolate.
                if track_id == -1:
                    continue
                x1, y1, x2, y2 = tracked.xyxy[i]
                tracked_rows.append({
                    "track_id": int(track_id),
                    "frame": frame_i,
                    "x1": x1, "y1": y1, "x2": x2, "y2": y2,
                    "confidence": tracked.confidence[i],
                    "class_id": tracked.class_id[i],
                    "oid": tracked.data["source_oid"][i],
                    "interpolated": False,
                })

        if not tracked_rows:
            return self.detection_frames

        # interpolationm extrapolation
        extrapolate_frames = 10
        def fill_track(group):
            group = group.sort_values("frame")
            observed_frames = group["frame"].to_numpy()
            full_frames = np.arange(
                observed_frames.min() - extrapolate_frames,
                observed_frames.max() + extrapolate_frames + 1
            )
            filled = group.set_index("frame").reindex(full_frames)
            filled["track_id"] = group["track_id"].iloc[0]
            filled["class_id"] = filled["class_id"].ffill().bfill()
            filled["confidence"] = filled["confidence"].ffill().bfill()
            # Rows absent from the tracker observations were generated here.
            filled["interpolated"] = ~filled.index.isin(group["frame"])

            centers_x = (group["x1"].to_numpy() + group["x2"].to_numpy()) / 2
            centers_y = (group["y1"].to_numpy() + group["y2"].to_numpy()) / 2
            widths = group["x2"].to_numpy() - group["x1"].to_numpy()
            heights = group["y2"].to_numpy() - group["y1"].to_numpy()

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
            filled["x1"] = predicted["center_x"] - predicted_widths / 2
            filled["x2"] = predicted["center_x"] + predicted_widths / 2
            filled["y1"] = predicted["center_y"] - predicted_heights / 2
            filled["y2"] = predicted["center_y"] + predicted_heights / 2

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
                if (detection.bbox["x2"] - detection.bbox["x1"]) < 128 and
                   (detection.bbox["y2"] - detection.bbox["y1"]) < 128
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