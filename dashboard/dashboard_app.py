"""Annadrishti PC dashboard. MQTT ingestion runs in a separate process."""
from __future__ import annotations

import base64
import json
import math
import os
import socket
import subprocess
import sys
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import folium
import paho.mqtt.client as mqtt
import streamlit as st
from streamlit_folium import st_folium

import database as db
import mission_planner
import flight_checks
import user_accounts
import remember_sign_in
import scanned_area
import farmer_report
from raspberry_pi import camera_settings as camera_control

HOST = os.getenv("MQTT_HOST", "127.0.0.1")
PORT = int(os.getenv("MQTT_PORT", "1883"))
PREFIX = os.getenv("MQTT_PREFIX", "drone/s500")
USER = os.getenv("MQTT_USERNAME", "")
PASSWORD = os.getenv("MQTT_PASSWORD", "")
CLASS_COLORS = {"Healthy": "#3fb950", "Anomaly": "#f85149"}
MAX_PHOTOS_PER_REQUEST = 50  # the Pi rejects larger requests
MAPBOX_TOKEN = os.getenv("MAPBOX_ACCESS_TOKEN", "")

st.set_page_config(page_title="Annadrishti • S500", page_icon="🌱", layout="wide")
st.markdown("""<style>
.stApp {background:#0e1117;color:#e6edf3}
[data-testid=stMetric] {background:#161b22;border:1px solid #30363d;border-radius:9px;padding:clamp(8px, .8vw, 12px);min-width:0;overflow:hidden}
[data-testid=stMetricLabel] {font-size:clamp(.72rem, .78vw, .95rem)!important;line-height:1.2!important}
[data-testid=stMetricValue] {font-size:clamp(1rem, 1.45vw, 1.65rem)!important;line-height:1.15!important;white-space:normal!important;overflow-wrap:anywhere!important}
div[data-testid="stAppViewBlockContainer"] {padding-top:clamp(1rem, 2vw, 2rem);max-width:1800px}
h1 {font-size:clamp(1.55rem, 2.3vw, 2.35rem)!important;line-height:1.15!important}
h2 {font-size:clamp(1.25rem, 1.7vw, 1.8rem)!important;line-height:1.2!important}
h3 {font-size:clamp(1.05rem, 1.35vw, 1.4rem)!important;line-height:1.25!important}
button, input, textarea, select {font-size:clamp(.82rem, .92vw, 1rem)!important}
div[data-testid=stVerticalBlockBorderWrapper] {border-color:#30363d!important}
.map-frame {width:100%;overflow:hidden;border:1px solid #30363d;border-radius:10px}
@media(max-width:900px) {
  .block-container {padding-left:1rem!important;padding-right:1rem!important}
  div[data-testid="stHorizontalBlock"] {flex-wrap:wrap!important;gap:.75rem!important}
  div[data-testid="column"] {flex:1 1 100%!important;width:100%!important;min-width:0!important}
  [data-testid="stMetric"] {min-height:unset}
  [data-testid=stMetricValue] {font-size:1.1rem!important}
  h1 {font-size:1.55rem!important}
}
</style>""", unsafe_allow_html=True)
db.init_db()
user_accounts.ensure_tables()
storage_action = st.session_state.pop("_auth_storage_action", "read")
storage_token = st.session_state.pop("_auth_storage_token", "")
browser_token = remember_sign_in.browser_session(storage_action, storage_token, key="agridrone_auth_storage")
if storage_action == "read":
    if browser_token is None:
        st.info("Restoring your sign-in…")
        st.stop()
    if not st.session_state.get("dashboard_user") and browser_token:
        restored_user = user_accounts.session_user(browser_token)
        if restored_user:
            st.session_state["dashboard_user"] = restored_user
            st.session_state["dashboard_token"] = browser_token

if not st.session_state.get("dashboard_user"):
    st.title("🌱 Annadrishti")
    st.caption("S500 crop health dashboard")
    home_page, about_page, sign_in_page, register_page = st.tabs(["Home", "About", "Sign in", "Register"])
    with home_page:
        st.subheader("Welcome")
        st.write("Review crop health missions, monitor aircraft telemetry, and prepare new survey plans.")
        st.info("First time here? Choose **Register** to create an account on this computer. Otherwise, sign in.")
    with about_page:
        st.subheader("About Annadrishti")
        st.write("Annadrishti is the PC dashboard for the S500 crop disease detection project. It combines mission planning, disease detection review, edge health, and local MQTT telemetry.")
        st.caption("The dashboard has no arm, takeoff, land, RTL, or flight-mode controls.")
    with sign_in_page:
        st.subheader("Sign in")
        with st.form("dashboard_sign_in"):
            username = st.text_input("Username")
            password = st.text_input("Password", type="password")
            submitted = st.form_submit_button("Sign in", type="primary")
        if submitted:
            if user_accounts.verify(username, password):
                clean_username = username.strip()
                token = user_accounts.create_session(clean_username)
                st.session_state["dashboard_user"] = clean_username
                st.session_state["dashboard_token"] = token
                st.session_state["_auth_storage_action"] = "write"
                st.session_state["_auth_storage_token"] = token
                st.rerun()
            else:
                st.error("Username or password is incorrect.")
    with register_page:
        st.subheader("Create an account")
        with st.form("dashboard_register"):
            new_username = st.text_input("Username", key="register_username", max_chars=32)
            new_password = st.text_input("Password", type="password", key="register_password")
            confirm_password = st.text_input("Confirm password", type="password", key="register_password_confirm")
            registered = st.form_submit_button("Register", type="primary")
        if registered:
            if new_password != confirm_password:
                st.error("The passwords do not match.")
            else:
                created, result = user_accounts.register(new_username, new_password)
                if not created:
                    st.error(result)
                else:
                    token = user_accounts.create_session(result)
                    st.session_state["dashboard_user"] = result
                    st.session_state["dashboard_token"] = token
                    st.session_state["_auth_storage_action"] = "write"
                    st.session_state["_auth_storage_token"] = token
                    st.rerun()
    st.stop()


def publish(topic: str, payload: dict, qos: int = 1) -> None:
    c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="s500-ground-ui")
    if USER: c.username_pw_set(USER, PASSWORD)
    c.connect(HOST, PORT, 5)
    c.loop_start()
    info = c.publish(topic, json.dumps(payload), qos=qos)
    info.wait_for_publish(timeout=5)
    c.disconnect(); c.loop_stop()
    if info.rc != mqtt.MQTT_ERR_SUCCESS:
        raise RuntimeError(f"MQTT publish failed: {info.rc}")


def number_chart(frame: pd.DataFrame, columns: tuple[str, ...], height: int) -> None:
    """Line chart of the columns that have readings. Streamlit raises an error for a column that is entirely empty."""
    data = frame[[c for c in columns if c in frame]].apply(pd.to_numeric, errors="coerce").dropna(axis=1, how="all")
    if data.empty:
        st.caption("No readings yet.")
        return
    data.index = pd.to_datetime(data.index, utc=True, format="ISO8601")
    st.line_chart(data, height=height)


@st.cache_data(ttl=2, show_spinner=False)
def broker_ok() -> bool:
    try:
        with socket.create_connection((HOST, PORT), timeout=1.0): return True
    except OSError:
        return False


def connection_registry() -> Path:
    path = db.ROOT / "flight_data" / "active_link.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def link_process_running(pid: int) -> bool:
    if os.name == "nt":
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        result = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                                capture_output=True, text=True, creationflags=flags)
        return f'"{pid}"' in result.stdout
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def active_link() -> dict | None:
    path = connection_registry()
    if not path.exists():
        return None
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        return record if link_process_running(int(record["pid"])) else None
    except (OSError, ValueError, KeyError, json.JSONDecodeError):
        return None


def start_link(command: list[str], env: dict, mode: str, endpoint: str) -> None:
    if active_link():
        raise RuntimeError("A telemetry link is already running. Disconnect it before starting another.")
    log_path = db.ROOT / "flight_data" / "connection.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    with log_path.open("ab") as log_file:
        process = subprocess.Popen(command, cwd=db.ROOT, env=env, stdout=log_file,
                                   stderr=subprocess.STDOUT, creationflags=flags)
    record = {"pid": process.pid, "mode": mode, "endpoint": endpoint,
              "started_at": datetime.now(timezone.utc).isoformat()}
    connection_registry().write_text(json.dumps(record, indent=2), encoding="utf-8")


