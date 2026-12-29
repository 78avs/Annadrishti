"""Central configuration for AnnaDrishta.

The legacy module-level names are kept for compatibility with the existing
entry points. Deployment-specific values can be supplied through environment
variables without editing source code.
"""

import os
from pathlib import Path


# ---------------------------------------------------------
# Project paths
# ---------------------------------------------------------

PROJECT_DIR = Path(__file__).resolve().parent


def _env_text(name: str, default: str) -> str:
    value = os.getenv(name)
    return value.strip() if value and value.strip() else default


def _env_int(name: str, default: int) -> int:
    value = os.getenv(name)
    if value is None or not value.strip():
        return default
    try:
        return int(value)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc


def _env_float(name: str, default: float) -> float:
    value = os.getenv(name)
    if value is None or not value.strip():
        return default
    try:
        return float(value)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number") from exc


def _env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None or not value.strip():
        return default
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name} must be a boolean")

MODEL_PATH = PROJECT_DIR / "drone_edge_model_int8.tflite"
LABELS_PATH = PROJECT_DIR / "labels.json"

DATASET_DIR = Path.home() / "annadristi" / "drone_crop_dataset"


# ---------------------------------------------------------
# Camera configuration
# ---------------------------------------------------------

CAMERA_SOURCE = _env_text("ANNADRISHTA_CAMERA_SOURCE", "gazebo")
MISSION_ID = _env_text("ANNADRISHTA_MISSION_ID", "unassigned")

CAMERA_WIDTH = _env_int("ANNADRISHTA_CAMERA_WIDTH", 640)
CAMERA_HEIGHT = _env_int("ANNADRISHTA_CAMERA_HEIGHT", 480)
CAMERA_FPS = _env_int("ANNADRISHTA_CAMERA_FPS", 30)
DISPLAY_ENABLED = _env_bool("ANNADRISHTA_DISPLAY_ENABLED", True)

GAZEBO_CAMERA_TOPIC = _env_text(
    "ANNADRISHTA_GAZEBO_CAMERA_TOPIC",
    "/world/iris_runway/model/iris_with_gimbal/model/gimbal/link/pitch_link/sensor/camera/image",
)

WINDOW_TITLE = "AnnaDrishta - Disease Detection"

FRAME_TIMEOUT_SECONDS = _env_float("ANNADRISHTA_FRAME_TIMEOUT_SECONDS", 2.0)


# ---------------------------------------------------------
# TCP camera bridge
# ---------------------------------------------------------

TCP_HOST = _env_text("ANNADRISHTA_TCP_HOST", "127.0.0.1")
TCP_BIND_HOST = _env_text("ANNADRISHTA_TCP_BIND_HOST", "127.0.0.1")
TCP_PORT = _env_int("ANNADRISHTA_TCP_PORT", 5000)

TCP_CONNECT_TIMEOUT = _env_float("ANNADRISHTA_TCP_CONNECT_TIMEOUT", 5.0)
TCP_RECONNECT_DELAY = _env_float("ANNADRISHTA_TCP_RECONNECT_DELAY", 2.0)
TCP_RECEIVE_TIMEOUT = _env_float("ANNADRISHTA_TCP_RECEIVE_TIMEOUT", 5.0)

MAX_FRAME_SIZE_BYTES = 50_000_000


# ---------------------------------------------------------
# Inference configuration
# ---------------------------------------------------------

INFERENCE_INTERVAL_SECONDS = _env_float("ANNADRISHTA_INFERENCE_INTERVAL_SECONDS", 2.0)

# Provisional display threshold only.
# Does not alter the classifier's prediction.
CONFIDENCE_THRESHOLD = _env_float("ANNADRISHTA_CONFIDENCE_THRESHOLD", 0.60)

# MQTT configuration
MQTT_ENABLED = _env_bool("ANNADRISHTA_MQTT_ENABLED", True)

MQTT_BROKER_HOST = _env_text("ANNADRISHTA_MQTT_BROKER_HOST", "127.0.0.1")
MQTT_BROKER_PORT = _env_int("ANNADRISHTA_MQTT_BROKER_PORT", 1883)

MQTT_TOPIC_PREFIX = _env_text("ANNADRISHTA_MQTT_TOPIC_PREFIX", "annadristi")
MQTT_TOPIC = _env_text("ANNADRISHTA_MQTT_TOPIC", f"{MQTT_TOPIC_PREFIX}/detections")
MQTT_CLIENT_ID = _env_text("ANNADRISHTA_MQTT_CLIENT_ID", "annadristi_inference_client")

