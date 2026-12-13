"""
platform_win.py — Windows implementations of the OS-specific pieces of the bridge
=================================================================================
bridge_v3.py is cross-platform except for a handful of jobs that are inherently
OS-specific: injecting mouse/keyboard input, grabbing the screen, killing apps,
scheduling, installing packages, and finding the tunnel URL. On Linux those run
through ydotool / portal / pkill / crontab / apt. This module is the Windows
half — it uses nothing but the Windows API (via ctypes) plus `mss`, so a frozen
PyInstaller exe needs no extra system packages.

Nothing here EVER disables or changes a Windows security control (Defender,
SmartScreen, UAC, Tamper Protection, the firewall). `open_security_pages()`
only opens the relevant Settings pages for the user to change themselves, and
returns a checklist. That boundary is deliberate and firm.
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import tempfile
import time
from ctypes import wintypes
from pathlib import Path

IS_WIN = os.name == "nt"

# Where the launcher keeps the token and the current tunnel URL.
APP_DIR = Path(os.environ.get("APPDATA", str(Path.home()))) / "agent-bridge"
TUNNEL_URL_FILE = APP_DIR / "tunnel.url"
TOKEN_FILE = APP_DIR / "token"

# ======================================================================
# INPUT — SendInput (user32). Reliable on Windows: no dropped-click race
# like Wayland (#G1) and no auto-hide dock to dodge (#G2), so "slow",
# "safe" and "burst" all map to one solid move-press-release here.
# ======================================================================
user32 = ctypes.WinDLL("user32", use_last_error=True) if IS_WIN else None
k32 = ctypes.WinDLL("kernel32", use_last_error=True) if IS_WIN else None

# --- SendInput structures -------------------------------------------------
ULONG_PTR = ctypes.POINTER(wintypes.ULONG)


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG),
                ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ULONG_PTR)]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUT_UNION)]


class _RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


if IS_WIN:
    _EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


# ----------------------------------------------------------------------
# Win32 PROTOTYPES (#CB1). Without argtypes/restype ctypes assumes every
# return value is a 32-bit C int. On 64-bit Python that TRUNCATES pointers
# and handles (GlobalLock returned a chopped heap address and the clipboard
# read/write dereferenced garbage -> 0xc0000005 in _ctypes.pyd, killing the
# whole bridge). Every user32/kernel32 call this module makes is declared
# here, once, with its real Windows signature.
# ----------------------------------------------------------------------
def _proto(dll, name: str, restype, *argtypes) -> None:
    fn = getattr(dll, name, None)
    if fn is None:          # not exported on this Windows build — skip
        return
    fn.restype = restype
    fn.argtypes = list(argtypes)


def _declare_prototypes() -> None:
    W = wintypes
    u, k = user32, k32
    # input
    _proto(u, "SendInput", W.UINT, W.UINT, ctypes.POINTER(_INPUT), ctypes.c_int)
    _proto(u, "GetSystemMetrics", ctypes.c_int, ctypes.c_int)
    _proto(u, "MapVirtualKeyW", W.UINT, W.UINT, W.UINT)
    # windows
    _proto(u, "GetForegroundWindow", W.HWND)
    _proto(u, "GetWindowTextLengthW", ctypes.c_int, W.HWND)
    _proto(u, "GetWindowTextW", ctypes.c_int, W.HWND, W.LPWSTR, ctypes.c_int)
    _proto(u, "EnumWindows", W.BOOL, _EnumWindowsProc, W.LPARAM)
    _proto(u, "IsWindow", W.BOOL, W.HWND)
    _proto(u, "IsWindowVisible", W.BOOL, W.HWND)
    _proto(u, "IsIconic", W.BOOL, W.HWND)
    _proto(u, "GetWindowThreadProcessId", W.DWORD, W.HWND, ctypes.POINTER(W.DWORD))
    _proto(u, "GetWindowRect", W.BOOL, W.HWND, ctypes.POINTER(_RECT))
    _proto(u, "ShowWindow", W.BOOL, W.HWND, ctypes.c_int)
    _proto(u, "SetForegroundWindow", W.BOOL, W.HWND)
    _proto(u, "BringWindowToTop", W.BOOL, W.HWND)
    _proto(u, "SwitchToThisWindow", None, W.HWND, W.BOOL)
    _proto(u, "AttachThreadInput", W.BOOL, W.DWORD, W.DWORD, W.BOOL)
    _proto(u, "GetAncestor", W.HWND, W.HWND, W.UINT)
    _proto(u, "PostMessageW", W.BOOL, W.HWND, W.UINT, W.WPARAM, W.LPARAM)
    _proto(u, "MoveWindow", W.BOOL, W.HWND, ctypes.c_int, ctypes.c_int,
           ctypes.c_int, ctypes.c_int, W.BOOL)
    # clipboard
    _proto(u, "OpenClipboard", W.BOOL, W.HWND)
    _proto(u, "CloseClipboard", W.BOOL)
    _proto(u, "EmptyClipboard", W.BOOL)
    _proto(u, "IsClipboardFormatAvailable", W.BOOL, W.UINT)
    _proto(u, "GetClipboardData", W.HANDLE, W.UINT)
    _proto(u, "SetClipboardData", W.HANDLE, W.UINT, W.HANDLE)
    # kernel32
    _proto(k, "GlobalAlloc", W.HGLOBAL, W.UINT, ctypes.c_size_t)
    _proto(k, "GlobalLock", ctypes.c_void_p, W.HGLOBAL)
    _proto(k, "GlobalUnlock", W.BOOL, W.HGLOBAL)
    _proto(k, "GlobalFree", W.HGLOBAL, W.HGLOBAL)
    _proto(k, "GlobalSize", ctypes.c_size_t, W.HGLOBAL)
    _proto(k, "GetCurrentThreadId", W.DWORD)


if IS_WIN:
    _declare_prototypes()

_INPUT_MOUSE = 0
_INPUT_KEYBOARD = 1

# mouse flags
_MOVE = 0x0001
_ABSOLUTE = 0x8000
_VIRTUALDESK = 0x4000
_LEFTDOWN = 0x0002
_LEFTUP = 0x0004
_WHEEL = 0x0800
_WHEEL_DELTA = 120

# keyboard flags
_KEYUP = 0x0002
_UNICODE = 0x0004
_TYPE_GAP = 0.004   # #GUI1: per-character settle time (s)

# virtual-screen metric indices for GetSystemMetrics
_SM_XVIRTUALSCREEN = 76
_SM_YVIRTUALSCREEN = 77
_SM_CXVIRTUALSCREEN = 78
_SM_CYVIRTUALSCREEN = 79


def _send(*inputs: _INPUT) -> None:
    n = len(inputs)
    arr = (_INPUT * n)(*inputs)
    sent = user32.SendInput(n, arr, ctypes.sizeof(_INPUT))
    if sent != n:
        raise OSError(f"SendInput sent {sent}/{n} (err {ctypes.get_last_error()})")


def _mouse(flags: int, dx: int = 0, dy: int = 0, data: int = 0) -> _INPUT:
    mi = _MOUSEINPUT(dx, dy, data & 0xFFFFFFFF, flags, 0, None)
    return _INPUT(_INPUT_MOUSE, _INPUT_UNION(mi=mi))


def _abs_coords(x: int, y: int) -> tuple[int, int]:
    """Pixel (x, y) on the virtual desktop -> 0..65535 absolute coords."""
    vx = user32.GetSystemMetrics(_SM_XVIRTUALSCREEN)
    vy = user32.GetSystemMetrics(_SM_YVIRTUALSCREEN)
    vw = user32.GetSystemMetrics(_SM_CXVIRTUALSCREEN) or 1
    vh = user32.GetSystemMetrics(_SM_CYVIRTUALSCREEN) or 1
    nx = int((x - vx) * 65535 / max(vw - 1, 1))
    ny = int((y - vy) * 65535 / max(vh - 1, 1))
    return max(0, min(nx, 65535)), max(0, min(ny, 65535))


def move(x: int, y: int) -> dict:
    nx, ny = _abs_coords(int(x), int(y))
    _send(_mouse(_MOVE | _ABSOLUTE | _VIRTUALDESK, nx, ny))
    return {"moved": [int(x), int(y)]}


def click(x: int, y: int, mode: str = "slow") -> dict:
    """move -> settle -> press -> hold -> release. mode is accepted for parity
    with the Linux click2/safeclick/burst variants; on Windows all are reliable."""
    nx, ny = _abs_coords(int(x), int(y))
    _send(_mouse(_MOVE | _ABSOLUTE | _VIRTUALDESK, nx, ny))
    if mode != "burst":
        time.sleep(0.12)
    _send(_mouse(_LEFTDOWN))
    time.sleep(0.04 if mode == "burst" else 0.09)
    _send(_mouse(_LEFTUP))
    return {"clicked": [int(x), int(y)], "mode": mode}


def scroll(dy: int) -> dict:
    """Positive dy scrolls up, negative down (matches the Linux side)."""
    notches = abs(int(dy)) or 1
    delta = _WHEEL_DELTA if int(dy) > 0 else -_WHEEL_DELTA
    for _ in range(notches):
        _send(_mouse(_WHEEL, 0, 0, delta))
        time.sleep(0.03)
    return {"scrolled": int(dy)}


# --- keyboard -------------------------------------------------------------
_EXTENDEDKEY = 0x0001
# Keys that live on the "extended" part of the keyboard. Without
# KEYEVENTF_EXTENDEDKEY Windows reads VK_LEFT as NUMPAD-4 — so "alt+left"
# became Alt+Numpad4 (an Alt-code), which is why browser Back did nothing (#K1).
_EXTENDED_VK = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28,   # pgup..down
                0x2C, 0x2D, 0x2E,                                   # prtsc ins del
                0x5B, 0x5C, 0x5D,                                   # win, apps
                0x6F, 0x90, 0xA3, 0xA5,                             # num/, numlock, rctrl, ralt
                *range(0xA6, 0xB8)}                                 # browser + media keys


def _key_event(vk: int, up: bool) -> _INPUT:
    flags = _KEYUP if up else 0
    if vk in _EXTENDED_VK:
        flags |= _EXTENDEDKEY
    try:
        scan = user32.MapVirtualKeyW(vk, 0) & 0xFFFF   # MAPVK_VK_TO_VSC: games read scan codes
    except Exception:
        scan = 0
    ki = _KEYBDINPUT(vk, scan, flags, 0, None)
    return _INPUT(_INPUT_KEYBOARD, _INPUT_UNION(ki=ki))


def _unicode_event(code_unit: int, up: bool) -> _INPUT:
    flags = _UNICODE | (_KEYUP if up else 0)
    ki = _KEYBDINPUT(0, code_unit, flags, 0, None)
    return _INPUT(_INPUT_KEYBOARD, _INPUT_UNION(ki=ki))


def type_text(text: str) -> dict:
    """Type any text, any language — KEYEVENTF_UNICODE sends UTF-16 code units,
    so characters beyond the BMP (emoji, etc.) go out as their surrogate pair.

    #GUI1: firing every code unit back-to-back made receivers drop characters
    ("Verified reopen" arrived as "Verified "). Each event now goes out on its
    own SendInput call with a short gap, and a failed send is retried instead of
    raising halfway through a word. `typed` is what we actually got through."""
    data = text.encode("utf-16-le")
    sent = 0
    for i in range(0, len(data), 2):
        unit = data[i] | (data[i + 1] << 8)
        for attempt in range(3):                  # a dropped unit is recoverable
            try:
                _send(_unicode_event(unit, False))
                _send(_unicode_event(unit, True))
                sent += 1
                break
            except OSError:
                if attempt == 2:
                    return {"typed": sent, "wanted": len(text), "complete": False,
                            "why": f"SendInput kept failing at character {sent + 1}"}
                time.sleep(0.02)
        time.sleep(_TYPE_GAP)                     # let the target keep up
    return {"typed": sent, "wanted": len(text), "complete": sent == len(text)}


# Friendly key names -> Windows virtual-key codes (mirrors the Linux _KEYCODES names)
_VK = {
    "esc": 0x1B, "enter": 0x0D, "tab": 0x09, "space": 0x20, "backspace": 0x08,
    "left": 0x25, "right": 0x27, "up": 0x26, "down": 0x28,
    "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
    "delete": 0x2E, "insert": 0x2D, "minus": 0xBD, "equal": 0xBB,
    "browserback": 0xA6, "browserforward": 0xA7, "browserrefresh": 0xA8,
    "browserhome": 0xAC, "capslock": 0x14, "printscreen": 0x2C, "pause": 0x13,
    "menu": 0x5D, "numlock": 0x90, "scrolllock": 0x91,
    "comma": 0xBC, "period": 0xBE, "slash": 0xBF, "semicolon": 0xBA,
    "quote": 0xDE, "bracketleft": 0xDB, "bracketright": 0xDD, "backslash": 0xDC,
    "backquote": 0xC0, "volumeup": 0xAF, "volumedown": 0xAE, "volumemute": 0xAD,
}
# Friendly aliases -> canonical names (shared spelling with the Linux keymap).
KEY_ALIASES = {"escape": "esc", "return": "enter", "del": "delete", "ins": "insert",
               "pgup": "pageup", "pgdn": "pagedown", "spacebar": "space",
               "back": "browserback", "forward": "browserforward",
               "apps": "menu", "prtsc": "printscreen", "dash": "minus", "equals": "equal"}


def norm_key(name: str) -> str:
    """'Browser_Back' / 'browser-back' / 'ESCAPE' -> 'browserback' / 'esc'."""
    k = str(name).strip().lower().replace("_", "").replace(" ", "")
    if len(k) > 1:
        k = k.replace("-", "")
    return KEY_ALIASES.get(k, k)
_VK.update({c: 0x41 + i for i, c in enumerate("abcdefghijklmnopqrstuvwxyz")})
_VK.update({str(d): 0x30 + d for d in range(10)})
_VK.update({f"f{i}": 0x70 + (i - 1) for i in range(1, 13)})  # F1=0x70 .. F12=0x7B
_VK_MODS = {"ctrl": 0x11, "control": 0x11, "alt": 0x12, "shift": 0x10,
            "super": 0x5B, "meta": 0x5B, "win": 0x5B}


def key_combo(combo: str) -> dict:
    parts = [norm_key(k) for k in str(combo).split("+") if k.strip()]
    mods, keys = [], []
    for k in parts:
        if k in _VK_MODS:
            mods.append(_VK_MODS[k])
        elif k in _VK:
            keys.append(_VK[k])
        else:
            raise ValueError(f"unknown key: {k} (mods: {sorted(_VK_MODS)}; keys: {sorted(_VK)})")
    if not keys:
        raise ValueError("combo needs at least one non-modifier key")
    for vk in mods + keys:
        _send(_key_event(vk, False))
    time.sleep(0.05)
    for vk in reversed(mods + keys):
        _send(_key_event(vk, True))
    return {"sent": combo, "codes": mods + keys}


# ======================================================================
# SCREENSHOT — mss works directly on Windows (no Wayland portal needed).
# ======================================================================
def screenshot(dest: Path) -> Path:
    try:
        import mss
    except Exception as exc:  # pragma: no cover
        raise RuntimeError(f"mss not available for screenshots: {exc}")
    with mss.mss() as sct:
        sct.shot(mon=-1, output=str(dest))  # mon=-1 = all monitors stitched
    if not dest.exists() or dest.stat().st_size < 1000:
        raise RuntimeError("screenshot produced no usable image")
    return dest


# ======================================================================
# PROCESS KILL / PROBE — taskkill + tasklist (psutil used if present).
# ======================================================================
def _norm_image(name: str) -> str:
    return name if name.lower().endswith(".exe") else name + ".exe"


def proc_running(name: str) -> bool:
    image = _norm_image(name)
    try:
        import psutil
        return any((p.info.get("name") or "").lower() == image.lower()
                   for p in psutil.process_iter(["name"]))
    except Exception:
        pass
    r = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {image}", "/NH"],
                       capture_output=True, text=True, timeout=10)
    return image.lower() in (r.stdout or "").lower()


def kill_app(name: str) -> dict:
    image = _norm_image(name)
    r = subprocess.run(["taskkill", "/IM", image, "/F", "/T"],
                       capture_output=True, text=True, timeout=15)
    return {"killed": name, "rc": r.returncode,
            "still_running": proc_running(image),
            "stderr": (r.stderr or "").strip()[:200]}


# ======================================================================
# TUNNEL URL — the launcher writes the live trycloudflare URL to a file.
# ======================================================================
def tunnel_url() -> str | None:
    try:
        return TUNNEL_URL_FILE.read_text(encoding="utf-8").strip() or None
    except Exception:
        return None


def foreground_title() -> str:
    """Title of the current foreground window (for the interaction log)."""
    if not IS_WIN:
        return ""
    try:
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return ""
        n = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        return buf.value or ""
    except Exception:
        return ""


def foreground_info() -> dict:
    """{handle, title, process} of the window that receives keystrokes right now."""
    if not IS_WIN:
        return {}
    try:
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return {"handle": 0, "title": "", "process": ""}
        return {"handle": int(hwnd), "title": _title_of(hwnd)[:120],
                "process": _proc_name(_pid_of(hwnd))}
    except Exception:
        return {}


# ======================================================================
# SCHEDULED TASKS — Windows Task Scheduler (schtasks) replaces cron.
# We namespace everything under \agent-bridge\ so we never touch the
# user's own scheduled tasks.
# ======================================================================
_TASK_PREFIX = "\\agent-bridge\\"


def cron_list() -> dict:
    r = subprocess.run(["schtasks", "/Query", "/FO", "LIST", "/V"],
                       capture_output=True, text=True, timeout=20)
    ours = [ln.strip() for ln in (r.stdout or "").splitlines()
            if "agent-bridge\\" in ln.lower() and "taskname" in ln.lower()]
    return {"scheduled_tasks": ours,
            "note": "Windows Task Scheduler. Create with POST /cron/add "
                    '{"name":"nightly","schedule":"DAILY","time":"02:00","command":"..."}'}


def cron_add(name: str, schedule: str, command: str, time_of_day: str | None = None) -> dict:
    """schedule: MINUTE|HOURLY|DAILY|WEEKLY|ONLOGON|ONSTART. time_of_day: HH:MM (DAILY/WEEKLY)."""
    if not name or not command:
        raise ValueError('need {"name": ..., "command": ...}')
    task = f"agent-bridge\\{name}"
    args = ["schtasks", "/Create", "/TN", task, "/TR", command,
            "/SC", (schedule or "DAILY").upper(), "/F"]
    if time_of_day and (schedule or "").upper() in ("DAILY", "WEEKLY", "ONCE"):
        args += ["/ST", time_of_day]
    r = subprocess.run(args, capture_output=True, text=True, timeout=20)
    if r.returncode != 0:
        raise RuntimeError(f"schtasks create failed: {(r.stderr or r.stdout).strip()}")
    return {"created": task, "schedule": schedule}


def cron_remove(name: str) -> dict:
    task = f"agent-bridge\\{name}"
    r = subprocess.run(["schtasks", "/Delete", "/TN", task, "/F"],
                       capture_output=True, text=True, timeout=20)
    if r.returncode != 0:
        raise RuntimeError(f"schtasks delete failed: {(r.stderr or r.stdout).strip()}")
    return {"removed": task}


# ======================================================================
# INSTALL — winget (apt/snap have no Windows equivalent); pip only works
# when NOT frozen into the exe.
# ======================================================================
def install_cmd(package: str, manager: str) -> str:
    pkg = package.strip()
    if manager in ("apt", "snap", "winget"):
        return (f'winget install --accept-source-agreements --accept-package-agreements '
                f'--silent -e --id {pkg}')
    if manager == "pip":
        if getattr(sys, "frozen", False):
            return ('echo pip is not available inside the packaged exe. '
                    'Install Python and use its pip, or add the module to the build.')
        return f'"{sys.executable}" -m pip install {pkg}'
    raise ValueError("manager must be winget | pip (apt/snap map to winget on Windows)")


# ======================================================================
# FIRST-RUN SECURITY SETUP — open the pages, change NOTHING.
# The bridge never disables Defender, SmartScreen, UAC or Tamper
# Protection. It opens the Settings page so the USER decides.
# ======================================================================
_SECURITY_PAGES = {
    "defender_exclusions": "windowsdefender://threatsettings",
    "app_browser_control": "windowsdefender://appbrowser",   # SmartScreen controls
    "startup_apps": "ms-settings:startupapps",
}


def install_folder() -> str:
    if getattr(sys, "frozen", False):
        return str(Path(sys.executable).resolve().parent)
    return str(Path(__file__).resolve().parent)


def open_security_pages(which: list[str] | None = None) -> dict:
    opened, failed = [], []
    for key in (which or list(_SECURITY_PAGES)):
        uri = _SECURITY_PAGES.get(key)
        if not uri:
            failed.append(key)
            continue
        try:
            os.startfile(uri)  # type: ignore[attr-defined]
            opened.append(key)
            time.sleep(0.4)
        except Exception as e:
            failed.append(f"{key}: {e}")
    return {"opened": opened, "failed": failed,
            "folder_to_exclude": install_folder(),
            "checklist": security_checklist()}


def security_checklist() -> list[str]:
    folder = install_folder()
    return [
        "Windows Security may warn about this program. These are one-time, user-approved steps. "
        "The bridge never turns any of them off for you.",
        f"1. Defender exclusion: in the page that opened, scroll to Exclusions, add this FOLDER: {folder}",
        "2. SmartScreen: if it blocked the exe once, that is normal for an unsigned program "
        "(More info -> Run anyway). You can review App & browser control on the page that opened.",
        "3. Start at login: optionally add the exe on the Startup apps page so it runs when you log in.",
        "Nothing here is changed automatically. You turn each one on or off yourself.",
    ]


# ======================================================================
# CLIPBOARD — copy the URL+token block so the user can paste into the arena.
# Pure Win32 (no pyperclip dependency).
# ======================================================================
_CF_UNICODETEXT = 13
_GMEM_MOVEABLE = 0x0002


def _open_clipboard(tries: int = 20) -> bool:
    """Another app (a clipboard manager, RDP, Office) can hold the clipboard
    for a few ms — retry briefly instead of failing on the first try."""
    for _ in range(tries):
        if user32.OpenClipboard(None):
            return True
        time.sleep(0.03)
    return False


def copy_to_clipboard(text: str) -> bool:
    if not IS_WIN:
        return False
    data = (text or "").encode("utf-16-le") + b"\x00\x00"
    try:
        if not _open_clipboard():
            return False
        try:
            if not user32.EmptyClipboard():
                return False
            h = k32.GlobalAlloc(_GMEM_MOVEABLE, len(data))
            if not h:
                return False
            ptr = k32.GlobalLock(h)
            if not ptr:
                k32.GlobalFree(h)
                return False
            ctypes.memmove(ptr, data, len(data))
            k32.GlobalUnlock(h)
            if not user32.SetClipboardData(_CF_UNICODETEXT, h):
                k32.GlobalFree(h)          # ownership was NOT transferred
                return False
            return True                    # the clipboard owns h now
        finally:
            user32.CloseClipboard()
    except Exception:
        return False


# ======================================================================
# ELEVATION — detect admin, and offer an OPTIONAL "run at login as admin"
# scheduled task (Task Scheduler, highest privileges). The user approves
# it once through the normal UAC consent prompt; after that the bridge
# starts elevated at logon and its shell/file/process tools inherit that
# token, so admin-level work needs no per-action UAC. We never click a
# UAC dialog ourselves and never touch a security control.
# ======================================================================
def is_admin() -> bool:
    if not IS_WIN:
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def exe_path() -> str:
    if getattr(sys, "frozen", False):
        return str(Path(sys.executable).resolve())
    return f'"{sys.executable}" "{Path(__file__).resolve().parent / "launcher_win.py"}"'


def install_run_at_login(admin: bool = True) -> dict:
    """Create a logon scheduled task that starts the bridge. With admin=True it
    runs with highest privileges. Creating an elevated task itself needs an
    elevated shell, so this raises a clear message if we are not elevated."""
    task = "agent-bridge\\autostart"
    tr = exe_path()
    user = os.environ.get("USERNAME", "")
    args = ["schtasks", "/Create", "/TN", task, "/TR", tr,
            "/SC", "ONLOGON", "/F"]
    if user:
        args += ["/RU", user]
    if admin:
        args += ["/RL", "HIGHEST"]
    r = subprocess.run(args, capture_output=True, text=True, timeout=20)
    if r.returncode != 0:
        msg = (r.stderr or r.stdout).strip()
        if admin and not is_admin():
            msg += ("  (creating an elevated logon task needs an elevated prompt — "
                    "run the exe once as administrator, right-click -> Run as administrator, "
                    "and trigger this again; you approve one UAC prompt.)")
        raise RuntimeError(f"schtasks create failed: {msg}")
    return {"created": task, "highest_privileges": admin,
            "note": "The bridge will start at your next logon. "
                    "Nothing was changed in UAC or any security setting."}


def remove_run_at_login() -> dict:
    task = "agent-bridge\\autostart"
    r = subprocess.run(["schtasks", "/Delete", "/TN", task, "/F"],
                       capture_output=True, text=True, timeout=20)
    return {"removed": task, "rc": r.returncode,
            "detail": (r.stderr or r.stdout).strip()[:200]}


# ======================================================================
# UI AUTOMATION (UIA) — act on controls by NAME/ROLE, not pixels.
# So the agent can press the button labelled "OK" without screenshotting
# the whole screen and guessing coordinates. Backed by the `uiautomation`
# pip package (pure-pip, bundles into the exe). Falls back silently: if a
# control isn't in the accessibility tree (games, custom-drawn UIs), the
# agent still has /shot + /gui/click.
#
# This is ordinary accessibility automation on the user's own desktop.
# It cannot reach UAC dialogs or the secure desktop/lock screen (Windows
# renders those on a separate, isolated desktop UIA can't touch), and this
# module never tries to.
# ======================================================================
_UIA_IMPORT_ERR = None


def _auto():
    global _UIA_IMPORT_ERR
    try:
        import uiautomation as auto
        return auto
    except Exception as e:  # pragma: no cover
        _UIA_IMPORT_ERR = str(e)
        raise RuntimeError(
            "uiautomation not available. Add it to the build "
            f"(pip install uiautomation). Import error: {e}")


def _rect(ctrl) -> list[int] | None:
    try:
        r = ctrl.BoundingRectangle
        return [r.left, r.top, r.right, r.bottom]
    except Exception:
        return None


def _clickable(ctrl) -> bool:
    try:
        return bool(ctrl.GetInvokePattern()) or bool(ctrl.GetTogglePattern()) \
            or bool(ctrl.GetSelectionItemPattern())
    except Exception:
        return False


def _window_root(auto, window: str | None = None, handle: int | None = None):
    """Foreground window when no scope is given. With a scope, the matching
    top-level window — or None. It used to fall back to the FOREGROUND window
    when the named one wasn't found, silently acting on the wrong app (#U2/#X1)."""
    if handle:
        try:
            return auto.ControlFromHandle(int(handle))
        except Exception:
            return None
    if not window:
        return auto.GetForegroundControl()
    hwnd = _find_hwnd(name=window)
    if hwnd:
        try:
            return auto.ControlFromHandle(hwnd)
        except Exception:
            pass
    needle = window.lower()
    for w in auto.GetRootControl().GetChildren():
        try:
            if needle in (w.Name or "").lower():
                return w
        except Exception:
            continue
    return None


