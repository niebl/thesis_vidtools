import json
import pytest
if __package__:
    from ..Detections import ClipDetections, Detection, DetectionFrame
    from ..Clip import Clip
else:
    from Detections import ClipDetections, Detection, DetectionFrame
    from Clip import Clip


@pytest.fixture
def detection_data():
    return {
        "bbox": {"x1": 10, "y1": 20, "x2": 110, "y2": 120},
        "label": "bicycle",
        "confidence": 0.97,
        "oid": "test_oid01"
    }

@pytest.fixture
def detection_frame_data(detection_data):
    return {
        "frame_number": 42,
        "detections": [detection_data],
        "oid": "test_oid02"
    }


@pytest.fixture
def clip_detections_data(detection_frame_data):
    return {
        "oid": "test_oid03",
        "done": False,
        "detection_frames": {"42": detection_frame_data},
    }


class TestDetections:
    def test_detection_serialization(self, detection_data):
        detection = Detection(
            10, 20, 110, 120, "bicycle", 0.97, parent=None, oid="test_oid01"
        )

        serialized = json.loads(detection.to_string())
        assert serialized == detection_data

        restored = Detection.from_dict(serialized)
        assert restored.bbox == detection_data["bbox"]
        assert restored.label == detection_data["label"]
        assert restored.confidence == detection_data["confidence"]
        assert restored.oid == detection_data["oid"]

    def test_detection_frame_serialization(self, detection_frame_data):
        frame = DetectionFrame(frame_number=42, parent=None, oid="test_oid02")
        frame.detections.append(
            Detection(10, 20, 110, 120, "bicycle", 0.97, parent=frame, oid="test_oid01")
        )

        serialized = json.loads(frame.to_string())
        assert serialized == detection_frame_data

        restored = DetectionFrame.from_dict(serialized)
        assert restored.frame_number == detection_frame_data["frame_number"]
        assert len(restored.detections) == 1
        assert isinstance(restored.detections[0], Detection)
        assert restored.detections[0].bbox == detection_frame_data["detections"][0]["bbox"]
        assert restored.detections[0].label == detection_frame_data["detections"][0]["label"]
        assert restored.detections[0].confidence == detection_frame_data["detections"][0]["confidence"]

    def test_clip_detections_serialization(self, clip_detections_data, detection_data):
        clip_detections = ClipDetections(oid="test_oid03", detection_frames={})
        frame = DetectionFrame(
            frame_number=42,
            parent=clip_detections,
            oid="test_oid02",
        )
        frame.detections.append(
            Detection(
                10, 20, 110, 120, "bicycle", 0.97,
                parent=frame,
                oid=detection_data["oid"],
            )
        )
        clip_detections.detection_frames[frame.frame_number] = frame
        serialized = json.loads(clip_detections.to_string())
        assert serialized == clip_detections_data

        restored = ClipDetections.from_dict(serialized)
        assert restored.oid == clip_detections_data["oid"]
        assert restored.done is clip_detections_data["done"]
        assert len(restored.detection_frames) == 1
        restored_frame = restored.detection_frames[42]
        assert isinstance(restored_frame, DetectionFrame)
        assert restored_frame.parent is restored
        assert restored_frame.frame_number == 42
        assert len(restored_frame.detections) == 1
        restored_detection = restored_frame.detections[0]
        assert isinstance(restored_detection, Detection)
        assert restored_detection.parent is restored_frame
        assert restored_detection.bbox == detection_data["bbox"]
        assert restored_detection.label == detection_data["label"]
        assert restored_detection.confidence == detection_data["confidence"]