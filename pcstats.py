"""PC Stats - a CPU-Z style hardware information and monitoring app for Windows.

Designed to run on any Windows PC (7/8/10/11, x64 or ARM64). Every data
source is queried defensively: if a WMI class, property or sensor is missing
on a given machine, the app shows "-" instead of crashing.
"""

import os
import re
import sys
import threading
import time
from collections import deque
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import customtkinter as ctk
import psutil
import wmi


def resource_path(rel):
    """Resolve a bundled resource, both in source and in the PyInstaller exe."""
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, rel)


# name -> (theme json, appearance mode, graph canvas bg, accent, cpu line, ram line)
THEMES = {
    "Midnight":  ("themes/midnight.json",  "dark",  "#161B27", "#8B7CF6", "#A78BFA", "#38BDF8"),
    "Sunset":    ("themes/sunset.json",    "dark",  "#2E171C", "#FF7847", "#FF8A5C", "#FBBF24"),
    "Porcelain": ("themes/porcelain.json", "light", "#FFFFFF", "#0E9F8A", "#0E9F8A", "#6366F1"),
}
DEFAULT_THEME = "Midnight"
# graph colors for the active theme, switched by _set_theme
_GRAPH_STYLE = {"grid": "#2A3347", "text": "#8A94AC", "cpu": "#A78BFA", "ram": "#38BDF8"}

SEC = "##"  # row marker ("##", "Section title") renders as a group header


def sec(title):
    return (SEC, title)


def accent_color():
    """The active theme's accent (selected segmented-button / button color)."""
    try:
        colors = ctk.ThemeManager.theme["CTkSegmentedButton"]["selected_color"]
        return colors[1] if ctk.get_appearance_mode() == "Dark" else colors[0]
    except Exception:
        return "#8B7CF6"


def secondary_button_colors():
    """Colors for content buttons (benchmark run, sort). In dark themes only
    Refresh / Copy report / Export report keep the accent; these stay neutral.
    Returns None in light themes (Porcelain) where the default accent is wanted."""
    if ctk.get_appearance_mode() != "Dark":
        return None
    theme = ctk.ThemeManager.theme
    idx = 1
    seg = theme.get("CTkSegmentedButton", {})
    def pick(v, d):
        if isinstance(v, list) and len(v) == 2:
            return v[idx]
        return v if v is not None else d
    return {
        "fg_color": pick(seg.get("fg_color"), "#1C2333"),
        "hover_color": pick(seg.get("unselected_hover_color"), "gray41"),
        "text_color": pick(seg.get("text_color"), "#E6EDF7"),
        "border_color": pick(theme.get("CTkFrame", {}).get("border_color"), "#2A3347"),
        "border_width": 2,
    }


def hairline_color():
    try:
        colors = ctk.ThemeManager.theme["CTkFrame"]["border_color"]
        return colors[1] if ctk.get_appearance_mode() == "Dark" else colors[0]
    except Exception:
        return "gray30"


def muted_text_color():
    return ("gray45", "gray62")


_THEME_COLOR_KEYS = (
    "fg_color", "top_fg_color", "border_color", "text_color",
    "text_color_disabled", "button_color", "button_hover_color",
    "progress_color", "hover_color", "selected_color", "unselected_color",
    "selected_hover_color", "unselected_hover_color", "checkmark_color",
    "placeholder_text_color", "label_fg_color", "label_text_color",
    "scrollbar_button_color", "scrollbar_button_hover_color",
)


def retheme_widget_tree(root, colors=True, tabview=None, dirty=None):
    """Apply the current color theme to all existing widgets in place.
    customtkinter only resolves theme colors at widget creation, so a live
    color-theme switch needs this walk (destroy/rebuild would take seconds)."""
    theme = ctk.ThemeManager.theme
    dark = ctk.get_appearance_mode() == "Dark"
    idx = 1 if dark else 0

    # CTk redraws synchronously inside configure(); suppress the per-widget
    # update_idletasks during the walk so all redraws batch into one pass.
    real_uii = tk.Misc.update_idletasks
    tk.Misc.update_idletasks = lambda self: None

    app_bg = theme.get("CTk", {}).get("fg_color", "#000000")
    if isinstance(app_bg, list):
        app_bg = app_bg[idx]

    def spec_for(cls):
        # subclass names (e.g. PCStatsApp) are not in the theme - walk the MRO
        for base in cls.__mro__:
            spec = theme.get(base.__name__)
            if spec is not None:
                return spec
        # CTk widgets without their own section (e.g. CTkTabview) are
        # frame-like - fall back to the CTkFrame colors
        if cls.__name__.startswith("CTk"):
            return theme.get("CTkFrame")
        return None

    visited = set()

    def walk(w):
        if id(w) in visited:
            return
        visited.add(id(w))
        try:
            if not w.winfo_exists():
                return
            # hidden tab pages are skipped and rethemed when their tab opens
            if (dirty is not None and tabview is not None
                    and w.master is tabview and not w.winfo_ismapped()):
                dirty.add(w)
                return
        except Exception:
            return
        spec = spec_for(type(w))
        if isinstance(w, tk.Menu):
            # native tk.Menu (the option-menu dropdown list) is not in the CTk
            # theme - sync its colors from CTkOptionMenu or the open dropdown
            # keeps the startup theme's colors (e.g. white text in Porcelain)
            mspec = theme.get("CTkOptionMenu", {})
            def _pick(v, d):
                if isinstance(v, list) and len(v) == 2:
                    return v[idx]
                return v if v is not None else d
            try:
                w.configure(bg=_pick(mspec.get("fg_color"), app_bg),
                            fg=_pick(mspec.get("text_color"), "#FFFFFF"),
                            activebackground=_pick(mspec.get("button_color"), "#0E9F8A"),
                            activeforeground=_pick(mspec.get("text_color"), "#FFFFFF"))
            except Exception:
                pass
        if spec is None or type(w).__name__ in ("CTkCanvas", "Canvas", "Label"):
            # plain tk widgets (Canvas, Label, ...) are not in the CTk theme.
            try:
                if type(w).__name__ == "Label" and isinstance(w.master, ctk.CTkBaseClass):
                    # label embedded in a CTk widget (button / option menu
                    # text): its bg must track the owner's fg and its fg
                    # (text color) the owner's text_color - NOT the app bg,
                    # which painted a wrong-colored field over the text
                    owner = w.master
                    ofg = getattr(owner, "_fg_color", None)
                    if isinstance(ofg, list) and len(ofg) == 2:
                        ofg = ofg[idx]
                    otc = getattr(owner, "_text_color", None)
                    if isinstance(otc, list) and len(otc) == 2:
                        otc = otc[idx]
                    if ofg and str(w.cget("bg")) != str(ofg):
                        w.configure(bg=str(ofg))
                    if otc and str(w.cget("fg")) != str(otc):
                        w.configure(fg=str(otc))
                elif str(w.cget("bg")) != str(app_bg):
                    # standalone plain widget: keep bg in sync with app bg
                    w.configure(bg=app_bg)
            except Exception:
                pass
        if colors and spec and isinstance(spec, dict):
            kwargs = {}
            for key in _THEME_COLOR_KEYS:
                v = spec.get(key)
                if isinstance(v, list) and len(v) == 2 and all(isinstance(x, str) for x in v):
                    kwargs[key] = v[idx]
                elif isinstance(v, str):
                    kwargs[key] = v
            try:
                flat = w.tk.call(w._w, "configure")
                cur = {str(flat[i]): str(flat[i + 1]) for i in range(0, len(flat) - 1, 2)}
            except Exception:
                cur = None
            changed = {}
            for k, v in kwargs.items():
                # CTk keeps color options in python attributes (_fg_color),
                # plain tk widgets in Tcl options - read whichever exists
                attr = "_" + k
                if hasattr(w, attr):
                    got = str(getattr(w, attr))
                elif cur is not None and k in cur:
                    got = cur[k]
                else:
                    try:
                        got = str(w.cget(k))
                    except Exception:
                        # key not supported by this widget class (e.g.
                        # top_fg_color on CTkFrame) - nothing to compare
                        continue
                if got != str(v):
                    changed[k] = v
            if changed:
                try:
                    w.configure(**changed)
                except Exception:
                    # some theme keys (e.g. top_fg_color) are not supported by
                    # every widget class and would fail a batched configure
                    # atomically - retry one key at a time
                    for k, v in changed.items():
                        try:
                            w.configure(**{k: v})
                        except Exception:
                            pass
        for c in w.winfo_children():
            walk(c)
        # CTkTabview keeps its tab strip in _segmented_button, which is not in
        # the child list - retheme it explicitly
        sb = getattr(w, "_segmented_button", None)
        if isinstance(sb, tk.Widget):
            walk(sb)
        bd = getattr(w, "_buttons_dict", None)
        if isinstance(bd, dict) and bd:
            cur = getattr(w, "_current_value", None)
            for val, b in bd.items():
                try:
                    if val == cur:
                        w._select_button_by_value(val)
                    else:
                        w._unselect_button_by_value(val)
                except Exception:
                    pass
            # select/unselect only set fg/hover - the CTkButton spec applied
            # above painted over text_color (white), so restore it from the
            # segmented-button spec (dark text in Porcelain)
            seg_tc = theme.get("CTkSegmentedButton", {}).get("text_color")
            if isinstance(seg_tc, list) and len(seg_tc) == 2:
                seg_tc = seg_tc[idx]
            if seg_tc:
                for b in bd.values():
                    try:
                        if str(getattr(b, "_text_color", None)) != str(seg_tc):
                            b.configure(text_color=seg_tc)
                    except Exception:
                        pass

    try:
        walk(root)
    finally:
        tk.Misc.update_idletasks = real_uii
    root.update_idletasks()


def clear_stuck_hover(root):
    """A theme switch can leave CTk widgets with _hover=True even though the
    pointer is elsewhere; reset those so buttons don't stay highlighted."""
    try:
        px, py = root.winfo_pointerx(), root.winfo_pointery()
        under = root.winfo_containing(px, py)
    except Exception:
        return  # window already destroyed mid-teardown

    def walk(w):
        try:
            if not w.winfo_exists():
                return
        except Exception:
            return
        if getattr(w, "_hover", False) and w is not under:
            w._hover = False
            if getattr(w, "_hover_state", None) is not None:
                w._hover_state = False
            try:
                w._draw()
            except Exception:
                pass
        for c in w.winfo_children():
            walk(c)
        sb = getattr(w, "_segmented_button", None)
        if isinstance(sb, tk.Widget):
            walk(sb)

    walk(root)


def set_var(var, text):
    """Set a StringVar only when the text changed - avoids a label redraw per tick."""
    if var.get() != text:
        var.set(text)


def section_header(parent, text, columns=1):
    """Accent-colored section title with a hairline underneath, spanning columns."""
    row = parent.grid_size()[1]
    h = ctk.CTkLabel(parent, text=str(text).upper(), anchor="w",
                     font=ctk.CTkFont(size=11, weight="bold"),
                     text_color=accent_color())
    h.grid(row=row, column=0, columnspan=columns, sticky="ew", padx=14, pady=(10, 1))
    line = ctk.CTkFrame(parent, height=1, fg_color=hairline_color())
    line.grid(row=row + 1, column=0, columnspan=columns, sticky="ew", padx=14, pady=(0, 2))
    return row + 2

def set_dpi_awareness():
    """Per-monitor DPI awareness so the UI is crisp on high-DPI displays."""
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE_V2
    except Exception:
        try:
            import ctypes
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


set_dpi_awareness()
ctk.set_appearance_mode(THEMES[DEFAULT_THEME][1])
try:
    ctk.set_default_color_theme(resource_path(THEMES[DEFAULT_THEME][0]))
except Exception:
    ctk.set_default_color_theme("blue")  # fallback if theme files are missing

APP_TITLE = "PC Stats"
APP_VERSION = "2.1"
UPDATE_MS = 2000  # 2s tick keeps the app under ~3% CPU while staying responsive


def error_log_path():
    return os.path.join(app_data_dir(), "pcstats-error.log")


def handle_exception(exc_type, exc_value, exc_tb):
    """Last-resort handler: log to pcstats-error.log and show a dialog."""
    import datetime
    import traceback
    text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
    try:
        with open(error_log_path(), "a", encoding="utf-8") as f:
            f.write(f"[{datetime.datetime.now().isoformat(timespec='seconds')}]\n{text}\n")
    except Exception:
        pass
    if "invalid command name" in str(exc_value):
        return  # pending after-callback on a widget destroyed during the theme
                # rebuild - harmless teardown race, log only, no dialog
    try:
        messagebox.showerror("Unexpected error",
                             f"{exc_type.__name__}: {exc_value}\n\nLogged to pcstats-error.log")
    except Exception:
        pass


def install_error_handlers():
    sys.excepthook = handle_exception


_app_data_dir_cache = None


def app_data_dir():
    """Per-user app folder. Frozen exe: %LOCALAPPDATA%/Programs/PCStats (the
    per-user 'Programs' convention - real Program Files needs admin writes).
    Dev (script): the repo folder. Cached; created on first use."""
    global _app_data_dir_cache
    if _app_data_dir_cache is None:
        if getattr(sys, "frozen", False):
            base = os.path.join(os.environ.get("LOCALAPPDATA",
                                              os.environ.get("APPDATA", ".")),
                                "Programs", "PCStats")
        else:
            base = os.path.dirname(os.path.abspath(__file__))
        try:
            os.makedirs(base, exist_ok=True)
        except OSError:
            import tempfile
            base = os.path.join(tempfile.gettempdir(), "PCStats")
            os.makedirs(base, exist_ok=True)
        _app_data_dir_cache = base
    return _app_data_dir_cache


_config_path_cache = None


def config_path():
    """Per-user config file; next to the exe in dev, in %APPDATA% when frozen.
    Cached: callers run per-tick and must not hit the disk every call."""
    global _config_path_cache
    if _config_path_cache is None:
        _config_path_cache = os.path.join(app_data_dir(), "config.json")
    return _config_path_cache


def load_config():
    try:
        import json
        with open(config_path(), encoding="utf-8") as f:
            cfg = json.load(f)
        return cfg if isinstance(cfg, dict) else {}
    except Exception:
        return {}


