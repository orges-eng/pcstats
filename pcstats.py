"""PC Stats - a CPU-Z style hardware information and monitoring app for Windows.

Designed to run on any Windows PC (7/8/10/11, x64 or ARM64). Every data
source is queried defensively: if a WMI class, property or sensor is missing
on a given machine, the app shows "-" instead of crashing.
"""

import os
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


def hairline_color():
    try:
        colors = ctk.ThemeManager.theme["CTkFrame"]["border_color"]
        return colors[1] if ctk.get_appearance_mode() == "Dark" else colors[0]
    except Exception:
        return "gray30"


def muted_text_color():
    return ("gray45", "gray62")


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
    base = os.path.dirname(os.path.abspath(__file__))
    if getattr(sys, "frozen", False):
        base = os.environ.get("APPDATA", base)
        base = os.path.join(base, "PCStats")
    try:
        os.makedirs(base, exist_ok=True)
        return os.path.join(base, "pcstats-error.log")
    except OSError:
        import tempfile
        return os.path.join(tempfile.gettempdir(), "pcstats-error.log")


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
    try:
        messagebox.showerror("Unexpected error",
                             f"{exc_type.__name__}: {exc_value}\n\nLogged to pcstats-error.log")
    except Exception:
        pass


def install_error_handlers():
    sys.excepthook = handle_exception


def config_path():
    """Per-user config file; next to the exe in dev, in %APPDATA% when frozen."""
    if getattr(sys, "frozen", False):
        base = os.path.join(os.environ.get("APPDATA", "."), "PCStats")
    else:
        base = os.path.dirname(os.path.abspath(__file__))
    os.makedirs(base, exist_ok=True)
    return os.path.join(base, "config.json")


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
    """Run a WQL query; return [] on any failure (WMI can be slow/broken)."""
    try:
        return _wmi(namespace).query(query)
    except Exception:
        try:  # connection may have gone stale - rebuild once and retry
            _wmi_local.cache.pop(namespace, None)
            return _wmi(namespace).query(query)
        except Exception:
            return []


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
    cpus = wmi_query("SELECT * FROM Win32_Processor")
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
    board = wmi_first("SELECT * FROM Win32_BaseBoard")
    bios = wmi_first("SELECT * FROM Win32_BIOS")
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
        ("Release date", f"{release[:4]}-{release[4:6]}-{release[6:8]}" if len(release) >= 8 else release or "-"),
    ]


def collect_memory():
    cs = wmi_first("SELECT * FROM Win32_ComputerSystem")
    os_ = wmi_first("SELECT * FROM Win32_OperatingSystem")
    sticks = wmi_query("SELECT * FROM Win32_PhysicalMemory")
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
    sticks = wmi_query("SELECT * FROM Win32_PhysicalMemory")
    # Win32_MemoryDevice carries the SMBIOS memory type (DDR4/DDR5...) on
    # newer Windows builds; keep it optional.
    mem_devices = wmi_query("SELECT * FROM Win32_MemoryDevice")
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
    for g in wmi_query("SELECT * FROM Win32_VideoController"):
        if not prop(g, "Name", ""):
            continue
        gpus.append([
            sec("Adapter"),
            ("Name", prop(g, "Name")),
            ("Video processor", prop(g, "VideoProcessor")),
            ("Video memory", gb(prop(g, "AdapterRAM", 0))),
            ("Driver version", prop(g, "DriverVersion")),
            sec("Display"),
            ("Resolution", f"{prop(g, 'CurrentHorizontalResolution')} x {prop(g, 'CurrentVerticalResolution')}"),
            ("Refresh rate", f"{prop(g, 'CurrentRefreshRate')} Hz"),
            ("Video mode", prop(g, "VideoModeDescription")),
        ])
    return gpus


