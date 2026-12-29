"""Run from the workspace root: python -m unittest discover -s tests"""
import base64
import json
import os
import sys
import tempfile
import types
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ.update(AGRI_DB_PATH=f"{TMP.name}/test.db", AGRI_THUMB_DIR=f"{TMP.name}/thumbs",
                  AGRI_PHOTO_DIR=f"{TMP.name}/photos")
sys.path[:0] = [str(ROOT), str(ROOT / "dashboard")]
try:
    import cv2  # noqa: F401
except ImportError:  # only needed on the Pi
    sys.modules["cv2"] = types.ModuleType("cv2")

import scanned_area
import user_accounts
import database as db
import farmer_report
import pi_data_receiver
import mission_planner
import flight_checks
from raspberry_pi.capture_and_detect import CameraPipeline
from raspberry_pi.mission_builder import build_items, plan_sha256, survey_range
from raspberry_pi.photo_sender import PhotoSender
from raspberry_pi.main import validate_plan
from raspberry_pi.local_database import EdgeStore

FIELD = [(29.9650, 76.8140), (29.9650, 76.8146), (29.9655, 76.8146), (29.9655, 76.8140), (29.9650, 76.8140)]
NOW = datetime(2027, 1, 1, tzinfo=timezone.utc)


def make_plan(**options):
    return mission_planner.generate(FIELD, 6, 10, 2, 0, 3, options.pop("fence_action", "RTL"), home=(29.9649, 76.8139), **options)


def upload_for(plan, **changes):
    body = {**{k: plan[k] for k in mission_planner.HASH_KEYS}, "mission_id": "M1", **changes}
    return {**body, "sha256": plan_sha256(body)}


class MissionTests(unittest.TestCase):
    def test_complete_mission_order_heights_and_holds(self):
        items = build_items(make_plan(takeoff_alt=3, takeoff_hold_s=7, first_wp_hold_s=4))
        roles = [i["role"] for i in items]
        self.assertEqual(roles[:5], ["home", "takeoff", "takeoff_hold", "speed", "survey"])
        self.assertEqual(roles[-2:], ["return", "land"])
        self.assertEqual((items[1]["alt"], items[2]["alt"], items[2]["param1"]), (3, 3, 7))
        self.assertEqual((items[4]["alt"], items[4]["param1"], items[5]["param1"]), (6, 4, 0))
        self.assertEqual((items[-1]["lat"], items[-1]["lon"]), (29.9649, 76.8139))

    def test_zero_takeoff_hold_is_left_out(self):
        self.assertNotIn("takeoff_hold", [i["role"] for i in build_items(make_plan(takeoff_hold_s=0))])

    def test_export_matches_uploaded_items(self):
        plan = make_plan()
        rows = [line.split("\t") for line in mission_planner.qgc_wpl(plan).splitlines()[1:]]
        self.assertEqual([int(r[3]) for r in rows], [i["command"] for i in build_items(plan)])

    def test_pi_accepts_plan_and_rejects_bad_ones(self):
        plan = make_plan()
        self.assertEqual(validate_plan(upload_for(plan))[0], "M1")
        with self.assertRaises(ValueError):
            validate_plan({**upload_for(plan), "profile": {**plan["profile"], "takeoff_alt_m": 40.0}})
        for changes in ({"fence_action": "Loiter"}, {"waypoints": plan["waypoints"][:-1]},
                        {"profile": {**plan["profile"], "first_wp_hold_s": 2.5}},
                        {"profile": {**plan["profile"], "takeoff_alt_m": 500.0}}):
            with self.subTest(changes=list(changes)), self.assertRaises(ValueError):
                validate_plan(upload_for(plan, **changes))
        with self.assertRaises(ValueError):
            make_plan(fence_action="Loiter")