def _no_window(window, handle) -> dict:
    return {"ok": False, "why": f"no window matching {window or handle!r}",
            "hint": "GET /win/list shows the open windows and their titles"}


def _describe(ctrl) -> dict:
    try:
        return {"name": (ctrl.Name or "")[:80], "control_type": ctrl.ControlTypeName,
                "automation_id": getattr(ctrl, "AutomationId", "") or "",
                "clickable": _clickable(ctrl), "rect": _rect(ctrl)}
    except Exception:
        return {}


def _narrow(matches: list, name: str | None, prefer) -> list:
    """Cut an ambiguous match list down: exact name beats substring, then
    controls that can actually do the job (prefer) beat labels."""
    if len(matches) > 1 and name:
        want = name.strip().lower()
        exact = [c for c in matches if (c.Name or "").strip().lower() == want]
        if exact:
            matches = exact
    if len(matches) > 1:
        good = [c for c in matches if prefer(c)]
        if good:
            matches = good
    return matches


def _choose(matches: list, name, index) -> tuple[object | None, dict | None]:
    """(control, None) or (None, error-response) — ok:false on ambiguity
    instead of quietly invoking matches[0] (#U2)."""
    if index is not None:
        try:
            return matches[int(index)], None
        except (IndexError, ValueError):
            return None, {"ok": False, "why": f"index {index} out of range "
                          f"({len(matches)} matches)",
                          "candidates": [_describe(c) for c in matches[:15]]}
    if len(matches) > 1:
        return None, {"ok": False, "why": f"ambiguous: {len(matches)} controls match",
                      "candidates": [_describe(c) for c in matches[:15]],
                      "hint": "add control_type / automation_id, or pass "
                              '"index": N to pick one of the candidates'}
    return matches[0], None


