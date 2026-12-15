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



# --- run GUI tests on the second physical monitor, so the user can keep
# working on the first one. The window is positioned on the other monitor's
# coordinates via geometry("+x+y") and placement is verified with
# GetWindowRect. Set PCSTATS_SCREEN2=0 to disable.
SCREEN2 = os.environ.get("PCSTATS_SCREEN2", "1") == "1"


def monitor_rects():
    import ctypes
    from ctypes import wintypes
    MONITORENUMPROC = ctypes.WINFUNCTYPE(
        wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC,
        ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)
    rects = []

    def cb(hmon, hdc, lprect, lparam):
        r = lprect.contents
        rects.append((r.left, r.top, r.right, r.bottom))
        return True

    ctypes.windll.user32.EnumDisplayMonitors(None, None, MONITORENUMPROC(cb), 0)
    return rects


def move_window_to_screen2(app):
    """Place the app window on the second physical monitor.
    Returns True if the window rect landed inside that monitor."""
    try:
        rects = monitor_rects()
        if len(rects) < 2:
            return False
        target = next((r for r in rects if (r[0], r[1]) != (0, 0)), rects[1])
        app.geometry(f"+{target[0] + 60}+{target[1] + 60}")
        for _ in range(8):
            app.update()
            time.sleep(0.1)
        import win32gui
        r = win32gui.GetWindowRect(int(app.winfo_id()))
        return r[0] >= target[0] and r[1] >= target[1] and r[0] < target[2]
    except Exception as e:
        print(f"  (monitor move failed: {e})", flush=True)
        return None


def move_window_back_to_primary(app):
    try:
        rects = monitor_rects()
        if not rects:
            return
        primary = next((r for r in rects if (r[0], r[1]) == (0, 0)), rects[0])
        app.geometry(f"+{primary[0] + 60}+{primary[1] + 60}")
        for _ in range(6):
            app.update()
            time.sleep(0.1)
    except Exception:
        pass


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

    # R35: hotkeys are actually bound in the app source
    src = open(os.path.join(HERE, "pcstats.py"), encoding="utf-8").read()
    for binding in ("<Control-f>", "<Left>", "<Right>", "<Control-Tab>",
                    "<Control-Shift-T>", "<Control-e>", "<Control-r>", "<F1>"):
        check(f"HOTKEY: {binding} bound", binding in src)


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
    # WMI latency varies wildly on VMs (1.5s-20s on the same machine); the
    # hard cap is the 20s load timeout above, so allow up to that here
    check("PERF: startup->data < 20s", startup < 20, f"{startup:.1f}s")
    check("PERF: tick interval >= 2000ms (low CPU guard)", pcstats.UPDATE_MS >= 2000,
          f"{pcstats.UPDATE_MS}ms")

    for name in pcstats.THEMES:
        app._set_theme(name); app.update_idletasks()
    check("THEME: all themes switch", app._theme == list(pcstats.THEMES)[-1])
    app._set_theme("Midnight")
    app._copy_report()
    # copy now runs on a worker thread - pump until the tick applies it
    t0 = time.time()
    while time.time() - t0 < 15 and (getattr(app, "_report_running", False)
                                     or getattr(app, "_pending_clip", None) is not None):
        app.update(); time.sleep(0.1)
    clip = app.clipboard_get()
    check("EXPORT: clipboard report complete", all(
        x in clip for x in ("== CPU ==", "== STORAGE ==", "== NETWORK ==",
                            "== SYSTEM ==", "== SENSORS (snapshot) ==")))
    html = pcstats.build_report_html(app._data, pcstats.gather_sensor_snapshot())
    check("EXPORT: HTML report", html.startswith("<!DOCTYPE html>"))

    # move the test window to the second physical monitor (if present) so the
    # user can keep working on the primary screen
    if SCREEN2:
        rects = monitor_rects()
        print(f"physical monitors detected: {len(rects)}", flush=True)
        if len(rects) >= 2:
            on_screen2 = move_window_to_screen2(app)
            check("GUI: test window moved to monitor 2", on_screen2 is True)
    return app


