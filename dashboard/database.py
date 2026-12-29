"""SQLite persistence for the PC dashboard and the data receiver."""
from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
DB_PATH = Path(os.getenv("AGRI_DB_PATH", str(ROOT / "flight_data" / "drone_mission.db")))
PHOTO_DIR = Path(os.getenv("AGRI_PHOTO_DIR", str(ROOT / "downloaded_photos")))
THUMB_DIR = Path(os.getenv("AGRI_THUMB_DIR", str(ROOT / "photo_previews")))


def connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db() -> None:
    with connect() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS telemetry (
            id INTEGER PRIMARY KEY AUTOINCREMENT, mission_id TEXT, ts_utc TEXT NOT NULL,
            payload TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS telemetry_time ON telemetry(ts_utc);
        CREATE TABLE IF NOT EXISTS health (
            id INTEGER PRIMARY KEY AUTOINCREMENT, ts_utc TEXT NOT NULL, payload TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS detections (
            mission_id TEXT NOT NULL, seq INTEGER NOT NULL, ts_utc TEXT NOT NULL,
            class_name TEXT NOT NULL, conf REAL NOT NULL, lat REAL, lon REAL, alt_m REAL,
            model_ver TEXT, thumb_file TEXT, review TEXT NOT NULL DEFAULT 'unreviewed',
            payload TEXT NOT NULL, PRIMARY KEY (mission_id, seq)
        );
        CREATE INDEX IF NOT EXISTS detections_time ON detections(ts_utc);
        CREATE TABLE IF NOT EXISTS photos (
            image_id TEXT PRIMARY KEY, mission_id TEXT NOT NULL, ts_utc TEXT NOT NULL,
            lat REAL, lon REAL, alt_m REAL, manual INTEGER NOT NULL DEFAULT 0, size_bytes INTEGER,
            class_name TEXT, conf REAL, thumb_file TEXT,
            transfer TEXT NOT NULL DEFAULT 'on_pi', transfer_note TEXT, transfer_at TEXT, local_file TEXT
        );
        CREATE INDEX IF NOT EXISTS photos_time ON photos(ts_utc);
        CREATE TABLE IF NOT EXISTS statuses (
            topic TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS mission_acks (
            id INTEGER PRIMARY KEY AUTOINCREMENT, mission_id TEXT NOT NULL,
            ts_utc TEXT NOT NULL, status TEXT NOT NULL, wp_count INTEGER, error TEXT,
            payload TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS command_acks (
            id INTEGER PRIMARY KEY AUTOINCREMENT, command_id TEXT NOT NULL UNIQUE,
            command TEXT NOT NULL, ts_utc TEXT NOT NULL, status TEXT NOT NULL,
            message TEXT, payload TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS plans (
            mission_id TEXT PRIMARY KEY, created_at TEXT NOT NULL,
            sha256 TEXT NOT NULL, payload TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS mission_runs (
            mission_id TEXT PRIMARY KEY,
            status TEXT NOT NULL,
            finished_at TEXT NOT NULL,
            finished_by TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS audit (
            id INTEGER PRIMARY KEY AUTOINCREMENT, ts_utc TEXT NOT NULL,
            action TEXT NOT NULL, detail TEXT NOT NULL
        );
        """)


def add_telemetry(p: dict[str, Any]) -> None:
    with connect() as c:
        c.execute("INSERT INTO telemetry(mission_id,ts_utc,payload) VALUES(?,?,?)",
                  (p.get("mission_id"), p["ts_utc"], json.dumps(p)))


def add_health(p: dict[str, Any]) -> None:
    with connect() as c:
        c.execute("INSERT INTO health(ts_utc,payload) VALUES(?,?)", (p["ts_utc"], json.dumps(p)))


def add_detection(p: dict[str, Any], thumb_file: str | None = None) -> bool:
    with connect() as c:
        cur = c.execute("""INSERT OR IGNORE INTO detections
            (mission_id,seq,ts_utc,class_name,conf,lat,lon,alt_m,model_ver,thumb_file,payload)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (p["mission_id"], int(p["seq"]), p["ts_utc"], p["class_name"], float(p["conf"]),
             p.get("lat"), p.get("lon"), p.get("alt_m"), p.get("model_ver"), thumb_file,
             json.dumps({k: v for k, v in p.items() if k != "thumb_b64"})))
        return cur.rowcount == 1


def add_photo(p: dict[str, Any], thumb_file: str | None = None) -> None:
    """Record a photo held on the Pi. Its photo and detection messages may arrive in either order."""
    with connect() as c:
        c.execute("""INSERT INTO photos(image_id,mission_id,ts_utc,lat,lon,alt_m,manual,size_bytes,class_name,conf,thumb_file)
            VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(image_id) DO UPDATE SET
            manual=MAX(manual,excluded.manual), size_bytes=COALESCE(excluded.size_bytes,size_bytes),
            class_name=COALESCE(excluded.class_name,class_name), conf=COALESCE(excluded.conf,conf),
            thumb_file=COALESCE(excluded.thumb_file,thumb_file)""",
            (p["image_id"], p["mission_id"], p["ts_utc"], p.get("lat"), p.get("lon"), p.get("alt_m"),
             int(bool(p.get("manual"))), p.get("size_bytes"), p.get("class_name"), p.get("conf"), thumb_file))


def set_photo_transfer(image_id: str, state: str, note: str | None = None, local_file: str | None = None) -> None:
    with connect() as c:
        c.execute("""UPDATE photos SET transfer=?, transfer_note=?, transfer_at=?,
                     local_file=COALESCE(?,local_file) WHERE image_id=?""",
                  (state, note, datetime.now(timezone.utc).isoformat(), local_file, image_id))


def set_status(topic: str, value: str, ts: str) -> None:
    with connect() as c:
        c.execute("INSERT INTO statuses VALUES(?,?,?) ON CONFLICT(topic) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                  (topic, value, ts))


def add_ack(p: dict[str, Any]) -> None:
    with connect() as c:
        c.execute("INSERT INTO mission_acks(mission_id,ts_utc,status,wp_count,error,payload) VALUES(?,?,?,?,?,?)",
                  (p["mission_id"], p["ts_utc"], p["status"], p.get("wp_count"), p.get("error"), json.dumps(p)))


def add_command_ack(p: dict[str, Any]) -> None:
    with connect() as c:
        c.execute("INSERT OR IGNORE INTO command_acks(command_id,command,ts_utc,status,message,payload) VALUES(?,?,?,?,?,?)",
                  (p["command_id"], p["command"], p["ts_utc"], p["status"], p.get("message"), json.dumps(p)))


def save_plan(mission_id: str, plan: dict[str, Any]) -> None:
    with connect() as c:
        c.execute("INSERT OR REPLACE INTO plans VALUES(?,?,?,?)",
                  (mission_id, __import__('datetime').datetime.now(__import__('datetime').timezone.utc).isoformat(),
                   plan["sha256"], json.dumps(plan)))


def finish_mission(mission_id: str, username: str) -> None:
    """Record mission completion; this does not send a command to the aircraft."""
    with connect() as c:
        c.execute("INSERT OR REPLACE INTO mission_runs(mission_id,status,finished_at,finished_by) VALUES(?,?,datetime('now'),?)",
                  (mission_id, "FINISHED", username))
        c.execute("INSERT INTO audit(ts_utc,action,detail) VALUES(datetime('now'),?,?)",
                  ("mission_finished", f"{mission_id} · {username}"))


def is_finished(mission_id: str) -> bool:
    """True once marked finished, until the same mission is uploaded to the drone again."""
    run = mission_run(mission_id)
    return bool(run and run["status"] == "FINISHED" and not one(
        "SELECT 1 FROM mission_acks WHERE mission_id=? AND status='UPLOADED' AND datetime(ts_utc)>datetime(?)",
        (mission_id, run["finished_at"])))


def review_missions() -> list[str]:
    """Finished missions, newest first, then unfinished ones that have survey results."""
    finished = [r["mission_id"] for r in rows("SELECT mission_id FROM mission_runs WHERE status='FINISHED' ORDER BY finished_at DESC")]
    others = [r["mission_id"] for r in rows(
        "SELECT mission_id FROM detections UNION SELECT mission_id FROM photos WHERE manual=0 ORDER BY mission_id DESC")]
    return list(dict.fromkeys(m for m in finished + others if m))


def mission_track(mission_id: str, points: int = 600) -> list[dict[str, Any]]:
    """The flown path of one mission, thinned out for the map."""
    flown = rows("SELECT payload FROM telemetry WHERE mission_id=? AND json_extract(payload,'$.armed')=1 ORDER BY id", (mission_id,))
    return [json.loads(r["payload"]) for r in flown[::max(1, len(flown) // points)]]


def mission_run(mission_id: str) -> dict[str, Any] | None:
    return one("SELECT mission_id,status,finished_at,finished_by FROM mission_runs WHERE mission_id=?",
               (mission_id,))


def review_detection(mission_id: str, seq: int, review: str) -> None:
    if review not in {"verified", "false_positive"}:
        raise ValueError("invalid review state")
    with connect() as c:
        c.execute("UPDATE detections SET review=? WHERE mission_id=? AND seq=?", (review, mission_id, seq))
        c.execute("INSERT INTO audit(ts_utc,action,detail) VALUES(datetime('now'),?,?)",
                  (review, f"{mission_id}:{seq}"))


def rows(sql: str, args: tuple = ()) -> list[dict[str, Any]]:
    with connect() as c:
        return [dict(r) for r in c.execute(sql, args).fetchall()]


def one(sql: str, args: tuple = ()) -> dict[str, Any] | None:
    result = rows(sql, args)
    return result[0] if result else None

