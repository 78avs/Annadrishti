"""Pi camera capture, geotagging, inference, and dashboard detection events."""
from __future__ import annotations

import base64
import json
import logging
import math
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import cv2

from .camera_settings import DEFAULTS, CameraControl, judge_light, validate_settings
from .settings import Settings
from .mission_builder import survey_range
from .local_database import EdgeStore, utc_now
from .disease_detector import check_tiles, is_problem, mark

LOG = logging.getLogger("agridrone.camera")
# Slightly wider than ArduCopter's default 2 m waypoint radius.
PREVIEW_WIDTH, PREVIEW_QUALITY = 960, 80
FIRST_WAYPOINT_RADIUS_M = 3.0


def _distance_m(a: tuple[float, float], b: tuple[float, float]) -> float:
    radius = 6_371_000.0
    lat1, lat2 = math.radians(a[0]), math.radians(b[0])
    dlat, dlon = lat2 - lat1, math.radians(b[1] - a[1])
    value = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 2 * radius * math.asin(min(1.0, math.sqrt(value)))


class CameraPipeline:
    def __init__(self, settings: Settings, store: EdgeStore,
                 telemetry: Callable[[], dict[str, Any] | None],
                 active_mission: Callable[[], tuple[str, dict[str, Any]] | None],
                 emit: Callable[[str, str, dict[str, Any]], None]) -> None:
        self.settings, self.store = settings, store
        self.telemetry, self.active_mission, self.emit = telemetry, active_mission, emit
        self.stop_event = threading.Event()
        self.manual_event = threading.Event()
        self.test_event = threading.Event()
        self.send_preview: Callable[[dict[str, Any]], None] = lambda preview: None
        self.parts_loaded = threading.Event()
        self.inference_paused = threading.Event()
        self.thread: threading.Thread | None = None
        self.inference_thread: threading.Thread | None = None
        self.camera = None
        self.classifier = None
        self.archive = None
        self._last_capture_mono = 0.0
        self._last_position: tuple[float, float] | None = None
        self._last_capture_mission = ""
        self._capture_times: deque[float] = deque(maxlen=30)
        self._inference_times: deque[float] = deque(maxlen=60)
        self.last_latency_ms: float | None = None
        self.last_error: str | None = None
        self.detection_error: str | None = None
        self._survey: tuple[str, tuple[int, int] | None] = ("", None)
        self.control = CameraControl(settings.along_track_fov_deg, settings.camera_height)
        self.wanted_settings = self._saved_settings()
        self.control.settings = self.wanted_settings
        self.settings_changed = threading.Event()
        self._light: dict[str, Any] = {}

    def start(self) -> None:
        self.thread = threading.Thread(target=self._run, name="camera", daemon=True)
        self.thread.start()
        # Separate, so checking a photo never delays taking the next one.
        self.inference_thread = threading.Thread(target=self._run_inference, name="inference", daemon=True)
        self.inference_thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        for thread in (self.thread, self.inference_thread):
            if thread:
                thread.join(timeout=10)

    @property
    def ready(self) -> bool:
        return self.camera is not None

    def camera_settings(self) -> dict[str, Any]:
        """The real settings behind the latest photo: size, shutter, gain and sensor area."""
        return {**(getattr(self.camera, "last_settings", None) or {}), **self._light}

    def _saved_settings(self) -> dict[str, Any]:
        try:
            return validate_settings(self.store.load_setting("camera") or DEFAULTS)
        except ValueError:
            LOG.warning("Saved camera settings are not valid; using automatic")
            return dict(DEFAULTS)

    def change_settings(self, value: Any, armed: bool) -> None:
        settings = validate_settings(value)
        if armed:
            raise ValueError("Camera settings cannot change while the drone is armed")
        self.store.save_setting("camera", settings)
        self.wanted_settings = settings
        self.settings_changed.set()

    def _lock_camera(self, plan: dict[str, Any] | None) -> None:
        first = (plan or {}).get("waypoints", [{}])[0]
        fixed = self.control.lock(float(first.get("alt", 4.0)), float(first.get("speed", 2.0)))
        LOG.info("Camera locked: shutter %s us, gain %s", fixed.get("ExposureTime", "automatic"), fixed.get("AnalogueGain", "automatic"))

    def detection_state(self) -> str:
        if not self.settings.inference_enabled:
            return "disabled"
        if self.classifier is None:
            return "unavailable"
        return "paused" if self.inference_paused.is_set() else "running"

    def request_test_photo(self) -> None:
        if not self.ready:
            raise RuntimeError(f"Camera is not ready: {self.last_error or 'still starting'}")
        self.test_event.set()

    def request_snapshot(self) -> None:
        if not self.ready:
            raise RuntimeError(f"Camera is not ready: {self.last_error or 'still starting'}")
        self.manual_event.set()

    def pause(self) -> None:
        self.inference_paused.set()

    def resume(self) -> None:
        self.inference_paused.clear()

    def _load_parts(self) -> None:
        from raspberry_pi.camera.pi_camera import PiCamera
        from raspberry_pi.camera.photo_archive import ImageArchive
        from raspberry_pi.camera.model_runner import TFLiteClassifier

        self.camera = PiCamera(self.settings.camera_width, self.settings.camera_height, self.settings.camera_fps)
        self.control.use(self.camera)
        self.archive = ImageArchive(self.settings.data_dir / "images", image_format="jpg", jpeg_quality=92)
        if self.settings.inference_enabled:
            try:
                self.classifier = TFLiteClassifier(str(self.settings.model_path), str(self.settings.labels_path))
            except Exception as exc:
                self.detection_error = f"Inference unavailable: {exc}"
                LOG.exception("TFLite classifier unavailable; images will still be archived")
        else:
            self.detection_error = "Inference disabled until a crop-appropriate model and labels are configured."
        self.last_error = None
        self.parts_loaded.set()

    def _spacing(self, altitude_m: float) -> float:
        footprint = 2.0 * max(0.2, altitude_m) * math.tan(math.radians(self.settings.along_track_fov_deg / 2.0))
        return footprint * (1.0 - self.settings.overlap_fraction)

    def _on_survey(self, state: dict[str, Any], plan: dict[str, Any]) -> bool:
        """True from arrival at the first field waypoint until the return leg starts."""
        seq = state.get("mission_seq")
        if not state.get("armed") or str(state.get("mode")).upper() != "AUTO" or seq is None:
            return False
        digest = str(plan.get("sha256"))
        if self._survey[0] != digest:
            # A plan stored by an older version has no profile and cannot be mapped.
            self._survey = (digest, survey_range(plan) if "profile" in plan else None)
        if self._survey[1] is None:
            return False
        first, returning = self._survey[1]
        if seq != first:
            return first < seq < returning
        if state.get("lat") is None or state.get("lon") is None:
            return False
        target = plan["waypoints"][0]
        here = (float(state["lat"]), float(state["lon"]))
        return _distance_m(here, (float(target["lat"]), float(target["lon"]))) <= FIRST_WAYPOINT_RADIUS_M

    def _test_photo(self) -> None:
        """Send one preview to the dashboard. Nothing is written on the Pi."""
        frame = self.camera.read(timeout=2.0)
        if frame is None:
            raise RuntimeError("Camera returned no frame")
        self._light = judge_light(frame)
        self.send_preview({"ts_utc": utc_now(), "camera_settings": self.camera_settings(),
                           "image_b64": self._thumbnail(frame, PREVIEW_WIDTH, PREVIEW_QUALITY)})

    def _thumbnail(self, frame: Any, width: int = 0, quality: int = 0) -> str:
        width = width or self.settings.thumbnail_width
        height = max(1, round(frame.shape[0] * width / frame.shape[1]))
        image = cv2.resize(frame, (width, height), interpolation=cv2.INTER_AREA)
        ok, encoded = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, quality or self.settings.thumbnail_quality])
        if not ok:
            raise OSError("Could not encode thumbnail")
        return base64.b64encode(encoded.tobytes()).decode("ascii")

    def _capture_due(self, state: dict[str, Any], mission_id: str) -> bool:
        if mission_id != self._last_capture_mission:
            self._last_capture_mission = mission_id
            self._last_capture_mono = 0.0
            self._last_position = None
        if not state.get("gps_valid") or not state.get("ts_utc"):
            return False
        current = (float(state["lat"]), float(state["lon"]))
        spacing = self._spacing(float(state.get("alt_m") or 0))
        if self._last_capture_mono <= 0:
            return True
        if self._last_position is not None and _distance_m(self._last_position, current) >= spacing:
            return True
        speed = max(0.2, float(state.get("speed_ms") or 0.0))
        return time.monotonic() - self._last_capture_mono >= spacing / speed

    def _capture(self, mission_id: str, state: dict[str, Any] | None, manual: bool) -> None:
        if self.camera is None or self.archive is None:
            raise RuntimeError("Camera is not ready")
        frame = self.camera.read(timeout=2.0)
        if frame is None:
            raise RuntimeError("Camera returned no frame")
        captured_at = datetime.now(timezone.utc)
        self._light = judge_light(frame)
        telemetry_match = None
        if state and state.get("gps_valid") and state.get("ts_utc"):
            age = abs((captured_at - datetime.fromisoformat(state["ts_utc"].replace("Z", "+00:00"))).total_seconds())
            from raspberry_pi.camera.photo_location import TelemetrySample, TelemetryMatch
            sample = TelemetrySample(captured_at=datetime.fromisoformat(state["ts_utc"].replace("Z", "+00:00")),
                                     latitude=state.get("lat"), longitude=state.get("lon"),
                                     relative_altitude=state.get("alt_m"), yaw=state.get("heading_deg"))
            telemetry_match = TelemetryMatch("fresh" if age <= self.settings.telemetry_max_age_s else "stale", sample, age)
        record = self.archive.capture(frame, mission_id=mission_id, captured_at=captured_at,
                                      telemetry=telemetry_match,
                                      camera_parameters={"along_track_fov_deg": self.settings.along_track_fov_deg,
                                                         "overlap_fraction": self.settings.overlap_fraction,
                                                         "manual": manual, **self.camera_settings()})
        self.store.save_capture(record.image_id, mission_id, str(record.image_path), record.metadata)
        meta = record.metadata
        photo = {"image_id": record.image_id, "mission_id": mission_id, "ts_utc": meta["timestamp"],
                 "lat": meta.get("latitude"), "lon": meta.get("longitude"), "alt_m": meta.get("relative_altitude"),
                 "manual": manual, "size_bytes": record.image_path.stat().st_size}
        if manual:
            photo["thumb_b64"] = self._thumbnail(frame)
        self.emit("drone/s500/photo", f"photo:{record.image_id}", photo)
        self._last_capture_mono = time.monotonic()
        self._last_capture_mission = mission_id
        if state and state.get("gps_valid"):
            self._last_position = (float(state["lat"]), float(state["lon"]))
        self._capture_times.append(self._last_capture_mono)
        LOG.info("Archived %s (%s)", record.image_id, "manual" if manual else "scheduled")

    def _infer_one(self) -> bool:
        row = self.store.next_capture()
        if row is None:
            return False
        if self.classifier is None:
            self.store.finish_capture(row["image_id"], None, self.detection_error or "Model unavailable")
            return True
        started = time.perf_counter()
        try:
            frame = cv2.imread(row["image_path"], cv2.IMREAD_COLOR)
            if frame is None:
                raise OSError(f"Could not read captured image {row['image_path']}")
            if judge_light(frame)["light"] == "too dark":
                # The model calls dark pictures healthy, so its answer would be misleading.
                self.archive.update_metadata(Path(row["image_path"]).with_suffix(".json"), processing_status="too_dark")
                self.store.finish_capture(row["image_id"], None, "Too dark to check")
                return True
            if self.settings.detection_tile_px:
                prediction = check_tiles(self.classifier, frame, self.settings.detection_tile_px,
                                         self.settings.confidence_threshold, self.settings.detection_min_tiles)
            else:
                prediction = self.classifier.predict(frame)
                prediction["problem"] = (is_problem(str(prediction["label"]))
                                         and float(prediction["confidence"]) >= self.settings.confidence_threshold)
            self.last_latency_ms = (time.perf_counter() - started) * 1000.0
            self._inference_times.append(time.monotonic())
            meta = json.loads(row["metadata"])
            label = str(prediction["label"])
            confidence = float(prediction["confidence"])
            self.archive.update_metadata(Path(row["image_path"]).with_suffix(".json"),
                                         prediction_label=label, prediction_confidence=confidence,
                                         processing_status="inferred", inference_timestamp=utc_now(),
                                         inference_latency_ms=self.last_latency_ms,
                                         tile_counts=prediction.get("counts"))
            if prediction["problem"]:
                thumbnail = self._thumbnail(mark(frame, prediction.get("boxes", [])))
                seq = self.store.capture_sequence(row["image_id"], row["mission_id"])
                event = {"event_id": f"detection:{row['mission_id']}:{seq}",
                         "mission_id": row["mission_id"], "seq": seq,
                         "ts_utc": meta["timestamp"], "lat": meta.get("latitude"),
                         "lon": meta.get("longitude"), "alt_m": meta.get("relative_altitude"),
                         "class_name": label.replace("___", " ").replace("__", " ").replace("_", " "),
                         "conf": confidence, "model_ver": self.settings.model_path.stem,
                         "image_id": row["image_id"],
                         "thumb_b64": thumbnail}
                self.emit("drone/s500/detection", event["event_id"], event)
            self.store.finish_capture(row["image_id"], self.last_latency_ms)
        except Exception as exc:
            self.store.finish_capture(row["image_id"], (time.perf_counter() - started) * 1000.0, str(exc))
            LOG.exception("Inference failed for image %s", row["image_id"])
        return True

    def _run_inference(self) -> None:
        while not self.stop_event.is_set():
            worked = False
            try:
                # Wait until the camera and model have loaded, so early photos are not marked as failed.
                if self.parts_loaded.is_set() and not self.inference_paused.is_set():
                    worked = self._infer_one()
            except Exception:
                LOG.exception("Detection error; will retry")
            self.stop_event.wait(0.02 if worked else 0.3)

    def _run(self) -> None:
        try:
            while not self.stop_event.is_set():
                try:
                    if self.camera is None:
                        self._load_parts()
                    mission = self.active_mission()
                    state = self.telemetry()
                    manual = self.manual_event.is_set()
                    if manual:
                        self.manual_event.clear()
                    test = self.test_event.is_set()
                    if test:
                        self.test_event.clear()
                    mission_id = mission[0] if mission else "MANUAL-" + datetime.now(timezone.utc).strftime("%Y%m%d")
                    state_fresh = bool(state and state.get("ts_utc") and
                                       0 <= (datetime.now(timezone.utc) - datetime.fromisoformat(
                                           state["ts_utc"].replace("Z", "+00:00"))).total_seconds()
                                       <= self.settings.telemetry_max_age_s)
                    if self.control.locked and state_fresh and not state.get("armed"):
                        self.control.release()
                    if self.settings_changed.is_set() and not self.control.locked:
                        self.settings_changed.clear()
                        self.control.change(self.wanted_settings)
                    surveying = bool(mission and state_fresh and self._on_survey(state, mission[1]))
                    borrowed = (manual or test) and not surveying and not self.control.locked
                    if (surveying or borrowed) and not self.control.locked:
                        # A single photo uses the settings a mission would, so it shows what to expect.
                        self._lock_camera(mission[1] if mission else None)
                        state = self.telemetry() or state
                    try:
                        if test:
                            self._test_photo()
                        if manual or (surveying and self._capture_due(state, mission_id)):
                            self._capture(mission_id, state if state_fresh else None, manual)
                    finally:
                        if borrowed:
                            self.control.release()
                    self.stop_event.wait(0.2)
                except Exception as exc:
                    self.last_error = str(exc)
                    LOG.exception("Camera pipeline error; will retry initialization")
                    if self.camera:
                        try:
                            self.camera.release()
                        except Exception:
                            LOG.exception("Could not release failed camera")
                    self.camera = None
                    self.stop_event.wait(5)
        finally:
            if self.camera:
                try:
                    self.camera.release()
                except Exception:
                    LOG.exception("Camera shutdown failed")

    def fps(self) -> float:
        if len(self._inference_times) < 2:
            return 0.0
        span = self._inference_times[-1] - self._inference_times[0]
        return (len(self._inference_times) - 1) / span if span > 0 else 0.0