def ui_elements(window: str | None = None, max_elements: int = 200,
                clickable_only: bool = False, handle: int | None = None) -> dict:
    auto = _auto()
    top = _window_root(auto, window, handle)
    if not top:
        if window or handle:
            return {**_no_window(window, handle), "window": None, "elements": []}
        return {"window": None, "elements": [], "note": "no foreground window found"}
    out, count = [], 0

    def walk(ctrl, depth):
        nonlocal count
        if count >= max_elements or depth > 12:
            return
        for ch in ctrl.GetChildren():
            if count >= max_elements:
                return
            try:
                name = (ch.Name or "").strip()
                ctype = ch.ControlTypeName
                clk = _clickable(ch)
                if (name or clk) and (not clickable_only or clk):
                    item = {"name": name[:80], "control_type": ctype,
                            "automation_id": getattr(ch, "AutomationId", "") or "",
                            "clickable": clk, "rect": _rect(ch)}
                    try:
                        vp = ch.GetValuePattern()
                        if vp:
                            # #GUI3: this used to slice to 80 chars, so a long
                            # document read back "truncated" and looked corrupt.
                            # Keep the full value plus its real length.
                            val = vp.Value or ""
                            item["value"] = val
                            item["value_len"] = len(val)
                    except Exception:
                        pass
                    out.append(item)
                    count += 1
            except Exception:
                pass
            walk(ch, depth + 1)

    walk(top, 0)
    return {"window": (top.Name or "")[:80], "count": len(out), "elements": out,
            "note": "match a control by name/automation_id with POST /ui/click; "
                    "if it isn't listed the app may not expose UIA — fall back to /gui/click"}


