"""Standalone MQTT subscriber. Streamlit only reads the SQLite database."""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path

import paho.mqtt.client as mqtt
import database as db

HOST = os.getenv("MQTT_HOST", "127.0.0.1")
PORT = int(os.getenv("MQTT_PORT", "1883"))
USER = os.getenv("MQTT_USERNAME", "")
PASSWORD = os.getenv("MQTT_PASSWORD", "")
PREFIX = os.getenv("MQTT_PREFIX", "drone/s500")
STATUS_TOPIC = os.getenv("MQTT_STATUS_TOPIC", f"system/connection/{os.getenv('MQTT_INGESTOR_ID', 's500-ground-ingestor')}")
TLS = os.getenv("MQTT_TLS", "0").lower() in {"1", "true", "yes"}
CA_CERT = os.getenv("MQTT_CA_CERT") or None
CLIENT_CERT = os.getenv("MQTT_CLIENT_CERT") or None
CLIENT_KEY = os.getenv("MQTT_CLIENT_KEY") or None
PI_SEEN_TOPIC = "system/pi/last_seen"
LOG = logging.getLogger("mqtt_ingestor")


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def safe_name(value: str) -> str:
    """Make a mission name usable as a file name; it must never select another folder."""
    return re.sub(r"[^A-Za-z0-9_-]+", "_", str(value)).strip("_")[:96] or "unnamed"


def save_thumbnail(encoded: str | None, stem: str) -> str | None:
    if not encoded:
        return None
    raw = base64.b64decode(encoded, validate=True)
    if len(raw) > 2_000_000: raise ValueError("thumbnail exceeds 2 MB")
    db.THUMB_DIR.mkdir(parents=True, exist_ok=True)
    (db.THUMB_DIR / f"{stem}.jpg").write_bytes(raw)
    return f"{stem}.jpg"


def receive_photo(p: dict) -> None:
    """Store one piece of a requested photo and assemble it once all pieces are here."""
    image_id = str(uuid.UUID(str(p["image_id"])))
    row = db.one("SELECT mission_id,transfer FROM photos WHERE image_id=?", (image_id,))
    if row is None: raise ValueError("photo was never listed by the Pi")
    if row["transfer"] == "saved":
        return
    if p.get("error"):
        db.set_photo_transfer(image_id, "failed", str(p["error"])[:300])
        return
    index, count = int(p["index"]), int(p["count"])
    if not (1 <= count <= 2000 and 0 <= index < count): raise ValueError("invalid photo piece number")
    # Pieces are kept on disk so a dashboard restart does not lose a part-finished transfer.
    parts = db.PHOTO_DIR / ".incoming" / image_id
    parts.mkdir(parents=True, exist_ok=True)
    (parts / str(index)).write_bytes(base64.b64decode(p["data_b64"], validate=True))
    if not all((parts / str(i)).is_file() for i in range(count)):
        if index % 5 == 0:
            db.set_photo_transfer(image_id, "receiving", f"{(index + 1) * 100 // count}%")
        return
    data = b"".join((parts / str(i)).read_bytes() for i in range(count))
    shutil.rmtree(parts)
    if hashlib.sha256(data).hexdigest() != p["sha256"]:
        db.set_photo_transfer(image_id, "failed", "The photo was damaged in transfer; request it again")
        return
    folder = db.PHOTO_DIR / safe_name(row["mission_id"])
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{image_id}.jpg"
    target.write_bytes(data)
    db.set_photo_transfer(image_id, "saved", None, str(target.relative_to(db.PHOTO_DIR)))


def on_connect(client, userdata, flags, reason_code, properties):
    if reason_code.is_failure:
        LOG.error("MQTT connection rejected: %s", reason_code)
        db.set_status(STATUS_TOPIC, "FAILED", now())
        return
    db.set_status(STATUS_TOPIC, "CONNECTED", now())
    client.subscribe(f"{PREFIX}/#", qos=1)
    LOG.info("Connected to %s:%s; subscribed to %s/#", HOST, PORT, PREFIX)


