"""
launcher_win.py — the Windows entry point (what the one exe runs)
=================================================================
Goal: as close to one click as possible. Double-click the exe and it:

  1. loads or creates a saved token in %APPDATA%\\agent-bridge\\token
     (so the token is stable across restarts — not random each launch),
  2. starts the bridge (uvicorn) on 127.0.0.1:8765 in a background thread,
  3. starts cloudflared (bundled in the exe, or found on PATH, or offers
     to winget-install it) and reads the public https URL it prints,
  4. prints the URL + token in one clear block and copies it to the
     clipboard, ready to paste into the arena,
  5. offers two optional one-time setups: open the Windows security pages,
     and "run at login (as admin)". Both are the USER's choice; the bridge
     never disables or bypasses a security control.

Then it stays running with a tiny status console (and a tray icon if the
optional `pystray`+`Pillow` are present). Ctrl+C or the tray "Quit" stops it.

PyInstaller builds this file into agent_bridge.exe (see agent_bridge.spec).
"""

from __future__ import annotations

import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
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

HOST, PORT = "127.0.0.1", 8765
_URL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")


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
        print(f"[warn] could not save token: {e}")
    return tok


# ---------------------------------------------------------------- bridge
def start_bridge(token: str) -> None:
    os.environ["BRIDGE_TOKEN"] = token
    import bridge_v3   # builds the FastAPI app with this token
    import uvicorn

    def _run():
        uvicorn.run(bridge_v3.app, host=HOST, port=PORT, log_level="warning")

    threading.Thread(target=_run, daemon=True).start()
    # wait until the port answers
    for _ in range(50):
        try:
            with socket.create_connection((HOST, PORT), 0.3):
                return
        except OSError:
            time.sleep(0.2)


# ---------------------------------------------------------------- cloudflared
def find_cloudflared() -> str | None:
    import shutil
    # bundled next to the exe / in the PyInstaller temp dir?
    for base in filter(None, [os.path.dirname(sys.executable) if getattr(sys, "frozen", False) else None,
                              getattr(sys, "_MEIPASS", None), str(APP_DIR), os.getcwd()]):
        cand = Path(base) / "cloudflared.exe"
        if cand.exists():
            return str(cand)
    return shutil.which("cloudflared")


def ensure_cloudflared() -> str | None:
    exe = find_cloudflared()
    if exe:
        return exe
    print("cloudflared not found. Trying winget install (one time)...")
    try:
        subprocess.run(["winget", "install", "--accept-source-agreements",
                        "--accept-package-agreements", "--silent", "-e",
                        "--id", "Cloudflare.cloudflared"], timeout=300)
    except Exception as e:
        print(f"[warn] winget failed: {e}")
    return find_cloudflared()


def start_tunnel(exe: str) -> subprocess.Popen | None:
    try:
        proc = subprocess.Popen(
            [exe, "tunnel", "--url", f"http://{HOST}:{PORT}"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            bufsize=1, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception as e:
        print(f"[warn] could not start cloudflared: {e}")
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
    print("\n" + "=" * 62)
    print("  PASTE THIS INTO YOUR AGENT (the arena):")
    print("-" * 62)
    print(block)
    print("=" * 62)
    try:
        import platform_win
        if platform_win.copy_to_clipboard(block):
            print("  (copied to clipboard)")
    except Exception:
        pass


def print_setup_hints() -> None:
    try:
        import platform_win
        print("\nFirst-run setup (optional, you do each one yourself):")
        for line in platform_win.security_checklist():
            print("  - " + line)
        print("\n  Open the security pages now?  ->  POST /setup/security")
        print("  Start at login as admin?      ->  POST /setup/autostart {\"admin\":true}")
        print("  (The bridge opens Settings pages and creates a login task; it never")
        print("   turns Defender/SmartScreen/UAC off for you.)")
    except Exception:
        pass


# ---------------------------------------------------------------- dashboard
def open_dashboard(token: str) -> None:
    """Open the local web UI in the default browser, token in the #fragment
    (kept client-side; never sent to the server)."""
    try:
        import webbrowser
        webbrowser.open(f"http://{HOST}:{PORT}/ui#token={token}")
    except Exception:
        pass


# ---------------------------------------------------------------- floating overlay
def run_overlay(stop_evt: threading.Event) -> None:
    """Small always-on-top circle that pulses while the agent acts, idle
    otherwise. Draggable, corner-pinned, and hidden when the user turns it off
    in the dashboard (which drops the overlay.off flag). Tkinter is built in;
    if it's missing we just wait quietly."""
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
    token = load_or_make_token()
    _TOKEN_CACHE["token"] = token
    print("=" * 62)
    print("  agent-bridge (Windows) starting...")
    print(f"  local API: http://{HOST}:{PORT}   (token saved in {TOKEN_FILE})")
    print("=" * 62)

    start_bridge(token)
    print("  bridge is up on 127.0.0.1:8765")

    exe = ensure_cloudflared()
    tunnel = None
    if exe:
        tunnel = start_tunnel(exe)
        print("  cloudflared starting — your public URL will appear below in a few seconds...")
    else:
        print("  cloudflared not available. The bridge still runs locally on "
              f"http://{HOST}:{PORT}. Install cloudflared and rerun for a public URL,")
        print("  or point the agent at the local address over your own LAN/VPN.")

    print_setup_hints()
    open_dashboard(token)
    print(f"\n  Dashboard: http://{HOST}:{PORT}/ui  (opened in your browser)")

    stop_evt = threading.Event()
    # keep the tunnel tidy on exit
    import atexit
    atexit.register(lambda: tunnel and tunnel.terminate())
    print("  Running. A small 'agent working' circle sits in the corner "
          "(turn it off in the dashboard). Close the window to stop.\n")
    # The overlay owns the main thread (Tkinter requires it); the bridge and
    # tunnel already run in background threads.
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
    print("  agent-bridge stopped.")


if __name__ == "__main__":
    main()
