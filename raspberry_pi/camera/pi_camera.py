"""Raspberry Pi camera backend using Picamera2."""

from __future__ import annotations

import cv2
import numpy as np

from .camera_interface import CameraInterface


class PiCamera(CameraInterface):
    """
    Capture BGR frames from a Raspberry Pi camera.

    Picamera2 is imported only when this backend is instantiated, so the module
    can be imported on a development laptop without Picamera2 installed.
    """

    def __init__(self, width: int = 640, height: int = 480, fps: int = 30):
        try:
            from picamera2 import Picamera2
        except ImportError as exc:
            raise RuntimeError(
                "Picamera2 is unavailable. Install it on Raspberry Pi OS / "
                "your supported Raspberry Pi environment, or select source=gazebo."
            ) from exc

        self._camera = Picamera2()
        config = self._camera.create_video_configuration(
            main={
                "size": (width, height),
                # Picamera2 names formats in reverse: "RGB888" returns the BGR-ordered
                # array that OpenCV expects, while "BGR888" returns RGB.
                "format": "RGB888",
            },
            controls={"FrameRate": fps},
        )
        self._camera.configure(config)
        self._camera.start()
        self._size = (width, height)
        self.last_settings: dict = {}

    def apply(self, controls: dict) -> None:
        """Change exposure, white balance or picture settings. Takes effect within a few frames."""
        self._camera.set_controls(controls)

    def read(self, timeout: float = 1.0) -> np.ndarray | None:
        # Picamera2 capture_array is synchronous; timeout is part of the shared API
        # but is not used by this backend.
        request = self._camera.capture_request()
        try:
            frame = request.make_array("main")
            details = request.get_metadata()
        finally:
            request.release()
        # What the camera really used, which can differ from what was asked for.
        self.last_settings = {
            "size": list(self._size), "shutter_us": details.get("ExposureTime"),
            "analogue_gain": round(float(details.get("AnalogueGain") or 0), 2),
            "digital_gain": round(float(details.get("DigitalGain") or 0), 2),
            "colour_gains": [round(float(x), 3) for x in details.get("ColourGains") or []],
            "sensor_area": list(details.get("ScalerCrop") or []),
        }
        if frame is None:
            return None
        if frame.ndim != 3 or frame.shape[2] != 3:
            raise ValueError(f"Unexpected Picamera2 frame shape: {frame.shape}")
        return np.ascontiguousarray(frame, dtype=np.uint8)

    def release(self) -> None:
        if self._camera is not None:
            self._camera.stop()
            self._camera.close()
            self._camera = None