# Credentials are intentionally empty by default. They must be supplied by
# the deployment environment and are never included in configuration summaries.
MQTT_USERNAME = _env_text("ANNADRISHTA_MQTT_USERNAME", "")
MQTT_PASSWORD = os.getenv("ANNADRISHTA_MQTT_PASSWORD", "")

MQTT_KEEPALIVE = _env_int("ANNADRISHTA_MQTT_KEEPALIVE", 60)
MQTT_CONNECT_TIMEOUT = _env_float("ANNADRISHTA_MQTT_CONNECT_TIMEOUT", 5.0)
MQTT_RECONNECT_DELAY = _env_float("ANNADRISHTA_MQTT_RECONNECT_DELAY", 5.0)
MQTT_PUBLISH_QOS = _env_int("ANNADRISHTA_MQTT_PUBLISH_QOS", 1)
MQTT_TELEMETRY_FRESHNESS_SECONDS = _env_float(
    "ANNADRISHTA_MQTT_TELEMETRY_FRESHNESS_SECONDS", 5.0
)
MQTT_DETECTION_FRESHNESS_SECONDS = _env_float(
    "ANNADRISHTA_MQTT_DETECTION_FRESHNESS_SECONDS", 60.0
)

# ---------------------------------------------------------
# MAVLink / Flight controller configuration
# ---------------------------------------------------------

MAVLINK_CONNECTION_STRING = _env_text(
    "ANNADRISHTA_MAVLINK_CONNECTION_STRING", "udpin:0.0.0.0:14551"
)

MAVLINK_SOURCE_SYSTEM = 255

MAVLINK_HEARTBEAT_TIMEOUT = _env_float("ANNADRISHTA_MAVLINK_HEARTBEAT_TIMEOUT", 10.0)

MAVLINK_CONNECT_TIMEOUT = _env_float("ANNADRISHTA_MAVLINK_CONNECT_TIMEOUT", 15.0)

# Maximum time to wait for a message-interval command acknowledgement
MAVLINK_MESSAGE_INTERVAL_ACK_TIMEOUT = 2.0

# ---------------------------------------------------------
# MAVLink telemetry message rates (Hz)
# ---------------------------------------------------------

MAVLINK_MESSAGE_RATES = {
    "HEARTBEAT": 1,
    "SYS_STATUS": 1,
    "GPS_RAW_INT": 2,
    "ATTITUDE": 10,
    "GLOBAL_POSITION_INT": 5,
    "VFR_HUD": 5,
    "BATTERY_STATUS": 1,
}

# ---------------------------------------------------------
# Flight telemetry MQTT configuration
# ---------------------------------------------------------

MQTT_TELEMETRY_ENABLED = _env_bool("ANNADRISHTA_MQTT_TELEMETRY_ENABLED", True)

MQTT_TELEMETRY_TOPIC = _env_text(
    "ANNADRISHTA_MQTT_TELEMETRY_TOPIC", f"{MQTT_TOPIC_PREFIX}/telemetry"
)

MQTT_TELEMETRY_CLIENT_ID = _env_text(
    "ANNADRISHTA_MQTT_TELEMETRY_CLIENT_ID", "annadristi_telemetry_client"
)

# Publish the latest telemetry snapshot once per second.
TELEMETRY_PUBLISH_INTERVAL_SECONDS = _env_float(
    "ANNADRISHTA_TELEMETRY_PUBLISH_INTERVAL_SECONDS", 1.0
)

# Local JSONL backup for telemetry snapshots.
TELEMETRY_LOG_PATH = Path(
    _env_text("ANNADRISHTA_TELEMETRY_LOG_PATH", str(PROJECT_DIR / "flight_telemetry.jsonl"))
)
OUTBOUND_QUEUE_PATH = Path(
    _env_text("ANNADRISHTA_OUTBOUND_QUEUE_PATH", str(PROJECT_DIR / "outbound_queue.db"))
)
TELEMETRY_SAMPLE_STORE_PATH = Path(
    _env_text("ANNADRISHTA_TELEMETRY_SAMPLE_STORE_PATH", str(PROJECT_DIR / "telemetry_samples.db"))
)
MQTT_RETRY_DELAY_SECONDS = _env_float("ANNADRISHTA_MQTT_RETRY_DELAY_SECONDS", 5.0)
MAVLINK_RECONNECT_DELAY_SECONDS = _env_float(
    "ANNADRISHTA_MAVLINK_RECONNECT_DELAY_SECONDS", 5.0
)

# ---------------------------------------------------------
# Live video transport
# ---------------------------------------------------------

