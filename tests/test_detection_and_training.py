"""Detection and training tests. Need OpenCV, so run them in the training environment:
python -m unittest tests.test_detection_and_training
"""
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest import mock

import numpy as np

try:
    import cv2
    cv2.imwrite  # the other test file installs an empty stand-in
except (ImportError, AttributeError):
    raise unittest.SkipTest("OpenCV is not installed in this environment")

ROOT = Path(__file__).resolve().parents[1]
TMP = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
sys.path[:0] = [str(ROOT), str(ROOT / "training")]

import train_model
from raspberry_pi import disease_detector
from raspberry_pi.capture_and_detect import CameraPipeline
from raspberry_pi.local_database import EdgeStore

NOW = datetime(2027, 1, 1, tzinfo=timezone.utc)


class ColourClassifier:
    """Stands in for the model: brown is an anomaly, grey is background, anything else is healthy."""

    def predict(self, square):
        b, g, r = square.reshape(-1, 3).mean(0)
        label = "anomaly" if r > g + 40 else "background" if abs(r - g) < 15 else "healthy"
        return {"label": label, "confidence": 0.9}


class TileTests(unittest.TestCase):
    def photo(self, brown=0, colour=(40, 160, 60)):
        frame = np.full((720, 1280, 3), colour, np.uint8)
        for x0, y0, x1, y1 in disease_detector.tile_boxes(1280, 720, 224)[:brown]:
            frame[y0:y1, x0:x1] = (30, 70, 170)
        return frame

    def check(self, frame):
        return disease_detector.check_tiles(ColourClassifier(), frame, 224, 0.72, 2)

    def test_squares_fit_inside_photo(self):
        boxes = disease_detector.tile_boxes(1280, 720, 224)
        self.assertEqual(len(boxes), 15)
        self.assertTrue(all(0 <= a < c <= 1280 and 0 <= b < d <= 720 for a, b, c, d in boxes))

    def test_reports_only_enough_anomaly_squares(self):
        self.assertFalse(self.check(self.photo())["problem"])
        self.assertFalse(self.check(self.photo(brown=1))["problem"])
        found = self.check(self.photo(brown=3))
        self.assertEqual((found["problem"], found["label"], len(found["boxes"])), (True, "anomaly", 3))

    def test_background_is_never_a_problem(self):
        result = self.check(self.photo(colour=(120, 120, 120)))
        self.assertEqual((result["problem"], result["label"]), (False, "background"))

    def test_pipeline_sends_only_anomalies(self):
        folder = Path(tempfile.mkdtemp(dir=TMP.name))
        settings = SimpleNamespace(along_track_fov_deg=24, camera_height=1080, detection_tile_px=224, detection_min_tiles=2, confidence_threshold=0.72,
                                   thumbnail_width=320, thumbnail_quality=65, model_path=Path("crop.tflite"))
        store, sent = EdgeStore(folder / "edge.db"), []
        camera = CameraPipeline(settings, store, None, None, lambda topic, key, event: sent.append(event))
        camera.classifier, camera.archive = ColourClassifier(), mock.Mock()
        for name, frame in (("green", self.photo()), ("soil", self.photo(colour=(120, 120, 120))), ("sick", self.photo(brown=4)),
                            ("dark", self.photo(brown=4) // 12)):
            cv2.imwrite(str(folder / f"{name}.jpg"), frame)
            store.save_capture(name, "M1", str(folder / f"{name}.jpg"), {"timestamp": NOW.isoformat()})
        while camera._infer_one():
            pass
        self.assertEqual([(e["image_id"], e["class_name"]) for e in sent], [("sick", "anomaly")])
        with store.connect() as conn:
            checked = {row["image_id"]: row["error"] for row in conn.execute("SELECT image_id,error FROM captures")}
        self.assertEqual(checked, {"green": None, "soil": None, "sick": None, "dark": "Too dark to check"})


class CameraSettingsTests(unittest.TestCase):
    def test_real_settings_are_reported_and_request_released(self):
        fake, request = mock.MagicMock(), mock.MagicMock()
        request.make_array.return_value = np.zeros((1080, 1920, 3), np.uint8)
        request.get_metadata.return_value = {"ExposureTime": 748, "AnalogueGain": 2.0, "ColourGains": (1.5, 1.25)}
        fake.return_value.capture_request.return_value = request
        module = ModuleType("picamera2")
        module.Picamera2 = fake
        with mock.patch.dict(sys.modules, picamera2=module):
            from raspberry_pi.camera.pi_camera import PiCamera
            camera = PiCamera(1920, 1080, 10)
        self.assertEqual(camera.read().shape, (1080, 1920, 3))
        self.assertEqual((camera.last_settings["shutter_us"], camera.last_settings["colour_gains"]), (748, [1.5, 1.25]))
        request.release.assert_called_once()

    def test_full_hd_photo_has_32_squares(self):
        self.assertEqual(len(disease_detector.tile_boxes(1920, 1080, 224)), 32)


class TrainingDataTests(unittest.TestCase):
    def test_squares_of_one_photo_stay_together_and_copies_are_dropped(self):
        root = Path(tempfile.mkdtemp(dir=TMP.name))
        rng = np.random.default_rng(1)
        for name in train_model.CLASSES:
            (root / name).mkdir()
        for photo in range(40):
            for tile, name in enumerate(train_model.CLASSES):
                cv2.imwrite(str(root / name / f"p{photo}__tile{tile:02d}.jpg"), rng.integers(0, 255, (32, 32, 3), np.uint8))
        (root / "healthy" / "copy.jpg").write_bytes((root / "healthy" / "p0__tile02.jpg").read_bytes())
        photos = train_model.find_photos(root)
        self.assertEqual(len(photos), 120)
        parts = train_model.split(photos)
        groups = [{p["group"] for p in members} for members in parts.values()]
        self.assertEqual(sum(map(len, groups)), 40)
        self.assertEqual(len(set.union(*groups)), 40)
        self.assertTrue(all(groups))

    def test_summary_counts_missed_and_false_alarms(self):
        scores = np.array([[.9, .05, .05], [.6, .2, .2], [.8, .1, .1], [.1, .1, .8]])
        result = train_model.summarise(np.array([0, 0, 2, 2]), scores, 0.72)
        self.assertEqual((result["found"], result["anomalies"], result["false_alarms"], result["normal"]), (1, 2, 1, 2))


if __name__ == "__main__":
    unittest.main()
