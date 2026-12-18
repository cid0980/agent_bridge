"""
launcher_win.py — the Windows entry point (what the one exe runs)
=================================================================
Double-click the exe and it:

  1. loads or creates a stable token in %APPDATA%\\agent-bridge\\token,
  2. starts the bridge (uvicorn) on 127.0.0.1:8765 (next free port if busy),
  3. WAITS until that port actually accepts connections before doing anything
     else — if the server fails to start, it does NOT open the browser; it
     shows the error and keeps the window open,
  4. starts cloudflared (bundled / PATH / winget) and reads the public URL,
  5. prints URL + token in one block and copies it to the clipboard,
  6. shows the desktop companion: a little character at a desk who shows
     what the agent is doing (overlay_char.py).
     The professional build (launcher_pro.py) skips the companion entirely
     and shows only the agent-working status pill (status_overlay.py), and
     only while the agent works.

Everything is written to a log file next to the exe (agent_bridge.log) so a
failed run can be diagnosed. The exe is built as a CONSOLE app so you can see
the URL/token and any error on screen.

The bridge NEVER disables or bypasses a Windows security control.
PyInstaller builds this file into agent_bridge.exe (see agent_bridge.spec).
"""

from __future__ import annotations


def _early_dpi_awareness() -> None:
    """Declare per-monitor DPI awareness before ANY window exists.

    Windows virtualises DPI-unaware processes: a 300x254 window is stretched
    to 450x381 at 150% and, worse, mss calls SetProcessDPIAware() halfway
    through the process's life (on the first screenshot), which snaps the
    window back to 300x254 and jumps it across the screen. Declaring awareness
    up front makes the desktop companion keep one size and one position for
    the entire session (#DPI1).
    """
    import sys as _sys
    if _sys.platform != "win32":
        return
    try:
        import ctypes
        from ctypes import wintypes
        try:
            ctypes.windll.user32.SetProcessDpiAwarenessContext(
                wintypes.HANDLE(-4))          # PER_MONITOR_AWARE_V2
        except Exception:
            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(2)
            except Exception:
                ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


_early_dpi_awareness()

import faulthandler
import json
import logging
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

# Make bundled sibling modules importable both frozen and from source.
if getattr(sys, "frozen", False):
    sys.path.insert(0, os.path.dirname(sys.executable))
    sys.path.insert(0, getattr(sys, "_MEIPASS", ""))
else:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

APP_DIR = Path(os.environ.get("APPDATA", str(Path.home()))) / "agent-bridge"
APP_DIR.mkdir(parents=True, exist_ok=True)
TOKEN_FILE = APP_DIR / "token"
TUNNEL_URL_FILE = APP_DIR / "tunnel.url"
TUNNEL_HISTORY_FILE = APP_DIR / "tunnel_history.json"
TUNNEL_PIDS_FILE = APP_DIR / "cloudflared_pids.json"
OVERLAY_OFF_FLAG = APP_DIR / "overlay.off"
PRO_BUILD = os.environ.get("AGENT_BRIDGE_PRO") == "1"   # professional build (launcher_pro.py)

HOST = "127.0.0.1"
PORT = 8765                      # may be bumped to a free port at startup
_URL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")

# Set once the uvicorn thread either binds or dies, so main() can react.
SERVER_READY = threading.Event()
SERVER_ERROR = {"exc": None, "trace": ""}

log = logging.getLogger("agent-bridge")


# ---------------------------------------------------------------- logging
def _exe_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(os.path.dirname(sys.executable))
    return Path(os.path.dirname(os.path.abspath(__file__)))


def _keep_previous(path: Path, keep: int = 3) -> None:
    """agent_bridge.log -> .1 -> .2 … — the log of a run that crashed is the
    one you need, and it used to be overwritten by the restart (#L1)."""
    try:
        if not path.exists():
            return
        path.with_name(f"{path.name}.{keep}").unlink(missing_ok=True)
        for i in range(keep - 1, 0, -1):
            src = path.with_name(f"{path.name}.{i}")
            if src.exists():
                src.replace(path.with_name(f"{path.name}.{i + 1}"))
        path.replace(path.with_name(f"{path.name}.1"))
    except Exception:
        pass