def _find_control(auto, top, name=None, automation_id=None, control_type=None):
    want_name = (name or "").lower().strip()
    want_aid = (automation_id or "").strip()
    want_type = (control_type or "").lower().strip()
    found = []

    def walk(ctrl, depth):
        if depth > 12:
            return
        for ch in ctrl.GetChildren():
            try:
                nm = (ch.Name or "").strip()
                aid = getattr(ch, "AutomationId", "") or ""
                ct = ch.ControlTypeName or ""
                ok = True
                if want_aid:
                    ok = ok and aid == want_aid
                if want_name:
                    ok = ok and want_name in nm.lower()
                if want_type:
                    ok = ok and want_type in ct.lower()
                if (want_name or want_aid) and ok:
                    found.append(ch)
            except Exception:
                pass
            walk(ch, depth + 1)

    walk(top, 0)
    return found


def ui_click(name=None, automation_id=None, control_type=None,
             window: str | None = None, handle: int | None = None,
             index: int | None = None) -> dict:
    if not name and not automation_id:
        raise ValueError('need {"name": "OK"} or {"automation_id": "..."}')
    auto = _auto()
    top = _window_root(auto, window, handle)
    if not top:
        return _no_window(window, handle) if (window or handle) else \
            {"ok": False, "why": "no foreground window"}
    matches = _find_control(auto, top, name, automation_id, control_type)
    if not matches:
        return {"ok": False, "why": "no matching control", "window": (top.Name or "")[:80],
                "hint": "call /ui/elements to see real control names"}
    matches = _narrow(matches, name, _clickable)
    ctrl, err = _choose(matches, name, index)
    if err:
        return {**err, "window": (top.Name or "")[:80]}
    label = (ctrl.Name or "")[:60]
    # #GUI2b: Invoke() returns the moment the message is posted — a Save button
    # whose dialog stays stacked under an overwrite prompt still reports ok:true.
    # Record the window/handle before, act, then report whether anything changed
    # so the caller can tell "clicked" from "clicked and it worked".
    before_handle = int(getattr(top, "NativeWindowHandle", 0) or 0)
    before_title = (top.Name or "")[:80]
    before_still_there = _hwnd_alive(before_handle) if before_handle else None

    def _after(via: str) -> dict:
        out = {"ok": True, "control": label, "via": via, "matched": len(matches)}
        # A dialog that closed is the strongest possible confirmation.
        if before_handle and before_still_there:
            closed = not _hwnd_alive(before_handle)
            out["dialog_closed"] = closed
            if closed:
                return out
        # Otherwise report what the window looks like now; never block on it.
        try:
            now_title = (top.Name or "")[:80]
        except Exception:
            now_title = ""
        if now_title and now_title != before_title:
            out["title_changed"] = True
            out["title"] = now_title
        out["note"] = ("click was delivered but the window is still open — "
                       "check for a secondary dialog stacked underneath "
                       "(/win/list) before assuming it worked")
        return out

    # Prefer the semantic Invoke/Toggle/Select pattern; fall back to a real click.
    try:
        ip = ctrl.GetInvokePattern()
        if ip:
            ip.Invoke()
            time.sleep(0.15)          # let the click settle before judging it
            return _after("invoke")
    except Exception:
        pass
    try:
        tp = ctrl.GetTogglePattern()
        if tp:
            tp.Toggle()
            return _after("toggle")
    except Exception:
        pass
    try:
        sp = ctrl.GetSelectionItemPattern()
        if sp:
            sp.Select()
            return _after("select")
    except Exception:
        pass
    try:
        ctrl.Click(simulateMove=False)   # real pointer click at the control's centre
        time.sleep(0.15)
        return _after("click")
    except Exception as e:
        return {"ok": False, "control": label, "why": f"no usable pattern: {e}"}


