import json
import os
import pty
import select
import struct
import fcntl
import termios
import time
import threading
import platform
import socket
import subprocess
from datetime import datetime
from flask import Flask, render_template, Response, jsonify
from flask_sock import Sock
import psutil

app = Flask(__name__)
sock = Sock(app)

_lock = threading.Lock()
_metrics = {}
_net_prev = None
_disk_io_prev = None
_prev_time = None

_SENSOR_LABELS = {
    'acpitz':         'System / CPU Zones',
    'coretemp':       'CPU (Intel)',
    'k10temp':        'CPU (AMD)',
    'zenpower':       'CPU (AMD Zen)',
    'nvme':           'NVMe Drive',
    'mlx5':           'Mellanox NIC',
    'r8169':          'Network (r8169)',
    'cpu_thermal':    'CPU Thermal',
    'soc_thermal':    'SoC Thermal',
}

def _sensor_friendly(raw_name):
    for prefix, label in _SENSOR_LABELS.items():
        if raw_name.startswith(prefix):
            return label
    return raw_name.replace('_', ' ').title()


def _safe_float(v):
    try:
        f = float(v)
        return f if f >= 0 else None
    except (TypeError, ValueError):
        return None


def _get_gpu():
    try:
        r = subprocess.run(
            ['nvidia-smi',
             '--query-gpu=name,driver_version,utilization.gpu,utilization.memory,'
             'memory.used,memory.total,temperature.gpu,'
             'power.draw,power.limit,clocks.gr,clocks.mem,fan.speed',
             '--format=csv,noheader,nounits'],
            capture_output=True, text=True, timeout=2
        )
        if r.returncode != 0:
            return []
        gpus = []
        for line in r.stdout.strip().split('\n'):
            if not line:
                continue
            p = [x.strip() for x in line.split(',')]
            if len(p) < 12:
                continue
            mem_used = _safe_float(p[4])
            mem_total = _safe_float(p[5])
            mem_percent = round(mem_used / mem_total * 100, 1) if mem_used and mem_total else None
            gpus.append({
                'name': p[0],
                'driver': p[1],
                'util': _safe_float(p[2]) or 0,
                'mem_util': _safe_float(p[3]) or 0,
                'mem_used': mem_used,
                'mem_total': mem_total,
                'mem_percent': mem_percent,
                'temp': _safe_float(p[6]),
                'power': _safe_float(p[7]),
                'power_limit': _safe_float(p[8]),
                'clock_gpu': _safe_float(p[9]),
                'clock_mem': _safe_float(p[10]),
                'fan': _safe_float(p[11]),
            })
        return gpus
    except FileNotFoundError:
        return []
    except Exception:
        return []


def _get_temperatures():
    try:
        raw = psutil.sensors_temperatures()
        if not raw:
            return {}
        result = {}
        for name, entries in raw.items():
            friendly = _sensor_friendly(name)
            result[friendly] = [
                {
                    'label': e.label if e.label else f'Zone {i}',
                    'current': round(e.current, 1),
                    'high': round(e.high, 1) if e.high else None,
                    'critical': round(e.critical, 1) if e.critical else None,
                }
                for i, e in enumerate(entries)
            ]
        return result
    except (AttributeError, Exception):
        return {}


def _get_fans():
    try:
        raw = psutil.sensors_fans()
        if not raw:
            return {}
        result = {}
        for name, entries in raw.items():
            if not entries:
                continue
            result[name] = [
                {'label': e.label or f'Fan {i}', 'rpm': e.current}
                for i, e in enumerate(entries)
            ]
        return result
    except (AttributeError, Exception):
        return {}


def _get_battery():
    try:
        b = psutil.sensors_battery()
        if b is None:
            return None
        return {
            'percent': round(b.percent, 1),
            'power_plugged': b.power_plugged,
            'secsleft': int(b.secsleft) if b.secsleft not in (
                psutil.POWER_TIME_UNLIMITED, psutil.POWER_TIME_UNKNOWN) else -1,
        }
    except (AttributeError, Exception):
        return None


def _primary_cpu_temp(temps):
    """Pick the most meaningful CPU temperature from sensor data."""
    priority = ['CPU (Intel)', 'CPU (AMD)', 'CPU (AMD Zen)', 'CPU Thermal',
                'SoC Thermal', 'System / CPU Zones']
    core_labels = ['Package id 0', 'Physical id 0', 'Tdie', 'Tctl',
                   'CPU Temperature', 'Zone 0', 'Zone 1']
    for group in priority:
        if group not in temps:
            continue
        entries = temps[group]
        for label in core_labels:
            for e in entries:
                if e['label'] == label:
                    return e['current']
        if entries:
            return entries[0]['current']
    # fallback: anything available
    for entries in temps.values():
        if entries:
            return entries[0]['current']
    return None


