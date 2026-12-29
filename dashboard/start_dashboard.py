"""Start the dashboard and, once a Pi is set up, the program that receives its data."""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
children: list[subprocess.Popen] = []
DASHBOARD_HOST, DASHBOARD_PORT = "127.0.0.1", 8501
MQTT_ENV_FILE = ROOT / "pi_login" / "pi_login.env"


def load_mqtt_env() -> bool:
    if not MQTT_ENV_FILE.is_file():
        return False
    for raw in MQTT_ENV_FILE.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        if key.startswith("MQTT_"):
            os.environ[key] = value
    return bool(os.getenv("MQTT_HOST", "").strip())


def port_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=2): return True
    except OSError: return False


def open_browser() -> None:
    for _ in range(120):
        if port_open(DASHBOARD_HOST, DASHBOARD_PORT):
            webbrowser.open(f"http://{DASHBOARD_HOST}:{DASHBOARD_PORT}")
            return
        time.sleep(0.5)


def main() -> int:
    # Streamlit would otherwise move to the next free port, leaving duplicate
    # dashboards and data receivers that share one MQTT client ID.
    if port_open(DASHBOARD_HOST, DASHBOARD_PORT):
        print(f"Port {DASHBOARD_PORT} is already in use, probably by a running dashboard: "
              f"http://{DASHBOARD_HOST}:{DASHBOARD_PORT}. Stop it before starting another.", file=sys.stderr)
        return 2
    has_pi = load_mqtt_env()
    env = os.environ.copy()
    host, port = env.get("MQTT_HOST", "").strip(), int(env.get("MQTT_PORT", "1883"))
    if not has_pi:
        print("No Pi is set up yet, so there is no live data. Run setup again to add one.", file=sys.stderr)
    elif not port_open(host, port):
        print(f"The Pi at {host}:{port} is not reachable. Starting anyway; it connects when the Pi is on.", file=sys.stderr)
    commands = [[sys.executable, "-m", "streamlit", "run", str(HERE / "dashboard_app.py"),
         "--server.address", DASHBOARD_HOST, "--server.port", str(DASHBOARD_PORT), "--server.headless", "true",
         "--browser.gatherUsageStats", "false"]]
    if has_pi:
        commands.insert(0, [sys.executable, str(HERE / "pi_data_receiver.py")])
    try:
        for command in commands: children.append(subprocess.Popen(command, cwd=ROOT, env=env))
        print(f"Dashboard: http://{DASHBOARD_HOST}:{DASHBOARD_PORT}  Press Ctrl+C here to stop it.")
        if "--open" in sys.argv[1:]:
            threading.Thread(target=open_browser, daemon=True).start()
        while all(p.poll() is None for p in children): time.sleep(0.5)
        return next((p.returncode for p in children if p.poll() not in (None, 0)), 0)
    except KeyboardInterrupt:
        return 0
    finally:
        for child in reversed(children):
            if child.poll() is None: child.terminate()
        for child in reversed(children):
            if child.poll() is None:
                try: child.wait(timeout=5)
                except subprocess.TimeoutExpired: child.kill()


if __name__ == "__main__": raise SystemExit(main())
