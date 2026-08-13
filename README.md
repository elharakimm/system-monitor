# System Monitor (Windows tray app)

A small app that watches your PC in real time and shows the numbers in a
small dashboard window **and** in the system tray (next to the clock):

- **CPU usage** (%)
- **RAM usage** (%)
- **Network throughput** (download / upload in MB/s)
- **Temperature** where available (NVIDIA GPU via `nvidia-smi`,
  CPU via ACPI thermal zone if the BIOS exposes it)
- **Toast alerts** when CPU, RAM or temperature pass a threshold

## Window & tray behaviour

- The dashboard window opens when the app starts.
- **Minimize** or **close** the window and it hides into the tray
  (not on the taskbar).
- Bring it back with a **double-click on the tray icon** or the tray menu
  item **Show window**.
- The tray icon shows live CPU + RAM values and changes colour
  (green / yellow / red) as load rises.
- Right-click the tray icon for:
  - **Show window** - reopen the dashboard
  - **Alerts** - toggle notifications on/off
  - **Open config** - edit thresholds in Notepad
  - **Exit** - quit

## Run

```bash
pip install -r requirements.txt
python system_monitor.py
```

## Configure

Config file: `%APPDATA%\SystemMonitor\config.json` (created on first run).

```json
{
  "refresh_interval": 2,
  "temp_interval": 10,
  "alerts_enabled": true,
  "notify_interval": 60,
  "thresholds": {
    "cpu": 90,
    "memory": 90,
    "gpu_temp": 80,
    "cpu_temp": 80
  }
}
```

- `refresh_interval` - seconds between metric updates
- `temp_interval` - seconds between temperature reads (temperature uses
  external tools, so it is checked less often)
- `notify_interval` - minimum seconds between two alerts of the same type
  (prevents spam)
- `thresholds` - trigger points; set a value to `null` to disable that alert

## Build a standalone .exe

```bat
build.bat
```

or manually:

```bash
pip install pyinstaller
pyinstaller --onefile --noconsole --name SystemMonitor system_monitor.py
```

The result is `dist\SystemMonitor.exe` - copy it anywhere and run it.