_CRASH_FILE = {"f": None}


def _enable_crash_dumps(log_dir: Path) -> Path | None:
    """faulthandler writes the Python stack of EVERY thread to crash.log when
    the process dies natively (access violation 0xc0000005 etc.) — exactly
    the crash class of #CB1, which used to leave no trace at all."""
    path = log_dir / "crash.log"
    try:
        f = open(path, "a", encoding="utf-8")
        f.write(f"\n===== run started {time.strftime('%Y-%m-%d %H:%M:%S')} pid={os.getpid()}\n")
        f.flush()
        faulthandler.enable(file=f, all_threads=True)
        _CRASH_FILE["f"] = f          # keep it open for the life of the process
        return path
    except Exception:
        return None


def _setup_logging() -> Path:
    """Log to agent_bridge.log next to the exe (fallback: %APPDATA%), and to
    the console. Previous runs are kept as agent_bridge.log.1/.2/.3.
    Returns the path actually used."""
    candidates = [_exe_dir() / "agent_bridge.log", APP_DIR / "agent_bridge.log"]
    handlers = []
    used = candidates[-1]
    for path in candidates:
        try:
            _keep_previous(path)
            fh = logging.FileHandler(path, mode="w", encoding="utf-8")
            handlers.append(fh)
            used = path
            break
        except Exception:
            continue
    handlers.append(logging.StreamHandler(sys.stdout))
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=handlers,
    )
    return used


# ---------------------------------------------------------------- token
def load_or_make_token() -> str:
    env = os.environ.get("BRIDGE_TOKEN")
    if env:
        return env
    try:
        if TOKEN_FILE.exists():
            tok = TOKEN_FILE.read_text(encoding="utf-8").strip()
            if tok:
                return tok
    except Exception:
        pass
    tok = secrets.token_urlsafe(24)
    try:
        TOKEN_FILE.write_text(tok, encoding="utf-8")
    except Exception as e:
        log.warning("could not save token: %s", e)
    return tok


# ---------------------------------------------------------------- ports
def _port_free(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, port))
            return True
        except OSError:
            return False


def pick_port(host: str, preferred: int) -> int:
    if _port_free(host, preferred):
        return preferred
    for p in range(preferred + 1, preferred + 21):
        if _port_free(host, p):
            log.warning("port %d is in use (an old copy may still be running) "
                        "-> using %d instead", preferred, p)
            return p
    return preferred  # give up gracefully; bind will report the real error


# ---------------------------------------------------------------- bridge
def start_bridge(token: str, host: str, port: int) -> None:
    """Start uvicorn in a background thread. Any startup failure is captured
    (full traceback) into SERVER_ERROR instead of vanishing into a dead
    daemon thread."""
    os.environ["BRIDGE_TOKEN"] = token

    def _run():
        try:
            import bridge_v3        # builds the FastAPI app with this token
            import uvicorn
            # Tell the bridge the port it is really bound to (#PORT1) — the
            # launcher may have moved off 8765 if another copy held it.
            bridge_v3._BOUND_PORT = port
            bridge_v3.PORT = port
            # log_config=None: uvicorn's own loggers propagate to our root
            # handler, so its errors land in agent_bridge.log instead of
            # only the console window nobody can read remotely (#L1).
            config = uvicorn.Config(bridge_v3.app, host=host, port=port,
                                    log_level="warning", log_config=None)
            server = uvicorn.Server(config)
            log.info("uvicorn starting on %s:%d ...", host, port)
            server.run()            # blocks until the server stops
            log.info("uvicorn stopped.")
        except Exception as e:       # noqa: BLE001 - we want EVERYTHING
            SERVER_ERROR["exc"] = e
            SERVER_ERROR["trace"] = traceback.format_exc()
            log.error("BRIDGE FAILED TO START:\n%s", SERVER_ERROR["trace"])

    threading.Thread(target=_run, daemon=True, name="uvicorn").start()


