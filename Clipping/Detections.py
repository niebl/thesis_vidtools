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
        detector = create_detector("yolo-v9-t-640-license-plate-end2end")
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
                faces = RetinaFace.detect_faces(frame)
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
                    x1, y1, x2, y2 = detection.bbox["x1"], detection.bbox["y1"], detection.bbox["x2"], detection.bbox["y2"]
                    label = detection.label
                    confidence = detection.confidence
                    #draw rectangle
                    cv2.rectangle(frame, (x1, y1), (x2, y2), (0, 255, 0), 2)
                    #draw text with background
                    cv2.rectangle(frame, (x1, y1 - 20), (x1 + 100, y1), (0, 255, 0), -1)    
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

    def interpolate(self):
        labels = ["license_plate", "face"]
        #interpolate missing detections between frames

        #first get detections that likely belong to the same object across frames
        #TODO
        pass

    def extrapolate(self, n_frames):
        #extrapolate a few frames before and after first and last frames
        #TODO
        pass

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