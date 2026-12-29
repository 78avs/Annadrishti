"""Scanned area and affected spots, worked out from photo positions."""
from __future__ import annotations

import math
import os
from dataclasses import dataclass
from typing import Any

from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union

import mission_planner

# Standard OV5647 lens in the Pi's 1080p sensor mode, which uses only the middle of
# the sensor, mounted with the long side of the photo across the flight direction.
# Replace these with measured values once the camera is calibrated.
ACROSS_FOV_DEG = float(os.getenv("CAMERA_ACROSS_TRACK_FOV_DEG", "41"))
ALONG_FOV_DEG = float(os.getenv("CAMERA_VIEW_ALONG_TRACK_DEG", "24"))
MIN_ALTITUDE_M = 1.0
SPOT_RADIUS_M = 5.0
SQ_M_PER_ACRE = 4046.856


@dataclass(frozen=True)
class Coverage:
    scanned: Any            # shapely geometry in metres (UTM)
    field: Polygon | None   # field boundary in the same coordinates
    forward: Any            # longitude/latitude to metres
    photos: int

    @property
    def scanned_m2(self) -> float:
        return self.scanned.area

    @property
    def percent(self) -> float | None:
        return 100 * self.scanned.area / self.field.area if self.field is not None and self.field.area else None


def acres(square_metres: float) -> float:
    return square_metres / SQ_M_PER_ACRE


def _half_width(altitude: float, fov_deg: float) -> float:
    return altitude * math.tan(math.radians(fov_deg / 2))


def _located(row: dict[str, Any]) -> bool:
    return row.get("lat") is not None and row.get("lon") is not None


def measure(photos: list[dict[str, Any]], field_poly: list[dict[str, float]] | None = None) -> Coverage | None:
    """Estimate the ground seen by one mission's survey photos, inside the field if it is known.

    Neighbouring photos are joined only when their views overlap along the path, so
    missed photos show up as gaps instead of being counted as scanned.
    """
    usable = sorted((p for p in photos if _located(p) and not p.get("manual")
                     and (p.get("alt_m") or 0) >= MIN_ALTITUDE_M), key=lambda p: p["ts_utc"])
    if not usable:
        return None
    forward, _ = mission_planner.utm_transformers(usable[0]["lat"], usable[0]["lon"])
    shapes, previous = [], None
    for photo in usable:
        here = forward.transform(photo["lon"], photo["lat"])
        along, across = _half_width(photo["alt_m"], ALONG_FOV_DEG), _half_width(photo["alt_m"], ACROSS_FOV_DEG)
        # Heading is unknown for a single photo, so count only what is certainly in view.
        shapes.append(Point(here).buffer(min(along, across)))
        if previous:
            there, prev_along, prev_across = previous
            if 0.01 < math.dist(here, there) <= along + prev_along:
                shapes.append(LineString([there, here]).buffer(min(across, prev_across), cap_style="flat"))
        previous = (here, along, across)
    scanned, field = unary_union(shapes), None
    if field_poly:
        field = Polygon([forward.transform(p["lon"], p["lat"]) for p in field_poly])
        scanned = scanned.intersection(field)
    return Coverage(scanned, field, forward, len(usable))


def affected_spots(detections: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group nearby detections of the same disease, most confident first; skip false positives."""
    waiting = sorted((d for d in detections if d["review"] != "false_positive" and "healthy" not in d["class_name"].lower()),
                     key=lambda d: -float(d["conf"]))
    spots: list[dict[str, Any]] = []
    located = [d for d in waiting if _located(d)]
    forward = mission_planner.utm_transformers(located[0]["lat"], located[0]["lon"])[0] if located else None
    for d in waiting:
        xy = forward.transform(d["lon"], d["lat"]) if _located(d) else None
        match = next((s for s in spots if xy and s["xy"] and s["class_name"] == d["class_name"]
                      and s["mission_id"] == d["mission_id"] and math.dist(xy, s["xy"]) <= SPOT_RADIUS_M), None)
        if match:
            match["photos"] += 1
            match["verified"] = match["verified"] or d["review"] == "verified"
        else:
            spots.append({"class_name": d["class_name"], "mission_id": d["mission_id"], "conf": float(d["conf"]),
                          "lat": d.get("lat"), "lon": d.get("lon"), "xy": xy, "photos": 1,
                          "verified": d["review"] == "verified", "thumb_file": d.get("thumb_file")})
    for number, spot in enumerate(spots, 1):
        spot["number"] = number
    return spots


def checking_state(health: dict[str, Any]) -> str | None:
    """The detection state in one health report, allowing for light. None when no photo had been judged yet."""
    state = health.get("detection_state")
    if state != "running":
        return state
    light = (health.get("camera_settings") or {}).get("light")
    return None if light is None else "too dark" if light == "too dark" else "running"


def detection_coverage(states: list[str | None]) -> str:
    """Whether detection ran during the survey, from the Pi's own reports: full, partial, dark, off or unknown."""
    known = [s for s in states if s]
    if not known:
        return "unknown"
    running = sum(s == "running" for s in known)
    return "full" if running == len(known) else "partial" if running else "dark" if "too dark" in known else "off"