def collect_storage():
    """Physical drives + logical partitions. Returns (disk rows, partition rows)."""
    disks = []
    for d in wmi_query("SELECT * FROM Win32_DiskDrive"):
        if not prop(d, "Model", ""):
            continue
        disks.append([
            sec("Device"),
            ("Model", prop(d, "Model")),
            ("Interface", prop(d, "InterfaceType")),
            ("Size", gb(prop(d, "Size", 0))),
            ("Partitions", prop(d, "Partitions", "-")),
            ("Serial", prop(d, "SerialNumber")),
            sec("Health"),
            ("Status", prop(d, "Status", "-")),
            ("Predicted failure", "YES - back up data!" if prop(d, "PredictedFailure", False) else "no"),
        ])
    parts = []
    for ld in wmi_query("SELECT * FROM Win32_LogicalDisk"):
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
    for a in wmi_query("SELECT * FROM Win32_NetworkAdapter"):
        idx = prop(a, "Index", None)
        try:
            spd = float(prop(a, "Speed", 0))
        except (TypeError, ValueError):
            spd = 0
        if idx is not None and spd > 0:
            speeds[idx] = spd
    adapters = []
    for c in wmi_query("SELECT * FROM Win32_NetworkAdapterConfiguration"):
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
            ("Link speed", f"{spd / 1_000_000:.0f} Mbit/s" if isinstance(spd, (int, float)) and spd else "-"),
            ("DHCP", "yes" if prop(c, "DHCPEnabled", False) else "no"),
            sec("IP configuration"),
            ("IPv4", ", ".join(ips) if ips else "-"),
            ("Gateway", ", ".join(gw) if gw else "-"),
            ("DNS", ", ".join(dns) if dns else "-"),
        ])
    return adapters


def collect_system():
    os_ = wmi_first("SELECT * FROM Win32_OperatingSystem")
    cs = wmi_first("SELECT * FROM Win32_ComputerSystem")
    boot = prop(os_, "LastBootUpTime", "")
    install = prop(os_, "InstallDate", "")
    pf = wmi_first("SELECT * FROM Win32_PageFileUsage")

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
        futures = {key: ex.submit(_run_isolated, fn) for key, fn in jobs.items()}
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
        for tz in wmi_query("SELECT * FROM MSAcpi_ThermalZoneTemperature", r"root\wmi"):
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


def read_battery():
    """Battery state via WMI; returns a status string, 'no battery' on desktops."""
    b = wmi_first("SELECT * FROM Win32_Battery")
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

    def _check(_e=None):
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


