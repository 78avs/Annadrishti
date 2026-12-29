"""The complete takeoff-to-landing mission, shared by the Pi uploader and PC planner.

Standard library only, so the dashboard can import it without any Pi dependencies.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

# MAVLink command and frame numbers (MAV_CMD_*, MAV_FRAME_*).
NAV_WAYPOINT, NAV_LOITER_TIME, NAV_LAND, NAV_TAKEOFF, DO_CHANGE_SPEED = 16, 19, 21, 22, 178
FRAME_GLOBAL, FRAME_MISSION, FRAME_RELATIVE_ALT = 0, 2, 3

HASH_KEYS = ("home", "fence_poly", "fence_action", "profile", "waypoints")
FENCE_ACTIONS = ("RTL", "Brake")
MAX_ALTITUDE_M = 120.0
MAX_HOLD_S = 300


def plan_sha256(plan: dict[str, Any]) -> str:
    body = {key: plan[key] for key in HASH_KEYS}
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def validate_profile(profile: dict[str, Any]) -> None:
    if not 1 <= float(profile["takeoff_alt_m"]) <= MAX_ALTITUDE_M:
        raise ValueError(f"Takeoff height must be between 1 and {MAX_ALTITUDE_M:.0f} m")
    for key, label in (("takeoff_hold_s", "Takeoff hold"), ("first_wp_hold_s", "First waypoint hold")):
        value = profile[key]
        # ArduPilot stores hold times as whole seconds.
        if isinstance(value, bool) or int(value) != value or not 0 <= value <= MAX_HOLD_S:
            raise ValueError(f"{label} must be a whole number of seconds from 0 to {MAX_HOLD_S}")


def build_items(plan: dict[str, Any]) -> list[dict[str, Any]]:
    """Return ordered mission items; an item's index is its flight-controller sequence.

    Sequence 0 is ArduPilot's reserved home slot. The final waypoint is the
    return to the takeoff point, which is followed by the landing.
    """
    home, profile, waypoints = plan["home"], plan["profile"], plan["waypoints"]

    def item(role: str, command: int, lat: float, lon: float, alt: float,
             frame: int = FRAME_RELATIVE_ALT, param1: float = 0.0, param2: float = 0.0,
             param3: float = 0.0) -> dict[str, Any]:
        return {"role": role, "command": command, "frame": frame, "lat": float(lat), "lon": float(lon),
                "alt": float(alt), "param1": float(param1), "param2": float(param2),
                "param3": float(param3), "param4": 0.0}

    takeoff_alt = profile["takeoff_alt_m"]
    items = [item("home", NAV_WAYPOINT, home["lat"], home["lon"], 0, frame=FRAME_GLOBAL),
             item("takeoff", NAV_TAKEOFF, home["lat"], home["lon"], takeoff_alt)]
    if profile["takeoff_hold_s"]:
        items.append(item("takeoff_hold", NAV_LOITER_TIME, home["lat"], home["lon"], takeoff_alt,
                          param1=profile["takeoff_hold_s"]))
    speed = None
    for index, wp in enumerate(waypoints):
        if speed is None or abs(float(wp["speed"]) - speed) > 0.01:
            speed = float(wp["speed"])
            items.append(item("speed", DO_CHANGE_SPEED, 0, 0, 0, frame=FRAME_MISSION,
                              param1=1, param2=speed, param3=-1))
        role = "return" if index == len(waypoints) - 1 else "survey"
        items.append(item(role, NAV_WAYPOINT, wp["lat"], wp["lon"], wp["alt"],
                          param1=profile["first_wp_hold_s"] if index == 0 else 0))
    items.append(item("land", NAV_LAND, home["lat"], home["lon"], 0))
    return items


def survey_range(plan: dict[str, Any]) -> tuple[int, int]:
    """Sequences of the first survey waypoint and of the return leg."""
    roles = [entry["role"] for entry in build_items(plan)]
    return roles.index("survey"), roles.index("return")
