"""Camera settings: automatic choice, and holding them for a whole mission."""
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

try:
    import cv2  # noqa: F401  (the camera loop needs it)
except ImportError as exc:
    raise unittest.SkipTest("OpenCV is not installed here") from exc

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from raspberry_pi import camera_settings as cc
from raspberry_pi.capture_and_detect import CameraPipeline
from raspberry_pi.local_database import EdgeStore


class FakeCamera:
    """Adjusts itself to `light` (shutter x gain needed) while automatic, and obeys fixed values."""

    def __init__(self, light=1500.0):
        self.light, self.controls, self.applied, self.last_settings = light, {}, [], {}

    def apply(self, controls):
        self.applied.append(dict(controls))
        self.controls.update(controls)

    def read(self, timeout=1.0):
        c = self.controls
        shutter, gain = (c["ExposureTime"], c["AnalogueGain"]) if c.get("AeEnable") is False else (self.light, 1.0)
        gains = c["ColourGains"] if c.get("AwbEnable") is False else (1.5, 1.3)
        self.last_settings = {"shutter_us": shutter, "analogue_gain": gain, "digital_gain": 1.0, "colour_gains": list(gains)}
        return np.full((1080, 1920, 3), min(255, 110 * shutter * gain / self.light), np.uint8)

    def release(self):
        pass