def stop_link() -> None:
    path = connection_registry()
    record = active_link()
    if not record:
        path.unlink(missing_ok=True)
        return
    pid = int(record["pid"])
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                       capture_output=True, creationflags=flags)
    else:
        os.kill(pid, 15)
    if "MQTT" in str(record.get("mode", "")):
        db.set_status("system/connection/internet-mqtt", "DISCONNECTED", datetime.now(timezone.utc).isoformat())
    elif "MAVLink" in str(record.get("mode", "")):
        db.set_status("system/connection/rf-mavlink", "DISCONNECTED", datetime.now(timezone.utc).isoformat())
    path.unlink(missing_ok=True)


def latest_payload(table: str) -> dict:
    row = db.one(f"SELECT payload FROM {table} ORDER BY id DESC LIMIT 1")
    return json.loads(row["payload"]) if row else {}


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def detection_class(name: str | None) -> str:
    """Everything the drone reports that is not healthy counts as an anomaly, so nothing is hidden."""
    return "Healthy" if "healthy" in str(name).lower() else "Anomaly"


def telemetry_is_fresh(payload: dict) -> bool:
    return flight_checks.telemetry_is_fresh(payload, utc_now())


def pi_status() -> tuple[str, str]:
    values = {r["topic"]: r for r in db.rows("SELECT topic,value,updated_at FROM statuses WHERE topic IN (?,?)",
                                             (f"{PREFIX}/status", "system/pi/last_seen"))}
    reported = values.get(f"{PREFIX}/status", {}).get("value")
    last_seen = values.get("system/pi/last_seen", {}).get("updated_at")
    return flight_checks.pi_status(last_seen, reported, broker_ok(), utc_now())


def send_command(command: str, **fields) -> str:
    command_id = str(uuid.uuid4())
    publish(f"{PREFIX}/cmd", {"command_id": command_id, "command": command,
                              "ts_utc": utc_now().isoformat(), **fields})
    return command_id


def request_photos(image_ids: list[str]) -> None:
    """Ask the Pi for full-size photos; the data receiver saves them as they arrive."""
    try:
        send_command("send_photos", image_ids=image_ids)
        for image_id in image_ids:
            db.set_photo_transfer(image_id, "requested")
        st.toast(f"Asked the Pi for {len(image_ids)} photo(s)")
    except Exception as exc:
        st.error(f"Could not request photos: {exc}")


def telemetry_reports_landed(payload: dict) -> bool:
    for key in ("landed", "is_landed", "on_ground"):
        value = payload.get(key)
        if value is True or (isinstance(value, str) and value.strip().lower() in {"true", "yes", "landed", "on_ground"}):
            return True
    state = payload.get("landed_state")
    if isinstance(state, (int, float)) and int(state) == 1:
        return True
    return isinstance(state, str) and state.strip().upper() in {
        "1", "LANDED", "ON_GROUND", "MAV_LANDED_STATE_ON_GROUND"
    }


def telemetry_rows(limit: int = 300) -> list[dict]:
    return [json.loads(r["payload"]) for r in db.rows(
        "SELECT payload FROM telemetry ORDER BY id DESC LIMIT ?", (limit,))][::-1]


def current_mission() -> str | None:
    """The mission on the drone, or None when it is finished and a new one has not been uploaded."""
    telemetry = latest_payload("telemetry")
    mission_id = str(telemetry.get("mission_id") or "").strip()
    if mission_id in ("", "unassigned"):
        return None
    # A finished mission flown again is live again until it lands.
    if db.is_finished(mission_id) and not flight_checks.in_flight(telemetry, utc_now()):
        return None
    return mission_id


def detections_for(mission: str) -> list[dict]:
    if mission != "All missions":
        return db.rows("SELECT * FROM detections WHERE mission_id=? ORDER BY ts_utc DESC", (mission,))
    return db.rows("SELECT * FROM detections ORDER BY ts_utc DESC LIMIT 500")


def fmt(value, unit="", digits=1):
    try: return f"{float(value):.{digits}f}{unit}"
    except (TypeError, ValueError): return "—"


def add_point(m, lat, lon, label, color="#1976d2", tooltip=None, radius=6):
    folium.CircleMarker([lat, lon], radius=radius, color="white", weight=2,
                        fill=True, fill_color=color, fill_opacity=0.95,
                        tooltip=tooltip or label, popup=label).add_to(m)


def render_map(m, height=500):
    return render_interactive_map(m, "live_monitor_map", height)


def add_satellite_layer(m, selected="Esri satellite (default)", control=True):
    # Keep the existing satellite base as the default; open imagery can be sparse.
    folium.TileLayer(
        tiles="https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
        attr="Tiles © Esri — Source: Esri, Maxar, Earthstar Geographics, and the GIS User Community",
        name="Esri satellite (default)", overlay=False, control=control,
        max_native_zoom=17, max_zoom=23, show=selected == "Esri satellite (default)",
    ).add_to(m)
    folium.TileLayer(
        tiles="https://global.imagery.hotosm.org/{z}/{x}/{y}.png",
        attr="OpenAerialMap · Open Imagery Network contributors",
        name="OpenAerialMap · open imagery coverage varies", overlay=False, control=control,
        max_native_zoom=22, max_zoom=23,
        show=selected == "OpenAerialMap · open imagery coverage varies",
    ).add_to(m)
    folium.TileLayer(
        tiles="https://tile.openstreetmap.org/{z}/{x}/{y}.png",
        attr='© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap contributors</a>',
        name="OpenStreetMap roadmap", overlay=False, control=control,
        max_native_zoom=19, max_zoom=23, show=selected == "OpenStreetMap roadmap",
    ).add_to(m)
    if MAPBOX_TOKEN:
        folium.TileLayer(
            tiles=f"https://api.mapbox.com/styles/v1/mapbox/satellite-v9/tiles/256/{{z}}/{{x}}/{{y}}?access_token={MAPBOX_TOKEN}",
            attr="© Mapbox © Maxar © OpenStreetMap",
            name="Mapbox Satellite", overlay=False, control=control,
            max_native_zoom=21, max_zoom=23, show=selected == "Mapbox Satellite",
        ).add_to(m)


def render_interactive_map(m, key: str, height: int):
    """Render a user-controlled map and preserve its zoom across data rebuilds."""
    saved_zoom = st.session_state.get(f"_{key}_zoom")
    if saved_zoom is not None:
        m.options["zoom"] = saved_zoom
    return st_folium(m, key=key, height=height, use_container_width=True,
                     returned_objects=["last_clicked", "zoom"])


