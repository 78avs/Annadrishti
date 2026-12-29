"""Pi connection status and ready-to-fly checks. Pure functions; nothing here controls the drone."""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from typing import Any

PI_TIMEOUT_S = 15
TELEMETRY_MAX_AGE_S = 5
CLOCK_SKEW_S = 5
MIN_SATS = 8
BATTERY_READY_PCT, BATTERY_MIN_PCT = 80, 50
STORAGE_READY_GB, STORAGE_MIN_GB = 5, 1
MAX_CPU_TEMP_C = 75
TAKEOFF_POINT_RADIUS_M = 5

OK, WARN, FAIL = "ok", "warn", "fail"


@dataclass(frozen=True)
class Check:
    name: str
    state: str
    detail: str


def _age_s(stamp: str | None, now: datetime) -> float | None:
    try:
        return (now - datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))).total_seconds()
    except (TypeError, ValueError):
        return None


def describe_age(seconds: float | None) -> str:
    if seconds is None:
        return "never seen"
    for size, unit in ((86400, "day"), (3600, "h"), (60, "min")):
        if seconds >= size:
            count = int(seconds // size)
            return f"last seen {count} {unit}{'s' if unit == 'day' and count > 1 else ''} ago"
    return f"last seen {max(0, int(seconds))} s ago"


def pi_status(last_seen: str | None, reported: str | None, broker_reachable: bool, now: datetime) -> tuple[str, str]:
    """Judge the Pi by when it last spoke, not by the last status it left behind.

    The broker runs on the Pi, so a sudden power loss can never be announced and
    the saved status would stay ONLINE.
    """
    age = _age_s(last_seen, now)
    detail = describe_age(age)
    if reported == "OFFLINE":
        return "OFFLINE", detail
    if age is not None and age <= PI_TIMEOUT_S:
        return "ONLINE", detail
    return ("NO DATA" if broker_reachable else "OFFLINE"), detail


def telemetry_is_fresh(payload: dict[str, Any], now: datetime, max_age_s: float = TELEMETRY_MAX_AGE_S) -> bool:
    age = _age_s(payload.get("ts_utc"), now)
    # The Pi and PC clocks can differ slightly in either direction.
    return age is not None and -CLOCK_SKEW_S <= age <= max_age_s


def telemetry_reports_disarmed(payload: dict[str, Any]) -> bool:
    value = payload.get("armed")
    return value is False or (isinstance(value, (int, float)) and not isinstance(value, bool) and value == 0) or (
        isinstance(value, str) and value.strip().lower() in {"false", "0", "disarmed"})


def distance_m(a: dict[str, Any], b: dict[str, Any]) -> float:
    lat1, lat2 = math.radians(a["lat"]), math.radians(b["lat"])
    dlat, dlon = lat2 - lat1, math.radians(b["lon"] - a["lon"])
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 2 * 6_371_000 * math.asin(min(1.0, math.sqrt(h)))


def in_flight(telemetry: dict[str, Any], now: datetime) -> bool:
    return (telemetry_is_fresh(telemetry, now) and telemetry.get("armed") is not None
            and not telemetry_reports_disarmed(telemetry))


def ready_checks(pi_state: str, pi_detail: str, telemetry: dict[str, Any], health: dict[str, Any],
                 latest_plan: dict[str, Any] | None, now: datetime) -> list[Check]:
    checks = [Check("Raspberry Pi", OK if pi_state == "ONLINE" else FAIL, f"{pi_state.capitalize()}, {pi_detail}")]
    # Old readings must never count towards readiness.
    h = health if pi_state == "ONLINE" else {}
    t = telemetry if telemetry_is_fresh(telemetry, now) else {}

    def add(name: str, state: str, detail: str) -> None:
        checks.append(Check(name, state, detail))

    def add_unknown(name: str, source: dict[str, Any], text: str = "Not reported") -> None:
        add(name, FAIL, text if source else "No current data")

    if t:
        add("Pixhawk link", OK, "Live telemetry")
        add("Disarmed", OK if telemetry_reports_disarmed(t) else FAIL,
            "Disarmed" if telemetry_reports_disarmed(t) else "The drone is armed")
    else:
        add_unknown("Pixhawk link", t)
    fix, sats = int(t.get("gps_fix") or 0), int(t.get("sats") or 0)
    if t:
        add("GPS", OK if fix >= 3 and sats >= MIN_SATS else FAIL,
            f"{sats} satellites, {'3D fix' if fix >= 3 else 'no 3D fix'} (needs {MIN_SATS} and a 3D fix)")
    else:
        add_unknown("GPS", t)
    battery = t.get("batt_pct")
    if battery is None:
        add_unknown("Battery", t)
    else:
        state = OK if battery >= BATTERY_READY_PCT else WARN if battery >= BATTERY_MIN_PCT else FAIL
        add("Battery", state, f"{battery:.0f}%" + ("" if state == OK else f" (aim for {BATTERY_READY_PCT}% or more)"))
    prearm = t.get("prearm_ok")
    if prearm is None:
        add("Pixhawk safety checks", WARN if t else FAIL, "Not reported" if t else "No current data")
    else:
        add("Pixhawk safety checks", OK if prearm else FAIL,
            "Passed" if prearm else "Failed; see the message in Mission Planner or QGroundControl")

    if "camera_ok" in h:
        add("Camera", OK if h["camera_ok"] else FAIL, "Working" if h["camera_ok"] else h.get("camera_error") or "Not ready")
    else:
        add_unknown("Camera", h)
    light = (h.get("camera_settings") or {}).get("light")
    if h:
        add("Light", OK if light == "good" else WARN,
            "Good in the latest photo" if light == "good" else
            f"{str(light).capitalize()} in the latest photo; take a new test photo" if light else
            "Not measured yet; take a test photo in the Camera tab")
    detection = h.get("detection_state")
    add("Disease detection", OK if detection == "running" else WARN if h else FAIL,
        "Running" if detection == "running" else f"{str(detection or 'not reported').capitalize()}; photos are still saved"
        if h else "No current data")
    free = h.get("sd_free_gb")
    if free is None:
        add_unknown("Pi storage", h)
    else:
        add("Pi storage", OK if free >= STORAGE_READY_GB else WARN if free >= STORAGE_MIN_GB else FAIL, f"{free:.1f} GB free")
    temp = h.get("cpu_temp_c")
    if h:
        hot = temp is not None and temp >= MAX_CPU_TEMP_C
        add("Pi power and temperature", WARN if hot or h.get("throttled") or temp is None else OK,
            "Temperature not reported" if temp is None
            else f"{temp:.0f} °C" + (", has had low power or overheated" if h.get("throttled") else ""))

    loaded, home = h.get("loaded_mission_sha256"), h.get("loaded_mission_home")
    if not loaded:
        add("Mission", FAIL, "No verified mission on the drone" if h else "No current data")
        return checks
    if latest_plan and latest_plan.get("sha256") != loaded:
        add("Mission", FAIL, f"The drone has {h.get('loaded_mission_id')}, not your latest upload")
    else:
        add("Mission", OK, f"{h.get('loaded_mission_id')} uploaded and verified")
    if home and fix >= 3 and t.get("lat") is not None and t.get("lon") is not None:
        away = distance_m(t, home)
        add("At takeoff point", OK if away <= TAKEOFF_POINT_RADIUS_M else FAIL,
            f"{away:.1f} m from the planned takeoff and landing point")
    else:
        add("At takeoff point", FAIL, "Needs a GPS position")
    return checks


def verdict(checks: list[Check]) -> str:
    states = {check.state for check in checks}
    return FAIL if FAIL in states else WARN if WARN in states else OK
