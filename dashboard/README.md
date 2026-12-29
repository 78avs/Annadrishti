# Annadrishti PC dashboard

This folder contains the PC-side dashboard and MQTT ingestion tools. Telemetry can come from the Pi over MQTT/4G or a SITL/aircraft over a read-only MAVLink connection. Run and control SITL from your GCS; this PC dashboard does not generate simulated aircraft data or send flight commands.

## Local run

Use the setup and start files described in the [main README](../README.md). By hand:

```powershell
python -m venv .venv-dashboard
.\.venv-dashboard\Scripts\python.exe -m pip install -r dashboard\requirements.txt
.\.venv-dashboard\Scripts\python.exe dashboard\start_dashboard.py
```

The Pi login is kept in `pi_login/pi_login.env`, which Git ignores; `dashboard/pi_login.env.example` shows its contents. Without it the dashboard starts with no live data. The runner refuses to start if port 8501 is in use. It never creates telemetry or detections.

### Satellite imagery

The map layer picker includes Esri satellite imagery (default), OpenAerialMap open imagery, and an OpenStreetMap roadmap. OpenAerialMap coverage is community-contributed and varies by location; Esri remains available as the fallback. The roadmap can overzoom beyond its native tiles, which enlarges the map without adding source detail.

To add Mapbox Satellite to the layer picker, set a restricted public Mapbox access token before starting Streamlit:

```powershell
$env:MAPBOX_ACCESS_TOKEN = "pk.your_public_token"
```

Mapbox imagery zoom availability varies by location; see the [Mapbox Satellite documentation](https://docs.mapbox.com/help/ja/glossary/mapbox-satellite/).

The broker runs on the Pi at `127.0.0.1:1884` and its Tailscale address, with separate Pi and dashboard accounts and topic ACLs. MQTT authentication is enabled, and Tailscale encrypts the link. The PC runner only starts the dashboard and ingestor; it does not start a PC broker.

The dashboard opens with Home, About, Sign in, and Register tabs. New users can register with a unique username and a password of at least eight characters; passwords are stored as salted PBKDF2 hashes in SQLite. Sign-in persists for 30 days in browser local storage and can be revoked with Sign out in the dashboard sidebar. **Change password**, also in the sidebar, signs out every other browser.

## Components

- `dashboard_app.py`: six Streamlit tabs, status strip, review actions, exports, satellite-backed flight maps, an interactive survey/geofence map, and a numbered waypoint table. It never creates an MQTT subscriber in Streamlit.
- `pi_data_receiver.py`: independent MQTT subscriber that stores telemetry, health, detections, status, and acknowledgements in SQLite. It also assembles requested full-size photos into `downloaded_photos/<mission>/` after checking their SHA-256. Detection deduplication uses `(mission_id, seq)`; thumbnails are decoded to `photo_previews/` and only filenames are kept in SQLite.
- `direct_telemetry.py`: read-only MAVLink telemetry bridge for a direct serial/UDP/TCP radio link. It publishes received telemetry into the local data receiver and sends no MAVLink commands.
- `mission_planner.py`: KML/KMZ polygon reader, inset survey grid, and QGC WPL 110 export. The complete takeoff-to-landing mission comes from `raspberry_pi/mission_builder.py`, so the export matches what the Pi uploads.
- `flight_checks.py`: Pi status and the Ready to fly checks. The limits are constants at the top of the file.
- `scanned_area.py`: scanned area and affected spots, estimated from photo positions, height and camera view. Set `CAMERA_ACROSS_TRACK_FOV_DEG` and `CAMERA_VIEW_ALONG_TRACK_DEG` once the camera is measured; the defaults (41 and 24) assume the standard OV5647 lens.
- `farmer_report.py`: the one-click PDF report. It says "No disease spots found" only if the Pi reported detection running, with enough light, throughout the survey.
- `database.py`: local SQLite schema and review helpers. Default database is `flight_data/drone_mission.db`.
- `raspberry_pi/`: Pi camera/inference, MAVLink telemetry, durable MQTT outbox, command acknowledgements, and opt-in ArduCopter mission/fence adapter. See its README before deployment.

Mission upload is blocked unless the broker is reachable and telemetry is disarmed and no older than five seconds. The Live Monitor can mark a mission record finished only when fresh telemetry reports disarmed and explicitly landed (`landed`, `is_landed`, `on_ground`, or MAVLink `landed_state=1`). This is a record action only. The page has no arm, takeoff, land, RTL, or mode controls.

The **Connections** tab can subscribe to an internet/4G MQTT broker (TLS supported) or start a read-only MAVLink bridge for a COM port or UDP/TCP endpoint. For Mission Planner, forward MAVLink to the PC at UDP port 14550 and use `udpin:0.0.0.0:14550`. These options ingest telemetry; they do not operate the vehicle.

## Flying a mission

1. In **Create Mission**, load the field, set the takeoff point, heights and holds, then choose **Upload and verify** while disarmed.
2. Check **Ready to fly** in Live Monitor.
3. The pilot arms, switches to Auto, and raises the throttle to the middle. ArduCopter does not take off in Auto at zero throttle by default.
4. The drone climbs to the takeoff height, holds, flies to the first waypoint, holds, surveys the field, returns, and lands at the planned takeoff point. The change to survey height happens on the way to the first waypoint.
5. Review detections, and download full-size originals in **Photos**.

The drone lands at the *planned* takeoff point, so take off within 5 m of it. The pilot can take over at any time by switching out of Auto.

Run the tests from the workspace root with `.\.venv-dashboard\Scripts\python.exe -m unittest discover -s tests`.
