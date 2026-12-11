#!/usr/bin/env bash
# Install & Enable EC Voltage & Fast PPT Patcher Systemd Service (Persistent Across Boots)
set -euo pipefail

if [ "$EUID" -ne 0 ]; then
  echo "Error: Please run as root (e.g., sudo ./install_service.sh)" >&2
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT_PATH="${SCRIPT_DIR}/ec_voltage_patcher.py"
SERVICE_PATH="/etc/systemd/system/ec-voltage-patcher.service"
PYTHON_BIN="$(command -v python3 || echo /usr/bin/python3)"
MODPROBE_BIN="$(command -v modprobe || echo /sbin/modprobe)"

if [ ! -f "$SCRIPT_PATH" ]; then
  echo "Error: Patcher script not found at $SCRIPT_PATH" >&2
  exit 1
fi

chmod +x "$SCRIPT_PATH"
if [ -f /usr/local/bin/ryzenadj ]; then
  chmod +x /usr/local/bin/ryzenadj
fi

# 1. Ensure kernel module ec_sys with write_support=1 loads on boot
echo "Configuring persistent ec_sys kernel module..."
printf 'ec_sys\n' > /etc/modules-load.d/ec_sys.conf
printf 'options ec_sys write_support=1\n' > /etc/modprobe.d/ec_sys.conf

# 2. Load module immediately
"$MODPROBE_BIN" ec_sys write_support=1 2>/dev/null || true

# 3. Create systemd unit file
cat << EOF > "$SERVICE_PATH"
[Unit]
Description=EC RAM Voltage, Capacity & Fast PPT Patcher (Option A 35W Profile)
After=multi-user.target
Wants=multi-user.target

[Service]
Type=simple
ExecStartPre=${MODPROBE_BIN} ec_sys write_support=1
ExecStart=${PYTHON_BIN} "${SCRIPT_PATH}"
Restart=always
RestartSec=2s

[Install]
WantedBy=multi-user.target
EOF

# 4. Enable and start service
systemctl daemon-reload
systemctl enable ec-voltage-patcher.service
systemctl restart ec-voltage-patcher.service

echo "=================================================="
echo " SUCCESS: ec-voltage-patcher.service Installed & Active!"
echo " Status:"
systemctl status ec-voltage-patcher.service --no-pager
echo "=================================================="