def save_config(cfg):
    try:
        import json
        with open(config_path(), "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
    except Exception:
        pass

SMBIOS_MEMORY_TYPES = {
    20: "DDR", 21: "DDR2", 22: "DDR2 FB-DIMM", 24: "DDR3",
    26: "DDR4", 34: "DDR5",
}


# ---------------------------------------------------------------------------
# Defensive data access helpers
# ---------------------------------------------------------------------------

# Per-collector timing: set PCSTATS_TIMING=1 to log every hardware query and
# UI update in ms to pcstats-timing.log (next to the exe / script).
TIMING = os.environ.get("PCSTATS_TIMING") == "1"
_timing_lock = threading.Lock()

def log_timing(label, ms):
    if not TIMING:
        return
    try:
        path = os.path.join(app_data_dir(), "pcstats-timing.log")
        with _timing_lock:
            with open(path, "a", encoding="utf-8") as fh:
                flag = " SLOW" if ms > 15 else ""
                fh.write(f"{time.time():.3f} {label} {ms:.1f}ms{flag}" + chr(10))
    except Exception:
        pass

def timed(label, fn):
    """Run fn(), log how long it took, return its result."""
    t0 = time.perf_counter()
    try:
        return fn()
    finally:
        log_timing(label, (time.perf_counter() - t0) * 1000.0)


_wmi_local = threading.local()


def _wmi(namespace):
    """One WMI connection per thread - creating one per query is the slow part."""
    cache = getattr(_wmi_local, "cache", None)
    if cache is None:
        cache = _wmi_local.cache = {}
    if namespace not in cache:
        cache[namespace] = wmi.WMI(namespace=namespace)
    return cache[namespace]


def wmi_query(query, namespace=r"root\cimv2"):
    """Run a WQL query; return [] on any failure (WMI can be slow/broken).

    Some WMI providers silently return ZERO rows when a projected column
    does not exist (e.g. PredictedFailure on some virtual disk drivers),
    which would hide whole device classes - so on an empty projected result
    retry once with SELECT * and keep whatever it returns."""
    def _run(q):
        try:
            return _wmi(namespace).query(q)
        except Exception:
            try:  # connection may have gone stale - rebuild once and retry
                _wmi_local.cache.pop(namespace, None)
                return _wmi(namespace).query(q)
            except Exception:
                return []
    rows = _run(query)
    if not rows:
        m = re.match(r"(?i)\s*SELECT\s+(.+?)\s+FROM\s+(\w+)", query)
        if m and "*" not in m.group(1):
            rows = _run(f"SELECT * FROM {m.group(2)}")
    return rows


def wmi_first(query, namespace=r"root\cimv2"):
    rows = wmi_query(query, namespace)
    return rows[0] if rows else None


def prop(obj, name, default="-"):
    """Read a WMI property safely; normalize empty/None to default."""
    if obj is None:
        return default
    try:
        v = getattr(obj, name, default)
    except Exception:
        return default
    if v is None or (isinstance(v, str) and not v.strip()):
        return default
    return v


def gb(nbytes):
    try:
        return f"{int(nbytes) / (1024 ** 3):.2f} GB"
    except (TypeError, ValueError):
        return "-"


def mhz(m):
    try:
        return f"{int(m)} MHz" if m else "-"
    except (TypeError, ValueError):
        return "-"


def section(title, fn):
    """Collect one tab's rows; on failure return a single error row."""
    try:
        rows = fn()
        return rows if rows else [("Info", "No data available on this system.")]
    except Exception as e:
        return [("Error", f"{type(e).__name__}: {e}")]


# ---------------------------------------------------------------------------
# Static hardware info
# ---------------------------------------------------------------------------

def collect_cpu():
    cpus = wmi_query("SELECT SocketDesignation, Name, Manufacturer, Architecture, ProcessorId, NumberOfCores, NumberOfLogicalProcessors, MaxClockSpeed, L2CacheSize, L3CacheSize, DataWidth, AddressWidth, VirtualizationFirmwareEnabled FROM Win32_Processor")
    rows = []
    if len(cpus) > 1:
        rows.append(("Processors (sockets)", len(cpus)))
    cpu = cpus[0] if cpus else None
    arch = {0: "x86", 5: "ARM", 6: "Itanium", 9: "x64", 12: "ARM64"}.get(
        prop(cpu, "Architecture", None), prop(cpu, "Architecture"))
    rows += [
        sec("Processor"),
        ("Name", prop(cpu, "Name")),
        ("Manufacturer", prop(cpu, "Manufacturer")),
        ("Socket", prop(cpu, "SocketDesignation")),
        ("Architecture", arch),
        ("Processor ID", prop(cpu, "ProcessorId")),
        sec("Cores & threads"),
        ("Cores", prop(cpu, "NumberOfCores")),
        ("Logical processors", prop(cpu, "NumberOfLogicalProcessors")),
        sec("Clocks & cache"),
        ("Base clock", mhz(prop(cpu, "MaxClockSpeed", None))),
        ("L2 cache", f"{prop(cpu, 'L2CacheSize', 0)} KB" if prop(cpu, "L2CacheSize", 0) != "-" else "-"),
        ("L3 cache", f"{int(prop(cpu, 'L3CacheSize', 0)) // 1024} MB" if prop(cpu, "L3CacheSize", 0) not in ("-", 0) else "-"),
        sec("Capabilities"),
        ("Data width", f"{prop(cpu, 'DataWidth')}-bit"),
        ("Address width", f"{prop(cpu, 'AddressWidth')}-bit"),
        ("Virtualization", "Enabled" if prop(cpu, "VirtualizationFirmwareEnabled", False) else "Disabled/NA"),
    ]
    return rows


def collect_mainboard():
    board = wmi_first("SELECT Manufacturer, Product, Version, SerialNumber FROM Win32_BaseBoard")
    bios = wmi_first("SELECT Manufacturer, SMBIOSBIOSVersion, ReleaseDate, SerialNumber FROM Win32_BIOS")
    release = prop(bios, "ReleaseDate", "")
    return [
        sec("Board"),
        ("Manufacturer", prop(board, "Manufacturer")),
        ("Model", prop(board, "Product")),
        ("Version", prop(board, "Version")),
        ("Serial number", prop(board, "SerialNumber")),
        sec("BIOS"),
        ("Vendor", prop(bios, "Manufacturer")),
        ("Version", prop(bios, "SMBIOSBIOSVersion")),
        ("Serial number", prop(bios, "SerialNumber")),
        ("Release date", f"{release[:4]}-{release[4:6]}-{release[6:8]}" if len(release) >= 8 else release or "-"),
    ]


def collect_memory():
    cs = wmi_first("SELECT TotalPhysicalMemory FROM Win32_ComputerSystem")
    os_ = wmi_first("SELECT Caption, Version, OSArchitecture FROM Win32_OperatingSystem")
    sticks = wmi_query("SELECT BankLabel, DeviceLocator, Capacity, Speed, ConfiguredClockSpeed, Manufacturer, PartNumber, SerialNumber FROM Win32_PhysicalMemory")
    return [
        sec("Memory"),
        ("Total physical memory", gb(prop(cs, "TotalPhysicalMemory", 0))),
        ("Memory sticks", len(sticks)),
        sec("Operating system"),
        ("OS", prop(os_, "Caption")),
        ("Version", prop(os_, "Version")),
        ("Architecture", prop(os_, "OSArchitecture")),
    ]


def collect_spd():
    try:
        return _collect_spd()
    except Exception:
        return []


def _collect_spd():
    sticks = wmi_query("SELECT BankLabel, DeviceLocator, Capacity, Speed, ConfiguredClockSpeed, Manufacturer, PartNumber, SerialNumber FROM Win32_PhysicalMemory")
    # Win32_MemoryDevice carries the SMBIOS memory type (DDR4/DDR5...) on
    # newer Windows builds; keep it optional.
    mem_devices = wmi_query("SELECT MemoryType FROM Win32_MemoryDevice")
    result = []
    for i, m in enumerate(sticks):
        mtype = "-"
        if i < len(mem_devices):
            mtype = SMBIOS_MEMORY_TYPES.get(prop(mem_devices[i], "MemoryType", 0), "-")
        result.append([
            sec("Module"),
            ("Slot", prop(m, "BankLabel") or prop(m, "DeviceLocator")),
            ("Type", mtype),
            ("Capacity", gb(prop(m, "Capacity", 0))),
            ("Speed", mhz(prop(m, "Speed", None))),
            ("Configured speed", mhz(prop(m, "ConfiguredClockSpeed", None))),
            sec("Identification"),
            ("Manufacturer", prop(m, "Manufacturer")),
            ("Part number", prop(m, "PartNumber")),
            ("Serial number", prop(m, "SerialNumber")),
        ])
    return result


def collect_graphics():
    try:
        return _collect_graphics()
    except Exception:
        return []


def _collect_graphics():
    gpus = []
    for g in wmi_query("SELECT Name, VideoProcessor, AdapterRAM, DriverVersion, DriverDate, CurrentHorizontalResolution, CurrentVerticalResolution, CurrentRefreshRate, VideoModeDescription FROM Win32_VideoController"):
        if not prop(g, "Name", ""):
            continue
        gpus.append([
            sec("Adapter"),
            ("Name", prop(g, "Name")),
            ("Video processor", prop(g, "VideoProcessor")),
            ("Video memory", gb(prop(g, "AdapterRAM", 0))),
            ("Driver version", prop(g, "DriverVersion")),
            ("Driver date", (lambda d: f"{d[:4]}-{d[4:6]}-{d[6:8]}" if len(str(d)) >= 8 else (str(d) or "-"))(prop(g, "DriverDate", ""))),  # L26
            sec("Display"),
            ("Resolution", f"{prop(g, 'CurrentHorizontalResolution')} x {prop(g, 'CurrentVerticalResolution')}"),
            ("Refresh rate", f"{prop(g, 'CurrentRefreshRate')} Hz"),
            ("Video mode", prop(g, "VideoModeDescription")),
        ])
    return gpus


def collect_storage():
    """Physical drives + logical partitions. Returns (disk rows, partition rows)."""
    disks = []
    for d in wmi_query("SELECT Model, Caption, Name, DeviceID, InterfaceType, Size, Partitions, SerialNumber, Status, PredictedFailure FROM Win32_DiskDrive"):
        # some NVMe/RAID/virtual drives report a blank Model - don't drop them
        name = (prop(d, "Model", "") or prop(d, "Caption", "")
                or prop(d, "Name", "") or prop(d, "DeviceID", "") or "")
        if not name:
            continue
        disks.append([
            sec("Device"),
            ("Model", name),
            ("Interface", prop(d, "InterfaceType")),
            ("Size", gb(prop(d, "Size", 0))),
            ("Partitions", prop(d, "Partitions", "-")),
            ("Serial", prop(d, "SerialNumber")),
            sec("Health"),
            ("Status", prop(d, "Status", "-")),
            ("Predicted failure", "YES - back up data!" if prop(d, "PredictedFailure", False) else "no"),
        ])
    parts = []
    for ld in wmi_query("SELECT DriveType, DeviceID, FileSystem, Size, FreeSpace FROM Win32_LogicalDisk"):
        if prop(ld, "DriveType", 0) != 3:  # fixed local disks only
            continue
        parts.append([
            sec("Volume"),
            ("Drive", prop(ld, "DeviceID", "-")),
            ("File system", prop(ld, "FileSystem", "-")),
            ("Total", gb(prop(ld, "Size", 0))),
            ("Free", gb(prop(ld, "FreeSpace", 0))),
            ("Used", f"{100 - (int(prop(ld, 'FreeSpace', 0) or 0) * 100 // max(1, int(prop(ld, 'Size', 0) or 1)))} %"),
        ])
    return disks, parts


def collect_network():
    """One row-list per active network adapter, with live rates added later."""
    speeds = {}
    status = {}
    for a in wmi_query("SELECT Index, Speed, MACAddress, NetConnectionStatus FROM Win32_NetworkAdapter"):
        idx = prop(a, "Index", None)
        try:
            spd = float(prop(a, "Speed", 0))
        except (TypeError, ValueError):
            spd = 0
        if idx is not None and spd > 0:
            speeds[idx] = spd
        mac = prop(a, "MACAddress", None)  # L25: up/down per MAC, same query
        st = prop(a, "NetConnectionStatus", None)
        if mac and st is not None:
            status[str(mac).upper()] = {0: "Disconnected", 1: "Connecting",
                                        2: "Connected", 3: "Disconnecting",
                                        7: "Media disconnected"}.get(st, str(st))
    adapters = []
    for c in wmi_query("SELECT Index, Description, MACAddress, IPEnabled, IPAddress, "
                       "DefaultIPGateway, DNSServerSearchOrder, DHCPEnabled FROM Win32_NetworkAdapterConfiguration"):
        if not prop(c, "IPEnabled", False):
            continue
        desc = prop(c, "Description", "?")
        ips = prop(c, "IPAddress", [])
        if isinstance(ips, str):
            ips = [ips]
        gw = prop(c, "DefaultIPGateway", [])
        if isinstance(gw, str):
            gw = [gw]
        dns = prop(c, "DNSServerSearchOrder", [])
        if isinstance(dns, str):
            dns = [dns]
        try:
            spd = float(speeds.get(prop(c, "Index", None), 0))
        except (TypeError, ValueError):
            spd = 0
        adapters.append([
            sec("Adapter"),
            ("Name", desc),
            ("MAC address", prop(c, "MACAddress")),
            ("Status", status.get(str(prop(c, "MACAddress", "")).upper(), "-")),  # L25
            ("Link speed", f"{spd / 1_000_000:.0f} Mbit/s" if isinstance(spd, (int, float)) and spd else "-"),
            ("DHCP", "yes" if prop(c, "DHCPEnabled", False) else "no"),
            sec("IP configuration"),
            ("IPv4", ", ".join(ips) if ips else "-"),
            ("Gateway", ", ".join(gw) if gw else "-"),
            ("DNS", ", ".join(dns) if dns else "-"),
        ])
    return adapters


def collect_system():
    os_ = wmi_first("SELECT LastBootUpTime, InstallDate, Caption, Version, BuildNumber, "
                    "OSArchitecture, TotalVisibleMemorySize FROM Win32_OperatingSystem")
    cs = wmi_first("SELECT Name, Domain, UserName FROM Win32_ComputerSystem")
    boot = prop(os_, "LastBootUpTime", "")
    install = prop(os_, "InstallDate", "")
    pf = wmi_first("SELECT CurrentUsage, AllocatedBaseSize FROM Win32_PageFileUsage")

    def fmt_wmi_date(s):
        return f"{s[:4]}-{s[4:6]}-{s[6:8]} {s[8:10]}:{s[10:12]}" if len(s) >= 12 else (s or "-")

    return [
        sec("Operating system"),
        ("OS", prop(os_, "Caption")),
        ("Version / build", f"{prop(os_, 'Version')} ({prop(os_, 'BuildNumber')})"),
        ("Architecture", prop(os_, "OSArchitecture")),
        ("Installed", fmt_wmi_date(install)),
        ("Last boot", fmt_wmi_date(boot)),
        sec("Computer"),
        ("Computer name", prop(cs, "Name")),
        ("Domain / workgroup", prop(cs, "Domain")),
        ("Logged-on user", prop(cs, "UserName")),
        sec("Memory"),
        ("Total visible memory", gb(int(prop(os_, "TotalVisibleMemorySize", 0)) * 1024) if prop(os_, "TotalVisibleMemorySize", 0) not in ("-", 0) else "-"),
        ("Page file", f"{prop(pf, 'CurrentUsage', '-')} MB used of {prop(pf, 'AllocatedBaseSize', '-')} MB" if pf else "-"),
    ]


def _run_isolated(fn):
    """Run a WMI collector in a worker thread with its own COM apartment."""
    import pythoncom
    pythoncom.CoInitialize()
    try:
        return fn()
    finally:
        pythoncom.CoUninitialize()


def collect_static():
    """Collect all sections in parallel - WMI queries are slow (~300ms+ each),
    so running them concurrently cuts startup from ~3s to ~1s."""
    import concurrent.futures
    jobs = {
        "cpu": lambda: section("CPU", collect_cpu),
        "mainboard": lambda: section("Mainboard", collect_mainboard),
        "memory": lambda: section("Memory", collect_memory),
        "spd": collect_spd,
        "graphics": collect_graphics,
        "storage": lambda: collect_storage(),
        "network": lambda: collect_network(),
        "system": lambda: section("System", collect_system),
        "temps": lambda: read_temperatures(),
    }
    out = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        futures = {key: ex.submit(_run_isolated, lambda fn=fn, key=key: timed("collect." + key, fn))
                   for key, fn in jobs.items()}
        for key, fut in futures.items():
            try:
                out[key] = fut.result()
            except Exception:
                if key == "storage":
                    out[key] = ([], [])
                elif key in ("spd", "graphics", "network", "temps"):
                    out[key] = []
                else:
                    out[key] = [("Error", "unavailable")]
    disks, parts = out.pop("storage", ([], []))
    out["temps"] = out.get("temps") or []
    return {
        "cpu": out["cpu"],
        "mainboard": out["mainboard"],
        "memory": out["memory"],
        "spd": out["spd"],
        "graphics": out["graphics"],
        "storage_disks": disks,
        "storage_parts": parts,
        "network": out["network"],
        "system": out["system"],
        "temps": out["temps"],
    }


# ---------------------------------------------------------------------------
# Live sensors
# ---------------------------------------------------------------------------

def read_temperatures():
    """Best-effort temperature reading in Celsius.

    Tries the ACPI thermal zone first (works on most laptops), then psutil
    (available on some platforms / older psutil builds). Returns [] if the
    machine exposes no sensor.
    """
    temps = []
    try:
        for tz in wmi_query("SELECT CurrentTemperature FROM MSAcpi_ThermalZoneTemperature", r"root\wmi"):
            raw = prop(tz, "CurrentTemperature", None)
            if isinstance(raw, (int, float)) and raw > 2000:  # deci-Kelvin
                temps.append(round(raw / 10.0 - 273.15, 1))
    except Exception:
        pass
    if not temps and hasattr(psutil, "sensors_temperatures"):
        try:
            for entries in psutil.sensors_temperatures().values():
                for e in entries:
                    if e.current:
                        temps.append(round(float(e.current), 1))
        except Exception:
            pass
    return temps


_nvml_session = None  # cached nvml.dll handle (False = unavailable)
_nvml_lock = threading.Lock()


def _nvml():
    """Load nvml.dll and nvmlInit once per process; return the lib or None.
    Per-call init/shutdown cost ~100ms+ on some drivers, so share it."""
    global _nvml_session
    with _nvml_lock:
        if _nvml_session is None:
            try:
                import ctypes
                nvml = ctypes.windll.LoadLibrary("nvml.dll")
                nvml.nvmlInit_v2.restype = ctypes.c_int
                if nvml.nvmlInit_v2() != 0:
                    _nvml_session = False
                else:
                    _nvml_session = nvml
            except Exception:
                _nvml_session = False
        return _nvml_session or None


def read_gpu_utilization():
    """Average GPU engine utilization % via NVML (NVIDIA only), else None.
    Pure ctypes so no extra dependency; every step is guarded - a machine
    without nvml.dll simply reports '-'."""
    nvml = _nvml()
    if nvml is None:
        return None
    try:
        import ctypes
        nvml.nvmlDeviceGetCount_v2.argtypes = [ctypes.POINTER(ctypes.c_uint)]
        nvml.nvmlDeviceGetCount_v2.restype = ctypes.c_int
        count = ctypes.c_uint(0)
        if nvml.nvmlDeviceGetCount_v2(ctypes.byref(count)) != 0 or not count.value:
            return None
        nvml.nvmlDeviceGetHandleByIndex_v2.argtypes = [
            ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)]
        nvml.nvmlDeviceGetHandleByIndex_v2.restype = ctypes.c_int
        nvml.nvmlDeviceGetUtilizationRates.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint)]
        nvml.nvmlDeviceGetUtilizationRates.restype = ctypes.c_int
        utils = []
        for i in range(min(count.value, 8)):
            h = ctypes.c_void_p()
            if nvml.nvmlDeviceGetHandleByIndex_v2(i, ctypes.byref(h)) != 0:
                continue
            u = ctypes.c_uint(0)
            g = ctypes.c_uint(0)
            if nvml.nvmlDeviceGetUtilizationRates(h, ctypes.byref(u), ctypes.byref(g)) == 0:
                utils.append(u.value)
        return round(sum(utils) / len(utils), 1) if utils else None
    except Exception:
        return None


def read_gpu_memory():
    """R28: GPU memory used in MB via NVML (NVIDIA only), else None."""
    nvml = _nvml()
    if nvml is None:
        return None
    try:
        import ctypes
        nvml.nvmlDeviceGetCount_v2.argtypes = [ctypes.POINTER(ctypes.c_uint)]
        nvml.nvmlDeviceGetCount_v2.restype = ctypes.c_int
        count = ctypes.c_uint(0)
        if nvml.nvmlDeviceGetCount_v2(ctypes.byref(count)) != 0 or not count.value:
            return None
        nvml.nvmlDeviceGetHandleByIndex_v2.argtypes = [
            ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)]
        nvml.nvmlDeviceGetHandleByIndex_v2.restype = ctypes.c_int
        used = 0
        class _MemInfo(ctypes.Structure):
            _fields_ = [("total", ctypes.c_ulonglong), ("free", ctypes.c_ulonglong),
                        ("used", ctypes.c_ulonglong)]
        nvml.nvmlDeviceGetMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.POINTER(_MemInfo)]
        nvml.nvmlDeviceGetMemoryInfo.restype = ctypes.c_int
        for i in range(min(count.value, 8)):
            h = ctypes.c_void_p()
            if nvml.nvmlDeviceGetHandleByIndex_v2(i, ctypes.byref(h)) != 0:
                continue
            mi = _MemInfo()
            if nvml.nvmlDeviceGetMemoryInfo(h, ctypes.byref(mi)) == 0:
                used += mi.used
        return round(used / (1024 ** 2), 0) if used else None
    except Exception:
        return None


def read_fans():
    r"""Fan speeds in RPM via the WMI ACPI Fan class (root\wmi); [] if the
    machine exposes none (most desktops without the ACPI fan provider)."""
    fans = []
    try:
        for f in wmi_query("SELECT DesiredSpeed FROM Fan", r"root\wmi"):
            v = prop(f, "DesiredSpeed", None)
            if isinstance(v, (int, float)) and v > 0:
                fans.append(int(v))
    except Exception:
        pass
    return fans


def read_voltages():
    r"""Voltage rails via the WMI ACPI Voltage class (root\wmi), best-effort."""
    out = []
    try:
        for row in wmi_query("SELECT CurrentVoltage, Voltage, Reading FROM Voltage", r"root\wmi"):
            for key in ("CurrentVoltage", "Voltage", "Reading"):
                v = prop(row, key, None)
                if isinstance(v, (int, float)) and v > 0:
                    out.append(f"{v / 1000.0:.2f} V" if v > 100 else f"{v:.2f} V")
                    break
    except Exception:
        pass
    return out


def _adapter_status_map():
    """L25: map MAC -> NetConnectionStatus text ('Connected'/'Disconnected')."""
    out = {}
    try:
        for a in wmi_query("SELECT MACAddress, NetConnectionStatus FROM Win32_NetworkAdapter"):
            mac = prop(a, "MACAddress", None)
            st = prop(a, "NetConnectionStatus", None)
            if mac and st is not None:
                out[str(mac).upper()] = {0: "Disconnected", 1: "Connecting",
                                         2: "Connected", 3: "Disconnecting",
                                         7: "Media disconnected"}.get(st, str(st))
    except Exception:
        pass
    return out


