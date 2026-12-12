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
def _key_event(vk: int, up: bool) -> _INPUT:
    ki = _KEYBDINPUT(vk, 0, _KEYUP if up else 0, 0, None)
    return _INPUT(_INPUT_KEYBOARD, _INPUT_UNION(ki=ki))


def _unicode_event(code_unit: int, up: bool) -> _INPUT:
    flags = _UNICODE | (_KEYUP if up else 0)
    ki = _KEYBDINPUT(0, code_unit, flags, 0, None)
    return _INPUT(_INPUT_KEYBOARD, _INPUT_UNION(ki=ki))


def type_text(text: str) -> dict:
    """Type any text, any language — KEYEVENTF_UNICODE sends UTF-16 code units,
    so characters beyond the BMP (emoji, etc.) go out as their surrogate pair."""
    data = text.encode("utf-16-le")
    for i in range(0, len(data), 2):
        unit = data[i] | (data[i + 1] << 8)
        _send(_unicode_event(unit, False))
        _send(_unicode_event(unit, True))
    return {"typed": len(text)}


# Friendly key names -> Windows virtual-key codes (mirrors the Linux _KEYCODES names)
_VK = {
    "esc": 0x1B, "enter": 0x0D, "tab": 0x09, "space": 0x20, "backspace": 0x08,
    "left": 0x25, "right": 0x27, "up": 0x26, "down": 0x28,
    "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
    "delete": 0x2E, "insert": 0x2D, "minus": 0xBD, "equal": 0xBB,
}
_VK.update({c: 0x41 + i for i, c in enumerate("abcdefghijklmnopqrstuvwxyz")})
_VK.update({str(d): 0x30 + d for d in range(10)})
_VK.update({f"f{i}": 0x70 + (i - 1) for i in range(1, 13)})  # F1=0x70 .. F12=0x7B
_VK_MODS = {"ctrl": 0x11, "control": 0x11, "alt": 0x12, "shift": 0x10,
            "super": 0x5B, "meta": 0x5B, "win": 0x5B}


def key_combo(combo: str) -> dict:
    parts = [k.strip().lower() for k in str(combo).split("+") if k.strip()]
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
        n = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        return buf.value or ""
    except Exception:
        return ""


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
def copy_to_clipboard(text: str) -> bool:
    if not IS_WIN:
        return False
    CF_UNICODETEXT = 13
    GMEM_MOVEABLE = 0x0002
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    try:
        if not user32.OpenClipboard(None):
            return False
        try:
            user32.EmptyClipboard()
            buf = ctypes.create_unicode_buffer(text)
            size = ctypes.sizeof(buf)
            h = k32.GlobalAlloc(GMEM_MOVEABLE, size)
            if not h:
                return False
            ptr = k32.GlobalLock(h)
            ctypes.memmove(ptr, buf, size)
            k32.GlobalUnlock(h)
            user32.SetClipboardData(CF_UNICODETEXT, h)
            return True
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


def _window_root(auto, window: str | None):
    """Foreground window by default, or the top-level window whose title/name
    contains `window`."""
    if not window:
        return auto.GetForegroundControl()
    needle = window.lower()
    root = auto.GetRootControl()
    for w in root.GetChildren():
        try:
            if needle in (w.Name or "").lower():
                return w
        except Exception:
            continue
    return auto.GetForegroundControl()


def ui_elements(window: str | None = None, max_elements: int = 200,
                clickable_only: bool = False) -> dict:
    auto = _auto()
    top = _window_root(auto, window)
    if not top:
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
                            item["value"] = (vp.Value or "")[:80]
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
             window: str | None = None) -> dict:
    if not name and not automation_id:
        raise ValueError('need {"name": "OK"} or {"automation_id": "..."}')
    auto = _auto()
    top = _window_root(auto, window)
    if not top:
        return {"ok": False, "why": "no foreground window"}
    matches = _find_control(auto, top, name, automation_id, control_type)
    if not matches:
        return {"ok": False, "why": "no matching control",
                "hint": "call /ui/elements to see real control names"}
    ctrl = matches[0]
    label = (ctrl.Name or "")[:60]
    # Prefer the semantic Invoke/Toggle/Select pattern; fall back to a real click.
    try:
        ip = ctrl.GetInvokePattern()
        if ip:
            ip.Invoke()
            return {"ok": True, "control": label, "via": "invoke",
                    "matched": len(matches)}
    except Exception:
        pass
    try:
        tp = ctrl.GetTogglePattern()
        if tp:
            tp.Toggle()
            return {"ok": True, "control": label, "via": "toggle"}
    except Exception:
        pass
    try:
        sp = ctrl.GetSelectionItemPattern()
        if sp:
            sp.Select()
            return {"ok": True, "control": label, "via": "select"}
    except Exception:
        pass
    try:
        ctrl.Click(simulateMove=False)   # real pointer click at the control's centre
        return {"ok": True, "control": label, "via": "click"}
    except Exception as e:
        return {"ok": False, "control": label, "why": f"no usable pattern: {e}"}


