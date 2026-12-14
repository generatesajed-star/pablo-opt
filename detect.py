"""Read-only detection, plus backup/apply/restore for BlueStacks-family configs.
Anything Windows does not expose is returned as None, never guessed."""
import ctypes, glob, json, os, re, shutil, subprocess, time, winreg
import xml.etree.ElementTree as ET
from pathlib import Path
import psutil

DATA = Path.home() / ".ffopt"
(DATA / "backups").mkdir(parents=True, exist_ok=True)
NOWIN = subprocess.CREATE_NO_WINDOW

def run(cmd, timeout=25):
    try:
        return subprocess.check_output(cmd, text=True, errors="replace",
                                       timeout=timeout, creationflags=NOWIN).strip()
    except Exception:
        return ""

PS = r"""
[Console]::OutputEncoding=[Text.Encoding]::UTF8
$ErrorActionPreference='SilentlyContinue'
$vram=@{}
Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}\0*' |
 ForEach-Object { if($_.'HardwareInformation.qwMemorySize'){$vram[$_.DriverDesc]=$_.'HardwareInformation.qwMemorySize'} }
@{
 cpu=Get-CimInstance Win32_Processor | Select-Object -First 1 Name,NumberOfCores,NumberOfLogicalProcessors,MaxClockSpeed,VirtualizationFirmwareEnabled
 gpu=@(Get-CimInstance Win32_VideoController | ForEach-Object {@{res="$($_.CurrentHorizontalResolution)x$($_.CurrentVerticalResolution)";name=$_.Name;driver=$_.DriverVersion;hz=$_.CurrentRefreshRate;vram=$vram[$_.Name]}})
 os=Get-CimInstance Win32_OperatingSystem | Select-Object Caption,Version,OSArchitecture
 hv=(Get-CimInstance Win32_ComputerSystem).HypervisorPresent
 ram=@(Get-CimInstance Win32_PhysicalMemory | Select-Object Speed,ConfiguredClockSpeed)
 disks=@(Get-PhysicalDisk | ForEach-Object {@{name=$_.FriendlyName;type="$($_.MediaType)"}})
 mice=@(Get-CimInstance Win32_PointingDevice | Select-Object Name,Manufacturer,PNPDeviceID)
 lhm=@(Get-CimInstance -Namespace root/LibreHardwareMonitor -ClassName Sensor | Where-Object SensorType -eq 'Temperature' | Select-Object Name,Value,Parent)
} | ConvertTo-Json -Depth 4 -Compress
"""

def hardware():
    try:
        info = json.loads(run(["powershell", "-NoProfile", "-Command", PS], 60))
    except ValueError:
        info = {}
    vm = psutil.virtual_memory()
    info["ram_total"], info["ram_free"] = vm.total / 2**30, vm.available / 2**30
    return info

def temps():
    out = {"CPU": None, "GPU": None}
    g = run(["nvidia-smi", "--query-gpu=temperature.gpu", "--format=csv,noheader"], 3)
    if g.split():
        out["GPU"] = float(g.split()[0])
    # Other sensors need LibreHardwareMonitor running with its WMI provider.
    rows = run(["powershell", "-NoProfile", "-Command",
        "Get-CimInstance -Namespace root/LibreHardwareMonitor -ClassName Sensor -EA SilentlyContinue |"
        "?{$_.SensorType -eq 'Temperature'}|%{\"$($_.Parent)|$($_.Value)\"}"], 6)
    for row in rows.splitlines():
        parent, _, value = row.partition("|")
        kind = "CPU" if "cpu" in parent.lower() else "GPU" if "gpu" in parent.lower() else None
        if kind:
            v = float(value.replace(",", "."))
            out[kind] = max(out[kind] or 0, v)
    return out

def mouse_windows():
    u = ctypes.windll.user32
    speed, accel, count = ctypes.c_int(), (ctypes.c_int * 3)(), ctypes.c_uint()
    u.SystemParametersInfoW(0x70, 0, ctypes.byref(speed), 0)
    u.SystemParametersInfoW(0x03, 0, accel, 0)
    class Dev(ctypes.Structure):
        _fields_ = [("h", ctypes.c_void_p), ("type", ctypes.c_uint)]
    u.GetRawInputDeviceList(None, ctypes.byref(count), ctypes.sizeof(Dev))
    devs = (Dev * count.value)()
    u.GetRawInputDeviceList(devs, ctypes.byref(count), ctypes.sizeof(Dev))
    return {"speed": speed.value, "accel": bool(accel[2]),
            "raw_mice": sum(d.type == 0 for d in devs)}

MOUSE_KEYS = ("MouseSensitivity", "MouseSpeed", "MouseThreshold1", "MouseThreshold2",
              "SmoothMouseXCurve", "SmoothMouseYCurve")

def mouse_registry():
    out = {}
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\Mouse") as key:
        for name in MOUSE_KEYS:
            try:
                v = winreg.QueryValueEx(key, name)[0]
                out[name] = v.hex() if isinstance(v, bytes) else v
            except OSError:
                out[name] = "not available"
    return out