class SurveyTests(unittest.TestCase):
    def test_photos_run_from_first_waypoint_to_return_leg(self):
        plan = make_plan()
        first, returning = survey_range(plan)
        camera = CameraPipeline(types.SimpleNamespace(along_track_fov_deg=24, camera_height=1080),
                                EdgeStore(f"{TMP.name}/survey.db"), None, None, None)
        at_first = {k: plan["waypoints"][0][k] for k in ("lat", "lon")}

        def on(seq, where=plan["home"], armed=True, mode="AUTO", p=plan):
            return camera._on_survey({"armed": armed, "mode": mode, "mission_seq": seq, **where}, p)
        self.assertFalse(on(1))
        self.assertFalse(on(first))
        self.assertTrue(on(first, at_first))
        self.assertTrue(on(first + 1))
        self.assertTrue(on(returning - 1))
        self.assertFalse(on(returning))
        self.assertFalse(on(first + 1, armed=False))
        self.assertFalse(on(first + 1, mode="LOITER"))
        self.assertFalse(on(first + 1, p={"waypoints": plan["waypoints"], "sha256": "old"}))


class ReadinessTests(unittest.TestCase):
    def setUp(self):
        stamp = NOW.isoformat()
        self.telemetry = {"ts_utc": stamp, "armed": False, "gps_fix": 3, "sats": 12, "batt_pct": 95,
                          "prearm_ok": True, "lat": 29.0, "lon": 76.0}
        self.health = {"camera_ok": True, "detection_state": "running", "camera_settings": {"light": "good"}, "sd_free_gb": 40, "cpu_temp_c": 50,
                       "throttled": False, "loaded_mission_id": "M1", "loaded_mission_sha256": "a",
                       "loaded_mission_home": {"lat": 29.0, "lon": 76.0}}

    def result(self, state="ONLINE", plan=None, **telemetry):
        return flight_checks.verdict(flight_checks.ready_checks(state, "", {**self.telemetry, **telemetry}, self.health, plan, NOW))

    def test_ready_and_not_ready(self):
        self.assertEqual(self.result(), flight_checks.OK)
        self.assertEqual(self.result(batt_pct=60), flight_checks.WARN)
        self.health["camera_settings"] = {"light": "too dark"}
        self.assertEqual(self.result(), flight_checks.WARN)
        self.health["camera_settings"] = {"light": "good"}
        for change in ({"batt_pct": None}, {"gps_fix": 2}, {"sats": 5}, {"armed": True}, {"prearm_ok": False},
                       {"lat": 29.001}, {"ts_utc": (NOW - timedelta(seconds=30)).isoformat()}):
            with self.subTest(change=change):
                self.assertEqual(self.result(**change), flight_checks.FAIL)
        self.assertEqual(self.result(state="OFFLINE"), flight_checks.FAIL)
        self.assertEqual(self.result(plan={"sha256": "b"}), flight_checks.FAIL)

    def test_nothing_connected_does_not_crash(self):
        self.assertEqual(flight_checks.verdict(flight_checks.ready_checks("OFFLINE", "never seen", {}, {}, None, NOW)), flight_checks.FAIL)

    def test_saved_online_status_is_not_trusted(self):
        old = (NOW - timedelta(hours=7)).isoformat()
        self.assertEqual(flight_checks.pi_status(old, "ONLINE", False, NOW), ("OFFLINE", "last seen 7 h ago"))
        self.assertEqual(flight_checks.pi_status(old, "ONLINE", True, NOW)[0], "NO DATA")
        self.assertEqual(flight_checks.pi_status(NOW.isoformat(), "ONLINE", True, NOW)[0], "ONLINE")
        self.assertEqual(flight_checks.pi_status(NOW.isoformat(), "OFFLINE", True, NOW)[0], "OFFLINE")


class FinishedMissionTests(unittest.TestCase):
    def test_finished_until_uploaded_again(self):
        db.init_db()
        self.assertFalse(db.is_finished("F1"))
        ack = {"mission_id": "F1", "status": "UPLOADED"}
        db.add_ack({**ack, "ts_utc": "2020-01-01T00:00:00.5+00:00"})
        db.finish_mission("F1", "me")
        self.assertTrue(db.is_finished("F1"))
        self.assertIn("F1", db.review_missions())
        db.add_ack({**ack, "ts_utc": "2099-01-01T00:00:00.5+00:00"})
        self.assertFalse(db.is_finished("F1"))

    def test_track_has_only_the_flown_part(self):
        db.init_db()
        for i, armed in enumerate((False, True, True, False)):
            db.add_telemetry({"mission_id": "F2", "ts_utc": NOW.isoformat(), "armed": armed, "i": i})
        self.assertEqual([p["i"] for p in db.mission_track("F2")], [1, 2])


