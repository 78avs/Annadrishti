"""Read-only MAVLink telemetry and disarmed mission/fence transfer worker."""
from __future__ import annotations

import logging
import queue
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable

from .mission_builder import DO_CHANGE_SPEED, NAV_LOITER_TIME, NAV_WAYPOINT, build_items

LOG = logging.getLogger("agridrone.flight")

# ArduPilot sends only heartbeats on a link until a companion asks for more.
STREAM_HZ = {"GLOBAL_POSITION_INT": 5, "GPS_RAW_INT": 2, "VFR_HUD": 2, "SYS_STATUS": 1,
             "EXTENDED_SYS_STATE": 1, "MISSION_CURRENT": 5}
STREAM_RETRY_S = 5.0


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class FlightLink:
    def __init__(self, endpoint: str, baud: int,
                 emit: Callable[[str, str, dict[str, Any]], None],
                 mission_ack: Callable[[dict[str, Any]], None],
                 flight_stack: str, upload_enabled: bool) -> None:
        self.endpoint, self.baud, self.emit = endpoint, baud, emit
        self.mission_ack = mission_ack
        self.flight_stack, self.upload_enabled = flight_stack, upload_enabled
        self.lock = threading.RLock()
        self.state: dict[str, Any] = {"armed": None, "gps_fix": 0, "sats": 0, "gps_valid": False,
                                      "lat": None, "lon": None, "alt_m": None, "speed_ms": None,
                                      "heading_deg": None, "batt_v": None, "batt_pct": None,
                                      "landed_state": None, "mode": "UNKNOWN", "autopilot": None,
                                      "vehicle_type": None, "mission_seq": None, "prearm_ok": None,
                                      "ts_utc": None}
        self.last_packet = 0.0
        self._last_stream = 0.0
        self._last_stream_request = 0.0
        self.tasks: queue.Queue[tuple[str, dict[str, Any]]] = queue.Queue()
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None
        self.connection = None
        self.mav = None
        self.connected = False
        self.active_mission_id = "unassigned"

    def start(self) -> None:
        self.thread = threading.Thread(target=self._run, name="flight-link", daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=8)

    def snapshot(self) -> dict[str, Any] | None:
        with self.lock:
            if not self.connected or time.monotonic() - self.last_packet > 5:
                return None
            return dict(self.state)

    def submit_plan(self, mission_id: str, plan: dict[str, Any]) -> None:
        self.tasks.put((mission_id, plan))

    def set_mission_id(self, mission_id: str) -> None:
        with self.lock:
            self.active_mission_id = mission_id

    def _update(self, msg: Any) -> None:
        kind = msg.get_type()
        with self.lock:
            self.last_packet = time.monotonic()
            self.state["ts_utc"] = utc_now()
            if kind == "HEARTBEAT" and msg.get_srcSystem() != 255:
                self.state["armed"] = bool(msg.base_mode & self.mavutil.mavlink.MAV_MODE_FLAG_SAFETY_ARMED)
                self.state["autopilot"] = int(msg.autopilot)
                self.state["vehicle_type"] = int(msg.type)
                try:
                    self.state["mode"] = self.mavutil.mode_string_v10(msg)
                except Exception:
                    pass
            elif kind == "GLOBAL_POSITION_INT":
                self.state["lat"], self.state["lon"] = msg.lat / 1e7, msg.lon / 1e7
                self.state["alt_m"] = msg.relative_alt / 1000.0
                self.state["heading_deg"] = None if msg.hdg == 65535 else msg.hdg / 100.0
            elif kind == "GPS_RAW_INT":
                self._last_stream = self.last_packet
                self.state["gps_fix"], self.state["sats"] = int(msg.fix_type), int(msg.satellites_visible)
                self.state["gps_valid"] = msg.fix_type >= 3 and msg.satellites_visible >= 4
            elif kind == "VFR_HUD":
                self.state["speed_ms"] = float(msg.groundspeed)
                if self.state["heading_deg"] is None:
                    self.state["heading_deg"] = float(msg.heading)
            elif kind == "SYS_STATUS":
                self.state["batt_v"] = None if msg.voltage_battery == 65535 else msg.voltage_battery / 1000.0
                self.state["batt_pct"] = None if msg.battery_remaining < 0 else int(msg.battery_remaining)
                prearm = self.mavutil.mavlink.MAV_SYS_STATUS_PREARM_CHECK
                self.state["prearm_ok"] = (bool(msg.onboard_control_sensors_health & prearm)
                                           if msg.onboard_control_sensors_present & prearm else None)
            elif kind == "MISSION_CURRENT":
                self.state["mission_seq"] = int(msg.seq)
            elif kind == "BATTERY_STATUS" and msg.battery_remaining >= 0:
                self.state["batt_pct"] = int(msg.battery_remaining)
            elif kind == "EXTENDED_SYS_STATE":
                self.state["landed_state"] = int(msg.landed_state)

    def _emit_telemetry(self) -> None:
        state = self.snapshot()
        if state is None:
            return
        payload = {key: state.get(key) for key in ("armed", "gps_fix", "sats", "lat", "lon", "alt_m", "speed_ms", "heading_deg", "batt_v", "batt_pct", "landed_state", "mode", "mission_seq", "prearm_ok")}
        payload.update({"mission_id": self._mission_id(), "ts_utc": utc_now(), "gps_valid": state.get("gps_valid")})
        self.emit("drone/s500/telemetry", f"telemetry:{payload['mission_id']}:{payload['ts_utc']}", payload)

    def _request_streams(self) -> None:
        """Ask for the telemetry we use; repeats if it stops, such as after a Pixhawk reboot."""
        now = time.monotonic()
        if now - self._last_stream < STREAM_RETRY_S or now - self._last_stream_request < STREAM_RETRY_S:
            return
        self._last_stream_request = now
        mavlink = self.mavutil.mavlink
        for name, rate in STREAM_HZ.items():
            self.mav.command_long_send(self.connection.target_system, self.connection.target_component,
                                       mavlink.MAV_CMD_SET_MESSAGE_INTERVAL, 0,
                                       getattr(mavlink, f"MAVLINK_MSG_ID_{name}"), 1_000_000 / rate, 0, 0, 0, 0, 0)

    def _mission_id(self) -> str:
        with self.lock:
            return self.active_mission_id

    def _run(self) -> None:
        try:
            from pymavlink import mavutil
            self.mavutil = mavutil
        except ImportError:
            LOG.exception("pymavlink is required for the flight telemetry service")
            return
        next_publish = 0.0
        while not self.stop_event.is_set():
            try:
                LOG.info("Opening MAVLink endpoint %s", self.endpoint)
                self.connection = self.mavutil.mavlink_connection(self.endpoint, baud=self.baud,
                                                                  source_system=255, autoreconnect=False)
                self.mav = self.connection.mav
                heartbeat = self.connection.wait_heartbeat(timeout=8)
                if heartbeat is None:
                    raise TimeoutError("No Pixhawk MAVLink heartbeat")
                with self.lock:
                    self.connected = True
                    self.last_packet = time.monotonic()
                LOG.info("MAVLink heartbeat from system=%s component=%s", self.connection.target_system, self.connection.target_component)
                self._last_stream = self._last_stream_request = -STREAM_RETRY_S
                while not self.stop_event.is_set():
                    self._request_streams()
                    msg = self.connection.recv_match(blocking=True, timeout=0.2)
                    if msg and msg.get_type() != "BAD_DATA":
                        self._update(msg)
                    now = time.monotonic()
                    if now >= next_publish:
                        self._emit_telemetry()
                        next_publish = now + 1.0
                    try:
                        mission_id, plan = self.tasks.get_nowait()
                    except queue.Empty:
                        continue
                    self._handle_plan(mission_id, plan)
            except Exception as exc:
                LOG.warning("MAVLink link unavailable: %s", exc)
            finally:
                with self.lock:
                    self.connected = False
                if self.connection:
                    try:
                        self.connection.close()
                    except Exception:
                        pass
                    self.connection = self.mav = None
            self.stop_event.wait(3)

    def _recv_mission(self, deadline: float, expected_types: tuple[str, ...], mission_type: int) -> Any | None:
        while time.monotonic() < deadline and not self.stop_event.is_set():
            msg = self.connection.recv_match(blocking=True, timeout=min(0.25, max(0.01, deadline - time.monotonic())))
            if not msg or msg.get_type() == "BAD_DATA":
                continue
            kind = msg.get_type()
            if kind == "HEARTBEAT" or kind in {"GLOBAL_POSITION_INT", "GPS_RAW_INT", "SYS_STATUS", "VFR_HUD", "EXTENDED_SYS_STATE", "MISSION_CURRENT"}:
                self._update(msg)
                if kind == "HEARTBEAT" and self.snapshot().get("armed") is True:
                    raise RuntimeError("Vehicle armed during mission transfer; transfer stopped")
                continue
            if kind in expected_types and int(getattr(msg, "mission_type", 0) or 0) == mission_type:
                return msg
        return None

    def _clear(self, mission_type: int, require_ack: bool = False) -> None:
        self.mav.mission_clear_all_send(self.connection.target_system, self.connection.target_component, mission_type)
        ack = self._recv_mission(time.monotonic() + 3, ("MISSION_ACK",), mission_type)
        if ack is None and require_ack:
            raise TimeoutError("Flight controller did not confirm the mission clear")
        if ack is not None and ack.type != self.mavutil.mavlink.MAV_MISSION_ACCEPTED:
            raise RuntimeError(f"Flight controller rejected mission clear: {ack.type}")

    def _transfer(self, items: list[dict[str, Any]], mission_type: int) -> None:
        self._clear(mission_type)
        self.mav.mission_count_send(self.connection.target_system, self.connection.target_component, len(items), mission_type)
        deadline = time.monotonic() + max(30, min(120, len(items) * 1.5))
        sent: set[int] = set()
        while time.monotonic() < deadline:
            msg = self._recv_mission(deadline, ("MISSION_REQUEST_INT", "MISSION_REQUEST", "MISSION_ACK"), mission_type)
            if msg is None:
                break
            if msg.get_type() == "MISSION_ACK":
                if msg.type != self.mavutil.mavlink.MAV_MISSION_ACCEPTED:
                    raise RuntimeError(f"Flight controller rejected mission transfer: {msg.type}")
                if len(sent) == len(items):
                    return
                continue
            seq = int(msg.seq)
            if seq < 0 or seq >= len(items):
                raise RuntimeError(f"Flight controller requested invalid sequence {seq}")
            item = items[seq]
            self.mav.mission_item_int_send(
                self.connection.target_system, self.connection.target_component, seq,
                item["frame"], item["command"], 0, 1,
                item.get("param1", 0.0), item.get("param2", 0.0), item.get("param3", 0.0), item.get("param4", 0.0),
                item["x"], item["y"], item["z"], mission_type)
            sent.add(seq)
        raise TimeoutError("Mission transfer did not receive an accepted acknowledgement")

    @staticmethod
    def _param_name(msg: Any) -> str:
        raw = msg.param_id
        return (raw.decode("ascii", errors="ignore") if isinstance(raw, bytes) else raw).rstrip("\x00")

    def _param_get(self, name: str) -> float:
        for _ in range(3):
            self.mav.param_request_read_send(self.connection.target_system, self.connection.target_component,
                                             name.encode("ascii"), -1)
            deadline = time.monotonic() + 1.5
            while time.monotonic() < deadline:
                msg = self.connection.recv_match(type="PARAM_VALUE", blocking=True, timeout=0.25)
                if msg and self._param_name(msg) == name:
                    return float(msg.param_value)
        raise TimeoutError(f"Could not read {name} from the flight controller")

    def _param_set(self, name: str, value: float, timeout: float = 3.0) -> None:
        self.mav.param_set_send(self.connection.target_system, self.connection.target_component,
                                name.encode("ascii"), float(value), self.mavutil.mavlink.MAV_PARAM_TYPE_REAL32)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            msg = self.connection.recv_match(type="PARAM_VALUE", blocking=True, timeout=0.25)
            if msg and self._param_name(msg) == name:
                if abs(float(msg.param_value) - value) > 0.01:
                    raise RuntimeError(f"Flight controller did not accept {name}={value}")
                return
        raise TimeoutError(f"No parameter acknowledgement for {name}")

    def _check_ready_for_upload(self) -> None:
        if not self.upload_enabled:
            raise RuntimeError("Mission upload is disabled; set MISSION_UPLOAD_ENABLED=true after bench/SITL setup")
        if self.flight_stack != "arducopter":
            raise RuntimeError("Mission upload adapter is configured only for ArduCopter; set FLIGHT_STACK=arducopter after confirming firmware")
        state = self.snapshot()
        if not state or state.get("armed") is not False:
            raise RuntimeError("Mission upload requires fresh disarmed MAVLink telemetry")
        mavlink = self.mavutil.mavlink
        if state.get("autopilot") != mavlink.MAV_AUTOPILOT_ARDUPILOTMEGA:
            raise RuntimeError("Connected flight controller did not identify as ArduPilot")
        if state.get("vehicle_type") not in {mavlink.MAV_TYPE_QUADROTOR, mavlink.MAV_TYPE_HEXAROTOR,
                                             mavlink.MAV_TYPE_OCTOROTOR, mavlink.MAV_TYPE_TRICOPTER,
                                             mavlink.MAV_TYPE_DODECAROTOR}:
            raise RuntimeError("Connected ArduPilot vehicle did not identify as a multicopter")

    @staticmethod
    def _to_int(item: dict[str, Any]) -> dict[str, Any]:
        return {**item, "x": round(item["lat"] * 1e7), "y": round(item["lon"] * 1e7), "z": item["alt"]}

    def _fence_items(self, fence: list[dict[str, Any]]) -> list[dict[str, Any]]:
        coords = list(fence)
        if len(coords) > 3 and all(abs(float(coords[0][k]) - float(coords[-1][k])) < 1e-8 for k in ("lat", "lon")):
            coords.pop()
        if not 3 <= len(coords) <= 70:
            raise ValueError("Geofence must contain 3 to 70 vertices")
        mavlink = self.mavutil.mavlink
        return [self._to_int({"frame": mavlink.MAV_FRAME_GLOBAL,
                              "command": mavlink.MAV_CMD_NAV_FENCE_POLYGON_VERTEX_INCLUSION,
                              "param1": float(len(coords)), "lat": float(p["lat"]), "lon": float(p["lon"]),
                              "alt": 0.0}) for p in coords]

    def _handle_plan(self, mission_id: str, plan: dict[str, Any]) -> None:
        transfer_started = False
        mavlink = self.mavutil.mavlink
        try:
            self._check_ready_for_upload()
            mission_items = [self._to_int(item) for item in build_items(plan)]
            fence_items = self._fence_items(plan["fence_poly"])
            transfer_started = True
            self._transfer(mission_items, mavlink.MAV_MISSION_TYPE_MISSION)
            self._transfer(fence_items, mavlink.MAV_MISSION_TYPE_FENCE)
            self._verify_download(mission_items, mavlink.MAV_MISSION_TYPE_MISSION)
            self._verify_download(fence_items, mavlink.MAV_MISSION_TYPE_FENCE)
            self._param_set("FENCE_ACTION", 1.0 if plan["fence_action"] == "RTL" else 4.0)
            # Preserve any existing altitude/home fence bits and enable polygon fences.
            self._param_set("FENCE_TYPE", int(self._param_get("FENCE_TYPE")) | 4)
            self._param_set("FENCE_ENABLE", 1.0)
            self.mission_ack({"mission_id": mission_id, "status": "UPLOADED", "wp_count": len(plan["waypoints"]),
                              "mission_item_count": len(mission_items), "error": None, "sha256": plan["sha256"]})
        except Exception as exc:
            LOG.exception("Mission upload failed for %s", mission_id)
            error = str(exc)
            if transfer_started:
                # Never leave a partly verified or unfenced mission that Auto mode could fly.
                try:
                    self._clear(mavlink.MAV_MISSION_TYPE_MISSION, require_ack=True)
                    error += ". The mission was cleared from the Pixhawk."
                except Exception:
                    LOG.exception("Could not clear the failed mission")
                    error += ". Do NOT fly: the Pixhawk may hold an incomplete mission."
            self.mission_ack({"mission_id": mission_id, "status": "FAILED", "wp_count": 0, "error": error,
                              "sha256": plan.get("sha256"), "fc_mission_invalid": transfer_started})

    def _verify_download(self, expected: list[dict[str, Any]], mission_type: int) -> None:
        self.mav.mission_request_list_send(self.connection.target_system, self.connection.target_component, mission_type)
        count_msg = self._recv_mission(time.monotonic() + 8, ("MISSION_COUNT",), mission_type)
        if count_msg is None or int(count_msg.count) != len(expected):
            got = "no response" if count_msg is None else str(count_msg.count)
            raise RuntimeError(f"FC read-back count mismatch for mission type {mission_type}: expected {len(expected)}, got {got}")
        for seq, wanted in enumerate(expected):
            self.mav.mission_request_int_send(self.connection.target_system, self.connection.target_component,
                                               seq, mission_type)
            item = self._recv_mission(time.monotonic() + 5, ("MISSION_ITEM_INT", "MISSION_ITEM"), mission_type)
            command = int(wanted["command"])
            if item is None or int(item.seq) != seq or int(item.command) != command:
                raise RuntimeError(f"FC read-back mismatch at sequence {seq}")
            if wanted.get("role") == "home":
                continue  # ArduPilot replaces sequence 0 with its own home position.
            if command == DO_CHANGE_SPEED:
                if abs(float(item.param2) - wanted["param2"]) > 0.1:
                    raise RuntimeError(f"FC read-back speed mismatch at sequence {seq}")
                continue
            scale = 1e7 if item.get_type() == "MISSION_ITEM_INT" else 1.0
            if (abs(float(item.x) / scale - wanted["lat"]) > 1e-6 or abs(float(item.y) / scale - wanted["lon"]) > 1e-6
                    or abs(float(item.z) - wanted["alt"]) > 0.2):
                raise RuntimeError(f"FC read-back coordinate/altitude mismatch at sequence {seq}")
            if command in (NAV_WAYPOINT, NAV_LOITER_TIME) and abs(float(item.param1) - wanted["param1"]) > 0.5:
                raise RuntimeError(f"FC read-back hold time mismatch at sequence {seq}")
