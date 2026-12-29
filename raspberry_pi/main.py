"""AgriDrone Pi agent: MAVLink telemetry, edge capture, MQTT commands and sync."""
from __future__ import annotations

import json
import logging
import os
import queue
import signal
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any

import paho.mqtt.client as mqtt

from .capture_and_detect import CameraPipeline
from .settings import Settings
from .pixhawk_link import FlightLink
from .mission_builder import FENCE_ACTIONS, MAX_ALTITUDE_M, plan_sha256, validate_profile
from .photo_sender import PhotoSender
from .local_database import EdgeStore, utc_now

LOG = logging.getLogger("agridrone.pi")
PREFIX = "drone/s500"
LIVE_TOPICS = {f"{PREFIX}/telemetry", f"{PREFIX}/health"}


def _inside(point: dict[str, Any], polygon: list[dict[str, Any]]) -> bool:
    x, y = float(point["lon"]), float(point["lat"])
    vertices = [(float(item["lon"]), float(item["lat"])) for item in polygon]
    if len(vertices) > 1 and vertices[0] == vertices[-1]:
        vertices.pop()
    inside = False
    previous = vertices[-1]
    for current in vertices:
        x1, y1 = previous
        x2, y2 = current
        if ((y1 > y) != (y2 > y)) and x < (x2 - x1) * (y - y1) / ((y2 - y1) or 1e-30) + x1:
            inside = not inside
        previous = current
    return inside