class PreviewTests(unittest.TestCase):
    def test_only_the_latest_test_photo_is_kept(self):
        db.init_db()
        before = len(db.rows("SELECT * FROM photos"))
        for body in (b"first", b"second"):
            payload = {"ts_utc": NOW.isoformat(), "camera_settings": {"light": "good"}, "image_b64": base64.b64encode(body).decode()}
            pi_data_receiver.on_message(None, None, types.SimpleNamespace(
                topic=f"{pi_data_receiver.PREFIX}/photo/preview", payload=json.dumps(payload).encode()))
        self.assertEqual((db.THUMB_DIR / "test_photo.jpg").read_bytes(), b"second")
        self.assertEqual(json.loads(db.one("SELECT value FROM statuses WHERE topic='camera/preview'")["value"])["camera_settings"], {"light": "good"})
        self.assertEqual(len(db.rows("SELECT * FROM photos")), before)


class PhotoTests(unittest.TestCase):
    def setUp(self):
        db.init_db()
        self.image_id = str(uuid.uuid4())
        self.data = os.urandom(100_000)
        db.add_photo({"image_id": self.image_id, "mission_id": "../bad/name", "ts_utc": NOW.isoformat()})
        self.store = EdgeStore(f"{TMP.name}/{self.image_id}.db")
        original = Path(TMP.name) / f"{self.image_id}.jpg"
        original.write_bytes(self.data)
        self.store.save_capture(self.image_id, "M1", str(original), {})
        self.pieces = []
        PhotoSender(self.store, self.pieces.append)._send(self.image_id)

    def row(self):
        return db.one("SELECT * FROM photos WHERE image_id=?", (self.image_id,))

    def test_transfer_survives_reordering_and_duplicates(self):
        self.assertGreater(len(self.pieces), 1)
        for piece in [*reversed(self.pieces), self.pieces[0]]:
            pi_data_receiver.receive_photo(piece)
        saved = (db.PHOTO_DIR / self.row()["local_file"]).resolve()
        self.assertEqual(saved.read_bytes(), self.data)
        self.assertTrue(saved.is_relative_to(db.PHOTO_DIR.resolve()))

    def test_damaged_photo_is_not_saved(self):
        self.pieces[0]["data_b64"] = base64.b64encode(b"wrong").decode()
        for piece in self.pieces:
            pi_data_receiver.receive_photo(piece)
        self.assertEqual((self.row()["transfer"], self.row()["local_file"]), ("failed", None))

    def test_requests_are_limited_to_known_photos(self):
        sender = PhotoSender(self.store, self.pieces.append)
        with self.assertRaises(ValueError):
            sender._send("../../etc/passwd")
        for bad in ([], "x", [str(i) for i in range(51)]):
            with self.assertRaises(ValueError):
                sender.request(bad)



def survey_photos(plan, step_m=1.3, skip=lambda i: False):
    forward, inverse = mission_planner.utm_transformers(29.965, 76.814)
    path = scanned_area.LineString([forward.transform(w["lon"], w["lat"]) for w in plan["waypoints"][:-1]])
    photos = []
    for i in range(int(path.length / step_m)):
        if not skip(i / (path.length / step_m)):
            lon, lat = inverse.transform(*path.interpolate(i * step_m).coords[0])
            photos.append({"ts_utc": (NOW + timedelta(seconds=i)).isoformat(), "lat": lat, "lon": lon, "alt_m": 6.0, "manual": 0})
    return photos