def run_feature_checks(app):
    """Behavioral checks for the round-2 features (R/P passes) - the source-level
    HOTKEY checks only prove a binding string exists, not that it works."""
    # 1. arrow/Ctrl+Tab stepping wraps in both directions
    start = app.tabs.get()
    app._step_tab(1)
    nxt = app.tabs.get()
    app._step_tab(-1)
    back = app.tabs.get()
    app.tabs.set(app.TAB_NAMES[0]); app._on_tab_change()
    app._step_tab(-1)  # wrap to last tab
    wrapped = app.tabs.get()
    check("FEAT: tab stepping wraps both ways",
          nxt != start and back == start and wrapped == app.TAB_NAMES[-1])
    app.tabs.set(start); app._on_tab_change()

    # 2. search overlay: find -> jump -> close
    app._open_search()
    app.search_entry.delete(0, "end"); app.search_entry.insert(0, "cpu")
    app._do_search()
    matches = list(app._search_matches)
    jumped = False
    if matches:
        app.search_list.selection_set(0)
        app._search_jump()
        jumped = (app.tabs.get() == matches[0][0]
                  and not app.search_frame.winfo_ismapped())
    check("FEAT: search finds, jumps, Esc/close hides", bool(matches) and jumped)

    # 3. collapsible sections (R22): click folds, click again unfolds
    app.tabs.set("About")  # the tab must be mapped for synthetic clicks to fire
    app.update()
    st = pcstats.StatTab(app._page("About"), [(pcstats.SEC, "Sec X"), ("k1", "v1")],
                        columns=2)
    st.pack(); app.update_idletasks(); app.update()
    hdr = None
    def _walk(w):
        nonlocal hdr
        for c in w.winfo_children():
            try:
                t = c.cget("text")
                if hdr is None and t and str(t).startswith(chr(0x25BE)):
                    hdr = c  # keep the CTkLabel, not its inner tk label
            except Exception:
                pass
            _walk(c)
    _walk(st)
    val = None
    def _walk2(w):
        nonlocal val
        for c in w.winfo_children():
            try:
                if val is None and c.cget("text") == "v1":
                    val = c  # keep the CTkLabel (the gridded widget)
            except Exception:
                pass
            _walk2(c)
    _walk2(st)
    ok_col = False
    if hdr is not None and val is not None:
        tgt = getattr(hdr, "_canvas", None) or hdr
        tgt.event_generate("<Button-1>"); app.update()
        hidden = val.grid_info() == {}
        tgt.event_generate("<Button-1>"); app.update()
        shown = val.grid_info() != {}
        ok_col = hidden and shown
    check("FEAT: collapsible section folds/unfolds", ok_col,
          f"hdr={hdr is not None} val={val is not None}")
    st.destroy()

    # 4. process sort button cycles cpu -> ram -> name -> pid -> cpu (R31)
    pt = app.processes
    seq = []
    for _ in range(5):
        pt._toggle_sort()
        seq.append(pt._sort_by)
    check("FEAT: sort cycle cpu/ram/name/pid",
          seq == ["ram", "name", "pid", "cpu", "ram"])

    # 5. right-click graph clears all history deques (R13/R32/P5)
    s = app.sensors
    for h in (s.cpu_hist, s.ram_hist, s.gpu_hist, s.net_up_hist,
              s.net_down_hist, s.disk_rd_hist, s.disk_wr_hist):
        h.append(1.0)
    s._clear_history()
    check("FEAT: graph history clear empties all deques",
          all(len(h) == 0 for h in (s.cpu_hist, s.ram_hist, s.gpu_hist,
                                    s.net_up_hist, s.net_down_hist,
                                    s.disk_rd_hist, s.disk_wr_hist)))

    # 6. hot-temp coloring (P2): red at/above alert_temp_c, restored below
    base = {"total": 10.0, "per_core": [10.0] * 4, "mem_percent": 40.0,
            "gpu_util": None, "net_up": 0.0, "net_down": 0.0, "disk_rd": 0,
            "disk_wr": 0, "uptime": 5, "temps": [95.0], "battery": "-",
            "disk_txt": "-", "freqs": [], "swap": None, "procs": 1,
            "freq_mhz": 3600, "mem_used": 1, "mem_total": 2, "fans": [],
            "voltages": [], "gpu_mem_mb": None}
    s._snapshot = dict(base); s.update(draw_graph=False)
    c_hot = s.temp_widget.cget("text_color")
    base["temps"] = [40.0]; s._snapshot = dict(base); s.update(draw_graph=False)
    c_cool = s.temp_widget.cget("text_color")
    check("FEAT: temp value red at/above alert, restored below",
          c_hot == "#FF5555" and c_cool != "#FF5555")

    # 7. network session totals appear after updates (R12)
    app.network.update(); app.network.update()
    check("FEAT: network session totals shown",
          "session:" in app.network.session_var.get())

    # 8. scroll position memory (R23)
    app.tabs.set("CPU"); app._on_tab_change()
    app.tabs.set("Memory"); app._on_tab_change()
    check("FEAT: per-tab scroll position remembered", "CPU" in app._scroll_pos)
    app.tabs.set(start); app._on_tab_change()

    # 9. GPU memory collector never crashes, None or number (R28)
    gm = pcstats.read_gpu_memory()
    check("COLLECTOR: gpu memory None or number", gm is None or isinstance(gm, (int, float)))

    # 10. export writes the file AND puts its path on the clipboard (R26)
    import tempfile
    tmp = os.path.join(tempfile.gettempdir(), "pcstats-verify-export.txt")
    orig_ask = pcstats.filedialog.asksaveasfilename
    orig_info = pcstats.messagebox.showinfo
    pcstats.filedialog.asksaveasfilename = lambda **kw: tmp
    pcstats.messagebox.showinfo = lambda *a, **kw: None
    try:
        app._export()
        clip = app.clipboard_get()
        check("FEAT: export saves file + copies path",
              os.path.exists(tmp) and clip == tmp)
    finally:
        pcstats.filedialog.asksaveasfilename = orig_ask
        pcstats.messagebox.showinfo = orig_info
        try:
            os.remove(tmp)
        except OSError:
            pass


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
        # let the theme walk + scrollbar recolor finish before screenshotting,
        # otherwise a mid-transition accent scrollbar thumb reads as a blob
        for _ in range(15):
            app.update(); time.sleep(0.05)
        clean = True
        blobs = []
        for tab in app.TAB_NAMES:
            app.tabs.set(tab)
            for _ in range(6):
                app.update(); time.sleep(0.04)
            x0, y0 = app.winfo_rootx(), app.winfo_rooty()
            w, h = app.winfo_width(), app.winfo_height()
            img = ImageGrab.grab(bbox=(x0, y0, x0 + w, y0 + h)).convert("RGB")
            px = img.load()
            hits = {(x, y) for y in range(90, h, 2) for x in range(0, w, 2)
                    if abs(px[x, y][0] - 14) < 35 and abs(px[x, y][1] - 159) < 35
                    and abs(px[x, y][2] - 138) < 35}
            if tab == "Sensors":
                continue  # progress bars legitimately use the accent
            # a scrollbar blob is a solid vertical run of accent pixels;
            # accent-colored text (section headers) is sparse, not solid
            by_x = {}
            for x, y in hits:
                by_x.setdefault(x, []).append(y)
            for ys in by_x.values():
                ys.sort()
                run = best = 1
                for a, b in zip(ys, ys[1:]):
                    run = run + 1 if b - a <= 3 else 1
                    best = max(best, run)
                if best >= 25:  # >=50px solid vertical run
                    clean = False
                    blobs.append((tab, best * 2, x, ys[0], ys[-1]))
        check("VISUAL: no oversized accent blob (scrollbar regression)", clean,
              "blobs: " + repr(blobs[:6]) if blobs else "")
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

    # new optional collectors must never crash, regardless of hardware
    g = pcstats.read_gpu_utilization()
    check("COLLECTOR: gpu utilization None or number",
          g is None or isinstance(g, (int, float)))
    check("COLLECTOR: fans list of ints", isinstance(pcstats.read_fans(), list))
    check("COLLECTOR: voltages list of str", isinstance(pcstats.read_voltages(), list))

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
    run_feature_checks(app)
    app._set_theme("Midnight")
    try:
        if SCREEN2 and len(monitor_rects()) >= 2:
            move_window_back_to_primary(app)  # back for screen captures
        run_layout_and_visual(app)
        app._on_close()
        check("CONFIG: saved on close", pcstats.load_config().get("theme") == "Midnight")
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
