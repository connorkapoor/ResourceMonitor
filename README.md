# Resource Monitor

A lightweight web-based system resource monitor. Displays real-time CPU, memory, swap, disk, network, GPU, temperatures, fans, and running processes — with an embedded web terminal.

## Features

- Real-time metrics via Server-Sent Events (no page refresh needed)
- CPU usage, per-core bars, frequency, load averages, and time distribution
- Memory, swap, and disk usage with I/O rates
- Network throughput (per-second rates + totals)
- NVIDIA GPU stats (utilization, VRAM, temperature, power, clocks, fan)
- Temperature sensors and fan RPM (via `psutil`)
- Process table with search and sort
- Embedded web terminal (xterm.js over WebSocket)

## Requirements

- Python 3.8+
- Linux (uses `psutil` sensors; terminal uses `/bin/bash`)
- `nvidia-smi` in PATH for GPU stats (optional)

## Install

```bash
git clone git@github.com:connorkapoor/ResourceMonitor.git
cd ResourceMonitor
./install.sh
```

`install.sh` will:
1. Create a Python virtualenv and install dependencies
2. Optionally install and enable a systemd service so it starts on boot

## Run manually

```bash
./start.sh
```

Then open `http://<machine-ip>:5000` from any browser on the network.

## Deploying to another machine

```bash
# On the target machine
git clone git@github.com:connorkapoor/ResourceMonitor.git
cd ResourceMonitor
./install.sh
```

The service runs on port **5000** and binds to all interfaces (`0.0.0.0`), so it's accessible from anywhere on the local network once started.
