"""
status_overlay.py — the professional build's desktop indicator
=============================================================
A small pill in the top-right corner that appears ONLY while the agent is
working (a request in flight, or an action within the last few seconds) and
withdraws again when it goes idle, so an idle screen shows nothing at all.
Plain text on a dark pill: no artwork, no voice, no chat bubble — the full
companion belongs to the standard build (overlay_char.py), which this module
never touches.

Double-click opens the dashboard; Button-1 drag moves the pill. Only the
professional launcher starts it: launcher_pro.py -> launcher_win.run_status_overlay.
"""

from __future__ import annotations

import time
import tkinter as tk

IDLE_HIDE_S = 4.0      # idle this long and the pill hides itself
POLL_MS = 400          # how often the pill re-reads the bridge state
MARGIN = 12            # distance from the screen's top-right corner
BG = "#151a24"
FG = "#e8ebf3"
DOT_ON = "#34d399"
DOT_DIM = "#8fe3c2"
MAX_CHARS = 56         # keep the pill one line wide


def run(get_status, on_open=None, stop_evt=None, tick=None):
    """Block in the Tk main loop until `stop_evt` is set.

    get_status() -> {"busy": int, "last_ts": float, "text": str}
    The caller reads those straight from the bridge (same process); this
    module only draws. `on_open` (usually "open the dashboard") runs on a
    double-click. `tick(root)`, when given, runs on every poll — the
    launcher uses it for the dashboard's quit confirmation.
    """
    root = tk.Tk()
    root.withdraw()

    pill = tk.Toplevel(root)
    pill.overrideredirect(True)
    pill.attributes("-topmost", True)
    pill.configure(bg=BG)
    pill.withdraw()          # an idle screen shows nothing, from the first frame

    face = tk.Frame(pill, bg=BG)
    face.pack(fill="both", expand=True, padx=12, pady=8)

    dot = tk.Canvas(face, width=10, height=10, bg=BG, highlightthickness=0)
    dot.pack(side="left", padx=(0, 8), pady=2)
    dot_id = dot.create_oval(1, 1, 9, 9, fill=DOT_ON, outline="")

    label = tk.Label(face, text="", bg=BG, fg=FG, font=("Segoe UI", 10, "bold"))
    label.pack(side="left")

    def place():
        """Pin the pill to the top-right corner (its size is known by now)."""
        pill.update_idletasks()
        w, h = pill.winfo_reqwidth(), pill.winfo_reqheight()
        x = max(0, pill.winfo_screenwidth() - w - MARGIN)
        pill.geometry(f"+{x}+{MARGIN}")

    def open_dash(_event=None):
        if on_open:
            try:
                on_open()
            except Exception:
                pass

    drag_from = {"xy": None}

    def start_drag(event):
        drag_from["xy"] = (event.x_root - pill.winfo_x(),
                           event.y_root - pill.winfo_y())

    def drag(event):
        if drag_from["xy"]:
            pill.geometry(f"+{event.x_root - drag_from['xy'][0]}"
                          f"+{event.y_root - drag_from['xy'][1]}")

    pill.bind("<Double-Button-1>", open_dash)
    pill.bind("<Button-1>", start_drag)
    pill.bind("<B1-Motion>", drag)

    state = {"shown": False, "hide_at": 0.0, "pulse": 0}

    def refresh():
        if stop_evt is not None and stop_evt.is_set():
            root.destroy()
            return
        if tick is not None:
            try:
                tick(root)
            except Exception:
                pass
            if stop_evt is not None and stop_evt.is_set():
                root.destroy()
                return
        try:
            st = get_status() or {}
        except Exception:
            st = {}
        busy = int(st.get("busy") or 0)
        last_ts = float(st.get("last_ts") or 0.0)
        now = time.time()
        working = busy > 0 or (last_ts > 0 and (now - last_ts) <= IDLE_HIDE_S)
        if working:
            state["hide_at"] = now + IDLE_HIDE_S
            text = str(st.get("text") or "").strip()
            if len(text) > MAX_CHARS:
                text = text[:MAX_CHARS - 1] + "…"
            label.config(text=("Agent working — " + text) if text else "Agent working")
            if not state["shown"]:
                place()
                pill.deiconify()
                pill.attributes("-topmost", True)   # reassert after map
                state["shown"] = True
            state["pulse"] += 1
            dot.itemconfigure(dot_id,
                              fill=DOT_ON if state["pulse"] % 2 else DOT_DIM)
        elif state["shown"] and now >= state["hide_at"]:
            pill.withdraw()
            state["shown"] = False
        root.after(POLL_MS, refresh)

    place()
    refresh()
    root.mainloop()
