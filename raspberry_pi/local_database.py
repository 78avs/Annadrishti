"""Crash-safe capture metadata and MQTT outbox persistence."""
from __future__ import annotations

import json
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class EdgeStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as conn:
            conn.executescript("""
            CREATE TABLE IF NOT EXISTS captures(
                image_id TEXT PRIMARY KEY, mission_id TEXT NOT NULL, image_path TEXT NOT NULL,
                metadata TEXT NOT NULL, state TEXT NOT NULL, created_at TEXT NOT NULL,
                inference_ms REAL, error TEXT, detection_seq INTEGER
            );
            CREATE INDEX IF NOT EXISTS captures_ready ON captures(state, created_at);
            CREATE TABLE IF NOT EXISTS outbound_events(
                event_id TEXT PRIMARY KEY, topic TEXT NOT NULL, payload TEXT NOT NULL,
                state TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
                next_attempt REAL NOT NULL DEFAULT 0, created_at TEXT NOT NULL, last_error TEXT
            );
            CREATE INDEX IF NOT EXISTS outbound_ready ON outbound_events(state, next_attempt, created_at);
            CREATE TABLE IF NOT EXISTS handled_commands(
                command_id TEXT PRIMARY KEY, command TEXT NOT NULL, status TEXT NOT NULL,
                message TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS active_mission(
                singleton INTEGER PRIMARY KEY CHECK(singleton=1), mission_id TEXT NOT NULL,
                plan_json TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS saved_settings(
                name TEXT PRIMARY KEY, value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS mission_sequences(
                mission_id TEXT PRIMARY KEY, last_seq INTEGER NOT NULL
            );
            """)
            columns = {row[1] for row in conn.execute("PRAGMA table_info(captures)")}
            if "detection_seq" not in columns:
                conn.execute("ALTER TABLE captures ADD COLUMN detection_seq INTEGER")

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=FULL")
        return conn

    def enqueue(self, event_id: str, topic: str, payload: dict[str, Any]) -> None:
        with self.connect() as conn:
            conn.execute("INSERT OR IGNORE INTO outbound_events(event_id,topic,payload,created_at) VALUES(?,?,?,?)",
                         (event_id, topic, json.dumps(payload, separators=(",", ":")), utc_now()))

    def claim(self) -> sqlite3.Row | None:
        now = time.time()
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("UPDATE outbound_events SET state='pending' WHERE state='inflight' AND next_attempt<=?", (now,))
            row = conn.execute("SELECT * FROM outbound_events WHERE state='pending' AND next_attempt<=? ORDER BY created_at LIMIT 1", (now,)).fetchone()
            if row:
                conn.execute("UPDATE outbound_events SET state='inflight', next_attempt=? WHERE event_id=?", (now + 60, row["event_id"]))
            return row

    def delivered(self, event_id: str) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM outbound_events WHERE event_id=?", (event_id,))

    def retry(self, event_id: str, error: str, delay: float = 5.0) -> None:
        with self.connect() as conn:
            conn.execute("UPDATE outbound_events SET state='pending', attempts=attempts+1, next_attempt=?, last_error=? WHERE event_id=?",
                         (time.time() + delay, error[:500], event_id))

    def queue_depth(self) -> int:
        with self.connect() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM outbound_events").fetchone()[0])

    def flush_pending(self) -> None:
        with self.connect() as conn:
            conn.execute("UPDATE outbound_events SET next_attempt=0 WHERE state='pending'")

    def next_sequence(self, mission_id: str) -> int:
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("INSERT INTO mission_sequences(mission_id,last_seq) VALUES(?,0) ON CONFLICT(mission_id) DO NOTHING", (mission_id,))
            conn.execute("UPDATE mission_sequences SET last_seq=last_seq+1 WHERE mission_id=?", (mission_id,))
            return int(conn.execute("SELECT last_seq FROM mission_sequences WHERE mission_id=?", (mission_id,)).fetchone()[0])

    def capture_sequence(self, image_id: str, mission_id: str) -> int:
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT detection_seq FROM captures WHERE image_id=?", (image_id,)).fetchone()
            if row is None:
                raise KeyError(f"Unknown capture {image_id}")
            if row["detection_seq"] is not None:
                return int(row["detection_seq"])
            conn.execute("INSERT INTO mission_sequences(mission_id,last_seq) VALUES(?,0) ON CONFLICT(mission_id) DO NOTHING", (mission_id,))
            conn.execute("UPDATE mission_sequences SET last_seq=last_seq+1 WHERE mission_id=?", (mission_id,))
            seq = int(conn.execute("SELECT last_seq FROM mission_sequences WHERE mission_id=?", (mission_id,)).fetchone()[0])
            conn.execute("UPDATE captures SET detection_seq=? WHERE image_id=?", (seq, image_id))
            return seq

    def save_capture(self, image_id: str, mission_id: str, image_path: str, metadata: dict[str, Any]) -> None:
        with self.connect() as conn:
            conn.execute("INSERT OR IGNORE INTO captures(image_id,mission_id,image_path,metadata,state,created_at) VALUES(?,?,?,?, 'captured', ?)",
                         (image_id, mission_id, image_path, json.dumps(metadata), utc_now()))

    def capture_path(self, image_id: str) -> str | None:
        with self.connect() as conn:
            row = conn.execute("SELECT image_path FROM captures WHERE image_id=?", (image_id,)).fetchone()
            return row["image_path"] if row else None

    def next_capture(self) -> sqlite3.Row | None:
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM captures WHERE state='captured' ORDER BY created_at LIMIT 1").fetchone()
            if row:
                conn.execute("UPDATE captures SET state='processing' WHERE image_id=?", (row["image_id"],))
            return row

    def finish_capture(self, image_id: str, inference_ms: float | None, error: str | None = None) -> None:
        with self.connect() as conn:
            conn.execute("UPDATE captures SET state=?, inference_ms=?, error=? WHERE image_id=?",
                         ("failed" if error else "inferred", inference_ms, error, image_id))

    def recover_processing(self) -> None:
        with self.connect() as conn:
            conn.execute("UPDATE captures SET state='captured' WHERE state='processing'")

    def command_result(self, command_id: str) -> dict[str, str] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT command,status,message FROM handled_commands WHERE command_id=?", (command_id,)).fetchone()
            return dict(row) if row else None

    def save_command_result(self, command_id: str, command: str, status: str, message: str) -> None:
        with self.connect() as conn:
            conn.execute("INSERT OR REPLACE INTO handled_commands VALUES(?,?,?,?,?)",
                         (command_id, command, status, message, utc_now()))

    def save_mission(self, mission_id: str, plan: dict[str, Any]) -> None:
        with self.connect() as conn:
            conn.execute("INSERT OR REPLACE INTO active_mission VALUES(1,?,?,?)",
                         (mission_id, json.dumps(plan, separators=(",", ":")), utc_now()))

    def save_setting(self, name: str, value: Any) -> None:
        with self.connect() as conn:
            conn.execute("INSERT INTO saved_settings VALUES(?,?) ON CONFLICT(name) DO UPDATE SET value=excluded.value",
                         (name, json.dumps(value)))

    def load_setting(self, name: str) -> Any:
        with self.connect() as conn:
            row = conn.execute("SELECT value FROM saved_settings WHERE name=?", (name,)).fetchone()
            return json.loads(row["value"]) if row else None

    def clear_mission(self) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM active_mission")

    def load_mission(self) -> tuple[str, dict[str, Any]] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT mission_id,plan_json FROM active_mission WHERE singleton=1").fetchone()
        return (row["mission_id"], json.loads(row["plan_json"])) if row else None