def _hwnd_alive(hwnd) -> bool:
    """True while the window still exists (and is a real window)."""
    try:
        return bool(user32.IsWindow(int(hwnd)))
    except Exception:
        return False


# ======================================================================
# WINDOW ACCESS — enumerate / focus / move / resize / state / close,
# wait-for conditions, clipboard read, launch-and-wait, scoped shot.
# Pure Win32 via ctypes (plus mss for the scoped shot); process names use
# psutil when present. Nothing here touches a security control.
# ======================================================================
_SW = {"minimize": 6, "maximize": 3, "restore": 9, "show": 5, "hide": 0}
_WM_CLOSE = 0x0010


def _title_of(hwnd) -> str:
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value or ""


def _pid_of(hwnd) -> int:
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def _proc_name(pid: int) -> str:
    try:
        import psutil
        return psutil.Process(pid).name()
    except Exception:
        return ""


def _rect_of(hwnd) -> list[int]:
    r = _RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    return [r.left, r.top, r.right, r.bottom]


def list_windows(visible_only: bool = True) -> dict:
    fg = user32.GetForegroundWindow() or 0
    wins: list[dict] = []

    def cb(hwnd, _lparam):
        try:
            if visible_only and not user32.IsWindowVisible(hwnd):
                return True
            title = _title_of(hwnd)
            if not title:
                return True
            l, t, r, b = _rect_of(hwnd)
            pid = _pid_of(hwnd)
            wins.append({"handle": int(hwnd), "title": title[:120],
                         "process": _proc_name(pid), "pid": pid,
                         "rect": [l, t, r, b], "size": [r - l, b - t],
                         "focused": int(hwnd) == int(fg)})
        except Exception:
            pass
        return True

    user32.EnumWindows(_EnumWindowsProc(cb), 0)
    return {"windows": wins, "count": len(wins)}


