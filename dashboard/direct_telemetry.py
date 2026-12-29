"""Read-only MAVLink telemetry bridge for a serial, UDP, or TCP link."""
from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import time
from datetime import datetime, timezone

import paho.mqtt.client as mqtt
from pymavlink import mavutil
import database as db

HOST = os.getenv("MQTT_HOST", "127.0.0.1")
PORT = int(os.getenv("MQTT_PORT", "1883"))
PREFIX = os.getenv("MQTT_PREFIX", "drone/s500")
USER = os.getenv("MQTT_USERNAME", "")
PASSWORD = os.getenv("MQTT_PASSWORD", "")
RUNNING = True


def stop(*_):
    global RUNNING
    RUNNING = False


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--endpoint", required=True, help="COM port, udpin:host:port, or tcp:host:port")
    parser.add_argument("--baud", type=int, default=57600)
    parser.add_argument("--mission-id", required=True)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    db.init_db()
    db.set_status("system/connection/rf-mavlink", "CONNECTING", utc_now())
    logging.info("Opening telemetry-only MAVLink link %s", args.endpoint)
    connection = mavutil.mavlink_connection(args.endpoint, baud=args.baud, autoreconnect=True)
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="s500-rf-telemetry-bridge")
    if USER:
        client.username_pw_set(USER, PASSWORD)
    client.connect(HOST, PORT, 10)
    client.loop_start()
    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    state = {"armed": None, "mode": "UNKNOWN", "gps_fix": 0, "sats": 0,
             "lat": None, "lon": None, "alt_m": None, "speed_ms": None,
             "heading_deg": None, "batt_v": None, "batt_pct": None,
             "landed_state": None}
    last_publish = 0.0
    last_message = 0.0
    heartbeat_seen = False
    link_state = "CONNECTING"
    try:
        while RUNNING:
            msg = connection.recv_match(blocking=True, timeout=0.25)
            if msg is not None:
                kind = msg.get_type()
                if kind != "BAD_DATA":
                    last_message = time.monotonic()
                if kind == "HEARTBEAT" and msg.get_srcSystem() != 255:
                    heartbeat_seen = True
                    state["armed"] = bool(msg.base_mode & mavutil.mavlink.MAV_MODE_FLAG_SAFETY_ARMED)
                    if link_state != "CONNECTED":
                        link_state = "CONNECTED"
                        db.set_status("system/connection/rf-mavlink", link_state, utc_now())
                    try:
                        state["mode"] = mavutil.mode_string_v10(msg)
                    except Exception:
                        pass
                elif kind == "GLOBAL_POSITION_INT":
                    state["lat"] = msg.lat / 1e7
                    state["lon"] = msg.lon / 1e7
                    state["alt_m"] = msg.relative_alt / 1000.0
                    state["heading_deg"] = None if msg.hdg == 65535 else msg.hdg / 100.0
                elif kind == "GPS_RAW_INT":
                    state["gps_fix"] = int(msg.fix_type)
                    state["sats"] = int(msg.satellites_visible)
                elif kind == "VFR_HUD":
                    state["speed_ms"] = float(msg.groundspeed)
                    if state["heading_deg"] is None:
                        state["heading_deg"] = float(msg.heading)
                elif kind == "SYS_STATUS":
                    state["batt_v"] = None if msg.voltage_battery == 65535 else msg.voltage_battery / 1000.0
                    state["batt_pct"] = None if msg.battery_remaining < 0 else int(msg.battery_remaining)
                elif kind == "EXTENDED_SYS_STATE":
                    state["landed_state"] = int(msg.landed_state)
            now = time.monotonic()
            if heartbeat_seen and now - last_message > 5 and link_state != "STALE":
                link_state = "STALE"
                db.set_status("system/connection/rf-mavlink", link_state, utc_now())
            elif heartbeat_seen and now - last_message <= 5 and link_state == "STALE":
                link_state = "CONNECTED"
                db.set_status("system/connection/rf-mavlink", link_state, utc_now())
            if heartbeat_seen and now - last_message <= 5 and now - last_publish >= 1.0:
                payload = {"mission_id": args.mission_id, "ts_utc": utc_now(), **state}
                client.publish(f"{PREFIX}/telemetry", json.dumps(payload), qos=0)
                last_publish = now
    finally:
        db.set_status("system/connection/rf-mavlink", "DISCONNECTED", utc_now())
        client.disconnect()
        client.loop_stop()
        connection.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
