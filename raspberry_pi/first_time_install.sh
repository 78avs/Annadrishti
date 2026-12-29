#!/usr/bin/env bash
set -Eeuo pipefail

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
DEST=/opt/agridrone
SERVICE_USER="$(id -un)"
ENV_FILE=/etc/agridrone/rpi.env
PASSWD=/etc/mosquitto/agridrone.passwd
ACL=/etc/mosquitto/agridrone.acl

if [[ "$(id -u)" -eq 0 ]]; then
    echo "Run this script as the normal Pi user; it uses sudo only for installation steps." >&2
    exit 2
fi

# The dashboard connects to this address. Tailscale is preferred because it encrypts the link.
PI_ADDRESS="${PI_ADDRESS:-$(tailscale ip -4 2>/dev/null | head -n 1 || true)}"
if [[ ! "$PI_ADDRESS" =~ ^[0-9]+(\.[0-9]+){3}$ ]]; then
    echo "Tailscale is not connected on this Pi. Set it up first (see docs/TAILSCALE_AND_4G_SETUP.md)." >&2
    echo "Only for a private Wi-Fi network you trust: PI_ADDRESS=<this Pi's address> bash raspberry_pi/first_time_install.sh" >&2
    exit 2
fi

sudo apt-get update
sudo apt-get install -y mosquitto python3-venv python3-pip python3-picamera2 python3-opencv python3-numpy
sudo install -d -o "$SERVICE_USER" -g "$SERVICE_USER" "$DEST" /var/lib/agridrone /etc/agridrone
sudo chown -R "$SERVICE_USER:$SERVICE_USER" "$DEST"
sudo chown "$SERVICE_USER:$SERVICE_USER" /var/lib/agridrone
cp -a "$ROOT_DIR/raspberry_pi" "$DEST/"
install -d "$DEST/model/model_wheat_v2"
cp "$ROOT_DIR/disease_model/model_wheat_v2/crop_anomaly_int8.tflite" "$DEST/model/model_wheat_v2/model_wheat_v2.tflite"
cp "$ROOT_DIR/disease_model/model_wheat_v2/labels.json" "$DEST/model/model_wheat_v2/"

if [[ ! -x "$DEST/.venv/bin/python" ]]; then
    python3 -m venv --system-site-packages "$DEST/.venv"
fi
"$DEST/.venv/bin/python" -m pip install --upgrade pip
"$DEST/.venv/bin/python" -m pip install -r "$DEST/raspberry_pi/requirements.txt"

if ! sudo test -f "$ENV_FILE"; then
    sudo install -m 0600 -o root -g root "$DEST/raspberry_pi/rpi_settings.env.example" "$ENV_FILE"
fi
# Change one setting without showing its value in the process list.
set_setting() {
    local tmp; tmp="$(mktemp)"
    sudo cat "$ENV_FILE" | NAME="$1" VALUE="$2" awk '
        index($0, ENVIRON["NAME"] "=") == 1 { if (!done++) print ENVIRON["NAME"] "=" ENVIRON["VALUE"]; next } { print }
        END { if (!done) print ENVIRON["NAME"] "=" ENVIRON["VALUE"] }' > "$tmp"
    sudo install -m 0600 -o root -g root "$tmp" "$ENV_FILE"
    rm -f "$tmp"
}

# Pixhawk: use its USB port when exactly one is connected.
PIXHAWK_NOTE=""
if sudo grep -q '^MAVLINK_ENDPOINT=.*YOUR_PIXHAWK' "$ENV_FILE"; then
    shopt -s nullglob nocaseglob
    PORTS=(/dev/serial/by-id/*ardupilot*-if00 /dev/serial/by-id/*pixhawk*-if00)
    shopt -u nullglob nocaseglob
    mapfile -t PORTS < <(printf '%s\n' "${PORTS[@]}" | sort -u | sed '/^$/d')
    if [[ "${#PORTS[@]}" -eq 1 ]]; then
        set_setting MAVLINK_ENDPOINT "${PORTS[0]}"
        PIXHAWK_NOTE="Pixhawk found: ${PORTS[0]}"
    else
        PIXHAWK_NOTE="Pixhawk not identified. Set MAVLINK_ENDPOINT in $ENV_FILE (list ports: ls /dev/serial/by-id/)."
    fi
fi

# Message broker. Existing accounts and broker settings are never replaced.
PC_PASSWORD=""
if ! sudo test -f "$PASSWD"; then
    PI_PASSWORD="$(python3 -c 'import secrets; print(secrets.token_hex(16))')"
    PC_PASSWORD="$(python3 -c 'import secrets; print(secrets.token_hex(12))')"
    PASS_TMP="$(mktemp)"
    printf 'rpi4:%s\ns500-ground:%s\n' "$PI_PASSWORD" "$PC_PASSWORD" > "$PASS_TMP"
    mosquitto_passwd -U "$PASS_TMP"
    set_setting MQTT_PASSWORD "$PI_PASSWORD"
    sudo install -m 0640 -o mosquitto -g mosquitto "$PASS_TMP" "$PASSWD"
    rm -f "$PASS_TMP"
fi
if ! sudo test -f "$ACL"; then
    sudo install -m 0640 -o mosquitto -g mosquitto "$ROOT_DIR/raspberry_pi/message_broker_access.acl" "$ACL"
fi
if ! sudo grep -qsE '^listener[[:space:]]+1884' /etc/mosquitto/mosquitto.conf /etc/mosquitto/conf.d/*.conf; then
    CONF_TMP="$(mktemp)"
    sed "s/PI_ADDRESS/$PI_ADDRESS/" "$ROOT_DIR/raspberry_pi/message_broker.conf" > "$CONF_TMP"
    sudo install -m 0644 "$CONF_TMP" /etc/mosquitto/conf.d/agridrone.conf
    rm -f "$CONF_TMP"
fi

SERVICE_TMP="$(mktemp)"
sed -e "s/^User=pi$/User=$SERVICE_USER/" -e "s/^Group=pi$/Group=$SERVICE_USER/" \
    "$DEST/raspberry_pi/agridrone-rpi.service" > "$SERVICE_TMP"
sudo install -m 0644 "$SERVICE_TMP" /etc/systemd/system/agridrone-rpi.service
rm -f "$SERVICE_TMP"
sudo install -d /etc/systemd/system/mosquitto.service.d
sudo install -m 0644 "$DEST/raspberry_pi/message_broker_startup.conf" \
    /etc/systemd/system/mosquitto.service.d/10-agridrone-tailscale.conf
sudo systemctl daemon-reload
sudo systemctl enable mosquitto.service
sudo systemctl enable agridrone-rpi.service
sudo systemctl restart mosquitto.service || true
sudo systemctl restart agridrone-rpi.service || true
sleep 5
systemctl is-active --quiet mosquitto.service || echo "The message broker is not running. Check: journalctl -u mosquitto -n 30"
systemctl is-active --quiet agridrone-rpi.service || echo "The drone service is not running. Check: journalctl -u agridrone-rpi -n 30"
echo
echo "Installed. $PIXHAWK_NOTE"
if [[ -n "$PC_PASSWORD" ]]; then
    echo "Enter these in setup on your PC. The password is shown only once:"
    echo "  Pi address:         $PI_ADDRESS"
    echo "  Dashboard password: $PC_PASSWORD"
else
    echo "The existing broker login was kept."
fi