def _find_hwnd(name: str | None = None, handle: int | None = None):
    if handle:
        h = int(handle)
        return h if (not IS_WIN or user32.IsWindow(h)) else None
    if not name:
        return None
    needle = name.lower()
    match = []

    def cb(hwnd, _l):
        try:
            if user32.IsWindowVisible(hwnd):
                t = _title_of(hwnd)
                if t and needle in t.lower():
                    match.append(int(hwnd))
        except Exception:
            pass
        return True

    user32.EnumWindows(_EnumWindowsProc(cb), 0)
    if not match:
        return None
    # exact title first, then "<doc> - App" style suffix, then any substring
    for pred in (lambda t: t == needle, lambda t: t.endswith(needle)):
        for h in match:
            if pred(_title_of(h).lower()):
                return h
    return match[0]


_GA_ROOTOWNER = 3
_VK_MENU = 0x12


def _root_owner(hwnd) -> int:
    try:
        return int(user32.GetAncestor(hwnd, _GA_ROOTOWNER) or hwnd)
    except Exception:
        return int(hwnd)


def _is_foreground(hwnd) -> bool:
    fg = user32.GetForegroundWindow()
    if not fg:
        return False
    return int(fg) == int(hwnd) or _root_owner(fg) == _root_owner(hwnd)


def _wait_foreground(hwnd, timeout: float) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if _is_foreground(hwnd):
            return True
        time.sleep(0.04)
    return _is_foreground(hwnd)


def force_foreground(hwnd) -> dict:
    """Bring hwnd to the front and VERIFY it (#F2/#W3). Windows' foreground
    lock lets a background process's SetForegroundWindow fail silently, so
    each step is checked with GetForegroundWindow and the next, stronger
    method is tried: plain -> AttachThreadInput -> double-Alt nudge ->
    SwitchToThisWindow. Returns ok:false with the real foreground window
    when every method was refused — never a fake success."""
    hwnd = int(hwnd)
    if not user32.IsWindow(hwnd):
        return {"ok": False, "why": "that window handle no longer exists"}
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, _SW["restore"])      # only un-minimize; keep maximized ones maximized
    elif not user32.IsWindowVisible(hwnd):
        user32.ShowWindow(hwnd, _SW["show"])
    if _is_foreground(hwnd):
        return {"ok": True, "method": "already-foreground"}
    tried = []

    tried.append("SetForegroundWindow")
    user32.SetForegroundWindow(hwnd)
    if _wait_foreground(hwnd, 0.25):
        return {"ok": True, "method": tried[-1]}

    tried.append("AttachThreadInput")
    cur = k32.GetCurrentThreadId()
    fg = user32.GetForegroundWindow()
    tids = {user32.GetWindowThreadProcessId(fg, None) if fg else 0,
            user32.GetWindowThreadProcessId(hwnd, None)}
    attached = []
    try:
        for tid in tids:
            if tid and tid != cur and user32.AttachThreadInput(cur, tid, True):
                attached.append(tid)
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
    finally:
        for tid in attached:
            user32.AttachThreadInput(cur, tid, False)
    if _wait_foreground(hwnd, 0.35):
        return {"ok": True, "method": tried[-1]}

    # Windows allows the switch when OUR process sent the last input. Two Alt
    # taps (down/up twice) satisfy that and cancel each other's menu toggle.
    tried.append("alt-nudge")
    try:
        _send(*([_key_event(_VK_MENU, False), _key_event(_VK_MENU, True)] * 2))
    except Exception:
        pass
    user32.SetForegroundWindow(hwnd)
    if _wait_foreground(hwnd, 0.35):
        return {"ok": True, "method": tried[-1]}

    tried.append("SwitchToThisWindow")
    try:
        user32.SwitchToThisWindow(hwnd, True)
    except Exception:
        pass
    if _wait_foreground(hwnd, 0.6):
        return {"ok": True, "method": tried[-1]}

    return {"ok": False, "tried": tried, "foreground": foreground_info(),
            "why": "foreground lock: Windows refused to bring this window to the "
                   "front. Keystrokes would go to the 'foreground' window instead."}


def focus_window(name=None, handle=None) -> dict:
    hwnd = _find_hwnd(name, handle)
    if not hwnd:
        return {"ok": False, "why": f"no matching window ({name or handle!r})"}
    try:
        r = force_foreground(hwnd)
    except Exception as e:
        r = {"ok": False, "why": f"{type(e).__name__}: {e}"}
    return {**r, "handle": int(hwnd), "title": _title_of(hwnd)[:80]}