def on_connect_fail(client, userdata):
    db.set_status(STATUS_TOPIC, "FAILED", now())
    LOG.warning("Connection to %s:%s failed; will retry", HOST, PORT)


def on_disconnect(client, userdata, disconnect_flags, reason_code, properties):
    db.set_status(STATUS_TOPIC, "DISCONNECTED", now())


def on_message(client, userdata, message):
    topic = message.topic
    try:
        if topic == f"{PREFIX}/status":
            value = message.payload.decode("utf-8").strip().strip('"')
            db.set_status(topic, value, now())
            return
        p = json.loads(message.payload.decode("utf-8"))
        if not isinstance(p, dict):
            raise ValueError("payload must be a JSON object")
        if topic == f"{PREFIX}/telemetry":
            for key in ("ts_utc", "armed", "gps_fix", "sats"):
                if key not in p: raise ValueError(f"missing {key}")
            # Without a GPS fix the Pixhawk reports exactly 0,0, which is not a position.
            if p.get("lat") == 0 and p.get("lon") == 0:
                p["lat"] = p["lon"] = None
            db.add_telemetry(p)
        elif topic == f"{PREFIX}/health":
            if "ts_utc" not in p: raise ValueError("missing ts_utc")
            db.add_health(p)
            # Health is sent live and never queued, so its arrival proves the Pi is up now.
            db.set_status(PI_SEEN_TOPIC, "SEEN", now())
        elif topic == f"{PREFIX}/detection":
            for key in ("mission_id", "seq", "ts_utc", "class_name", "conf"):
                if key not in p: raise ValueError(f"missing {key}")
            thumb_file = save_thumbnail(p.get("thumb_b64"), f"{safe_name(p['mission_id'])}_{int(p['seq'])}")
            db.add_detection(p, thumb_file)
            if p.get("image_id"):
                db.add_photo({**p, "image_id": str(uuid.UUID(p["image_id"]))}, thumb_file)
        elif topic == f"{PREFIX}/photo":
            for key in ("image_id", "mission_id", "ts_utc"):
                if key not in p: raise ValueError(f"missing {key}")
            image_id = str(uuid.UUID(p["image_id"]))
            db.add_photo({**p, "image_id": image_id}, save_thumbnail(p.get("thumb_b64"), f"photo_{image_id}"))
        elif topic == f"{PREFIX}/photo/data":
            receive_photo(p)
        elif topic == f"{PREFIX}/photo/preview":
            # Test photos are not kept: each one replaces the last.
            if not save_thumbnail(p.pop("image_b64", None), "test_photo"): raise ValueError("missing image_b64")
            db.set_status("camera/preview", json.dumps(p), now())
        elif topic == f"{PREFIX}/mission/ack":
            db.add_ack(p)
        elif topic == f"{PREFIX}/cmd/ack":
            for key in ("command_id", "command", "status", "ts_utc"):
                if key not in p: raise ValueError(f"missing {key}")
            db.add_command_ack(p)
        else:
            LOG.debug("Ignored topic %s", topic)
    except Exception as exc:
        LOG.warning("Rejected %s: %s", topic, exc)


def main():
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(message)s")
    db.init_db()
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=os.getenv("MQTT_INGESTOR_ID", "s500-ground-ingestor"),
                         clean_session=False)  # the broker keeps results for us while this PC is offline
    if USER: client.username_pw_set(USER, PASSWORD)
    if TLS:
        client.tls_set(ca_certs=CA_CERT, certfile=CLIENT_CERT, keyfile=CLIENT_KEY)
        client.tls_insecure_set(False)
    client.on_connect, client.on_message = on_connect, on_message
    client.on_connect_fail, client.on_disconnect = on_connect_fail, on_disconnect
    client.reconnect_delay_set(1, 30)
    client.connect_async(HOST, PORT, 30)
    client.loop_forever(retry_first_connection=True)


if __name__ == "__main__": main()
