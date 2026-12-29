"""Small KML/KMZ to survey-grid planner for the PC dashboard."""
from __future__ import annotations

import math
import sys
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

from pyproj import Transformer
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import nearest_points

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from raspberry_pi.mission_builder import FENCE_ACTIONS, HASH_KEYS, build_items, plan_sha256, validate_profile


def _line_parts(geometry):
    if geometry.is_empty:
        return []
    if geometry.geom_type == "LineString":
        return [geometry] if geometry.length > 0.05 else []
    if hasattr(geometry, "geoms"):
        return [part for item in geometry.geoms for part in _line_parts(item)]
    return []


def _shortest_inside(start, end, polygon):
    """Connect adjacent sweep lanes through the usable polygon only."""
    if Point(start).distance(Point(end)) < 1e-6:
        return [start, end]
    if not polygon.buffer(1e-7).covers(Point(start)) or not polygon.buffer(1e-7).covers(Point(end)):
        raise ValueError("Survey connector endpoint is outside the usable field")
    nodes = [start, end]
    for vertex in list(polygon.exterior.coords)[:-1]:
        if all(math.dist(vertex, point) > 1e-5 for point in nodes):
            nodes.append(vertex)
    graph = [[] for _ in nodes]
    for i in range(len(nodes)):
        for j in range(i + 1, len(nodes)):
            segment = LineString([nodes[i], nodes[j]])
            if polygon.buffer(1e-7).covers(segment):
                graph[i].append((j, segment.length)); graph[j].append((i, segment.length))
    distances, previous, pending = [float("inf")]*len(nodes), [-1]*len(nodes), [(0.0, 0)]
    distances[0] = 0.0
    while pending:
        pending.sort(reverse=True)
        cost, node = pending.pop()
        if cost != distances[node]:
            continue
        if node == 1:
            break
        for nxt, weight in graph[node]:
            candidate = cost + weight
            if candidate < distances[nxt]:
                distances[nxt], previous[nxt] = candidate, node
                pending.append((candidate, nxt))
    if not math.isfinite(distances[1]):
        raise ValueError("No in-field connector exists between survey lanes")
    result, cursor = [], 1
    while cursor != -1:
        result.append(nodes[cursor]); cursor = previous[cursor]
    return list(reversed(result))


def _kml_bytes(path: str | Path) -> bytes:
    path = Path(path)
    if path.suffix.lower() == ".kmz":
        with zipfile.ZipFile(path) as z:
            name = next(n for n in z.namelist() if n.lower().endswith(".kml"))
            return z.read(name)
    return path.read_bytes()


def read_boundary(path: str | Path) -> list[tuple[float, float]]:
    root = ET.fromstring(_kml_bytes(path))
    coordinates = root.find(".//{*}Polygon/{*}outerBoundaryIs/{*}LinearRing/{*}coordinates")
    if coordinates is None or not coordinates.text:
        raise ValueError("KML must contain a Polygon outer boundary")
    points = []
    for item in coordinates.text.split():
        parts = item.split(",")
        points.append((float(parts[1]), float(parts[0])))
    if len(points) < 4:
        raise ValueError("Boundary needs at least three distinct points")
    return points


def utm_transformers(lat: float, lon: float) -> tuple[Transformer, Transformer]:
    """Longitude/latitude to metres for this location, and back."""
    epsg = (32600 if lat >= 0 else 32700) + int((lon + 180) / 6) + 1
    return (Transformer.from_crs("EPSG:4326", f"EPSG:{epsg}", always_xy=True),
            Transformer.from_crs(f"EPSG:{epsg}", "EPSG:4326", always_xy=True))