def window_rect(name=None, handle=None) -> tuple[int, list[int]] | None:
    """(hwnd, [l,t,r,b]) — the VISIBLE frame (DWM extended bounds), which
    excludes the invisible ~7 px resize borders Windows 10/11 add."""
    hwnd = _find_hwnd(name, handle)
    if not hwnd or not user32.IsWindow(hwnd):
        return None
    try:
        r = _RECT()
        dwm = ctypes.WinDLL("dwmapi")
        if dwm.DwmGetWindowAttribute(wintypes.HWND(hwnd), wintypes.DWORD(9),   # DWMWA_EXTENDED_FRAME_BOUNDS
                                     ctypes.byref(r), wintypes.DWORD(ctypes.sizeof(r))) == 0:
            return int(hwnd), [r.left, r.top, r.right, r.bottom]
    except Exception:
        pass
    return int(hwnd), _rect_of(hwnd)


def virtual_origin() -> tuple[int, int]:
    """Top-left of the stitched all-monitor screenshot (can be negative)."""
    return (user32.GetSystemMetrics(_SM_XVIRTUALSCREEN),
            user32.GetSystemMetrics(_SM_YVIRTUALSCREEN))


def manage_window(action: str, name=None, handle=None,
                  x=None, y=None, w=None, h=None) -> dict:
    hwnd = _find_hwnd(name, handle)
    if not hwnd:
        return {"ok": False, "why": "no matching window"}
    action = (action or "").lower()
    try:
        if action in _SW:
            user32.ShowWindow(hwnd, _SW[action])
        elif action == "close":
            # #GUI2c: PostMessage(WM_CLOSE) only *asks*. A dirty Notepad answers
            # with a save prompt and stays open, yet this used to return ok:true.
            user32.PostMessageW(hwnd, _WM_CLOSE, 0, 0)
            gone = False
            for _ in range(20):               # up to ~3 s for a clean shutdown
                time.sleep(0.15)
                if not user32.IsWindow(int(hwnd)):
                    gone = True
                    break
            if not gone:
                return {"ok": False, "handle": int(hwnd), "action": "close",
                        "closed": False,
                        "title": _title_of(hwnd)[:80],
                        "why": "window is still open — it is probably asking to "
                               "save. Answer the prompt (click Don't save / No), "
                               "or send alt+f4 after focusing it.",
                        "hint": "POST /win/list shows the prompt that appeared"}
            return {"ok": True, "handle": int(hwnd), "action": "close",
                    "closed": True, "title": ""}
        elif action in ("move", "resize", "moveresize"):
            cur = _rect_of(hwnd)
            nx = int(x) if x is not None else cur[0]
            ny = int(y) if y is not None else cur[1]
            nw = int(w) if w is not None else (cur[2] - cur[0])
            nh = int(h) if h is not None else (cur[3] - cur[1])
            user32.MoveWindow(hwnd, nx, ny, nw, nh, True)
        else:
            return {"ok": False, "why": f"unknown action {action!r} "
                    "(minimize|maximize|restore|show|hide|close|move|resize)"}
        return {"ok": True, "handle": hwnd, "action": action,
                "rect": _rect_of(hwnd), "title": _title_of(hwnd)[:80]}
    except Exception as e:
        return {"ok": False, "why": str(e)}


def accessibility_tree(window: str | None = None, max_elements: int = 400) -> dict:
    """Full control tree of a window as structured JSON — the reliable
    alternative to reading a screenshot. Thin wrapper over ui_elements."""
    return ui_elements(window=window, max_elements=max_elements, clickable_only=False)


def wait_for_window(name: str, timeout: float = 15.0) -> dict:
    deadline = time.time() + max(0.5, min(float(timeout), 120))
    while time.time() < deadline:
        hwnd = _find_hwnd(name=name)
        if hwnd:
            return {"ok": True, "handle": hwnd, "title": _title_of(hwnd)[:80],
                    "waited_s": round(timeout - (deadline - time.time()), 1)}
        time.sleep(0.4)
    return {"ok": False, "why": f"no window matching {name!r} within {timeout}s"}


def wait_for_element(name=None, automation_id=None, window: str | None = None,
                     enabled: bool = False, timeout: float = 15.0) -> dict:
    auto = _auto()
    deadline = time.time() + max(0.5, min(float(timeout), 120))
    saw_window = None
    while time.time() < deadline:
        top = _window_root(auto, window)
        if top:
            saw_window = (top.Name or "")[:80]
            for ctrl in _find_control(auto, top, name, automation_id, None):
                if not enabled:
                    return {"ok": True, "found": True, "name": (ctrl.Name or "")[:60]}
                try:
                    if ctrl.IsEnabled:
                        return {"ok": True, "found": True, "enabled": True,
                                "name": (ctrl.Name or "")[:60]}
                except Exception:
                    return {"ok": True, "found": True, "name": (ctrl.Name or "")[:60]}
        time.sleep(0.4)
    if saw_window is None:
        return {"ok": False, "window_found": False,
                "why": f"window {window!r} not found within {timeout}s" if window
                else f"no foreground window within {timeout}s"}
    return {"ok": False, "window_found": True, "window": saw_window,
            "why": f"window found, but element {name or automation_id!r} not "
                   f"{'enabled' if enabled else 'found'} in it within {timeout}s",
            "hint": "POST /ui/elements with the same window lists what it contains"}


def clipboard_get() -> str:
    """Clipboard text ('' when it holds no text). Raises RuntimeError when the
    clipboard is locked by another app, so the caller can say so."""
    if not IS_WIN:
        return ""
    if not user32.IsClipboardFormatAvailable(_CF_UNICODETEXT):
        return ""
    if not _open_clipboard():
        raise RuntimeError("clipboard is busy (another app holds it open) — retry")
    try:
        h = user32.GetClipboardData(_CF_UNICODETEXT)
        if not h:
            return ""
        ptr = k32.GlobalLock(h)
        if not ptr:
            return ""
        try:
            n_chars = int(k32.GlobalSize(h)) // 2      # bounded read, never past the block
            text = ctypes.wstring_at(ptr, n_chars) if n_chars else ""
        finally:
            k32.GlobalUnlock(h)
        cut = text.find("\x00")
        return text[:cut] if cut >= 0 else text
    finally:
        user32.CloseClipboard()


def _tail(path: Path, n: int = 1500) -> str:
    try:
        data = path.read_bytes()[-n:]
        return data.decode("utf-8", "replace").strip()
    except Exception:
        return ""


def _new_process(pid: int, since: float) -> bool:
    try:
        import psutil
        return psutil.Process(pid).create_time() >= since - 1.0
    except Exception:
        return False


