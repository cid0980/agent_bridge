"""
overlay_char.py — "Miko", the little desktop companion that shows what the agent is doing
=========================================================================================
Replaces the plain "agent working" circle. An original chibi-style girl with
headphones sits at a desk with a monitor and a keyboard. She reacts to what
the remote agent is doing, live:

  command   -> types fast; the monitor shows a terminal with the command
  screenshot-> looks at the monitor, which shows the LAST SCREENSHOT the agent took
  click     -> a pointer moves on her screen and ripples on click
  type/keys -> types; a text field fills in on her screen
  files     -> a document flies into a folder
  error     -> ">_<" face + sweat drop, red bubble
  idle      -> dozes off (Zzz), the monitor shows a starry screensaver

A speech bubble says, in plain words, what is happening ("Running: dir /b").
Everything is drawn with Tk canvas shapes — no image files, nothing to bundle.

Drag her anywhere. Right-click: hide (turn her back on in the dashboard).
Double-click: open the dashboard.

Preview without the bridge:   python overlay_char.py --demo
"""

from __future__ import annotations

import base64
import math
import sys
import time
import tkinter as tk
from typing import Callable

W, H = 300, 204
KEY = "#010203"            # transparent colour key (Windows)

# palette
HAIR, HAIR_D, HAIR_L = "#3d2c63", "#2b1f47", "#5a4690"
SKIN, SKIN_S = "#ffe3d3", "#f3c7b2"
EYE, IRIS, IRIS_L = "#2c1f55", "#7d6bff", "#b7acff"
HOOD, HOOD_D = "#6f8cff", "#5873e8"
PHONES = "#ff86b0"
BLUSH = "#ffb7c8"
WOOD, WOOD_L = "#c99f7a", "#e2bf9b"
BEZEL, SCREEN_IDLE = "#232838", "#121a33"
TERM_BG, TERM_FG = "#0b1020", "#7dffb0"
BUBBLE, BUBBLE_LINE, INK = "#ffffff", "#d5daf0", "#20243a"

KIND_COLOR = {"command": "#2f9e66", "screenshot": "#3b82f6", "click": "#d97706",
              "type": "#8b5cf6", "keys": "#8b5cf6", "files": "#0d9488",
              "window": "#64748b", "browser": "#ea580c", "clipboard": "#64748b",
              "other": "#64748b", "error": "#dc2626", "idle": "#94a3b8"}
KIND_LABEL = {"command": "running a command", "screenshot": "looking at the screen",
              "click": "clicking", "type": "typing", "keys": "pressing keys",
              "files": "moving files", "window": "arranging windows",
              "browser": "using the browser", "clipboard": "clipboard",
              "other": "working", "error": "something failed", "idle": "idle"}


def _font(size: int, bold: bool = False, mono: bool = False):
    fam = ("Consolas" if mono else "Segoe UI") if sys.platform == "win32" else \
        ("DejaVu Sans Mono" if mono else "DejaVu Sans")
    return (fam, size, "bold") if bold else (fam, size)


def _wrap(text: str, width: int, lines: int) -> list[str]:
    words, out, cur = str(text).split(), [], ""
    for w in words:
        while len(w) > width:                 # hard-wrap very long tokens (paths)
            if cur:
                out.append(cur)
                cur = ""
            out.append(w[:width])
            w = w[width:]
        if len(cur) + len(w) + (1 if cur else 0) <= width:
            cur = f"{cur} {w}" if cur else w
        else:
            out.append(cur)
            cur = w
    if cur:
        out.append(cur)
    if len(out) > lines:
        out = out[:lines]
        out[-1] = out[-1][: max(0, width - 1)] + "…"
    return out or [""]