def flight_svg(track: list[dict], detections: list[dict], current: dict) -> str:
    """Draw the live track and detections without depending on external map tiles."""
    valid_track = [p for p in track if p.get("lat") is not None and p.get("lon") is not None]
    valid_detections = [p for p in detections if p.get("lat") is not None and p.get("lon") is not None]
    points = valid_track + valid_detections
    if current.get("lat") is not None and current.get("lon") is not None:
        points.append(current)
    if not points:
        return ""
    lat0 = sum(p["lat"] for p in points) / len(points)
    lon0 = sum(p["lon"] for p in points) / len(points)
    cos_lat = max(.2, math.cos(math.radians(lat0)))
    xy = lambda p: ((p["lon"]-lon0)*111_320*cos_lat, (p["lat"]-lat0)*111_320)
    projected = [xy(p) for p in points]
    minx, maxx = min(p[0] for p in projected), max(p[0] for p in projected)
    miny, maxy = min(p[1] for p in projected), max(p[1] for p in projected)
    width, height, pad = 900, 460, 48
    dx, dy = max(maxx-minx, 20), max(maxy-miny, 20)
    scale = min((width-2*pad)/dx, (height-2*pad)/dy)
    ox = (width-dx*scale)/2
    oy = (height-dy*scale)/2
    def pos(p):
        x, y = xy(p)
        return ox+(x-minx)*scale, height-oy-(y-miny)*scale
    track_points = " ".join(f"{pos(p)[0]:.1f},{pos(p)[1]:.1f}" for p in valid_track)
    markers = []
    stride = max(1, len(valid_detections)//60)
    for i, d in enumerate(valid_detections):
        if i % stride: continue
        x, y = pos(d)
        color = CLASS_COLORS[detection_class(d.get("class_name"))]
        markers.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="6" fill="{color}" stroke="#fff" stroke-width="2"><title>{d.get("class_name", "Detection")} · {float(d.get("conf",0)):.0%}</title></circle>')
    live = ""
    if current.get("lat") is not None and current.get("lon") is not None:
        x, y = pos(current)
        live = f'<circle cx="{x:.1f}" cy="{y:.1f}" r="9" fill="#58a6ff" stroke="#fff" stroke-width="3"><title>Current aircraft position</title></circle>'
    return f'''<svg viewBox="0 0 {width} {height}" role="img" aria-label="Live flight track and detections" style="display:block;width:100%;height:auto;background:#0d1117;border:1px solid #30363d;border-radius:10px">
    <defs><pattern id="livegrid" width="40" height="40" patternUnits="userSpaceOnUse"><path d="M 40 0 L 0 0 0 40" fill="none" stroke="#21262d" stroke-width="1"/></pattern></defs><rect width="100%" height="100%" fill="url(#livegrid)"/>
    <polyline points="{track_points}" fill="none" stroke="#238636" stroke-width="4" stroke-linecap="round" stroke-linejoin="round"/>{''.join(markers)}{live}
    <text x="18" y="28" fill="#e6edf3" font="bold 14px Arial">LIVE TRACK · {len(valid_detections)} FILTERED DETECTIONS</text></svg>'''


def flight_map(track: list[dict], detections: list[dict], current: dict) -> folium.Map:
    locations = [(p["lat"], p["lon"]) for p in track if p.get("lat") is not None and p.get("lon") is not None]
    locations += [(d["lat"], d["lon"]) for d in detections if d.get("lat") is not None and d.get("lon") is not None]
    if current.get("lat") is not None and current.get("lon") is not None:
        locations.append((current["lat"], current["lon"]))
    center = [sum(p[0] for p in locations)/len(locations), sum(p[1] for p in locations)/len(locations)] if locations else [29.965, 76.814]
    m = folium.Map(location=center, zoom_start=17, tiles=None, control_scale=True)
    add_satellite_layer(m)
    if len(track) > 1:
        line = [[p["lat"], p["lon"]] for p in track if p.get("lat") is not None and p.get("lon") is not None]
        if len(line) > 1: folium.PolyLine(line, color="#238636", weight=4, opacity=.9, tooltip="Flight path").add_to(m)
    for d in detections:
        if d.get("lat") is not None and d.get("lon") is not None:
            add_point(m, d["lat"], d["lon"], f"{d['class_name']} · {float(d['conf']):.0%} · seq {d['seq']}", CLASS_COLORS[detection_class(d["class_name"])], f"{d['class_name']} · {float(d['conf']):.0%}")
    if current.get("lat") is not None:
        add_point(m, current["lat"], current["lon"], "Current drone position", "#58a6ff", "S500 · current position", 8)
    folium.LayerControl(collapsed=True).add_to(m)
    return m


def plan_svg(plan: dict) -> str:
    """Offline, responsive plan drawing. Recomputed on each planner widget rerun."""
    boundary = plan.get("field_poly", plan["fence_poly"])
    inset, geofence, route, home = plan.get("survey_poly", []), plan["fence_poly"], plan["waypoints"], plan["home"]
    all_points = boundary + inset + geofence + route + [home]
    lat0 = sum(p["lat"] for p in boundary) / len(boundary)
    lon0 = sum(p["lon"] for p in boundary) / len(boundary)
    lon_scale = max(.2, math.cos(math.radians(lat0)))
    xy = lambda p: ((p["lon"]-lon0)*111_320*lon_scale, (p["lat"]-lat0)*111_320)
    projected = [xy(p) for p in all_points]
    minx, maxx = min(p[0] for p in projected), max(p[0] for p in projected)
    miny, maxy = min(p[1] for p in projected), max(p[1] for p in projected)
    width, height, pad = 1100, 620, 64
    dx, dy = max(maxx-minx, 1), max(maxy-miny, 1)
    scale = min((width-2*pad)/dx, (height-2*pad)/dy)
    extra_x, extra_y = (width-2*pad-dx*scale)/2, (height-2*pad-dy*scale)/2
    def pos(p):
        x, y = xy(p)
        return pad+extra_x+(x-minx)*scale, height-pad-extra_y-(y-miny)*scale
    def points_text(items):
        return " ".join(f"{pos(p)[0]:.1f},{pos(p)[1]:.1f}" for p in items)
    labels = []
    step = max(1, math.ceil(len(route)/12))
    for i, p in enumerate(route):
        x, y = pos(p)
        first, last = i == 0, i == len(route)-1
        color = "#3fb950" if first else "#f85149" if last else "#58a6ff"
        labels.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="5" fill="{color}" stroke="#fff" stroke-width="2"><title>WP {p["seq"]} · {p["lat"]:.6f}, {p["lon"]:.6f} · {p["alt"]:.1f} m · {p["speed"]:.1f} m/s</title></circle>')
        if first or last or i % step == 0:
            label = "START" if first else "END" if last else str(p["seq"])
            labels.append(f'<text x="{x+9:.1f}" y="{y-8:.1f}" class="wp-label">{label}</text>')
    boundary_text, inset_text = points_text(boundary), points_text(inset)
    geofence_text, route_text = points_text(geofence), points_text(route)
    hx, hy = pos(home)
    return f'''<svg viewBox="0 0 {width} {height}" role="img" aria-label="Survey route and numbered waypoints" style="display:block;width:100%;height:auto;background:#0d1117;border:1px solid #30363d;border-radius:10px">
    <defs><pattern id="grid" width="40" height="40" patternUnits="userSpaceOnUse"><path d="M 40 0 L 0 0 0 40" fill="none" stroke="#21262d" stroke-width="1"/></pattern></defs>
    <style>.wp-label{{font:700 13px Arial,sans-serif;fill:#fff;paint-order:stroke;stroke:#0d1117;stroke-width:4px;stroke-linejoin:round}}</style>
    <rect width="100%" height="100%" fill="url(#grid)"/>
    <polygon points="{geofence_text}" fill="#a371f7" fill-opacity=".05" stroke="#a371f7" stroke-width="4" stroke-dasharray="12 8"/>
    <polygon points="{boundary_text}" fill="#f0883e" fill-opacity=".08" stroke="#f0883e" stroke-width="4"/>
    <polygon points="{inset_text}" fill="#f85149" fill-opacity=".04" stroke="#f85149" stroke-width="2" stroke-dasharray="7 6"/>
    <polyline points="{points_text([home] + route)}" fill="none" stroke="#58a6ff" stroke-width="4" stroke-linecap="round" stroke-linejoin="round"/>
    <circle cx="{hx:.1f}" cy="{hy:.1f}" r="12" fill="#238636" stroke="#fff" stroke-width="3"><title>Home · {home['lat']:.6f}, {home['lon']:.6f}</title></circle>
    <text x="{hx+15:.1f}" y="{hy+5:.1f}" class="wp-label">HOME</text>
    {''.join(labels)}
    <text x="24" y="35" fill="#a371f7" font="bold 15px Arial">GENERATED GEOFENCE (FIELD + HOME + BUFFER)</text>
    <text x="24" y="57" fill="#f0883e" font="bold 15px Arial">FIELD BOUNDARY</text>
    <text x="24" y="79" fill="#f85149" font="bold 15px Arial">SURVEY AREA · BLUE ROUTE INCLUDES HOME TRANSIT</text>
    </svg>'''


def render_plan_maps(plan: dict, key: str, basemap: str) -> dict:
    """Show the whole mission and generated fence together on satellite imagery."""
    field = [[p["lat"], p["lon"]] for p in plan["field_poly"]]
    usable = [[p["lat"], p["lon"]] for p in plan["survey_poly"]]
    fence = [[p["lat"], p["lon"]] for p in plan["fence_poly"]]
    survey = [[p["lat"], p["lon"]] for p in plan["waypoints"][:-1]]
    home = [plan["home"]["lat"], plan["home"]["lon"]]
    field_center = [sum(p[0] for p in field[:-1]) / max(1, len(field)-1),
                    sum(p[1] for p in field[:-1]) / max(1, len(field)-1)]
    m = folium.Map(location=field_center, zoom_start=17, tiles=None, control_scale=True)
    add_satellite_layer(m, selected=basemap, control=False)
    folium.Polygon(fence, color="#bd7bff", weight=4, fill=True, fill_color="#a371f7",
                   fill_opacity=0.10, tooltip="Generated geofence · includes field, home and transit corridors").add_to(m)
    folium.Polygon(field, color="#f0883e", weight=3, fill=True, fill_color="#f0883e",
                   fill_opacity=0.10, tooltip="Uploaded field boundary").add_to(m)
    folium.PolyLine(usable, color="#48d597", weight=2, dash_array="7 6", tooltip="Survey area inset").add_to(m)
    folium.PolyLine(survey, color="#ffd43b", weight=4, tooltip="Survey path and in-field connectors").add_to(m)
    folium.PolyLine([[p["lat"], p["lon"]] for p in plan["transit_path"]], color="#3186ff", weight=5,
                    tooltip="Outbound home transit").add_to(m)
    folium.PolyLine([[p["lat"], p["lon"]] for p in plan["return_path"]], color="#27d7d2", weight=5,
                    tooltip="Return to home").add_to(m)
    folium.Marker(home, tooltip="Home point", popup="Home", icon=folium.Icon(color="blue", icon="home")).add_to(m)
    for i, p in enumerate(plan["waypoints"][:-1]):
        if i == 0 or i == len(survey)-1 or i % max(1, len(survey)//18) == 0:
            folium.CircleMarker([p["lat"], p["lon"]], radius=4, color="white", weight=1,
                                fill=True, fill_color="#ffd43b", fill_opacity=1,
                                tooltip=f"Waypoint {p['seq']} · {p['lat']:.6f}, {p['lon']:.6f}").add_to(m)
    st.subheader("Survey path and geofence")
    return render_interactive_map(m, key, 650)


@st.fragment(run_every="2s")
def status_strip():
    online = broker_ok()
    t = latest_payload("telemetry")
    pi_state, pi_detail = pi_status()
    age = "—"
    if t.get("ts_utc"):
        try: age = f"{max(0, (datetime.now(timezone.utc)-datetime.fromisoformat(t['ts_utc'].replace('Z','+00:00'))).total_seconds()):.1f}s"
        except ValueError: pass
    fresh = telemetry_is_fresh(t)
    drone = "OFFLINE" if not fresh else ("ARMED" if t.get("armed") else "DISARMED")
    display_t = t if fresh else {}
    first = st.columns(4)
    second = st.columns(4)
    first[0].metric("MQTT broker", "ONLINE" if online else "OFFLINE")
    first[1].metric("Raspberry Pi", pi_state, help=pi_detail)
    first[2].metric("Drone", drone)
    first[3].metric("GPS", f"{display_t.get('sats','—')} sats · fix {display_t.get('gps_fix','—')}")
    second[0].metric("Battery", f"{fmt(display_t.get('batt_v'), ' V')} · {fmt(display_t.get('batt_pct'), '%', 0)}")
    second[1].metric("Altitude", fmt(display_t.get("alt_m"), " m"))
    second[2].metric("Speed", fmt(display_t.get("speed_ms"), " m/s"))
    second[3].metric("Telemetry age", age)
    st.caption(f"Raspberry Pi {pi_detail}")
    if pi_state == "NO DATA":
        st.warning("The Pi's message broker is reachable, but no health data is arriving. Either the Pi service or this PC's data receiver has stopped.")


@st.fragment(run_every="2s")
def ready_to_fly():
    now = utc_now()
    st.subheader("Ready to fly")
    telemetry = latest_payload("telemetry")
    if flight_checks.in_flight(telemetry, now):
        st.info("The drone is armed. These checks return after it lands and disarms.")
        if pi_status()[0] == "ONLINE" and (latest_payload("health").get("camera_settings") or {}).get("light") == "too dark":
            st.error("**The latest photo is too dark to check for disease.** Dark photos count as not checked.")
        return
    saved = db.one("SELECT payload FROM plans ORDER BY created_at DESC LIMIT 1")
    checks = flight_checks.ready_checks(*pi_status(), telemetry, latest_payload("health"),
                                    json.loads(saved["payload"]) if saved else None, now)
    result = flight_checks.verdict(checks)
    failed = sum(c.state == flight_checks.FAIL for c in checks)
    warned = sum(c.state == flight_checks.WARN for c in checks)
    if result == flight_checks.FAIL: st.error(f"**Not ready** · {failed} check(s) need attention")
    elif result == flight_checks.WARN: st.warning(f"**Ready, with {warned} warning(s)**")
    else: st.success("**Ready to fly**")
    icons = {flight_checks.OK: "✅", flight_checks.WARN: "⚠️", flight_checks.FAIL: "❌"}
    columns = st.columns(3)
    for i, check in enumerate(checks):
        columns[i % 3].markdown(f"{icons[check.state]} **{check.name}**  \n{check.detail}")
    st.caption("These checks are advice for the pilot. The dashboard cannot arm or stop the drone.")


@st.fragment(run_every="2s")
def mission_finish_control():
    telemetry = latest_payload("telemetry")
    mission_id = current_mission()
    if mission_id != current:
        st.rerun()  # a mission was uploaded or finished: redraw the whole page for it
    st.subheader("Mission run")
    if not mission_id:
        loaded = str(telemetry.get("mission_id") or "")
        if loaded and db.is_finished(loaded):
            st.info(f"**{loaded}** is finished; find it under Review mission in the sidebar. The drone still holds it, "
                    "so upload a new mission in Create Mission before the next flight.")
        else: st.info("No mission yet. Plan one in Create Mission and upload it to the drone.")
        return
    st.markdown(f"Current mission: **{mission_id}**")
    fresh = telemetry_is_fresh(telemetry)
    disarmed = flight_checks.telemetry_reports_disarmed(telemetry)
    landed = telemetry_reports_landed(telemetry)
    if not fresh:
        st.warning("Finish is locked: telemetry must be fresh (under 5 seconds old).")
    elif not disarmed:
        st.warning("Finish is locked: telemetry must report the aircraft disarmed.")
    elif not landed:
        st.warning("Finish is locked: telemetry must explicitly report landed/on-ground.")
    if st.button("Mark mission finished", disabled=not (fresh and disarmed and landed), key="finish_current_mission"):
        db.finish_mission(mission_id, st.session_state["dashboard_user"])
        st.session_state["_start_blank"] = True
        st.rerun()


# Set before any widget is drawn, because Streamlit does not allow changing them afterwards.
if st.session_state.pop("_start_blank", False):
    for name in ("review_mission", "plan_mission_name", "_plan_boundary"):
        st.session_state.pop(name, None)
    st.session_state["_plan_upload"] = st.session_state.get("_plan_upload", 0) + 1
    st.toast("Mission finished. It is now under Review mission.")

st.title("🌱 Annadrishti · S500 Crop Disease Monitor")
status_strip()
st.caption("Telemetry connects through MQTT or read-only MAVLink · Local SQLite · No flight controls in this dashboard")

with st.sidebar:
    st.caption(f"Signed in as **{st.session_state['dashboard_user']}**")
    if st.button("Sign out", key="dashboard_sign_out", width="stretch"):
        user_accounts.revoke_session(st.session_state.get("dashboard_token", ""))
        st.session_state.pop("dashboard_user", None)
        st.session_state.pop("dashboard_token", None)
        st.session_state["_auth_storage_action"] = "clear"
        st.rerun()
    with st.expander("Change password"):
        with st.form("dashboard_change_password", clear_on_submit=True):
            current_password = st.text_input("Current password", type="password", key="change_current")
            changed_password = st.text_input("New password", type="password", key="change_new")
            changed_again = st.text_input("Confirm new password", type="password", key="change_confirm")
            change_clicked = st.form_submit_button("Change password", type="primary", width="stretch")
        if change_clicked:
            if changed_password != changed_again:
                st.error("The new passwords do not match.")
            else:
                changed, message = user_accounts.change_password(
                    st.session_state["dashboard_user"], current_password, changed_password,
                    st.session_state.get("dashboard_token", ""))
                (st.success if changed else st.error)(message)
    st.header("Mission Control")
    current = current_mission()
    past = [m for m in db.review_missions() if m != current]
    picked = st.selectbox("Review mission", ["Current mission", *past, "All missions"], key="review_mission",
                          format_func=lambda m: f"{m} · finished" if m in past and db.is_finished(m) else m)
    # Blank when there is no current mission, so nothing from an old one is shown as live.
    mission = (current or "") if picked == "Current mission" else picked
    st.caption("Pick a finished mission to see its results and exports. All missions combines them.")
    crop = st.selectbox("Crop", ["Wheat / Mustard", "Other"])
    conf_min = st.slider("Confidence threshold", 0.0, 1.0, 0.72, 0.01)
    classes = st.multiselect("Detection classes", list(CLASS_COLORS), default=list(CLASS_COLORS))
    h = latest_payload("health")
    st.subheader("Edge health")
    st.write(f"CPU {fmt(h.get('cpu_temp_c'), '°C')} · load {fmt(h.get('cpu_load_pct'), '%', 0)}")
    st.write(f"Inference {fmt(h.get('fps'), ' FPS')} · queue {h.get('queue_depth','—')}")
    st.write(f"SD free {fmt(h.get('sd_free_gb'), ' GB')}")
    st.subheader("Detection")
    st.caption(f"Currently: {h.get('detection_state', 'not reported')}")
    for label, command in [("Pause detection", "pause_inference"), ("Resume detection", "resume_inference"),
                           ("Take a photo now", "manual_snapshot"), ("Retry unsent results", "flush_queue")]:
        if st.button(label, width="stretch", key=f"cmd_{command}"):
            try:
                st.success(f"Sent · ID {send_command(command)[:8]}")
            except Exception as exc: st.error(f"Could not send command: {exc}")
    last_command = db.one("SELECT command,status,message,ts_utc FROM command_acks ORDER BY id DESC LIMIT 1")
    if last_command:
        st.caption(f"Latest Pi command: {last_command['command']} · {last_command['status']} · {last_command['message'] or ''}")

live_tab, plan_tab, camera_tab, photos_tab, connections_tab, health_tab = st.tabs(
    ["Live Monitor", "Create Mission", "Camera", "Photos", "Connections", "Health & Exports"]
)

@st.fragment(run_every="2s")
def mission_upload(plan: dict, mission_id: str):
    latest = latest_payload("telemetry")
    fresh, disarmed = telemetry_is_fresh(latest), flight_checks.telemetry_reports_disarmed(latest)
    ready = bool(mission_id) and fresh and disarmed and broker_ok()
    if not fresh: st.warning("Upload blocked: no current telemetry from the drone.")
    elif not disarmed: st.warning("Upload blocked: the drone is armed.")
    if st.button("Upload and verify", type="primary", disabled=not ready) and ready:
        upload = {"mission_id": mission_id, **{k: plan[k] for k in (*mission_planner.HASH_KEYS, "sha256")}}
        try:
            publish(f"{PREFIX}/mission/upload", upload)
            # The field outline is only needed here, for scanned area and reports.
            db.save_plan(mission_id, {**upload, "field_poly": plan["field_poly"]})
            st.success(f"Sent {mission_id}; waiting for the Pixhawk to confirm.")
        except Exception as exc: st.error(f"Upload failed: {exc}")
    ack = db.one("SELECT * FROM mission_acks ORDER BY id DESC LIMIT 1")
    if not ack:
        return
    if ack["status"] == "UPLOADED":
        st.success(f"{ack['mission_id']} is on the Pixhawk and was read back correctly. "
                   "To fly: check Ready to fly, arm, switch to Auto, then raise the throttle to the middle.")
    elif ack["status"] == "FAILED": st.error(f"{ack['mission_id']} was not uploaded: {ack['error']}")
    else: st.info(f"{ack['mission_id']}: sending to the Pixhawk…")


def surveyed_mission(selected: str) -> str | None:
    """The chosen mission, or the most recently photographed one when all are selected."""
    if selected != "All missions":
        return selected
    row = db.one("SELECT mission_id FROM photos WHERE manual=0 ORDER BY ts_utc DESC LIMIT 1")
    return row["mission_id"] if row else None


@st.cache_data(show_spinner=False, max_entries=20)
def _measure(mission_id: str, photo_count: int, plan_sha: str | None) -> tuple | None:
    """Cached on the photo count and plan, so it is redone only when either changes."""
    cover = mission_cover(mission_id)
    return (cover.scanned_m2, cover.percent) if cover else None


def mission_field(mission_id: str) -> tuple[str | None, list | None]:
    row = db.one("SELECT payload FROM plans WHERE mission_id=?", (mission_id,))
    plan = json.loads(row["payload"]) if row else {}
    return plan.get("sha256"), plan.get("field_poly")


def mission_cover(mission_id: str):
    photos = db.rows("SELECT ts_utc,lat,lon,alt_m,manual FROM photos WHERE mission_id=? AND manual=0", (mission_id,))
    return scanned_area.measure(photos, mission_field(mission_id)[1])


def scanned_area_metric(slot, selected: str) -> None:
    mission_id = surveyed_mission(selected)
    result = None
    if mission_id:
        count = db.one("SELECT COUNT(*) n FROM photos WHERE mission_id=? AND manual=0", (mission_id,))["n"]
        result = _measure(mission_id, count, mission_field(mission_id)[0])
    if not result:
        slot.metric("Scanned area", "—", help="Appears once survey photos with a GPS position arrive.")
        return
    area, percent = result
    share = f" · {percent:.0f}% of field" if percent is not None else ""
    slot.metric("Scanned area", f"{scanned_area.acres(area):.2f} acres{share}",
                help=f"{mission_id}: estimated from photo positions, height and camera view ({area:.0f} m²).")


def farmer_report_section(selected: str) -> None:
    st.subheader("Farmer report")
    mission_id = surveyed_mission(selected)
    if not mission_id:
        st.info("A report can be made once a mission has survey photos.")
        return
    st.caption(f"One PDF for **{mission_id}**: result, field map, spots to check with map links, and photos. "
               "Detections flagged as false positives are left out.")
    field_name = st.text_input("Farmer or field name (optional)", key="report_field_name", max_chars=60)
    if st.button("Create report", key="create_farmer_report"):
        span = db.one("SELECT MIN(ts_utc) a, MAX(ts_utc) b FROM photos WHERE mission_id=? AND manual=0", (mission_id,))
        states = [scanned_area.checking_state(json.loads(r["payload"])) for r in db.rows(
            "SELECT payload FROM health WHERE ts_utc BETWEEN ? AND ?", (span["a"] or "", span["b"] or ""))]
        try:
            st.session_state["_farmer_report"] = (mission_id, field_name, farmer_report.build(
                mission_id=mission_id, field_name=field_name.strip(), crop=crop,
                flown_at=datetime.fromisoformat(span["a"]).astimezone() if span["a"] else None,
                cover=mission_cover(mission_id), spots=scanned_area.affected_spots(
                    db.rows("SELECT * FROM detections WHERE mission_id=?", (mission_id,))),
                detection=scanned_area.detection_coverage(states), thumb_dir=db.THUMB_DIR))
        except Exception as exc:
            st.error(f"Could not create the report: {exc}")
    made = st.session_state.get("_farmer_report")
    if made and made[:2] == (mission_id, field_name):
        safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in (field_name.strip() or mission_id))
        st.download_button("Download report (PDF)", made[2], f"crop-report-{safe}.pdf", "application/pdf", type="primary")


def render_live_tab():
    ds = detections_for(mission)
    shown = [d for d in ds if detection_class(d["class_name"]) in classes and float(d["conf"]) >= conf_min]
    total = len(ds)
    avg = sum(float(d["conf"]) for d in ds)/total if total else 0
    hp = latest_payload("health")
    c = st.columns(4)
    scanned_area_metric(c[0], mission)
    c[1].metric("Detections", total)
    c[2].metric("Average confidence", f"{avg:.1%}")
    c[3].metric("Uplink queue", hp.get("queue_depth", "—"))
    left, right = st.columns([1.1, 1])
    with left:
        st.subheader("Flight and detection map")
        live = picked == "Current mission"
        track = (telemetry_rows(100) if live else db.mission_track(mission)) if mission else []
        if picked == "All missions": track = []
        t = latest_payload("telemetry") if live else {}
        has_track = any(p.get("lat") is not None and p.get("lon") is not None for p in track)
        has_detection = any(d.get("lat") is not None and d.get("lon") is not None for d in shown)
        if has_track or has_detection or t.get("gps_valid"):
            render_map(flight_map(track, shown, t), height=480)
            st.caption("Satellite imagery · green line: flight track · blue marker: current position · colored markers: detections")
        else:
            st.info("Waiting for aircraft location data." if live else "No flight path or detections were recorded for this selection.")
    with right:
        st.subheader("Detection feed")
        if not mission: st.info("No mission in progress. Detections appear here during the next one.")
        elif not shown: st.info("No detections match these filters.")
        for d in shown[:12]:
            with st.container(border=True):
                a, b = st.columns([1, 4])
                thumb = db.THUMB_DIR / d["thumb_file"] if d.get("thumb_file") else None
                if thumb and thumb.exists(): a.image(str(thumb), width="stretch")
                b.markdown(f"**{d['class_name']} · {float(d['conf']):.0%}**  \nSeq {d['seq']} · {d['ts_utc']}  \n{fmt(d.get('alt_m'),' m')} · {d.get('lat','—')}, {d.get('lon','—')} · `{d['review']}`")
                x, y, z = b.columns(3)
                if x.button("Verify", key=f"v_{d['mission_id']}_{d['seq']}"):
                    db.review_detection(d["mission_id"], int(d["seq"]), "verified"); st.rerun()
                if y.button("Flag false positive", key=f"f_{d['mission_id']}_{d['seq']}"):
                    db.review_detection(d["mission_id"], int(d["seq"]), "false_positive"); st.rerun()
                image_id = json.loads(d["payload"]).get("image_id")
                photo = db.one("SELECT transfer,local_file FROM photos WHERE image_id=?", (image_id,)) if image_id else None
                if photo and photo["transfer"] == "saved":
                    with b.expander("Full photo"): st.image(str(db.PHOTO_DIR / photo["local_file"]))
                elif photo and z.button("Get full photo", key=f"p_{d['mission_id']}_{d['seq']}"):
                    request_photos([image_id])
    st.subheader("Recent edge health")
    health_rows = db.rows("SELECT payload FROM health ORDER BY id DESC LIMIT 60")
    if health_rows:
        frame = pd.DataFrame([json.loads(r["payload"]) for r in health_rows][::-1])
        frame = frame.set_index("ts_utc")
        number_chart(frame, ("infer_ms", "cpu_temp_c"), 180)

def photo_thumbnail(row: dict) -> str | None:
    path = db.THUMB_DIR / row["thumb_file"] if row.get("thumb_file") else None
    if not path or not path.exists():
        return None
    return "data:image/jpeg;base64," + base64.b64encode(path.read_bytes()).decode("ascii")


@st.fragment(run_every="2s")
def photo_transfers():
    recent = db.rows("SELECT * FROM photos WHERE transfer<>'on_pi' ORDER BY transfer_at DESC LIMIT 12")
    if not recent:
        return
    st.markdown("**Downloads**")
    names = {"requested": "Waiting for the Pi", "receiving": "Receiving", "saved": "Saved", "failed": "Failed"}
    st.dataframe(pd.DataFrame([{"Photo": r["image_id"][:8], "Mission": r["mission_id"],
                                "Status": f"{names[r['transfer']]} {r['transfer_note'] or ''}".strip(),
                                "File": r["local_file"] or ""} for r in recent]), width="stretch", hide_index=True)
    st.caption(f"Photos are saved in {db.PHOTO_DIR}")


def render_photos_tab():
    st.subheader("Photos on the Pi")
    st.caption("Full-size photos stay on the Pi until you download them. Diseased and manual photos show a small preview.")
    left, right = st.columns([3, 1], vertical_alignment="bottom")
    kind = left.radio("Show", ["Detections", "Manual", "All"], horizontal=True, key="photo_kind")
    right.button("Refresh list", width="stretch", key="refresh_photos")
    where = {"Detections": "class_name IS NOT NULL", "Manual": "manual=1", "All": "1=1"}[kind]
    args: tuple = ()
    photo_missions = [r["mission_id"] for r in db.rows("SELECT DISTINCT mission_id FROM photos ORDER BY mission_id DESC")]
    chosen = st.selectbox("Mission", ["All missions"] + photo_missions, key="photo_mission")
    if chosen != "All missions":
        where, args = where + " AND mission_id=?", (chosen,)
    photos = db.rows(f"SELECT * FROM photos WHERE {where} ORDER BY ts_utc DESC LIMIT 300", args)
    if not photos:
        st.info("No photos match. They are listed here as the Pi takes them.")
    else:
        table = pd.DataFrame([{"Preview": photo_thumbnail(p), "Taken (UTC)": p["ts_utc"][:19].replace("T", " "),
                               "Mission": p["mission_id"], "Finding": p["class_name"] or ("Manual photo" if p["manual"] else ""),
                               "Confidence": p["conf"], "Size (KB)": round(p["size_bytes"] / 1024) if p["size_bytes"] else None,
                               "On this PC": p["transfer"] == "saved"} for p in photos])
        picked = st.dataframe(table, width="stretch", hide_index=True, height=460, row_height=64,
                              on_select="rerun", selection_mode="multi-row", key=f"photos_{kind}_{chosen}",
                              column_config={"Preview": st.column_config.ImageColumn(),
                                             "Confidence": st.column_config.NumberColumn(format="percent")})
        selected = [photos[i] for i in picked.selection.rows if i < len(photos)]
        wanted = [p["image_id"] for p in selected if p["transfer"] != "saved"]
        size = sum(p["size_bytes"] or 0 for p in selected if p["transfer"] != "saved") / 1_048_576
        too_many = len(wanted) > MAX_PHOTOS_PER_REQUEST
        if st.button(f"Download {len(wanted)} selected ({size:.1f} MB)" if wanted else "Download selected",
                     type="primary", disabled=not wanted or too_many, key="download_photos"):
            request_photos(wanted)
        if too_many: st.warning(f"Select at most {MAX_PHOTOS_PER_REQUEST} photos at a time.")
        elif not selected: st.caption("Tick the rows you want, then download them.")
    photo_transfers()


def camera_flight() -> tuple[float, float]:
    """Height and speed of the last uploaded mission, for the blur estimate."""
    row = db.one("SELECT payload FROM plans ORDER BY created_at DESC LIMIT 1")
    first = (json.loads(row["payload"]).get("waypoints") or [{}])[0] if row else {}
    return float(first.get("alt", 4.0)), float(first.get("speed", 2.0))


@st.fragment(run_every="2s")
def camera_status(wanted: dict):
    h, telemetry = latest_payload("health"), latest_payload("telemetry")
    saved, online = h.get("camera_config"), pi_status()[0] == "ONLINE"
    disarmed = telemetry_is_fresh(telemetry) and flight_checks.telemetry_reports_disarmed(telemetry)
    if saved is None:
        st.warning("The drone has not reported camera settings. If it is online, its software needs the latest update.")
    elif h.get("camera_locked"): st.info("Settings are locked for this mission. They are released after landing.")
    elif saved == wanted: st.success("These settings are saved on the drone and will be used for the next mission.")
    else: st.warning("You have changes that are not on the drone yet.")
    if online and not disarmed: st.caption("Settings can only change when the drone reports that it is disarmed.")
    save, photo = st.columns(2)
    if save.button("Save to drone", type="primary", width="stretch", key="camera_save",
                   disabled=not (online and disarmed and saved is not None and saved != wanted)):
        try:
            send_command("camera_settings", settings=wanted)
            st.toast("Sent to the drone; waiting for it to confirm.")
        except Exception as exc: st.error(f"Could not send the settings: {exc}")
    if photo.button("Take a test photo", width="stretch", key="camera_test", disabled=not online,
                    help="Uses the settings saved on the drone, like a mission would. The photo is not saved."):
        try:
            send_command("test_photo")
            st.toast("Asked for a test photo; it appears here in a few seconds.")
        except Exception as exc: st.error(f"Could not ask for a photo: {exc}")
    failed = db.one("SELECT command,status,message FROM command_acks ORDER BY id DESC LIMIT 1")
    if failed and failed["status"] == "FAILED" and failed["command"] in ("camera_settings", "test_photo"):
        st.error(f"The drone refused: {failed['message']}")

    st.markdown("**Latest test photo**")
    row = db.one("SELECT value FROM statuses WHERE topic='camera/preview'")
    latest = {**json.loads(row["value"]), "thumb_file": "test_photo.jpg"} if row else None
    if latest and (preview := photo_thumbnail(latest)):
        st.image(preview, width="stretch", caption=f"Preview only, not saved. {latest['ts_utc'][:19].replace('T', ' ')} UTC")
    else: st.caption("Take a test photo to see how the current settings look.")
    used = (latest or {}).get("camera_settings") or {}
    if used.get("shutter_us"):
        columns = st.columns(3)
        columns[0].metric("Shutter", f"1/{round(1e6 / used['shutter_us'])} s")
        columns[1].metric("Gain", f"{used.get('analogue_gain', 0):.1f}×")
        columns[2].metric("Light", str(used.get("light", "not measured")).capitalize())
        if used.get("light") == "too dark":
            st.warning("Too dark for reliable detection. Fly in better light, or fly slower so the shutter can be longer.")
        elif used.get("light") == "too bright":
            st.warning("Parts of the photo are washed out. Lower the brightness, or use a faster shutter in Manual.")


def render_camera_tab():
    st.subheader("Camera settings")
    saved = latest_payload("health").get("camera_config")
    start = saved or camera_control.DEFAULTS
    if saved and st.session_state.get("_camera_loaded") is None:
        # Start from what the drone really has, once per browser session.
        st.session_state["_camera_loaded"] = True
        for name, value in saved.items():
            st.session_state[f"camera_{name}"] = value
    for name, value in start.items():
        st.session_state.setdefault(f"camera_{name}", value)
    get = lambda name: st.session_state[f"camera_{name}"]
    low_high = camera_control.LIMITS
    height, speed = camera_flight()
    left, right = st.columns(2, gap="large")
    with left:
        # Hidden controls lose their state, so every value is written back each run.
        for name in camera_control.DEFAULTS:
            st.session_state[f"camera_{name}"] = get(name)
        st.radio("Mode", ["auto", "manual"], horizontal=True, key="camera_mode",
                 format_func={"auto": "Auto (recommended)", "manual": "Manual"}.get)
        sharp = camera_control.sharp_shutter_us(height, speed, scanned_area.ALONG_FOV_DEG, 1080)
        if get("mode") == "auto":
            st.caption("At the first field waypoint the drone measures the light over the crop, picks the sharpest "
                       "settings for the planned height and speed, and keeps them until it lands.")
            st.slider("Brightness", *low_high["brightness"], step=0.5, key="camera_brightness",
                      help="0 is normal. Each step of 1 doubles or halves the light.")
        else:
            st.caption("The drone uses exactly these values for the whole mission.")
            st.number_input("Shutter (microseconds)", *low_high["shutter_us"], step=50, key="camera_shutter_us",
                            help="Shorter is sharper but darker. 1000 is 1/1000 s.")
            st.slider("Gain", *low_high["gain"], step=0.5, key="camera_gain", help="Higher is brighter but grainier.")
            blur = get("shutter_us") / sharp
            message = f"About {blur:.1f} px of motion blur at {height:g} m and {speed:g} m/s."
            if blur > 1.5: st.warning(f"{message} Use {sharp} or less for sharp leaves.")
            else: st.caption(message)
        st.selectbox("White balance", list(camera_control.WHITE_BALANCE), format_func=str.capitalize,
                     key="camera_white_balance", help="Also locked at the first field waypoint.")
        with st.expander("Picture adjustments"):
            st.caption("Best left at 1. Changing these makes photos look different from those the disease model learned from.")
            for name in ("sharpness", "contrast", "saturation"):
                st.slider(name.capitalize(), *low_high[name], step=0.1, key=f"camera_{name}")
    with right:
        camera_status(camera_control.validate_settings({name: get(name) for name in camera_control.DEFAULTS}))


with photos_tab:
    render_photos_tab()

with camera_tab:
    render_camera_tab()

with live_tab:
    ready_to_fly()
    mission_finish_control()
    render_live_tab()

with plan_tab:
    st.subheader("Create New Mission")
    if pending := st.session_state.pop("_pending_planner_home", None):
        st.session_state["plan_home_lat"] = float(pending["lat"])
        st.session_state["plan_home_lon"] = float(pending["lng"])
    controls_col, map_col = st.columns([0.36, 0.64], gap="medium")
    boundary = None
    with controls_col:
        with st.container(height=720, border=True):
            st.markdown("#### Plan settings")
            st.session_state.setdefault(
                "plan_mission_name", f"S500-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}"
            )
            mission_name = st.text_input("Mission name / ID", key="plan_mission_name",
                                         help="This name is saved with the plan and sent to the aircraft controller.")
            basemap_options = ["Esri satellite (default)", "OpenAerialMap · open imagery coverage varies",
                               "OpenStreetMap roadmap"]
            if MAPBOX_TOKEN:
                basemap_options.append("Mapbox Satellite")
            basemap = st.selectbox("Map layer", basemap_options, key="planner_basemap")
            uploaded = st.file_uploader("KML / KMZ boundary", type=["kml", "kmz"],
                                        key=f"plan_upload_{st.session_state.get('_plan_upload', 0)}")
            if uploaded is not None:
                try:
                    with tempfile.NamedTemporaryFile(suffix=Path(uploaded.name).suffix, delete=False) as f:
                        f.write(uploaded.getvalue()); tmp_path = f.name
                    try: boundary = mission_planner.read_boundary(tmp_path)
                    finally: Path(tmp_path).unlink(missing_ok=True)
                    if st.session_state.get("_plan_boundary") != boundary:
                        # A new field starts with its own centre as the takeoff point.
                        st.session_state["_plan_boundary"] = boundary
                        corners = boundary[:-1]
                        st.session_state["plan_home_lat"] = sum(p[0] for p in corners) / len(corners)
                        st.session_state["plan_home_lon"] = sum(p[1] for p in corners) / len(corners)
                except Exception as exc:
                    st.error(f"Could not read boundary: {exc}")
            altitude = st.number_input("Survey height (m)", 2.0, 120.0, 5.0, 0.5)
            spacing = st.number_input("Path spacing (m)", 1.0, 50.0, 3.2, 0.2)
            margin = st.number_input("Survey edge margin (m)", 0.0, 50.0, 2.0, 0.5)
            angle = st.slider("Flight angle", 0, 180, 35)
            speed = st.number_input("Cruise speed (m/s)", 0.5, 15.0, 2.0, 0.5)
            st.markdown("**Takeoff**")
            takeoff_alt = st.number_input("Takeoff height (m)", 1.0, 120.0, 5.0, 0.5, key="plan_takeoff_alt",
                                          help="The drone climbs straight up to this height first. It changes to the survey height on the way to the first waypoint.")
            takeoff_hold = st.number_input("Hold after takeoff (s)", 0, 300, 5, 1, key="plan_takeoff_hold")
            first_wp_hold = st.number_input("Hold at first waypoint (s)", 0, 300, 3, 1, key="plan_first_wp_hold")
            st.markdown("**Takeoff and landing point, geofence**")
            st.session_state.setdefault("plan_home_lat", 29.965)
            st.session_state.setdefault("plan_home_lon", 76.814)
            home_lat = st.number_input("Takeoff latitude", -90.0, 90.0, format="%.7f", key="plan_home_lat")
            home_lon = st.number_input("Takeoff longitude", -180.0, 180.0, format="%.7f", key="plan_home_lon")
            if st.button("Use the drone's current position", width="stretch", key="use_drone_position"):
                here = latest_payload("telemetry")
                if telemetry_is_fresh(here) and int(here.get("gps_fix") or 0) >= 3 and here.get("lat") is not None:
                    st.session_state["_pending_planner_home"] = {"lat": here["lat"], "lng": here["lon"]}
                    st.rerun()
                st.error("The drone has no current GPS position.")
            geofence_buffer = st.number_input("Geofence buffer (m)", 0.0, 500.0, 10.0, 1.0)
            fence_action = st.selectbox("Fence action", list(mission_planner.FENCE_ACTIONS),
                                        help="RTL returns to the takeoff point and lands. Brake stops and holds position.")
            st.caption("Click the map to move the takeoff and landing point. Coordinates and route update automatically.")
    plan = None
    if boundary:
        try:
            plan = mission_planner.generate(boundary, altitude, spacing, margin, angle, speed, fence_action,
                                    home=(home_lat, home_lon), geofence_buffer=geofence_buffer,
                                    takeoff_alt=takeoff_alt, takeoff_hold_s=takeoff_hold, first_wp_hold_s=first_wp_hold)
        except Exception as exc: st.error(f"Could not generate plan: {exc}")
    map_click = None
    with map_col:
        if plan:
            summary = st.columns(3)
            summary[0].metric("Waypoints", len(plan["waypoints"]))
            summary[1].metric("Flight distance", f"{plan['distance_m']:.1f} m")
            summary[2].metric("Estimated time", f"{plan['est_minutes']:.1f} min")
            st.markdown("**Survey path and geofence · satellite view**")
            map_click = render_plan_maps(plan, key="planner_map", basemap=basemap)
            if map_click and map_click.get("zoom") is not None:
                st.session_state["_planner_map_zoom"] = map_click["zoom"]
            st.caption("Purple: geofence · orange: field · green dashed: survey inset · yellow: survey path · blue: outbound · cyan: return · blue pin: home")
            st.info(f"**Full mission:** take off to {takeoff_alt:g} m → hold {takeoff_hold} s → first waypoint at {altitude:g} m → "
                    f"hold {first_wp_hold} s → survey {len(plan['waypoints']) - 1} waypoints → return → land at the takeoff point")
            with st.expander("Mission SHA-256"):
                st.code(plan["sha256"], language=None)
        else:
            st.info("Upload a KML/KMZ boundary in the settings panel to see the route and geofence on the satellite map.")
    clicked = map_click.get("last_clicked") if map_click else None
    # The map keeps reporting its last click, so act on each click only once.
    if clicked and clicked != st.session_state.get("_planner_last_click"):
        st.session_state["_planner_last_click"] = clicked
        st.session_state["_pending_planner_home"] = {"lat": clicked["lat"], "lng": clicked["lng"]}
        st.rerun()
    if plan:
        waypoint_frame = pd.DataFrame(plan["waypoints"])
        st.markdown("**Generated waypoints**")
        st.dataframe(waypoint_frame, width="stretch", hide_index=True,
                     height=min(420, 38 * (len(waypoint_frame) + 1)))
        st.download_button("Download waypoint CSV", waypoint_frame.to_csv(index=False),
                           "s500-waypoints.csv", "text/csv")
        st.download_button("Download QGC .waypoints", mission_planner.qgc_wpl(plan), file_name="s500-survey.waypoints")
        mission_upload(plan, mission_name.strip())
    st.caption("This dashboard has no arm, takeoff, land, RTL, or flight-mode controls. Upload requires fresh disarmed telemetry and a connected broker.")

with connections_tab:
    st.subheader("Drone telemetry connection")
    st.caption("Connections are telemetry-only. They do not send arm, takeoff, land, mode, or RTL commands.")
    running_link = active_link()
    if running_link:
        st.success(f"{running_link['mode']} connected · {running_link['endpoint']}")
        if st.button("Disconnect telemetry link", type="secondary", key="disconnect_telemetry_link"):
            stop_link()
            st.rerun()
    else:
        connection_mode = st.radio("Connection type", ["Internet / 4G (MQTT)", "RF telemetry (MAVLink)"],
                                   horizontal=True, key="connection_mode")
        if connection_mode == "Internet / 4G (MQTT)":
            st.write("Subscribe to the MQTT broker that the Raspberry Pi publishes to over 4G.")
            with st.form("internet_mqtt_connect"):
                remote_host = st.text_input("Broker host")
                remote_port = st.number_input("Broker port", min_value=1, max_value=65535, value=8883)
                tls_enabled = st.checkbox("Use TLS", value=True)
                remote_user = st.text_input("Broker username")
                remote_password = st.text_input("Broker password", type="password")
                ca_cert = st.text_input("CA certificate path (optional)")
                client_cert = st.text_input("Client certificate path (mTLS, optional)")
                client_key = st.text_input("Client key path (mTLS, optional)")
                connect_internet = st.form_submit_button("Connect to internet broker", type="primary")
            if connect_internet:
                if not remote_host.strip():
                    st.error("Enter the broker host reachable from this PC.")
                else:
                    remote_env = os.environ.copy()
                    remote_env.update({"MQTT_HOST": remote_host.strip(), "MQTT_PORT": str(int(remote_port)),
                                       "MQTT_USERNAME": remote_user, "MQTT_PASSWORD": remote_password,
                                       "MQTT_TLS": "1" if tls_enabled else "0",
                                       "MQTT_INGESTOR_ID": "s500-internet-ingestor",
                                       "MQTT_STATUS_TOPIC": "system/connection/internet-mqtt"})
                    for env_key, value in (("MQTT_CA_CERT", ca_cert), ("MQTT_CLIENT_CERT", client_cert),
                                           ("MQTT_CLIENT_KEY", client_key)):
                        if value.strip(): remote_env[env_key] = value.strip()
                        else: remote_env.pop(env_key, None)
                    try:
                        db.set_status("system/connection/internet-mqtt", "CONNECTING",
                                      datetime.now(timezone.utc).isoformat())
                        start_link([sys.executable, str(db.ROOT / "pi_data_receiver.py")],
                                   remote_env, "Internet / 4G MQTT", f"{remote_host.strip()}:{int(remote_port)}")
                        st.rerun()
                    except Exception as exc:
                        st.error(f"Could not start MQTT connection: {exc}")
        else:
            st.write("Connect the PC to the telemetry radio COM port, or forward Mission Planner MAVLink to a local UDP port.")
            with st.form("rf_mavlink_connect"):
                endpoint = st.text_input("MAVLink endpoint", value="udpin:0.0.0.0:14550",
                                         help="Examples: COM5, udpin:0.0.0.0:14550, tcp:127.0.0.1:5760")
                baud = st.number_input("Serial baud rate", min_value=9600, max_value=921600,
                                       value=57600, step=9600)
                rf_mission_id = st.text_input("Mission ID", value=f"RF-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}")
                connect_rf = st.form_submit_button("Connect RF telemetry", type="primary")
            st.caption("For Mission Planner forwarding, configure its MAVLink output to this PC at UDP port 14550. Direct serial should use a COM port not already held by Mission Planner.")
            if connect_rf:
                if not endpoint.strip() or not rf_mission_id.strip():
                    st.error("Enter both a MAVLink endpoint and mission ID.")
                else:
                    command = [sys.executable, str(db.ROOT / "direct_telemetry.py"),
                               "--endpoint", endpoint.strip(), "--baud", str(int(baud)),
                               "--mission-id", rf_mission_id.strip()]
                    try:
                        start_link(command, os.environ.copy(), "RF telemetry (MAVLink)", endpoint.strip())
                        st.rerun()
                    except Exception as exc:
                        st.error(f"Could not start MAVLink connection: {exc}")
    log_path = db.ROOT / "flight_data" / "connection.log"
    if log_path.exists():
        with st.expander("Connection log"):
            st.code(log_path.read_text(encoding="utf-8", errors="replace")[-5000:])

with health_tab:
    st.subheader("Health & Exports")
    all_ds = detections_for(mission)
    review_filter = st.radio("Verification", ["All", "Verified", "False positive", "Unreviewed"], horizontal=True)
    review_map = {"Verified": "verified", "False positive": "false_positive", "Unreviewed": "unreviewed"}
    filtered = [d for d in all_ds if review_filter == "All" or d["review"] == review_map[review_filter]]
    verified = sum(d["review"] == "verified" for d in all_ds)
    fp = sum(d["review"] == "false_positive" for d in all_ds)
    hrows = db.rows("SELECT payload FROM health ORDER BY id DESC LIMIT 500")
    health_data = [json.loads(r["payload"]) for r in hrows]
    def numeric_health_values(field: str) -> list[float]:
        values: list[float] = []
        for sample in health_data:
            raw = sample.get(field)
            if raw is None:
                continue
            try:
                value = float(raw)
            except (TypeError, ValueError):
                continue
            if math.isfinite(value):
                values.append(value)
        return values

    temperatures = numeric_health_values("cpu_temp_c")
    latencies = numeric_health_values("infer_ms")
    a = st.columns(4)
    a[0].metric("Peak Pi temp", fmt(max(temperatures) if temperatures else None, "°C"))
    a[1].metric("Throttled samples", sum(bool(x.get("throttled")) for x in health_data))
    a[2].metric("Average latency", fmt(sum(latencies) / len(latencies) if latencies else None, " ms"))
    a[3].metric("Reviewed precision", f"{verified/(verified+fp):.0%}" if verified+fp else "—")
    csv_data = pd.DataFrame(filtered).drop(columns=["payload"], errors="ignore").to_csv(index=False)
    st.download_button("Download detection CSV", csv_data, "detections.csv", "text/csv")
    geo = {"type":"FeatureCollection", "features":[{"type":"Feature", "geometry":{"type":"Point", "coordinates":[d["lon"],d["lat"]]}, "properties":{"mission_id":d["mission_id"],"seq":d["seq"],"class_name":d["class_name"],"conf":d["conf"],"review":d["review"]}} for d in filtered if d.get("lat") is not None and d.get("lon") is not None]}
    st.download_button("Download GeoJSON", json.dumps(geo, indent=2), "detections.geojson", "application/geo+json")
    st.dataframe(pd.DataFrame(filtered).drop(columns=["payload"], errors="ignore"), width="stretch", hide_index=True)
    st.caption(f"SQLite: {db.DB_PATH} · {db.DB_PATH.stat().st_size if db.DB_PATH.exists() else 0:,} bytes · {len(filtered)} shown")
    st.subheader("Mission and export files")
    saved = db.one("SELECT payload FROM plans ORDER BY created_at DESC LIMIT 1")
    if saved:
        saved_plan = json.loads(saved["payload"])
        st.download_button("Download latest mission .waypoints", mission_planner.qgc_wpl(saved_plan), "mission.waypoints")
    farmer_report_section(mission)
    st.subheader("Recent battery and edge health")
    trs = telemetry_rows()
    chart1, chart2 = st.columns(2)
    if trs:
        tf = pd.DataFrame(trs).set_index("ts_utc")
        with chart1:
            st.markdown("**Battery voltage and current**")
            number_chart(tf, ("batt_v", "curr_a"), 220)
    if health_data:
        hf = pd.DataFrame(health_data).set_index("ts_utc")
        with chart2:
            st.markdown("**Temperature, latency, and queue**")
            number_chart(hf, ("cpu_temp_c", "infer_ms", "queue_depth"), 220)
    verify_chart, audit_chart = st.columns(2)
    with verify_chart:
        st.markdown("**Detection review by class**")
        if all_ds:
            review_frame = pd.DataFrame(all_ds).pivot_table(index="class_name", columns="review", values="seq", aggfunc="count", fill_value=0)
            st.bar_chart(review_frame, height=220)
    with audit_chart:
        st.markdown("**Recent audit actions**")
        audit = db.rows("SELECT ts_utc,action,detail FROM audit ORDER BY id DESC LIMIT 50")
        st.dataframe(pd.DataFrame(audit), width="stretch", hide_index=True, height=220)

st.divider()
st.caption(f"Local SQLite · MQTT client s500-ground-ui · Refresh 2s · Crop: {crop}")