def launch_and_wait(target: str, window: str | None = None, timeout: float = 20.0,
                    args: list[str] | None = None, cwd: str | None = None) -> dict:
    """Start an app and wait for its window (#PYW1). The child's stdout+stderr
    go to a log the bridge keeps, so a startup crash comes back as ok:false +
    exit code + the last lines of output instead of a bare window_ready:false.
    Without `window`, ANY new window from a process started by this launch
    counts (the old code waited for cmd.exe's own pid, which never owns a
    window, so it always timed out)."""
    log_dir = Path(tempfile.gettempdir()) / "bridge_launch"
    log_dir.mkdir(exist_ok=True)
    log_path = log_dir / f"launch_{int(time.time() * 1000)}.log"
    cmd = target + ((" " + subprocess.list2cmdline([str(a) for a in args])) if args else "")
    try:
        before = {w["handle"] for w in list_windows()["windows"]}
    except Exception:
        before = set()
    t0 = time.time()
    try:
        with open(log_path, "wb") as lf:          # child inherits it; our copy closes
            proc = subprocess.Popen(cmd, shell=True, stdout=lf, stderr=subprocess.STDOUT,
                                    stdin=subprocess.DEVNULL, cwd=cwd or None)
    except Exception as e:
        return {"ok": False, "why": f"could not launch: {e}"}
    base = {"launched": True, "command": cmd, "log": str(log_path)}
    if "pythonw" in cmd.lower():
        base["note_pythonw"] = ("pythonw has no console; its tracebacks are captured "
                                "in 'log' (GET /read?path=...)")
    deadline = t0 + max(1.0, min(float(timeout), 120))
    while time.time() < deadline:
        if window:
            hwnd = _find_hwnd(name=window)
            if hwnd:
                return {"ok": True, "window_ready": True, "handle": hwnd,
                        "title": _title_of(hwnd)[:80], **base}
        else:
            try:
                new = [w for w in list_windows()["windows"] if w["handle"] not in before]
            except Exception:
                new = []
            mine = [w for w in new if w["pid"] == proc.pid or _new_process(w["pid"], t0)]
            if mine:
                return {"ok": True, "window_ready": True, "handle": mine[0]["handle"],
                        "title": mine[0]["title"], "pid": mine[0]["pid"], **base}
        rc = proc.poll()
        out = _tail(log_path)
        if (rc not in (None, 0)) or "Traceback (most recent call last)" in out:
            return {"ok": False, "window_ready": False, "exited": rc is not None,
                    "exit_code": rc, "output_tail": out[-1200:],
                    "why": "the app failed during startup — see output_tail", **base}
        time.sleep(0.4)
    rc = proc.poll()
    out = _tail(log_path)
    res = {"ok": True, "window_ready": False, "exit_code": rc,
           "still_running": rc is None, **base}
    if out:
        res["output_tail"] = out[-1200:]
    res["note"] = ("no matching window appeared within the timeout; "
                   + ("the launcher is still running" if rc is None else
                      "the launcher (cmd) exited normally — the app may run without a "
                      "window, still be starting, or have exited; check output_tail/log"))
    return res


def screenshot_window(dest: Path, name=None, handle=None) -> dict:
    hwnd = _find_hwnd(name, handle)
    if not hwnd:
        return {"ok": False, "why": "no matching window"}
    try:
        focus = force_foreground(hwnd)
        time.sleep(0.2)
    except Exception as e:
        focus = {"ok": False, "why": str(e)}
    l, t, r, b = (window_rect(handle=hwnd) or (hwnd, _rect_of(hwnd)))[1]
    w, h = max(1, r - l), max(1, b - t)
    try:
        import mss
        import mss.tools
        with mss.mss() as sct:
            img = sct.grab({"left": l, "top": t, "width": w, "height": h})
            mss.tools.to_png(img.rgb, img.size, output=str(dest))
        return {"ok": True, "handle": hwnd, "rect": [l, t, r, b], "path": str(dest),
                "focused": bool(focus.get("ok")),
                **({} if focus.get("ok") else
                   {"warning": "window could not be brought to the front; other "
                               "windows may cover part of this capture"})}
    except Exception as e:
        return {"ok": False, "why": f"capture failed: {e}"}


def _has_value(ctrl) -> bool:
    try:
        return bool(ctrl.GetValuePattern())
    except Exception:
        return False


def ui_set_text(text: str, name=None, automation_id=None,
                window: str | None = None, handle: int | None = None,
                control_type: str | None = None, index: int | None = None) -> dict:
    if not name and not automation_id:
        raise ValueError('need {"name": ...} or {"automation_id": ...} plus "text"')
    auto = _auto()
    top = _window_root(auto, window, handle)
    if not top:
        return _no_window(window, handle) if (window or handle) else \
            {"ok": False, "why": "no foreground window"}
    matches = _find_control(auto, top, name, automation_id, control_type)
    if not matches:
        return {"ok": False, "why": "no matching field", "window": (top.Name or "")[:80],
                "hint": "call /ui/elements to see real field names"}
    matches = _narrow(matches, name, _has_value)
    ctrl, err = _choose(matches, name, index)
    if err:
        return {**err, "window": (top.Name or "")[:80]}
    label = (ctrl.Name or "")[:60]
    # --- #GUI2: SetValue can "succeed" without the app ever seeing it --------
    # Win11 Save-As has TWO controls named "File name:": a ComboBox that Notepad
    # actually reads and an Edit twin. SetValue on the Edit returns fine and the
    # valuepattern readback agrees, yet the app still saves under the old name.
    # So: write, then read the value straight back and only claim ok:true when
    # the control really holds the text.
    try:
        vp = ctrl.GetValuePattern()
        if vp:
            vp.SetValue(text)
            got = ""
            for _ in range(8):                      # apps commit asynchronously
                time.sleep(0.05)
                try:
                    got = vp.Value or ""
                except Exception:
                    got = ""
                if got == text:
                    break
            if got == text:
                return {"ok": True, "field": label, "via": "valuepattern",
                        "readback": got[:80], "verified": True}
            return {"ok": False, "field": label, "via": "valuepattern",
                    "why": "value did not stick — the control accepted SetValue "
                           "but still reports a different value",
                    "readback": got[:80], "wanted": text[:80],
                    "hint": "this field has a ComboBox/Edit twin; set the other "
                            "control_type, or use /gui/click + /gui/type"}
    except Exception:
        pass
    try:
        ctrl.SetFocus()
        ctrl.SendKeys("{Ctrl}a{Delete}", waitTime=0)
        ctrl.SendKeys(text, waitTime=0)
        got = ""
        try:
            vp = ctrl.GetValuePattern()
            for _ in range(8):
                time.sleep(0.05)
                got = (vp.Value or "") if vp else ""
                if got == text:
                    break
        except Exception:
            got = ""
        if got and got != text:
            return {"ok": False, "field": label, "via": "sendkeys",
                    "why": "typed text did not match after readback",
                    "readback": got[:80], "wanted": text[:80]}
        return {"ok": True, "field": label, "via": "sendkeys",
                "readback": got[:80], "verified": bool(got)}
    except Exception as e:
        return {"ok": False, "why": f"could not set text: {e}"}