def _get_disk_partitions():
    """Return usage for all mounted real filesystems."""
    partitions = []
    for p in psutil.disk_partitions():
        if 'loop' in p.device or p.fstype in ('tmpfs', 'devtmpfs', 'squashfs', 'overlay'):
            continue
        try:
            usage = psutil.disk_usage(p.mountpoint)
            partitions.append({
                'device': p.device,
                'mountpoint': p.mountpoint,
                'fstype': p.fstype,
                'total': usage.total,
                'used': usage.used,
                'free': usage.free,
                'pct': usage.percent,
            })
        except PermissionError:
            pass
    return partitions


def _collect():
    global _net_prev, _disk_io_prev, _prev_time

    # Prime CPU counters
    psutil.cpu_percent(interval=None)
    psutil.cpu_percent(interval=None, percpu=True)
    psutil.cpu_times_percent(interval=None)
    time.sleep(0.6)

    while True:
        now = time.time()

        cpu_pct = psutil.cpu_percent(interval=None)
        cpu_cores = psutil.cpu_percent(interval=None, percpu=True)
        cpu_times = psutil.cpu_times_percent(interval=None)
        cpu_freq = psutil.cpu_freq()
        try:
            cpu_freq_per = [f.current for f in psutil.cpu_freq(percpu=True)]
        except Exception:
            cpu_freq_per = None
        load = psutil.getloadavg()

        mem = psutil.virtual_memory()
        swap = psutil.swap_memory()

        disk = psutil.disk_usage('/')
        try:
            dio = psutil.disk_io_counters()
        except Exception:
            dio = None
        disk_r = disk_w = 0
        if dio and _disk_io_prev and _prev_time:
            dt = now - _prev_time
            if dt > 0:
                disk_r = max(0, (dio.read_bytes - _disk_io_prev.read_bytes) / dt)
                disk_w = max(0, (dio.write_bytes - _disk_io_prev.write_bytes) / dt)
        _disk_io_prev = dio

        net = psutil.net_io_counters()
        net_sent = net_recv = 0
        if _net_prev and _prev_time:
            dt = now - _prev_time
            if dt > 0:
                net_sent = max(0, (net.bytes_sent - _net_prev.bytes_sent) / dt)
                net_recv = max(0, (net.bytes_recv - _net_prev.bytes_recv) / dt)
        _net_prev = net
        _prev_time = now

        temps = _get_temperatures()
        fans = _get_fans()
        battery = _get_battery()
        gpu = _get_gpu()

        data = {
            'ts': datetime.now().isoformat(),
            'uptime': now - psutil.boot_time(),
            'load': list(load),
            'cpu': {
                'pct': cpu_pct,
                'cores': cpu_cores,
                'freq': cpu_freq.current if cpu_freq else None,
                'freq_max': cpu_freq.max if cpu_freq else None,
                'freq_per': cpu_freq_per,
                'times': {
                    'user': cpu_times.user,
                    'system': cpu_times.system,
                    'iowait': getattr(cpu_times, 'iowait', 0),
                    'idle': cpu_times.idle,
                    'steal': getattr(cpu_times, 'steal', 0),
                },
                'temp': _primary_cpu_temp(temps),
                'count_physical': psutil.cpu_count(logical=False),
                'count_logical': psutil.cpu_count(logical=True),
            },
            'mem': {
                'total': mem.total,
                'used': mem.used,
                'available': mem.available,
                'pct': mem.percent,
                'cached': getattr(mem, 'cached', 0),
                'buffers': getattr(mem, 'buffers', 0),
                'shared': getattr(mem, 'shared', 0),
            },
            'swap': {
                'total': swap.total,
                'used': swap.used,
                'pct': swap.percent,
            },
            'disk': {
                'total': disk.total,
                'used': disk.used,
                'free': disk.free,
                'pct': disk.percent,
                'read_rate': disk_r,
                'write_rate': disk_w,
            },
            'net': {
                'sent_rate': net_sent,
                'recv_rate': net_recv,
                'total_sent': net.bytes_sent,
                'total_recv': net.bytes_recv,
                'packets_sent': net.packets_sent,
                'packets_recv': net.packets_recv,
                'errin': net.errin,
                'errout': net.errout,
                'dropin': net.dropin,
                'dropout': net.dropout,
            },
            'temps': temps,
            'fans': fans,
            'battery': battery,
            'gpu': gpu,
        }

        with _lock:
            _metrics.clear()
            _metrics.update(data)

        time.sleep(1)


