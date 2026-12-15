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
- `verify.py` — automated QA suite (26 checks). `py verify.py` → exit 0 = green, writes `verify-report.txt`.
- `CHECKLIST.md` — human QA checklist; automated items are covered by verify.py, [manual] items are not.
- `build.bat` — rebuilds the exe (pip installs + PyInstaller onefile windowed + `--add-data "themes;themes"`).
- `requirements.txt` — customtkinter, psutil, wmi, pywin32.
- CLI flags: `--selftest` (dumps all measurements as JSON to stdout + `pcstats-selftest.txt`, exit 0), `--version`.
- Do NOT commit: `dist/`, `build/`, `__pycache__/`, `*.log`, `config.json`, `pcstats-selftest.txt`, `verify-report.txt`, `PCStats.spec`.

## Features (all verified by verify.py)
12 tabs: CPU, Mainboard, Memory, SPD, Graphics, Storage, Network, System,
Sensors, Processes, Benchmark, About.
- Sensors: live CPU%/per-core bars, min/avg/max, per-core MHz (text + bar strip), RAM, pagefile,
  disk usage + disk I/O rate, network up/down, battery, uptime, process count,
  temperature (if exposed), GPU load (NVIDIA via NVML/ctypes), fans + voltages
  (WMI ACPI root\wmi, best-effort), 60s CPU/RAM history graph (canvas).
  Polling pauses automatically while the window is minimized/hidden.
