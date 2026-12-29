# Annadrishti Raspberry Pi software

This service is the Raspberry Pi side of the Annadrishti dashboard. It uses Picamera2 backend, atomic image archive, TFLite classifier, and MAVLink conventions, then adapts the messages to the dashboard's `drone/s500/...` contract.

## What it does

- Reads Pixhawk MAVLink telemetry without arming or changing flight mode. It publishes a one second telemetry snapshot and retains `ONLINE` / `OFFLINE` device status.
- Asks the Pixhawk for GPS, battery and mission-progress messages; ArduPilot sends only heartbeats until asked.
- Opens Picamera2 on boot. Survey photos start when the drone, armed and in Auto, arrives at the first field waypoint, and stop when the return leg starts. Switching out of Auto pauses them.
- Announces every photo on `drone/s500/photo`, with a small thumbnail for manual photos. Full-size originals stay on the Pi until the dashboard asks for them; they are then sent in 32 KB pieces on `drone/s500/photo/data` with a SHA-256 checksum.
- Uses the camera settings saved from the dashboard's Camera tab. In Auto, the light measured at the first field waypoint is turned into a fixed shutter (at most 1 pixel of motion blur at the planned height and speed, or 3 when gain runs out), gain and white balance. In Manual, the chosen shutter and gain are used. Both stay locked until the drone reports it is disarmed, and changes are refused while it is armed. If the Pi service restarts in flight, Auto measures the light again. `CAMERA_SHUTTER_US` is no longer used.
- `test_photo` sends one preview to the dashboard and writes nothing on the Pi. `manual_snapshot` (the sidebar button) saves a full-size photo.
- Calculates along-track footprint as `2 × relative altitude × tan(FOV / 2)`, then capture spacing as `footprint × (1 - overlap)`. GPS distance is preferred; ground speed provides a time fallback. FOV and overlap must be calibrated for the installed camera orientation and lens.
- Archives each original image and metadata locally. Geotags use fresh MAVLink position closest to capture time; captures without fresh GPS are stored with missing coordinates.
- Runs the bundled TFLite classifier, stores inference metadata, and queues a compressed thumbnail plus the detection record when confidence passes the threshold and the class is not healthy.
- Keeps publish events in a SQLite WAL outbox through link loss and power restart. QoS 1 broker acknowledgement removes an event from the queue. Detection IDs are `mission_id + seq` so the dashboard can deduplicate retries.
- Subscribes to `drone/s500/cmd` for pause and resume detection, manual snapshot, send photos, and queue flush. Each command uses a durable command ID and receives an acknowledgement at `drone/s500/cmd/ack`.
- Uploads a complete mission: takeoff, hold, first waypoint and hold, survey, return, and land. `mission_builder.py` builds it for both the Pi and the dashboard. A failed transfer clears the mission from the Pixhawk so that a partial one cannot be flown.
- Checks mission hash and coordinates before accepting `drone/s500/mission/upload`. Mission and polygon transfer is disabled by default. The included transfer adapter is only for ArduCopter and requires explicit opt-in after the firmware is confirmed; it refuses upload unless fresh telemetry says disarmed. It sends no arm, takeoff, land, RTL, or mode command.

## Install on Raspberry Pi OS

Connect Tailscale first ([docs/TAILSCALE_AND_4G_SETUP.md](../docs/TAILSCALE_AND_4G_SETUP.md)). Copy the project onto the Pi and run this from the project folder as your normal user, not with sudo:

```bash
bash raspberry_pi/first_time_install.sh
```

It installs the Pi software, camera code and wheat model under `/opt/agridrone`, sets up the Mosquitto broker, and starts both now and at every boot. The first run creates random broker passwords and shows the address and password to enter in setup on the PC. Running it again updates the program but keeps the existing passwords, access rules and settings.

Settings are in the root-owned `/etc/agridrone/rpi.env`; restart the service after changing them:

- `MAVLINK_ENDPOINT`: the Pixhawk's port. The installer fills it in when it finds exactly one. `ls /dev/serial/by-id/` lists USB ports; wired connections often use `/dev/serial0`.
- `CAMERA_ALONG_TRACK_FOV_DEG` and `CAPTURE_OVERLAP`: the example 24° and 0.40 are calculated for the OV5647 at 1920x1080, not measured.
- `FLIGHT_STACK` and `MISSION_UPLOAD_ENABLED`: mission upload is off until you set them.

The broker listens only on the Pi itself and on the address shown, port 1884. Each side has its own account and access rules, and Tailscale encrypts the link.

Check service output with:

```bash
systemctl status agridrone-rpi.service
journalctl -u agridrone-rpi.service -f
```

## Current limits and hardware validation

- The wheat model in `disease_model/model_wheat_v2` sorts each of a photo's 32 squares into healthy, anomaly or background. A photo is reported when at least `DETECTION_MIN_TILES` (2) look like an anomaly. It learned disease from leaf rust only and has not been tested on real field photos, so check every result by eye. `INFERENCE_ENABLED` switches it on or off.
- The service starts the camera and keeps telemetry reconnecting. Check details with `journalctl -u agridrone-rpi.service`.
- Mission upload is opt-in (`MISSION_UPLOAD_ENABLED=false` by default). The transfer adapter expects `FLIGHT_STACK=arducopter`, MAVLink 2, and fresh disarmed telemetry. Its polygon/fence transfer and action mapping must be exercised in ArduPilot SITL before enabling on the Pixhawk. The fence actions are RTL and Brake. Upload and the full flight were exercised in ArduCopter SITL; upload and read-back were also confirmed on the real Pixhawk, but it has not flown a mission.
- Camera spacing is only an estimate until camera FOV, mounting direction, motion blur, and actual image overlap are measured. Confirm it from test images before flight.
- The Pi stores full originals locally and sends only thumbnails to the dashboard. No automatic deletion policy is enabled; monitor free space and archive/clear completed mission images deliberately.

## Updating an installed Pi

Build `pi_update.tar.gz` with `python raspberry_pi/make_pi_update.py [KEY=VALUE ...]`, where the pairs are settings to change in `/etc/agridrone/rpi.env`. Copy it to the Pi, unpack it, and run `sudo bash agridrone-update/raspberry_pi/install_update.sh` with the drone disarmed. It backs up the code, settings and broker files to `/var/backups`, updates them, restarts both services, and restores the backup if either service does not stay up. With `--model FOLDER` the package also carries a model, which is loaded and timed on the Pi before the switch. `sudo bash agridrone-update/raspberry_pi/show_storage_use.sh` lists what uses space on the Pi and changes nothing.

The broker keeps results for the dashboard while the PC is offline, for up to 14 days or 20,000 messages. This starts after the updated dashboard has connected once.

## Stop and restart

```bash
sudo systemctl stop agridrone-rpi.service
sudo systemctl restart agridrone-rpi.service
```
