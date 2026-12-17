#!/usr/bin/env bash
# Installs the Creozen inspection unit on a Raspberry Pi 4 or 5 (64-bit Raspberry Pi OS, Bookworm or newer).
# Run inside this folder:   sudo bash install_pi.sh
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "Please run: sudo bash install_pi.sh"; exit 1; }
[ "$(uname -m)" = aarch64 ] || { echo "A 64-bit Raspberry Pi OS is needed."; exit 1; }
SRC="$(cd "$(dirname "$0")" && pwd)"
APP=/opt/creozen
DATA=/var/lib/creozen
[ -f "$SRC/web/dist/index.html" ] || { echo "The folder web/dist is missing."; exit 1; }

echo "1/5 System packages"
apt-get update -q
apt-get install -y -q ffmpeg python3-venv rsync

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
Environment=CREOZEN_DATA=$DATA CREOZEN_RUN=/run/creozen CREOZEN_PORT=8080 PYTHONUNBUFFERED=1
RuntimeDirectory=creozen
ExecStart=$APP/.venv/bin/python -m creozen.unit
Restart=always
RestartSec=3
TimeoutStopSec=20
MemoryMax=2500M
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
ReadWritePaths=$DATA

[Install]
WantedBy=multi-user.target
E
# keep system logs small, so they never fill the card
install -d /etc/systemd/journald.conf.d
printf '[Journal]\nSystemMaxUse=200M\n' > /etc/systemd/journald.conf.d/creozen.conf
systemctl restart systemd-journald
systemctl daemon-reload

echo "5/5 Start"
systemctl enable -q creozen
systemctl restart creozen
sleep 5
systemctl is-active -q creozen || { journalctl -u creozen -n 30 --no-pager; exit 1; }
echo
echo "Ready. Open this page on a phone or computer in the same network:"
for ip in $(hostname -I); do case $ip in *:*) ;; *) echo "   http://$ip:8080" ;; esac; done
echo "First open Settings, choose your PIN at once, then enter the camera address."
