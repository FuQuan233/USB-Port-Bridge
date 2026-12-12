#!/bin/sh
# Explicit deployment command. Run only on the intended Linux host as root.
set -eu
if [ "$(id -u)" != 0 ]; then
    echo 'Run this installer as root on the Linux import host.' >&2
    exit 1
fi
project_dir=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
command -v python3 >/dev/null || { echo 'Install Python 3.10+ first.' >&2; exit 1; }
python3 -c 'import sys; assert sys.version_info >= (3, 10), "Python 3.10+ required"'
usbip_exe=$(command -v usbip) || { echo 'Install matching Linux usbip tools first.' >&2; exit 1; }
install -d -m 0755 /opt/usb-port-bridge/bridge
install -d -m 0700 /etc/usb-port-bridge /var/lib/usb-port-bridge
install -m 0644 "$project_dir"/bridge/*.py /opt/usb-port-bridge/bridge/
install -m 0644 "$project_dir/linux_server.py" /opt/usb-port-bridge/linux_server.py
install -m 0644 "$project_dir/deploy/usb-port-bridge.service" /etc/systemd/system/usb-port-bridge.service
if [ ! -f /etc/usb-port-bridge/server.json ]; then
    install -m 0600 "$project_dir/deploy/server.example.json" /etc/usb-port-bridge/server.json
    USBIP_EXE="$usbip_exe" python3 - <<'PY'
import json, os
p = '/etc/usb-port-bridge/server.json'
with open(p) as f:
    cfg = json.load(f)
cfg['usbip'] = os.environ['USBIP_EXE']
with open(p, 'w') as f:
    json.dump(cfg, f, indent=2)
PY
fi
systemctl daemon-reload
echo 'Installed. Edit /etc/usb-port-bridge/server.json before starting the service.'
echo 'Then run: systemctl enable --now usb-port-bridge'
echo 'No firewall or VPN settings were changed.'