def validate_plan(payload: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    mission_id = str(payload.get("mission_id", "")).strip()
    if not mission_id or len(mission_id) > 96:
        raise ValueError("mission_id is missing or too long")
    if "profile" not in payload:
        raise ValueError("Mission has no takeoff and landing steps; update the dashboard and create it again")
    if payload.get("sha256") != plan_sha256(payload):
        raise ValueError("Mission SHA-256 does not match the received plan")
    home = payload["home"]
    if not (-90 <= float(home["lat"]) <= 90 and -180 <= float(home["lon"]) <= 180):
        raise ValueError("Home coordinate is invalid")
    validate_profile(payload["profile"])
    waypoints = payload["waypoints"]
    if not isinstance(waypoints, list) or not 2 <= len(waypoints) <= 2000:
        raise ValueError("Mission must contain 2 to 2000 waypoints")
    for expected, waypoint in enumerate(waypoints, 1):
        if int(waypoint.get("seq", -1)) != expected:
            raise ValueError("Waypoint sequence must be contiguous starting at 1")
        if not (-90 <= float(waypoint["lat"]) <= 90 and -180 <= float(waypoint["lon"]) <= 180):
            raise ValueError(f"Waypoint {expected} has invalid coordinates")
        if not (0 < float(waypoint["alt"]) <= MAX_ALTITUDE_M):
            raise ValueError(f"Waypoint {expected} altitude must be between 0 and 120 m")
        if not (0 < float(waypoint["speed"]) <= 20):
            raise ValueError(f"Waypoint {expected} speed must be between 0 and 20 m/s")
    last = waypoints[-1]
    if last.get("kind") != "home_return" or any(abs(float(last[k]) - float(home[k])) > 1e-7 for k in ("lat", "lon")):
        raise ValueError("Mission must end by returning to the takeoff point")
    fence = payload["fence_poly"]
    if not isinstance(fence, list) or not 4 <= len(fence) <= 71:
        raise ValueError("Geofence must contain 3 to 70 vertices plus optional closing point")
    for point in fence:
        if not (-90 <= float(point["lat"]) <= 90 and -180 <= float(point["lon"]) <= 180):
            raise ValueError("Geofence contains an invalid coordinate")
    if not _inside(home, fence):
        raise ValueError("Home point must be inside the uploaded geofence")
    if any(not _inside(point, fence) for point in waypoints):
        raise ValueError("Every mission waypoint must be inside the uploaded geofence")
    if payload.get("fence_action") not in FENCE_ACTIONS:
        raise ValueError("Unsupported fence action")
    return mission_id, {key: payload[key] for key in ("home", "fence_poly", "fence_action", "profile", "waypoints", "sha256")}


class PiAgent:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        settings.validate()
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        self.store = EdgeStore(settings.data_dir / "edge.sqlite3")
        self.store.recover_processing()
        self.pending_plans: dict[str, dict[str, Any]] = {}
        self.plan_lock = threading.Lock()
        self.incoming: queue.Queue[tuple[str, dict[str, Any]]] = queue.Queue()
        self.stop_event = threading.Event()
        self.connected = threading.Event()
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                                  client_id="s500-rpi-edge-" + str(uuid.uuid4())[:8],
                                  reconnect_on_failure=True)
        if settings.mqtt_username:
            self.client.username_pw_set(settings.mqtt_username, settings.mqtt_password)
        if settings.mqtt_tls:
            self.client.tls_set(ca_certs=settings.mqtt_ca or None)
            self.client.tls_insecure_set(False)
        self.client.will_set(f"{PREFIX}/status", "OFFLINE", qos=1, retain=True)
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.on_message = self._on_message
        self.client.reconnect_delay_set(1, 30)
        self.flight = FlightLink(settings.mavlink_endpoint, settings.mavlink_baud,
                                 self.emit, self._mission_ack,
                                 settings.flight_stack, settings.mission_upload_enabled)
        self.flight.set_mission_id(settings.mission_id)
        saved_mission = self.store.load_mission()
        if saved_mission:
            self.flight.set_mission_id(saved_mission[0])
        self.camera = CameraPipeline(settings, self.store, self.flight.snapshot,
                                     self.store.load_mission, self.emit)
        self.camera.send_preview = self._publish_preview
        self.photos = PhotoSender(self.store, self._publish_photo)
        self._last_health = 0.0
        self._last_telemetry_state = "OFFLINE"
        self._last_log = 0.0

    def _on_connect(self, client, userdata, flags, reason_code, properties) -> None:
        if reason_code.is_failure:
            LOG.error("MQTT broker rejected connection: %s", reason_code)
            return
        self.connected.set()
        client.subscribe([(f"{PREFIX}/cmd", 1), (f"{PREFIX}/mission/upload", 1)])
        client.publish(f"{PREFIX}/status", "ONLINE", qos=1, retain=True)
        LOG.info("Connected to MQTT broker %s:%s", self.settings.mqtt_host, self.settings.mqtt_port)

    def _on_disconnect(self, client, userdata, disconnect_flags, reason_code, properties) -> None:
        self.connected.clear()
        LOG.warning("MQTT disconnected (%s); queued events remain on disk", reason_code)

    def _on_message(self, client, userdata, message) -> None:
        try:
            payload = json.loads(message.payload.decode("utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("payload must be a JSON object")
            self.incoming.put((message.topic, payload))
        except Exception:
            LOG.exception("Rejected invalid message on %s", message.topic)

    def emit(self, topic: str, event_id: str, payload: dict[str, Any]) -> None:
        self.store.enqueue(event_id, topic, payload)

    def _mission_ack(self, payload: dict[str, Any]) -> None:
        plan = None
        if payload.get("status") in {"UPLOADED", "FAILED"}:
            with self.plan_lock:
                plan = self.pending_plans.pop(payload["mission_id"], None)
        if plan and payload.get("status") == "UPLOADED":
            self.store.save_mission(payload["mission_id"], plan)
            self.flight.set_mission_id(payload["mission_id"])
        if payload.get("fc_mission_invalid"):
            self.store.clear_mission()
            self.flight.set_mission_id(self.settings.mission_id)
        self.emit(f"{PREFIX}/mission/ack", f"mission-ack:{payload['mission_id']}:{uuid.uuid4()}",
                  {"ts_utc": utc_now(), **payload})

    def _command_ack(self, command_id: str, command: str, status: str, message: str) -> None:
        payload = {"command_id": command_id, "command": command, "status": status,
                   "message": message, "ts_utc": utc_now()}
        self.emit(f"{PREFIX}/cmd/ack", f"cmd-ack:{command_id}", payload)

    def _handle_command(self, payload: dict[str, Any]) -> None:
        command_id = str(payload.get("command_id", "")).strip()
        command = str(payload.get("command", "")).strip()
        if not command_id:
            LOG.warning("Ignoring command without command_id")
            return
        previous = self.store.command_result(command_id)
        if previous:
            self._command_ack(command_id, previous["command"], previous["status"], previous["message"])
            return
        try:
            if command == "pause_inference":
                self.camera.pause(); message = "Detection paused; photos are still being saved on the Pi."
            elif command == "resume_inference":
                if not self.settings.inference_enabled:
                    raise ValueError("Inference is disabled in Pi settings until a crop-appropriate model is configured")
                self.camera.resume(); message = "Detection resumed; photos saved while paused will be checked too."
            elif command == "test_photo":
                self.camera.request_test_photo(); message = "Test photo requested; it is not saved."
            elif command == "manual_snapshot":
                self.camera.request_snapshot(); message = "Manual snapshot queued."
            elif command == "camera_settings":
                state = self.flight.snapshot()
                self.camera.change_settings(payload.get("settings"), armed=bool(state and state.get("armed")))
                message = "Camera settings saved on the Pi."
            elif command == "send_photos":
                count = self.photos.request(payload.get("image_ids")); message = f"Sending {count} photo(s)."
            elif command == "flush_queue":
                self.store.flush_pending(); message = "Pending MQTT events are being retried."
            else:
                raise ValueError(f"Unsupported edge command: {command}")
            status = "ACCEPTED"
        except Exception as exc:
            status, message = "FAILED", str(exc)
        self.store.save_command_result(command_id, command, status, message)
        self._command_ack(command_id, command, status, message)

    def _handle_plan(self, payload: dict[str, Any]) -> None:
        mission_id = str(payload.get("mission_id", "unknown"))
        try:
            mission_id, plan = validate_plan(payload)
            with self.plan_lock:
                self.pending_plans[mission_id] = plan
            self._mission_ack({"mission_id": mission_id, "status": "PENDING", "wp_count": len(plan["waypoints"]),
                               "error": "Plan validated; waiting for disarmed FC upload", "sha256": plan["sha256"]})
            self.flight.submit_plan(mission_id, plan)
            LOG.info("Mission %s passed hash and geometry checks; FC transfer queued", mission_id)
        except Exception as exc:
            self._mission_ack({"mission_id": mission_id, "status": "FAILED", "wp_count": 0,
                               "error": str(exc), "sha256": payload.get("sha256")})

    def _handle_incoming(self) -> None:
        while True:
            try:
                topic, payload = self.incoming.get_nowait()
            except queue.Empty:
                return
            if topic == f"{PREFIX}/cmd":
                self._handle_command(payload)
            elif topic == f"{PREFIX}/mission/upload":
                self._handle_plan(payload)

    def _health_payload(self) -> dict[str, Any]:
        temp = None
        thermal = "/sys/class/thermal/thermal_zone0/temp"
        try:
            temp = int(open(thermal, encoding="ascii").read().strip()) / 1000.0
        except (OSError, ValueError):
            pass
        load = None
        try:
            load = min(100.0, os.getloadavg()[0] / max(1, os.cpu_count() or 1) * 100.0)
        except (AttributeError, OSError):
            pass
        throttled = None
        try:
            import subprocess
            result = subprocess.run(["vcgencmd", "get_throttled"], capture_output=True, text=True, timeout=1)
            if result.returncode == 0:
                throttled = result.stdout.strip().split("=", 1)[-1] != "0x0"
        except (FileNotFoundError, subprocess.TimeoutExpired):
            pass
        mission = self.store.load_mission()
        return {"ts_utc": utc_now(), "cpu_temp_c": temp, "cpu_load_pct": load,
                "throttled": throttled, "rssi_dbm": None,
                "fps": self.camera.fps(), "infer_ms": self.camera.last_latency_ms,
                "queue_depth": self.store.queue_depth(), "sd_free_gb": self._disk_free_gb(),
                "camera_ok": self.camera.ready, "camera_error": self.camera.last_error,
                "camera_settings": self.camera.camera_settings(),
                "camera_config": self.camera.wanted_settings, "camera_locked": self.camera.control.locked,
                "detection_state": self.camera.detection_state(),
                "loaded_mission_id": mission[0] if mission else None,
                "loaded_mission_sha256": mission[1].get("sha256") if mission else None,
                "loaded_mission_home": mission[1].get("home") if mission else None}

    def _disk_free_gb(self) -> float | None:
        try:
            import shutil
            return round(shutil.disk_usage(self.settings.data_dir).free / (1024 ** 3), 2)
        except OSError:
            return None

    def _publish_preview(self, payload: dict[str, Any]) -> None:
        # Live only: a preview that cannot be sent now is dropped.
        if self.connected.is_set():
            self.client.publish(f"{PREFIX}/photo/preview", json.dumps(payload, separators=(",", ":")), qos=0)

    def _publish_photo(self, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, separators=(",", ":"))
        for _ in range(3):
            if self.connected.is_set():
                info = self.client.publish(f"{PREFIX}/photo/data", body, qos=1)
                if info.rc == mqtt.MQTT_ERR_SUCCESS:
                    info.wait_for_publish(timeout=10)
                    if info.is_published():
                        return
            if self.stop_event.wait(2):
                break
        raise TimeoutError("The connection dropped during the photo transfer")

    def _publish_one(self) -> None:
        if not self.connected.is_set():
            return
        row = self.store.claim()
        if row is None:
            return
        try:
            # The broker holds QoS 1 messages for a disconnected PC. Keep that space for
            # results and photos, not for readings that are out of date a second later.
            qos = 0 if row["topic"] in LIVE_TOPICS else 1
            info = self.client.publish(row["topic"], row["payload"], qos=qos, retain=False)
            if info.rc != mqtt.MQTT_ERR_SUCCESS:
                raise RuntimeError(f"MQTT publish returned {info.rc}")
            info.wait_for_publish(timeout=10)
            if not info.is_published():
                raise TimeoutError("MQTT QoS 1 acknowledgement timed out")
            self.store.delivered(row["event_id"])
        except Exception as exc:
            self.store.retry(row["event_id"], str(exc), min(60, 2 + int(row["attempts"] or 0) * 2))
            LOG.warning("MQTT event %s will retry: %s", row["event_id"], exc)

    def run(self) -> None:
        self.client.connect_async(self.settings.mqtt_host, self.settings.mqtt_port, keepalive=30)
        self.client.loop_start()
        self.flight.start()
        self.camera.start()
        self.photos.start()
        try:
            while not self.stop_event.wait(0.1):
                self._handle_incoming()
                self._publish_one()
                now = time.monotonic()
                if now - self._last_health >= 5:
                    self.emit(f"{PREFIX}/health", f"health:{uuid.uuid4()}", self._health_payload())
                    if self.connected.is_set():
                        self.client.publish(f"{PREFIX}/status", "ONLINE", qos=0, retain=True)
                    self._last_health = now
                state = self.flight.snapshot()
                link_state = "ONLINE" if state else "OFFLINE"
                if link_state != self._last_telemetry_state:
                    LOG.info("Pixhawk telemetry %s", link_state)
                    self._last_telemetry_state = link_state
                if now - self._last_log >= 60:
                    LOG.info("Runtime: mqtt=%s mavlink=%s queue=%s", self.connected.is_set(), bool(state), self.store.queue_depth())
                    self._last_log = now
        finally:
            self.stop_event.set()
            self.photos.stop()
            self.camera.stop()
            self.flight.stop()
            self.client.publish(f"{PREFIX}/status", "OFFLINE", qos=1, retain=True)
            self.client.disconnect()
            self.client.loop_stop()


def main() -> int:
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = Settings.load()
    agent = PiAgent(settings)
    signal.signal(signal.SIGTERM, lambda *_: agent.stop_event.set())
    signal.signal(signal.SIGINT, lambda *_: agent.stop_event.set())
    agent.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