def wait_until_listening(host: str, port: int, timeout: float = 25.0) -> bool:
    """Return True once the port accepts a connection, False on timeout or if
    the server thread already recorded a startup error."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if SERVER_ERROR["exc"] is not None:
            return False
        try:
            with socket.create_connection((host, port), 0.3):
                SERVER_READY.set()
                return True
        except OSError:
            time.sleep(0.2)
    return False


# ---------------------------------------------------------------- cloudflared
def find_cloudflared() -> str | None:
    import shutil
    for base in filter(None, [
            os.path.dirname(sys.executable) if getattr(sys, "frozen", False) else None,
            getattr(sys, "_MEIPASS", None), str(APP_DIR), os.getcwd()]):
        cand = Path(base) / "cloudflared.exe"
        if cand.exists():
            return str(cand)
    return shutil.which("cloudflared")


def ensure_cloudflared() -> str | None:
    exe = find_cloudflared()
    if exe:
        return exe
    log.info("cloudflared not found. Trying winget install (one time)...")
    try:
        subprocess.run(["winget", "install", "--accept-source-agreements",
                        "--accept-package-agreements", "--silent", "-e",
                        "--id", "Cloudflare.cloudflared"], timeout=300)
    except Exception as e:
        log.warning("winget failed: %s", e)
    return find_cloudflared()


# ---- #P1: no more orphaned cloudflared processes -------------------------
# A hard crash can't run atexit, so the old tunnel kept serving (and the next
# start added another). Two layers now:
#  1. cloudflared is placed in a Windows JOB OBJECT with KILL_ON_JOB_CLOSE:
#     when this process dies for ANY reason, Windows closes the job handle and
#     kills cloudflared with it.
#  2. at startup, cloudflared processes left over from earlier runs (recorded
#     PIDs, or orphans whose parent is gone and that point at our local port
#     range) are killed before a new tunnel starts.
_JOB = {"h": None}


def _kill_on_close_job():
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes as W
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class _IO(ctypes.Structure):
        _fields_ = [(n, ctypes.c_ulonglong) for n in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
            "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

    class _BASIC(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong),
                    ("PerJobUserTimeLimit", ctypes.c_longlong),
                    ("LimitFlags", W.DWORD),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", W.DWORD),
                    ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", W.DWORD),
                    ("SchedulingClass", W.DWORD)]

    class _EXT(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", _BASIC), ("IoInfo", _IO),
                    ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t)]

    k32.CreateJobObjectW.restype = W.HANDLE
    k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, W.LPCWSTR]
    k32.SetInformationJobObject.restype = W.BOOL
    k32.SetInformationJobObject.argtypes = [W.HANDLE, ctypes.c_int, ctypes.c_void_p, W.DWORD]
    k32.AssignProcessToJobObject.restype = W.BOOL
    k32.AssignProcessToJobObject.argtypes = [W.HANDLE, W.HANDLE]
    job = k32.CreateJobObjectW(None, None)
    if not job:
        raise OSError(f"CreateJobObject failed ({ctypes.get_last_error()})")
    info = _EXT()
    info.BasicLimitInformation.LimitFlags = 0x2000          # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
        raise OSError(f"SetInformationJobObject failed ({ctypes.get_last_error()})")
    return job, k32


def _bind_to_job(proc: subprocess.Popen) -> bool:
    try:
        if _JOB["h"] is None:
            _JOB["h"] = _kill_on_close_job()
        if not _JOB["h"]:
            return False
        job, k32 = _JOB["h"]
        return bool(k32.AssignProcessToJobObject(job, int(proc._handle)))
    except Exception as e:
        log.warning("could not tie cloudflared to this process (%s) — relying on "
                    "startup cleanup instead", e)
        return False


def _load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _save_json(path: Path, data) -> None:
    try:
        path.write_text(json.dumps(data, indent=1), encoding="utf-8")
    except Exception:
        pass


_OUR_URL = re.compile(r"https?://127\.0\.0\.1:(\d+)")


def reap_old_tunnels() -> int:
    """Kill cloudflared processes left behind by earlier (crashed) runs."""
    recorded = {int(r["pid"]): r for r in _load_json(TUNNEL_PIDS_FILE, [])
                if isinstance(r, dict) and r.get("pid")}
    killed = 0
    try:
        import psutil
    except Exception:
        psutil = None
    if psutil is None:              # fallback: only the PIDs we recorded ourselves
        for pid in recorded:
            r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                               capture_output=True, text=True)
            if "cloudflared" in (r.stdout or "").lower():
                subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True)
                killed += 1
        _save_json(TUNNEL_PIDS_FILE, [])
        return killed
    for p in psutil.process_iter(["pid", "name", "cmdline", "ppid", "create_time"]):
        try:
            if "cloudflared" not in (p.info["name"] or "").lower():
                continue
            cmd = " ".join(p.info["cmdline"] or [])
            m = _OUR_URL.search(cmd)
            rec = recorded.get(p.info["pid"])
            ours = rec is not None and abs(float(rec.get("create_time", 0))
                                           - p.info["create_time"]) < 2
            orphan = (m and 8765 <= int(m.group(1)) <= 8790
                      and not psutil.pid_exists(p.info["ppid"] or 0))
            if ours or orphan:
                log.info("stopping leftover cloudflared pid=%s (%s)", p.info["pid"],
                         "recorded by an earlier run" if ours else "orphaned")
                p.kill()
                killed += 1
        except Exception:
            continue
    _save_json(TUNNEL_PIDS_FILE, [])
    return killed


def _record_tunnel_pid(proc: subprocess.Popen, port: int) -> None:
    ct = 0.0
    try:
        import psutil
        ct = psutil.Process(proc.pid).create_time()
    except Exception:
        pass
    _save_json(TUNNEL_PIDS_FILE, [{"pid": proc.pid, "create_time": ct, "port": port}])


def _record_tunnel_url(url: str) -> None:
    """tunnel_history.json — /status reports current + previous URL so an
    agent can see that the URL changed (#S3)."""
    hist = _load_json(TUNNEL_HISTORY_FILE, [])
    if not isinstance(hist, list):
        hist = []
    if hist and hist[-1].get("url") == url:
        return
    prev = hist[-1].get("url") if hist else None
    hist.append({"url": url, "at": time.strftime("%Y-%m-%d %H:%M:%S"), "pid": os.getpid()})
    _save_json(TUNNEL_HISTORY_FILE, hist[-20:])
    if prev:
        log.info("tunnel URL changed: %s -> %s (old links no longer work)", prev, url)


def start_tunnel(exe: str, host: str, port: int) -> subprocess.Popen | None:
    try:
        TUNNEL_URL_FILE.unlink(missing_ok=True)    # never report the previous run's URL
    except Exception:
        pass
    try:
        proc = subprocess.Popen(
            [exe, "tunnel", "--url", f"http://{host}:{port}"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            bufsize=1, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception as e:
        log.warning("could not start cloudflared: %s", e)
        return None
    tied = _bind_to_job(proc)
    _record_tunnel_pid(proc, port)
    log.info("cloudflared pid=%s (%s)", proc.pid,
             "stops automatically with this program" if tied else "recorded for cleanup")

    def _pump():
        url, registered, announced = None, False, False
        try:
            for line in iter(proc.stdout.readline, ""):
                match = _URL_RE.search(line or "")
                if match: url = match.group(0)
                if 'Registered tunnel connection' in line: registered=True
                if registered and url and not announced:
                    announced=True
                    TUNNEL_URL_FILE.write_text(url, encoding="utf-8")
                    _record_tunnel_url(url)
                    _announce(url)
        finally:
            if TUNNEL_URL_FILE.exists() and TUNNEL_URL_FILE.read_text(encoding='utf8')==url:
                TUNNEL_URL_FILE.unlink(missing_ok=True)

    threading.Thread(target=_pump, daemon=True).start()
    return proc


# ---------------------------------------------------------------- output
_TOKEN_CACHE = {"token": ""}


def _announce(url: str) -> None:
    from companion_state import PROTOCOL
    token = _TOKEN_CACHE["token"]
    block = (f"BRIDGE URL : {url}\n"
             f"BRIDGE TOKEN: {token}\n"
             f"Header to send: X-Bridge-Token: {token}\n" + PROTOCOL)
    # Never send the token through the file logger.
    print("Desktop bridge connected. Paste this into your agent:\n" + block, flush=True)
    try:
        import platform_win
        if platform_win.copy_to_clipboard(block):
            log.info("(copied to clipboard)")
    except Exception:
        pass


def print_setup_hints() -> None:
    try:
        import platform_win
        log.info("First-run setup (optional, you do each one yourself):")
        for line in platform_win.security_checklist():
            log.info("  - %s", line)
        log.info("  Open security pages: POST /setup/security   |   "
                 "Start at login (admin): POST /setup/autostart {\"admin\":true}")
    except Exception:
        pass


# ---------------------------------------------------------------- dashboard
def open_dashboard(host: str, port: int, token: str) -> None:
    try:
        import webbrowser
        webbrowser.open(f"http://{host}:{port}/ui#token={token}")
    except Exception as e:
        log.warning("could not open browser: %s", e)


# ---------------------------------------------------------------- error UI
def show_error(title: str, message: str) -> None:
    """Pop a visible message box so a windowed run isn't a blank background
    process. Falls back to console only if Tk is unavailable."""
    log.error("%s: %s", title, message)
    try:
        import tkinter as tk
        from tkinter import scrolledtext
        root = tk.Tk()
        root.title(title)
        root.geometry("640x360")
        root.attributes("-topmost", True)
        box = scrolledtext.ScrolledText(root, wrap="word", font=("Consolas", 10))
        box.insert("1.0", message)
        box.configure(state="disabled")
        box.pack(fill="both", expand=True, padx=10, pady=10)
        tk.Button(root, text="Close", command=root.destroy).pack(pady=6)
        root.mainloop()
    except Exception:
        # No GUI available — keep the console open so the user can read it.
        try:
            input("\nPress Enter to close...")
        except Exception:
            time.sleep(60)


# ---------------------------------------------------------------- floating overlay
def run_overlay(stop_evt: threading.Event, host: str = HOST, port: int = PORT,
                token: str = "") -> None:
    """The desktop companion (overlay_char.py): a little character at a desk
    who shows what the agent is doing — the command it runs, the screenshot it
    just took, clicks, typing, errors. Right-click hides her (dashboard turns
    her back on); double-click opens the dashboard."""
    try:
        import tkinter as tk  # noqa: F401
        import overlay_char
    except Exception as e:
        log.warning("desktop companion unavailable (%s)", e)
        while not stop_evt.is_set():
            time.sleep(0.5)
        return
    try:
        import bridge_v3
    except Exception:
        bridge_v3 = None

    def get_state() -> dict:
        if bridge_v3 is None:
            return {}
        with bridge_v3._ACT_LOCK:
            events = [dict(e) for e in list(bridge_v3.ACTIVITY)[-6:]]
        shot = bridge_v3.LAST_SHOT
        return {"busy": bridge_v3.BUSY["n"], "events": events,
                "shot_png": shot["png"], "shot_ts": shot["ts"]}

    def hide():
        try:
            OVERLAY_OFF_FLAG.write_text("off", encoding="utf-8")
        except Exception:
            pass

    root, buddy = overlay_char.make_window(
        get_state, on_hide=hide, on_open=lambda: open_dashboard(host, port, token))
    shown = {"v": True}

    def watch():
        if stop_evt.is_set():
            try:
                root.destroy()
            except Exception:
                pass
            return
        if bridge_v3 and bridge_v3.COMPANION.quit_requested:
            bridge_v3.COMPANION.quit_requested=False
            if buddy.confirm_quit():
                stop_evt.set()
                root.destroy()
                return
        hidden = OVERLAY_OFF_FLAG.exists()
        if hidden and shown["v"]:
            buddy.cancel()
            buddy.chat.close()
            root.withdraw()
            shown["v"] = False
        elif not hidden and not shown["v"]:
            root.deiconify()
            shown["v"] = True
        root.after(400, watch)

    buddy.tick()
    watch()
    try:
        root.mainloop()
    except Exception:
        pass


# ------------------------------------------- professional status pill
def run_status_overlay(stop_evt: threading.Event, host: str = HOST,
                       port: int = PORT, token: str = "") -> None:
    """The professional build's only desktop window: the agent-working pill
    (status_overlay.py). No artwork, no voice, no chat — and nothing on the
    screen while the agent is idle. Double-click opens the dashboard, and the
    dashboard's "Stop all & quit" still gets its native confirmation here
    (the companion window does that in the standard build)."""
    try:
        import tkinter as tk  # noqa: F401
        import status_overlay
    except Exception as e:
        log.warning("status overlay unavailable (%s)", e)
        while not stop_evt.is_set():
            time.sleep(0.5)
        return
    try:
        import bridge_v3
    except Exception:
        bridge_v3 = None

    def get_status() -> dict:
        if bridge_v3 is None:
            return {"busy": 0, "last_ts": 0.0, "text": ""}
        return {"busy": bridge_v3.BUSY["n"],
                "last_ts": bridge_v3.LAST_ACTION["ts"] or 0.0,
                "text": bridge_v3.LAST_ACTION.get("target") or ""}

    def tick(root) -> None:
        if bridge_v3 is None or not bridge_v3.COMPANION.quit_requested:
            return
        bridge_v3.COMPANION.quit_requested = False
        from tkinter import messagebox
        if messagebox.askyesno("Stop agent-bridge",
                               "Stop the bridge and close the tunnel?",
                               parent=root):
            stop_evt.set()

    status_overlay.run(get_status,
                       on_open=lambda: open_dashboard(host, port, token),
                       stop_evt=stop_evt, tick=tick)


# ---------------------------------------------------------------- main
# ---------------------------------------------------------------- single instance
_MUTEX_HANDLE = None


def _acquire_single_instance():
    """Hold a named mutex for the life of the process (#DUP1).

    Returns the handle (kept alive by a module global — closing it would release
    the lock) or None if another copy already holds it. On non-Windows this is a
    no-op that always succeeds, so the module stays importable elsewhere.
    """
    global _MUTEX_HANDLE
    if sys.platform != "win32":
        return True
    try:
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.windll.kernel32
        name = "Local\\agent-bridge-single-instance"   # Local\ = per session,
        # no admin needed. Global\ would need elevation and fail for normal users.
        handle = kernel32.CreateMutexW(None, True, name)
        last = kernel32.GetLastError()
        if not handle:
            return True                        # can't tell — don't block the user
        if last == 183:                        # ERROR_ALREADY_EXISTS
            kernel32.CloseHandle(handle)
            return None
        _MUTEX_HANDLE = handle
        return handle
    except Exception:
        return True                            # fail open, never lock the user out


def main() -> None:
    # Onefile bootloader safety: never let a child process re-run main().
    try:
        import multiprocessing
        multiprocessing.freeze_support()
    except Exception:
        pass

    log_path = _setup_logging()
    os.environ["BRIDGE_LOG_FILE"] = str(log_path)          # shown in /status

    # ---- single-instance guard (#DUP1) ---------------------------------
    # Two copies used to run side by side without complaint. The loser silently
    # bumped to the next free port, kept a working companion window, and served
    # nothing — while the dashboard kept saying "online" for the instance that
    # owned no tunnel. Made an entire debugging session chase the wrong process.
    _mutex = _acquire_single_instance()
    if _mutex is None:
        msg = ("Another agent-bridge is already running.\n\n"
               "Close it first (Task Manager -> end every 'agent_bridge' / "
               "'FINAL_MAHIRU' process), or use that running copy.\n\n"
               "This window will close in 15 seconds.")
        log.warning("another instance is running — refusing to start a second one")
        print(msg)
        try:
            time.sleep(15)
        except Exception:
            pass
        return
    log.info("single-instance lock acquired")
    crash_path = _enable_crash_dumps(log_path.parent)
    log.info("=" * 62)
    log.info("agent-bridge (Windows) starting")
    log.info("exe/frozen=%s  python=%s", getattr(sys, "frozen", False), sys.version.split()[0])
    log.info("exe dir=%s", _exe_dir())
    log.info("cwd=%s", os.getcwd())
    log.info("log file=%s  (previous runs: %s.1 … .3)", log_path, log_path.name)
    if crash_path:
        log.info("native-crash dumps -> %s", crash_path)
    state = Path.home() / "local-mcp-bridge"
    log.info("every request is ALSO in the full audit log -> %s", state / "audit.log")
    log.info("(this file gets one line per request; audit.log has the bodies; "
             "tracebacks -> %s)", state / "errors.log")
    log.info("=" * 62)

    global PORT
    token = load_or_make_token()
    _TOKEN_CACHE["token"] = token

    PORT = pick_port(HOST, PORT)
    log.info("local API will be http://%s:%d  (token saved in %s)", HOST, PORT, TOKEN_FILE)

    start_bridge(token, HOST, PORT)

    if not wait_until_listening(HOST, PORT, timeout=25.0):
        detail = SERVER_ERROR["trace"] or (
            "The local server did not start listening on "
            f"{HOST}:{PORT} within 25 seconds, and no error was raised.\n"
            "An old copy may still be holding the port — open Task Manager, end\n"
            "every 'agent_bridge' process, then run this again. (Leftover\n"
            "'cloudflared' processes are now stopped automatically.)")
        msg = ("agent-bridge could not start its local server, so the dashboard\n"
               "was NOT opened.\n\n"
               f"Log file: {log_path}\n"
               "Please send that file so this can be fixed.\n\n"
               "---- error ----\n" + detail)
        show_error("agent-bridge failed to start", msg)
        return

    log.info("bridge is listening on %s:%d", HOST, PORT)

    try:
        n = reap_old_tunnels()
        if n:
            log.info("stopped %d leftover cloudflared process(es) from earlier runs", n)
    except Exception as e:
        log.warning("leftover-tunnel cleanup failed: %s", e)

    exe = ensure_cloudflared()
    tunnel = None
    TUNNEL_URL_FILE.unlink(missing_ok=True)
    if exe:
        tunnel = start_tunnel(exe, HOST, PORT)
        log.info("cloudflared starting — your public URL will appear below in a few seconds...")
    else:
        log.info("cloudflared not available. The bridge still runs locally on "
                 "http://%s:%d. Install cloudflared for a public URL.", HOST, PORT)

    print_setup_hints()
    open_dashboard(HOST, PORT, token)
    log.info("Dashboard opened: http://%s:%d/ui", HOST, PORT)

    stop_evt = threading.Event()
    import atexit
    atexit.register(lambda: tunnel and tunnel.terminate())
    if PRO_BUILD:
        log.info("Running (professional): nothing on the desktop while idle "
                 "— the status pill appears only while the agent works. "
                 "Close this window to stop.")
        runner = run_status_overlay
    else:
        log.info("Running. Your desktop companion shows what the agent is doing "
                 "(right-click her to hide; turn her back on in the dashboard). "
                 "Close this window to stop.")
        runner = run_overlay
    try:
        runner(stop_evt, HOST, PORT, token)
    except KeyboardInterrupt:
        pass
    finally:
        stop_evt.set()
        if tunnel:
            try:
                tunnel.terminate()
            except Exception:
                pass
    TUNNEL_URL_FILE.unlink(missing_ok=True)
    log.info("agent-bridge stopped.")


def _companion_test():
    """No tunnel, console secrets or live automation needed for the build check."""
    import tempfile
    import bridge_v3, overlay_char
    from companion_state import ASSETS, VOICE, Companion
    with tempfile.TemporaryDirectory() as folder:
        bridge_v3.COMPANION = Companion(folder)
        bridge_v3.COMPANION.options['language']='off'
        root,buddy=overlay_char.make_window(lambda:{})
        root.update()
        assert len(VOICE['tracks'])==36 and all((ASSETS/(name+'.mp3')).is_file() for name in VOICE['tracks'])
        buddy.working=False
        for n in range(1,14):
            buddy.say(n,True)
            buddy.render(time.monotonic()+1,'idle',False,0)
            root.update()
        buddy.chat.open();root.update();buddy.chat.close()
        root.destroy()
        print('Mahiru OK: 13 reactions, 36 audio assets, Tk panel')


if __name__ == "__main__":
    if '--companion-test' in sys.argv: _companion_test()
    else: main()
