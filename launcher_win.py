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
  6. shows a tiny always-on-top "agent working" circle.

Everything is written to a log file next to the exe (agent_bridge.log) so a
failed run can be diagnosed. The exe is built as a CONSOLE app so you can see
the URL/token and any error on screen.

The bridge NEVER disables or bypasses a Windows security control.
PyInstaller builds this file into agent_bridge.exe (see agent_bridge.spec).
"""

from __future__ import annotations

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
OVERLAY_OFF_FLAG = APP_DIR / "overlay.off"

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


def _setup_logging() -> Path:
    """Log to agent_bridge.log next to the exe (fallback: %APPDATA%), and to
    the console. Returns the path actually used."""
    candidates = [_exe_dir() / "agent_bridge.log", APP_DIR / "agent_bridge.log"]
    handlers = []
    used = candidates[-1]
    for path in candidates:
        try:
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
            config = uvicorn.Config(bridge_v3.app, host=host, port=port,
                                    log_level="warning")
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


def start_tunnel(exe: str, host: str, port: int) -> subprocess.Popen | None:
    try:
        proc = subprocess.Popen(
            [exe, "tunnel", "--url", f"http://{host}:{port}"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            bufsize=1, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception as e:
        log.warning("could not start cloudflared: %s", e)
        return None

    def _pump():
        for line in iter(proc.stdout.readline, ""):
            m = _URL_RE.search(line or "")
            if m:
                url = m.group(0)
                try:
                    TUNNEL_URL_FILE.write_text(url, encoding="utf-8")
                except Exception:
                    pass
                _announce(url)

    threading.Thread(target=_pump, daemon=True).start()
    return proc


# ---------------------------------------------------------------- output
_TOKEN_CACHE = {"token": ""}


def _announce(url: str) -> None:
    token = _TOKEN_CACHE["token"]
    block = (f"BRIDGE URL : {url}\n"
             f"BRIDGE TOKEN: {token}\n"
             f"Header to send: X-Bridge-Token: {token}")
    bar = "=" * 62
    log.info("\n%s\n  PASTE THIS INTO YOUR AGENT (the arena):\n%s\n%s\n%s",
             bar, "-" * 62, block, bar)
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
def run_overlay(stop_evt: threading.Event) -> None:
    try:
        import tkinter as tk
    except Exception:
        while not stop_evt.is_set():
            time.sleep(0.5)
        return
    try:
        import bridge_v3
    except Exception:
        bridge_v3 = None

    root = tk.Tk()
    root.overrideredirect(True)
    root.attributes("-topmost", True)
    try:
        root.attributes("-alpha", 0.92)
    except Exception:
        pass
    S = 56
    sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
    root.geometry(f"{S}x{S}+{sw - S - 26}+{sh - S - 90}")
    cv = tk.Canvas(root, width=S, height=S, highlightthickness=0, bg="#0f1115")
    cv.pack()
    ring = cv.create_oval(8, 8, S - 8, S - 8, fill="#39404d", outline="#2a2f3a", width=2)
    dot = cv.create_text(S / 2, S / 2, text="", fill="#0f1115", font=("Segoe UI", 12, "bold"))

    def _down(e):
        root._dx, root._dy = e.x, e.y

    def _drag(e):
        root.geometry(f"+{root.winfo_x() + e.x - root._dx}+{root.winfo_y() + e.y - root._dy}")
    cv.bind("<Button-1>", _down)
    cv.bind("<B1-Motion>", _drag)

    phase = {"n": 0, "shown": True}

    def tick():
        if stop_evt.is_set():
            try:
                root.destroy()
            except Exception:
                pass
            return
        hidden = OVERLAY_OFF_FLAG.exists()
        if hidden and phase["shown"]:
            root.withdraw(); phase["shown"] = False
        elif not hidden and not phase["shown"]:
            root.deiconify(); phase["shown"] = True
        if not hidden and bridge_v3 is not None:
            la = getattr(bridge_v3, "LAST_ACTION", {"ts": 0})
            active = la.get("ts", 0) > 0 and (time.time() - la["ts"]) <= 2.0
            if active:
                phase["n"] ^= 1
                cv.itemconfig(ring, fill="#4aa3ff" if phase["n"] else "#2f7fd6")
                cv.itemconfig(dot, text="●")
            else:
                cv.itemconfig(ring, fill="#39404d")
                cv.itemconfig(dot, text="")
        root.after(400, tick)

    tick()
    try:
        root.mainloop()
    except Exception:
        pass


# ---------------------------------------------------------------- main
def main() -> None:
    # Onefile bootloader safety: never let a child process re-run main().
    try:
        import multiprocessing
        multiprocessing.freeze_support()
    except Exception:
        pass

    log_path = _setup_logging()
    log.info("=" * 62)
    log.info("agent-bridge (Windows) starting")
    log.info("exe/frozen=%s  python=%s", getattr(sys, "frozen", False), sys.version.split()[0])
    log.info("exe dir=%s", _exe_dir())
    log.info("cwd=%s", os.getcwd())
    log.info("log file=%s", log_path)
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
            "every 'agent_bridge' and 'cloudflared' process, then run this again.")
        msg = ("agent-bridge could not start its local server, so the dashboard\n"
               "was NOT opened.\n\n"
               f"Log file: {log_path}\n"
               "Please send that file so this can be fixed.\n\n"
               "---- error ----\n" + detail)
        show_error("agent-bridge failed to start", msg)
        return

    log.info("bridge is listening on %s:%d", HOST, PORT)

    exe = ensure_cloudflared()
    tunnel = None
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
    log.info("Running. A small 'agent working' circle sits in the corner "
             "(turn it off in the dashboard). Close this window to stop.")
    try:
        run_overlay(stop_evt)
    except KeyboardInterrupt:
        pass
    finally:
        stop_evt.set()
        if tunnel:
            try:
                tunnel.terminate()
            except Exception:
                pass
    log.info("agent-bridge stopped.")


if __name__ == "__main__":
    main()