def generate(boundary: list[tuple[float, float]], altitude: float, spacing: float,
             margin: float, angle: float, speed: float, fence_action: str,
             home: tuple[float, float] | None = None, geofence_buffer: float = 10.0,
             takeoff_alt: float = 5.0, takeoff_hold_s: int = 5, first_wp_hold_s: int = 3) -> dict:
    profile = {"takeoff_alt_m": float(takeoff_alt), "takeoff_hold_s": int(takeoff_hold_s),
               "first_wp_hold_s": int(first_wp_hold_s)}
    validate_profile(profile)
    if fence_action not in FENCE_ACTIONS:
        raise ValueError(f"Fence action must be one of {', '.join(FENCE_ACTIONS)}")
    if altitude <= 0 or spacing <= 0 or speed <= 0 or margin < 0 or geofence_buffer < 0:
        raise ValueError("Altitude, spacing, and speed must be positive; margins cannot be negative")
    lat0 = sum(p[0] for p in boundary[:-1]) / max(1, len(boundary) - 1)
    lon0 = sum(p[1] for p in boundary[:-1]) / max(1, len(boundary) - 1)
    forward, inverse = utm_transformers(lat0, lon0)
    poly = Polygon([forward.transform(lon, lat) for lat, lon in boundary])
    if not poly.is_valid or poly.is_empty:
        raise ValueError("Boundary polygon is invalid")
    home = home or (lat0, lon0)
    home_lat, home_lon = home
    if not -90 <= home_lat <= 90 or not -180 <= home_lon <= 180:
        raise ValueError("Home latitude or longitude is outside the valid range")
    home_xy = forward.transform(home_lon, home_lat)
    usable = poly.buffer(-margin, join_style="mitre") if margin else poly
    if not poly.is_valid or usable.is_empty or usable.geom_type != "Polygon":
        raise ValueError("Boundary is invalid or too small after the fence margin")
    cx, cy = usable.centroid.x, usable.centroid.y
    rad = math.radians(-angle)
    def rotate(x, y, sign):
        a = math.radians(angle) * sign
        return (cx + math.cos(a)*(x-cx) - math.sin(a)*(y-cy),
                cy + math.sin(a)*(x-cx) + math.cos(a)*(y-cy))
    rotated = Polygon([rotate(x, y, -1) for x, y in usable.exterior.coords])
    minx, miny, maxx, maxy = rotated.bounds
    ys, y = [], miny + spacing / 2
    while y <= maxy:
        ys.append(y); y += spacing
    lanes = []
    for i, scan_y in enumerate(ys):
        line = LineString([(minx - 1, scan_y), (maxx + 1, scan_y)])
        parts = sorted(_line_parts(rotated.intersection(line)), key=lambda p: p.bounds[0])
        if i % 2: parts.reverse()
        for part in parts:
            coords = list(part.coords)
            if i % 2: coords.reverse()
            lane = []
            for x, yy in coords:
                xx, yyy = rotate(x, yy, 1)
                lane.append((xx, yyy))
            if len(lane) >= 2:
                lanes.append(lane)
    if not lanes:
        raise ValueError("No survey lanes fit inside this boundary")
    local_route = []
    for lane in lanes:
        if not local_route:
            local_route.extend(lane)
            continue
        connector = _shortest_inside(local_route[-1], lane[0], usable)
        local_route.extend(connector[1:])
        local_route.extend(lane[1:])
    route = []
    for x, y in local_route:
        lon, lat = inverse.transform(x, y)
        route.append({"seq": len(route)+1, "lat": lat, "lon": lon,
                      "alt": float(altitude), "speed": float(speed)})
    if len(route) < 2:
        raise ValueError("No survey lanes fit inside this boundary")
    # The older planner keeps the survey route distinct from the home transit legs.
    first_xy = forward.transform(route[0]["lon"], route[0]["lat"])
    last_xy = forward.transform(route[-1]["lon"], route[-1]["lat"])
    corridor_half_width = max(2.0, geofence_buffer)
    nearest = nearest_points(Point(home_xy), poly)[1]
    field_area = poly.buffer(geofence_buffer, join_style="round")
    corridor = Point(home_xy).buffer(corridor_half_width)
    for endpoint in (first_xy, last_xy, (nearest.x, nearest.y)):
        corridor = corridor.union(LineString([home_xy, endpoint]).buffer(
            corridor_half_width, cap_style="flat", join_style="round"))
    geofence = field_area.union(corridor)
    if geofence.geom_type == "MultiPolygon":
        geofence = geofence.convex_hull
    if geofence.geom_type != "Polygon" or not geofence.is_valid:
        raise ValueError("Could not construct a valid single-polygon geofence")
    geofence = geofence.simplify(0.25, preserve_topology=True)
    if geofence.geom_type != "Polygon" or len(geofence.exterior.coords) - 1 > 70:
        geofence = geofence.simplify(1.0, preserve_topology=True)
    if geofence.geom_type != "Polygon" or len(geofence.exterior.coords) - 1 > 70:
        raise ValueError("Generated geofence exceeds 70 vertices; increase the buffer or simplify the boundary")
    # Add a final home waypoint so the exported route and distance account for return transit.
    route.append({"seq": len(route)+1, "lat": home_lat, "lon": home_lon,
                  "alt": float(altitude), "speed": float(speed), "kind": "home_return"})
    for i, p in enumerate(route):
        p["seq"] = i + 1
        p.setdefault("kind", "survey")
    complete_route = [home_xy] + [forward.transform(p["lon"], p["lat"]) for p in route]
    distance = sum(math.dist(a, b) for a, b in zip(complete_route, complete_route[1:]))
    # Default ArduCopter vertical speeds: 2.5 m/s up, 1.5 m/s down, 0.5 m/s for the last 10 m.
    vertical_s = max(altitude, takeoff_alt) / 2.5 + min(altitude, 10) / 0.5 + max(0, altitude - 10) / 1.5
    seconds = distance / speed + vertical_s + profile["takeoff_hold_s"] + profile["first_wp_hold_s"]
    def to_wgs84(geom):
        result = []
        for x, y in geom.exterior.coords:
            lon, lat = inverse.transform(x, y)
            result.append({"lat": lat, "lon": lon})
        return result
    field = to_wgs84(poly)
    inset = []
    for x, y in usable.exterior.coords:
        lon, lat = inverse.transform(x, y)
        inset.append({"lat": lat, "lon": lon})
    plan = {"field_poly": field, "survey_poly": inset, "fence_poly": to_wgs84(geofence),
            "geofence_buffer_m": float(geofence_buffer), "home": {"lat": home_lat, "lon": home_lon},
            "transit_path": [{"lat": home_lat, "lon": home_lon}, route[0]],
            "return_path": [route[-2], {"lat": home_lat, "lon": home_lon}],
            "fence_action": fence_action, "profile": profile, "waypoints": route, "distance_m": round(distance, 1),
            "est_minutes": round(seconds / 60, 1)}
    plan["sha256"] = plan_sha256(plan)
    return plan


def qgc_wpl(plan: dict) -> str:
    """Export the same takeoff-to-landing mission that the Pi uploads."""
    lines = ["QGC WPL 110"]
    for i, w in enumerate(build_items(plan)):
        params = "\t".join(f"{w[f'param{n}']:g}" for n in range(1, 5))
        lines.append(f"{i}\t{int(i == 0)}\t{w['frame']}\t{w['command']}\t{params}\t"
                     f"{w['lat']:.7f}\t{w['lon']:.7f}\t{w['alt']:.2f}\t1")
    return "\n".join(lines) + "\n"
