#!/bin/bash
set -e

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"

echo "==> Setting up Resource Monitor..."

# Create virtualenv
if [ ! -d "venv" ]; then
    python3 -m venv venv
    echo "    Created virtual environment"
fi

# Install deps
venv/bin/pip install -q --upgrade pip
venv/bin/pip install -q -r requirements.txt
echo "    Dependencies installed"

# Write systemd service
SERVICE_FILE="/etc/systemd/system/resourcemonitor.service"
if command -v systemctl &>/dev/null; then
    echo ""
    read -p "Install as systemd service (always-on, starts on boot)? [Y/n] " yn
    yn="${yn:-Y}"
    if [[ "$yn" =~ ^[Yy] ]]; then
        sudo tee "$SERVICE_FILE" > /dev/null <<EOF
[Unit]
Description=Resource Monitor Web App
After=network.target

[Service]
Type=simple
User=$USER
WorkingDirectory=$DIR
ExecStart=$DIR/venv/bin/python $DIR/app.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF
        sudo systemctl daemon-reload
        sudo systemctl enable resourcemonitor
        sudo systemctl restart resourcemonitor
        echo "    Service installed and started"
        echo ""
        IP=$(hostname -I | awk '{print $1}')
        echo "    Access at: http://${IP}:5000"
    fi
else
    echo "    systemd not found — run ./start.sh to start manually"
fi

echo ""
echo "==> Done! Run ./start.sh to start manually."