VIDEO_ENABLED = _env_bool("ANNADRISHTA_VIDEO_ENABLED", False)
VIDEO_TRANSPORT = _env_text("ANNADRISHTA_VIDEO_TRANSPORT", "srt").lower()
VIDEO_OUTPUT_URL = _env_text("ANNADRISHTA_VIDEO_OUTPUT_URL", "")
VIDEO_VIEWER_URL = _env_text("ANNADRISHTA_VIDEO_VIEWER_URL", "")
VIDEO_WIDTH = _env_int("ANNADRISHTA_VIDEO_WIDTH", 640)
VIDEO_HEIGHT = _env_int("ANNADRISHTA_VIDEO_HEIGHT", 480)
VIDEO_FPS = _env_float("ANNADRISHTA_VIDEO_FPS", 10.0)
VIDEO_BITRATE = _env_text("ANNADRISHTA_VIDEO_BITRATE", "800k")
VIDEO_GOP = _env_int("ANNADRISHTA_VIDEO_GOP", 20)
VIDEO_QUEUE_SIZE = _env_int("ANNADRISHTA_VIDEO_QUEUE_SIZE", 1)
VIDEO_SRT_HOST = _env_text("ANNADRISHTA_VIDEO_SRT_HOST", "127.0.0.1")
VIDEO_SRT_PORT = _env_int("ANNADRISHTA_VIDEO_SRT_PORT", 8890)
VIDEO_SRT_PATH = _env_text("ANNADRISHTA_VIDEO_SRT_PATH", "annadristi/rpi5")
# Fixed MediaMTX publisher identity; only the password is secret.
VIDEO_SRT_USERNAME = "pi_publisher"
VIDEO_SRT_PASSWORD = os.getenv("ANNADRISHTA_VIDEO_SRT_PASSWORD", "")

# ---------------------------------------------------------
# Backend API
# ---------------------------------------------------------

BACKEND_HOST = _env_text("ANNADRISHTA_BACKEND_HOST", "127.0.0.1")
BACKEND_PORT = _env_int("ANNADRISHTA_BACKEND_PORT", 8080)
BACKEND_TOKEN_TTL_SECONDS = _env_int("ANNADRISHTA_BACKEND_TOKEN_TTL_SECONDS", 3600)
BACKEND_TOKEN_SECRET = os.getenv("ANNADRISHTA_BACKEND_TOKEN_SECRET", "")
DASHBOARD_AUTH_REQUIRED = _env_bool("ANNADRISHTA_DASHBOARD_AUTH_REQUIRED", True)

# ---------------------------------------------------------
# Local image archive and telemetry association
# ---------------------------------------------------------

IMAGE_ARCHIVE_ROOT = Path(
    _env_text("ANNADRISHTA_IMAGE_ARCHIVE_ROOT", str(PROJECT_DIR / "images"))
)
IMAGE_FORMAT = _env_text("ANNADRISHTA_IMAGE_FORMAT", "png").lower()
IMAGE_JPEG_QUALITY = _env_int("ANNADRISHTA_IMAGE_JPEG_QUALITY", 95)
TELEMETRY_ASSOCIATION_MAX_AGE_SECONDS = _env_float(
    "ANNADRISHTA_TELEMETRY_ASSOCIATION_MAX_AGE_SECONDS", 2.0
)
CAPTURE_GROUND_FOOTPRINT_M = _env_float(
    "ANNADRISHTA_CAPTURE_GROUND_FOOTPRINT_M", 10.0
)
CAPTURE_OVERLAP_FRACTION = _env_float(
    "ANNADRISHTA_CAPTURE_OVERLAP_FRACTION", 0.25
)
CAPTURE_DEFAULT_GROUND_SPEED_MPS = _env_float(
    "ANNADRISHTA_CAPTURE_DEFAULT_GROUND_SPEED_MPS", 1.2
)


def configuration_summary() -> dict[str, object]:
    """Return safe configuration details for startup diagnostics."""
    return {
        "camera_source": CAMERA_SOURCE,
        "camera_size": f"{CAMERA_WIDTH}x{CAMERA_HEIGHT}",
        "camera_fps": CAMERA_FPS,
        "mqtt_enabled": MQTT_ENABLED,
        "mqtt_broker": f"{MQTT_BROKER_HOST}:{MQTT_BROKER_PORT}",
        "mqtt_username_configured": bool(MQTT_USERNAME),
        "mqtt_password_configured": bool(MQTT_PASSWORD),
        "mavlink_endpoint": MAVLINK_CONNECTION_STRING,
    }