class StatTab(ctk.CTkFrame):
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
        self.scroll = ctk.CTkScrollableFrame(self, fg_color="transparent")
        self.scroll.pack(fill="both", expand=True)
        slick_scrollbar(self.scroll)
        # stable content frame; never touch the scrollable's internals here
        self.content = ctk.CTkFrame(self.scroll, fg_color="transparent")
        self.content.grid(row=0, column=0, sticky="nsew")
        self.content.grid_rowconfigure(0, weight=1)
        self.bind("<Configure>", self._on_resize)
        self._build(min(columns, 2))
        self.after_idle(self._stretch)

    def _stretch(self):
        """Once mapped, let the scrollable's content frame stretch so panels
        fill the available width/height."""
        try:
            inner = content_frame(self.scroll)
            if inner.winfo_exists():
                inner.grid_rowconfigure(0, weight=1)
                for i in range(self._built_columns or 1):
                    inner.grid_columnconfigure(i, weight=1)
        except Exception:
            pass

    def _on_resize(self, e):
        cols = 1 if e.width < 820 else min(self._max_columns, 2)
        if cols != self._built_columns:
            self._build(cols)

    def _build(self, columns):
        for w in self.content.winfo_children():
            w.destroy()
        for i in range(columns):
            self.content.grid_columnconfigure(i, weight=1)
        r = 0
        if self._title:
            r = section_header(self.content, self._title, columns)
        col = 0
        for label, value in self._rows:
            if label == SEC:
                if col:
                    r += 1
                    col = 0
                r = section_header(self.content, value, columns)
                continue
            cell = ctk.CTkFrame(self.content, fg_color="transparent")
            cell.grid(row=r, column=col, sticky="ew", padx=6, pady=1)
            cell.grid_columnconfigure(1, weight=1)
            ctk.CTkLabel(cell, text=str(label), anchor="w",
                         font=ctk.CTkFont(size=12),
                         text_color=muted_text_color()).grid(
                row=0, column=0, sticky="w", padx=(10, 8), pady=2)
            val = ctk.CTkLabel(cell, text=str(value), anchor="w",
                               font=ctk.CTkFont(size=12), wraplength=300)
            val.grid(row=0, column=1, sticky="ew", padx=(0, 10), pady=2)
            # wrap text to the actual cell width so nothing clips at any size
            # (guarded: only configure when the width actually changed, else
            # the <Configure> -> configure -> <Configure> cycle never settles)
            def _wrap(e, v=val, f=cell):
                w = max(100, f.winfo_width() - 150)
                if getattr(v, "_wrap_w", -1) != w:
                    v._wrap_w = w
                    v.configure(wraplength=w)
            cell.bind("<Configure>", _wrap)
            col += 1
            if col >= columns:
                col = 0
                r += 1
        if col:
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
        self._temps = []
        self._tick_n = 0
        self._prev_net = psutil.net_io_counters()
        self._prev_disk = psutil.disk_io_counters()
        psutil.cpu_percent(percpu=True)  # prime per-core counters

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
            ("Page file", self.pagefile_var),
            ("Processes", self.procs_var),
        ]
        section_header(p, "Overview")
        for i, (label, var) in enumerate(rows, 1):
            ctk.CTkLabel(p, text=label, anchor="w",
                         font=ctk.CTkFont(size=12),
                         text_color=muted_text_color()).grid(
                row=i, column=0, sticky="w", padx=12, pady=3)
            ctk.CTkLabel(p, textvariable=var, anchor="e",
                         font=ctk.CTkFont(size=12, weight="bold")).grid(
                row=i, column=1, sticky="ew", padx=12, pady=3)

    def _build_cores(self):
        p = self._panel(1, 0)
        section_header(p, "Per-core load")
        n = psutil.cpu_count(logical=True) or 0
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

    def _build_graph(self):
        p = self._panel(0, 1)
        p.grid(row=1, column=0, columnspan=2, sticky="nsew")
        self.grid_rowconfigure(1, weight=1)
        ctk.CTkLabel(p, text="History (last 60 s)   "
                            "— CPU load   — Memory usage", anchor="w",
                     font=ctk.CTkFont(size=11, weight="bold"),
                     text_color=accent_color()).pack(
            anchor="w", padx=12, pady=(8, 0))
        self.graph_canvas = tk.Canvas(p, height=150,
                                      bg=THEMES[DEFAULT_THEME][2],
                                      highlightthickness=0)
        self.graph_canvas.pack(fill="both", expand=True, padx=12, pady=8)

    def _draw_graph(self):
        c = self.graph_canvas
        c.delete("all")
        w = max(c.winfo_width(), 200)
        h = max(c.winfo_height(), 60)
        pad_l, pad_b, pad_t = 8, 14, 8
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

    def update(self, draw_graph=True):
        per_core = psutil.cpu_percent(percpu=True)  # one call; total = mean
        total = sum(per_core) / len(per_core) if per_core else 0.0
        freq = psutil.cpu_freq()
        mem = psutil.virtual_memory()
        self._tick_n += 1
        if self._tick_n % 5 == 1:  # WMI temp query is slow; refresh every 5 s
            self._temps = read_temperatures()
        temps = self._temps
        self.cpu_hist.append(total)
        self.ram_hist.append(mem.percent)

        net = psutil.net_io_counters()
        up = (net.bytes_sent - self._prev_net.bytes_sent) / 1024
        down = (net.bytes_recv - self._prev_net.bytes_recv) / 1024
        self._prev_net = net

        disk_io = psutil.disk_io_counters()
        if disk_io and self._prev_disk:
            rd = (disk_io.read_bytes - self._prev_disk.read_bytes) / 1024
            wr = (disk_io.write_bytes - self._prev_disk.write_bytes) / 1024
            self.disk_io_var.set(f"read {rd:.0f} KB/s   write {wr:.0f} KB/s")
        self._prev_disk = disk_io

        try:
            self.battery_var.set(read_battery())
        except Exception:
            self.battery_var.set("-")
        try:
            self.uptime_var.set(format_uptime(time.time() - psutil.boot_time()))
        except Exception:
            self.uptime_var.set("-")
        try:
            freqs = psutil.cpu_freq(percpu=True)
            if freqs:
                self.core_freq_var.set(
                    " ".join(f"{f.current:.0f}" for f in freqs) + " MHz")
        except Exception:
            self.core_freq_var.set("-")
        try:
            swap = psutil.swap_memory()
            self.pagefile_var.set(
                f"{swap.percent:.0f} %  ({gb(swap.used)} / {gb(swap.total)})")
            self.procs_var.set(str(len(psutil.pids())))
        except Exception:
            self.pagefile_var.set("-")

        try:
            disks = [p for p in psutil.disk_partitions() if "fixed" in p.opts]
            disk_txt = ", ".join(
                f"{p.device} {psutil.disk_usage(p.mountpoint).percent:.0f}%" for p in disks
            ) or "-"
        except Exception:
            disk_txt = "-"

        self.cpu_total_var.set(f"{total:.1f} %")
        self._cpu_sum += total
        self._cpu_n += 1
        self._cpu_min = min(self._cpu_min, total)
        self._cpu_max = max(self._cpu_max, total)
        self.cpu_stats_var.set(
            f"{self._cpu_min:.0f} / {self._cpu_sum / self._cpu_n:.0f} / {self._cpu_max:.0f} %")
        self.cpu_freq_var.set(f"{freq.current:.0f} MHz" if freq else "-")
        self.ram_var.set(f"{mem.percent:.1f} %  ({gb(mem.used)} / {gb(mem.total)})")
        self.temp_var.set(f"{max(temps):.1f} °C" if temps else "no sensor exposed")
        self.net_var.set(f"up {up:.0f} KB/s   down {down:.0f} KB/s")
        self.disk_var.set(disk_txt)
        for bar, var, pct in zip(self.core_bars, self.core_vars, per_core):
            bar.set(pct / 100.0)
            var.set(f"{pct:.0f} %")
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
        self.run_btn.pack(anchor="w", padx=16, pady=8)
        self.single_var = tk.StringVar(value="-")
        self.multi_var = tk.StringVar(value="-")
        self.mem_var = tk.StringVar(value="-")
        self.disk_var = tk.StringVar(value="-")
        self.status_var = tk.StringVar(value="")
        results = ctk.CTkFrame(panel, fg_color="transparent")
        results.pack(anchor="w", fill="x", padx=10, pady=(4, 10))
        r = section_header(results, "Results")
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
        threading.Thread(target=self._work, daemon=True).start()

    def _work(self):
        try:
            self._result = run_benchmark(2.0)
        except Exception as e:
            self._result = ("error", str(e))

    def poll(self):
        """Called from the main loop; applies finished results."""
        if self._result is None:
            return
        result, self._result = self._result, None
        self.run_btn.configure(state="normal")
        if result[0] == "error":
            self.status_var.set(f"failed: {result[1]}")
        else:
            single, multi, mem, disk = result
            self.single_var.set(f"{single:,} ops")
            self.multi_var.set(f"{multi:,} ops  ({multi / max(1, single):.1f}x single)")
            self.mem_var.set(f"{mem:,.0f} MB/s")
            self.disk_var.set(f"{disk:,.0f} MB/s")
            self.status_var.set("done")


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
        self.sort_btn.pack(side="left", padx=8)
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

    def _sort_col(self, col):
        order = {"pid": "pid", "name": "name", "cpu": "cpu", "ram": "ram"}
        self._sort_by = order[col]
        self.sort_btn.configure(text=f"Sort: {self._sort_by.upper()}")
        self._refresh()

    def _toggle_sort(self):
        self._sort_col("ram" if self._sort_by == "cpu" else "cpu")

    def _refresh(self):
        self._pending = True
        self._last_start = 0  # filter/sort changed: restart the worker immediately

    def update(self):
        """Non-blocking: the ~0.5s process scan runs on a worker thread
        (at most every 2s); this only applies finished results to the rows."""
        if getattr(self, "_pending", False):
            self._pending = False
        now = time.time()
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
        for i, item in enumerate(shown[: self.TOP_N]):
            cpu, mem, pid, name = item
            self.tree.insert("", "end", iid=str(pid),
                             values=(str(pid), name[:60], f"{cpu:.1f}",
                                     f"{mem / (1024 ** 2):.0f} MB"),
                             tags=("odd",) if i % 2 else ())


