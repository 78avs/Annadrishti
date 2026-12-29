#!/usr/bin/env bash
# List what uses space on the Pi. Read-only: it changes nothing and prints no file contents.
D=/var/lib/agridrone
echo "== Disk"; df -h / | tail -1
echo "== Photos by mission (files, size, first to last day)"
find "$D/images" -mindepth 1 -maxdepth 1 -type d 2>/dev/null | sort | while read -r m; do
    days="$(find "$m" -type f -printf '%TY-%Tm-%Td\n' | sort | sed -n '1p;$p' | uniq | paste -sd' ')"
    echo "$(basename "$m"): $(find "$m" -name '*.jpg' | wc -l) photos, $(du -sh "$m" | cut -f1), $days"
done
echo "== AgriDrone data"; du -ah --max-depth=1 "$D" | sort -h
echo "== AgriDrone program"; du -h --max-depth=2 /opt/agridrone | sort -h | tail -20
echo "== Files directly in /opt/agridrone folders"; find /opt/agridrone -maxdepth 2 -type f -printf '%s %p\n' | sort -n | tail -20
echo "== Update backups"; du -sh /var/backups/agridrone-* 2>/dev/null
echo "== Settings files"; ls -l /etc/agridrone /etc/mosquitto /etc/mosquitto/conf.d
echo "== Left in /tmp"; du -sh /tmp/*agridrone* /tmp/pi_update* 2>/dev/null
echo "== Home folder"; du -ah --max-depth=1 "/home/${SUDO_USER:-pi}" | sort -h | tail -40
echo "== Logs and package downloads"; journalctl --disk-usage; du -sh /var/cache/apt
echo "== Services added"; systemctl list-unit-files --state=enabled --type=service --no-legend | awk '{print $1}' | paste -sd' '
