"""Choose camera settings, and hold them unchanged for a whole mission.

Auto lets the camera adjust itself until the drone reaches the first field waypoint. The light
measured there is then turned into one fixed shutter, gain and white balance until landing.
Manual uses the saved shutter and gain all the time, and fixes white balance at the same moment.
"""
from __future__ import annotations

import math
import time
from typing import Any

WHITE_BALANCE = {"auto": 0, "daylight": 5, "cloudy": 6}  # libcamera AwbMode values
DEFAULTS: dict[str, Any] = {"mode": "auto", "shutter_us": 750, "gain": 2.0, "white_balance": "auto",
                            "brightness": 0.0, "sharpness": 1.0, "contrast": 1.0, "saturation": 1.0}
LIMITS = {"shutter_us": (100, 20_000), "gain": (1.0, 8.0), "brightness": (-2.0, 2.0),
          "sharpness": (0.0, 4.0), "contrast": (0.5, 2.0), "saturation": (0.0, 2.0)}
MAX_GAIN = LIMITS["gain"][1]
SETTLE_S = 1.0  # time the camera needs to adjust itself after a change


def validate_settings(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != set(DEFAULTS):
        raise ValueError("Camera settings are incomplete or contain unknown entries")
    if value["mode"] not in ("auto", "manual"):
        raise ValueError("Camera mode must be auto or manual")
    if value["white_balance"] not in WHITE_BALANCE:
        raise ValueError(f"White balance must be one of: {', '.join(WHITE_BALANCE)}")
    checked = {"mode": value["mode"], "white_balance": value["white_balance"]}
    for name, (low, high) in LIMITS.items():
        number = value[name]
        if isinstance(number, bool) or not isinstance(number, (int, float)) or not low <= number <= high:
            raise ValueError(f"{name} must be between {low} and {high}")
        checked[name] = int(number) if name == "shutter_us" else float(number)
    return checked


def sharp_shutter_us(altitude_m: float, speed_ms: float, fov_deg: float, pixels: int) -> int:
    """The longest shutter that moves the ground by no more than one pixel."""
    metres_per_pixel = 2 * max(0.5, altitude_m) * math.tan(math.radians(fov_deg / 2)) / pixels
    return int(min(LIMITS["shutter_us"][1], max(LIMITS["shutter_us"][0], 1e6 * metres_per_pixel / max(0.2, speed_ms))))


def choose_exposure(needed: float, sharp_us: int) -> tuple[int, float]:
    """Split the needed light (shutter in microseconds x gain) into shutter and gain.

    Sharpness first, then gain. Only when gain runs out is up to 3 pixels of blur accepted.
    """
    shutter = min(float(sharp_us), needed)
    if needed / shutter > MAX_GAIN:
        shutter = min(needed / MAX_GAIN, 3.0 * sharp_us)
    shutter = min(LIMITS["shutter_us"][1], max(LIMITS["shutter_us"][0], shutter))
    return int(shutter), round(min(MAX_GAIN, max(1.0, needed / shutter)), 2)


def judge_light(frame: Any) -> dict[str, Any]:
    small = frame[::8, ::8].astype("float32")
    mean, clipped = float(small.mean()), float((small.max(2) >= 250).mean())
    verdict = "too dark" if mean < 40 else "too bright" if clipped > 0.10 or mean > 215 else "good"
    return {"light": verdict, "mean": round(mean), "clipped_pct": round(100 * clipped, 1)}


class CameraControl:
    """Used only by the camera thread."""

    def __init__(self, fov_deg: float, pixels: int) -> None:
        self.fov_deg, self.pixels = fov_deg, pixels
        self.camera: Any = None
        self.settings = dict(DEFAULTS)
        self.fixed: dict[str, Any] | None = None
        self._adjusting_since = 0.0

    @property
    def locked(self) -> bool:
        return self.fixed is not None

    def use(self, camera: Any) -> None:
        """Start with this camera. After a camera restart in flight, the locked values are kept."""
        self.camera = camera
        camera.apply(self.fixed if self.locked else self._starting())
        self._adjusting_since = time.monotonic()

    def change(self, settings: dict[str, Any]) -> None:
        self.settings = settings
        self.release()

    def release(self) -> None:
        self.fixed = None
        self.camera.apply(self._starting())
        self._adjusting_since = time.monotonic()

    def _starting(self) -> dict[str, Any]:
        s = self.settings
        controls = {"AwbEnable": True, "AwbMode": WHITE_BALANCE[s["white_balance"]], "Sharpness": s["sharpness"],
                    "Contrast": s["contrast"], "Saturation": s["saturation"]}
        if s["mode"] == "manual":
            return {**controls, "AeEnable": False, "ExposureTime": s["shutter_us"], "AnalogueGain": s["gain"]}
        return {**controls, "AeEnable": True}

    def lock(self, altitude_m: float, speed_ms: float) -> dict[str, Any]:
        """Measure the light now, fix every setting and wait until the camera really uses them."""
        time.sleep(max(0.0, SETTLE_S - (time.monotonic() - self._adjusting_since)))
        frame = self.camera.read(timeout=2.0)
        if frame is None:
            raise RuntimeError("Camera returned no frame")
        used = self.camera.last_settings
        s = self.settings
        if s["mode"] == "auto" and not (used.get("shutter_us") and used.get("analogue_gain")):
            # Without a measurement, photos on automatic are better than no photos.
            self.fixed = self._starting()
            return self.fixed
        if s["mode"] == "manual":
            shutter, gain = s["shutter_us"], s["gain"]
        else:
            needed = float(used["shutter_us"]) * float(used["analogue_gain"]) * max(1.0, float(used["digital_gain"] or 1))
            needed *= 2 ** s["brightness"]
            if judge_light(frame)["clipped_pct"] > 2:
                needed *= 0.8  # keep detail in bright leaves
            shutter, gain = choose_exposure(needed, sharp_shutter_us(altitude_m, speed_ms, self.fov_deg, self.pixels))
        fixed = {"AeEnable": False, "ExposureTime": shutter, "AnalogueGain": gain, "Sharpness": s["sharpness"],
                 "Contrast": s["contrast"], "Saturation": s["saturation"]}
        if used.get("colour_gains"):
            fixed.update(AwbEnable=False, ColourGains=tuple(used["colour_gains"]))
        self.camera.apply(fixed)
        self.fixed = fixed
        for _ in range(15):
            self.camera.read(timeout=2.0)
            used = self.camera.last_settings
            if abs((used["shutter_us"] or 0) - shutter) <= 0.05 * shutter + 30 and abs(used["analogue_gain"] - gain) <= 0.1 * gain:
                break
        return fixed