def read_battery():
    """Battery state via WMI; returns a status string, 'no battery' on desktops."""
    b = wmi_first("SELECT EstimatedChargeRemaining, BatteryStatus FROM Win32_Battery")
    if b is None:
        return "no battery"
    pct = prop(b, "EstimatedChargeRemaining", None)
    status = prop(b, "BatteryStatus", None)
    charging = status in (6, 7, 8, 9) if isinstance(status, int) else False
    state = "charging" if charging else "on battery"
    return f"{state}, {pct}%" if isinstance(pct, (int, float)) else state


def format_uptime(seconds):
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    d, h = divmod(h, 24)
    return f"{d}d {h}h {m}m" if d else f"{h}h {m}m {s}s"


# ---------------------------------------------------------------------------
# UI
# ---------------------------------------------------------------------------

def clear_sheet(sheet):
    """Destroy only the content widgets of a scroll sheet. winfo_children() on a
    CTkScrollableFrame also lists its canvas/scrollbar - destroying those
    breaks the widget, so always clear via the inner content frame."""
    cf = content_frame(sheet) if isinstance(sheet, ctk.CTkScrollableFrame) else sheet
    for w in cf.winfo_children():
        w.destroy()
    return sheet


def content_frame(scroll):
    """The real content frame of a CTkScrollableFrame (canvas window item in
    customtkinter 6; _parent_frame is only the shell)."""
    cv = getattr(scroll, "_parent_canvas", None)
    if cv is not None:
        kids = cv.winfo_children()
        if kids:
            return kids[0]
    return getattr(scroll, "_parent_frame", scroll)


def inner_grid_weight(scroll, index, axis="column"):
    """CTkScrollableFrame forwards grid()/pack() but NOT grid_*configure to its
    content frame - set weights there directly so content stretches."""
    inner = content_frame(scroll)
    try:
        if not inner.winfo_exists():
            return
        if axis == "column":
            inner.grid_columnconfigure(index, weight=1)
        else:
            inner.grid_rowconfigure(index, weight=1)
    except Exception:
        pass


def slick_scrollbar(scroll):
    """Make a CTkScrollableFrame's scrollbar thin and auto-hide it when the
    content fits (customtkinter otherwise leaves a fat always-visible bar)."""
    sb = getattr(scroll, "_scrollbar", None)
    canvas = getattr(scroll, "_parent_canvas", None)
    if sb is None or canvas is None:
        return
    try:
        sb.configure(width=8, corner_radius=4)
        sb.grid(sticky="ns")
    except Exception:
        pass

    _pending = {"flag": False}

    def _check(_e=None):
        # debounce: Configure storms would otherwise run bbox("all") dozens of
        # times per resize; once per idle cycle is enough
        if _pending["flag"]:
            return
        _pending["flag"] = True
        try:
            scroll.after_idle(_run_check)
        except Exception:
            _pending["flag"] = False

    def _run_check():
        _pending["flag"] = False
        try:
            sr = canvas.bbox("all")
            fits = sr is None or sr[3] <= canvas.winfo_height() + 2
            if fits:
                if sb.winfo_ismapped():
                    sb.grid_remove()
            elif not sb.winfo_ismapped():
                sb.grid(sticky="ns")
        except Exception:
            pass

    # add="+": a plain bind() would replace customtkinter's own <Configure>
    # handlers (canvas width-fit, scrollregion update) and break stretching
    canvas.bind("<Configure>", _check, add="+")
    scroll.bind("<Configure>", _check, add="+")
    inner = content_frame(scroll)
    try:
        if inner.winfo_exists():
            inner.bind("<Configure>", _check, add="+")
    except Exception:
        pass
    scroll.after(200, _check)
    scroll.after(800, _check)


def _click_target(w):
    """A widget that actually accepts .bind for mouse clicks on a CTk widget:
    _text_label is created lazily (None at build time), _canvas always exists."""
    return getattr(w, "_canvas", None) or getattr(w, "_text_label", None) or w


