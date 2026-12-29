# Annadrishti

An S500 drone that surveys wheat fields, photographs them, and marks spots that may be diseased. You plan and review everything in a dashboard on your PC.

> **This is a prototype.** The model has not been tested on real field photos, and the complete system has not been proven in survey flights. Check every result by eye, and keep a pilot ready to take over.

## 1. Set up the dashboard on your PC

You need [Python 3.11 or newer](https://www.python.org/downloads/) and an internet connection. No drone is needed to open the dashboard and plan missions.

1. Download the project: **Code → Download ZIP** and unzip it, or `git clone` it.
2. Run the setup. When it asks for the Pi address, press Enter to skip if you don't have a Pi yet.
   - **Windows:** double-click `setup_windows.bat`
   - **Mac or Linux:** run `sh setup_mac_linux.sh`
3. Start the dashboard. It opens in your browser at <http://127.0.0.1:8501>.
   - **Windows:** double-click `start_windows.bat`
   - **Mac or Linux:** run `sh start_mac_linux.sh`
4. The first time, choose **Register** to create your account. It exists only on your computer.

To stop the dashboard, press Ctrl+C in its window.

## 2. Set up the drone

Skip this if you only want to try the dashboard.

**Parts of the original build**

| Part | Used |
|---|---|
| Frame | S500 quadcopter |
| Flight controller | Pixhawk 1 with ArduCopter |
| Computer | Raspberry Pi 4 with Raspberry Pi OS |
| Camera | 5 MP OV5647, facing straight down |
| Internet | 4G modem on the Pi |

Build, calibrate and test-fly the drone by hand first, following the [ArduCopter guide](https://ardupilot.org/copter/).

**Remove the propellers before you start the steps below.**

1. Connect the camera, and connect the Pixhawk to the Pi by USB.
2. Put the Pi and the PC on the same private network: see [docs/TAILSCALE_AND_4G_SETUP.md](docs/TAILSCALE_AND_4G_SETUP.md).
3. Copy this project to the Pi, then run there, as your normal user:

   ```bash
   cd Annadrishti        # the project folder
   bash raspberry_pi/first_time_install.sh
   ```

   It installs everything, looks for the Pixhawk, creates random passwords, and shows a **Pi address** and a **dashboard password**.
4. On the PC, run setup again and enter those two values. Restart the dashboard.
5. Live Monitor should show **Raspberry Pi: ONLINE**.

**To upload missions from the dashboard**, confirm that the Pixhawk runs ArduCopter. Then set these on the Pi with `sudo nano /etc/agridrone/rpi.env`, and restart with `sudo systemctl restart agridrone-rpi`:

```
FLIGHT_STACK=arducopter
MISSION_UPLOAD_ENABLED=true
```

## 3. Fly a survey

See [Flying a mission](dashboard/README.md#flying-a-mission). With the standard camera, plan for a height of about 3.9 m and 2.2 m between lines, and check photos from a short test flight first. A different camera needs other values: see [training/CHANGING_THE_CAMERA.md](training/CHANGING_THE_CAMERA.md).

The dashboard never arms the drone or takes off; the pilot does. Follow your country's drone rules.

## If something doesn't work

| Problem | Try |
|---|---|
| "Python was not found" | Install Python, then run setup again |
| "Port 8501 is already in use" | A dashboard is already running. Use it, or close its window |
| Pi shows OFFLINE | Check that the Pi is on and Tailscale is connected on both |
| Pi is online, but SSH or photo downloads hang | Disconnect other VPNs on the PC, such as Cloudflare WARP |
| Pi address or password was wrong | Run setup again and answer `y` to replace it |
| Lost the dashboard password | On the Pi: `sudo rm /etc/mosquitto/agridrone.passwd`, then run `first_time_install.sh` again for a new one |
| No drone data, but the Pi is online | On the Pi: `journalctl -u agridrone-rpi -n 50`, and check `MAVLINK_ENDPOINT` in `/etc/agridrone/rpi.env` |

## What's in the project

| Folder | What it is |
|---|---|
| `dashboard/` | The PC dashboard: missions, live view, detections, photos, farmer reports |
| `raspberry_pi/` | The drone's Raspberry Pi software: camera, detection, Pixhawk link |
| `disease_model/` | The trained wheat model (healthy, anomaly, background) |
| `training/` | How the model was trained and how to retrain it |
| `example_fields/` | Example field boundaries |
| `docs/` | Tailscale and 4G setup |
| `tests/` | Automatic tests |

Your passwords, flights and photos stay on your own devices, and Git ignores them.
