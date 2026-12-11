# PC Stats — AI handoff prompt

You are picking up the **PC Stats** project (a CPU-Z-style hardware info + live
monitoring desktop app for Windows). Read this file fully before changing anything.

## What the app is
A single-file Windows desktop app (`pcstats.py`, packaged as `dist/PCStats.exe`)
that shows hardware info and live sensors, CPU-Z style. Current version **v2.1**.
It must run on ANY Windows 10/11 PC (x64/ARM64) — thrown on as a single exe,
no Python installed on the target. All data sources are optional: if WMI/GPU/
battery/temp is missing on a machine, the app shows `-` and never crashes.

## Repo layout (C:\Users\helpdesk\pcstats\)
- `pcstats.py` — the whole app (single file, ~65KB). Run with `py pcstats.py`.
- `themes/*.json` — 3 custom customtkinter themes: Midnight (violet), Sunset (orange), Porcelain (teal light). Bundled into the exe.
- `verify.py` — automated QA suite (21 checks). `py verify.py` → exit 0 = green, writes `verify-report.txt`.
- `CHECKLIST.md` — human QA checklist; automated items are covered by verify.py, [manual] items are not.
- `build.bat` — rebuilds the exe (pip installs + PyInstaller onefile windowed + `--add-data "themes;themes"`).
- `requirements.txt` — customtkinter, psutil, wmi, pywin32.
- CLI flags: `--selftest` (dumps all measurements as JSON to stdout + `pcstats-selftest.txt`, exit 0), `--version`.
- Do NOT commit: `dist/`, `build/`, `__pycache__/`, `*.log`, `config.json`, `pcstats-selftest.txt`, `verify-report.txt`, `PCStats.spec`.

## Features (all verified by verify.py)
12 tabs: CPU, Mainboard, Memory, SPD, Graphics, Storage, Network, System,
Sensors, Processes, Benchmark, About.
- Sensors: live CPU%/per-core bars, min/avg/max, per-core MHz, RAM, pagefile,
  disk usage + disk I/O rate, network up/down, battery, uptime, process count,
  temperature (if exposed), 60s CPU/RAM history graph (canvas).
- Processes: top-15 by CPU or RAM (toggle), name filter, background scan.
- Benchmark: CPU single/multi (process pool, thread fallback), mem MB/s, disk MB/s.
- Storage: disks (model/size/health/SMART predicted-failure) + partitions.
- Network: adapters (MAC/IPv4/gateway/DNS/speed/DHCP) + per-adapter live rates.
- Export report (.txt/.json/.html) + Copy report to clipboard; Ctrl+E export, Ctrl+R/F5 refresh.
- Themes switchable live from header dropdown; theme + window geometry + last tab persist in config.json.
- Status bar (version, theme, clock, shortcuts). Global error handler → dialog + `pcstats-error.log`.

## Architecture / key decisions (do not regress these)
- Data via WMI (`wmi` lib) + psutil. Every query wrapped: `wmi_query()` returns [] on any error, `prop()` normalizes missing fields to `-`. Sections collected in `collect_static()` run in a ThreadPoolExecutor (each thread needs `pythoncom.CoInitialize()` — WMI fails silently without it in worker threads). Hardware load is async: worker thread → `_pending_static` slot → applied in `_tick()` (never call `tkinter.after` from a worker thread).
- psutil 7 removed `sensors_temperatures` on Windows → temps via `root\wmi MSAcpi_ThermalZoneTemperature` (deci-Kelvin), prefetched in the static worker, refreshed every 5s.
- Heavy work off the UI thread: process scan runs in a worker (max every 2s, only when Processes tab visible, immediate on filter change); graph redraws only when Sensors tab visible; network rates only on Network/Sensors tabs. Tick median ~36ms.
- customtkinter 6 gotchas: `CTkScrollableFrame` content frame is the CANVAS window child — use `content_frame()` helper (not `_parent_frame`) for grid weights; `grid()` forwards but `grid_*configure` does NOT. Scrollbars: `slick_scrollbar()` makes them 8px + auto-hide when content fits (bbox-based check).
- StatTab: compact rows (label 12px bold muted, value 13px), responsive 2→1 columns below 820px, panels stretch to fill the tab.
- Themes: JSON files generated from stock blue.json with all widget keys; runtime switch via `ctk.set_default_color_theme(path)` + fallback to "blue" on failure. Graph colors switch per theme.
- Packaging: PyInstaller `--onefile --windowed --add-data "themes;themes"`. `resource_path()` handles `_MEIPASS`. `multiprocessing.freeze_support()` in main. Exe startup ~3.4s (onefile unpack) — accepted tradeoff for single-file distribution.
- Config: `config.json` next to source, `%APPDATA%\PCStats\` when frozen. Error log likewise.

## How to work on it (the workflow the user expects)
1. After EVERY action, run the debug loop: state symptom → reproduce → locate → root cause → minimal fix → verify → prevent (add a check to verify.py).
2. Before shipping: `py verify.py` must exit 0 (fix-and-rerun until green), then rebuild exe via build.bat/PyInstaller, then re-run verify.py (exe freshness check included).
3. There is a global Vibe slash command `/avorchecklist` (`~/.vibe/prompts/avorchecklist.md`) that encodes exactly this: run verify.py, fix failures, rebuild if stale, list manual items as manual, summarize PASS/FAIL/manual.
4. Keep changes minimal, match existing style, no emoji, no unrequested files.

## Known limitations (tell the user, don't hide)
- CPU temperature only where the motherboard exposes ACPI thermal zone (many desktops: none → "no sensor exposed").
- Unsigned exe → SmartScreen prompt on first run (More info → Run anyway).
- Run as admin for a few extra WMI fields on some machines.
- Benchmark multi-thread uses processes only when `__main__` is a real file (else threads, GIL-bound).

## Suggested next steps if the user asks for more
- Remember last theme per machine is already saved; add per-tab column memory, system tray icon, auto-update check, remote-PC monitoring (client/server), GPU utilization (needs perf counters/admin), installer (Inno Setup .iss).

## Quick commands
- Run app: `py pcstats.py` · Self-test: `py pcstats.py --selftest` · QA: `py verify.py` · Build: `build.bat` (or the PyInstaller line above) · Package check: run `dist/PCStats.exe --selftest` from a clean folder.