# ======================================================================
# WINDOW ACCESS — enumerate / focus / move / resize / state / close,
# wait-for conditions, clipboard read, launch-and-wait, scoped shot.
# Pure Win32 via ctypes (plus mss for the scoped shot); process names use
# psutil when present. Nothing here touches a security control.
# ======================================================================
if IS_WIN:
    _EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


class _RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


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
    fg = user32.GetForegroundWindow()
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
        return int(handle)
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
    return match[0] if match else None


def focus_window(name=None, handle=None) -> dict:
    hwnd = _find_hwnd(name, handle)
    if not hwnd:
        return {"ok": False, "why": "no matching window"}
    try:
        user32.ShowWindow(hwnd, _SW["restore"])
        user32.SetForegroundWindow(hwnd)
        return {"ok": True, "handle": hwnd, "title": _title_of(hwnd)[:80]}
    except Exception as e:
        return {"ok": False, "why": str(e)}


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
            user32.PostMessageW(hwnd, _WM_CLOSE, 0, 0)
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
    while time.time() < deadline:
        top = _window_root(auto, window)
        if top:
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
    return {"ok": False, "why": f"element not "
            f"{'enabled' if enabled else 'found'} within {timeout}s"}


def clipboard_get() -> str:
    if not IS_WIN:
        return ""
    CF_UNICODETEXT = 13
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    try:
        if not user32.OpenClipboard(None):
            return ""
        try:
            h = user32.GetClipboardData(CF_UNICODETEXT)
            if not h:
                return ""
            ptr = k32.GlobalLock(h)
            text = ctypes.c_wchar_p(ptr).value or ""
            k32.GlobalUnlock(h)
            return text
        finally:
            user32.CloseClipboard()
    except Exception:
        return ""


def launch_and_wait(target: str, window: str | None = None,
                    timeout: float = 20.0) -> dict:
    """Start an app (path or name) and wait until a window shows up — by title
    if `window` is given, else by the new process's pid."""
    try:
        proc = subprocess.Popen(target, shell=True)
    except Exception as e:
        return {"ok": False, "why": f"could not launch: {e}"}
    deadline = time.time() + max(1.0, min(float(timeout), 120))
    while time.time() < deadline:
        if window:
            hwnd = _find_hwnd(name=window)
            if hwnd:
                return {"ok": True, "handle": hwnd, "title": _title_of(hwnd)[:80]}
        else:
            found = [w for w in list_windows()["windows"] if w["pid"] == proc.pid]
            if found:
                return {"ok": True, "handle": found[0]["handle"], "title": found[0]["title"]}
        time.sleep(0.5)
    return {"ok": True, "launched": True, "window_ready": False,
            "note": "app launched but no matching window appeared yet"}


def screenshot_window(dest: Path, name=None, handle=None) -> dict:
    hwnd = _find_hwnd(name, handle)
    if not hwnd:
        return {"ok": False, "why": "no matching window"}
    try:
        user32.ShowWindow(hwnd, _SW["restore"])
        user32.SetForegroundWindow(hwnd)
        time.sleep(0.2)
    except Exception:
        pass
    l, t, r, b = _rect_of(hwnd)
    w, h = max(1, r - l), max(1, b - t)
    try:
        import mss
        import mss.tools
        with mss.mss() as sct:
            img = sct.grab({"left": l, "top": t, "width": w, "height": h})
            mss.tools.to_png(img.rgb, img.size, output=str(dest))
        return {"ok": True, "handle": hwnd, "rect": [l, t, r, b], "path": str(dest)}
    except Exception as e:
        return {"ok": False, "why": f"capture failed: {e}"}


def ui_set_text(text: str, name=None, automation_id=None,
                window: str | None = None) -> dict:
    if not name and not automation_id:
        raise ValueError('need {"name": ...} or {"automation_id": ...} plus "text"')
    auto = _auto()
    top = _window_root(auto, window)
    if not top:
        return {"ok": False, "why": "no foreground window"}
    matches = _find_control(auto, top, name, automation_id, None)
    if not matches:
        return {"ok": False, "why": "no matching field",
                "hint": "call /ui/elements to see real field names"}
    ctrl = matches[0]
    try:
        vp = ctrl.GetValuePattern()
        if vp:
            vp.SetValue(text)
            return {"ok": True, "field": (ctrl.Name or "")[:60], "via": "valuepattern"}
    except Exception:
        pass
    try:
        ctrl.SetFocus()
        ctrl.SendKeys("{Ctrl}a{Delete}", waitTime=0)
        ctrl.SendKeys(text, waitTime=0)
        return {"ok": True, "field": (ctrl.Name or "")[:60], "via": "sendkeys"}
    except Exception as e:
        return {"ok": False, "why": f"could not set text: {e}"}
