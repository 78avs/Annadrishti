#!/bin/sh
cd "$(dirname "$0")" || exit 1
if [ ! -x .venv-dashboard/bin/python ]; then
    echo "Run ./setup_mac_linux.sh first."
    exit 1
fi
exec .venv-dashboard/bin/python dashboard/start_dashboard.py --open
