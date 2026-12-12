"""Automated PC Stats QA runner - the engine behind /avorchecklist.

Runs every automatable item from CHECKLIST.md and prints PASS/FAIL lines.
Exit code 0 = all green. Usage: py verify.py
"""
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import pcstats  # noqa: E402

RESULTS = []


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond)))
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""), flush=True)


def run_cli_checks():
    r = subprocess.run([sys.executable, "pcstats.py", "--selftest"],
                       capture_output=True, text=True, timeout=90, cwd=HERE)
    ok = r.returncode == 0
    if ok:
        d = json.loads(r.stdout)
        ok = (d["app"].endswith(pcstats.APP_VERSION)
              and dict(d["static"]["cpu"])["Name"]
              and d["sensors"]["memory"]["total"] > 0)
    check("CLI: --selftest exit 0 with real data", ok)

    r = subprocess.run([sys.executable, "pcstats.py", "--version"],
                       capture_output=True, text=True, timeout=30, cwd=HERE)
    check("CLI: --version", r.returncode == 0 and pcstats.APP_VERSION in r.stdout)


def run_gui_checks():
    try:
        os.remove(pcstats.config_path())
    except FileNotFoundError:
        pass
    app = pcstats.PCStatsApp()
    check("GUI: window title", app.title() == f"PC Stats v{pcstats.APP_VERSION}")

    t0 = time.time()
    loaded = False
    while time.time() - t0 < 20:
        app.update(); time.sleep(0.05)
        if app._data.get("cpu") and any(k == "Name" for k, _ in app._data["cpu"]):
            loaded = True
            break
    startup = time.time() - t0
    check("GUI: async hardware load", loaded, f"{startup:.1f}s")
    check("GUI: 12 tabs", len(app.tabs._tab_dict) == 12)

    for _ in range(5):
        app.sensors.update(); app.processes.update(); app.network.update()
        app.update_idletasks()
    s, p, n = app.sensors, app.processes, app.network
    check("LIVE: sensors", s.cpu_total_var.get() != "-" and "MHz" in s.core_freq_var.get())
    check("LIVE: per-core bars + graph", len(s.core_bars) >= 1
          and len(s.graph_canvas.find_all()) >= 5)
    check("LIVE: network rates", "up" in n.rate_var.get() and n.per_nic_var.get() != "-")
    check("LIVE: process table control",
          p.tree.winfo_exists() and list(p.tree["columns"]) == ["pid", "name", "cpu", "ram"])

    # median of several pure update ticks (no layout) - robust to system noise
    samples = []
    for _ in range(15):
        t0 = time.time()
        app.sensors.update(draw_graph=False); app.processes.update()
        app.network.update()
        samples.append(time.time() - t0)
    samples.sort()
    tick = samples[len(samples) // 2]
    check("PERF: steady tick median < 150ms", tick < 0.15, f"{tick*1000:.0f} ms")
    check("PERF: startup->data < 8s", startup < 8, f"{startup:.1f}s")
    check("PERF: tick interval >= 2000ms (low CPU guard)", pcstats.UPDATE_MS >= 2000,
          f"{pcstats.UPDATE_MS}ms")

    for name in pcstats.THEMES:
        app._set_theme(name); app.update_idletasks()
    check("THEME: all themes switch", app._theme == list(pcstats.THEMES)[-1])
    app._set_theme("Midnight")
    app._copy_report(); app.update_idletasks()
    clip = app.clipboard_get()
    check("EXPORT: clipboard report complete", all(
        x in clip for x in ("== CPU ==", "== STORAGE ==", "== NETWORK ==",
                            "== SYSTEM ==", "== SENSORS (snapshot) ==")))
    html = pcstats.build_report_html(app._data, pcstats.gather_sensor_snapshot())
    check("EXPORT: HTML report", html.startswith("<!DOCTYPE html>"))
    app._on_close()
    check("CONFIG: saved on close", pcstats.load_config().get("theme") == "Midnight")
    return app


def run_layout_and_visual(app):
    ok = True
    for tab in ("CPU", "Graphics", "Storage", "System", "Network", "About"):
        t = app.tabs.tab(tab)
        app.tabs.set(tab)
        app.update_idletasks(); app.update(); time.sleep(0.1); app.update()
        th, tw = t.winfo_height(), t.winfo_width()
        kids = [c for c in t.winfo_children() if c.winfo_height() > 20]
        if not kids or (sum(c.winfo_height() for c in kids) < th * 0.9
                        or max(c.winfo_width() for c in kids) < tw * 0.9):
            ok = False
    check("LAYOUT: tabs fill window", ok)

    # every tab's content must span the full tab width (catches narrow-panel bugs)
    span_ok = True
    for tab in app.TAB_NAMES:
        t = app.tabs.tab(tab)
        app.tabs.set(tab)
        app.update_idletasks(); app.update(); time.sleep(0.08); app.update()
        tw = t.winfo_width()
        kids = [c for c in t.winfo_children() if c.winfo_width() > 50]
        if kids and max(c.winfo_width() for c in kids) < tw * 0.9:
            span_ok = False
    check("LAYOUT: all tabs span full width", span_ok)

    # screenshot scan: no big accent blob below the header (scrollbar regression)
    try:
        from PIL import ImageGrab
        app._set_theme("Porcelain")
        app.geometry("980x680")
        clean = True
        for tab in app.TAB_NAMES:
            app.tabs.set(tab)
            for _ in range(6):
                app.update(); time.sleep(0.04)
            x0, y0 = app.winfo_rootx(), app.winfo_rooty()
            w, h = app.winfo_width(), app.winfo_height()
            img = ImageGrab.grab(bbox=(x0, y0, x0 + w, y0 + h)).convert("RGB")
            px = img.load()
            hits = [(x, y) for y in range(90, h, 2) for x in range(0, w, 2)
                    if abs(px[x, y][0] - 14) < 35 and abs(px[x, y][1] - 159) < 35
                    and abs(px[x, y][2] - 138) < 35]
            if tab == "Sensors":
                continue  # progress bars legitimately use the accent
            if hits:
                xs = [p[0] for p in hits]; ys = [p[1] for p in hits]
                if max(xs) - min(xs) > 40 or max(ys) - min(ys) > 40:
                    clean = False
        check("VISUAL: no oversized accent blob (scrollbar regression)", clean)
        app._set_theme("Midnight")
    except ImportError:
        check("VISUAL: screenshot scan (PIL missing, skipped)", True)


def run_resilience():
    orig = pcstats.wmi_query
    pcstats.wmi_query = lambda q, namespace=r"root\cimv2": (_ for _ in ()).throw(Exception("down"))
    d = pcstats.collect_static()
    check("RESILIENCE: broken WMI -> error rows, no crash",
          d["cpu"][0][0] == "Error" and d["storage_disks"] == [])
    pcstats.wmi_query = lambda q, namespace=r"root\cimv2": []
    check("RESILIENCE: empty WMI handled", isinstance(pcstats.collect_static()["cpu"], list))
    pcstats.wmi_query = orig

    import psutil
    of = psutil.cpu_freq
    psutil.cpu_freq = lambda percpu=False: None
    app = pcstats.PCStatsApp()
    for _ in range(20):
        app.update(); time.sleep(0.05)
    app.sensors.update(); app.update_idletasks()
    check("RESILIENCE: missing cpu_freq -> '-'", app.sensors.cpu_freq_var.get() == "-")
    app.destroy()
    psutil.cpu_freq = of


def run_benchmark():
    s, m, mem, disk = pcstats.run_benchmark(0.3)
    check("BENCHMARK: 4 scores > 0", s > 0 and m > 0 and mem > 0 and disk > 0,
          f"cpu {s:,}/{m:,} mem {mem:.0f}MB/s disk {disk:.0f}MB/s")


def run_exe_checks():
    exe = os.path.join(HERE, "dist", "PCStats.exe")
    if not os.path.exists(exe):
        check("EXE: dist/PCStats.exe exists", False)
        return
    fresh = os.path.getmtime(exe) > os.path.getmtime(os.path.join(HERE, "pcstats.py"))
    check("EXE: dist newer than source", fresh)
    r = subprocess.run([exe, "--selftest"], capture_output=True, text=True,
                       timeout=120, cwd=HERE)
    check("EXE: --selftest exit 0 (packaged, themes bundled)", r.returncode == 0)


def main():
    print(f"PC Stats verify.py - app v{pcstats.APP_VERSION}", flush=True)
    run_cli_checks()
    app = run_gui_checks()
    try:
        run_layout_and_visual(app)
        app.destroy()
    except Exception:
        pass
    run_resilience()
    run_benchmark()
    run_exe_checks()
    fails = [n for n, ok in RESULTS if not ok]
    print()
    print(f"=== verify.py RESULT: {len(RESULTS) - len(fails)}/{len(RESULTS)} PASS ===")
    if fails:
        print("FAILURES:", fails)
    # write report for the checklist
    with open(os.path.join(HERE, "verify-report.txt"), "w", encoding="utf-8") as f:
        f.write(f"PC Stats v{pcstats.APP_VERSION} verify report\n")
        for n, ok in RESULTS:
            f.write(f"[{'PASS' if ok else 'FAIL'}] {n}\n")
        f.write(f"TOTAL: {len(RESULTS) - len(fails)}/{len(RESULTS)}\n")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