class AgentBuddy:
    """Draws and animates the character on a Canvas.

    get_state() -> {"busy": int, "events": [ {id, ts, kind, text, status, ok} ...],
                    "shot_png": bytes, "shot_ts": float}
    """

    TICK_MS = 110

    def __init__(self, root: tk.Tk, get_state: Callable[[], dict],
                 on_hide: Callable[[], None] | None = None,
                 on_open: Callable[[], None] | None = None,
                 transparent: bool = True):
        self.root, self.get_state = root, get_state
        self.on_hide, self.on_open = on_hide, on_open
        bg = KEY if transparent else "#e9edf7"
        self.cv = tk.Canvas(root, width=W, height=H, highlightthickness=0, bg=bg)
        self.cv.pack()
        self.t = 0
        self.mode = "idle"
        self.event: dict | None = None
        self._shot_ts = 0.0
        self._shot_img = None
        self._term: list[str] = []
        self._last_ev_id = 0
        self._blink_at = time.time() + 2.5
        self._draw_static()
        self.cv.bind("<Button-1>", self._down)
        self.cv.bind("<B1-Motion>", self._drag)
        self.cv.bind("<Button-3>", lambda e: self.on_hide and self.on_hide())
        self.cv.bind("<Double-Button-1>", lambda e: self.on_open and self.on_open())

    # ------------------------------------------------------------- input
    def _down(self, e):
        self._dx, self._dy = e.x, e.y

    def _drag(self, e):
        r = self.root
        r.geometry(f"+{r.winfo_x() + e.x - self._dx}+{r.winfo_y() + e.y - self._dy}")

    # ------------------------------------------------------------- static art
    def _rr(self, x1, y1, x2, y2, r, **kw):
        pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2,
               x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
        return self.cv.create_polygon(pts, smooth=True, **kw)

    def _draw_static(self):
        c = self.cv
        # monitor
        self._rr(14, 86, 150, 166, 10, fill=BEZEL, outline="#151926")
        c.create_rectangle(20, 92, 144, 158, fill=SCREEN_IDLE, outline="", tags="screen_bg")
        c.create_oval(79, 161, 83, 165, fill="#56e39f", outline="", tags="led")
        c.create_polygon(72, 166, 92, 166, 95, 182, 69, 182, fill="#2c3245", outline="")
        c.create_oval(54, 179, 110, 189, fill="#2c3245", outline="")
        # mug + steam (steam is dynamic)
        c.create_rectangle(266, 168, 282, 188, fill="#ffd6e4", outline="#f4a6c1", width=1)
        c.create_arc(278, 172, 290, 184, start=-90, extent=180, style="arc", outline="#f4a6c1", width=2)
        # --- girl ---------------------------------------------------------
        cx = 218
        # back hair + side locks
        c.create_oval(cx - 42, 70, cx + 42, 156, fill=HAIR_D, outline="")
        c.create_polygon(cx - 38, 104, cx - 46, 170, cx - 30, 160, cx - 28, 120,
                         fill=HAIR_D, outline="", smooth=True)
        c.create_polygon(cx + 38, 104, cx + 46, 170, cx + 30, 160, cx + 28, 120,
                         fill=HAIR_D, outline="", smooth=True)
        # body (hoodie) — the desk hides the lower part
        c.create_polygon(cx - 48, 198, cx - 44, 168, cx - 26, 154, cx + 26, 154,
                         cx + 44, 168, cx + 48, 198, fill=HOOD, outline="", smooth=True)
        c.create_polygon(cx - 22, 152, cx + 22, 152, cx + 14, 166, cx - 14, 166,
                         fill=HOOD_D, outline="", smooth=True)                      # hood collar
        c.create_line(cx - 6, 160, cx - 8, 178, fill="#ffffff", width=2, capstyle="round")
        c.create_line(cx + 6, 160, cx + 8, 178, fill="#ffffff", width=2, capstyle="round")
        # neck + face
        c.create_rectangle(cx - 7, 140, cx + 7, 156, fill=SKIN_S, outline="")
        c.create_oval(cx - 33, 84, cx + 33, 146, fill=SKIN, outline="")
        # bangs
        c.create_polygon(cx - 36, 112, cx - 34, 90, cx - 22, 76, cx, 70, cx + 22, 76,
                         cx + 34, 90, cx + 36, 112, cx + 27, 98, cx + 18, 106, cx + 10, 92,
                         cx + 1, 104, cx - 8, 92, cx - 17, 106, cx - 26, 96,
                         fill=HAIR, outline="", smooth=True)
        c.create_line(cx - 16, 80, cx - 4, 75, fill=HAIR_L, width=2, smooth=True)   # shine
        c.create_line(cx + 1, 71, cx + 6, 56, cx + 15, 60, fill=HAIR, width=3, smooth=True)  # ahoge
        # star hair clip
        sx, sy = cx + 27, 88
        star = []
        for i in range(10):
            a = -math.pi / 2 + i * math.pi / 5
            r = 6 if i % 2 == 0 else 2.6
            star += [sx + r * math.cos(a), sy + r * math.sin(a)]
        c.create_polygon(star, fill="#ffd166", outline="#f4a62a")
        # headphones
        c.create_arc(cx - 42, 64, cx + 42, 150, start=18, extent=144, style="arc",
                     outline=PHONES, width=5)
        c.create_oval(cx - 46, 100, cx - 32, 128, fill=PHONES, outline="#e9679a")
        c.create_oval(cx + 32, 100, cx + 46, 128, fill=PHONES, outline="#e9679a")
        c.create_line(cx - 40, 124, cx - 30, 136, cx - 20, 138, fill="#454a5e", width=2, smooth=True)
        c.create_oval(cx - 22, 135, cx - 16, 141, fill="#454a5e", outline="")
        # blush
        c.create_oval(cx - 27, 124, cx - 16, 130, fill=BLUSH, outline="")
        c.create_oval(cx + 12, 124, cx + 23, 130, fill=BLUSH, outline="")
        # desk + keyboard (drawn over the body)
        self._rr(4, 186, 296, 200, 5, fill=WOOD, outline="")
        c.create_line(8, 187, 292, 187, fill=WOOD_L, width=2)
        c.create_polygon(148, 180, 214, 180, 220, 188, 142, 188, fill="#eef1f8", outline="#c9cfe0")
        for row, y in enumerate((182.5, 185.5)):
            for i in range(9):
                x = 151 + i * 7 + row * 2
                c.create_rectangle(x, y, x + 4, y + 1.6, fill="#bcc4d8", outline="")
        # the bubble (shape static, text dynamic)
        self._rr(8, 4, 292, 58, 12, fill=BUBBLE, outline=BUBBLE_LINE, width=1,
                 tags=("bubble", "bubble_shape"))
        c.create_polygon(cx - 8, 57, cx + 6, 57, cx - 4, 70, fill=BUBBLE, outline="", tags="bubble")
        c.create_line(cx - 8, 57.5, cx - 4, 70, cx + 6, 57.5, fill=BUBBLE_LINE,
                      tags=("bubble", "bubble_tail"))
        c.create_oval(18, 13, 26, 21, fill=KIND_COLOR["idle"], outline="", tags="status_dot")
        c.create_text(31, 17, anchor="w", text="", font=_font(8, bold=True), fill="#5b6382",
                      tags="status_lbl")
        c.create_text(18, 28, anchor="nw", text="", font=_font(9), fill=INK, tags="bubble_txt",
                      width=268)

    # ------------------------------------------------------------- state
    def _pull(self):
        try:
            st = self.get_state() or {}
        except Exception:
            st = {}
        evs = st.get("events") or []
        now = time.time()
        busy = int(st.get("busy") or 0)
        ev = evs[-1] if evs else None
        if ev and ev.get("id") != self._last_ev_id:
            self._last_ev_id = ev.get("id")
            if ev.get("kind") == "command":
                self._term = (self._term + ["> " + ev.get("text", "").replace("Running: ", "", 1)])[-6:]
        recent = ev and (busy > 0 or now - float(ev.get("ts", 0)) < 6.0)
        if ev and ev.get("ok") is False and now - float(ev.get("ts", 0)) < 8.0:
            mode = "error"
        elif recent:
            mode = ev.get("kind") or "other"
        else:
            mode = "idle"
        self.mode, self.event = mode, ev
        shot_ts = float(st.get("shot_ts") or 0)
        if shot_ts and shot_ts != self._shot_ts and st.get("shot_png"):
            self._shot_ts = shot_ts
            self._load_shot(st["shot_png"])

    def _load_shot(self, png: bytes):
        try:
            img = tk.PhotoImage(data=base64.b64encode(png).decode("ascii"))
            f = max(1, math.ceil(max(img.width() / 124, img.height() / 66)))
            self._shot_img = img.subsample(f, f) if f > 1 else img
        except Exception:
            self._shot_img = None

    # ------------------------------------------------------------- frame
    def tick(self):
        self._pull()
        self.t += 1
        c = self.cv
        c.delete("dyn")
        m = self.mode
        cx = 218
        working = m not in ("idle", "error")
        typing = m in ("command", "type", "keys")
        # --- monitor content --------------------------------------------
        self._draw_screen(m)
        # --- eyes ---------------------------------------------------------
        now = time.time()
        blink = False
        if now > self._blink_at:
            blink = True
            if now > self._blink_at + 0.14:
                self._blink_at = now + 2.2 + (self.t % 7) * 0.45
        look = -3 if working else 0                     # glance at the monitor
        for ex in (cx - 15, cx + 12):
            if m == "idle":
                c.create_arc(ex - 6, 110, ex + 6, 122, start=200, extent=140, style="arc",
                             outline=EYE, width=2, tags="dyn")
            elif m == "error":
                c.create_line(ex - 5, 111, ex + 4, 116, ex - 5, 121, fill=EYE, width=2,
                              tags="dyn") if ex < cx else \
                    c.create_line(ex + 5, 111, ex - 4, 116, ex + 5, 121, fill=EYE, width=2, tags="dyn")
            elif blink:
                c.create_arc(ex - 6, 108, ex + 6, 120, start=200, extent=140, style="arc",
                             outline=EYE, width=2, tags="dyn")
            else:
                big = 1 if m == "screenshot" else 0
                c.create_oval(ex - 6 - big, 106 - big, ex + 6 + big, 123 + big, fill=EYE,
                              outline="", tags="dyn")
                c.create_oval(ex - 4 + look, 110, ex + 4 + look, 122, fill=IRIS, outline="", tags="dyn")
                c.create_oval(ex - 2 + look, 116, ex + 3 + look, 121, fill=IRIS_L, outline="", tags="dyn")
                c.create_oval(ex - 4 + look, 108, ex + look, 113, fill="#ffffff", outline="", tags="dyn")
                c.create_oval(ex + 1 + look, 117, ex + 3 + look, 119, fill="#ffffff", outline="", tags="dyn")
                c.create_line(ex - 7, 106, ex + 6, 104, fill=EYE, width=2, tags="dyn")   # lash line
        # brows
        by = 99 if m == "screenshot" else 101
        c.create_line(cx - 21, by, cx - 10, by - 2, fill=HAIR, width=2, tags="dyn")
        c.create_line(cx + 7, by - 2, cx + 18, by, fill=HAIR, width=2, tags="dyn")
        # mouth
        if m == "error":
            c.create_line(cx - 6, 135, cx - 3, 132, cx, 135, cx + 3, 132, cx + 6, 135,
                          fill="#c2405f", width=2, tags="dyn")
        elif m == "screenshot":
            c.create_oval(cx - 3, 131, cx + 3, 137, fill="#c2405f", outline="", tags="dyn")
        elif m == "idle":
            c.create_arc(cx - 4, 130, cx + 4, 136, start=200, extent=140, style="arc",
                         outline="#c2405f", width=2, tags="dyn")
        else:
            c.create_arc(cx - 6, 128, cx + 6, 137, start=200, extent=140, style="arc",
                         outline="#c2405f", width=2, tags="dyn")
        # --- arms + hands ---------------------------------------------------
        bob1 = (2 if (self.t % 2) else -1) if typing else 0
        bob2 = (-1 if (self.t % 2) else 2) if typing else 0
        hl = (168, 181 + bob1)
        hr = (198, 182 + bob2)
        if m == "click":
            hr = (206, 181 + (2 if self.t % 6 < 2 else 0))
        c.create_line(cx - 36, 166, cx - 44, 176, hl[0] + 4, hl[1] - 2, fill=HOOD, width=12,
                      capstyle="round", smooth=True, tags="dyn")
        c.create_line(cx + 36, 166, cx + 22, 178, hr[0] + 6, hr[1] - 1, fill=HOOD_D, width=12,
                      capstyle="round", smooth=True, tags="dyn")
        for hx, hy in (hl, hr):
            c.create_oval(hx - 6, hy - 4, hx + 6, hy + 4, fill=SKIN, outline=SKIN_S, tags="dyn")
        # --- extras ---------------------------------------------------------
        if m == "idle":
            for i, (zx, zy, sz) in enumerate(((262, 104, 8), (271, 93, 10), (282, 80, 12))):
                if (self.t // 6 + i) % 3 != 0:
                    c.create_text(zx, zy - (self.t % 6), text="z", font=_font(sz, bold=True),
                                  fill="#8a93b8", tags="dyn")
            self._steam()
        if m == "error":
            c.create_polygon(cx + 30, 92, cx + 25, 104, cx + 35, 104, fill="#7cc4ff",
                             outline="#4b9ee0", smooth=True, tags="dyn")
        if typing and self.t % 4 == 0:
            for i in range(2):
                x = 150 + ((self.t * 13 + i * 29) % 60)
                c.create_text(x, 172 - (self.t % 4) * 2, text="♪" if i else "·",
                              font=_font(8), fill="#a5b4fc", tags="dyn")
        if m == "screenshot" and (now - self._shot_ts) < 0.35:
            c.create_rectangle(20, 92, 144, 158, fill="#ffffff", outline="", stipple="gray50",
                               tags="dyn")
        # --- bubble -----------------------------------------------------------
        self._bubble(m)
        c.tag_raise("bubble")
        c.tag_raise("status_dot")
        c.tag_raise("status_lbl")
        c.tag_raise("bubble_txt")
        self.root.after(self.TICK_MS, self.tick)

    def _steam(self):
        c = self.cv
        for i in range(2):
            y0 = 164 - ((self.t * 2 + i * 9) % 18)
            x0 = 271 + i * 6 + math.sin((self.t + i * 3) / 3) * 2
            c.create_line(x0, y0, x0 + 2, y0 - 4, x0, y0 - 8, fill="#cfd5ea", width=2,
                          smooth=True, tags="dyn")

    def _draw_screen(self, m: str):
        c = self.cv
        x1, y1, x2, y2 = 20, 92, 144, 158
        if m == "screenshot" or (m != "idle" and self._shot_img is not None
                                 and time.time() - self._shot_ts < 4):
            c.create_rectangle(x1, y1, x2, y2, fill="#0f172a", outline="", tags="dyn")
            if self._shot_img is not None:
                c.create_image((x1 + x2) / 2, (y1 + y2) / 2, image=self._shot_img, tags="dyn")
            else:
                c.create_text((x1 + x2) / 2, (y1 + y2) / 2, text="capturing…", fill="#93c5fd",
                              font=_font(8), tags="dyn")
            for (ax, ay, dx, dy) in ((x1 + 3, y1 + 3, 1, 1), (x2 - 3, y1 + 3, -1, 1),
                                     (x1 + 3, y2 - 3, 1, -1), (x2 - 3, y2 - 3, -1, -1)):
                c.create_line(ax + 8 * dx, ay, ax, ay, ax, ay + 8 * dy, fill="#ffffff", width=2,
                              tags="dyn")
            return
        if m == "idle":
            c.create_rectangle(x1, y1, x2, y2, fill=SCREEN_IDLE, outline="", tags="dyn")
            for i in range(7):
                sx = x1 + 8 + (i * 37 + self.t // 3) % (x2 - x1 - 16)
                sy = y1 + 6 + (i * 23) % (y2 - y1 - 12)
                if (self.t // 4 + i) % 3:
                    c.create_text(sx, sy, text="·", fill="#c7d2fe", font=_font(9), tags="dyn")
            c.create_oval(x2 - 26, y1 + 8, x2 - 12, y1 + 22, fill="#fde68a", outline="", tags="dyn")
            c.create_oval(x2 - 22, y1 + 6, x2 - 9, y1 + 19, fill=SCREEN_IDLE, outline="", tags="dyn")
            return
        if m in ("command", "error"):
            c.create_rectangle(x1, y1, x2, y2, fill=TERM_BG if m == "command" else "#2a0f16",
                               outline="", tags="dyn")
            lines = []
            for ln in self._term[-3:]:
                lines += _wrap(ln, 19, 2)
            if m == "error" and self.event:
                lines = ["! " + ln for ln in _wrap(self.event.get("text", ""), 17, 2)] + \
                        [f"  status {self.event.get('status')}"]
            lines = lines[-5:]
            for i, ln in enumerate(lines):
                c.create_text(x1 + 5, y1 + 5 + i * 12, anchor="nw", text=ln,
                              fill=TERM_FG if m == "command" else "#ff9aa9",
                              font=_font(7, mono=True), tags="dyn")
            if m == "command" and (self.t // 3) % 2:
                yy = y1 + 5 + min(len(lines), 5) * 12
                c.create_rectangle(x1 + 6, yy, x1 + 11, yy + 9, fill=TERM_FG, outline="", tags="dyn")
            return
        # app-ish window for the rest
        c.create_rectangle(x1, y1, x2, y2, fill="#e8edf8", outline="", tags="dyn")
        c.create_rectangle(x1, y1, x2, y1 + 9, fill="#c3cbe0", outline="", tags="dyn")
        for i, col in enumerate(("#ff6b6b", "#ffd166", "#06d6a0")):
            c.create_oval(x1 + 4 + i * 7, y1 + 2.5, x1 + 8 + i * 7, y1 + 6.5, fill=col,
                          outline="", tags="dyn")
        if m == "click":
            px = x1 + 30 + (self.t * 5) % 60
            py = y1 + 28 + math.sin(self.t / 3) * 10
            c.create_rectangle(x1 + 70, y1 + 40, x1 + 110, y1 + 54, fill="#7d6bff", outline="",
                               tags="dyn")
            c.create_polygon(px, py, px, py + 13, px + 3.5, py + 10, px + 6, py + 15, px + 8,
                             py + 14, px + 5.5, py + 9, px + 10, py + 9, fill="#111827",
                             outline="#ffffff", tags="dyn")
            r = 3 + (self.t % 6) * 2
            c.create_oval(px - r, py - r, px + r, py + r, outline="#f59e0b", width=1, tags="dyn")
        elif m in ("type", "keys"):
            c.create_rectangle(x1 + 10, y1 + 24, x2 - 10, y1 + 40, fill="#ffffff",
                               outline="#a5b4fc", tags="dyn")
            n = (self.t % 24)
            c.create_text(x1 + 14, y1 + 32, anchor="w", text="•" * min(n, 14),
                          fill="#4c1d95", font=_font(8), tags="dyn")
        elif m == "files":
            c.create_rectangle(x2 - 40, y1 + 30, x2 - 12, y1 + 52, fill="#fbbf24", outline="",
                               tags="dyn")
            c.create_rectangle(x2 - 40, y1 + 26, x2 - 28, y1 + 31, fill="#fbbf24", outline="",
                               tags="dyn")
            p = (self.t % 14) / 14
            dx = x1 + 14 + p * (x2 - x1 - 60)
            dy = y1 + 20 + math.sin(p * math.pi) * -6
            c.create_rectangle(dx, dy, dx + 14, dy + 18, fill="#ffffff", outline="#94a3b8",
                               tags="dyn")
            for k in range(3):
                c.create_line(dx + 3, dy + 5 + k * 4, dx + 11, dy + 5 + k * 4, fill="#94a3b8",
                              tags="dyn")
        else:
            for i in range(4):
                w = 40 + (i * 17 + self.t) % 50
                c.create_rectangle(x1 + 8, y1 + 16 + i * 10, x1 + 8 + w, y1 + 21 + i * 10,
                                   fill="#cbd5e1", outline="", tags="dyn")

    def _bubble(self, m: str):
        c = self.cv
        ev = self.event
        color = KIND_COLOR.get(m, KIND_COLOR["other"])
        c.itemconfig("status_dot", fill=color)
        if m == "idle":
            label = "idle — waiting for the agent"
            text = "All quiet. I'll show you everything the agent does here."
            if ev:
                ago = int(time.time() - float(ev.get("ts", 0)))
                text = f"Last: {ev.get('text', '')}  ({_ago(ago)})"
        elif m == "error":
            label = f"that failed (HTTP {ev.get('status') if ev else '?'})"
            text = ev.get("text", "") if ev else ""
        else:
            label = KIND_LABEL.get(m, "working")
            text = ev.get("text", "") if ev else ""
        c.itemconfig("status_lbl", text=label.upper(), fill=color)
        c.itemconfig("bubble_txt", text="\n".join(_wrap(text, 44, 2)))
        edge = "#f3b4bd" if m == "error" else BUBBLE_LINE
        c.itemconfig("bubble_shape", outline=edge)
        c.itemconfig("bubble_tail", fill=edge)


def _ago(s: int) -> str:
    if s < 60:
        return f"{s}s ago"
    if s < 3600:
        return f"{s // 60}m ago"
    return f"{s // 3600}h ago"


def make_window(get_state, on_hide=None, on_open=None, x=None, y=None) -> tuple[tk.Tk, AgentBuddy]:
    root = tk.Tk()
    root.title("agent-bridge")
    root.overrideredirect(True)
    root.attributes("-topmost", True)
    transparent = False
    if sys.platform == "win32":
        try:
            root.configure(bg=KEY)
            root.attributes("-transparentcolor", KEY)
            transparent = True
        except Exception:
            pass
    sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
    root.geometry(f"{W}x{H}+{x if x is not None else sw - W - 16}+{y if y is not None else sh - H - 56}")
    buddy = AgentBuddy(root, get_state, on_hide=on_hide, on_open=on_open, transparent=transparent)
    return root, buddy


# ------------------------------------------------------------------ demo
def _demo_state_factory(shot_png: bytes = b""):
    script = [
        (0, None),
        (3, ("command", "Running: dir /b C:\\Users\\Cid\\Downloads", None)),
        (7, ("screenshot", "Looking at the screen", None)),
        (11, ("click", "Pressing “OK”", None)),
        (15, ("type", "Typing 32 characters", None)),
        (19, ("files", "Receiving a file", None)),
        (23, ("command", "Running: Get-Item C:\\nope", 500)),
    ]
    t0 = time.time()
    state = {"events": [], "busy": 0, "shot_png": shot_png, "shot_ts": 0.0}

    def get():
        el = (time.time() - t0) % 30
        evs = []
        for i, (at, spec) in enumerate(script):
            if spec and el >= at:
                kind, text, status = spec
                evs.append({"id": i + 1, "ts": t0 + at + (time.time() - t0 - el), "kind": kind,
                            "text": text, "status": status or 200, "ok": status is None})
        state["events"] = evs
        state["busy"] = 1 if evs and el - script[len(evs)][0] < 3 else 0
        if evs and evs[-1]["kind"] == "screenshot" and not state["shot_ts"]:
            state["shot_ts"] = time.time()
        return state
    return get


if __name__ == "__main__":
    png = b""
    if len(sys.argv) > 2 and sys.argv[1] == "--demo":
        try:
            png = open(sys.argv[2], "rb").read()
        except Exception:
            png = b""
    root, buddy = make_window(_demo_state_factory(png), on_hide=lambda: root.destroy())
    buddy.tick()
    root.mainloop()
