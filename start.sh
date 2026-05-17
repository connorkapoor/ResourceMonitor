#!/bin/bash
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"

if [ ! -d "venv" ]; then
    echo "Run ./install.sh first"
    exit 1
fi

IP=$(hostname -I | awk '{print $1}')
echo "Starting Resource Monitor..."
echo "  Local:   http://localhost:5000"
echo "  Network: http://${IP}:5000"
echo ""

exec venv/bin/python app.py
