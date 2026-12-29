#!/bin/sh
cd "$(dirname "$0")" || exit 1
for py in python3.13 python3.12 python3.11 python3; do
    if "$py" -c "import sys, venv, ensurepip; sys.exit(sys.version_info < (3, 11))" >/dev/null 2>&1; then
        exec "$py" setup_dashboard.py
    fi
done
echo "Python 3.11 or newer with venv is needed (on Ubuntu or Debian: sudo apt install python3-venv)."
exit 1