class ExposureTests(unittest.TestCase):
    def test_sharp_shutter_follows_height_and_speed(self):
        self.assertAlmostEqual(cc.sharp_shutter_us(3.9, 2.0, 24, 1080), 767, delta=2)
        self.assertAlmostEqual(cc.sharp_shutter_us(3.9, 1.0, 24, 1080), 1535, delta=3)

    def test_sharpness_first_then_gain_then_limited_blur(self):
        self.assertEqual(cc.choose_exposure(300, 767), (300, 1.0))
        self.assertEqual(cc.choose_exposure(3068, 767), (767, 4.0))
        self.assertEqual(cc.choose_exposure(12000, 767), (1500, 8.0))
        self.assertEqual(cc.choose_exposure(500_000, 767), (2301, 8.0))

    def test_bad_settings_are_refused(self):
        self.assertEqual(cc.validate_settings(cc.DEFAULTS), cc.DEFAULTS)
        for change in ({"mode": "x"}, {"shutter_us": 5}, {"gain": 99}, {"gain": True}, {"gain": "2"},
                       {"gain": float("nan")}, {"white_balance": "pink"}, {"extra": 1}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                cc.validate_settings({**cc.DEFAULTS, **change})
        with self.assertRaises(ValueError):
            cc.validate_settings(None)

    def test_no_measurement_leaves_camera_automatic(self):
        camera, control = FakeCamera(), cc.CameraControl(24, 1080)
        control.use(camera)
        real = camera.read
        camera.read = lambda timeout=1.0: (real(), camera.last_settings.update(shutter_us=None))[0]
        self.assertTrue(control.lock(3.9, 2.0)["AeEnable"])


class MissionTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.store = EdgeStore(Path(folder.name) / "edge.db")
        self.state = {"armed": False, "mode": "AUTO", "field": False}
        self.camera, self.photos = FakeCamera(), []

    def start(self):
        plan = {"waypoints": [{"alt": 3.9, "speed": 2.0}]}
        settings = SimpleNamespace(along_track_fov_deg=24, camera_height=1080, telemetry_max_age_s=3)
        pipe = CameraPipeline(settings, self.store, lambda: {**self.state, "ts_utc": datetime.now(timezone.utc).isoformat()},
                              lambda: ("M1", plan), None)
        pipe._load_parts = lambda: (setattr(pipe, "camera", self.camera), pipe.control.use(self.camera))
        pipe._on_survey = lambda state, plan: state["armed"] and state["field"]
        pipe._capture_due = lambda state, mission_id: True

        def capture(mission_id, state, manual):
            self.camera.read()
            used = self.camera.last_settings
            self.photos.append((manual, used["shutter_us"], used["analogue_gain"], tuple(used["colour_gains"])))
        pipe._capture = capture
        pipe.start()
        self.addCleanup(pipe.stop)
        return pipe

    def until(self, check, seconds=8):
        end = time.monotonic() + seconds
        while not check():
            self.assertLess(time.monotonic(), end, "timed out")
            time.sleep(0.02)

    def test_auto_locks_at_first_waypoint_until_landing(self):
        pipe = self.start()
        self.until(lambda: pipe.ready)
        self.state["armed"] = True
        with self.assertRaises(ValueError):
            pipe.change_settings(cc.DEFAULTS, armed=True)
        self.state["field"] = True
        self.until(lambda: len(self.photos) >= 2)
        self.camera.light = 6000.0  # a cloud passes: nothing may change
        self.until(lambda: len(self.photos) >= 5)
        self.assertEqual(set(self.photos), {(False, 767, 1.96, (1.5, 1.3))})
        pipe._load_parts()  # the camera restarts in flight
        self.assertFalse(self.camera.applied[-1]["AeEnable"])
        self.state["field"] = False
        time.sleep(0.5)
        self.assertTrue(pipe.control.locked)
        self.state["armed"] = False
        self.until(lambda: not pipe.control.locked)
        self.assertTrue(self.camera.controls["AeEnable"])

    def test_manual_values_are_saved_and_used(self):
        pipe = self.start()
        self.until(lambda: pipe.ready)
        pipe.change_settings({**cc.DEFAULTS, "mode": "manual", "shutter_us": 1000, "gain": 4.0}, armed=False)
        self.until(lambda: self.camera.controls.get("ExposureTime") == 1000)
        self.state.update(armed=True, field=True)
        self.until(lambda: len(self.photos) >= 2)
        self.assertEqual({p[1:3] for p in self.photos}, {(1000, 4.0)})
        again = CameraPipeline(pipe.settings, self.store, None, None, None)
        self.assertEqual((again.control.settings["mode"], again.wanted_settings["gain"]), ("manual", 4.0))

    def test_test_photo_uses_mission_settings_then_lets_go(self):
        pipe = self.start()
        self.until(lambda: pipe.ready)
        pipe.request_snapshot()
        self.until(lambda: self.photos and not pipe.control.locked)
        self.assertEqual(self.photos, [(True, 767, 1.96, (1.5, 1.3))])

    def test_test_photo_is_sent_but_never_saved(self):
        pipe, previews = self.start(), []
        pipe.send_preview = previews.append
        self.until(lambda: pipe.ready)
        pipe.request_test_photo()
        self.until(lambda: previews and not pipe.control.locked)
        self.assertEqual((len(previews), previews[0]["camera_settings"]["shutter_us"]), (1, 767))
        self.assertGreater(len(previews[0]["image_b64"]), 1000)
        self.assertEqual((self.photos, self.store.next_capture(), self.store.queue_depth()), ([], None, 0))

    def test_dashboard_command_is_refused_while_armed(self):
        with mock.patch.dict(sys.modules, {name: mock.MagicMock() for name in (
                "paho", "paho.mqtt", "paho.mqtt.client", "raspberry_pi.pixhawk_link")}):
            from raspberry_pi import main as runtime
        agent = next(c for c in vars(runtime).values() if isinstance(c, type) and hasattr(c, "_handle_command"))
        pipe, acks = self.start(), []
        me = SimpleNamespace(store=self.store, camera=pipe, flight=SimpleNamespace(snapshot=lambda: self.state),
                             _command_ack=lambda *a: acks.append(a[2]))
        send = lambda i, **change: agent._handle_command(me, {
            "command_id": i, "command": "camera_settings", "settings": {**cc.DEFAULTS, **change}})
        send("1", brightness=1.0)
        send("2", gain=99)
        self.state["armed"] = True
        send("3", brightness=-1.0)
        self.assertEqual(acks, ["ACCEPTED", "FAILED", "FAILED"])
        self.assertEqual(self.store.load_setting("camera")["brightness"], 1.0)


if __name__ == "__main__":
    unittest.main()