@app.route('/')
def index():
    hostname = socket.gethostname()
    cpu_model = platform.processor() or platform.machine()
    os_info = f"{platform.system()} {platform.release()}"
    try:
        ip = socket.gethostbyname(hostname)
    except Exception:
        ip = '0.0.0.0'
    return render_template('index.html',
                           hostname=hostname,
                           ip=ip,
                           cpu_model=cpu_model,
                           os_info=os_info,
                           cpu_physical=psutil.cpu_count(logical=False),
                           cpu_logical=psutil.cpu_count(logical=True),
                           total_mem=psutil.virtual_memory().total)


@app.route('/stream')
def stream():
    def generate():
        yield "retry: 3000\n\n"
        while True:
            with _lock:
                data = dict(_metrics)
            if data:
                yield f"data: {json.dumps(data)}\n\n"
            time.sleep(1)

    return Response(generate(), mimetype='text/event-stream',
                    headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})


@app.route('/processes')
def processes():
    procs = []
    for p in psutil.process_iter(['pid', 'name', 'cpu_percent', 'memory_percent',
                                   'memory_info', 'status', 'username', 'num_threads']):
        try:
            i = p.info
            procs.append({
                'pid': i['pid'],
                'name': i['name'] or '',
                'cpu': round(i['cpu_percent'] or 0, 1),
                'mem_pct': round(i['memory_percent'] or 0, 1),
                'mem_mb': round((i['memory_info'].rss if i['memory_info'] else 0) / 1048576, 1),
                'status': i['status'] or '',
                'user': (i['username'] or '').split('\\')[-1],
                'threads': i['num_threads'] or 0,
            })
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass

    procs.sort(key=lambda x: x['cpu'], reverse=True)
    return jsonify(procs[:60])


@app.route('/disks')
def disks():
    return jsonify(_get_disk_partitions())


@app.route('/net-interfaces')
def net_interfaces():
    stats = psutil.net_if_stats()
    addrs = psutil.net_if_addrs()
    counters = psutil.net_io_counters(pernic=True)
    result = []
    for name, s in stats.items():
        if not s.isup:
            continue
        ips = [a.address for a in addrs.get(name, []) if ':' not in a.address and a.address != '']
        c = counters.get(name)
        result.append({
            'name': name,
            'speed': s.speed,
            'mtu': s.mtu,
            'ip': ips[0] if ips else '',
            'bytes_sent': c.bytes_sent if c else 0,
            'bytes_recv': c.bytes_recv if c else 0,
        })
    result.sort(key=lambda x: x['bytes_recv'], reverse=True)
    return jsonify(result)


@sock.route('/terminal')
def terminal_ws(ws):
    master_fd, slave_fd = pty.openpty()

    def child_setup():
        os.setsid()
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)

    proc = subprocess.Popen(
        ['/bin/bash', '-l'],
        stdin=slave_fd, stdout=slave_fd, stderr=slave_fd,
        close_fds=True,
        preexec_fn=child_setup,
        env={**os.environ, 'TERM': 'xterm-256color'},
    )
    os.close(slave_fd)

    def ws_reader():
        try:
            while True:
                try:
                    msg = ws.receive()
                except Exception:
                    break
                if msg is None:
                    break
                try:
                    obj = json.loads(msg)
                    if obj.get('type') == 'resize':
                        cols = max(1, int(obj.get('cols', 80)))
                        rows = max(1, int(obj.get('rows', 24)))
                        fcntl.ioctl(master_fd, termios.TIOCSWINSZ,
                                    struct.pack('HHHH', rows, cols, 0, 0))
                        continue
                except (json.JSONDecodeError, TypeError, ValueError):
                    pass
                try:
                    os.write(master_fd, msg.encode() if isinstance(msg, str) else msg)
                except OSError:
                    break
        except Exception:
            pass

    threading.Thread(target=ws_reader, daemon=True).start()

    try:
        while True:
            r, _, _ = select.select([master_fd], [], [], 0.2)
            if r:
                try:
                    data = os.read(master_fd, 4096)
                    if not data:
                        break
                    ws.send(data.decode('utf-8', errors='replace'))
                except OSError:
                    break
            elif proc.poll() is not None:
                break
    except Exception:
        pass
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=2)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        try:
            os.close(master_fd)
        except OSError:
            pass


if __name__ == '__main__':
    t = threading.Thread(target=_collect, daemon=True)
    t.start()
    time.sleep(0.8)
    try:
        ip = socket.gethostbyname(socket.gethostname())
    except Exception:
        ip = '0.0.0.0'
    print(f"\n  Resource Monitor → http://{ip}:5000\n")
    app.run(host='0.0.0.0', port=5000, debug=False, threaded=True)