class StatTab(ctk.CTkFrame):
    def _copy_value(self, v):
        """L22: copy a stat value to the clipboard, flash the status bar."""
        try:
            top = self.winfo_toplevel()
            top.clipboard_clear()
            top.clipboard_append(v)
            if hasattr(top, "status_var"):
                top.status_var.set(f"copied: {v[:60]}")
        except Exception:
            pass

    """A panel rendering rows of (label, value) pairs in columns.

    Rows are compact and top-aligned; the panel stretches to fill the tab.
    Columns collapse from 2 to 1 when the tab gets narrow (< 820 px).
    """

    def __init__(self, master, rows, columns=2, title=None):
        super().__init__(master, fg_color="transparent")
        self._rows = rows
        self._title = title
        self._max_columns = columns
        self._built_columns = None
        # plain card - scrolling is handled by the tab's single outer scroll
        # sheet, so no card ever gets its own mini scrollbar ("elevator")
        self.scroll = None
        self.content = ctk.CTkFrame(self, fg_color="transparent")
        self.content.pack(fill="both", expand=True)
        self.bind("<Configure>", self._on_resize)
        self._build(min(columns, 2))

    def _on_resize(self, e):
        cols = 1 if e.width < 820 else min(self._max_columns, 2)
        if cols != self._built_columns:
            self._build(cols)

    def _collapsible_header(self, card, title, columns, body_widgets):
        """R22: clickable section header that folds/unfolds its rows."""
        hdr = ctk.CTkFrame(card, fg_color="transparent")
        hdr.grid(row=0, column=0, columnspan=columns, sticky="ew", padx=14, pady=(10, 1))
        lbl = ctk.CTkLabel(hdr, text="\u25be " + str(title).upper(), anchor="w",
                           font=ctk.CTkFont(size=11, weight="bold"),
                           text_color=accent_color(), cursor="hand2")
        lbl.pack(side="left")
        line = ctk.CTkFrame(card, height=1, fg_color=hairline_color())
        line.grid(row=1, column=0, columnspan=columns, sticky="ew", padx=14, pady=(0, 2))
        state = {"hidden": False, "title": str(title).upper()}
        def _toggle(e=None, l=lbl, s=state, ws=body_widgets):
            s["hidden"] = not s["hidden"]
            l.configure(text=("\u25b8 " if s["hidden"] else "\u25be ") + s["title"])
            for w in ws:
                if s["hidden"]:
                    w.grid_remove()
                else:
                    w.grid()
        for tgt in (_click_target(hdr), _click_target(lbl)):
            try:
                tgt.bind("<Button-1>", _toggle, add="+")
            except Exception:
                pass
        return 2

    def _build(self, columns):
        for w in self.content.winfo_children():
            w.destroy()
        self.content.grid_columnconfigure(0, weight=1)
        # group rows into sections: ("##", title) starts a new group
        groups = []
        title, rows = None, []
        for label, value in self._rows:
            if label == SEC:
                groups.append((title, rows))
                title, rows = value, []
            else:
                rows.append((label, value))
        groups.append((title, rows))

        r = 0
        if self._title:
            h = ctk.CTkLabel(self.content, text=self._title, anchor="w",
                            font=ctk.CTkFont(size=13, weight="bold"),
                            text_color=accent_color())
            h.grid(row=r, column=0, sticky="ew", padx=14, pady=(10, 2))
            line = ctk.CTkFrame(self.content, height=1, fg_color=hairline_color())
            line.grid(row=r + 1, column=0, sticky="ew", padx=14, pady=(0, 4))
            r += 2
        for gtitle, grows in groups:
            if not grows and gtitle is None:
                continue
            # each section is a bordered card - clear visual contour
            card = ctk.CTkFrame(self.content, corner_radius=10, border_width=1)
            card.grid(row=r, column=0, sticky="ew", padx=6, pady=6)
            for i in range(columns * 2):
                card.grid_columnconfigure(i, weight=1 if i % 2 else 0)
            cr = 0
            body_widgets = []
            if gtitle:
                cr = self._collapsible_header(card, gtitle, columns, body_widgets)
            col = 0
            vals = []
            for label, value in grows:
                lw = ctk.CTkLabel(card, text=str(label), anchor="w",
                                  font=ctk.CTkFont(size=12),
                                  text_color=muted_text_color())
                lw.grid(row=cr, column=col * 2, sticky="w", padx=(16, 8), pady=2)
                val = ctk.CTkLabel(card, text=str(value), anchor="w",
                                   font=ctk.CTkFont(size=12), wraplength=300,
                                   cursor="hand2")  # dbl-click copies
                val.grid(row=cr, column=col * 2 + 1, sticky="ew",
                         padx=(0, 16), pady=2)
                body_widgets.extend((lw, val))
                # L22: double-click copies the value
                lbl = _click_target(val)
                try:
                    lbl.bind("<Double-Button-1>",
                             lambda e, v=str(value): self._copy_value(v), add="+")
                except Exception:
                    pass
                vals.append(val)
                col += 1
                if col >= columns:
                    col = 0
                    cr += 1
            if col:
                cr += 1
            # wrap values to the actual card width so nothing clips at any size
            # (guarded: only configure when the width actually changed, else
            # the <Configure> -> configure -> <Configure> cycle never settles)
            def _wrap(e, vs=vals, f=card, cols=columns):
                w = max(100, (f.winfo_width() - 40) // max(1, cols) - 150)
                for v in vs:
                    if getattr(v, "_wrap_w", -1) != w:
                        v._wrap_w = w
                        v.configure(wraplength=w)
            card.bind("<Configure>", _wrap)
            r += 1
        self._built_columns = columns


class SensorsTab(ctk.CTkFrame):
    """Live-updating dashboard: CPU, memory, disk, network, temperatures."""

    def __init__(self, master):
        super().__init__(master, fg_color="transparent")
        self.grid_columnconfigure(0, weight=1)
        self.grid_columnconfigure(1, weight=1)

        self.cpu_total_var = tk.StringVar(value="-")
        self.cpu_freq_var = tk.StringVar(value="-")
        self.ram_var = tk.StringVar(value="-")
        self.temp_var = tk.StringVar(value="-")
        self.net_var = tk.StringVar(value="-")
        self.disk_var = tk.StringVar(value="-")
        self.disk_io_var = tk.StringVar(value="-")
        self.battery_var = tk.StringVar(value="-")
        self.uptime_var = tk.StringVar(value="-")
        self.cpu_stats_var = tk.StringVar(value="-")
        self.core_freq_var = tk.StringVar(value="-")
        self.gpu_var = tk.StringVar(value="-")
        self.fans_var = tk.StringVar(value="-")
        self.voltages_var = tk.StringVar(value="-")
        self.pagefile_var = tk.StringVar(value="-")
        self.procs_var = tk.StringVar(value="-")
        self._cpu_sum = 0.0
        self._cpu_n = 0
        self._cpu_min = 100.0
        self._cpu_max = 0.0

        self._build_summary()
        self._build_cores()
        self._build_graph()

        self.cpu_hist = deque(maxlen=60)
        self.ram_hist = deque(maxlen=60)
        self.gpu_hist = deque(maxlen=60)  # L11
        self.net_up_hist = deque(maxlen=60)   # R32
        self.net_down_hist = deque(maxlen=60)  # R32
        self._net_scale = 1024.0
        self.disk_rd_hist = deque(maxlen=60)   # P5
        self.disk_wr_hist = deque(maxlen=60)   # P5
        self._disk_scale = 1024.0
        self._temps = []
        self._freqs = None
        self._swap = None
        self._procs = None
        self._gpu_util = None
        self._gpu_mem = None  # R28
        self._fans = []
        self._voltages = []
        self._disk_txt = "-"
        self._battery = "-"
        self._prev_net = psutil.net_io_counters()
        self._prev_disk = psutil.disk_io_counters()
        self._prev_nic = psutil.net_io_counters(pernic=True)
        psutil.cpu_percent(percpu=True)  # prime per-core counters
        self._snapshot = None
        self._poll_ms = UPDATE_MS
        self._stop_worker = threading.Event()
        threading.Thread(target=self._snapshot_loop, daemon=True).start()

    def _panel(self, col, row):
        f = ctk.CTkFrame(self, corner_radius=8)
        f.grid(row=row, column=col, sticky="nsew", padx=6, pady=6)
        return f

    def _build_summary(self):
        p = self._panel(0, 0)
        p.grid_columnconfigure(1, weight=1)
        rows = [
            ("CPU load", self.cpu_total_var),
            ("CPU min/avg/max", self.cpu_stats_var),
            ("CPU frequency", self.cpu_freq_var),
            ("Memory usage", self.ram_var),
            ("Temperature", self.temp_var),
            ("Network", self.net_var),
            ("Disks", self.disk_var),
            ("Disk I/O", self.disk_io_var),
            ("Battery", self.battery_var),
            ("Uptime", self.uptime_var),
            ("Per-core frequency", self.core_freq_var),
            ("GPU load", self.gpu_var),
            ("Fans", self.fans_var),
            ("Voltages", self.voltages_var),
            ("Page file", self.pagefile_var),
            ("Processes", self.procs_var),
        ]
        section_header(p, "Overview")
        for i, (label, var) in enumerate(rows, 1):
            ctk.CTkLabel(p, text=label, anchor="w",
                         font=ctk.CTkFont(size=12),
                         text_color=muted_text_color()).grid(
                row=i, column=0, sticky="w", padx=12, pady=3)
            vw = ctk.CTkLabel(p, textvariable=var, anchor="e",
                             font=ctk.CTkFont(size=12, weight="bold"),
                             cursor="hand2")  # dbl-click copies
            vw.grid(row=i, column=1, sticky="ew", padx=12, pady=3)
            if label == "Temperature":
                self.temp_widget = vw  # P2: hot-temp coloring
                _tw = _click_target(vw)
                try:  # P6: hover shows every sensor reading
                    _tw.bind("<Enter>", self._temp_tip_show, add="+")
                    _tw.bind("<Leave>", self._temp_tip_hide, add="+")
                except Exception:
                    pass
            _vl = _click_target(vw)  # R7: dbl-click copies
            try:
                _vl.bind("<Double-Button-1>", lambda e, v=var: self._copy_sensor(v), add="+")
            except Exception:
                pass

    def _build_cores(self):
        p = self._panel(1, 0)
        n = psutil.cpu_count(logical=True) or 0
        section_header(p, f"Per-core load ({n} logical cores)")  # P4
        self.core_bars = []
        self.core_vars = []
        p.grid_columnconfigure(0, weight=1)
        for i in range(n):
            var = tk.StringVar(value="-")
            bar = ctk.CTkProgressBar(p, height=12)
            bar.set(0)
            lbl = ctk.CTkLabel(p, textvariable=var, anchor="w",
                               font=ctk.CTkFont(size=11))
            bar.grid(row=i + 2, column=0, sticky="ew", padx=12, pady=2)
            lbl.grid(row=i + 2, column=1, sticky="w", padx=8)
            self.core_bars.append(bar)
            self.core_vars.append(var)
        n = max(n, 1)
        self.core_freq_canvas = tk.Canvas(p, height=54, highlightthickness=0,
                                          bg=THEMES[DEFAULT_THEME][2])
        self.core_freq_canvas.grid(row=n + 2, column=0, columnspan=2,
                                   sticky="ew", padx=12, pady=(6, 8))

    def _temp_tip_show(self, e=None):
        """P6: hover tooltip with all temperature readings."""
        try:
            temps = getattr(self, "_temp_list", [])
            if not temps:
                return
            self._temp_tip_hide()
            w = getattr(self, "temp_widget", None)
            if w is None:
                return
            txt = "sensors: " + ", ".join(f"{t:.1f}" for t in temps) + f"  (max {max(temps):.1f} C)"
            x = w.winfo_rootx() + 20
            y = w.winfo_rooty() + w.winfo_height() + 4
            tw = tk.Toplevel(w)
            tw.wm_overrideredirect(True)
            tw.wm_geometry(f"+{x}+{y}")
            tk.Label(tw, text=txt, background="#333333", foreground="#FFFFFF",
                     relief="solid", borderwidth=1,
                     font=("TkDefaultFont", 9)).pack(ipadx=6, ipady=3)
            self._temp_tip = tw
        except Exception:
            pass

    def _temp_tip_hide(self, e=None):
        try:
            if getattr(self, "_temp_tip", None):
                self._temp_tip.destroy()
        except Exception:
            pass
        self._temp_tip = None

    def _copy_sensor(self, var):
        """R7: copy a sensor value to the clipboard."""
        try:
            top = self.winfo_toplevel()
            top.clipboard_clear()
            top.clipboard_append(str(var.get()))
            if hasattr(top, "status_var"):
                top.status_var.set(f"copied: {str(var.get())[:60]}")
        except Exception:
            pass

    def _draw_core_freqs(self, freqs):
        c = self.core_freq_canvas
        try:
            sig = tuple(round(f.current) for f in freqs)
            if sig == getattr(self, "_freq_sig", None):
                return
            self._freq_sig = sig
            c.delete("all")
            w = max(c.winfo_width(), 100)
            h = max(c.winfo_height(), 30)
            n = len(freqs)
            if not n:
                return
            top = max(f.current for f in freqs) or 1
            bw = w / n
            for i, f in enumerate(freqs):
                frac = max(0.05, min(1.0, f.current / top))
                c.create_rectangle(i * bw + 1, h - 4 - (h - 10) * frac,
                                   (i + 1) * bw - 1, h - 4,
                                   fill=_GRAPH_STYLE["cpu"], outline="")
        except Exception:
            pass

    def _build_graph(self):
        p = self._panel(0, 1)
        p.grid(row=1, column=0, columnspan=2, sticky="nsew")
        self.grid_rowconfigure(1, weight=1)
        ctk.CTkLabel(p, text="History (last 60 s)   "
                            "— CPU   — Memory   — GPU   — net up/down   — disk rd/wr   (right-click clears)", anchor="w",
                     font=ctk.CTkFont(size=11, weight="bold"),
                     text_color=accent_color()).pack(
            anchor="w", padx=12, pady=(8, 0))
        self.graph_canvas = tk.Canvas(p, height=150,
                                      bg=THEMES[DEFAULT_THEME][2],
                                      highlightthickness=0)
        self.graph_canvas.pack(fill="both", expand=True, padx=12, pady=8)
        # R13: right-click clears the history
        self.graph_canvas.bind("<Button-3>", self._clear_history)
        # R24: "show_graph": false in config.json hides the history panel
        if not load_config().get("show_graph", True):
            p.grid_remove()

    def _clear_history(self, e=None):
        """R13: reset the 60s history graph."""
        self.cpu_hist.clear()
        self.ram_hist.clear()
        self.gpu_hist.clear()
        self.net_up_hist.clear()    # R32
        self.net_down_hist.clear()  # R32
        self.disk_rd_hist.clear()   # P5
        self.disk_wr_hist.clear()   # P5
        self._draw_graph()

    def _draw_graph(self):
        c = self.graph_canvas
        sig = tuple((len(h), h[-1] if h else None) for h in
                    (self.cpu_hist, self.ram_hist, self.gpu_hist, self.net_up_hist,
                     self.net_down_hist, self.disk_rd_hist, self.disk_wr_hist))
        if sig == getattr(self, "_graph_sig", None):
            return  # nothing new since last draw
        self._graph_sig = sig
        c.delete("all")
        w = max(c.winfo_width(), 200)
        h = max(c.winfo_height(), 60)
        pad_l, pad_b, pad_t = 8, 14, 24  # pad_t leaves room for the legend line
        pw, ph = w - pad_l - 4, h - pad_b - pad_t

        def points(hist, color):
            if len(hist) < 2:
                return
            n = len(hist)
            coords = []
            for i, v in enumerate(hist):
                x = pad_l + pw * i / 59.0
                y = pad_t + ph * (1 - max(0.0, min(100.0, v)) / 100.0)
                coords.extend((x, y))
            c.create_line(*coords, fill=color, width=2)

        for frac in (0.25, 0.5, 0.75):
            y = pad_t + ph * frac
            c.create_line(pad_l, y, pad_l + pw, y, fill=_GRAPH_STYLE["grid"])
            c.create_text(pad_l + pw + 2, y, text=f"{100 - int(frac * 100)}%",
                          fill=_GRAPH_STYLE["text"], anchor="w",
                          font=("TkDefaultFont", 8))
        points(self.cpu_hist, _GRAPH_STYLE["cpu"])
        points(self.ram_hist, _GRAPH_STYLE["ram"])
        # R32: network up (cyan) / down (magenta), scaled to the session max
        points(self.net_up_hist, "#4CC9F0")
        points(self.net_down_hist, "#F72585")
        # P5: disk read (green) / write (orange)
        points(self.disk_rd_hist, "#34D399")
        points(self.disk_wr_hist, "#FB923C")
        # L11: GPU line, only when the machine exposes a GPU sensor
        if any(v is not None for v in self.gpu_hist):
            gh = [v if v is not None else 0.0 for v in self.gpu_hist]
            if len(gh) >= 2:
                points(gh, _GRAPH_STYLE.get("gpu", "#FFD166"))
        # L24: current values in the legend
        c.create_text(pad_l + 4, 4, anchor="nw", fill=_GRAPH_STYLE["cpu"],
                      text=f"CPU {self.cpu_hist[-1]:.0f}%" if self.cpu_hist else "")
        c.create_text(pad_l + 70, 4, anchor="nw", fill=_GRAPH_STYLE["ram"],
                      text=f"RAM {self.ram_hist[-1]:.0f}%" if self.ram_hist else "")
        if any(v is not None for v in self.gpu_hist):  # P1: GPU legend value
            gv = self.gpu_hist[-1]
            c.create_text(pad_l + 140, 4, anchor="nw",
                          fill=_GRAPH_STYLE.get("gpu", "#FFD166"),
                          text=f"GPU {gv:.0f}%" if gv is not None else "GPU -")
        if self.net_up_hist:  # R32 legend
            c.create_text(pad_l + 210, 4, anchor="nw", fill="#4CC9F0",
                          text=f"up {self.net_up_hist[-1]:.0f}%")
            c.create_text(pad_l + 270, 4, anchor="nw", fill="#F72585",
                          text=f"dn {self.net_down_hist[-1]:.0f}%")
        if self.disk_rd_hist:  # P5 legend
            c.create_text(pad_l + 330, 4, anchor="nw", fill="#34D399",
                          text=f"rd {self.disk_rd_hist[-1]:.0f}%")
            c.create_text(pad_l + 390, 4, anchor="nw", fill="#FB923C",
                          text=f"wr {self.disk_wr_hist[-1]:.0f}%")

    def _snapshot_loop(self):
        """Dedicated worker thread: every hardware read (psutil + WMI) happens
        here, never on the UI thread. Publishes an immutable snapshot dict via a
        single reference swap; the UI thread only reads it."""
        n = 0
        while not self._stop_worker.is_set():
            if getattr(self, "_paused", False):
                # window minimized/hidden: no point burning CPU on polling
                self._stop_worker.wait(0.5)
                continue
            n += 1
            slow = n % 5 == 1  # spread expensive calls over polls
            try:
                per_core = timed("psutil.cpu_percent_percpu",
                                 lambda: psutil.cpu_percent(percpu=True))
                total = sum(per_core) / len(per_core) if per_core else 0.0
                freq = timed("psutil.cpu_freq", psutil.cpu_freq)
                mem = timed("psutil.virtual_memory", psutil.virtual_memory)
                net = timed("psutil.net_io", psutil.net_io_counters)
                up = (net.bytes_sent - self._prev_net.bytes_sent) / 1024
                down = (net.bytes_recv - self._prev_net.bytes_recv) / 1024
                self._prev_net = net
                disk_io = timed("psutil.disk_io", psutil.disk_io_counters)
                rd = wr = 0.0
                if disk_io and self._prev_disk:
                    rd = (disk_io.read_bytes - self._prev_disk.read_bytes) / 1024
                    wr = (disk_io.write_bytes - self._prev_disk.write_bytes) / 1024
                self._prev_disk = disk_io
                snap = {
                    "total": total, "per_core": per_core,
                    "freq_mhz": freq.current if freq else None,
                    "mem_percent": mem.percent, "mem_used": mem.used,
                    "mem_total": mem.total,
                    "net_up": up, "net_down": down, "disk_rd": rd, "disk_wr": wr,
                    "net_sent": net.bytes_sent, "net_recv": net.bytes_recv,
                    "uptime": time.time() - psutil.boot_time(),
                    "temps": self._temps, "battery": self._battery,
                    "disk_txt": self._disk_txt,
                    "freqs": self._freqs, "swap": self._swap, "procs": self._procs,
                    "per_nic": {},
                    "gpu_util": self._gpu_util, "gpu_mem_mb": self._gpu_mem, "fans": self._fans,
                    "voltages": self._voltages,
                }
                try:
                    cur = psutil.net_io_counters(pernic=True)
                    per = {}
                    for name, c in cur.items():
                        prev = self._prev_nic.get(name)
                        if prev:
                            per[name] = ((c.bytes_sent - prev.bytes_sent) / 1024,
                                         (c.bytes_recv - prev.bytes_recv) / 1024)
                    self._prev_nic = cur
                    snap["per_nic"] = per
                except Exception:
                    pass
                if slow:
                    snap["gpu_util"] = timed("gpu.nvml", read_gpu_utilization)
                    snap["gpu_mem_mb"] = timed("gpu.nvml.mem", read_gpu_memory)  # R28
                    snap["fans"] = timed("sensors.fans", read_fans)
                    snap["voltages"] = timed("sensors.voltages", read_voltages)
                    snap["freqs"] = timed("psutil.cpu_freq_percpu",
                                         lambda: psutil.cpu_freq(percpu=True))
                    snap["swap"] = timed("psutil.swap_memory", psutil.swap_memory)
                    snap["procs"] = timed("psutil.pids", lambda: len(psutil.pids()))
                    self._gpu_util = snap["gpu_util"]
                    self._gpu_mem = snap.get("gpu_mem_mb")  # R28
                    self._fans = snap["fans"]
                    self._voltages = snap["voltages"]
                    self._freqs = snap["freqs"]
                    self._swap = snap["swap"]
                    self._procs = snap["procs"]
                    snap["temps"] = timed("sensors.temperatures", read_temperatures)
                    snap["battery"] = timed("sensors.battery", read_battery)
                    self._temps = snap["temps"]
                    self._battery = snap["battery"]
                    try:
                        disks = [p for p in psutil.disk_partitions() if "fixed" in p.opts]
                        snap["disk_txt"] = ", ".join(
                            f"{p.device} {psutil.disk_usage(p.mountpoint).percent:.0f}%"
                            for p in disks) or "-"
                        self._disk_txt = snap["disk_txt"]
                    except Exception:
                        pass
                self._snapshot = snap
            except Exception:
                pass
            # no tkinter calls from this worker thread - the poll interval is
            # stored as a plain attribute by the app
            interval = getattr(self, "_poll_ms", UPDATE_MS) / 1000.0
            self._stop_worker.wait(interval)

    def update(self, draw_graph=True):
        """UI thread: only label/bar mutations from the latest immutable
        snapshot - no hardware queries here."""
        snap = self._snapshot
        if not snap:
            return
        total = snap["total"]
        per_core = snap["per_core"]
        self.cpu_hist.append(total)
        self.ram_hist.append(snap["mem_percent"])
        self.gpu_hist.append(snap.get("gpu_util"))  # L11: None on machines without GPU sensor
        # R32: net throughput history, scaled to the largest value seen
        up_kb = snap.get("net_up") or 0.0
        dn_kb = snap.get("net_down") or 0.0
        self._net_scale = max(1024.0, self._net_scale, up_kb, dn_kb)
        self.net_up_hist.append(100.0 * up_kb / self._net_scale)
        self.net_down_hist.append(100.0 * dn_kb / self._net_scale)
        rd_kb = snap.get("disk_rd") or 0.0  # P5: disk throughput history
        wr_kb = snap.get("disk_wr") or 0.0
        self._disk_scale = max(1024.0, self._disk_scale, rd_kb, wr_kb)
        self.disk_rd_hist.append(100.0 * rd_kb / self._disk_scale)
        self.disk_wr_hist.append(100.0 * wr_kb / self._disk_scale)
        set_var(self.disk_io_var,
                f"read {snap['disk_rd']:.0f} KB/s   write {snap['disk_wr']:.0f} KB/s")
        set_var(self.uptime_var, format_uptime(snap["uptime"]))
        if snap["freqs"]:
            set_var(self.core_freq_var,
                    " ".join(f"{f.current:.0f}" for f in snap["freqs"]) + " MHz")
            self._draw_core_freqs(snap["freqs"])
        if snap["swap"] is not None:
            swap = snap["swap"]
            set_var(self.pagefile_var,
                    f"{swap.percent:.0f} %  ({gb(swap.used)} / {gb(swap.total)})")
        if snap["procs"] is not None:
            set_var(self.procs_var, str(snap["procs"]))
        temps = snap["temps"]
        self._temp_list = list(temps)  # P6: full list for the temp tooltip
        set_var(self.battery_var, snap["battery"])
        set_var(self.cpu_total_var, f"{total:.1f} %")
        self._cpu_sum += total
        self._cpu_n += 1
        self._cpu_min = min(self._cpu_min, total)
        self._cpu_max = max(self._cpu_max, total)
        set_var(self.cpu_stats_var,
                f"{self._cpu_min:.0f} / {self._cpu_sum / self._cpu_n:.0f} / {self._cpu_max:.0f} %")
        set_var(self.cpu_freq_var,
                f"{snap['freq_mhz']:.0f} MHz" if snap["freq_mhz"] else "-")
        set_var(self.ram_var,
                f"{snap['mem_percent']:.1f} %  ({gb(snap['mem_used'])} / {gb(snap['mem_total'])})")
        set_var(self.temp_var, f"{max(temps):.1f} °C" if temps else "no sensor exposed")
        try:  # P2: red when at/above alert_temp_c, default color otherwise
            if getattr(self, "_alert_limit", None) is None:
                self._alert_limit = float(load_config().get("alert_temp_c", 80))
            limit = self._alert_limit
            hot = bool(temps) and max(temps) >= limit
            w = getattr(self, "temp_widget", None)
            if w is not None:
                if hot:
                    w.configure(text_color="#FF5555")
                else:
                    col = ctk.ThemeManager.theme["CTkLabel"]["text_color"]
                    dark = ctk.get_appearance_mode() == "Dark"
                    w.configure(text_color=col[1] if dark else col[0])
        except Exception:
            pass
        gu = snap.get("gpu_util")
        gm = snap.get("gpu_mem_mb")  # R28: NVML memory used, None off NVIDIA
        if gu is not None and gm is not None:
            set_var(self.gpu_var, f"{gu:.0f} %  ({gm:.0f} MB)")
        else:
            set_var(self.gpu_var, f"{gu:.0f} %" if gu is not None else "-")
        set_var(self.fans_var,
                ", ".join(f"{f} RPM" for f in snap.get("fans") or []) or "no sensor exposed")
        set_var(self.voltages_var, ", ".join(snap.get("voltages") or []) or "no sensor exposed")
        set_var(self.net_var,
                f"up {snap['net_up']:.0f} KB/s   down {snap['net_down']:.0f} KB/s")
        set_var(self.disk_var, snap["disk_txt"])
        for bar, var, pct in zip(self.core_bars, self.core_vars, per_core):
            ipct = int(pct)
            hot = pct >= 90.0  # P3: pegged core -> red bar
            if getattr(bar, "_last", -1) != ipct or getattr(bar, "_hot", None) != hot:
                bar._last = ipct
                bar._hot = hot
                bar.set(pct / 100.0)
                var.set(f"{pct:.0f} %")
                try:
                    if hot:
                        bar.configure(progress_color="#FF5555")
                    else:
                        pc = ctk.ThemeManager.theme["CTkProgressBar"]["progress_color"]
                        dark = ctk.get_appearance_mode() == "Dark"
                        bar.configure(progress_color=pc[1] if dark else pc[0])
                except Exception:
                    pass
        if draw_graph:
            try:
                self._draw_graph()
            except Exception:
                pass



def _bench_worker(seconds):
    """CPU-bound loop; returns iterations completed. Top-level for multiprocessing."""
    import math
    end = time.time() + seconds
    n = 0
    x = 1.0
    while time.time() < end:
        for _ in range(1000):
            x = math.sqrt(x + (n % 7) + 1.0)
        n += 1000
    return n


def _bench_mem(duration=1.0):
    """Memory bandwidth: sum a 64 MB buffer repeatedly; returns MB/s."""
    buf = bytearray(64 * 1024 * 1024)
    end = time.time() + duration
    passes = 0
    while time.time() < end:
        sum(buf)
        passes += 1
    return passes * len(buf) / (1024 ** 2) / max(1e-9, duration)


def _bench_disk(duration=1.0):
    """Sequential read of a temp file; returns MB/s."""
    import tempfile
    path = os.path.join(tempfile.gettempdir(), "pcstats_bench.bin")
    try:
        with open(path, "wb") as f:
            f.write(b"\0" * (32 * 1024 * 1024))
        end = time.time() + duration
        total = 0
        with open(path, "rb") as f:
            while time.time() < end:
                total += len(f.read(4 * 1024 * 1024))
        return total / (1024 ** 2) / max(1e-9, duration)
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def run_benchmark(duration=2.0):
    """Returns (single ops, multi ops, mem MB/s, disk MB/s).

    Uses real processes for the multi-thread score when __main__ is a real
    file (normal script or frozen exe); otherwise falls back to threads.
    """
    import concurrent.futures
    single = _bench_worker(duration)
    ncpu = psutil.cpu_count(logical=True) or 1
    main_file = getattr(sys.modules.get("__main__"), "__file__", None)
    use_processes = bool(main_file) and main_file != "<stdin>"
    multi = None
    if use_processes:
        try:
            import multiprocessing
            multiprocessing.freeze_support()
            with concurrent.futures.ProcessPoolExecutor(max_workers=ncpu) as ex:
                multi = sum(ex.map(_bench_worker, [duration] * ncpu))
        except Exception:
            multi = None
    if multi is None:
        with concurrent.futures.ThreadPoolExecutor(max_workers=ncpu) as ex:
            multi = sum(ex.map(_bench_worker, [duration] * ncpu))
    mem = _bench_mem(1.0)
    disk = _bench_disk(1.0)
    return single, multi, mem, disk


class BenchmarkTab(ctk.CTkFrame):
    """CPU-Z style quick benchmark: single vs multi-thread score."""

    def __init__(self, master):
        super().__init__(master, fg_color="transparent")
        panel = ctk.CTkFrame(self, corner_radius=10, border_width=1)
        panel.pack(fill="both", expand=True, padx=6, pady=6)
        ctk.CTkLabel(panel, anchor="w", wraplength=600,
                     text="Quick CPU benchmark. Single-thread runs one core; "
                          "multi-thread runs all logical cores in parallel. "
                          "Scores are iterations of a math loop - comparable "
                          "between runs on the same machine.",
                     font=ctk.CTkFont(size=13)).pack(anchor="w", padx=16, pady=(14, 6))
        self.run_btn = ctk.CTkButton(panel, text="Run benchmark (6 s)", width=180,
                                     command=self._start)
        self.run_btn._pcstats_secondary = True
        _c = secondary_button_colors()
        if _c:
            self.run_btn.configure(**_c)
        self.run_btn.pack(anchor="w", padx=16, pady=8)
        self.single_var = tk.StringVar(value="-")
        self.multi_var = tk.StringVar(value="-")
        self.mem_var = tk.StringVar(value="-")
        self.disk_var = tk.StringVar(value="-")
        self.status_var = tk.StringVar(value="")
        self._hist_var = tk.StringVar(value="")  # R11
        results = ctk.CTkFrame(panel, fg_color="transparent")
        results.pack(anchor="w", fill="x", padx=10, pady=(4, 10))
        r = section_header(results, "Results")
        r = section_header(results, "Last runs")  # R11
        ctk.CTkLabel(results, textvariable=self._hist_var, anchor="w", justify="left",
                     font=ctk.CTkFont(size=11)).grid(row=r, column=0, sticky="ew",
                                                     padx=14, pady=(2, 8))
        r += 1
        for label, var in (("CPU single-thread", self.single_var),
                           ("CPU multi-thread", self.multi_var),
                           ("Memory bandwidth", self.mem_var),
                           ("Disk sequential read", self.disk_var),
                           ("Status", self.status_var)):
            row = ctk.CTkFrame(results, fg_color="transparent")
            row.grid(row=r, column=0, sticky="ew", padx=6)
            row.grid_columnconfigure(1, weight=1)
            ctk.CTkLabel(row, text=label, anchor="w",
                         font=ctk.CTkFont(size=12),
                         text_color=muted_text_color()).grid(
                row=0, column=0, sticky="w", padx=(10, 8), pady=2)
            ctk.CTkLabel(row, textvariable=var, anchor="e",
                         font=ctk.CTkFont(size=12, weight="bold")).grid(
                row=0, column=1, sticky="ew", padx=(0, 10), pady=2)
            r += 1
        self._result = None

    def _start(self):
        self.run_btn.configure(state="disabled")
        self.status_var.set("Running...")
        self._t0 = time.time()  # R10: progress baseline
        threading.Thread(target=self._work, daemon=True).start()

    def _work(self):
        try:
            self._result = run_benchmark(2.0)
        except Exception as e:
            self._result = ("error", str(e))

    def poll(self):
        """Called from the main loop; applies finished results."""
        if self._result is None:
            t0 = getattr(self, "_t0", None)  # R10: live progress while running
            if t0:
                pct = min(99, int((time.time() - t0) / 8.0 * 100))
                self.run_btn.configure(text=f"Running {pct}%")
            return
        result, self._result = self._result, None
        self.run_btn.configure(state="normal", text="Run benchmark (6 s)")
        if result[0] == "error":
            self.status_var.set(f"failed: {result[1]}")
        else:
            single, multi, mem, disk = result
            self.single_var.set(f"{single:,} ops")
            self.multi_var.set(f"{multi:,} ops  ({multi / max(1, single):.1f}x single)")
            self.mem_var.set(f"{mem:,.0f} MB/s")
            self.disk_var.set(f"{disk:,.0f} MB/s")
            self.status_var.set("done")
            # L9: remember last results in config.json
            try:
                top = self.winfo_toplevel()
                entry = {
                    "single": single, "multi": multi, "mem_mbs": mem, "disk_mbs": disk,
                    "when": time.strftime("%Y-%m-%d %H:%M:%S"),
                }
                top._config["bench_last"] = entry
                hist = top._config.get("bench_hist")
                if not isinstance(hist, list):
                    hist = []
                hist.insert(0, entry)
                top._config["bench_hist"] = hist[:5]  # R11: keep last 5
                save_config(top._config)
                self._hist_var.set("\n".join(
                    f"{h['when']}  single {h['single']:,}  multi {h['multi']:,}  "
                    f"mem {h['mem_mbs']:,.0f} MB/s  disk {h['disk_mbs']:,.0f} MB/s"
                    for h in top._config["bench_hist"]))
            except Exception:
                pass
            # L10: copy the result summary to the clipboard
            try:
                top = self.winfo_toplevel()
                top.clipboard_clear()
                top.clipboard_append(
                    f"PC Stats benchmark {time.strftime('%Y-%m-%d %H:%M:%S')}\n"
                    f"cpu single: {single:,} ops\n"
                    f"cpu multi:  {multi:,} ops ({multi / max(1, single):.1f}x)\n"
                    f"memory: {mem:,.0f} MB/s\ndisk read: {disk:,.0f} MB/s")
            except Exception:
                pass


class ProcessesTab(ctk.CTkFrame):
    """Live list of top processes by CPU usage."""

    TOP_N = 15

    def __init__(self, master):
        super().__init__(master, fg_color="transparent")
        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.pack(fill="x", padx=6, pady=(6, 0))
        ctk.CTkLabel(bar, text="Filter:", font=ctk.CTkFont(size=12, weight="bold")).pack(side="left", padx=(6, 4))
        self.filter_var = tk.StringVar()
        self.filter_var.trace_add("write", lambda *a: self._refresh())
        ctk.CTkEntry(bar, textvariable=self.filter_var, width=200).pack(side="left")
        self.sort_btn = ctk.CTkButton(bar, text="Sort: CPU", width=90,
                                      command=self._toggle_sort)
        self.sort_btn._pcstats_secondary = True
        _c = secondary_button_colors()
        if _c:
            self.sort_btn.configure(**_c)
        self.sort_btn.pack(side="left", padx=8)
        # L23: manual refresh button for the process list
        self.rescan_btn = ctk.CTkButton(bar, text="Rescan", width=80,
                                        command=self._refresh)
        self.rescan_btn._pcstats_secondary = True
        if _c:
            self.rescan_btn.configure(**_c)
        self.rescan_btn.pack(side="left", padx=8)
        # R9: pause/resume the background process scan
        self.scan_btn = ctk.CTkButton(bar, text="Pause scan", width=90,
                                       command=self._toggle_scan)
        self.scan_btn._pcstats_secondary = True
        _c2 = secondary_button_colors()
        if _c2:
            self.scan_btn.configure(**_c2)
        self.scan_btn.pack(side="left", padx=8)
        self._scan_paused = False
        self._sort_by = "cpu"
        container = ctk.CTkFrame(self, corner_radius=8)
        container.pack(fill="both", expand=True, padx=6, pady=6)
        self.tree = ttk.Treeview(container, columns=("pid", "name", "cpu", "ram"),
                                 show="headings", selectmode="none")
        cols = (("pid", "PID", "e", 70), ("name", "Process", "w", 260),
                ("cpu", "CPU %", "e", 80), ("ram", "RAM", "e", 100))
        for col, text, anchor, width in cols:
            self.tree.heading(col, text=text,
                              command=lambda c=col: self._sort_col(c))
            self.tree.column(col, anchor=anchor, width=width,
                             stretch=(col == "name"))
        sb = ttk.Scrollbar(container, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self._style_tree()
        self._primed = False  # primed inside the first background worker run

    def _style_tree(self):
        style = ttk.Style(self)
        try:
            style.theme_use("default")
        except Exception:
            pass
        dark = ctk.get_appearance_mode() == "Dark"
        frame_bg = ctk.ThemeManager.theme["CTkFrame"]["fg_color"]
        bg = frame_bg[1] if dark else frame_bg[0]
        border = hairline_color()
        text = ctk.ThemeManager.theme["CTkLabel"]["text_color"]
        fg = text[1] if dark else text[0]
        style.configure("Treeview", background=bg, foreground=fg,
                        fieldbackground=bg, borderwidth=0, rowheight=24,
                        font=("Segoe UI", 11))
        style.configure("Treeview.Heading", background=bg, foreground=fg,
                        borderwidth=0, font=("Segoe UI", 11, "bold"))
        style.map("Treeview", background=[("selected", accent_color())],
                  foreground=[("selected", "#FFFFFF")])
        style.map("Treeview.Heading", background=[("active", border)])
        stripe = "#262B36" if dark else "#EEF1F5"
        self.tree.tag_configure("odd", background=stripe)
        self.tree.tag_configure("hot", foreground="#FF5555")  # L8: high CPU
        # L7: double-click a row terminates that process (with confirm)
        self.tree.bind("<Double-Button-1>", self._kill_selected)

    def _sort_col(self, col):
        order = {"pid": "pid", "name": "name", "cpu": "cpu", "ram": "ram"}
        self._sort_by = order[col]
        self.sort_btn.configure(text=f"Sort: {self._sort_by.upper()}")
        self._refresh()

    def _toggle_sort(self):
        # R31: cycle through all four sort orders
        cycle = ["cpu", "ram", "name", "pid"]
        nxt = cycle[(cycle.index(self._sort_by) + 1) % len(cycle)] \
            if self._sort_by in cycle else "cpu"
        self._sort_col(nxt)
        try:
            top = self.winfo_toplevel()
            top._config["sort_by"] = self._sort_by
            save_config(top._config)
        except Exception:
            pass

    def _toggle_scan(self):
        """R9: pause/resume the automatic process scan."""
        self._scan_paused = not self._scan_paused
        self.scan_btn.configure(text="Resume scan" if self._scan_paused else "Pause scan")
        self._refresh()

    def _kill_selected(self, e=None):
        """L7: double-click a process row -> confirm -> terminate."""
        try:
            sel = self.tree.selection()
            if not sel:
                return
            pid = int(sel[0])
            name = self.tree.item(sel[0], "values")[1]
            from tkinter import messagebox
            if not messagebox.askyesno("Terminate process",
                                       f"Terminate PID {pid} ({name})?"):
                return
            psutil.Process(pid).terminate()
            self._refresh()
        except Exception:
            pass

    def _refresh(self):
        self._pending = True
        self._last_start = 0  # filter/sort changed: restart the worker immediately

    def update(self):
        """Non-blocking: the ~0.5s process scan runs on a worker thread
        (at most every 2s); this only applies finished results to the rows."""
        if getattr(self, "_pending", False):
            self._pending = False
        now = time.time()
        if getattr(self, "_scan_paused", False):  # R9: scan paused
            return
        if not getattr(self, "_worker_running", False) and now - getattr(self, "_last_start", 0) >= 10.0:
            self._worker_running = True
            self._last_start = now
            # read tkinter vars on the main thread only; pass values to the worker
            self._job = (self.filter_var.get(), self._sort_by)
            threading.Thread(target=self._work, daemon=True).start()
        result = getattr(self, "_result", None)
        if result is not None:
            self._result = None
            self._apply(result)

    def _work(self):
        ncpu = psutil.cpu_count(logical=True) or 1
        filt, sort_by = getattr(self, "_job", ("", "cpu"))
        filt = filt.strip().lower()
        if not self._primed:
            # first run: prime per-process cpu counters (off the UI thread)
            for p in psutil.process_iter():
                try:
                    p.cpu_percent(None)
                except Exception:
                    pass
            self._primed = True
        procs = []
        for p in psutil.process_iter(["pid", "name", "cpu_percent", "memory_info"]):
            try:
                name = (p.info["name"] or "").lower()
                if filt and filt not in name:
                    continue
                cpu = (p.info["cpu_percent"] or 0.0) / ncpu
                mem = p.info["memory_info"].rss if p.info["memory_info"] else 0
                procs.append((cpu, mem,
                              p.info["pid"], p.info["name"] or "?"))
            except Exception:
                continue
        key = (lambda t: t[1]) if sort_by == "ram" else (lambda t: t[0])
        procs.sort(key=key, reverse=True)
        self._result = procs[: self.TOP_N]
        self._worker_running = False

    def _apply(self, shown):
        sort_by = self._sort_by
        if sort_by in ("name", "pid"):
            shown = sorted(shown, key=lambda t: (t[3] if sort_by == "name" else t[2]),
                           reverse=False)
        self.tree.delete(*self.tree.get_children())
        self._full_names = {}
        for i, item in enumerate(shown[: self.TOP_N]):
            cpu, mem, pid, name = item
            tags = ["hot"] if cpu >= 50.0 else []  # L8
            if i % 2:
                tags.append("odd")
            self._full_names[str(pid)] = name
            self.tree.insert("", "end", iid=str(pid),
                             values=(str(pid), name[:60], f"{cpu:.1f}",
                                     f"{mem / (1024 ** 2):.0f} MB"),
                             tags=tuple(tags))
        # R25: hovering a row shows the full (untruncated) process name
        if not getattr(self, "_tip_bound", False):
            self._tip_bound = True
            self._tip = None
            self._tip_text = None
            self.tree.bind("<Motion>", self._hover_tip, add="+")
            self.tree.bind("<Leave>", lambda e: self._hide_tip(), add="+")

    def _hover_tip(self, e):
        try:
            row = self.tree.identify_row(e.y)
            name = getattr(self, "_full_names", {}).get(row)
            if not name or name == getattr(self, "_tip_text", None):
                return
            self._hide_tip()
            self._tip_text = name
            x = self.tree.winfo_rootx() + e.x + 16
            y = self.tree.winfo_rooty() + e.y + 12
            tw = tk.Toplevel(self.tree)
            tw.wm_overrideredirect(True)
            tw.wm_geometry(f"+{x}+{y}")
            tk.Label(tw, text=name, background="#333333", foreground="#FFFFFF",
                     relief="solid", borderwidth=1,
                     font=("TkDefaultFont", 9)).pack(ipadx=6, ipady=3)
            self._tip = tw
        except Exception:
            pass

    def _hide_tip(self):
        try:
            if getattr(self, "_tip", None):
                self._tip.destroy()
        except Exception:
            pass
        self._tip = None
        self._tip_text = None


class NetworkTab(ctk.CTkFrame):
    """Network adapters plus live throughput."""

    def __init__(self, master):
        super().__init__(master, fg_color="transparent")
        self.scroll = ctk.CTkScrollableFrame(self, fg_color="transparent")
        self.scroll.pack(fill="both", expand=True)
        slick_scrollbar(self.scroll)
        self.rate_var = tk.StringVar(value="-")
        self.per_nic_var = tk.StringVar(value="-")
        self.session_var = tk.StringVar(value="")  # R12
        self._session0 = None
        self._adapters = []

    def populate(self, adapters):
        cf = content_frame(self.scroll)
        for w in cf.winfo_children():
            w.destroy()
        self._adapters = adapters
        # pack(fill="x") is the reliable way to make panels span full width
        # inside a CTkScrollableFrame at any window size
        rate = ctk.CTkFrame(self.scroll, corner_radius=10, border_width=1)
        rate.pack(fill="x", padx=6, pady=6)  # live throughput first, on top
        rate.grid_columnconfigure(0, weight=1)
        r = section_header(rate, "Live throughput")
        ctk.CTkLabel(rate, textvariable=self.rate_var, anchor="w",
                     font=ctk.CTkFont(size=14, weight="bold")).grid(
            row=r, column=0, sticky="ew", padx=14, pady=(2, 8))
        r = section_header(rate, "Per adapter")
        ctk.CTkLabel(rate, textvariable=self.session_var, anchor="w",
                     font=ctk.CTkFont(size=11),
                     text_color=muted_text_color()).grid(
            row=r, column=0, sticky="ew", padx=14, pady=(0, 4))  # R12
        r = section_header(rate, "Per adapter")
        ctk.CTkLabel(rate, textvariable=self.per_nic_var, anchor="w", justify="left",
                     font=ctk.CTkFont(size=12)).grid(
            row=r, column=0, sticky="ew", padx=14, pady=(2, 10))
        # L13: copy the first IPv4 address with one click
        ip_btn = ctk.CTkButton(rate, text="Copy IP", width=80, height=26,
                               command=self._copy_ip)
        ip_btn._pcstats_secondary = True
        ip_btn.grid(row=0, column=1, rowspan=2, sticky="e", padx=10, pady=4)
        for i, rows in enumerate(adapters, 1):
            name = next((v for k, v in rows if k == "Name"), "")
            StatTab(self.scroll, rows, columns=2,
                    title=f"Adapter {i} - {name}").pack(fill="x", padx=6, pady=6)
        if not adapters:
            ctk.CTkLabel(self.scroll, text="No active network adapters detected.").pack(
                padx=16, pady=16)

    def _copy_ip(self):
        """L13: copy the first IPv4 of the first adapter to the clipboard."""
        try:
            for rows in self._adapters or []:
                for k, v in rows:
                    if k == "IPv4" and v:
                        ip = str(v).split(",")[0].strip()
                        self.winfo_toplevel().clipboard_clear()
                        self.winfo_toplevel().clipboard_append(ip)
                        return
        except Exception:
            pass

    def update(self):
        # rates come from the sensors snapshot worker - no hardware reads here
        snap = getattr(getattr(self.winfo_toplevel(), "sensors", None),
                       "_snapshot", None)
        if not snap:
            return
        set_var(self.rate_var, f"up {snap['net_up']:.0f} KB/s   down {snap['net_down']:.0f} KB/s")
        # R12: session totals since app start (cumulative counters from snap)
        try:
            if self._session0 is None:
                self._session0 = (snap["net_sent"], snap["net_recv"])
            up_t = (snap["net_sent"] - self._session0[0]) / (1024 ** 2)
            dn_t = (snap["net_recv"] - self._session0[1]) / (1024 ** 2)
            set_var(self.session_var, f"session: up {up_t:.1f} MB   down {dn_t:.1f} MB")
        except Exception:
            pass
        lines = []
        for name, (u, d) in snap.get("per_nic", {}).items():
            if u > 1 or d > 1:
                lines.append(f"{name[:38]}:  up {u:.0f}  down {d:.0f} KB/s")
        set_var(self.per_nic_var, chr(10).join(lines[:6]) if lines else "no traffic right now")


class TrayIcon:
    """Minimal system-tray icon via ctypes (Shell_NotifyIconW) - no extra
    dependencies. Left click restores the window, right click opens a menu.
    Everything is guarded: if the tray is unavailable the app just runs
    without it."""

    WM_USER_TRAY = 0x0400 + 100
    WM_LBUTTONUP = 0x0202
    WM_RBUTTONUP = 0x0205
    WM_DESTROY = 0x0002

    def __init__(self, app):
        import ctypes
        from ctypes import wintypes
        self.app = app
        self.visible = False
        self._hwnd = None
        self._hicon = None
        self.user32 = ctypes.windll.user32
        self.shell32 = ctypes.windll.shell32
        ctypes.windll.kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE
        self.user32.RegisterClassW.restype = wintypes.ATOM
        self.user32.CreateWindowExW.restype = wintypes.HWND
        self.user32.CreateWindowExW.argtypes = [
            wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, ctypes.c_void_p]
        self.shell32.Shell_NotifyIconW.restype = wintypes.BOOL
        self.shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.c_void_p]
        self.shell32.ExtractIconW.restype = wintypes.HICON
        self.user32.DefWindowProcW.restype = ctypes.c_ssize_t
        self.user32.DefWindowProcW.argtypes = [
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        # hidden message-only window to receive tray callbacks
        self._wndproc = ctypes.WINFUNCTYPE(
            ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT,
            wintypes.WPARAM, wintypes.LPARAM)(self._proc)
        class WNDCLASS(ctypes.Structure):
            _fields_ = [
                ("style", wintypes.UINT), ("lpfnWndProc", ctypes.c_void_p),
                ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR),
            ]
        wc = WNDCLASS()
        wc.lpfnWndProc = ctypes.cast(self._wndproc, ctypes.c_void_p)
        wc.hInstance = ctypes.windll.kernel32.GetModuleHandleW(None)
        wc.lpszClassName = "PCStatsTrayWnd"
        self._class = self.user32.RegisterClassW(ctypes.byref(wc))
        self._hwnd = self.user32.CreateWindowExW(
            0, "PCStatsTrayWnd", "PCStatsTray", 0, 0, 0, 0, 0,
            wintypes.HWND(0), wintypes.HMENU(0), wc.hInstance, None)
        # icon: first icon of the running executable
        exe = getattr(sys, "executable", "")
        self._hicon = self.shell32.ExtractIconW(None, exe, 0) if exe else None

    def _proc(self, hwnd, msg, wparam, lparam):
        if msg == self.WM_USER_TRAY:
            if lparam == self.WM_LBUTTONUP:
                self.app.after(0, self.app._restore_from_tray)
            elif lparam == self.WM_RBUTTONUP:
                self.app.after(0, self._show_menu)
            return 0
        if msg == self.WM_DESTROY:
            self.hide()
            return 0
        return self.user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _show_menu(self):
        try:
            m = tk.Menu(self.app, tearoff=0)
            m.add_command(label="Open PC Stats", command=self.app._restore_from_tray)
            m.add_command(label="Exit", command=self.app._on_close)
            m.add_separator()
            # R30: theme + highest temp in the tray menu
            tmax = max(self.app.sensors._temps) if self.app.sensors._temps else None
            label = f"v{APP_VERSION} - {self.app._theme}"
            if tmax is not None:
                label += f" - {tmax:.0f} C"
            m.add_command(label=label, state="disabled")
            m.tk_popup(self.app.winfo_pointerx(), self.app.winfo_pointery())
        except Exception:
            pass

    def show(self):
        if self.visible or not self._hwnd:
            return
        try:
            import ctypes
            from ctypes import wintypes
            class NID(ctypes.Structure):
                _fields_ = [
                    ("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND),
                    ("uID", wintypes.UINT), ("uFlags", wintypes.UINT),
                    ("uCallbackMessage", wintypes.UINT), ("hIcon", wintypes.HICON),
                    ("szTip", wintypes.WCHAR * 128),
                ]
            nid = NID()
            nid.cbSize = ctypes.sizeof(NID)
            nid.hWnd = self._hwnd
            nid.uID = 1
            nid.uFlags = 0x1 | 0x2 | 0x4 | 0x10  # NIF_MESSAGE|ICON|TIP|STATE? keep minimal
            nid.uFlags = 0x1 | 0x2 | 0x4
            nid.uCallbackMessage = self.WM_USER_TRAY
            nid.hIcon = self._hicon or wintypes.HICON(0)
            tip = f"{APP_TITLE} v{APP_VERSION}"
            nid.szTip = tip[:127]
            self.shell32.Shell_NotifyIconW(0x0, ctypes.byref(nid))  # NIM_ADD
            self.visible = True
        except Exception as e:
            self._last_error = repr(e)
            self.visible = False

    def update_tip(self, text):
        """L19: refresh the tray tooltip (called from the UI tick)."""
        if not self.visible or not self._hwnd:
            return
        try:
            import ctypes
            from ctypes import wintypes
            class NID(ctypes.Structure):
                _fields_ = [
                    ("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND),
                    ("uID", wintypes.UINT), ("uFlags", wintypes.UINT),
                    ("uCallbackMessage", wintypes.UINT), ("hIcon", wintypes.HICON),
                    ("szTip", wintypes.WCHAR * 128),
                ]
            nid = NID()
            nid.cbSize = ctypes.sizeof(NID)
            nid.hWnd = self._hwnd
            nid.uID = 1
            nid.uFlags = 0x4  # NIF_TIP
            nid.szTip = text[:127]
            self.shell32.Shell_NotifyIconW(0x1, ctypes.byref(nid))  # NIM_MODIFY
        except Exception:
            pass

    def hide(self):
        if not self.visible:
            return
        try:
            import ctypes
            from ctypes import wintypes
            class NID(ctypes.Structure):
                _fields_ = [
                    ("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND),
                    ("uID", wintypes.UINT), ("uFlags", wintypes.UINT),
                    ("uCallbackMessage", wintypes.UINT), ("hIcon", wintypes.HICON),
                    ("szTip", wintypes.WCHAR * 128),
                ]
            nid = NID()
            nid.cbSize = ctypes.sizeof(NID)
            nid.hWnd = self._hwnd
            nid.uID = 1
            self.shell32.Shell_NotifyIconW(0x2, ctypes.byref(nid))  # NIM_DELETE
        except Exception:
            pass
        self.visible = False


class GaugeIcon:
    """Small system-tray icon showing a live 0-100% fill level as a colored
    square (bundled gauges/<key>_<level>.ico files). Same ctypes pattern as
    TrayIcon but with its own window class/uID; all guarded - if anything
    fails the app just runs without the gauge."""

    WM_USER_TRAY = 0x0400 + 200
    WM_LBUTTONUP = 0x0202

    def __init__(self, app, uid, label):
        import ctypes
        from ctypes import wintypes
        self.app = app
        self.uid = uid
        self.label = label
        self.visible = False
        self._level = -1
        self._hwnd = None
        self._hicon = None
        self.user32 = ctypes.windll.user32
        self.shell32 = ctypes.windll.shell32
        ctypes.windll.kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE
        self.user32.RegisterClassW.restype = wintypes.ATOM
        self.user32.CreateWindowExW.restype = wintypes.HWND
        self.user32.CreateWindowExW.argtypes = [
            wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, ctypes.c_void_p]
        self.shell32.Shell_NotifyIconW.restype = wintypes.BOOL
        self.shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.c_void_p]
        self.user32.LoadImageW.restype = wintypes.HANDLE
        self.user32.LoadImageW.argtypes = [
            wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT,
            ctypes.c_int, ctypes.c_int, wintypes.UINT]
        self.user32.DefWindowProcW.restype = ctypes.c_ssize_t
        self.user32.DefWindowProcW.argtypes = [
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        self._wndproc = ctypes.WINFUNCTYPE(
            ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT,
            wintypes.WPARAM, wintypes.LPARAM)(self._proc)
        class WNDCLASS(ctypes.Structure):
            _fields_ = [
                ("style", wintypes.UINT), ("lpfnWndProc", ctypes.c_void_p),
                ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR),
            ]
        wc = WNDCLASS()
        wc.lpfnWndProc = ctypes.cast(self._wndproc, ctypes.c_void_p)
        wc.hInstance = ctypes.windll.kernel32.GetModuleHandleW(None)
        wc.lpszClassName = f"PCStatsGaugeWnd{uid}"
        self.user32.RegisterClassW(ctypes.byref(wc))
        self._hwnd = self.user32.CreateWindowExW(
            0, wc.lpszClassName, "PCStatsGauge", 0, 0, 0, 0, 0,
            wintypes.HWND(0), wintypes.HMENU(0), wc.hInstance, None)

    def _proc(self, hwnd, msg, wparam, lparam):
        if msg == self.WM_USER_TRAY and lparam == self.WM_LBUTTONUP:
            self.app.after(0, self.app._restore_from_tray)
            return 0
        return self.user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _nid(self):
        import ctypes
        from ctypes import wintypes
        class NID(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND),
                ("uID", wintypes.UINT), ("uFlags", wintypes.UINT),
                ("uCallbackMessage", wintypes.UINT), ("hIcon", wintypes.HICON),
                ("szTip", wintypes.WCHAR * 128),
            ]
        nid = NID()
        nid.cbSize = ctypes.sizeof(NID)
        nid.hWnd = self._hwnd
        nid.uID = self.uid
        nid.uFlags = 0x1 | 0x2 | 0x4  # NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = self.WM_USER_TRAY
        nid.hIcon = self._hicon or wintypes.HICON(0)
        nid.szTip = (self.label or "")[:127]
        return nid

    def set_level(self, pct, key):
        """Update the gauge to pct (0-100) using gauges/<key>_<bucket>.ico."""
        try:
            import ctypes
            bucket = max(0, min(10, int(pct) // 10))
            if bucket == self._level and self.visible:
                return
            self._level = bucket
            path = resource_path(f"gauges/{key}_{bucket:02d}.ico")
            h = self.user32.LoadImageW(None, path, 1, 32, 32, 0x10)  # IMAGE_ICON, LR_LOADFROMFILE
            if not h:
                return
            self._hicon = h
            self.label = f"{key.upper()} {pct:.0f}%"
            if self.visible:
                nid = self._nid()
                self.shell32.Shell_NotifyIconW(0x1, ctypes.byref(nid))  # NIM_MODIFY
        except Exception:
            pass

    def show(self):
        if self.visible or not self._hwnd:
            return
        try:
            import ctypes
            self._level = -1  # force icon load on first show
            nid = self._nid()
            self.shell32.Shell_NotifyIconW(0x0, ctypes.byref(nid))  # NIM_ADD
            self.visible = True
        except Exception:
            pass

    def hide(self):
        if not self.visible:
            return
        try:
            import ctypes
            nid = self._nid()
            self.shell32.Shell_NotifyIconW(0x2, ctypes.byref(nid))  # NIM_DELETE
        except Exception:
            pass
        self.visible = False


class ToolTip:
    """Minimal hover tooltip (L6) - CTk widgets refuse .bind, so we hook the
    underlying canvas/label where possible."""

    def __init__(self, widget, text):
        self.widget = widget
        self.text = text
        self.tip = None
        target = getattr(widget, "_canvas", None) or getattr(widget, "_text_label", None) or widget
        try:
            target.bind("<Enter>", self._show, add="+")
            target.bind("<Leave>", self._hide, add="+")
            target.bind("<ButtonPress>", self._hide, add="+")
        except Exception:
            pass

    def _show(self, e=None):
        try:
            if self.tip:
                return
            x = self.widget.winfo_rootx() + 20
            y = self.widget.winfo_rooty() + self.widget.winfo_height() + 4
            self.tip = tw = tk.Toplevel(self.widget)
            tw.wm_overrideredirect(True)
            tw.wm_geometry(f"+{x}+{y}")
            tk.Label(tw, text=self.text, justify="left",
                     background="#333333", foreground="#FFFFFF",
                     relief="solid", borderwidth=1,
                     font=("TkDefaultFont", 9)).pack(ipadx=6, ipady=3)
        except Exception:
            pass

    def _hide(self, e=None):
        try:
            if self.tip:
                self.tip.destroy()
        except Exception:
            pass
        self.tip = None


class PCStatsApp(ctk.CTk):
    TAB_NAMES = ("CPU", "Mainboard", "Memory", "SPD", "Graphics", "Storage", "Network", "System", "Sensors", "Processes", "Benchmark", "About")

    def __init__(self):
        super().__init__()
        self.report_callback_exception = handle_exception
        self.title(f"{APP_TITLE} v{APP_VERSION}")
        try:  # L18: window icon (file also used as the exe icon at build time)
            self.iconbitmap(resource_path("pcstats.ico"))
        except Exception:
            pass
        self.geometry("980x680")
        self.minsize(760, 520)
        self._data = {"cpu": [], "mainboard": [], "memory": [], "spd": [], "graphics": []}
        self._pending_static = None

        cfg = load_config()
        self._cfg = cfg
        self._theme = cfg.get("theme", DEFAULT_THEME)
        if self._theme == "auto":  # R6: follow Windows light/dark setting
            try:
                import winreg
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                    r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
                    light = winreg.QueryValueEx(k, "AppsUseLightTheme")[0]
                self._theme = "Porcelain" if light else "Midnight"
            except Exception:
                self._theme = DEFAULT_THEME
        if self._theme in THEMES and self._theme != DEFAULT_THEME:
            json_path, mode, _, _, _, _ = THEMES[self._theme]
            try:
                ctk.set_default_color_theme(resource_path(json_path))
            except Exception:
                ctk.set_default_color_theme("blue")
                self._theme = DEFAULT_THEME
            ctk.set_appearance_mode(mode)
            # the root window was created with the default theme - recolor it
            self._dirty_tabs = set()
            retheme_widget_tree(self, tabview=getattr(self, "tabs", None),
                                dirty=self._dirty_tabs)
        self._config = {"theme": self._theme}
        try:
            self._update_ms = min(60000, max(250, int(cfg.get("update_ms", UPDATE_MS))))
        except Exception:
            self._update_ms = UPDATE_MS
        self._started_at = time.time()
        if cfg.get("geometry"):
            self.geometry(cfg["geometry"])
        if cfg.get("maximized"):
            try:
                self.state("zoomed")  # L16: restore maximized
            except Exception:
                pass
        self._build_ui()
        if not self._data.get("cpu"):
            threading.Thread(target=self._load_static_async, daemon=True).start()
        if cfg.get("tab") in self.TAB_NAMES:
            self.tabs.set(cfg["tab"])
        self._tick()

    def _build_ui(self):
        """(Re)build the whole widget tree. customtkinter resolves theme colors
        when a widget is created, so a color-theme switch requires a rebuild."""
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.pack(fill="x", padx=16, pady=(14, 6))
        self.header_ref = header
        ctk.CTkLabel(header, text=APP_TITLE, anchor="w",
                     font=ctk.CTkFont(size=24, weight="bold"),
                     text_color=THEMES[self._theme][3]).pack(side="left")
        self.export_btn = ctk.CTkButton(header, text="Export report", width=110, height=34,
                                        command=self._export)
        self.export_btn.pack(side="right", padx=(6, 0))
        self.copy_btn = ctk.CTkButton(header, text="Copy report", width=110, height=34,
                                      command=self._copy_report)
        self.copy_btn.pack(side="right", padx=(6, 0))
        self.theme_menu = ctk.CTkOptionMenu(header, values=list(THEMES.keys()),
                                            width=110, height=34, command=self._set_theme)
        self.theme_menu.set(self._theme)
        self.theme_menu.pack(side="right", padx=(6, 0))
        self.refresh_btn = ctk.CTkButton(header, text="Refresh", width=90, height=34,
                                         command=self._refresh)
        self.refresh_btn.pack(side="right", padx=(6, 0))
        # L6: tooltips on the header controls
        ToolTip(self.refresh_btn, "Re-read all hardware info (Ctrl+R / F5)")
        ToolTip(self.copy_btn, "Copy the full report to the clipboard")
        ToolTip(self.theme_menu, "Switch color theme (Ctrl+Shift+1/2/3)")
        ToolTip(self.export_btn, "Save the report to a file (Ctrl+E)")

        self.tabs = ctk.CTkTabview(self, command=self._on_tab_change)
        self.tabs.pack(fill="both", expand=True, padx=16, pady=(0, 6))
        for name in self.TAB_NAMES:
            self.tabs.add(name)
        # every stat tab gets exactly one scroll sheet; cards render into it
        # directly (StatTab never creates its own scrollable anymore)
        self._sheets = {}
        for name in ("CPU", "Mainboard", "Memory", "SPD", "Graphics",
                     "Storage", "System", "About", "Sensors"):
            sheet = ctk.CTkScrollableFrame(self.tabs.tab(name),
                                           fg_color="transparent")
            sheet.pack(fill="both", expand=True)
            slick_scrollbar(sheet)
            self._sheets[name] = sheet
        self._fit_tabs()  # fixed tab-bar size, applied once
        self._scroll_pos = {}   # R23: remembered yview fraction per tab
        self._last_tab = None
        self._live_graphs = {}  # tab -> (canvas, hist_attr, color) mini live graphs

        # R1: global search overlay (Ctrl+F) - pack on demand, above the tabs
        self.search_frame = ctk.CTkFrame(self, corner_radius=8, border_width=1)
        self.search_entry = ctk.CTkEntry(self.search_frame, width=320,
                                         placeholder_text="Search all tabs... (Esc closes)")
        self.search_entry.pack(side="left", padx=8, pady=8)
        self.search_entry.bind("<Return>", self._search_jump)
        self.search_entry.bind("<Escape>", lambda e: self._close_search())
        self.search_entry.bind("<KeyRelease>", lambda e: self._do_search())
        self.search_list = tk.Listbox(self.search_frame, width=70, height=10,
                                      activestyle="none")
        self.search_list.pack(side="left", fill="both", expand=True, padx=(0, 8), pady=8)
        self.search_list.bind("<Double-Button-1>", self._search_jump)
        self.search_list.bind("<Return>", self._search_jump)
        self._search_matches = []

        self.status_var = tk.StringVar(value="")
        status = ctk.CTkFrame(self, fg_color="transparent")
        status.pack(fill="x", padx=16, pady=(0, 8))
        self.status_lbl = ctk.CTkLabel(status, textvariable=self.status_var, anchor="w",
                                       font=ctk.CTkFont(size=11),
                                       text_color=("gray30", "gray70"))
        self.status_lbl.pack(side="left")
        # L28: double-click the status bar copies the report
        _sl = _click_target(self.status_lbl)
        try:
            _sl.bind("<Double-Button-1>", lambda e: self._copy_report(), add="+")
            # R34: single click cycles the color theme (debounced so a
            # double-click copies the report instead of also cycling twice)
            _sl.bind("<Button-1>", self._status_click, add="+")
        except Exception:
            pass

        self.sensors = SensorsTab(self._page("Sensors"))
        self.sensors._poll_ms = self._update_ms
        self.sensors.pack(fill="both", expand=True)
        self.processes = ProcessesTab(self.tabs.tab("Processes"))
        self.processes.pack(fill="both", expand=True)
        self.benchmark = BenchmarkTab(self.tabs.tab("Benchmark"))
        self.benchmark.pack(fill="both", expand=True)
        self.network = NetworkTab(self.tabs.tab("Network"))
        self.network.pack(fill="both", expand=True)
        self._secondary_buttons = [self.benchmark.run_btn, self.processes.sort_btn,
                                   self.processes.rescan_btn, self.processes.scan_btn]

        self._populate_about()
        if self._data.get("cpu"):
            self._populate_static(self._data)
        else:
            self._loading = ctk.CTkLabel(self._page("CPU"),
                                         text="Reading hardware info...",
                                         font=ctk.CTkFont(size=14))
            self._loading.pack(padx=16, pady=16)
        # restore persisted per-tab settings
        bh = self._cfg.get("bench_hist")
        if isinstance(bh, list) and bh:  # R11 prefill
            try:
                self.benchmark._hist_var.set("\n".join(
                    f"{h['when']}  single {h['single']:,}  multi {h['multi']:,}  "
                    f"mem {h['mem_mbs']:,.0f} MB/s  disk {h['disk_mbs']:,.0f} MB/s"
                    for h in bh[:5]))
            except Exception:
                pass
        bl = self._cfg.get("bench_last")
        if isinstance(bl, dict):
            try:  # L9: prefill benchmark tab with the last saved results
                self.benchmark.single_var.set(f"{bl.get('single', 0):,} ops (last)")
                self.benchmark.multi_var.set(f"{bl.get('multi', 0):,} ops (last)")
                self.benchmark.mem_var.set(f"{bl.get('mem_mbs', 0):,.0f} MB/s (last)")
                self.benchmark.disk_var.set(f"{bl.get('disk_mbs', 0):,.0f} MB/s (last)")
            except Exception:
                pass
        if self._cfg.get("sort_by") in ("cpu", "ram"):
            try:
                self.processes._sort_col(self._cfg["sort_by"])
            except Exception:
                pass
        # pause live polling while the window is minimized/hidden
        self.sensors._paused = False
        self.bind("<Unmap>", self._on_unmap)
        self.bind("<Map>", self._on_map)
        # system tray icon + minimize-to-tray (best-effort, ctypes only)
        self._tray = None
        self._gauges = []
        if self._cfg.get("tray", True):
            try:
                self._tray = TrayIcon(self)
            except Exception:
                self._tray = None
            # live CPU/RAM load gauges as extra tray icons (bundled .ico files)
            for uid, key in ((2, "cpu"), (3, "ram")):
                try:
                    self._gauges.append((key, GaugeIcon(self, uid, key.upper())))
                except Exception:
                    pass
            # tray icons are visible from startup, not only when minimized
            try:
                if self._tray is not None:
                    self._tray.show()
                for _, gg in self._gauges:
                    gg.show()
            except Exception:
                pass
        self.protocol("WM_DELETE_WINDOW",
                      self._on_close_request)  # L21: may hide to tray
        if self._cfg.get("topmost"):
            try:
                self.attributes("-topmost", True)  # R5 restore
            except Exception:
                pass
        if self._cfg.get("start_minimized"):  # R4
            try:
                self.withdraw()
                self.sensors._paused = True
                if self._tray is not None:
                    self._tray.show()
                for _, gg in self._gauges:
                    gg.show()
            except Exception:
                pass
        # L4: follow the theme on the native title bar (DWM)
        self._dwm_titlebar()
        self.after(300, self._dwm_titlebar)
        self.bind("<Control-e>", lambda e: self._export())
        self.bind("<Control-r>", lambda e: self._refresh())
        self.bind("<F5>", lambda e: self._refresh())
        # L5: Ctrl+Shift+C copies the report as JSON, Ctrl+Q quits
        self.bind("<Control-Shift-C>", lambda e: self._copy_json())
        # R1: Ctrl+F opens the global search overlay
        self.bind("<Control-f>", lambda e: self._open_search())
        # R2: Left/Right arrows switch tabs
        self.bind("<Left>", lambda e: self._step_tab(-1))
        self.bind("<Right>", lambda e: self._step_tab(1))
        # R3: Ctrl+Tab cycles tabs
        self.bind("<Control-Tab>", lambda e: self._step_tab(1))
        # R5: Ctrl+Shift+T toggles always-on-top
        self.bind("<Control-Shift-T>", lambda e: self._toggle_topmost())
        # R27: Ctrl+Space toggles live polling pause
        self.bind("<Control-space>", lambda e: self._toggle_pause())
        # R33: F1 opens About
        self.bind("<F1>", lambda e: self.tabs.set("About"))
        # L20: Ctrl+Shift+1/2/3 - bind both the digit and its shifted keysym
        # (Shift+1 is '!' on US layouts, so <Control-Shift-1> alone never fires)
        for i, (tname, shifted) in enumerate((("Midnight", "exclam"), ("Sunset", "at"), ("Porcelain", "numbersign"))):
            self.bind(f"<Control-Shift-{i + 1}>", lambda e, t=tname: self._set_theme(t))
            self.bind(f"<Control-Shift-{shifted}>", lambda e, t=tname: self._set_theme(t))
        self.bind("<Control-q>", lambda e: self._on_close())
        # L2: mouse wheel over the tab bar switches tabs (CTk widgets refuse
        # .bind, so use a guarded global handler that checks the pointer row)
        self.bind_all("<MouseWheel>", self._global_wheel, add="+")
        self.bind_all("<Button-4>", self._global_wheel, add="+")
        self.bind_all("<Button-5>", self._global_wheel, add="+")

    def _fit_tabs(self):
        """One fixed compact tab-bar size - switching sizes on resize/theme
        change made the buttons visibly grow and shrink, so don't."""
        try:
            seg = self.tabs._segmented_button
            seg.configure(height=36)
            for b in seg._buttons_dict.values():
                b.configure(font=ctk.CTkFont(size=12, weight="bold"), height=30)
        except Exception:
            pass

    def _add_live_graph(self, tab, hist_attr, title):
        """Small live history graph pinned to the bottom of a stat tab,
        fed from the Sensors tab's shared history deques (no new threads)."""
        page = self._page(tab)
        f = ctk.CTkFrame(page, corner_radius=8, border_width=1, height=112)
        f.pack(side="bottom", fill="x", padx=6, pady=6)
        f.pack_propagate(False)
        ctk.CTkLabel(f, text=title, anchor="w",
                     font=ctk.CTkFont(size=11, weight="bold"),
                     text_color=accent_color()).pack(anchor="w", padx=12, pady=(6, 0))
        cv = tk.Canvas(f, height=78, bg=THEMES[DEFAULT_THEME][2], highlightthickness=0)
        cv.pack(fill="x", padx=12, pady=(2, 8))
        color = _GRAPH_STYLE["cpu"] if hist_attr == "cpu_hist" else _GRAPH_STYLE["ram"]
        self._live_graphs[tab] = (cv, hist_attr, color)

    def _draw_live_graphs(self):
        visible = self.tabs.get()
        for tab, (cv, hist_attr, color) in list(getattr(self, "_live_graphs", {}).items()):
            try:
                if tab != visible or not cv.winfo_exists():
                    continue
                hist = getattr(self.sensors, hist_attr)
                sig = (len(hist), hist[-1] if hist else None)
                if sig == getattr(cv, "_sig", None):
                    continue
                cv._sig = sig
                cv.delete("all")
                w = max(cv.winfo_width(), 100)
                h = max(cv.winfo_height(), 40)
                if len(hist) >= 2:
                    coords = []
                    for i, v in enumerate(hist):
                        x = 4 + (w - 8) * i / 59.0
                        y = 4 + (h - 8) * (1 - max(0.0, min(100.0, v)) / 100.0)
                        coords.extend((x, y))
                    cv.create_line(*coords, fill=color, width=2)
                if hist:
                    cv.create_text(6, 4, anchor="nw", fill=color,
                                   text=f"{hist[-1]:.0f}%", font=("TkDefaultFont", 8))
            except Exception:
                pass

    def _page(self, name):
        """The scroll sheet of a stat tab (falls back to the raw tab page)."""
        return self._sheets.get(name, self.tabs.tab(name))

    def _on_unmap(self, e=None):
        try:
            if self.state() == "iconic":
                self.sensors._paused = True
                if self._tray is not None:
                    self.withdraw()
                    self._tray.show()
                for _, gg in self._gauges:
                    gg.show()
        except Exception:
            pass

    def _on_map(self, e=None):
        try:
            self.sensors._paused = False
            # tray icons stay visible after a restore from tray
        except Exception:
            pass

    def _restore_from_tray(self):
        try:
            self.deiconify()
            self.lift()
        except Exception:
            pass

    def _dwm_titlebar(self):
        """L4: dark native title bar in dark themes (Windows 10 1809+).
        Polled every 300ms but only calls DWM when the mode changed."""
        try:
            import ctypes
            dark = 1 if ctk.get_appearance_mode() == "Dark" else 0
            if getattr(self, "_dwm_dark", None) != dark:
                self._dwm_dark = dark
                hwnd = int(self.frame(), 16) if hasattr(self, "frame") else self.winfo_id()
                ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    hwnd, 20, ctypes.byref(ctypes.c_int(dark)), ctypes.sizeof(ctypes.c_int))
        except Exception:
            pass

    def _on_close_request(self):
        # L21: with "close_to_tray": true the X button minimizes to tray
        if self._cfg.get("close_to_tray", False):
            try:
                self.sensors._paused = True
                if self._tray is not None:
                    self.withdraw()
                    self._tray.show()
                for _, gg in self._gauges:
                    gg.show()
                    return
            except Exception:
                pass
        self._on_close()

    def _on_close(self):
        self._config["geometry"] = self.geometry()
        try:
            self._config["maximized"] = self.state() == "zoomed"  # L16
        except Exception:
            pass
        try:
            self._config["tab"] = self.tabs.get()
        except Exception:
            pass
        save_config(self._config)
        try:
            if self._tray is not None:
                self._tray.hide()
                for _, gg in getattr(self, "_gauges", []):
                    gg.hide()
        except Exception:
            pass
        self.destroy()

    def _load_static_async(self):
        """Collect hardware info off the UI thread so the window opens instantly.

        COM must be initialized in every thread that touches WMI via pywin32.
        tkinter is not thread-safe, so the result is handed to the main thread
        via _pending_static and picked up in _tick().
        """
        import pythoncom
        pythoncom.CoInitialize()
        try:
            data = collect_static()
        except Exception:
            data = {"cpu": [("Error", "could not read hardware info")],
                    "mainboard": [], "memory": [], "spd": [], "graphics": []}
        finally:
            pythoncom.CoUninitialize()
        self._pending_static = data

    def _apply_secondary_styles(self):
        """Content buttons (benchmark run, sort) stay neutral in dark themes -
        only Refresh / Copy report / Export report keep the accent there.
        Applied directly (not via the retheme walk) so hidden tabs are covered."""
        cols = secondary_button_colors()
        if cols is None:
            theme = ctk.ThemeManager.theme
            spec = theme.get("CTkButton", {})
            dark = ctk.get_appearance_mode() == "Dark"
            idx = 1 if dark else 0
            def pick(v, d):
                if isinstance(v, list) and len(v) == 2:
                    return v[idx]
                return v if v is not None else d
            cols = {
                "fg_color": pick(spec.get("fg_color"), "#0E9F8A"),
                "hover_color": pick(spec.get("hover_color"), "#0B8271"),
                "text_color": pick(spec.get("text_color"), "#FFFFFF"),
                "border_color": pick(spec.get("border_color"), "#C9CFDA"),
            }
        for b in getattr(self, "_secondary_buttons", []):
            try:
                b.configure(**cols)
            except Exception:
                pass

    def _retheme_dirty_tab(self, frame):
        dirty = getattr(self, "_dirty_tabs", None)
        if dirty and frame in dirty:
            dirty.discard(frame)
            retheme_widget_tree(frame)
            self._apply_secondary_styles()
            clear_stuck_hover(frame)

    def _on_tab_change(self):
        # R23: save the outgoing tab's scroll position, restore the new one
        prev = getattr(self, "_last_tab", None)
        if prev and prev in self._sheets:
            try:
                self._scroll_pos[prev] = self._sheets[prev]._scrollbar.get()[0]
            except Exception:
                pass
        self._last_tab = self.tabs.get()
        # user clicked a tab (CTkTabview invokes the command without arguments)
        self._retheme_dirty_tab(self.tabs.tab(self.tabs.get()))
        self.title(f"{APP_TITLE} v{APP_VERSION} - {self.tabs.get()}")  # L3
        cur = self.tabs.get()
        frac = self._scroll_pos.get(cur)
        if frac is not None and cur in self._sheets:
            def _restore(s=self._sheets[cur], f=frac):
                try:
                    s.yview_moveto(f)
                except Exception:
                    try:
                        s._scrollbar.set(f, min(1.0, f + 0.5))
                    except Exception:
                        pass
            self.after(60, _restore)

    _SEARCH_SOURCES = (("CPU", "cpu"), ("Mainboard", "mainboard"), ("Memory", "memory"),
                       ("System", "system"), ("About", None))

    def _open_search(self):
        if not self.search_frame.winfo_ismapped():
            self.search_frame.pack(fill="x", padx=16, pady=(0, 4),
                                   after=self.header_ref)
        self.search_entry.focus_set()
        self._do_search()

    def _close_search(self):
        if self.search_frame.winfo_ismapped():
            self.search_frame.pack_forget()

    def _do_search(self):
        q = self.search_entry.get().strip().lower()
        self.search_list.delete(0, "end")
        self._search_matches = []
        if len(q) < 2:
            return
        data = self._data or {}
        def rows_of(key):
            v = data.get(key)
            if key == "spd" or key in ("graphics",):
                return [r for grp in (v or []) for r in grp if r]
            if key == "network":
                return [r for a in (v or []) for r in a if r]
            if key in ("storage_disks", "storage_parts"):
                return [r for grp in (v or []) for r in grp if r]
            return v or []
        for tab, key in self._SEARCH_SOURCES:
            for label, value in rows_of(key):
                if label == SEC:
                    continue
                if q in str(label).lower() or q in str(value).lower():
                    self._search_matches.append((tab, label, value))
        for tab, label, value in self._search_matches[:100]:
            self.search_list.insert("end", f"[{tab}] {label}: {value}")

    def _search_jump(self, e=None):
        sel = self.search_list.curselection()
        if sel and sel[0] < len(self._search_matches):
            tab = self._search_matches[sel[0]][0]
            self._close_search()
            self.tabs.set(tab)

    def _step_tab(self, delta):
        cur = self.TAB_NAMES.index(self.tabs.get())
        self._jump_tab((cur + delta) % len(self.TAB_NAMES))

    def _toggle_topmost(self):
        # R5: always-on-top, persisted
        cur = bool(self.attributes("-topmost"))
        self.attributes("-topmost", not cur)
        self._config["topmost"] = not cur
        save_config(self._config)

    def _toggle_pause(self):
        # R27: manual polling pause/resume (also automatic on minimize)
        self.sensors._paused = not getattr(self.sensors, "_paused", False)
        self.status_var.set("polling paused" if self.sensors._paused else "polling resumed")

    def _jump_tab(self, idx):
        if 0 <= idx < len(self.TAB_NAMES):
            self.tabs.set(self.TAB_NAMES[idx])

    def _global_wheel(self, e):
        try:
            seg = self.tabs._segmented_button
            delta = getattr(e, "delta", 0) or (120 if e.num == 4 else -120)
            if seg.winfo_ismapped() and seg.winfo_rooty() <= e.y_root <= seg.winfo_rooty() + seg.winfo_height():
                self._wheel_tab(type("E", (), {"delta": delta})())
        except Exception:
            pass

    def _wheel_tab(self, e):
        cur = self.TAB_NAMES.index(self.tabs.get())
        self._jump_tab((cur + (1 if e.delta > 0 else -1)) % len(self.TAB_NAMES))

    def _status_click(self, e=None):
        """Single click on the status bar -> cycle theme, unless it's the first
        half of a double-click (which copies the report via L28)."""
        pending = getattr(self, "_status_click_after", None)
        if pending:
            try:
                self.after_cancel(pending)
            except Exception:
                pass
            self._status_click_after = None
            return
        self._status_click_after = self.after(280, self._cycle_theme_deferred)

    def _cycle_theme_deferred(self):
        self._status_click_after = None
        self._cycle_theme()

    def _cycle_theme(self):
        """R34: advance to the next theme (status-bar click)."""
        order = [n for n in ("Midnight", "Sunset", "Porcelain") if n in THEMES]
        if not order:
            return
        try:
            nxt = order[(order.index(self._theme) + 1) % len(order)]
        except ValueError:
            nxt = order[0]
        self._set_theme(nxt)

    def _set_theme(self, name):
        if name not in THEMES:
            return
        if name == self._theme:
            # re-selecting the active theme still needs hover cleanup
            clear_stuck_hover(self)
            self.after(250, lambda: clear_stuck_hover(self))
            return
        self._theme = name
        json_path, mode, canvas_bg, accent, cpu_c, ram_c = THEMES[name]
        self._config["theme"] = name
        save_config(self._config)
        try:
            ctk.set_default_color_theme(resource_path(json_path))
        except Exception:
            ctk.set_default_color_theme("blue")
        # CTk resolves theme colors only at widget creation, so re-apply the
        # new theme to the existing tree in place. Set the appearance mode
        # directly on the tracker: ctk.set_appearance_mode() would trigger a
        # reconfigure of every widget (over a second), which the walk below
        # already does with the correct colors.
        tracker = ctk.AppearanceModeTracker
        tracker.appearance_mode_set_by = "user"
        tracker.appearance_mode = 1 if mode == "dark" else 0
        self._dirty_tabs = set()
        retheme_widget_tree(self, tabview=self.tabs, dirty=self._dirty_tabs)
        self._apply_secondary_styles()
        clear_stuck_hover(self)
        # real Enter events can land just AFTER the switch (queued behind the
        # retheme work) and re-stick hover on widgets the mouse crossed -
        # clear again once the event queue has drained
        self.after(250, lambda: clear_stuck_hover(self))
        self.theme_menu.set(name)
        if mode == "light":
            _GRAPH_STYLE.update(grid="#D5DAE3", text="#9AA0AE", cpu=cpu_c, ram=ram_c,
                                 gpu="#B8860B")
        else:
            _GRAPH_STYLE.update(grid="#2A3347" if name == "Midnight" else "#54303A",
                                text="#8A94AC" if name == "Midnight" else "#C9A8A0",
                                cpu=cpu_c, ram=ram_c,
                                gpu="#FFD166" if name == "Midnight" else "#FFB27A")
        self.sensors.graph_canvas.configure(bg=canvas_bg)
        try:
            self.sensors._draw_graph()
        except Exception:
            pass

    def _clear_tab(self, name):
        return clear_sheet(self._page(name))

    def _populate_static(self, data):
        self._data = data
        for name in ("CPU", "Mainboard", "Memory"):
            self._clear_tab(name)
        StatTab(self._page("CPU"), data["cpu"]).pack(fill="both", expand=True)
        StatTab(self._page("Mainboard"), data["mainboard"], columns=2).pack(fill="both", expand=True)
        StatTab(self._page("Memory"), data["memory"], columns=2).pack(fill="both", expand=True)
        self._add_live_graph("CPU", "cpu_hist", "CPU load (last 60 s)")
        self._add_live_graph("Memory", "ram_hist", "Memory usage (last 60 s)")

        spd_tab = self._page("SPD")
        clear_sheet(spd_tab)
        if data["spd"]:
            for i, stick in enumerate(data["spd"]):
                slot = next((v for k, v in stick if k == "Slot"), "")
                StatTab(spd_tab, stick, columns=2,
                        title=f"DIMM {i} - {slot}").grid(
                    row=i, column=0, sticky="nsew", padx=6, pady=6)
                inner_grid_weight(spd_tab, i, "row")
            inner_grid_weight(spd_tab, 0, "column")
        else:
            ctk.CTkLabel(spd_tab, text="No memory modules detected on this system.").pack(padx=16, pady=16)

        gfx_tab = self._page("Graphics")
        clear_sheet(gfx_tab)
        if data["graphics"]:
            for i, gpu in enumerate(data["graphics"]):
                name = next((v for k, v in gpu if k == "Name"), "")
                StatTab(gfx_tab, gpu, columns=2,
                        title=f"GPU {i} - {name}").grid(
                    row=i, column=0, sticky="nsew", padx=6, pady=6)
                inner_grid_weight(gfx_tab, i, "row")
            inner_grid_weight(gfx_tab, 0, "column")
        else:
            ctk.CTkLabel(gfx_tab, text="No graphics adapter detected (common in VMs).").pack(padx=16, pady=16)

        sto_tab = self._page("Storage")
        clear_sheet(sto_tab)
        if data.get("storage_disks"):
            for i, disk in enumerate(data["storage_disks"]):
                model = next((v for k, v in disk if k == "Model"), "")
                StatTab(sto_tab, disk, columns=2,
                        title=f"Disk {i} - {model}").grid(
                    row=i, column=0, sticky="nsew", padx=6, pady=6)
                inner_grid_weight(sto_tab, i, "row")
            base_row = len(data["storage_disks"])
            if data.get("storage_parts"):
                r = base_row
                for j, part in enumerate(data["storage_parts"]):
                    drive = next((v for k, v in part if k == "Drive"), "")
                    StatTab(sto_tab, part, columns=2,
                            title=f"Volume {drive}").grid(
                        row=r, column=0, sticky="nsew", padx=6, pady=6)
                    inner_grid_weight(sto_tab, r, "row")
                    r += 1
            inner_grid_weight(sto_tab, 0, "column")
        elif not data.get("storage_parts"):
            ctk.CTkLabel(sto_tab, text="No storage devices detected.").pack(padx=16, pady=16)
        else:
            r = 0
            for part in data["storage_parts"]:
                drive = next((v for k, v in part if k == "Drive"), "")
                StatTab(sto_tab, part, columns=2,
                        title=f"Volume {drive}").grid(
                    row=r, column=0, sticky="nsew", padx=6, pady=6)
                inner_grid_weight(sto_tab, r, "row")
                inner_grid_weight(sto_tab, 0, "column")
                r += 1

        self.network.populate(data.get("network", []))

        sys_tab = self._page("System")
        clear_sheet(sys_tab)
        StatTab(sys_tab, data.get("system", []), columns=2).pack(fill="both", expand=True)

    def _populate_about(self):
        self._clear_tab("About")
        about_rows = [
            ("Application", f"{APP_TITLE} v{APP_VERSION}"),
            ("Runtime", f"Python {sys.version.split()[0]}"),
            ("Platform", sys.platform),
            ("Works on", "Windows 10/11, x64 / ARM64 / x86"),
            ("Tip", "Run as administrator for the most complete data"),
            ("Config file", config_path()),  # L27
            ("App data folder", app_data_dir()),
            ("Self-test", "Run 'PCStats.exe --selftest' for JSON measurements (set \"selftest_dump\": true in config.json to also write pcstats-selftest.txt)"),
            ("Hotkeys", "Ctrl+F search · Left/Right, Ctrl+Tab or mouse wheel switch tabs · Ctrl+Shift+1/2/3 theme · Ctrl+Space pause polling · Ctrl+Shift+T always-on-top · Ctrl+R or F5 refresh · Ctrl+E export · Ctrl+Shift+C copy JSON · Ctrl+Q quit · F1 About · Esc closes search"),  # R37
            ("Mouse", "Double-click any stat value copies it · right-click the history graph clears it · click status bar cycles theme, double-click copies report · tray: left-click restore, right-click menu"),  # UX affordances
        ]
        # L14: repo link row + open config folder button
        about_rows.append(("Source", "github.com/orges-eng/pcstats"))
        about_rows.append(("Running from", getattr(sys, "executable", "?")
                           + (" (frozen exe)" if getattr(sys, "frozen", False) else " (source)")))  # R14
        StatTab(self._page("About"), about_rows, columns=2).pack(fill="both", expand=True)
        links = ctk.CTkFrame(self._page("About"), fg_color="transparent")
        links.pack(fill="x", padx=16, pady=(0, 12))
        def _open_cfg(_e=None):
            try:
                os.startfile(os.path.dirname(config_path()))
            except Exception:
                pass
        b = ctk.CTkButton(links, text="Open config folder", width=150, height=28,
                          command=_open_cfg)
        b._pcstats_secondary = True
        b.pack(side="left", padx=(0, 8))
        # R15: copy version info
        def _copy_ver():
            try:
                self.clipboard_clear()
                self.clipboard_append(f"{APP_TITLE} v{APP_VERSION} - {sys.platform} - Python {sys.version.split()[0]}")
            except Exception:
                pass
        b2 = ctk.CTkButton(links, text="Copy version info", width=150, height=28,
                           command=_copy_ver)
        b2._pcstats_secondary = True
        b2.pack(side="left", padx=(0, 8))
        # R16: open the error log if one exists
        if os.path.exists(error_log_path()):
            def _open_log(_e=None):
                try:
                    os.startfile(error_log_path())
                except Exception:
                    pass
            b3 = ctk.CTkButton(links, text="Open error log", width=150, height=28,
                               command=_open_log)
            b3._pcstats_secondary = True
            b3.pack(side="left", padx=(0, 8))

    def _refresh(self):
        if getattr(self, "_refresh_running", False):
            return
        self._refresh_running = True
        self.refresh_btn.configure(state="disabled", text="Reading...")
        def _work():
            # plain attribute writes only - never call tk from a worker thread
            try:
                self._pending_static = collect_static()
                self._refresh_err = None
            except Exception as e:
                self._refresh_err = str(e)
            self._refresh_running = False
        threading.Thread(target=_work, daemon=True).start()

    def _report_text(self, bench=None):
        # bench: pre-read (status, single, multi, mem, disk) tuple - tk vars
        # must be read on the UI thread, so worker callers pass them in
        sensors = gather_sensor_snapshot()
        text = build_report_text(self._data, sensors)
        # L15: append the current config (theme, update_ms, toggles)
        text += "\n== CONFIG ==\n"
        for k in sorted(self._config):
            text += f"  {k}: {self._config[k]}\n"
        if bench is None:
            b = self.benchmark
            bench = (b.status_var.get(), b.single_var.get(), b.multi_var.get(),
                     b.mem_var.get(), b.disk_var.get())
        if bench[0] == "done":
            text += ("\n== BENCHMARK ==\n"
                     f"  cpu single-thread: {bench[1]}\n"
                     f"  cpu multi-thread:  {bench[2]}\n"
                     f"  memory bandwidth:  {bench[3]}\n"
                     f"  disk seq. read:    {bench[4]}\n")
        return text

    def _copy_json(self):
        try:
            import json
            payload = json.dumps({"static": self._data,
                                  "sensors": gather_sensor_snapshot()},
                                 indent=2, default=str)
            self.clipboard_clear()
            self.clipboard_append(payload)
            self.status_var.set("JSON report copied to clipboard")
        except Exception as e:
            messagebox.showerror("Copy failed", str(e))

    def _bench_snapshot(self):
        """Read the benchmark tk vars - call on the UI thread only."""
        b = self.benchmark
        return (b.status_var.get(), b.single_var.get(), b.multi_var.get(),
                b.mem_var.get(), b.disk_var.get())

    def _copy_report(self):
        if getattr(self, "_report_running", False):
            return
        self._report_running = True
        bench_ui = self._bench_snapshot()  # UI thread: tk vars
        def _work():
            try:
                self._pending_clip = self._report_text(bench_ui)

                self._report_err = None
            except Exception as e:
                self._report_err = str(e)
                self._pending_clip = None
            self._report_running = False
        threading.Thread(target=_work, daemon=True).start()

    def _export(self):
        try:
            text = self._report_text()
            path = filedialog.asksaveasfilename(
                defaultextension=".txt",
                filetypes=[("Text report", "*.txt"), ("JSON", "*.json"),
                           ("HTML report", "*.html")],
                initialfile="pcstats-report-"
                          + __import__("datetime").datetime.now().strftime("%Y%m%d-%H%M%S")
                          + ".txt",  # L17
                title="Export hardware report",
            )
            if path:
                import json
                if path.lower().endswith(".json"):
                    payload = json.dumps({"static": self._data, "sensors": sensors}, indent=2, default=str)
                elif path.lower().endswith(".html"):
                    payload = build_report_html(self._data, sensors)
                else:
                    payload = text
                with open(path, "w", encoding="utf-8") as f:
                    f.write(payload)
                # R26: put the saved path on the clipboard + status bar
                try:
                    self.clipboard_clear()
                    self.clipboard_append(path)
                    if hasattr(self, "status_var"):
                        self.status_var.set(f"exported: {path}")
                except Exception:
                    pass
                if self._config.get("dump_report", False):
                    # opt-in: also drop a copy next to the exe (off by default
                    # so exports don't litter the PC with report files)
                    with open(os.path.join(app_data_dir(), "pcstats-report.txt"), "w", encoding="utf-8") as f:
                        f.write(text)
                messagebox.showinfo("Export complete", f"Report saved to:\n{path}")
        except Exception as e:
            messagebox.showerror("Export failed", str(e))

    def _tick(self):
        # backstop for hidden tabs skipped during a theme switch: retheme a
        # dirty tab as soon as it becomes visible (programmatic tabs.set() does
        # not fire the tabview command, and <Map> is unreliable on CTk frames)
        dirty = getattr(self, "_dirty_tabs", None)
        if dirty:
            for f in list(dirty):
                try:
                    if f.winfo_exists() and f.winfo_ismapped():
                        self._retheme_dirty_tab(f)
                except Exception:
                    dirty.discard(f)
        if self._pending_static is not None:
            data, self._pending_static = self._pending_static, None
            try:
                self._populate_static(data)
                self.sensors._temps = data.get("temps") or []
            except Exception:
                pass
            try:
                self.refresh_btn.configure(state="normal", text="Refresh")
            except Exception:
                pass
            err = getattr(self, "_refresh_err", None)
            if err:
                self._refresh_err = None
                messagebox.showerror("Refresh failed", err)
        if getattr(self, "_pending_clip", None) is not None:
            text, self._pending_clip = self._pending_clip, None
            try:
                self.clipboard_clear()
                self.clipboard_append(text)
                self.copy_btn.configure(text="Copied!")
                self.after(1500, lambda: self.copy_btn.configure(text="Copy report"))
            except Exception:
                pass
        if getattr(self, "_report_err", None):
            e, self._report_err = self._report_err, None
            messagebox.showerror("Copy failed", e)
        visible = self.tabs.get()
        try:
            timed("ui.sensors_update", lambda: self.sensors.update(draw_graph=(visible == "Sensors")))
        except Exception:
            pass
        try:
            # only pay for the process scan while its tab is visible (or a
            # finished result is waiting to be applied)
            if visible == "Processes" or getattr(self.processes, "_result", None) is not None:
                timed("ui.processes_update", self.processes.update)
        except Exception:
            pass
        try:
            timed("ui.benchmark_poll", self.benchmark.poll)
        except Exception:
            pass
        try:
            if visible == "Network" or visible == "Sensors":
                timed("ui.network_update", self.network.update)
        except Exception:
            pass
        try:
            self._draw_live_graphs()
        except Exception:
            pass
        if not hasattr(self, "_tick_count"):
            self._tick_count = 0
        self._tick_count += 1
        if self._tick_count % 5 == 0:  # status bar text only every 5th tick
            import datetime
            alert = ""
            try:
                limit = float(self._config.get("alert_temp_c", 80))
                tmax = max(self.sensors._temps) if self.sensors._temps else None
                if tmax is not None and tmax >= limit:
                    alert = f"  |  HIGH TEMP {tmax:.0f} C!"
                    # R29: flag it in the window title too
                    self.title(f"{APP_TITLE} v{APP_VERSION} - {self.tabs.get()}"
                               f"  [{tmax:.0f} C!]")
            except Exception:
                pass
            tmax = max(self.sensors._temps) if self.sensors._temps else None
            gu = (self.sensors._snapshot or {}).get("gpu_util")
            extra = f"  |  {tmax:.0f} C" if tmax is not None else ""
            pc = (self.sensors._snapshot or {}).get("procs")  # R8
            if pc is not None:
                extra += f"  |  {pc} procs"
            extra += f"  |  GPU {gu:.0f}%" if gu is not None else ""
            self.status_var.set(
                f"v{APP_VERSION}  |  theme: {self._theme}  |  updated "
                + datetime.datetime.now().strftime("%H:%M:%S") + extra
                + "  |  Ctrl+R refresh, Ctrl+E export" + alert)
            if self._tray is not None:  # L19
                g = (self.sensors._snapshot or {})
                cpu = g.get("total")
                g_cpu = cpu if cpu is not None else 0.0
                g_mem = g.get("mem_percent") or 0.0
                tip = f"{APP_TITLE} v{APP_VERSION}"
                if cpu is not None:
                    tip += f" - CPU {cpu:.0f}%"
                if tmax is not None:
                    tip += f" - {tmax:.0f} C"
                self._tray.update_tip(tip)
                # live CPU/RAM tray gauges
                for key, gg in getattr(self, "_gauges", []):
                    gg.set_level(g_cpu if key == "cpu" else g_mem, key)
        self.after(self._update_ms, self._tick)


def gather_sensor_snapshot(prime=False):
    """One-shot sensor readings. prime=True waits 1s so CPU% is meaningful."""
    if prime:
        psutil.cpu_percent(percpu=True)
        time.sleep(1.0)
    freq = timed("psutil.cpu_freq", psutil.cpu_freq)
    disk_io = timed("psutil.disk_io", psutil.disk_io_counters)
    return {
        "cpu_percent_total": round(timed("psutil.cpu_percent", psutil.cpu_percent), 1),
        "cpu_percent_per_core": timed("psutil.cpu_percent_percpu", lambda: psutil.cpu_percent(percpu=True)),
        "cpu_freq_mhz": freq.current if freq else None,
        "memory": timed("psutil.virtual_memory", psutil.virtual_memory)._asdict(),
        "disk_io": disk_io._asdict() if disk_io else None,
        "net_io": timed("psutil.net_io", psutil.net_io_counters)._asdict(),
        "temperatures_c": timed("sensors.temperatures", read_temperatures),
        "battery": timed("sensors.battery", read_battery),
        "gpu_utilization_percent": timed("gpu.nvml", read_gpu_utilization),
        "gpu_memory_used_mb": timed("gpu.nvml.mem", read_gpu_memory),  # R28
        "fans_rpm": timed("sensors.fans", read_fans),
        "voltages": timed("sensors.voltages", read_voltages),
        "uptime_seconds": round(time.time() - psutil.boot_time()),
        "process_count": len(timed("psutil.pids", psutil.pids)),
    }


def build_report_text(data, sensors):
    """Human-readable hardware report from collected static + sensor data."""
    import datetime

    lines = [
        f"{APP_TITLE} v{APP_VERSION} - hardware report",
        f"Generated: {datetime.datetime.now().isoformat(timespec='seconds')}",
        "",
    ]
    def emit_rows(rows, indent="  "):
        for k, v in rows:
            if k == SEC:
                lines.append(f"{indent}-- {v} --")
            else:
                lines.append(f"{indent}{k}: {v}")

    for tab, key in (("CPU", "cpu"), ("MAINBOARD", "mainboard"), ("MEMORY", "memory")):
        lines.append(f"== {tab} ==")
        emit_rows(data.get(key, []))
        lines.append("")
    lines.append("== SPD (memory modules) ==")
    for i, stick in enumerate(data.get("spd", []), 1):
        lines.append(f"  DIMM {i}:")
        emit_rows(stick, "    ")
    lines.append("")
    lines.append("== GRAPHICS ==")
    for i, gpu in enumerate(data.get("graphics", []), 1):
        lines.append(f"  GPU {i}:")
        emit_rows(gpu, "    ")
    lines.append("")
    lines.append("== STORAGE ==")
    for i, disk in enumerate(data.get("storage_disks", []), 1):
        lines.append(f"  Disk {i}:")
        emit_rows(disk, "    ")
    for part in data.get("storage_parts", []):
        drive = next((v for k, v in part if k == "Drive"), "")
        lines.append(f"  Volume {drive}:")
        emit_rows(part, "    ")
    lines.append("")
    lines.append("== NETWORK ==")
    for i, adapter in enumerate(data.get("network", []), 1):
        lines.append(f"  Adapter {i}:")
        emit_rows(adapter, "    ")
    lines.append("")
    lines.append("== SYSTEM ==")
    emit_rows(data.get("system", []))
    lines.append("")
    lines.append("== SENSORS (snapshot) ==")
    for k, v in sensors.items():
        lines.append(f"  {k}: {v}")
    return "\n".join(lines)


def build_report_html(data, sensors):
    """Simple styled HTML version of the hardware report."""
    import datetime
    import html

    def esc(v):
        return html.escape(str(v))

    def table(rows):
        parts = []
        for k, v in rows:
            if k == SEC:
                parts.append(f"<tr><th colspan='2' class='sec'>{esc(v)}</th></tr>")
            else:
                parts.append(f"<tr><th>{esc(k)}</th><td>{esc(v)}</td></tr>")
        return f"<table>{''.join(parts)}</table>"

    parts = [
        "<!DOCTYPE html><html><head><meta charset='utf-8'>",
        f"<title>{APP_TITLE} report</title>",
        "<style>body{font-family:Segoe UI,Arial,sans-serif;background:#14161c;color:#e8eaf0;"
        "max-width:860px;margin:24px auto;padding:0 16px}"
        "h1{color:#8b7cf6}h2{color:#8b7cf6;border-bottom:1px solid #333;margin-top:28px}"
        "table{border-collapse:collapse;width:100%}th,td{text-align:left;padding:6px 10px;"
        "border-bottom:1px solid #262a35}th{color:#9aa0ae;width:220px}"
        "th.sec{color:#8b7cf6;font-size:12px;letter-spacing:1px;text-transform:uppercase;"
        "border-bottom:1px solid #8b7cf6;padding-top:14px}</style>",
        "</head><body>",
        f"<h1>{esc(APP_TITLE)} v{esc(APP_VERSION)} - hardware report</h1>",
        f"<p>Generated: {esc(datetime.datetime.now().isoformat(timespec='seconds'))}</p>",
    ]
    for title, key in (("CPU", "cpu"), ("Mainboard", "mainboard"), ("Memory", "memory"),
                       ("System", "system")):
        parts.append(f"<h2>{title}</h2>" + table(data.get(key, [])))
    parts.append("<h2>SPD (memory modules)</h2>")
    for i, stick in enumerate(data.get("spd", []), 1):
        parts.append(f"<h3>DIMM {i}</h3>" + table(stick))
    parts.append("<h2>Graphics</h2>")
    for i, gpu in enumerate(data.get("graphics", []), 1):
        parts.append(f"<h3>GPU {i}</h3>" + table(gpu))
    parts.append("<h2>Storage</h2>")
    for i, disk in enumerate(data.get("storage_disks", []), 1):
        parts.append(f"<h3>Disk {i}</h3>" + table(disk))
    parts.append("<table>" + "".join(
        f"<tr><th>{esc(dict(part).get('Drive',''))}</th><td>"
        + ", ".join(f"{esc(k)}: {esc(v)}" for k, v in part) + "</td></tr>"
        for part in data.get("storage_parts", [])) + "</table>")
    parts.append("<h2>Network</h2>")
    for i, a in enumerate(data.get("network", []), 1):
        parts.append(f"<h3>Adapter {i}</h3>" + table(a))
    parts.append("<h2>Sensors (snapshot)</h2><table>" + "".join(
        f"<tr><th>{esc(k)}</th><td>{esc(v)}</td></tr>" for k, v in sensors.items()) + "</table>")
    parts.append("</body></html>")
    return "\n".join(parts)


def run_selftest():
    """Measure everything once and dump it as JSON (console + pcstats-selftest.txt).

    Works from the packaged exe too: PCStats.exe --selftest
    Useful for verifying the app actually measures data on a given machine.
    """
    import datetime
    import json

    admin = False
    try:
        import ctypes
        admin = bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        pass
    out = {
        "app": f"{APP_TITLE} v{APP_VERSION}",
        "time": datetime.datetime.now().isoformat(timespec="seconds"),
        "env": {
            "python": sys.version.split()[0],
            "platform": sys.platform,
            "frozen": bool(getattr(sys, "frozen", False)),
            "admin": admin,
            "config_file": config_path(),
        },
        "config": load_config(),
        "static": collect_static(),
        "sensors": gather_sensor_snapshot(prime=True),
    }
    text = json.dumps(out, indent=2, default=str)
    try:
        print(text)
    except Exception:
        pass  # windowed exe has no console; the file below still gets written
    if load_config().get("selftest_dump", False):
        # opt-in file dump (off by default); console JSON above always prints
        try:
            with open(os.path.join(app_data_dir(), "pcstats-selftest.txt"), "w", encoding="utf-8") as f:
                f.write(text)
        except Exception:
            pass


_INSTANCE_MUTEX = None

def acquire_single_instance():
    """One instance only: a second launch warns and exits instead of opening
    a duplicate window."""
    global _INSTANCE_MUTEX
    import ctypes
    kernel32 = ctypes.windll.kernel32
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    h = kernel32.CreateMutexW(None, False, r"Global\PCStatsSingleInstanceMutex")
    if not h:
        return True  # cannot create mutex - allow the app to run anyway
    if kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        kernel32.CloseHandle(h)
        return False
    _INSTANCE_MUTEX = h  # keep the handle alive for the process lifetime
    return True


if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()
    install_error_handlers()
    if "--selftest" not in sys.argv and "--version" not in sys.argv:
        if not acquire_single_instance():
            import tkinter as tk
            from tkinter import messagebox
            r = tk.Tk(); r.withdraw()
            messagebox.showwarning(
                "PC Stats already running",
                "PC Stats is already open. Only one instance can run at a time.")
            r.destroy()
            sys.exit(0)
    if "--version" in sys.argv:
        print(f"{APP_TITLE} v{APP_VERSION}")
        sys.exit(0)
    if "--selftest" in sys.argv:
        run_selftest()
    else:
        app = PCStatsApp()
        app.mainloop()
