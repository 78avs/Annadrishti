"""Durable local image and metadata archive for onboard captures."""

from __future__ import annotations

import json
import os
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from .camera_defaults import IMAGE_FORMAT, IMAGE_JPEG_QUALITY
from .photo_location import TelemetryMatch


_SAFE_NAME = re.compile(r"[^A-Za-z0-9_.-]+")


def _utc(value: datetime | None) -> datetime:
    value = value or datetime.now(timezone.utc)
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _safe_name(value: str) -> str:
    cleaned = _SAFE_NAME.sub("_", value.strip())
    return cleaned.strip("._") or "unassigned"


@dataclass(frozen=True)
class ImageRecord:
    """Paths and metadata for one locally persisted capture."""

    image_id: str
    image_path: Path
    metadata_path: Path
    metadata: dict[str, Any]


class ImageArchive:
    """Store original frames and JSON metadata atomically on local storage."""

    def __init__(
        self,
        root: str | Path,
        image_format: str = IMAGE_FORMAT,
        jpeg_quality: int = IMAGE_JPEG_QUALITY,
    ) -> None:
        self.root = Path(root).resolve()
        self.image_format = image_format.lower().lstrip(".")
        if self.image_format not in {"png", "jpg", "jpeg"}:
            raise ValueError("image_format must be png, jpg, or jpeg")
        if not 1 <= jpeg_quality <= 100:
            raise ValueError("jpeg_quality must be between 1 and 100")
        self.jpeg_quality = jpeg_quality

    def capture(
        self,
        frame: np.ndarray,
        *,
        mission_id: str,
        captured_at: datetime | None = None,
        waypoint_id: str | None = None,
        telemetry: TelemetryMatch | None = None,
        camera_parameters: dict[str, Any] | None = None,
    ) -> ImageRecord:
        """Persist one BGR frame and its metadata; return the durable record."""
        if not isinstance(frame, np.ndarray) or frame.ndim != 3 or frame.shape[2] != 3:
            raise ValueError("frame must be a BGR HxWx3 NumPy array")
        if frame.dtype != np.uint8:
            raise ValueError("frame must use uint8 pixels")

        timestamp = _utc(captured_at)
        image_id = str(uuid.uuid4())
        mission_name = _safe_name(mission_id)
        directory = self.root / mission_name / timestamp.strftime("%Y-%m-%d")
        directory.mkdir(parents=True, exist_ok=True)
        extension = "jpg" if self.image_format in {"jpg", "jpeg"} else "png"
        image_path = directory / f"{image_id}.{extension}"
        metadata_path = directory / f"{image_id}.json"

        parameters = dict(camera_parameters or {})
        parameters.setdefault("width", int(frame.shape[1]))
        parameters.setdefault("height", int(frame.shape[0]))
        parameters.setdefault("channels", int(frame.shape[2]))
        parameters.setdefault("pixel_format", "BGR_UINT8")

        image_metadata = {
            "schema_version": 1,
            "image_id": image_id,
            "mission_id": mission_id,
            "waypoint_id": waypoint_id,
            "timestamp": timestamp.isoformat(),
            "latitude": None,
            "longitude": None,
            "relative_altitude": None,
            "gps_altitude": None,
            "roll": None,
            "pitch": None,
            "yaw": None,
            "camera_parameters": parameters,
            "image_filename": str(image_path.relative_to(self.root)),
            "prediction_label": None,
            "prediction_confidence": None,
            "processing_status": "captured",
            "telemetry_status": "unavailable",
            "telemetry_timestamp": None,
            "telemetry_age_seconds": None,
        }
        if telemetry is not None:
            image_metadata["telemetry_status"] = telemetry.status
            image_metadata["telemetry_age_seconds"] = telemetry.age_seconds
            if telemetry.sample is not None:
                sample = telemetry.sample
                if image_metadata["waypoint_id"] is None:
                    image_metadata["waypoint_id"] = sample.waypoint_id
                image_metadata.update(
                    {
                        "latitude": sample.latitude,
                        "longitude": sample.longitude,
                        "relative_altitude": sample.relative_altitude,
                        "gps_altitude": sample.gps_altitude,
                        "roll": sample.roll,
                        "pitch": sample.pitch,
                        "yaw": sample.yaw,
                        "telemetry_timestamp": sample.captured_at.isoformat(),
                    }
                )

        encoded, payload = self._encode(frame, extension)
        if not encoded:
            raise OSError("OpenCV could not encode captured image")
        self._atomic_write_bytes(image_path, payload)
        try:
            self._atomic_write_text(metadata_path, json.dumps(image_metadata, indent=2) + "\n")
        except Exception:
            # Keep the original image for recovery; never pretend the metadata exists.
            raise
        return ImageRecord(image_id, image_path, metadata_path, image_metadata)

    def load_metadata(self, metadata_path: str | Path) -> dict[str, Any]:
        """Load one persisted metadata record after a process restart."""
        path = Path(metadata_path)
        payload = json.loads(path.read_text(encoding="utf-8"))
        if payload.get("schema_version") != 1 or not payload.get("image_id"):
            raise ValueError(f"Unsupported image metadata: {path}")
        return payload

    def update_metadata(self, metadata_path: str | Path, **updates: Any) -> dict[str, Any]:
        """Atomically update fields in an existing metadata record."""
        path = Path(metadata_path)
        payload = self.load_metadata(path)
        payload.update(updates)
        self._atomic_write_text(path, json.dumps(payload, indent=2) + "\n")
        return payload

    def _encode(self, frame: np.ndarray, extension: str) -> tuple[bool, bytes]:
        options: list[int] = []
        if extension == "jpg":
            options = [cv2.IMWRITE_JPEG_QUALITY, self.jpeg_quality]
        success, buffer = cv2.imencode(f".{extension}", frame, options)
        return success, buffer.tobytes() if success else b""

    @staticmethod
    def _atomic_write_bytes(path: Path, payload: bytes) -> None:
        temporary = path.with_name(f".{path.name}.tmp")
        with temporary.open("wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)

    @staticmethod
    def _atomic_write_text(path: Path, payload: str) -> None:
        temporary = path.with_name(f".{path.name}.tmp")
        with temporary.open("w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