- Processes: top-15 by CPU or RAM (toggle), name filter, background scan.
- Benchmark: CPU single/multi (process pool, thread fallback), mem MB/s, disk MB/s.
- Storage: disks (model/size/health/SMART predicted-failure) + partitions.
- Network: adapters (MAC/IPv4/gateway/DNS/speed/DHCP) + per-adapter live rates.
- Export report (.txt/.json/.html) + Copy report to clipboard; Ctrl+E export, Ctrl+R/F5 refresh.
- Themes switchable live from header dropdown (in-place `retheme_widget_tree` walk with batched redraws, MRO spec lookup, `_segmented_button` re-select, `clear_stuck_hover` immediate + after 250ms, hidden tabs rethemed lazily on open). Theme + window geometry + last tab persist in config.json.
- Button color policy: Refresh / Copy report / Export report always accent; in Midnight/Sunset the theme-dropdown arrow and content buttons (benchmark Run, Sort) are neutral (`secondary_button_colors()` + `_apply_secondary_styles()` on theme switch and dirty-tab retheme); in Porcelain all buttons are accent and unselected tabs use a light accent tint (#CDEAE4), not white.
- Status bar (version, theme, clock, shortcuts, HIGH TEMP alert when a sensor
  exceeds `alert_temp_c` in config.json, default 80 C). Global error handler → dialog + `pcstats-error.log`.
- System tray icon (ctypes Shell_NotifyIcon, no extra deps; disable with `"tray": false`):
  minimize hides to tray, left-click restores, right-click menu (Open/Exit).
- Persisted per-tab settings: Processes sort order (`sort_by`) alongside theme/geometry/tab.
- `installer.iss` — Inno Setup script producing `dist/PCStats-setup.exe`.

## Architecture / key decisions (do not regress these)
- Data via WMI (`wmi` lib) + psutil. Every query wrapped: `wmi_query()` returns [] on any error, `prop()` normalizes missing fields to `-`. Sections collected in `collect_static()` run in a ThreadPoolExecutor (each thread needs `pythoncom.CoInitialize()` — WMI fails silently without it in worker threads). Hardware load is async: worker thread → `_pending_static` slot → applied in `_tick()` (never call `tkinter.after` from a worker thread).
- psutil 7 removed `sensors_temperatures` on Windows → temps via `root\wmi MSAcpi_ThermalZoneTemperature` (deci-Kelvin), prefetched in the static worker, refreshed every 5s.
- Heavy work off the UI thread: a snapshot worker thread owns ALL psutil/WMI reads; the UI tick only mutates labels (avg ~8.5ms). Poll interval configurable via `update_ms` in config.json (250-60000). `PCSTATS_TIMING=1` logs per-collector ms to `pcstats-timing.log` (SLOW flag >15ms).
- Single instance: `acquire_single_instance()` holds `Global\PCStatsSingleInstanceMutex`; a second launch shows a warning dialog and exits (skipped for `--selftest`/`--version`).
- customtkinter 6 gotchas: `CTkScrollableFrame` content frame is the CANVAS window child — use `content_frame()` helper (not `_parent_frame`) for grid weights; `grid()` forwards but `grid_*configure` does NOT. Scrollbars: `slick_scrollbar()` makes them 8px + auto-hide when content fits (bbox-based check).
- StatTab: plain card only (never a nested scrollable - no per-card mini scrollbars). Compact rows (label 12px bold muted, value 13px), responsive 2→1 columns below 820px. Each stat tab (CPU..About) has ONE outer CTkScrollableFrame sheet (`self._sheets[name]`, master via `_page(name)`); all cards render into it. Clear sheets with `clear_sheet()` (destroys only the content frame's children - winfo_children() on a scrollable also lists its canvas/scrollbar, destroying those breaks it).
- Tab bar: ONE fixed compact size (seg height 36, buttons height 30, font 12 bold) applied once in `_fit_tabs()` - no width-based small/big switching (it visibly oscillated during theme changes).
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

## Session changelog (v2.1, AI-assisted, all committed+pushed, verify 26/26)
- Segmented tab buttons: retheme restores text_color from the CTkSegmentedButton spec after select/unselect (they only set fg/hover), so Porcelain tabs keep dark text after theme switches.
- File dumps are opt-in now (off by default): export no longer auto-writes pcstats-report.txt ("dump_report": true to enable), --selftest prints JSON to console and only writes pcstats-selftest.txt with "selftest_dump": true. Error log and PCSTATS_TIMING log unchanged.
- 30-loop improvement batch: number-key tab jump (1-9,0,-,=), wheel-over-tabbar switching, title shows tab, DWM dark titlebar, Ctrl+Shift+C (copy JSON) / Ctrl+Q / Ctrl+Shift+1-3 (themes), header tooltips, process double-click kill + high-CPU highlight + Rescan button, benchmark last-results persisted + copied on finish, GPU line in history graph, legend current values, status bar temp/GPU + double-click copies report, Network Copy IP + adapter Status, About repo/config-path rows + Open config folder, config in report, timestamped export filename, maximized restore, close_to_tray option, double-click stat value copies, pcstats.ico window+exe icon, tray tooltip with CPU/temp.
- Sensors tab is also a scroll sheet now (it overflowed with the new rows and had no scrollbar).
- New features: GPU load (NVML), fan/voltage WMI collectors, per-core MHz bars, tray icon + minimize-to-tray, polling pause when hidden, temp alert badge, persisted process sort, installer.iss.
- Native tk.Menu dropdown list of the theme menu is rethemed from CTkOptionMenu colors (no more white text in Porcelain after theme switches).
- Embedded plain-tk text labels (button/menu text) now track their owner widget's fg/text_color during retheme instead of getting the app background painted over them (Porcelain black-field / white-text glitches).
- Single scroll sheet per stat tab; no nested mini scrollbars anywhere; fixed tab-bar size (no more grow/shrink flicker on theme change); clear_sheet() so tab clearing can't break a scrollable.
- Network tab cards render as plain cards in the tab's single scroll sheet.
- Per-theme button colors: accent only on Refresh/Copy/Export in Midnight/Sunset (dropdown arrow + Run/Sort buttons neutral); Porcelain tabs tinted instead of white.
- Single-instance guard via named mutex + warning dialog.
- 6aac3c2/8f66690/75c4449/d6dfdd6/419265e/74e4739/dcaee8a/42a6dfb Live theme switching rework: in-place retheme walk, no more all-tabs-highlighted bug, no stuck hover, hidden tabs lazy-rethemed, much faster switching.
- c7575c6/9ed1c17/7df363e Perf: snapshot worker thread owns hardware reads; UI tick ~8.5ms; `update_ms` config; `PCSTATS_TIMING=1` per-collector timing log.
- 5845478..fcfb14d v2.1 base: 12 tabs, sections/cards redesign, themes, verify.py QA suite, packaging.
- Round-2 improvement loops R1-R16: Ctrl+F global search overlay (Esc closes), Left/Right + Ctrl+Tab tab switching, start_minimized config, Ctrl+Shift+T always-on-top (persisted), theme "auto" follows Windows light/dark, Sensors double-click value copies, status-bar process count (fixed fast-poll wiping slow snapshot fields), Processes Pause/Resume scan, benchmark live progress %, benchmark last-5 history, Network session up/down totals, right-click sensor graph clears history, About "Running from" row + Copy version info + Open error log.
- Sensors-tab improvement passes P1-P6: GPU value in history-graph legend; Temperature row turns red at/above alert_temp_c; per-core bars turn red at >=90%; per-core header shows logical core count; disk read/write lines added to the history graph; hovering the Temperature row shows every sensor reading + max. verify 37/37, exe rebuilt.
- Storage fix: drives with a blank WMI Model are no longer dropped (Caption/Name/DeviceID fallback), volumes render even with zero disk rows, and wmi_query now falls back to SELECT * when a projected query returns 0 rows (some providers silently drop rows on missing columns like PredictedFailure) - this was hiding all disks on some PCs. verify 47/47, exe rebuilt.
- Frozen exe now uses a per-user app folder %LOCALAPPDATA%/Programs/PCStats (per-user Programs convention; real Program Files needs admin writes): config.json, error log, timing log and the opt-in report/selftest dumps all land there instead of the CWD or next to the exe. About tab shows both paths. verify 47/47, exe rebuilt.
- UI-lag 10x loop: L1 Ctrl+R refresh moved off the UI thread (was a ~1s freeze, now 2ms return); L2 DWM titlebar call cached (was every 300ms); L3 copy-report async on a worker (tk vars pre-read on UI thread); L4-L6 graph/core-freq/live-graph redraws skipped when data unchanged; L7 network labels change-guarded; L8 net_io_counters syscall removed from UI tick (session totals ride the snapshot); L9 winfo calls skipped on hidden tabs; L10 config_path() makedirs-per-tick eliminated via cache + alert limit cached. Tick median 9ms->0ms. verify 47/47, exe rebuilt.
- Perf pass: all WMI queries now use column projections instead of SELECT * (network 2240->1052ms, cpu 1136->125ms, memory 549->140ms on this VM; startup->data 7.8s->4.7s best case), network adapter status merged into one query, NVML session loaded+inited once per process instead of per call. JSON schema and --selftest output unchanged. verify 47/47, exe rebuilt.
- Tray load gauges: two extra tray icons (CPU purple, RAM blue) render as small squares filled bottom-up with load level (11 pre-rendered .ico buckets in gauges/, bundled via --add-data; GaugeIcon class, ctypes Shell_NotifyIconW, left-click restores window, tooltip shows exact %). build.bat updated. verify 47/47, exe rebuilt.
- Live mini history graphs pinned to the bottom of the CPU tab (cpu_hist) and Memory tab (ram_hist), drawn from the Sensors worker's shared deques in _tick - no new threads. verify 47/47, exe rebuilt.
- UX-consistency pass: status-bar single-click theme cycle is now debounced (280ms) so double-click copies the report without also cycling the theme; About documents ALL shortcuts plus a Mouse row (dbl-click copy, right-click graph clear, tray buttons); history graph title hints right-click clears; copyable values show a hand cursor. verify 47/47, exe rebuilt.
- Audit pass: verify.py gained run_feature_checks (10 deterministic behavioral checks: tab-step wrap, search jump/close, collapsible fold/unfold, sort cycle, graph clear, hot-temp color, session totals, scroll memory, gpu-mem collector, export clipboard). The audit caught a real bug: CTk `_text_label` is None at build time so `_text_label or widget` binds were silent no-ops - fixed with a _click_target() helper binding `_canvas` (R22 collapse, L22/R7 dbl-click copy, P6 tooltip, status-bar clicks all actually work now). verify 47/47.
- Debug pass: VISUAL blob check in verify.py raced the Porcelain theme switch (screenshot caught a mid-recolor accent scrollbar thumb); fixed by settling 15 frames before scanning, and the check now reports the offending tab/pixels. 37/37 green across 8 consecutive runs.
- Round-2 loops R17-R37: --selftest JSON now includes env (python/platform/frozen/admin) + full config; BIOS serial row on Mainboard (CPU socket, SPD speed, disk serial already existed); collapsible section headers in every stat card (click to fold); per-tab scroll position remembered; "show_graph": false hides the Sensors history panel; process-row hover tooltip with full name; export copies the saved path to clipboard + status bar; GPU memory used via NVML (shown next to GPU load); high-temp marker in the window title; tray menu shows theme + temp; Sort button cycles cpu/ram/name/pid; network up/down lines in the history graph; single-click status bar cycles theme; hotkeys documented in About and source-checked by verify.py (8 new checks, 37 total).

## Quick commands
- Run app: `py pcstats.py` · Self-test: `py pcstats.py --selftest` · QA: `py verify.py` · Build: `build.bat` (or the PyInstaller line above) · Package check: run `dist/PCStats.exe --selftest` from a clean folder.
