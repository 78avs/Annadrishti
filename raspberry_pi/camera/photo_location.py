"""Timestamped telemetry samples for camera-capture association."""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from datetime import datetime, timezone
from threading import Lock
import sqlite3
from pathlib import Path


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


@dataclass(frozen=True)
class TelemetrySample:
    """A time-stamped GPS/attitude snapshot associated with a vehicle state."""

    captured_at: datetime
    latitude: float | None = None
    longitude: float | None = None
    relative_altitude: float | None = None
    gps_altitude: float | None = None
    roll: float | None = None
    pitch: float | None = None
    yaw: float | None = None
    waypoint_id: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "captured_at", _utc(self.captured_at))


@dataclass(frozen=True)
class TelemetryMatch:
    """Result of associating a capture timestamp with telemetry."""

    status: str
    sample: TelemetrySample | None
    age_seconds: float | None


class TimestampedTelemetryBuffer:
    """Bounded, thread-safe buffer that selects telemetry by capture time.

    The lookup uses the nearest timestamp, not simply the latest sample. A
    sample is marked stale when it is farther away than ``max_age_seconds``.
    """

    def __init__(self, max_samples: int = 600, max_age_seconds: float = 2.0) -> None:
        if max_samples < 1:
            raise ValueError("max_samples must be positive")
        if max_age_seconds < 0:
            raise ValueError("max_age_seconds cannot be negative")
        self.max_samples = max_samples
        self.max_age_seconds = float(max_age_seconds)
        self._samples: list[TelemetrySample] = []
        self._lock = Lock()

    def add(self, sample: TelemetrySample) -> None:
        """Insert a sample while keeping the buffer ordered and bounded."""
        if not isinstance(sample, TelemetrySample):
            raise TypeError("sample must be a TelemetrySample")
        with self._lock:
            timestamps = [item.captured_at for item in self._samples]
            index = bisect_right(timestamps, sample.captured_at)
            self._samples.insert(index, sample)
            if len(self._samples) > self.max_samples:
                self._samples = self._samples[-self.max_samples :]

    def associate(self, captured_at: datetime) -> TelemetryMatch:
        """Return the nearest sample and explicitly classify its freshness."""
        captured_at = _utc(captured_at)
        with self._lock:
            if not self._samples:
                return TelemetryMatch("unavailable", None, None)
            timestamps = [item.captured_at for item in self._samples]
            right = bisect_right(timestamps, captured_at)
            candidates = []
            if right:
                candidates.append(self._samples[right - 1])
            if right < len(self._samples):
                candidates.append(self._samples[right])
            sample = min(candidates, key=lambda item: abs((item.captured_at - captured_at).total_seconds()))

        age_seconds = abs((sample.captured_at - captured_at).total_seconds())
        status = "fresh" if age_seconds <= self.max_age_seconds else "stale"
        return TelemetryMatch(status, sample, age_seconds)

    def __len__(self) -> int:
        with self._lock:
            return len(self._samples)


class PersistentTelemetryBuffer:
    """SQLite-backed telemetry samples shared across service processes."""

    def __init__(self, database_path: str | Path, max_age_seconds: float = 2.0) -> None:
        if max_age_seconds < 0:
            raise ValueError("max_age_seconds cannot be negative")
        self.database_path = Path(database_path)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self.max_age_seconds = float(max_age_seconds)
        self._lock = Lock()
        with self._lock, sqlite3.connect(self.database_path) as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS telemetry_samples (
                    captured_at TEXT PRIMARY KEY,
                    latitude REAL, longitude REAL, relative_altitude REAL,
                    gps_altitude REAL, roll REAL, pitch REAL, yaw REAL,
                    waypoint_id TEXT
                )
                """
            )

    def add(self, sample: TelemetrySample) -> None:
        """Persist one sample for later cross-process association."""
        with self._lock, sqlite3.connect(self.database_path) as connection:
            connection.execute(
                """
                INSERT OR REPLACE INTO telemetry_samples
                (captured_at, latitude, longitude, relative_altitude, gps_altitude, roll, pitch, yaw, waypoint_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    sample.captured_at.isoformat(), sample.latitude, sample.longitude,
                    sample.relative_altitude, sample.gps_altitude, sample.roll,
                    sample.pitch, sample.yaw, sample.waypoint_id,
                ),
            )

    def associate(self, captured_at: datetime) -> TelemetryMatch:
        """Find the nearest persisted sample and classify its age."""
        captured_at = _utc(captured_at)
        with self._lock, sqlite3.connect(self.database_path) as connection:
            rows = connection.execute(
                "SELECT * FROM telemetry_samples ORDER BY captured_at DESC LIMIT 1200"
            ).fetchall()
        if not rows:
            return TelemetryMatch("unavailable", None, None)
        samples = [
            TelemetrySample(
                datetime.fromisoformat(row[0]), row[1], row[2], row[3], row[4],
                row[5], row[6], row[7], row[8],
            )
            for row in rows
        ]
        sample = min(samples, key=lambda item: abs((item.captured_at - captured_at).total_seconds()))
        age_seconds = abs((sample.captured_at - captured_at).total_seconds())
        status = "fresh" if age_seconds <= self.max_age_seconds else "stale"
        return TelemetryMatch(status, sample, age_seconds)
