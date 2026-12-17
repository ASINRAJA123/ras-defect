#!/usr/bin/env bash
# Installs the Creozen inspection unit on a Raspberry Pi 4 or 5 (64-bit Raspberry Pi OS, Bookworm or newer).
# Run inside this folder:   sudo bash install_pi.sh        (other web port: sudo PORT=8090 bash install_pi.sh)
# Other programs on the Pi are left alone: nothing is upgraded, and only the service "creozen" is started or stopped.
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "Please run: sudo bash install_pi.sh"; exit 1; }
[ "$(uname -m)" = aarch64 ] || { echo "A 64-bit Raspberry Pi OS is needed."; exit 1; }
SRC="$(cd "$(dirname "$0")" && pwd)"
APP=/opt/creozen
DATA=/var/lib/creozen
OLD=$(sed -n 's/.*CREOZEN_PORT=\([0-9]*\).*/\1/p' /etc/systemd/system/creozen.service 2>/dev/null || true)
PORT=${PORT:-${OLD:-8080}}
OLDZONE=$(sed -n 's/.* TZ=\([A-Za-z_/]*\).*/\1/p' /etc/systemd/system/creozen.service 2>/dev/null || true)
ZONE=${ZONE:-${OLDZONE:-Asia/Kolkata}}                 # clock zone of this unit only; the Pi itself keeps its own
[ -f "/usr/share/zoneinfo/$ZONE" ] || { echo "Unknown clock zone $ZONE"; exit 1; }
if [ "$PORT" != "$OLD" ] || ! systemctl is-active -q creozen; then
  [ -z "$(ss -Hltn "sport = :$PORT")" ] || { echo "Port $PORT is used by another program. Choose another one: sudo PORT=8090 bash install_pi.sh"; exit 1; }
fi
[ -f "$SRC/web/dist/index.html" ] || { echo "The folder web/dist is missing."; exit 1; }

echo "1/5 System packages"
if ! dpkg -s ffmpeg python3-venv rsync >/dev/null 2>&1; then
  export NEEDRESTART_MODE=l NEEDRESTART_SUSPEND=1 DEBIAN_FRONTEND=noninteractive      # no other service is restarted
  apt-get update -q
  apt-get install -y -q --no-upgrade ffmpeg python3-venv rsync
fi

echo "2/5 User and folders"
id creozen >/dev/null 2>&1 || useradd --system --home "$DATA" --shell /usr/sbin/nologin creozen
usermod -aG video creozen
install -d -o creozen -g creozen -m 750 "$DATA"
systemctl stop creozen 2>/dev/null || true
install -d "$APP"
rsync -a --delete --exclude data --exclude node_modules --exclude .venv --exclude __pycache__ "$SRC/" "$APP/"

echo "3/5 Python packages"
[ -x "$APP/.venv/bin/python" ] || python3 -m venv "$APP/.venv"
"$APP/.venv/bin/pip" install -q -r "$APP/requirements.txt"

echo "4/5 Automatic start"
cat > /etc/systemd/system/creozen.service <<E
[Unit]
Description=Creozen cloth inspection
After=network.target
StartLimitIntervalSec=0

[Service]
User=creozen
WorkingDirectory=$APP
Environment=CREOZEN_DATA=$DATA CREOZEN_RUN=/run/creozen CREOZEN_PORT=$PORT PYTHONUNBUFFERED=1 TZ=$ZONE
EnvironmentFile=-/etc/creozen.env
RuntimeDirectory=creozen
ExecStart=$APP/.venv/bin/python -m creozen.unit
Restart=always
RestartSec=3
TimeoutStopSec=20
MemoryMax=2500M
Nice=10
CPUWeight=50
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
ReadWritePaths=$DATA

[Install]
WantedBy=multi-user.target
E
systemctl daemon-reload

echo "5/5 Start"
systemctl enable -q creozen
systemctl restart creozen
sleep 5
systemctl is-active -q creozen || { journalctl -u creozen -n 30 --no-pager; exit 1; }
echo
echo "Ready. Open this page on a phone or computer in the same network:"
for ip in $(hostname -I); do case $ip in *:*) ;; *) echo "   http://$ip:$PORT" ;; esac; done
echo "First open Settings, choose your PIN at once, then enter the camera address."
