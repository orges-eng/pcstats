# PC Stats - pre-release QA checklist

Run this every time before shipping a new PCStats.exe. Sources: oisin/app-release-checklist
(GitHub), methodsandtools GUI Testing Checklist, MS desktop UX guidance.

**Automated part:** run `py verify.py` in this folder - it executes every automatable
item below (CLI, GUI, live data, perf budgets, layout, visual blob scan, resilience,
themes, config, exports, benchmark, exe freshness/selftest) and writes
`verify-report.txt`. Exit code 0 = all green. Only fix-and-rerun until green.
**Manual part:** the items marked [manual] below.

## 1. First-run / install experience
- [ ] Exe starts by double-click, no console window flashes (windowed build)
- [ ] Window title shows app name + version ("PC Stats vX.Y")
- [ ] Window opens with sensible default size, not off-screen; restores last size/position
- [ ] First run on a machine without Python/config works (no missing-file errors)
- [ ] SmartScreen warning is expected (unsigned exe) - documented for users
- [ ] `PCStats.exe --selftest` exits 0 and writes pcstats-selftest.txt with real data

## 2. Window & navigation
- [ ] Minimize / maximize / restore / close all work; close saves config
- [ ] Resize down to minsize (760x520) - nothing overlaps or gets cut off
- [ ] Resize very large - content fills the space, no dead areas (the old layout bug)
- [ ] Every tab is reachable and renders; switching tabs keeps live data running
- [ ] Tab order (Tab key) moves focus logically; buttons respond to keyboard
- [ ] No spelling/grammar errors in any label, button, or error message

## 3. Themes
- [ ] All themes in the dropdown apply without error and are visually distinct
- [ ] Graph canvas/grid recolors with the theme
- [ ] Chosen theme persists across restarts

## 4. Data correctness (on this PC)
- [ ] CPU tab matches Task Manager / wmic (name, cores, threads, base clock)
- [ ] Memory total matches System settings; SPD shows real stick(s)
- [ ] Storage shows real disk model + partitions with plausible sizes
- [ ] Network shows active adapter(s) with MAC/IP; live throughput moves when traffic flows
- [ ] Sensors: CPU%, per-core bars, RAM%, disk%, network, uptime all update every second
- [ ] Processes list shows real top processes, sorted, CPU% normalized to system total
- [ ] Benchmark runs to "done" and re-enables the button

## 5. Robustness / other machines
- [ ] Works when WMI is broken (simulate: fields show "-"/error rows, no crash)
- [ ] Works with no GPU / no battery / no temperature sensor (VM-like machine)
- [ ] cpu_freq missing -> shows "-", app keeps running
- [ ] Missing/bundled themes folder -> falls back to stock theme, no crash
- [ ] Run as admin vs normal user - note any differences
- [ ] High-DPI display: UI is crisp (per-monitor DPI awareness set)
- [ ] Low-RAM / busy machine: async hardware load still completes, UI never freezes

## 6. Export & report
- [ ] Export report saves .txt and .json via dialog + pcstats-report.txt in cwd
- [ ] Copy report puts the full report on the clipboard
- [ ] Report contains all sections (CPU, Mainboard, Memory, SPD, Graphics, Storage, Network, System, Sensors, Benchmark if run)

## 7. Packaging
- [ ] build.bat produces a single exe with themes bundled
- [ ] Exe runs from a clean folder (no Python on PATH needed)
- [ ] Exe size/version recorded; dist artifact is the one tested
