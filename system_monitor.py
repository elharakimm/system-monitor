"""System Monitor - Windows tray app with live dashboard window.

Shows a small window with live CPU, RAM, network, GPU, disk and process
readings. Minimize or close the window and it hides into the system tray
(next to the clock); double-click the tray icon to bring it back.

Run:  python system_monitor.py
Exit: right-click the tray icon -> Exit.
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import ttk

import psutil
import pystray
from PIL import Image, ImageDraw, ImageFont

APP_NAME = "System Monitor"

BG = "#0e1117"
CARD = "#1c1f26"
TEXT = "#fafafa"
MUTED = "#9aa0a6"
GREEN = "#46b877"
YELLOW = "#f1c40f"
RED = "#e74c3c"
ACCENT = "#4f8bf9"

DEFAULTS = {
    "refresh_interval": 2,
    "temp_interval": 10,
    "alerts_enabled": True,
    "notify_interval": 60,
    "thresholds": {
        "cpu": 90,
        "memory": 90,
        "gpu_temp": 80,
        "cpu_temp": 80,
    },
}


# ---------------------------------------------------------------- config

def config_path() -> str:
    base = os.getenv("APPDATA") or os.path.expanduser("~")
    folder = os.path.join(base, "SystemMonitor")
    os.makedirs(folder, exist_ok=True)
    return os.path.join(folder, "config.json")


def load_config() -> dict:
    path = config_path()
    cfg = dict(DEFAULTS)
    try:
        with open(path, encoding="utf-8") as fh:
            cfg.update(json.load(fh))
    except (FileNotFoundError, json.JSONDecodeError):
        pass
    return cfg


def save_config(cfg: dict) -> None:
    try:
        with open(config_path(), "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, indent=2)
    except OSError:
        pass


def _no_window() -> int:
    if os.name == "nt":
        return subprocess.CREATE_NO_WINDOW
    return 0


# ---------------------------------------------------------------- sensors

def read_sensors() -> tuple[dict[str, float], dict | None]:
    """Return (temps {label: celsius}, gpu_info dict or None)."""
    temps: dict[str, float] = {}
    gpu: dict | None = None

    # NVIDIA GPU via nvidia-smi
    try:
        out = subprocess.run(
            ["nvidia-smi",
             "--query-gpu=temperature.gpu,utilization.gpu,"
             "memory.used,memory.total,name",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=10,
            creationflags=_no_window(),
        ).stdout
        for line in out.splitlines():
            parts = [p.strip() for p in line.split(",")]
            if len(parts) == 5 and parts[0].isdigit():
                gpu = {
                    "name": parts[4],
                    "temp": float(parts[0]),
                    "util": float(parts[1]),
                    "mem_used_gb": int(parts[2]) / 1024,
                    "mem_total_gb": int(parts[3]) / 1024,
                }
                temps[f"GPU ({parts[4]})"] = float(parts[0])
    except (OSError, subprocess.SubprocessError):
        pass

    # CPU via ACPI thermal zone (only present when exposed by the BIOS)
    try:
        script = ("Get-CimInstance -Namespace root/wmi "
                  "-ClassName MSAcpi_ThermalZoneTemperature "
                  "| Select-Object -ExpandProperty CurrentTemperature")
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command", script],
            capture_output=True, text=True, timeout=15,
            creationflags=_no_window(),
        ).stdout
        for token in out.split():
            if token.strip().isdigit():
                celsius = int(token) / 10.0 - 273.15
                temps["CPU"] = max(0.0, round(celsius, 1))
                break
    except (OSError, subprocess.SubprocessError):
        pass

    # Linux / macOS (fallback if ever run there)
    if hasattr(psutil, "sensors_temperatures"):
        try:
            for name, entries in psutil.sensors_temperatures().items():
                for entry in entries:
                    if entry.current is not None:
                        temps.setdefault(name, round(entry.current, 1))
        except Exception:
            pass

    return temps, gpu


def top_processes(prev: dict) -> tuple[dict, list[dict]]:
    """Return (pid->Popen map, rows sorted by CPU). Rows: name/cpu/mem."""
    cur: dict[int, psutil.Process] = {}
    rows: list[dict] = []
    seen = set()
    for p in psutil.process_iter(["pid", "name", "memory_percent"]):
        try:
            pid = p.info["pid"]
            seen.add(pid)
            old = prev.get(pid)
            if old is not None:
                cpu = old.cpu_percent(None) or 0.0
            else:
                p.cpu_percent(None)
                cpu = 0.0
            cur[pid] = p
            rows.append({
                "name": (p.info["name"] or "?")[:24],
                "cpu": cpu,
                "mem": p.info["memory_percent"] or 0.0,
            })
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    rows.sort(key=lambda r: r["cpu"], reverse=True)
    return cur, rows


def sample_metrics(last_net: tuple, last_disk: tuple, elapsed: float,
                   prev_procs: dict) -> tuple[dict, dict, dict]:
    """Gather metrics. Returns (metrics, new_net, new_disk counters)."""
    net = psutil.net_io_counters()
    disk = psutil.disk_io_counters()
    mem = psutil.virtual_memory()
    boot = time.time() - psutil.boot_time()
    freq = None
    try:
        f = psutil.cpu_freq()
        freq = round(f.current) if f else None
    except Exception:
        pass
    battery = None
    try:
        b = psutil.sensors_battery()
        battery = round(b.percent) if b else None
    except Exception:
        pass

    metrics = {
        "cpu": psutil.cpu_percent(interval=None),
        "cpu_cores": psutil.cpu_percent(interval=None, percpu=True),
        "cpu_freq_mhz": freq,
        "memory": mem.percent,
        "mem_used_gb": mem.used / 1e9,
        "mem_total_gb": mem.total / 1e9,
        "swap_pct": psutil.swap_memory().percent,
        "net_down_mbs": (net.bytes_recv - last_net[1]) / elapsed / 1e6 if elapsed > 0 else 0,
        "net_up_mbs": (net.bytes_sent - last_net[0]) / elapsed / 1e6 if elapsed > 0 else 0,
        "disk_read_mbs": (disk.read_bytes - last_disk[0]) / elapsed / 1e6 if elapsed > 0 else 0,
        "disk_write_mbs": (disk.write_bytes - last_disk[1]) / elapsed / 1e6 if elapsed > 0 else 0,
        "uptime_sec": int(boot),
        "battery": battery,
    }

    drives = []
    for part in psutil.disk_partitions(all=False):
        if part.fstype and "cdrom" in part.fstype.lower():
            continue
        try:
            u = psutil.disk_usage(part.mountpoint)
            drives.append({
                "mount": part.mountpoint,
                "pct": u.percent,
                "used_gb": u.used / 1e9,
                "total_gb": u.total / 1e9,
            })
        except (PermissionError, OSError):
            continue
    metrics["drives"] = drives

    prev_procs, rows = top_processes(prev_procs)
    metrics["top_cpu"] = sorted(rows, key=lambda r: r["cpu"], reverse=True)[:5]
    metrics["top_mem"] = sorted(rows, key=lambda r: r["mem"], reverse=True)[:5]

    return metrics, net, disk


# ---------------------------------------------------------------- tray icon

def make_icon(cpu: float, mem: float) -> Image.Image:
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    color = GREEN
    if cpu >= 75:
        color = YELLOW
    if cpu >= 90:
        color = RED

    draw.rounded_rectangle((2, 2, 61, 61), radius=14, fill=(17, 17, 20, 255))
    draw.rounded_rectangle((2, 2, 61, 61), radius=14, outline=color, width=2)

    font_big = _font(17)
    font_small = _font(11)

    bbox = draw.textbbox((0, 0), f"{cpu:3.0f}%", font=font_big)
    x = (64 - (bbox[2] - bbox[0])) // 2
    draw.text((x, 18), f"{cpu:3.0f}%", font=font_big, fill=color)

    bbox = draw.textbbox((0, 0), f"RAM {mem:3.0f}%", font=font_small)
    x = (64 - (bbox[2] - bbox[0])) // 2
    draw.text((x, 42), f"RAM {mem:3.0f}%", font=font_small, fill=(200, 200, 210))

    return img


def _font(size: int):
    for name in ("segoeuib.ttf", "seguisb.ttf", "arialbd.ttf", "arial.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


# ---------------------------------------------------------------- notify

def notify(title: str, message: str) -> None:
    try:
        from winotify import Notification
        toast = Notification(app_id=APP_NAME, title=title, msg=message,
                             duration="short")
        toast.show()
    except Exception:
        try:
            import winsound
            winsound.MessageBeep()
        except Exception:
            pass


# ---------------------------------------------------------------- dashboard

class Dashboard:
    def __init__(self, state: dict):
        self.state = state
        self.q: queue.Queue = state["q"]

        self.root = tk.Tk()
        self.root.title(APP_NAME)
        self.root.configure(bg=BG)
        self.root.resizable(False, False)
        self.root.protocol("WM_DELETE_WINDOW", self.hide_to_tray)
        self.root.bind("<Unmap>", self._on_unmap)

        self._style()

        self.cpu_rows: list[tk.Label] = []
        self.proc_labels: list[tk.Label] = []
        self._build()

        self.root.after(150, self._poll)

    def _style(self) -> None:
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure("Bar.Horizontal.TProgressbar", troughcolor=CARD,
                        bordercolor=CARD, lightcolor=GREEN, darkcolor=GREEN,
                        background=GREEN)

    def _bar(self, parent, row, col, maxval=100, length=230):
        bar = ttk.Progressbar(parent, style="Bar.Horizontal.TProgressbar",
                              maximum=maxval, length=length)
        bar.grid(row=row, column=col, columnspan=3, sticky="we", pady=2)
        return bar

    def _build(self) -> None:
        pad = 16
        frame = tk.Frame(self.root, bg=BG, padx=pad, pady=pad)
        frame.pack(fill="both", expand=True)

        self.vf = ("Segoe UI", 13, "bold")
        self.lf = ("Segoe UI", 10)
        self.sf = ("Segoe UI", 9)
        self.tf = ("Segoe UI", 8)

        # ---- CPU
        self.cpu_pct = tk.Label(frame, text="--%", font=self.vf, fg=GREEN, bg=BG)
        self.cpu_pct.grid(row=0, column=3, sticky="e", padx=(10, 0))
        self.cpu_bar = self._bar(frame, 0, 0)

        cores_txt = tk.Label(frame, text="cores: --", font=self.sf, fg=MUTED, bg=BG)
        cores_txt.grid(row=1, column=0, columnspan=3, sticky="w")
        self.cores_txt = cores_txt

        info_txt = tk.Label(frame, text="freq -- MHz    uptime --", font=self.sf,
                            fg=MUTED, bg=BG)
        info_txt.grid(row=1, column=3, sticky="e")
        self.info_txt = info_txt

        # ---- RAM
        self.mem_pct = tk.Label(frame, text="--%", font=self.vf, fg=GREEN, bg=BG)
        self.mem_pct.grid(row=2, column=3, sticky="e", padx=(10, 0))
        self.mem_bar = self._bar(frame, 2, 0)

        mem_txt = tk.Label(frame, text="used/total -- GB", font=self.sf, fg=MUTED, bg=BG)
        mem_txt.grid(row=3, column=0, columnspan=3, sticky="w")
        self.mem_txt = mem_txt

        # ---- GPU
        self.gpu_row = tk.Frame(frame, bg=BG)
        self.gpu_row.grid(row=4, column=0, columnspan=4, sticky="we", pady=(10, 0))
        self.gpu_name = tk.Label(self.gpu_row, text="GPU: --", font=self.lf, fg=TEXT, bg=BG)
        self.gpu_name.grid(row=0, column=0, sticky="w")
        self.gpu_util = tk.Label(self.gpu_row, text="--", font=self.vf, fg=GREEN, bg=BG)
        self.gpu_util.grid(row=0, column=1, sticky="e", padx=(8, 0))
        self.gpu_bar = self._bar(self.gpu_row, 1, 0, length=300)
        self.gpu_detail = tk.Label(self.gpu_row, text="", font=self.sf, fg=MUTED, bg=BG)
        self.gpu_detail.grid(row=2, column=0, columnspan=2, sticky="w")
        self.gpu_row.grid_remove()

        # ---- Network
        self.net_txt = tk.Label(frame, text="\u2193 -- MB/s    \u2191 -- MB/s",
                                font=self.lf, fg=TEXT, bg=BG)
        self.net_txt.grid(row=5, column=0, columnspan=4, sticky="w", pady=(12, 0))

        # ---- Disk
        self.disk_txt = tk.Label(frame, text="disk --", font=self.lf, fg=TEXT, bg=BG)
        self.disk_txt.grid(row=6, column=0, columnspan=4, sticky="w", pady=(8, 0))
        self.disk_io = tk.Label(frame, text="R -- MB/s    W -- MB/s",
                                font=self.sf, fg=MUTED, bg=BG)
        self.disk_io.grid(row=7, column=0, columnspan=4, sticky="w")

        # ---- Top processes
        tk.Label(frame, text="Top processes (CPU / MEM)", font=self.lf, fg=TEXT,
                 bg=BG).grid(row=8, column=0, columnspan=4, sticky="w", pady=(12, 2))
        for i in range(5):
            lbl = tk.Label(frame, text="", font=self.tf, fg=MUTED, bg=BG, anchor="w")
            lbl.grid(row=9 + i, column=0, columnspan=4, sticky="we")
            self.proc_labels.append(lbl)

        # ---- Footer
        self.status = tk.Label(frame, text="starting...", font=self.sf, fg=MUTED, bg=BG)
        self.status.grid(row=14, column=0, columnspan=4, sticky="w", pady=(12, 0))

        frame.columnconfigure(0, weight=1)

    def _on_unmap(self, _event) -> None:
        if self.root.state() == "iconic":
            self.root.after(100, self.hide_to_tray)

    def hide_to_tray(self) -> None:
        self.root.withdraw()

    def show_window(self) -> None:
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def _bar_color(self, value: float) -> str:
        if value >= 90:
            return RED
        if value >= 75:
            return YELLOW
        return GREEN

    def _recolor(self, value: float) -> None:
        color = self._bar_color(value)
        ttk.Style(self.root).configure("Bar.Horizontal.TProgressbar",
                                       background=color, lightcolor=color,
                                       darkcolor=color)

    def _poll(self) -> None:
        while True:
            try:
                item = self.q.get_nowait()
            except queue.Empty:
                break
            if item == "EXIT":
                self.state["stop"] = True
                self.root.destroy()
                return
            self._apply(item)

        self.root.after(150, self._poll)

    def _fmt_uptime(self, sec: int) -> str:
        h, rem = divmod(sec, 3600)
        m = rem // 60
        if h:
            return f"{h}h {m}m"
        return f"{m}m {sec % 60}s"

    def _apply(self, m: dict) -> None:
        self._recolor(m["cpu"])
        self.cpu_pct.config(text=f"{m['cpu']:.0f}%", fg=self._bar_color(m["cpu"]))
        self.cpu_bar["value"] = m["cpu"]

        cores = " ".join(f"{c:.0f}" for c in m["cpu_cores"])
        self.cores_txt.config(text=f"cores: {cores} %")

        freq = f"{m['cpu_freq_mhz']} MHz" if m["cpu_freq_mhz"] else "--"
        self.info_txt.config(text=f"{freq}    up {self._fmt_uptime(m['uptime_sec'])}")

        self._recolor(m["memory"])
        self.mem_pct.config(text=f"{m['memory']:.0f}%", fg=self._bar_color(m["memory"]))
        self.mem_bar["value"] = m["memory"]
        self.mem_txt.config(
            text=f"used {m['mem_used_gb']:.1f} GB / {m['mem_total_gb']:.1f} GB"
                 f"    swap {m['swap_pct']:.0f}%")

        gpu = m.get("gpu")
        if gpu:
            self.gpu_name.config(text=f"GPU {gpu['name']}   {gpu['temp']:.0f}\u00b0C")
            self.gpu_util.config(text=f"{gpu['util']:.0f}%",
                                 fg=self._bar_color(gpu["util"]))
            self.gpu_bar["value"] = gpu["util"]
            self.gpu_detail.config(
                text=f"VRAM {gpu['mem_used_gb']:.1f} / {gpu['mem_total_gb']:.1f} GB")
            self.gpu_row.grid()
        else:
            self.gpu_row.grid_remove()

        net = (f"\u2193 {m['net_down_mbs']:.2f} MB/s    "
               f"\u2191 {m['net_up_mbs']:.2f} MB/s")
        if m["battery"] is not None:
            net += f"    battery {m['battery']}%"
        self.net_txt.config(text=net)

        drives = m["drives"]
        if drives:
            main = max(drives, key=lambda d: d["total_gb"])
            drive_text = "    ".join(
                f"{d['mount']} {d['pct']:.0f}% ({d['used_gb']:.0f}/{d['total_gb']:.0f} GB)"
                for d in drives)
            self.disk_txt.config(text=f"disks: {drive_text}",
                                 fg=TEXT if main["pct"] < 90 else YELLOW)
        else:
            self.disk_txt.config(text="disks: --")
        self.disk_io.config(
            text=f"R {m['disk_read_mbs']:.1f} MB/s    W {m['disk_write_mbs']:.1f} MB/s")

        for i, lbl in enumerate(self.proc_labels):
            cpu_row = m["top_cpu"][i] if i < len(m["top_cpu"]) else None
            mem_row = m["top_mem"][i] if i < len(m["top_mem"]) else None
            if cpu_row and mem_row:
                text = (f"  {cpu_row['name']:<24} {cpu_row['cpu']:5.1f}%   |   "
                        f"{mem_row['name']:<24} {mem_row['mem']:5.1f}%")
            elif cpu_row:
                text = f"  {cpu_row['name']:<24} {cpu_row['cpu']:5.1f}%"
            else:
                text = ""
            lbl.config(text=text)

        self.status.config(
            text=f"updated {time.strftime('%H:%M:%S')}   "
                 f"alerts {'ON' if self.state['alerts'] else 'OFF'}")


# ---------------------------------------------------------------- tray menu

def build_menu(state: dict, dashboard: Dashboard) -> pystray.Menu:
    def show_window(icon, item):
        dashboard.show_window()

    def toggle_alerts(icon, item):
        state["alerts"] = not state["alerts"]
        state["cfg"]["alerts_enabled"] = state["alerts"]
        save_config(state["cfg"])

    def open_config(icon, item):
        try:
            os.startfile(config_path())  # type: ignore[attr-defined]
        except OSError:
            pass

    def quit_app(icon, item):
        state["q"].put("EXIT")

    return pystray.Menu(
        pystray.MenuItem("Show window", show_window, default=True),
        pystray.MenuItem(
            "Alerts",
            toggle_alerts,
            checked=lambda item: state["alerts"],
        ),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Open config", open_config),
        pystray.MenuItem("Exit", quit_app),
    )


# ---------------------------------------------------------------- monitor

def monitor_loop(icon: pystray.Icon, state: dict, q: queue.Queue) -> None:
    cfg = state["cfg"]
    last_net = psutil.net_io_counters()
    last_disk = psutil.disk_io_counters()
    prev_procs: dict[int, psutil.Process] = {}
    last_notify = {k: 0.0 for k in ("cpu", "memory", "gpu_temp", "cpu_temp")}
    last_time = time.monotonic()
    last_sensor_time = 0.0
    cached_temps: dict[str, float] = {}
    cached_gpu: dict | None = None

    time.sleep(5)  # let percentages settle before alerting

    while not state["stop"]:
        now = time.monotonic()
        elapsed = now - last_time
        last_time = now

        try:
            metrics, last_net, last_disk = sample_metrics(
                last_net, last_disk, elapsed, prev_procs)
        except Exception:
            time.sleep(cfg["refresh_interval"])
            continue
        cpu = metrics["cpu"]
        mem = metrics["memory"]

        if now - last_sensor_time >= cfg["temp_interval"]:
            try:
                cached_temps, cached_gpu = read_sensors()
            except Exception:
                cached_temps, cached_gpu = {}, None
            last_sensor_time = now
        metrics["temps"] = cached_temps
        metrics["gpu"] = cached_gpu

        q.put(metrics)

        if cfg["alerts_enabled"] and state["alerts"]:
            thr = cfg["thresholds"]
            for key, label, value, limit in (
                ("cpu", "CPU usage", cpu, thr["cpu"]),
                ("memory", "RAM usage", mem, thr["memory"]),
            ):
                if limit and value >= limit \
                        and now - last_notify[key] >= cfg["notify_interval"]:
                    last_notify[key] = now
                    notify(f"{APP_NAME}: high {label}",
                           f"{label} is at {value:.0f}% (limit {limit:.0f}%).")
            for key, label, value in (("gpu_temp", "GPU", cached_temps.get("GPU")),
                                      ("cpu_temp", "CPU", cached_temps.get("CPU"))):
                limit = thr.get(key)
                if value is not None and limit and value >= limit \
                        and now - last_notify[key] >= cfg["notify_interval"]:
                    last_notify[key] = now
                    notify(f"{APP_NAME}: high {label} temperature",
                           f"{label} temperature is {value:.0f}C "
                           f"(limit {limit:.0f}C).")

        temp_lines = "  |  ".join(f"{k}: {v:.0f}C" for k, v in cached_temps.items()) \
            if cached_temps else "temp: n/a"
        state["tooltip"] = (
            f"CPU {cpu:.0f}%   RAM {mem:.0f}%\n"
            f"\u2193 {metrics['net_down_mbs']:.2f} MB/s   "
            f"\u2191 {metrics['net_up_mbs']:.2f} MB/s\n"
            f"{temp_lines}"
        )

        try:
            icon.icon = make_icon(cpu, mem)
            icon.title = state["tooltip"]
        except Exception:
            pass

        time.sleep(cfg["refresh_interval"])

    try:
        icon.stop()
    except Exception:
        pass


# ---------------------------------------------------------------- app

def main() -> None:
    cfg = load_config()
    state = {
        "cfg": cfg,
        "alerts": bool(cfg["alerts_enabled"]),
        "stop": False,
        "tooltip": "Starting...",
        "q": queue.Queue(),
    }

    dashboard = Dashboard(state)

    icon = pystray.Icon(
        APP_NAME,
        make_icon(0, 0),
        title=APP_NAME,
        menu=build_menu(state, dashboard),
    )

    threading.Thread(target=monitor_loop, args=(icon, state, state["q"]),
                     daemon=True).start()

    try:
        icon.run_detached()
    except Exception:
        pass

    dashboard.root.mainloop()

    state["stop"] = True
    try:
        icon.stop()
    except Exception:
        pass


if __name__ == "__main__":
    try:
        main()
    except Exception as err:
        try:
            with open(os.path.join(os.path.dirname(sys.executable),
                                   "system_monitor.log"), "a",
                      encoding="utf-8") as fh:
                fh.write(f"[{time.strftime('%F %T')}] {err}\n")
        except OSError:
            pass
        raise
