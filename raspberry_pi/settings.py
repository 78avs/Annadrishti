"""Environment based Raspberry Pi runtime configuration."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _text(name: str, default: str = "") -> str:
    value = os.getenv(name, default).strip()
    return value


def _int(name: str, default: int) -> int:
    return int(_text(name, str(default)))


def _float(name: str, default: float) -> float:
    return float(_text(name, str(default)))


def _bool(name: str, default: bool = False) -> bool:
    return _text(name, str(default)).lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    root: Path
    data_dir: Path
    mission_id: str
    mqtt_host: str
    mqtt_port: int
    mqtt_username: str
    mqtt_password: str
    mqtt_tls: bool
    mqtt_ca: str
    mavlink_endpoint: str
    mavlink_baud: int
    camera_width: int
    camera_height: int
    camera_fps: int
    along_track_fov_deg: float
    overlap_fraction: float
    telemetry_max_age_s: float
    confidence_threshold: float
    detection_tile_px: int
    detection_min_tiles: int
    inference_enabled: bool
    thumbnail_width: int
    thumbnail_quality: int
    model_path: Path
    labels_path: Path
    flight_stack: str
    mission_upload_enabled: bool

    @classmethod
    def load(cls) -> "Settings":
        root = Path(__file__).resolve().parents[1]
        data_dir = Path(_text("AGRI_RPI_DATA_DIR", "/var/lib/agridrone"))
        return cls(
            root=root,
            data_dir=data_dir,
            mission_id=_text("AGRI_MISSION_ID", "unassigned"),
            mqtt_host=_text("MQTT_HOST", "127.0.0.1"),
            mqtt_port=_int("MQTT_PORT", 1883),
            mqtt_username=_text("MQTT_USERNAME"),
            mqtt_password=os.getenv("MQTT_PASSWORD", ""),
            mqtt_tls=_bool("MQTT_TLS", False),
            mqtt_ca=_text("MQTT_CA_CERT"),
            mavlink_endpoint=_text("MAVLINK_ENDPOINT", "/dev/serial0"),
            mavlink_baud=_int("MAVLINK_BAUD", 57600),
            camera_width=_int("CAMERA_WIDTH", 1280),
            camera_height=_int("CAMERA_HEIGHT", 720),
            camera_fps=_int("CAMERA_FPS", 10),
            along_track_fov_deg=_float("CAMERA_ALONG_TRACK_FOV_DEG", 48.0),
            overlap_fraction=_float("CAPTURE_OVERLAP", 0.70),
            telemetry_max_age_s=_float("TELEMETRY_MAX_AGE_S", 2.0),
            confidence_threshold=_float("DISEASE_CONFIDENCE_THRESHOLD", 0.72),
            detection_tile_px=_int("DETECTION_TILE_PX", 0),
            detection_min_tiles=_int("DETECTION_MIN_TILES", 2),
            inference_enabled=_bool("INFERENCE_ENABLED", False),
            thumbnail_width=_int("THUMBNAIL_WIDTH", 320),
            thumbnail_quality=_int("THUMBNAIL_JPEG_QUALITY", 65),
            model_path=Path(_text("MODEL_PATH", str(root / "model" / "model_wheat_v2" / "model_wheat_v2.tflite"))),
            labels_path=Path(_text("LABELS_PATH", str(root / "model" / "model_wheat_v2" / "labels.json"))),
            flight_stack=_text("FLIGHT_STACK", "" ).lower(),
            mission_upload_enabled=_bool("MISSION_UPLOAD_ENABLED", False),
        )

    def validate(self) -> None:
        if not self.mqtt_host:
            raise ValueError("MQTT_HOST must be configured")
        if not (0 <= self.overlap_fraction < 1):
            raise ValueError("CAPTURE_OVERLAP must be in [0, 1)")
        if not (1 <= self.along_track_fov_deg < 179):
            raise ValueError("CAMERA_ALONG_TRACK_FOV_DEG must be between 1 and 179")
        if not (0 <= self.confidence_threshold <= 1):
            raise ValueError("DISEASE_CONFIDENCE_THRESHOLD must be in [0, 1]")
        if self.detection_tile_px and not (64 <= self.detection_tile_px <= min(self.camera_width, self.camera_height)):
            raise ValueError("DETECTION_TILE_PX must be 0 (whole photo) or between 64 and the photo's short side")
        if self.detection_min_tiles < 1:
            raise ValueError("DETECTION_MIN_TILES must be at least 1")
