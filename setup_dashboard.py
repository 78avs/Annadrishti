"""Set up the Annadrishti dashboard on this computer. Run setup_windows.bat (Windows) or ./setup_mac_linux.sh (Mac, Linux)."""
import getpass
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VENV = ROOT / ".venv-dashboard"
PYTHON = VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
LOGIN_FILE = ROOT / "pi_login" / "pi_login.env"


def install() -> None:
    if not PYTHON.is_file():
        print("Creating the Python environment...")
        subprocess.run([sys.executable, "-m", "venv", str(VENV)], check=True)
    print("Installing packages. This takes a few minutes the first time...")
    subprocess.run([str(PYTHON), "-m", "pip", "install", "-q", "--disable-pip-version-check",
                    "-r", str(ROOT / "dashboard" / "requirements.txt")], check=True)


def write_login(host: str, username: str, password: str) -> None:
    LOGIN_FILE.parent.mkdir(parents=True, exist_ok=True)
    LOGIN_FILE.touch(mode=0o600)
    LOGIN_FILE.write_text(f"MQTT_HOST={host}\nMQTT_PORT=1884\nMQTT_PREFIX=drone/s500\nMQTT_USERNAME={username}\n"
                          f"MQTT_PASSWORD={password}\nMQTT_INGESTOR_ID=s500-ground-ingestor\n", encoding="utf-8")


def connect_pi() -> None:
    print("\nConnect the drone's Raspberry Pi. Its installer shows the address and password to enter here.")
    if LOGIN_FILE.is_file():
        if input("A Pi is already set up. Replace it? [y/N] ").strip().lower() != "y":
            return
    host = input("Pi address (press Enter to skip for now): ").strip()
    if not host:
        print("Skipped. Run setup again when the Pi is ready.")
        return
    password = getpass.getpass("Dashboard password from the Pi (hidden while you type): ").strip()
    if not password:
        print("No password entered, so nothing was saved. Run setup again when you have it.")
        return
    write_login(host, "s500-ground", password)
    print("Saved.")


def main() -> int:
    if sys.version_info < (3, 11):
        print("Python 3.11 or newer is needed. Get it from https://www.python.org/downloads/")
        return 1
    try:
        install()
    except subprocess.CalledProcessError:
        print("\nSetup did not finish. Check your internet connection and run it again.")
        return 1
    connect_pi()
    print("\nSetup is done. Start the dashboard with " + ("start_windows.bat." if os.name == "nt" else "./start_mac_linux.sh."))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