def set_mouse(speed, thresholds):
    """Writes through the Windows API (persisted and applied immediately)."""
    u = ctypes.windll.user32
    ok1 = u.SystemParametersInfoW(0x04, 0, (ctypes.c_int * 3)(*thresholds), 3)
    ok2 = u.SystemParametersInfoW(0x71, 0, ctypes.c_void_p(speed), 3)
    if not (ok1 and ok2):
        raise RuntimeError("Windows refused the mouse change.")

def backup_mouse():
    path = DATA / "backups" / f"mouse-{time.strftime('%Y%m%d-%H%M%S')}.json"
    path.write_text(json.dumps(mouse_registry(), indent=2), "utf-8")
    return path

def restore_mouse(path):
    r = json.loads(Path(path).read_text("utf-8"))
    set_mouse(int(r["MouseSensitivity"]),
              [int(r[k]) for k in ("MouseThreshold1", "MouseThreshold2", "MouseSpeed")])

def installed():
    found = {}
    path = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
    for hive, view in ((winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_64KEY),
                       (winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_32KEY),
                       (winreg.HKEY_CURRENT_USER, 0)):
        try:
            root = winreg.OpenKey(hive, path, 0, winreg.KEY_READ | view)
        except OSError:
            continue
        for i in range(winreg.QueryInfoKey(root)[0]):
            try:
                key = winreg.OpenKey(root, winreg.EnumKey(root, i))
                get = lambda n: winreg.QueryValueEx(key, n)[0]
                name = get("DisplayName")
                if re.search(r"bluestacks|msi app player|ldplayer|memu", name, re.I):
                    vals = {}
                    for n in ("DisplayVersion", "InstallLocation", "DisplayIcon"):
                        try: vals[n] = get(n)
                        except OSError: vals[n] = ""
                    loc = vals["InstallLocation"] or os.path.dirname(vals["DisplayIcon"].split(",")[0].strip('"'))
                    found[name] = {"version": vals["DisplayVersion"] or "not exposed", "path": loc.strip('"')}
            except OSError:
                pass
    return found

BST = re.compile(r'^bst\.instance\.(\w+)\.(cpus|ram|dpi|fb_width|fb_height|max_fps|enable_high_fps|graphics_renderer)="(.*)"', re.M)

def configs(apps):
    """Returns [{label, path, writable, values}] for every readable instance."""
    out = []
    def add(label, path, values, writable=False):
        out.append(dict(label=label, path=str(path), values=values, writable=writable))
    for f in glob.glob(os.path.expandvars(r"%ProgramData%\BlueStacks*\bluestacks.conf")):
        inst = {}
        for i, k, v in BST.findall(Path(f).read_text("utf-8", "replace")):
            inst.setdefault(i, {})[k] = v
        for i, v in inst.items():
            add(f"{Path(f).parent.name} / {i}", f, v, True)
    roots = [a["path"] for a in apps.values() if a["path"]]
    roots += [f"{d}:\\LDPlayer\\LDPlayer9" for d in "CDE"]
    for r in dict.fromkeys(roots):
        for f in glob.glob(os.path.join(glob.escape(r), "vms", "config", "leidian*.config")):
            try:
                c = json.loads(Path(f).read_text("utf-8-sig"))
                add("LDPlayer / " + Path(f).stem, f, {k.split(".")[-1]: v for k, v in c.items()
                    if re.search("resolution|cpuCount|memorySize|fps|renderMode", k, re.I)})
            except (ValueError, OSError):
                pass
        for f in glob.glob(os.path.join(glob.escape(r), "**", "*.memu"), recursive=True):
            try:
                vals = {}
                for e in ET.parse(f).iter():
                    tag, a = e.tag.split("}")[-1], e.attrib
                    if tag == "CPU" and "count" in a: vals["cpus"] = a["count"]
                    if tag == "Memory": vals["ram"] = a.get("RAMSize")
                    if re.search("resolution|dpi|fps|render", a.get("name", ""), re.I):
                        vals[a["name"]] = a.get("value")
                add("MEmu / " + Path(f).stem, f, vals)
            except (ET.ParseError, OSError):
                pass
    return out

def emulator_running():
    return any((p.info["name"] or "").lower() in ("hd-player.exe", "bluestacks.exe")
               for p in psutil.process_iter(["name"]))

def apply_bluestacks(cfg, changes):
    if emulator_running():
        raise RuntimeError("Close BlueStacks / MSI App Player first, or it will overwrite the file.")
    path = Path(cfg["path"])
    backup = DATA / "backups" / f"{time.strftime('%Y%m%d-%H%M%S')}.conf"
    shutil.copy2(path, backup)
    backup.with_suffix(".origin").write_text(str(path), "utf-8")
    text = path.read_bytes().decode("utf-8")
    inst = re.escape(cfg["label"].split(" / ")[1])
    for k, v in changes.items():  # only keys that already exist are changed
        text = re.sub(rf'(?m)^(bst\.instance\.{inst}\.{k}=)"[^"\r\n]*"', rf'\g<1>"{v}"', text)
    path.write_bytes(text.encode("utf-8"))
    return backup

def restore(backup):
    if emulator_running():
        raise RuntimeError("Close the emulator before restoring.")
    shutil.copy2(backup, Path(backup).with_suffix(".origin").read_text("utf-8"))
