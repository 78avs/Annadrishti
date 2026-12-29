#!/usr/bin/env bash
# Update an installed AgriDrone Pi: back up, install, restart, check, and restore on failure.
# Run with sudo from the unpacked update folder, with the drone disarmed.
set -Eeuo pipefail

SRC="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
R="${AGRI_ROOT:-}"   # empty except in tests
DEST="$R/opt/agridrone"
PROGRAM="$DEST/raspberry_pi"
UNIT="$R/etc/systemd/system/agridrone-rpi.service"
ACL="$R/etc/mosquitto/agridrone.acl"
ENV_FILE="$R/etc/agridrone/rpi.env"
CHECK_WAIT="${AGRI_CHECK_WAIT:-15}"

[[ -n "$R" || "$(id -u)" -eq 0 ]] || { echo "Run this with sudo." >&2; exit 2; }
# Until 2026-12-28 the program was in rpi_agent and codex_annadristi.
PROGRAM_NAMES=(raspberry_pi rpi_agent codex_annadristi)
[[ -d "$PROGRAM" || -d "$DEST/rpi_agent" ]] || { echo "AgriDrone is not installed in $DEST; run first_time_install.sh first." >&2; exit 2; }
[[ -f "$UNIT" ]] || { echo "Service file $UNIT not found." >&2; exit 2; }
[[ -f "$ACL" ]] || { echo "Broker access file $ACL not found." >&2; exit 2; }
[[ -f "$ENV_FILE" ]] || { echo "Settings file $ENV_FILE not found." >&2; exit 2; }
CONF="$(grep -lsE '^listener[[:space:]]+1884' "$R"/etc/mosquitto/conf.d/*.conf "$R/etc/mosquitto/mosquitto.conf" | head -n 1 || true)"
[[ -n "$CONF" ]] || { echo "No broker configuration with listener 1884 found." >&2; exit 2; }

BACKUP="$R/var/backups/agridrone-$(date +%Y%m%d-%H%M%S)"
install -d -m 0700 "$BACKUP"
for name in "${PROGRAM_NAMES[@]}"; do
    [[ ! -d "$DEST/$name" ]] || cp -a "$DEST/$name" "$BACKUP/$name"
done
cp -a "$UNIT" "$BACKUP/agridrone-rpi.service"
cp -a "$ACL" "$BACKUP/agridrone.acl"
cp -a "$CONF" "$BACKUP/broker.conf"
cp -a "$ENV_FILE" "$BACKUP/rpi.env"
echo "Backup: $BACKUP"

restore() {
    trap - ERR
    echo "UPDATE FAILED. Restoring the previous version..." >&2
    for name in "${PROGRAM_NAMES[@]}"; do
        rm -rf -- "${DEST:?}/$name"
        [[ ! -d "$BACKUP/$name" ]] || cp -a "$BACKUP/$name" "$DEST/$name"
    done
    cat "$BACKUP/agridrone-rpi.service" > "$UNIT"
    systemctl daemon-reload || true
    cp -a "$BACKUP/agridrone.acl" "$ACL"
    cp -a "$BACKUP/broker.conf" "$CONF"
    cp -a "$BACKUP/rpi.env" "$ENV_FILE"
    systemctl restart mosquitto || true
    systemctl restart agridrone-rpi || true
    echo "Previous version restored." >&2
    exit 1
}
trap restore ERR

OWNER="$(stat -c '%u:%g' "$DEST")"
rm -rf -- "${PROGRAM:?}"
cp -r "$SRC/raspberry_pi" "$PROGRAM"
chown -R "$OWNER" "$PROGRAM"
NEW_UNIT="$(sed 's/ -m rpi_agent\.runtime$/ -m raspberry_pi.main/' "$UNIT")"
printf '%s\n' "$NEW_UNIT" > "$UNIT"
grep -q -- ' -m raspberry_pi\.main$' "$UNIT"
systemctl daemon-reload
# Optional model. Its folder has a version in its name, so an older model is never overwritten.
if [[ -d "$SRC/model" ]]; then
    install -d -m 0755 "$DEST/model"
    cp -r "$SRC"/model/. "$DEST/model/"
    chown -R "$OWNER" "$DEST/model"
    setting() { grep -E "^$1=" "$SRC/settings.env" | tail -n 1 | cut -d= -f2-; }
    PYTHONDONTWRITEBYTECODE=1 "$DEST/.venv/bin/python" "$DEST/raspberry_pi/check_model.py" \
        "$R$(setting MODEL_PATH)" "$R$(setting LABELS_PATH)" \
        "$(setting CAMERA_WIDTH)" "$(setting CAMERA_HEIGHT)" "$(setting DETECTION_TILE_PX)"
fi
# Write into the existing files so their owner and permissions stay the same.
cat "$SRC/raspberry_pi/message_broker_access.acl" > "$ACL"
for setting in "max_queued_messages 20000" "persistent_client_expiration 14d"; do
    grep -qE "^${setting%% *}[[:space:]]" "$CONF" || printf '\n%s\n' "$setting" >> "$CONF"
done
# Optional settings shipped with the update. Everything else in the settings file is left alone.
if [[ -f "$SRC/settings.env" ]]; then
    NEW_ENV="$(mktemp)"
    awk -F= 'NR == FNR { if ($0 ~ /^[A-Z_]+=/) { value[$1] = $0 } next }
             ($1 in value) { if (!done[$1]++) print value[$1]; next } { print }
             END { for (key in value) if (!done[key]) print value[key] }' "$SRC/settings.env" "$ENV_FILE" > "$NEW_ENV"
    cat "$NEW_ENV" > "$ENV_FILE"
    rm -f "$NEW_ENV"
    echo "Settings changed: $(grep -oE '^[A-Z_]+=.*' "$SRC/settings.env" | tr '\n' ' ')"
fi

systemctl restart mosquitto
systemctl restart agridrone-rpi
echo "Restarted. Checking for $CHECK_WAIT seconds..."
STARTS="$(systemctl show -p NRestarts --value agridrone-rpi)"
sleep "$CHECK_WAIT"
systemctl is-active --quiet mosquitto
systemctl is-active --quiet agridrone-rpi
[[ "$(systemctl show -p NRestarts --value agridrone-rpi)" == "$STARTS" ]]
trap - ERR
# Remove the folders with the old names; the backup holds a copy.
rm -rf -- "${DEST:?}/rpi_agent"
if ! grep -q "=.*/codex_annadristi/.*tflite" "$ENV_FILE"; then rm -rf -- "${DEST:?}/codex_annadristi"; fi

echo "UPDATE OK"
journalctl -u agridrone-rpi --since "-$((CHECK_WAIT + 5)) seconds" --no-pager -o cat | tail -n 15 || true
grep -qsE '^persistence[[:space:]]+true' "$R/etc/mosquitto/mosquitto.conf" "$CONF" ||
    echo "Note: broker persistence is off, so results queued for the PC are lost if the Pi restarts."