def detection(seq, lat, name="Leaf Rust", review="unreviewed", conf=0.9):
    return {"mission_id": "M1", "seq": seq, "class_name": name, "conf": conf, "lat": lat, "lon": 76.8143,
            "review": review, "thumb_file": None}


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.plan = mission_planner.generate(FIELD, 6, 3.2, 2, 0, 3, "RTL", home=(29.9649, 76.8139))

    def test_scanned_area_counts_gaps_and_stays_in_field(self):
        full = scanned_area.measure(survey_photos(self.plan), self.plan["field_poly"])
        self.assertGreater(full.percent, 85)
        self.assertLessEqual(full.percent, 100)
        gap = scanned_area.measure(survey_photos(self.plan, skip=lambda f: 0.4 < f < 0.7), self.plan["field_poly"])
        self.assertAlmostEqual(gap.percent / full.percent, 0.7, delta=0.06)

    def test_unusable_photos_are_ignored(self):
        photo = {"ts_utc": NOW.isoformat(), "lat": 29.965, "lon": 76.814, "alt_m": 6.0, "manual": 0}
        for change in ({"lat": None}, {"alt_m": 0.2}, {"alt_m": None}, {"manual": 1}):
            self.assertIsNone(scanned_area.measure([{**photo, **change}]))
        self.assertIsNone(scanned_area.measure([photo]).percent)

    def test_spots_group_neighbours_and_skip_rejected(self):
        spots = scanned_area.affected_spots([detection(1, 29.9652), detection(2, 29.96521, review="verified", conf=0.8),
                                         detection(3, 29.9654), detection(4, 29.9652, name="Stripe Rust"),
                                         detection(5, 29.9651, review="false_positive"), detection(6, 29.9651, name="Healthy"),
                                         detection(7, None)])
        self.assertEqual(len(spots), 4)
        self.assertEqual((spots[0]["photos"], spots[0]["verified"]), (2, True))

    def test_report_only_reassures_when_detection_ran(self):
        self.assertEqual(scanned_area.detection_coverage(["running", "running"]), "full")
        self.assertEqual(scanned_area.detection_coverage(["running", "paused"]), "partial")
        self.assertEqual(scanned_area.detection_coverage(["disabled"]), "off")
        self.assertEqual(scanned_area.detection_coverage([None]), "unknown")
        dark, good = ({"detection_state": "running", "camera_settings": {"light": light}} for light in ("too dark", "good"))
        self.assertEqual(scanned_area.detection_coverage([scanned_area.checking_state(h) for h in (dark, dark, {"detection_state": "running"})]), "dark")
        self.assertEqual(scanned_area.detection_coverage([scanned_area.checking_state(h) for h in (dark, good)]), "partial")
        self.assertEqual(scanned_area.detection_coverage([scanned_area.checking_state(h) for h in (good, good)]), "full")
        self.assertEqual(farmer_report.result_message([], "full")[0], "No disease spots found")
        for state in ("partial", "dark", "off", "unknown"):
            self.assertNotIn("No disease", " ".join(farmer_report.result_message([], state)))

    def test_pdf_builds_with_many_spots_and_with_nothing(self):
        spots = scanned_area.affected_spots([detection(i, 29.9650 + i * 1e-4) for i in range(60)])
        cover = scanned_area.measure(survey_photos(self.plan), self.plan["field_poly"])
        common = {"mission_id": "M1", "crop": "Wheat", "thumb_dir": Path(TMP.name)}
        self.assertTrue(farmer_report.build(field_name="\u0930\u093e\u092e", flown_at=NOW, cover=cover, spots=spots,
                                            detection="full", **common).startswith(b"%PDF"))
        self.assertTrue(farmer_report.build(field_name="", flown_at=None, cover=None, spots=[], detection="off",
                                            **common).startswith(b"%PDF"))


class AccountTests(unittest.TestCase):
    def test_changing_the_password_signs_out_other_browsers(self):
        db.init_db()
        user_accounts.ensure_tables()
        self.assertTrue(user_accounts.register("pilot", "first-pass")[0])
        self.assertTrue(user_accounts.register("other", "other-pass")[0])
        here, elsewhere, other = (user_accounts.create_session(u) for u in ("pilot", "pilot", "other"))
        for current, new in (("wrong-pass", "second-pass"), ("first-pass", "short"), ("first-pass", "first-pass")):
            self.assertFalse(user_accounts.change_password("pilot", current, new, here)[0])
        self.assertEqual(user_accounts.session_user(elsewhere), "pilot")
        self.assertTrue(user_accounts.change_password("pilot", "first-pass", "second-pass", here)[0])
        self.assertFalse(user_accounts.verify("pilot", "first-pass"))
        self.assertTrue(user_accounts.verify("pilot", "second-pass"))
        self.assertEqual([user_accounts.session_user(t) for t in (here, elsewhere, other)], ["pilot", None, "other"])


if __name__ == "__main__":
    unittest.main()