class NetworkTab(ctk.CTkFrame):
    """Network adapters plus live throughput."""

    def __init__(self, master):
        super().__init__(master, fg_color="transparent")
        self.scroll = ctk.CTkScrollableFrame(self, fg_color="transparent")
        self.scroll.pack(fill="both", expand=True)
        slick_scrollbar(self.scroll)
        self.rate_var = tk.StringVar(value="-")
        self.per_nic_var = tk.StringVar(value="-")
        self._prev = psutil.net_io_counters()
        self._prev_nic = psutil.net_io_counters(pernic=True)
        self._adapters = []

    def populate(self, adapters):
        cf = content_frame(self.scroll)
        for w in cf.winfo_children():
            w.destroy()
        self._adapters = adapters
        # pack(fill="x") is the reliable way to make panels span full width
        # inside a CTkScrollableFrame at any window size
        for i, rows in enumerate(adapters, 1):
            name = next((v for k, v in rows if k == "Name"), "")
            StatTab(self.scroll, rows, columns=2,
                    title=f"Adapter {i} - {name}").pack(fill="x", padx=6, pady=6)
        rate = ctk.CTkFrame(self.scroll, corner_radius=10, border_width=1)
        rate.pack(fill="both", expand=True, padx=6, pady=6)  # absorbs leftover space
        rate.grid_columnconfigure(0, weight=1)
        r = section_header(rate, "Live throughput")
        ctk.CTkLabel(rate, textvariable=self.rate_var, anchor="w",
                     font=ctk.CTkFont(size=14, weight="bold")).grid(
            row=r, column=0, sticky="ew", padx=14, pady=(2, 8))
        r = section_header(rate, "Per adapter")
        ctk.CTkLabel(rate, textvariable=self.per_nic_var, anchor="w", justify="left",
                     font=ctk.CTkFont(size=12)).grid(
            row=r, column=0, sticky="ew", padx=14, pady=(2, 10))
        if not adapters:
            ctk.CTkLabel(self.scroll, text="No active network adapters detected.").grid(
                row=0, column=0, padx=16, pady=16)

    def update(self):
        net = psutil.net_io_counters()
        if self._prev:
            up = (net.bytes_sent - self._prev.bytes_sent) / 1024
            down = (net.bytes_recv - self._prev.bytes_recv) / 1024
            self.rate_var.set(f"up {up:.0f} KB/s   down {down:.0f} KB/s")
        self._prev = net
        try:
            cur = psutil.net_io_counters(pernic=True)
            lines = []
            for name, c in cur.items():
                prev = self._prev_nic.get(name)
                if not prev:
                    continue
                u = (c.bytes_sent - prev.bytes_sent) / 1024
                d = (c.bytes_recv - prev.bytes_recv) / 1024
                if u > 1 or d > 1:
                    lines.append(f"{name[:38]}:  up {u:.0f}  down {d:.0f} KB/s")
            self._prev_nic = cur
            self.per_nic_var.set("\n".join(lines[:6]) if lines else "no traffic right now")
        except Exception:
            pass


