# Agent Bridge 4.0 · Mahiru for Windows

## Downloads

- Standard (desktop companion): https://github.com/cid0980/agent_bridge/releases/latest/download/agent_bridge.exe
- Professional (status pill only — shows while the agent works, nothing when idle): https://github.com/cid0980/agent_bridge/releases/latest/download/agent_bridge_pro.exe

[Download the latest Windows EXE](https://github.com/cid0980/agent_bridge/releases/latest/download/agent_bridge.exe). Close the previous instance before opening the new one. A restart changes the temporary URL. The dashboard only enables combined Copy after cloudflared registers. Keep the token private: this is full computer access. The [professional build](https://github.com/cid0980/agent_bridge/releases/latest/download/agent_bridge_pro.exe) is the same bridge with no companion: only a small status pill while the agent works, and nothing on the screen when it is idle.

- **Bridge**: connection, activity, separate Stop Mahiru, Open live chat and Stop all & quit (confirm in the native desktop window). The latter closes the tunnel and service, not the browser. Closing the console still exits. **Settings** contains developer and build details, Windows setup and health. Dashboard theme follows Windows or your saved choice.
- **Mahiru**: 13 previews, play all/stop, per-reaction toggles, EN/JA or mute, volume, captions, three size presets, battery alerts and Windows call pause. Drag the overlay or use ↔, wheel, minimize, restore, center chat button or right-click menu. Windows call detection is best effort via PhoneCallManager and does not cover every third-party meeting app. Check its availability under Mahiru. Use manual Pause if unavailable. A simulated incoming-call preview does not block work. Voice playback uses Windows MCI. The monitor uses illustrations, not your real screen.
- **Live chat**: local history under `%APPDATA%/agent-bridge/mahiru.json`, 200 entries of up to 2,000 characters. Pending → Delivered on retrieval → Read on explicit acknowledgement. Urgent also pauses automation until acknowledged **and** locally resumed. Stop additionally attempts to close bridge sessions, commands and jobs. Already dispatched work can finish. Clear twice via confirmation to recover if a sender is gone. Anyone with a bridge token can read chat. This is not a sandbox against privileged users. The Windows inbox and Connect-win inbox are separate.
- **Agent protocol**: POST `/agent/status` with `{"state":"working"}` then renew every minute. Send `done` on verified success, `idle` for cancellation, `paused` for pauses. Only explicit sessions trigger greetings. Check `attention` on authenticated JSON objects, `X-Chat-Unread` and `X-Automation-State` on HTTP responses, including binary transfers. GET `/chat/status`, `/chat/unread`, `/chat/history`; acknowledge retrieved IDs with POST `/chat/ack` `{"ids":[1]}` and reply with POST `/chat/reply` `{"text":"Message"}`. The agent must poll; there is no remote resume. Do not log or share private messages. A hold blocks new automation requests (409) and interrupts batches between steps.

---

# 🌉 agent_bridge — give an AI agent hands on your machine

A small bridge that lets a cloud AI agent (Arena Agent Mode, or any tool-using agent)
**read, run, watch, and control things on YOUR computer** — files, shell, apps, screen,
scheduled tasks — through one HTTPS URL + one token.

Built and battle-tested live: on its proving day it hot-loaded tools into itself, debugged
Wayland screenshots, tamed a polkit daemon, completed a multi-step Zoho wizard through
**both** pixel-clicks and DOM-level Marionette automation, and survived a Firefox restart
with full session rescue. Every scar from that day is documented in **[ISSUES.md](ISSUES.md)** —
read it before deploying anywhere new, and the next machine skips the entertainment.

---

## ✨ What's inside

| File | What it is |
|---|---|
| `bridge_v3.py` | **The main server (v3.3). God mode.** Cross-platform; everything runs from this one file. |
| `platform_win.py` | Windows implementations: SendInput, mss screenshots, UI Automation, window control, clipboard, schtasks, winget, security-page opener. |
| `interaction_log.py` | Local SQLite recall store — logs every GUI/UIA action so the agent can look up what worked before. |
| `dashboard.py` | The web UI served at `/ui` (status, live feed, logs, setup panel). |
| `launcher_win.py` | Windows exe entry point: token → bridge → cloudflared → dashboard → desktop companion. Kills leftover cloudflared, keeps old logs, dumps native crashes. |
| `overlay_char.py` | **Miko**, the desktop companion: a little character at a desk who shows what the agent is doing (command on her terminal, the last screenshot on her monitor, clicks, typing, errors). `python overlay_char.py --demo` previews her. |
| `tests/` | `smoke_linux.py` (runs anywhere) and `smoke_windows.py` (clipboard, PowerShell, /run on a real Windows box — runs in CI). |
| `agent_bridge.spec` + `.github/workflows/build-windows.yml` | PyInstaller one-file build, built on a Windows GitHub Actions runner. |
| `bridge_server.py` / `bridge_v2.py` | Earlier generations, kept for history/learning |
| `server.py` | The **MCP-native** version — use this one with Cursor / VS Code / Claude (fastmcp optional) |
| `test_client.py` | Local smoke test |
| `install.sh` / `install.ps1` | One-command installers (Linux/macOS, Windows-with-Python) |
| `agent/bridge.sh` | Helper functions an agent sources to drive the bridge |
| **`ISSUES.md`** | **The field manual:** every bug/footgun from battle-testing + the fix for each. |
| `tools_linux/portal_shot.py` | Wayland-safe screenshot helper (xdg portal, subscribe-first pattern) |
| `tools_linux/ff_tabs.py` | **Firefox Marionette driver** — click buttons by TEXT, close/restore tabs, sessionstore rescue |

## 🧠 v3.1 superpowers

- `/shell/*` — **persistent interactive shells** (multi-session): cwd, exports, sudo prompts survive. `/shell/type` answers prompts; `Ctrl+C` = `\x03`
- `/jobs/*` — **background jobs** with live-offset polling — builds run for hours; also the fix for quick-tunnel ~100 s request drops (ISSUES.md #T1)
- `/files/*` — **binary-safe** upload/download, any size
- `/screenshot` / `POST /shot` — **Wayland-aware** (portal path = black-screen-proof on GNOME/Wayland; ISSUES.md #W1). `/shot` returns base64 JSON for one-call vision loops
- `/gui/open` `/gui/click` — plus **`/gui/click2`** (human-like slow click; zero-latency bursts get dropped on Wayland — ISSUES.md #G1) and **`/gui/safeclick`** (dock-proof: parks the pointer mid-screen so the auto-hide GNOME dash retracts before clicking — #G2)
- `/gui/keys` + `/gui/rawkeys` — full keyboard chords (ctrl/shift/alt/super combos, f1–f12, nav) and raw evdev codes. Always verify each step with `/shot` (#G3)
- `tools_linux/ff_tabs.py` — **the escape hatch:** `list / state / click <tab-title> <button-text> / close / restore-tabs / marionette-on` — DOM-level Firefox control, immune to pixel problems (#F1)
- `/cron/*` — **schedule** things that run while nobody's chatting
- `/install` — the agent **installs what it needs** (pip/apt/snap) instead of waiting for you
- `/tools/add` — **the agent writes NEW endpoints into the live bridge** — no restart, no redeploy. It literally extends itself; tools persist across reboots (`hot_tools.json`)
- `/admin/audit` — every request logged to `audit.log`. Trust, but verify.
- v1 compat: `/run` `/read` `/list` `/system-info`

## ⚡ v3.2 speed layer — work FAST, not politely

v3.1 could drive the GUI, but every action needed a follow-up screenshot to
confirm it. That's 10+ round trips for a 3-step job. v3.2 collapses it:

| do this | not this |
|---|---|
| `POST /gui/batch` — N actions **+ one verification shot** | one request per click, then a screenshot each time |
| `POST /shot {"region":"0,0,900,40","format":"jpg"}` — crop | full 1920×1080 PNG every time (**69× bigger**) |
| `GET /ff/tabs`, `POST /ff/close {"tabs":[...]}` — DOM | pixel-clicking browser chrome |
| `GET /status` once — tunnel URL, tabs, daemons, disk | five probes |
| `POST /safe-kill {"name":"firefox"}` | `pkill -f ...` (can kill your own tunnel) |

```bash
# one batch = a whole GUI sequence + proof
curl -s -X POST localhost:8765/gui/batch -H "X-Bridge-Token: $T" \
  -H "Content-Type: application/json" -d '{"steps":[
    {"op":"click","x":120,"y":40,"safe":true},
    {"op":"key","combo":"ctrl+w"},
    {"op":"sleep","s":0.4},
    {"op":"shot","region":"0,0,900,40","format":"jpg"}]}'

# close 3 browser tabs in ONE call (no screenshots at all)
curl -s -X POST localhost:8765/ff/close -H "X-Bridge-Token: $T" \
  -H "Content-Type: application/json" \
  -d '{"tabs":["Just a moment","Domain Portfolio","hey - Google"]}'
```

**Blast-radius guard:** `/run`, `/shell/run` and `/jobs/start` now return
**409** for any command that would kill `cloudflared` / `agent-tunnel` /
`agent-bridge` — i.e. the channel itself. Override with `"force": true`.
App cleanup goes through `/safe-kill`, which refuses those names outright.

**Status:** `pip install pillow` (install.sh/requirements handle it) — without
Pillow, `region`/`format`/`max_width` are ignored and you get the full PNG.

## 🚀 Quick install — any PC

**Linux / macOS**
```bash
git clone https://github.com/cid0980/agent_bridge.git
cd agent_bridge
./install.sh          # venv + deps + token + cloudflared + autostart (systemd user)
                      # + ydotool/python3-gi + input group on Linux → then LOG OUT & BACK IN once
```

**Windows — one exe, no Python needed (v3.3)**
1. Download the newest `agent_bridge.exe` — permanent direct link:
   **https://github.com/cid0980/agent_bridge/releases/latest/download/agent_bridge.exe**
   (This always serves the latest build. Each push to main publishes a new
   `build-N` release; the 3 newest are kept, older ones auto-deleted. A per-run
   copy also sits under the **Actions** tab → latest run → **Artifacts**.)
   Prefer no companion on the desktop? The professional build has the same
   bridge and dashboard but shows only the agent-working status pill, and only
   while the agent works:
   **https://github.com/cid0980/agent_bridge/releases/latest/download/agent_bridge_pro.exe**
2. Double-click it. On first run it makes & saves a token, starts cloudflared,
   opens a **dashboard** in your browser, and copies the **URL + token** to your
   clipboard. Paste that into your agent. **Miko**, a little character at a
   desk, sits in the corner and shows what the agent is doing — the command it
   runs, the screenshot it just took, clicks and typing (right-click to hide her,
   double-click for the dashboard).
3. Windows will warn once that it's an unsigned app: **More info → Run anyway**.
   See the dashboard's Setup panel (and ISSUES.md #WIN) for the one-time
   Defender exclusion and the optional "start at login as admin".

The exe never turns off Defender, SmartScreen or UAC — it only opens those
Settings pages for *you* to decide. Build it yourself instead? `pip install -r
requirements.txt pyinstaller uiautomation` then `pyinstaller agent_bridge.spec`
on a Windows machine.

The older Python-based Windows installer still works if you prefer it:
```powershell
git clone https://github.com/cid0980/agent_bridge.git
cd agent_bridge
powershell -ExecutionPolicy Bypass -File install.ps1
```

Then (Linux/macOS, or the Python install):
```bash
cloudflared tunnel --url http://127.0.0.1:8765        # prints your https://…trycloudflare.com URL
```
**Paste the URL + token to your agent. Done — it now has hands on your PC.**

After install on Linux, do the one thing no installer can skip: **log out and back in** so
the `input` group membership applies (ISSUES.md #D1). GUI control then works prompt-free.

### Named tunnel (optional, recommended)
Quick-tunnel URLs change every restart (ISSUES.md #T2). For a **permanent** URL:
```bash
cloudflared tunnel login            # opens browser, links your CF account
cloudflared tunnel create agent-bridge
cloudflared tunnel route dns agent-bridge bridge.<your-domain>
# update the systemd unit / run command accordingly — see cloudflared docs
```

## 🆕 v3.4 — field-test fixes (Dec 2026)
- **No more crashes on `/clipboard`** — every Win32 call now has its real signature (64-bit handles were being chopped to 32 bits).
- **PowerShell session works** (`/shell/*` was 500 on every call) and keeps cwd/variables between calls.
- **`/run` tells the truth:** `exit_code`, `ok`, `stdout`, `stderr` fields; `"shell": "powershell"` runs real PowerShell with no cmd.exe quoting layer.
- **Focus is verified:** `/win/focus` says ok only if the window really came to the front; `/gui/keys` and `/gui/type` accept `"window"` to focus first (nothing is sent if Windows refuses) and report `target_window`.
- **Logs you can debug from:** REQ/RES audit lines with IP and errors, `/admin/errors` tracebacks, crash dumps (`crash.log`), previous run logs kept.
- **No orphaned cloudflared** after a crash; `/status` shows when the tunnel URL changed.
- `/read` pages large files (`truncated`, `next_offset`, `tail=`), `/files/upload` path optional, `/files/download` takes POST too, `/shot {"window": ...}` crops to one window, `/win/launch` returns the crash output of an app that dies on startup, key names `escape`/`return`/`browserback` work.
- **Security (round 4):** a wrong token is refused *before* the body is read (a 20 MB junk POST costs the bridge ~1 ms of work, not 20 s); each wrong token is answered after 0.25 → 2 s (the **right token is never delayed or refused** — #AUTH2); `/openapi.json` needs the token; uploads can't write into the bridge's own folders or the Startup folder; `hot_tools.json` entries must be signed by `/tools/add` or they are **not run**.
- **`/run` timeouts are real:** at the deadline the command *and everything it started* are killed and the reply comes back (was: waited for `ping.exe` & co. to finish, and left them running).
- **Audit log hygiene:** typed text, clipboard text and fields named like `password`/`token`/`api_key` are stored as `<redacted N chars>`; the bridge token is never written; `agent_bridge.log` now gets one line per request too; `/admin/memory` shows memory use.
- **New UI:** Miko the desktop companion + a redesigned dashboard.

## 🤖 Agent cheat-sheet (curl)

```bash
H="X-Bridge-Token: <token>"; U="https://<url>.trycloudflare.com"

curl -H "$H" "$U/system-info"                                   # machine vitals
curl -H "$H" -X POST -H 'Content-Type: application/json' \
     -d '{"command":"cd ~/projects && ls"}' "$U/shell/run"      # persistent shell
curl -H "$H" -X POST -H 'Content-Type: application/json' \
     -d '{"command":"flutter build apk"}' "$U/jobs/start"       # background job (long ops!)
curl -H "$H" "$U/jobs/<id>?offset=0"                            # live output
curl -H "$H" -X POST "$U/shot"                                  # one-call vision (base64 png)
curl -H "$H" -X POST -H 'Content-Type: application/json' \
     -d '{"x":400,"y":300}' "$U/gui/safeclick"                  # dock-proof click (Wayland!)
curl -H "$H" -X POST -H 'Content-Type: application/json' \
     -d '{"combo":"ctrl+shift+t"}' "$U/gui/keys"                # keyboard chords
curl -H "$H" -X POST -H 'Content-Type: application/json' \
     -d '{"name":"disk_alert","code":"def run(p):\n import shutil\n u=shutil.disk_usage(\"/\")\n return {\"free_gb\": round(u.free/1e9,1)}"}' \
     "$U/tools/add"                                             # hot-load new power
curl -H "$H" -X POST "$U/tools/disk_alert"                      # call it, immediately live
```

Agents: `source agent/bridge.sh` after exporting `BRIDGE_URL` + `BRIDGE_TOKEN` and
you get `bshell`, `bjob`, `bshot`, `bimg`, `bapp`, `binstall` …

## 🪟 Windows (v3.3) — click by name, not pixels

The same bridge runs on Windows (input via SendInput, screenshots via mss,
scheduling via Task Scheduler, installs via winget). Shells: the persistent
`/shell/*` session is **PowerShell**; one-shot `/run` and `/jobs/start` use
**cmd.exe by default** — send `"shell": "powershell"` for PowerShell. On top of
that it adds endpoints so an agent needn't screenshot-and-guess:

| area | endpoints |
|---|---|
| **UI Automation** (act by control name/role) | `POST /ui/elements`, `POST /ui/click {"name":"OK"}`, `POST /ui/settext` |
| **Windows** | `GET /win/list`, `POST /win/focus`, `POST /win/manage` (move/resize/min/max/close), `POST /win/tree`, `POST /win/wait`, `POST /win/launch`, `POST /win/shot` (one window) |
| **Clipboard** | `GET /clipboard`, `POST /clipboard` |
| **Recall store** (local SQLite history, not ML) | `POST /mem/log`, `GET /mem/query`, `GET /mem/summary`; every GUI/UIA action auto-logs |
| **Live + UI** | `GET /activity`, `GET /activity/feed`, `GET /shot/last`, dashboard at `/ui`, companion toggle `POST /setup/overlay` |
| **Debugging** | `GET /admin/audit?lines=300&grep=/run`, `GET /admin/errors` (full tracebacks; every 500 carries a `request_id`) |
| **Setup (opens pages, changes nothing)** | `POST /setup/security`, `POST /setup/autostart {"admin":true}` |

Dashboard (`http://127.0.0.1:8765/ui`): what the agent is doing right now
(with the last screenshot it took), an activity timeline, the audit log with
search, server errors with tracebacks, connection details (warns when the public
URL changed), the recall store, and a Setup panel whose buttons open the Windows
security pages for you. Miko, the desktop companion, mirrors the same live state.

**Elevated access (optional, your choice):** `POST /setup/autostart {"admin":true}`
creates a logon task that runs the bridge with highest privileges after one
normal UAC consent — then admin-level work needs no per-action UAC. The bridge
**never** clicks a UAC dialog, touches the secure desktop/lock screen, or
disables any security control; Windows blocks those for every program.

## 🔒 Security notes (read these)

- The token is the **only** lock on the door. Anyone with URL + token gets a shell as your user — including `sudo` via the interactive shell. Never post them publicly; close the tunnel when done.
- Every request is logged to **`audit.log` in `~/local-mcp-bridge/`** — on Windows that is `C:\Users\<you>\local-mcp-bridge\audit.log` (NOT %APPDATA%). It is on disk and kept across restarts (rotates at 20 MB into `audit.log.1` … `.4`). State-changing requests are written and fsync'd *before* they run, with the client IP; failures include their error text. `GET /admin/audit` shows the tail; `/status` → `logs` prints the exact paths. Tracebacks go to `errors.log` beside it.
- Uploads (`/files/upload`) only write inside your user folder and the temp folder unless you set `BRIDGE_WRITE_ROOTS` (a `;`-separated list on Windows, or `*`), never replace an existing file without `overwrite=true`, and never write into `~/local-mcp-bridge`, `%APPDATA%\agent-bridge` or a Startup folder.
- What the audit log does NOT store: typed text (`/gui/type`, `/shell/type`, batch steps), clipboard text, and any JSON field named like password / secret / token / api_key — they appear as `<redacted N chars>`. Commands sent to `/run`, `/shell/run` and `/jobs/start` ARE stored in full (that is the record of what ran) — don't put passwords in command lines. `BRIDGE_AUDIT_FULL=1` turns redaction off. Size: 10 MB × 6 files max (`BRIDGE_AUDIT_MAX_MB`, `BRIDGE_AUDIT_KEEP`).
- Wrong tokens: answered with 401 after a delay that grows per source address — 250 ms, 500 ms, 1 s, then 2 s each. **A correct token is never delayed or refused**, even from the same address (many people can share one address, so locking an address out let strangers lock you out — #AUTH2). Only the first 10 wrong tries per address (max 20 per minute overall) get their own audit line; the rest are summed up once a minute. The dashboard shows a red banner. Request bodies with a wrong token are never read.
- **Hot tools** (`/tools/add`) are Python that runs inside the bridge, now and at every start. Each saved entry is signed with `~/local-mcp-bridge/hot_tools.key`; an entry that wasn't saved by `/tools/add` on this PC is refused at start and logged (tools saved by v3.3 must be added again once). `BRIDGE_HOT_TOOLS=0` turns the feature off.
- **The token is the only lock.** Whoever has it has a full shell as you (that's what the bridge is for). The kill-guard (refuses commands that would kill the tunnel) is a safety net against *mistakes*, not a security boundary — a determined token holder can always get around a text filter.
- `/health` is unauthenticated but now returns only `{"ok":true}` — tool names and shell sessions are behind the token-protected `/status`.
- Quick-tunnel traffic terminates at Cloudflare's edge. For stricter setups use a named tunnel + **Cloudflare Access**, or restrict to localhost-only and skip the tunnel entirely for LAN use.
- `/tools/add` runs arbitrary Python — that's the point (god mode), and it's why the token matters.
- Secrets typed into `/shell/type` (e.g. sudo passwords) appear in `audit.log` — it's chmod-600-worthy on multi-user machines.
- While `firefox --marionette` runs, 127.0.0.1:2828 is an unauthenticated browser remote — restart Firefox to close it (ISSUES.md #F4).

## 🗺 Roadmap / known limits
- Named tunnel not configured automatically (needs your Cloudflare login once)
- Job registry is in-memory (log files survive restarts; tracking doesn't)
- The remote PC cannot initiate contact with the chat — it can only leave you files/logs