class PCStatsApp(ctk.CTk):
    TAB_NAMES = ("CPU", "Mainboard", "Memory", "SPD", "Graphics", "Storage", "Network", "System", "Sensors", "Processes", "Benchmark", "About")

    def __init__(self):
        super().__init__()
        self.report_callback_exception = handle_exception
        self.title(f"{APP_TITLE} v{APP_VERSION}")
        self.geometry("980x680")
        self.minsize(760, 520)
        self._data = {"cpu": [], "mainboard": [], "memory": [], "spd": [], "graphics": []}

        cfg = load_config()
        self._theme = cfg.get("theme", DEFAULT_THEME)
        if self._theme in THEMES and self._theme != DEFAULT_THEME:
            json_path, mode, _, _, _, _ = THEMES[self._theme]
            try:
                ctk.set_default_color_theme(resource_path(json_path))
            except Exception:
                ctk.set_default_color_theme("blue")
                self._theme = DEFAULT_THEME
            ctk.set_appearance_mode(mode)
        self._config = {"theme": self._theme}
        if cfg.get("geometry"):
            self.geometry(cfg["geometry"])
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.pack(fill="x", padx=16, pady=(14, 6))
        ctk.CTkLabel(header, text=APP_TITLE, anchor="w",
                     font=ctk.CTkFont(size=24, weight="bold"),
                     text_color=THEMES[self._theme][3]).pack(side="left")
        ctk.CTkButton(header, text="Export report", width=110, height=34,
                      command=self._export).pack(side="right", padx=(6, 0))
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

        self.tabs = ctk.CTkTabview(self)
        self.tabs.pack(fill="both", expand=True, padx=16, pady=(0, 6))
        for name in self.TAB_NAMES:
            self.tabs.add(name)
        self._tab_mode = None
        self._fit_tabs(980)  # initial size
        # never call configure() from inside a <Configure> handler (deadlocks
        # in CTk's canvas redraw) - just record the width, _tick applies it
        self._pending_width = None
        self.bind("<Configure>", lambda e: setattr(self, "_pending_width", e.width))

        self.status_var = tk.StringVar(value="")
        status = ctk.CTkFrame(self, fg_color="transparent")
        status.pack(fill="x", padx=16, pady=(0, 8))
        ctk.CTkLabel(status, textvariable=self.status_var, anchor="w",
                     font=ctk.CTkFont(size=11),
                     text_color=("gray30", "gray70")).pack(side="left")

        self.sensors = SensorsTab(self.tabs.tab("Sensors"))
        self.sensors.pack(fill="both", expand=True)
        self.processes = ProcessesTab(self.tabs.tab("Processes"))
        self.processes.pack(fill="both", expand=True)
        self.benchmark = BenchmarkTab(self.tabs.tab("Benchmark"))
        self.benchmark.pack(fill="both", expand=True)
        self.network = NetworkTab(self.tabs.tab("Network"))
        self.network.pack(fill="both", expand=True)

        self._populate_about()
        self._pending_static = None
        self._loading = ctk.CTkLabel(self.tabs.tab("CPU"),
                                     text="Reading hardware info...",
                                     font=ctk.CTkFont(size=14))
        self._loading.pack(padx=16, pady=16)
        threading.Thread(target=self._load_static_async, daemon=True).start()
        if cfg.get("tab") in self.TAB_NAMES:
            self.tabs.set(cfg["tab"])
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.bind("<Control-e>", lambda e: self._export())
        self.bind("<Control-r>", lambda e: self._refresh())
        self.bind("<F5>", lambda e: self._refresh())
        self._tick()

    def _fit_tabs(self, width):
        """Shrink the tab bar on narrow windows so no tab label gets cut off."""
        mode = "small" if width < 900 else "big"
        if mode == self._tab_mode:
            return
        self._tab_mode = mode
        try:
            seg = self.tabs._segmented_button
            if mode == "small":
                seg.configure(height=32)
                for b in seg._buttons_dict.values():
                    b.configure(font=ctk.CTkFont(size=11, weight="bold"), height=26)
            else:
                seg.configure(height=44)
                for b in seg._buttons_dict.values():
                    b.configure(font=ctk.CTkFont(size=14, weight="bold"), height=36)
        except Exception:
            pass

    def _on_close(self):
        self._config["geometry"] = self.geometry()
        try:
            self._config["tab"] = self.tabs.get()
        except Exception:
            pass
        save_config(self._config)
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

    def _set_theme(self, name):
        if name not in THEMES:
            return
        self._theme = name
        json_path, mode, canvas_bg, accent, cpu_c, ram_c = THEMES[name]
        self.theme_menu.set(name)
        self._config["theme"] = name
        save_config(self._config)
        try:
            ctk.set_default_color_theme(resource_path(json_path))
        except Exception:
            ctk.set_default_color_theme("blue")
        ctk.set_appearance_mode(mode)
        if mode == "light":
            _GRAPH_STYLE.update(grid="#D5DAE3", text="#9AA0AE", cpu=cpu_c, ram=ram_c)
        else:
            _GRAPH_STYLE.update(grid="#2A3347" if name == "Midnight" else "#54303A",
                                text="#8A94AC" if name == "Midnight" else "#C9A8A0",
                                cpu=cpu_c, ram=ram_c)
        self.sensors.graph_canvas.configure(bg=canvas_bg)
        try:
            self.sensors._draw_graph()
        except Exception:
            pass

    def _clear_tab(self, name):
        tab = self.tabs.tab(name)
        for w in tab.winfo_children():
            w.destroy()
        return tab

    def _populate_static(self, data):
        self._data = data
        for name in ("CPU", "Mainboard", "Memory"):
            self._clear_tab(name)
        StatTab(self.tabs.tab("CPU"), data["cpu"]).pack(fill="both", expand=True)
        StatTab(self.tabs.tab("Mainboard"), data["mainboard"], columns=2).pack(fill="both", expand=True)
        StatTab(self.tabs.tab("Memory"), data["memory"], columns=2).pack(fill="both", expand=True)

        spd_tab = self.tabs.tab("SPD")
        for w in spd_tab.winfo_children():
            w.destroy()
        if data["spd"]:
            for i, stick in enumerate(data["spd"]):
                slot = next((v for k, v in stick if k == "Slot"), "")
                StatTab(spd_tab, stick, columns=2,
                        title=f"DIMM {i} - {slot}").grid(
                    row=i, column=0, sticky="nsew", padx=6, pady=6)
                spd_tab.grid_rowconfigure(i, weight=1)
            spd_tab.grid_columnconfigure(0, weight=1)
        else:
            ctk.CTkLabel(spd_tab, text="No memory modules detected on this system.").pack(padx=16, pady=16)

        gfx_tab = self.tabs.tab("Graphics")
        for w in gfx_tab.winfo_children():
            w.destroy()
        if data["graphics"]:
            for i, gpu in enumerate(data["graphics"]):
                name = next((v for k, v in gpu if k == "Name"), "")
                StatTab(gfx_tab, gpu, columns=2,
                        title=f"GPU {i} - {name}").grid(
                    row=i, column=0, sticky="nsew", padx=6, pady=6)
                gfx_tab.grid_rowconfigure(i, weight=1)
            gfx_tab.grid_columnconfigure(0, weight=1)
        else:
            ctk.CTkLabel(gfx_tab, text="No graphics adapter detected (common in VMs).").pack(padx=16, pady=16)

        sto_tab = self.tabs.tab("Storage")
        for w in sto_tab.winfo_children():
            w.destroy()
        if data.get("storage_disks"):
            for i, disk in enumerate(data["storage_disks"]):
                model = next((v for k, v in disk if k == "Model"), "")
                StatTab(sto_tab, disk, columns=2,
                        title=f"Disk {i} - {model}").grid(
                    row=i, column=0, sticky="nsew", padx=6, pady=6)
                sto_tab.grid_rowconfigure(i, weight=1)
            base_row = len(data["storage_disks"])
            if data.get("storage_parts"):
                r = base_row
                for j, part in enumerate(data["storage_parts"]):
                    drive = next((v for k, v in part if k == "Drive"), "")
                    StatTab(sto_tab, part, columns=2,
                            title=f"Volume {drive}").grid(
                        row=r, column=0, sticky="nsew", padx=6, pady=6)
                    sto_tab.grid_rowconfigure(r, weight=1)
                    r += 1
            sto_tab.grid_columnconfigure(0, weight=1)
        else:
            ctk.CTkLabel(sto_tab, text="No storage devices detected.").pack(padx=16, pady=16)

        self.network.populate(data.get("network", []))

        sys_tab = self.tabs.tab("System")
        for w in sys_tab.winfo_children():
            w.destroy()
        StatTab(sys_tab, data.get("system", []), columns=2).pack(fill="both", expand=True)

    def _populate_about(self):
        self._clear_tab("About")
        about_rows = [
            ("Application", f"{APP_TITLE} v{APP_VERSION}"),
            ("Runtime", f"Python {sys.version.split()[0]}"),
            ("Platform", sys.platform),
            ("Works on", "Windows 10/11, x64 / ARM64 / x86"),
            ("Tip", "Run as administrator for the most complete data"),
            ("Self-test", "Run 'PCStats.exe --selftest' to dump measurements to pcstats-selftest.txt"),
        ]
        StatTab(self.tabs.tab("About"), about_rows, columns=2).pack(fill="both", expand=True)

    def _refresh(self):
        self.refresh_btn.configure(state="disabled", text="Reading...")
        self.update_idletasks()
        try:
            self._populate_static(collect_static())
        except Exception as e:
            messagebox.showerror("Refresh failed", str(e))
        finally:
            self.refresh_btn.configure(state="normal", text="Refresh")

    def _report_text(self):
        sensors = gather_sensor_snapshot()
        text = build_report_text(self._data, sensors)
        if self.benchmark.status_var.get() == "done":
            text += ("\n== BENCHMARK ==\n"
                     f"  cpu single-thread: {self.benchmark.single_var.get()}\n"
                     f"  cpu multi-thread:  {self.benchmark.multi_var.get()}\n"
                     f"  memory bandwidth:  {self.benchmark.mem_var.get()}\n"
                     f"  disk seq. read:    {self.benchmark.disk_var.get()}\n")
        return text

    def _copy_report(self):
        try:
            text = self._report_text()
            self.clipboard_clear()
            self.clipboard_append(text)
            self.copy_btn.configure(text="Copied!")
            self.after(1500, lambda: self.copy_btn.configure(text="Copy report"))
        except Exception as e:
            messagebox.showerror("Copy failed", str(e))

    def _export(self):
        try:
            text = self._report_text()
            path = filedialog.asksaveasfilename(
                defaultextension=".txt",
                filetypes=[("Text report", "*.txt"), ("JSON", "*.json"),
                           ("HTML report", "*.html")],
                initialfile="pcstats-report.txt",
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
                with open("pcstats-report.txt", "w", encoding="utf-8") as f:
                    f.write(text)
                messagebox.showinfo("Export complete", f"Report saved to:\n{path}")
        except Exception as e:
            messagebox.showerror("Export failed", str(e))

    def _tick(self):
        if getattr(self, "_pending_width", None):
            self._fit_tabs(self._pending_width)
            self._pending_width = None
        if self._pending_static is not None:
            data, self._pending_static = self._pending_static, None
            try:
                self._populate_static(data)
                self.sensors._temps = data.get("temps") or []
            except Exception:
                pass
        visible = self.tabs.get()
        try:
            self.sensors.update(draw_graph=(visible == "Sensors"))
        except Exception:
            pass
        try:
            # only pay for the process scan while its tab is visible (or a
            # finished result is waiting to be applied)
            if visible == "Processes" or getattr(self.processes, "_result", None) is not None:
                self.processes.update()
        except Exception:
            pass
        try:
            self.benchmark.poll()
        except Exception:
            pass
        try:
            if visible == "Network" or visible == "Sensors":
                self.network.update()
        except Exception:
            pass
        if not hasattr(self, "_tick_count"):
            self._tick_count = 0
        self._tick_count += 1
        if self._tick_count % 5 == 0:  # status bar text only every 5th tick
            import datetime
            self.status_var.set(
                f"v{APP_VERSION}  |  theme: {self._theme}  |  updated "
                + datetime.datetime.now().strftime("%H:%M:%S")
                + "  |  Ctrl+R refresh, Ctrl+E export")
        self.after(UPDATE_MS, self._tick)


def gather_sensor_snapshot(prime=False):
    """One-shot sensor readings. prime=True waits 1s so CPU% is meaningful."""
    if prime:
        psutil.cpu_percent(percpu=True)
        time.sleep(1.0)
    freq = psutil.cpu_freq()
    disk_io = psutil.disk_io_counters()
    return {
        "cpu_percent_total": round(psutil.cpu_percent(), 1),
        "cpu_percent_per_core": psutil.cpu_percent(percpu=True),
        "cpu_freq_mhz": freq.current if freq else None,
        "memory": psutil.virtual_memory()._asdict(),
        "disk_io": disk_io._asdict() if disk_io else None,
        "net_io": psutil.net_io_counters()._asdict(),
        "temperatures_c": read_temperatures(),
        "battery": read_battery(),
        "uptime_seconds": round(time.time() - psutil.boot_time()),
        "process_count": len(psutil.pids()),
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

    out = {
        "app": f"{APP_TITLE} v{APP_VERSION}",
        "time": datetime.datetime.now().isoformat(timespec="seconds"),
        "static": collect_static(),
        "sensors": gather_sensor_snapshot(prime=True),
    }
    text = json.dumps(out, indent=2, default=str)
    try:
        print(text)
    except Exception:
        pass  # windowed exe has no console; the file below still gets written
    try:
        with open("pcstats-selftest.txt", "w", encoding="utf-8") as f:
            f.write(text)
    except Exception:
        pass


if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()
    install_error_handlers()
    if "--version" in sys.argv:
        print(f"{APP_TITLE} v{APP_VERSION}")
        sys.exit(0)
    if "--selftest" in sys.argv:
        run_selftest()
    else:
        app = PCStatsApp()
        app.mainloop()
