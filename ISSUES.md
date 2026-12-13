# ISSUES.md — agent_bridge field manual

Everything that went wrong setting up and driving this bridge on a real
GNOME/Wayland Ubuntu desktop (Oct 31, 2026), why it went wrong, what fixed it,
and how to avoid every one of these traps on a fresh PC.

> **TL;DR golden path:** run `install.sh` as the desktop user (it now installs
> `ydotool` + `python3-gi`, puts you in the `input` group, enables
> `ydotool.service`), **log out & back in once**, prefer a **named Cloudflare
> tunnel** over quick tunnels, and for any stubborn web UI use
> `tools_linux/ff_tabs.py <cmd>` (Marionette DOM clicks) instead of pixel-clicking.
> If you do exactly that, none of the issues below can bite you.

---

## 0. Symptom → first-aid table

| Symptom | Jump to |
|---|---|
| `ModuleNotFoundError: mcp.server.fastmcp` | #C1 |
| sudo installs hang / password prompt via bridge | #S1, #S2 |
| Tunnel responds with empty body / request hangs | #T1 |
| Old tunnel URL dead (curl exit 6 / HTTP 000) | #T2 |
| Screenshot is a 6 KB black PNG on Wayland | #W1 |
| Bridge went dark right after a cleanup command | #S6 (you killed cloudflared) |
| gnome-screenshot hangs then segfaults | #W2 |
| Screenshot D-Bus call = `AccessDenied` | #W3 |
| Portal screenshot call hangs ~60 s then times out | #W4 |
| `ydotoold` exits silently / socket EADDRINUSE | #D2 |
| `systemd-run` ydotoold unit keeps flapping inactive | #D3 |
| User-mode ydotoold: `Permission denied` on /dev/uinput | #D4 |
| pkexec'd daemon dies the moment pkexec returns | #D5 |
| `pgrep ydotoold` matches my own probe → wrong kill | #S3 |
| Clicks "work" (hover/tooltip visible) but buttons ignore them | #G1 |
| Agent takes a screenshot per action (slow) | #G8 (use /gui/batch + region crop) |
| GNOME dock pops up and eats clicks near screen bottom | #G2 |
| Ctrl+1..8 / Ctrl+PageUp sometimes do nothing in Firefox | #G3 |
| Tab-strip clicks land on the *wrong* tab | #G4 |
| Agent closed the WRONG tab with Ctrl+W | #G5 |
| Cursor invisible in portal screenshots | #G6 |
| Ctrl+F + Enter doesn't press a `<button>` | #F5 |
| Firefox restart lost all tabs | #F3 |
| Marionette `GetCurrentUrl` returns `None` | #F2 |
| Red striped bar under the address bar | #F4 |
| Token/secret got pasted into the address bar | #P1 |

---

## 1. 🔧 Core bridge issues (#C)

### #C1 — `mcp.server.fastmcp` import broken
- **Symptom:** v1 server crashed on import on the current python-mcp builds.
- **Root cause:** `fastmcp` lives in its own package now; the path flipped across releases.
- **Fix:** `requirements.txt` pins `fastmcp>=4.0` (tested 4.1.4). `server.py` imports plain `fastmcp`.
- **Prevention:** `pip install -r requirements.txt` — do not hand-pick versions.

### #C2 — One bridge per port (8765), and "ghost" bridge processes
- **Symptom:** second bridge instance fails to bind 8765; agent flaps between two stale processes.
- **Root cause:** uvicorn single-binds; old bridge survived with the old token.
- **Fix (worked in the field):** kill with a **bracket self-guard** so your probe doesn't match itself:
  `pkill -f "bridge_v3\.py"` used carefully, or `pkill -f "bridge_v[3].py"`. Same for daemons: `pkill -f "ydotoo[l]d"` (the `[l]` keeps pgrep/pkill from matching the pkill command line itself).
- **Prevention:** systemd unit (`agent-bridge.service`) owns the lifecycle — never start a second bridge by hand; use `systemctl --user restart agent-bridge`.

### #C3 — JSON shell-ingestion mangles scripts routed through `/run`
- **Symptom:** multi-line sed/python one-liners arrive corrupted; `printf`/`echo` double-escape hell.
- **Root cause:** command text travels JSON → `/run` → `sh -c` → bash — every layer re-escapes quotes/backslashes.
- **Fix:** never paste scripts into `/run` bodies. Write the script locally, **base64 it**, decode on target:
  ```bash
  B64=$(base64 -w0 myscript.py)
  curl -X POST ... /run -d "{\"command\":\"echo $B64 | base64 -d > /tmp/myscript.py && python3 /tmp/myscript.py\"}"
  ```
  The bridge also has native `/files/upload` for larger payloads.
- **Prevention (agents):** `agent/bridge.sh` already ships `brun`/`bup` helpers doing exactly this.

### #C4 — `test_client.py` / sandbox probes mislead on Wayland boxes
- **Symptom:** dev laptop (headless) screenshot "works"; user's Wayland desktop shows black.
- **Lesson:** GUI endpoints only make sense on the *user's actual desktop*. Validate there, not in the build sandbox.

### #C5 — Never restart `agent-bridge.service` from inside the bridge
- **Symptom:** `systemctl --user restart agent-bridge` via `/run` → request dies with `exit code -15` (SIGTERM) and the reply never comes.
- **Root cause:** the command runs as a child of the service — restarting the unit kills your own caller.
- **Fix:** it *did* restart (systemd brought v3.1 back 3 s later); just run the follow-up `/health` check as a SEPARATE request. Rule: service lifecycle commands are fire-and-forget — put the verification in the next call.

---

## 2. 🌐 Transport / tunnel issues (#T)

### #T1 — Cloudflare **quick** tunnel drops requests held >~100 s (empty-body responses)
- **Symptom:** long `/shell/run` (apt, builds) returns an EMPTY response around 100–120 s; command actually kept running server-side.
- **Root cause:** quick tunnels (trycloudflare.com) enforce an edge timeout on open responses.
- **Fix:** anything long-running goes through **`/jobs/start`** (background) + poll `/jobs/{id}?offset=N` — response never stays open >100 s.
- **Pattern that always works:** `/jobs/start → poll → read till exit_code`.
- **Prevention:** keep quick tunnels for interactive ops only. Long builds/installs = **jobs API**, every time.

### #T2 — Quick-tunnel URL churn + DNS goes stale
- **Symptom:** agent calls yesterdays's URL → `curl exit 6` (DNS), HTTP 000 forever.
- **Root cause:** quick-tunnel subdomains are released when the process restarts (reboot, service restart); the agent's saved URL points into the void.
- **Fix:** get the new URL from the machine: `journalctl --user -u agent-tunnel | grep trycloudflare` — or use TWO URLs in parallel only while both resolve (seen live: one tunnel dead, the older one still answering).
- **Prevention (recommended):** use a **named tunnel** (README → "Named tunnel") so the URL is permanent: `cloudflared tunnel login; cloudflared tunnel create agent-bridge; cloudflared tunnel route dns agent-bridge bridge.<your-domain>`. Optional Cloudflare Access rule on top.

---

## 3. 🐚 Shell / jobs issues (#S)

### #S1 — sudo/apt through the bridge hang forever
- **Symptom:** `apt install ydotool` via `/shell/run` stalls.
- **Root cause:** apt waits on a password prompt; pexpect shell has no `sudo -S` pipeline by default.
- **Fix:** route privilege escalations as **jobs**: `/jobs/start pkexec <cmd>` → polkit popup appears on the user's screen → user (or agent, careful!) approves → job completes. Never `sudo` inline.
- **Prevention:** installer needs sudo only once (`install.sh` calls `sudo apt-get` interactively on your own keyboard). After that, `input`-group membership removes most escalation needs (#D-series).

### #S2 — Foreground `pkexec` wedges the persistent shell
- **Symptom:** after `pkexec something` in `/shell/run`, the shell never returns to prompt; next commands land nowhere.
- **Root cause:** pkexec grabs the tty; pexpect's marker prompt vanishes.
- **Fix / recovery:** inject Ctrl+C via `/shell/type` text `"\x03"` **twice**, then `/shell/drain`.
- ⚠️ **COLLATERAL DAMAGE WARNING:** that Ctrl+C also kills the shell's *job children* — it terminated the pkexec-owned daemon once (#D5). Avoid Ctrl+C'ing a shell that parents a pkexec-held daemon; if possible, recover with `/shell/drain` first, Ctrl+C last.

### #S3 — `pgrep ydotoold` (and similar) matches the probe process itself
- **Symptom:** "is it running?" checks return a PID — yours. Kill scripts kill nothing/everything wrong.
- **Fix:** bracket trick: `pgrep -af "ydotoo[l]d"`. The `[l]` regex still matches the real string but not the literal probe command line.
- **Prevention:** apply the bracket trick to **any** pgrep/pkill from automation.

### #S4 — `/shell/type wait=true` swallowed prompts (v2 bug)
- **Symptom:** typed input appeared to vanish; follow-up reads empty.
- **Fix (shipped in v3):** `type()` sleeps + drains instead of `expect`-wait when `wait=false`; v3.1 keeps this. If you revive v2, expect the bug — don't reintroduce.

### #S5 — Panel/crash dialogs (VS Code crash reporter etc.) steal click focus
- **Symptom:** clicks mysteriously do nothing while a modal crash dialog hides behind.
- **Fix:** screenshot FIRST ({POST /shot}) before input injection lands anywhere; dialogs are visible instantly in the frame.

---

### #S6 — I killed my own tunnel with a "cleanup" `pkill` (v3.2 fix)
- **Symptom:** the agent asks for a desktop cleanup; Firefox and terminals
  close, then **the whole bridge goes dark** — `curl /health` now returns a
  Cloudflare `Error 1033 · unable to resolve it` page. Nothing on the PC is
  broken; the *channel* is gone.
- **Root cause:** `cloudflared` was being run **manually in one of those
  terminal windows**. `pkill -x gnome-terminal-server` closed every terminal —
  including the process group hosting the tunnel. The bridge survived, but
  there was no tunnel left to reach it.
- **Rule:** the tunnel and the bridge are the agent's **oxygen**. Never let a
  generic cleanup pattern (`pkill <app>`, `killall`, `systemctl stop`, logout)
  reach them.
- **v3.2 fix:** `/run`, `/shell/run` and `/jobs/start` return **HTTP 409**
  when a command contains a kill verb *and* one of
  `cloudflared|agent-tunnel|agent-bridge|bridge_v3`. Override with
  `"force": true`. App cleanup goes through `POST /safe-kill {"name":"firefox"}`,
  which refuses those four names outright.
- **Prevention:** run the tunnel under systemd (`agent-tunnel.service` —
  `install.sh` sets it up), never in a terminal window; and order any
  "close everything" as **apps → daemons → services last**
  (`systemctl --user disable --now agent-bridge agent-tunnel`).

## 4. 🖼️ Wayland screenshots (#W) — the big one

### #W1 — `mss` returns a silent black 6 KB frame on Wayland
- **Symptom:** `/screenshot` "works" (200 OK), image is pure black.
- **Root cause:** X11 screen-grab APIs read the void under Wayland. mss has no portal integration.
- **Fix (v3.1):** `_is_wayland()` detection → **portal screenshot first** (`tools_linux/portal_shot.py`). mss is the last-ditch fallback and its output is size-validated (>10 KB) so a black frame can't pass silently.
- **Prevention:** ensure `python3-gi` is installed (`install.sh` does it). Portal needs session env — the bridge sets `XDG_RUNTIME_DIR` + `DBUS_SESSION_BUS_ADDRESS` automatically.

### #W2 — `gnome-screenshot` hangs ~30 s then segfaults
- **Symptom:** exactly that. It also blocks while a polkit popup is up.
- **Root cause:** gnome-screenshot is X11-era tooling; under Wayland+snap confinement it wedges on screen access.
- **v3.1 behavior:** skipped entirely on Wayland.
- **Prevention:** don't install it as a workaround — the portal path is strictly better.

### #W3 — direct `org.gnome.Shell.Screenshot` D-Bus call → `GDBus.Error: AccessDenied`
- **Symptom:** `Screenshot is not allowed` from gdbus.
- **Root cause:** GNOME restricted the shell screenshot API to internal callers; apps must go through xdg-desktop-portal.
- **Lesson:** portal APIs only; shell bus is a dead end for arbitrary callers.

### #W4 — portal Screenshot hangs ~60 s then TIMEOUT (the afternoon-eater)
- **Symptom:** portal API called from python-gi: call returns, but nothing ever responds; every variant times out.
- **Root cause (root of the whole mess):** the code subscribed to the portal `Response` signal **after** making the call. The portal round-trips in tens of ms → the response fired before the listener existed → client waited forever.
- **Fix (in `portal_shot.py`):** `signal_subscribe()` FIRST, `call_sync("Screenshot")` SECOND. That single ordering flip made non-interactive portal capture 100% reliable.
- **Prevention:** reuse `portal_shot.py` verbatim; don't reimplement.

---

## 5. 🎹 Input daemon issues (#D) — ydotool/ydotoold

### #D1 — "just run ydotoold" is four failure modes in a trench coat
- The reliable end-state:
  1. `sudo apt install ydotool` (install.sh does this),
  2. `sudo usermod -aG input $USER` (install.sh does this),
  3. `systemctl enable --now ydotool.service` (install.sh does this),
  4. **LOG OUT AND BACK IN once.** Group membership is frozen into the session at login — no reload short of relogin picks it up. `sg`/`newgrp` are **not** available on stock Ubuntu to dodge this; don't try.
- After relogin: `/gui/*` endpoints work with zero pkexec prompts, forever.

### #D2 — `ydotoold` silently dies: stale socket (`EADDRINUSE`)
- **Symptom:** daemon "starts", exits instantly, no error printed anywhere obvious; `/gui/click` → CONNECTION_REFUSED.
- **Root cause:** ydotoold does NOT unlink a stale `/tmp/.ydotool_socket` on start-up — bind fails, daemon exits without logging.
- **Fix:** `rm -f /tmp/.ydotool_socket` before EVERY ydotoold (re)start. Non-negotiable.
- **Prevention:** `ydotool.service` uses its own socket path; on manual restarts always `rm -f` first.

### #D3 — `systemd-run --user ydotoold` transient unit flaps `inactive(dead)`
- **Symptom:** unit bounces between active and dead; daemon gone each check.
- **Root cause:** ydotoold forks; systemd transient units see the intermediate exit and reap the service.
- **Lesson:** don't re-launch ydotoold via systemd-run; use the stock service.

### #D4 — `chmod 0666 /dev/uinput` is NOT enough for a user-mode daemon
- **Symptom:** even with world-writable uinput, my user-owned ydotoold got "Permission denied".
- **Root cause:** uinput access for ydotool's virtual device path depends on **input group credentials**, which are captured at session start (see #D1 step 4). chmod changes the node, not your process credentials.
- **Fix:** input group + relogin. There is no shortcut; three workarounds died on this hill.

### #D5 — pkexec kills ALL descendants when its direct command exits (polkit scope reaping)
- **Symptom:** pkexec'd `ydotoold &` (or `setsid nohup ydotoold &`) dies *silently* moments later — daemon vanished while logs said it "started".
- **Root cause:** polkit's systemd scope teardown: when pkexec's command exits, the entire scope (including detached children) is SIGKILLed. `(ydotoold &)` and even `setsid nohup` both die.
- **Fix (golden daemon pattern — only needed if you must go around the input group):**
  keep pkexec **in the foreground with a held child**:
  ```bash
  rm -f /tmp/.ydotool_socket
  pkexec sh -c 'ydotoold --socket-path=/tmp/.ydotool_socket & P=$!; sleep 2; chmod 0666 /tmp/.ydotool_socket; wait $P'
  # run as a /jobs/start job so the tunnel doesn't drop it (#T1); it runs forever BY DESIGN
  ```
- **Daemon dies at reboot anyway → the stock service + input group (#D1) is the durable path.**

### #D6 — root-daemon race: foreground ydotoold blocked the chmod step
- **Symptom:** socket exists but 0666 never applied (owner root, socket 0600 root-only).
- **Root cause:** inside the pkexec chain, running ydotoold in the *foreground* blocked the script from reaching `chmod`.
- **Fix:** `ydotoold & P=$!; sleep 2; chmod 0666 ...; wait $P` — background the daemon, chmod while it binds, then hold pkexec open on `wait`.

---

## 6. 🖱️ GUI / vision-loop issues (#G)

### #G1 — Bare `ydotool click 0xC0` bursts get silently dropped
- **Symptom:** `/gui/click` returns 200, tooltip confirms the pointer is ON the button, the button ignores the click. Repeatedly.
- **Root cause:** press+release with nanosecond separation race the compositor/app input pipeline on this Wayland stack. Pointer *motion* arrives; *button* events vanish.
- **Fix (v3.1):** `/gui/click2` = move → settle 250 ms → press → hold 120 ms → release. The moment we switched, sidebar clicks started working (confirmed by Zoho's reaction dialogs).
- **Prevention:** default to `click2` everywhere on Wayland; keep `/gui/click` only for compatibility.

### #G2 — GNOME auto-hide dash EATS clicks anywhere near the screen bottom
- **Symptom:** a click aimed at a bottom-row button does nothing; screenshot then shows the dash overlay sitting over the footer; the page never advanced (three consecutive attempts!).
- **Root cause:** pointer resting/approaching lower strip re-reveals the auto-hide dock; the dock surface captures the press that lands during/after its slide-up.
- **Fix (v3.1):** `/gui/safeclick` — park the pointer mid-screen (letting the dock retract), wait 1.2 s, then move directly to the target and slow-click. Also valid: fullscreen the window first (`/gui/keys` f11) — the dock cannot overlay a fullscreen client.
- **Prevention:** for any bottom-strip target, use safeclick or F11 + safeclick.

### #G3 — Keyboard chords are delivered but apps ignore them without a real focus-state
- **Symptom:** Ctrl+1 accepted by daemon (379 ms RTT) but Firefox never switched tabs; Ctrl+W then closed *whatever happened to be active* (user's Claude tab died as collateral once).
- **Root cause:** ydotool injects at evdev level; whether the app *reacts* depends on which window/pane has keyboard focus, which is unobservable from evdev alone.
- **Fix:** never chain keyboard actions without a `/shot` verify frame between steps. `Ctrl+PageUp`/`Ctrl+PageDown` tab-walks proved reliable once the *window* was clicked-for-focus first.
- **Prevention:** feedback loop: action → `/shot` → confirm → next action.

### #G4 — Compact tab-strip coordinates drift (hits the *neighbor* tab)
- **Symptom:** clicks on a tab × landed on the adjacent tab's body, selecting it instead.
- **Root cause:** compact tab bars compress shifts (~15 px swerve); stale coordinates from an old screenshot kill precision.
- **Fix rule:** for any destructive click (×), re-locate from a FRESH frame immediately before pressing — never press from memorized coordinates. Better: tab ops via marionette (`/tmp close` via ff_tabs.py) — zero pixels.

### #G5 — Two-pilot hazard: human + agent injecting input at the same time
- **Symptom:** agent's click lands when the user mid-types/mid-pastes → state changes misattributed (the wrong tab got closed while the user was literally pasting a token into the omnibar).
- **Fix rule:** request a hands-off window before any multi-step GUI run ("Hands off — go do it!" mode). Also always report to the user what's about to be clicked.

### #G6 — The cursor is invisible in portal screenshots
- **Symptom:** you cannot visually verify pointer position from frames.
- **Consequence:** never confirm "pointer is at X" by screenshot; confirm by *hover side effects* (tooltips) or circumstantial frame diffs.
- **Better:** skip pointer calibration entirely → Marionette (#F).

### #G7 — Page zooming is NOT a click-solver, it re-positions worst-case elements
- **Symptom:** Ctrl+minus×2 moved the footer button *into* the dock's reach, worsening clicks.
- **Lesson:** zoom shifts fixed-position elements toward the viewport edge; don't reach for zoom to dodge overlay zones.
- **Cleanup note:** reset with Ctrl+0 when you're done (we reset the user's browser at the end).

---

### #G8 — Screenshot spam: a 3-click job cost 12 full frames (v3.2 fix)
- **Symptom:** the user notices the agent taking screenshot after screenshot
  to close a couple of tabs. Each frame is a full 1920×1080 PNG (~0.1–2 MB)
  and a ~1–2 s round trip, so a trivial job crawls.
- **Root cause (three, all fixable):**
  1. `ydotool` is **write-only** — it reports the codes it sent, never what the
     app did. So every action seems to need a visual confirmation.
  2. Failures (#G1 dock eating clicks, #G4 tab drift, #G3 focus races) are
     invisible until the next frame, and each failure costs another frame.
  3. Full-screen frames were sent to answer a 900×40 question.
- **v3.2 fix:**
  - `POST /gui/batch` — N actions **plus one `shot` step** in a single request.
  - `/shot` accepts `region` (crop), `max_width` (downscale), `format=jpg`
    → measured on one frame: tab-strip crop **69× smaller**, dialog crop
    **57×**, half-width JPEG **4.6×**.
  - Browser work needs no pixels at all: `/ff/tabs`, `/ff/close`, `/ff/click`,
    `/ff/js` talk to the DOM through Marionette.
- **Rule:** plan the sequence, fire it as **one batch**, verify with **one**
  cropped shot. Trust return values (`{"closed": true}`) instead of
  re-photographing the screen.

## 7. 🦊 Firefox / Marionette automation (#F) — the escape hatch that ended the war

### #F1 — Why marionette is the final boss tier
Pixel clicking on this desktop = unreliable (dock eats presses, scale drift, focus races, invisible cursor). **Marionette clicks DOM buttons by their text**: zero coordinates, immune to all overlay/focus/dock/zoom problems. It marched through a 3-step Zoho wizard in ~8 s after pointer attempts failed for ~25 minutes.

### #F2 — Protocol landmines (all baked into `tools_linux/ff_tabs.py`)
- HTTP-alike framing: `<bytelen>:<json>` packets, each is `[type, id, error, data]`; `data` is sometimes `{"value": ...}` and sometimes the raw list — unpack **both** ways.
- `WebDriver:GetCurrentUrl` returned `None` on Firefox 154 (snap build) — **address tabs by TITLE** (`WebDriver:GetTitle`), not URL.
- One `WebDriver:NewSession` per connection.
- To click: dispatch the full event cascade (`pointerover/pointerdown/mousedown/pointerup/mouseup/click`) then `el.click()`; plain `.click()` sometimes misses React/Ember handlers.
- `WebDriver:CloseWindow` on the **last tab kills Firefox entirely** — ff_tabs guards for it.

### #F3 — Restarting Firefox can silently nuke the tab session (and re-writes the evidence!)
- **Symptom:** after `pkill firefox` + relaunch, only "New Tab" came back; `SessionStore.restoreLastSession()` no-op'd.
- **Root cause (critical):** the *running* Firefox continuously overwrites `recovery.jsonlz4` with the CURRENT session — within seconds the old 14-tab state in `recovery.jsonlz4` was destroyed. The survivor was **`recovery.baklz4`** (timestamped before the kill).
- **Fix (recovery recipe):**
  1. **Immediately snapshot the sessionstore files before restarting Firefox:** `cp ~/snap/firefox/common/.mozilla/firefox/*/sessionstore-backups/* /tmp/ss_save/`.
  2. If lost: decode `recovery.baklz4` (pure-python jsonlz4 decoder inside `ff_tabs.py restore-tabs`) → extract tab URLs → reopen all via Marionette.
  3. `(pkill TERM → wait → relaunch with --marionette --marionette-port 2828)` is `ff_tabs.py marionette-on`.
- **Prevention:** set Firefox → Settings → "Open previous windows and tabs" to always-restore, so NORMAL restarts auto-recover; still snapshot before any script-kill.

### #F4 — Red striped bar under the address bar
- **Symptom:** after `firefox --marionette`, a red-striped banner under the toolbar.
- **Meaning:** firefox's "controlled by automation" indicator — normal while marionette is enabled; any local process can drive the browser via 127.0.0.1:2828 while it's on.
- **Handling:** fine while working; when done, restart Firefox normally (banner + listener both disappear). The URL on the bar: tabs restore via History → Recently Closed Windows if "restore previous session" was off (#F3).

### #F5 — Ctrl+F + Enter doesn't press `<button>` elements
- **Symptom:** find-bar says "1 of 1 match", button text highlights green, Esc + Enter does nothing.
- **Root cause:** Enter-after-find only *activates* anchors (`<a>`); Zoho's wizard buttons are real `<button>`s.
- **Lesson:** find-text is a good *locator* (status bar shows match counts — useful for diagnostics!) but not a clicker. Marionette clicks them by text instead.

### #F6 — Reconnecting arena-clients
- When Firefox is restarted, other tabs like chat UIs reconnect on reload; nothing to do. But don't restart Firefox while your agent session materially depends on page state (forms!) that isn't server-side-backed.

---

## 8. 🧭 Agent-tactic failures to never repeat (#A)

1. **Never blind-close a tab with chords.** Ctrl+W kills whatever is active — after a failed Ctrl+1 "select", it closed the user's *Claude* tab instead of the target. Recovery existed (Ctrl+Shift+T) but trust paid the price. Use Marionette close-by-title or a fresh-frame vision click.
2. **Verify EVERY step with a screenshot.** Each unverified assumption in this session cost 5–15 minutes of correction (assumed scale factor, assumed tooltips, assumed focus states).
3. **Esc before Enter on any modal** — Enter presses whatever the default action is (in one dialog it was "Yes, quit setup" — exactly what we didn't want).
4. **Hands-off consent before multi-step GUI runs** (ask the user!). Two pilots crashed two operations before consent was taken.
5. **Announce side effects.** The user watched our run live in the Arena chat tab — the screenshots and button presses were visible; say what you'll do before you do it.
6. **Don't retry dead ends.** mss-black, gnome-screenshot segfault, systemd-run flapping — each wasted a round-trip because earlier failures weren't consulted. That's what this file is for.

---

## 9. 🔐 Security lessons (#P)

### #P1 — A GitHub PAT got pasted into the Firefox address bar
- **Symptom:** the fine-grained token sat in the omnibox with "Search with Google" under it — pressing Enter would have pushed the token to a search engine.
- **Response:** Esc to clear, then **revoke the token** (Settings → Developer settings → Fine-grained tokens → Delete). Any token that crossed AI chats/screenshots/omnibars counts as burned.
- **Prevention:** never paste tokens into browser UI; the bridge stores its token at `~/.bridge_token` with `chmod 600` (install.sh does this), and clients pass it as the `X-Bridge-Token` header.

### #P2 — Bridge token = full shell
- The bridge is a root of this machine (shell + file transfer + sudo-adjacent flows). The token in the wrong hands = your machine.
- `audit.log` records every request — review it: `/admin/audit`.
- Quick tunnels are unauthenticated beyond the token; consider Cloudflare **Access** on the named tunnel (#T2) for production.

### #P3 — Marionette listening port
- While `firefox --marionette` runs, localhost:2828 is an unauthenticated remote control of the browser. Local-only (127.0.0.1) — but restart Firefox when your operation is done (#F4).

---

## 10. ✅ Fresh-PC checklist (do these and never meet the issues above)

On the target Linux (Ubuntu/GNOME Wayland tested):

1. Clone + install:
   ```bash
   git clone https://github.com/cid0980/agent_bridge.git && cd agent_bridge
   ./install.sh            # venv + deps + ydotool + python3-gi + input group + services
   ```
2. **Log out & back in** (input group binds to the login session — #D1).
3. Prefer a **named tunnel** for a permanent URL (README section) — #T2.
4. Agent-side: `source agent/bridge.sh` for `bshell/bjob/bshot/bsc...` helpers — base64-encapsulation and jobs-polling built in (#C3, #T1).
5. Enable Firefox "restore previous windows on startup" (Settings → General → Startup) — #F3.
6. For GUI work: default to `/gui/click2` / `/gui/safeclick` (never bare click) and `/shot`-verify every step (#G1, #G2, #G3).
7. For web-app flows inside Firefox: use `tools_linux/ff_tabs.py` (marionette) instead of pixels (#F1).
8. Before any script restarts Firefox: `cp -r ~/snap/firefox/common/.mozilla/firefox/*/sessionstore-backups /tmp/ss_save/` — #F3.
9. Keep secrets out of browser UI; regenerate anything that leaked — #P1.
10. When in doubt: look in this file first.

### 11. ✅ v3.2 fast-operating rules (whoever drives next)
1. `GET /status` first — tunnel URL, daemons, tabs, disk in ONE call.
2. Browser → Marionette (`/ff/*`); pixels only for non-browser UI.
3. One `POST /gui/batch` per job, with `{"op":"shot","region":…}` at the end.
4. Crop before you send: `region`, `max_width`, `format=jpg`.
5. Apps get `POST /safe-kill`; never a broad `pkill` (#S6).
6. Long commands → `/jobs/start` + poll, never a held request (#T1).
7. Shut down in order: apps → daemons → **services last**.

---

## 12. 🪟 WINDOWS field manual (#WIN) — v3.3 port

The bridge now runs on Windows. Different plumbing, same endpoints. Linux is
untouched (everything branches at runtime on `os.name`).

### #WIN1 — what replaces each Linux piece
| job | Linux | Windows |
|---|---|---|
| mouse/keyboard/type/scroll | ydotool (evdev) | `platform_win.py` via **SendInput** (ctypes) |
| screenshot | xdg portal / mss | **mss** directly (no Wayland portal) |
| click by name | — | **UI Automation** (`uiautomation` pip pkg) |
| kill / probe | pkill / pgrep | **taskkill / tasklist** (psutil if present) |
| schedule | crontab | **schtasks** (tasks namespaced under `agent-bridge\`) |
| install | apt / snap | **winget** (pip only outside the exe) |
| shell | bash (pexpect) | **PowerShell** (PopenSpawn, prompt-function marker) |
| tunnel URL | journalctl | file `%APPDATA%\agent-bridge\tunnel.url` (launcher writes it) |

`/gui/rawkeys` is Linux-only (raw evdev). On Windows use `/gui/keys` with named
combos, or the UIA endpoints.

### #WIN2 — unsigned-exe friction is EXPECTED, not a bug
- **SmartScreen** ("Windows protected your PC"): one-time, **More info → Run
  anyway**. Only a paid code-signing cert removes it.
- **Defender** may quarantine a PyInstaller exe that has a remote shell +
  screen control (it looks like RAT behaviour — because functionally it is one,
  with your consent). Add a Defender **folder exclusion** for the exe's folder
  (the dashboard Setup panel opens the page and shows the exact path).
- **Firewall**: usually no prompt — the bridge binds `127.0.0.1` only and the
  tunnel dials outward.
The bridge opens these Settings pages for you and **never toggles them itself**.

### #WIN3 — elevation without endless UAC
Admin-level file/process work needs an elevated token. Rather than click a UAC
dialog per action (impossible — UAC lives on the secure desktop, off-limits to
every automation tool), do it once: `POST /setup/autostart {"admin":true}`
makes a logon Task Scheduler entry with **highest privileges**. You approve one
UAC prompt creating it (run the exe as admin once if it refuses). After the next
logon the bridge starts elevated and its shell/UIA tools inherit that token.

### #WIN4 — click OK without screenshots (the #G8 fix, done right on Windows)
`POST /ui/elements` lists controls (name, type, rect, clickable). `POST /ui/click
{"name":"OK"}` invokes it through the accessibility pattern — no coordinates, no
dock/zoom/focus drift. `POST /win/tree` dumps a whole window's tree as JSON.
Falls back to `/shot` + `/gui/click` for games / custom-drawn UIs UIA can't see.

### #WIN5 — the recall store is memory, not learning
`agent_bridge_memory.db` (SQLite, next to the exe) logs every GUI/UIA action:
window, element, coords, found?, succeeded?, did the window change?. Query it
(`/mem/query`, `/mem/summary`) to recall where a control was and whether a click
worked last time. The bridge stores; the agent learns from it.

### #WIN6 — can't build the exe on a Linux box
PyInstaller is not a cross-compiler. The GitHub Actions workflow
(`build-windows-exe`) builds on `windows-latest`, bundles `cloudflared.exe`, and
uploads `agent_bridge.exe` as a run artifact. A Release is attached only when a
`v*` tag is pushed — nothing goes public until you tag.

### #WIN7 — the PowerShell session (fixed in v3.4, see #SH1)
`/shell/*` on Windows is a persistent PowerShell. Each command is sent
base64-encoded, parsed as one block and followed by a numbered sentinel line, so
multi-line scripts, syntax errors and non-ASCII text are all safe. Ctrl+C can't
travel through a pipe: `/shell/type "\x03"` restarts the session instead.
Anything long still belongs in `/jobs/start` (#T1).


## 13. 🧪 v3.4 — Windows field test (Dec 2026) — every finding and its fix

A live session on Windows 11 (elevated bridge, trycloudflare) found these.
Each line: what broke → why → what v3.4 does.

| tag | what broke | root cause | fix |
|---|---|---|---|
| **#CB1** 🔴 | `/clipboard` GET/POST killed the whole process (0xc0000005 in `_ctypes.pyd`) | no `argtypes`/`restype`: ctypes truncated 64-bit `GlobalLock` pointers to 32 bits | every user32/kernel32 call declared once (`_declare_prototypes`); bounded clipboard read; `GlobalFree` on failure; clipboard-busy retry |
| **#SH1** 🟠 | `/shell/*` 500 on every call | `powershell -Command -` never calls `prompt()`, so the marker never came; also `PopenSpawn` has no `isalive()` so every call would have started a NEW shell | numbered sentinel after each command, command sent base64 + parsed as one block; `alive()` uses `proc.poll()` |
| **#L1** 🟠 | 500s missing from `audit.log` and `agent_bridge.log` | audit line written only after a successful `call_next`; uvicorn logged to the console only | middleware catches route exceptions → JSON 500 with `request_id` + `/admin/errors` traceback; `log_config=None` sends uvicorn errors into the log file |
| **#LOG1** 🟠 | "no durable record of what ran" → corrected: durable, but never rotated, silent in `agent_bridge.log`, stored typed passwords, logged junk bodies of unauthenticated requests | the log is at `~/local-mcp-bridge/audit.log` while the README said `%APPDATA%`; entries were written after the fact, lacked IP, cut at 300 chars, multipart bodies broke lines | REQ line fsync'd before the route runs + RES line after; client IP (`cf-connecting-ip`) + via tunnel/local; GET query strings logged; rotation 10 MB × 6; typed/clipboard text + secret-named fields + the token redacted; one metadata line per request in `agent_bridge.log` and the launcher banner names audit.log; wrong-token bodies never stored; path in `/status`; README corrected |
| **#P1** 🟠 | 5× cloudflared after crashes, old URLs still live | a hard crash can't run `atexit` | cloudflared runs in a kill-on-close Job Object; startup kills recorded/orphaned tunnels |
| **#F2/#W3/#PA1** 🔴 | `/win/focus` said ok while Windows refused; keys went to Chrome | `SetForegroundWindow`'s BOOL ignored (foreground lock) | `force_foreground`: plain → AttachThreadInput → double-Alt nudge → SwitchToThisWindow, each **verified** with `GetForegroundWindow`; ok:false + real foreground otherwise. Minimized windows are restored, maximized ones stay maximized |
| **#U3** 🟠 | keys/typing had no target guarantee | input goes wherever focus is at that instant | `/gui/keys`, `/gui/type` and batch steps accept `"window"`/`"handle"` (focus + verify first, 409 and nothing sent if refused); replies carry `target_window` and warn if focus moved mid-send |
| **#U2** 🟡 | `/ui/*` ignored `title_contains`, acted on the foreground window; `ui_click` took the first of N matches | free-form dict bodies; `_window_root` fell back to the foreground window | Pydantic bodies with `extra="forbid"` (422 names the bad key + shows usage); `window`/`title`/`title_contains` all accepted; a missing window is an error; exact-name and clickable matches win, still-ambiguous → ok:false + candidates + `index` |
| **#X1** 🔵 | element wait failed with no hint why | same foreground fallback; one error for two cases | says `window_found` true/false and which window it searched |
| **#K1** 🔵 | `escape` rejected; `alt+left` did nothing | no aliases; arrows sent without `KEYEVENTF_EXTENDEDKEY` → read as **Numpad 4**, so Alt+Left was an Alt-code | aliases (escape, return, del, pgup…), browserback/forward/refresh keys, extended-key flag + scan codes |
| **#D1/#LS1** 🔵 | "shell = PowerShell" but `/run` was cmd.exe; quoting through cmd→PS was a minefield | docs wrong; only cmd path existed | docs fixed; `"shell": "powershell"` runs the script from a temp file via a fixed runner — no quoting layer, no 8191-char limit, real exit codes, CLIXML stderr decoded |
| **#RUN1** 🟡 | failed commands looked like success | exit code only inside the text | `exit_code`, `ok`, `stdout`, `stderr`, `timed_out` fields (HTTP 200 = the bridge ran it); audit RES line shows `exit=` |
| **#R1** 🟠 | `/read` returned 560 chars of a 7140-byte log | most likely a race: the game rewrote the log between checks (the header said 560 chars — the bridge read what was there). Either way the reply couldn't prove it | reply carries `total_bytes`, `total_chars`, `truncated`, `next_offset`; `offset`, `max_chars`, `tail` params; UTF-16/BOM files decode properly |
| **#D2/#SEC1** 🔴 | upload needed an undocumented `path`; wrote anywhere (incl. `C:\Windows`) as admin | no defaults, no roots | `path` optional (→ `~/Downloads/<name>`), folder paths allowed, writes limited to home + temp (`BRIDGE_WRITE_ROOTS` to change), `overwrite=true` required to replace, atomic write, audit logs the target |
| **#DL1** 🟡 | `POST /files/download` → 405 | GET-only | POST `{"path": ...}` works too |
| **#PYW1/#LAUNCH1** 🔴 | `/win/launch` → `window_ready:false`, app already dead, no reason | child output discarded; waited for **cmd.exe's** pid, which never owns a window | child stdout/stderr captured to a log; startup crash → ok:false + exit code + `output_tail`; any new window from a new process counts |
| **#SHOT1** 🟡 | no way to capture one window with `/shot` | — | `/shot {"window": "...", "focus": true}` crops to the window's visible frame (DWM bounds) |
| **#S3** 🔵 | `"session": "?"`, URL changed silently, audit log 90 % dashboard polls | placeholder; no history; polls audited | real session name; `tunnel_history.json` → `previous_tunnel_url`/`tunnel_changed` in `/status` + dashboard banner; dashboard polls not audited (unless they fail) |
| **#T1** 🟠 | quick tunnel 530/502 for ~25 s | Cloudflare-side blip, bridge untouched | can't be fixed in the bridge: `agent/bridge.sh` GETs retry with backoff; POSTs are not auto-retried (they may already have run — check `/admin/audit`) |

### Round 4 (deep probe)

| tag | what broke | root cause | fix |
|---|---|---|---|
| **#HT1** 🔴 | uploading a `hot_tools.json` = Python that runs silently at the next start | `_reload_hot_tools()` exec'd every entry, no check of who wrote the file, no log line | entries carry an HMAC (key `hot_tools.key`, written only via `/tools/add`); unsigned/tampered entries are **not run** and logged `BOOT REJECTED`; every load/add/remove is in the audit log with the code's sha256; `/files/upload` can't write into `~/local-mcp-bridge`, `%APPDATA%\agent-bridge` or Startup folders; `BRIDGE_HOT_TOOLS=0` turns it off. Honest limit: a token holder can still do anything via `/run` — the token is the boundary |
| **#TMO1** 🟠 | `/run` "timed out after 60 s" but replied after 90 s, `ping.exe` left running | `subprocess.run(timeout)` kills only `cmd.exe`; the grandchild keeps the pipe open and `communicate()` waits for it | own process group; at the deadline the whole tree is killed (psutil + `taskkill /T /F`); output read by capped background readers; reply returns at the deadline with `killed_pids`; a background child holding the pipe no longer blocks a finished command; `/jobs/{id}/kill` kills the tree too |
| **#X2** 🟠 | 20 MB POST with a wrong token took 18–40 s (+ RAM) and was then rejected | middleware buffered the whole body before checking the token | token checked **before** the body is read — the body is never read or stored (measured: 1 ms of server work for a 20 MB junk POST; the 401 itself now waits the #AUTH2 delay, which costs the server nothing); JSON bodies capped at 64 MB (413), uploads streamed (4 GB cap); 422 errors no longer echo a huge input back |
| **#FL1** 🟠 | RSS floor went 66 → 209 MB after big requests | bodies kept alive by uncollected exception cycles + allocator not returning pages; 422 echoed the 20 MB body | no unauth buffering; GC + heap trim after any request > 4 MB; measured on Linux: 10×20 MB unauth = +0 MB, 3×20 MB authed 229 → 109 MB and back to ~50 MB; `/admin/memory` (+`BRIDGE_TRACEMALLOC=1`) to check on Windows |
| **#AUTH1** 🟡 | 40 wrong tokens → 40×401, nothing else; OpenAPI said the header is optional | no throttling; header declared as an optional parameter | wrong tokens slowed per source (see #AUTH2 — the first fix, a per-IP lockout, was itself a bug); `/status` → `security`; dashboard red banner; token declared as a required API-key scheme; `/openapi.json` needs the token |
| **#AUTH2** 🔴 | (introduced by the first #AUTH1 fix) after 10 wrong guesses the **correct** token got 429 for ~60 s from that address — anyone sharing the owner's address could lock the owner out, no token needed | lockout keyed on the source address and applied to every request from it. (The address was the client's own — `136.87.131.213` is not in Cloudflare's published ranges — but tester and agent shared it, as an agent sandbox, NAT or phone network can) | no lockout at all: a correct token is **never** delayed or refused; a wrong one gets 401 after 0.25 → 0.5 → 1 → 2 s (per source, 10-min window; at most 256 delayed answers at once so junk can't hold the server). DENY lines: first 10 per source per window, max 20/min overall, rest in one `DENY-SUMMARY` line per minute. Live test: owner got 200 in 4–27 ms right after 12 wrong guesses and during 100 parallel junk requests from the same address |
| **#G1** 🟡 | `Get-Process cloud* \| Stop-Process` and `$n="cloud"+"flared"` passed the guard | substring match on the command text only | refuses (unless `force`) any kill/stop verb with an unreadable target (wildcard, `$var`, concatenation, `-f`, `iex`, base64, Get-Process/CIM pipelines, `/FI`) or with the **live PID** of the bridge, its launcher or any cloudflared; `/safe-kill` refuses wildcards and names that resolve to a protected PID. Documented as a tripwire, not a boundary |

**Still true / not fixable here:** a quick tunnel's URL changes on every restart
(use a named tunnel for a stable one); Windows can still refuse focus in rare
cases (now reported honestly); `uiautomation` can't see apps with no
accessibility tree (games) — use `/shot` + `/gui/click2`.

### Round 9 — the GUI handlers that said `ok:true` without checking

Found by running the same three GUI scenarios five times. Every failure in runs
1–4 traced back to one habit: **a handler fires the input and returns success
without observing the result.** The API was not lying about errors, it was
reporting the *attempt* as the *outcome*.

| tag | what broke | root cause | fix |
|---|---|---|---|
| **#GUI2a** 🔴 | Save As: field verified as holding `calc_v4.txt` in **both** matching controls, `Save` clicked `ok:true`, file never created, still saved as `4053.txt` | `ui_set_text` called `SetValue` and returned `ok:true` from the call returning — never read the value back. Win11 Save As exposes **two** controls named `File name:` (ComboBox `FileNameControlHost` + Edit `1001`); SetValue on one is invisible to the app | write, then **read the value back** (8 × 50 ms, apps commit asynchronously); `ok:true` only when the control really holds the text. On mismatch: `ok:false` + `readback`/`wanted` + hint that the field has a twin |
| **#GUI2b** 🔴 | `POST /ui/click {"name":"Save"}` → `ok:true` while a hidden `Confirm Save As` ("4053.txt already exists…") sat stacked beneath the dialog and swallowed every click | `Invoke()` returns when the message is posted, not when the dialog closes | remember the top window handle/title before acting; after, report `dialog_closed:true` when the window is gone, else `title_changed` or an explicit note that the window is still open and a secondary dialog may be underneath |
| **#GUI2c** 🔴 | `POST /win/manage {"action":"close"}` → `ok:true` twice on a dirty Notepad that stayed open (answer: a save prompt) | `PostMessage(WM_CLOSE)` is a *request*; nothing checked afterwards | poll `IsWindow` for up to ~3 s; `ok:true`+`closed:true` only when it's really gone, else `ok:false` + the still-open title + "it is probably asking to save" |
| **#GUI1** 🟠 | `/gui/type "Verified reopen"` landed as `Verified ` — six characters lost, `typed:14` reported anyway | all UTF-16 units fired in one unbroken burst of `SendInput` calls; receivers drop characters under that rate, and a failed send raised halfway through | each code unit on its own `SendInput` with a 4 ms settle gap, a dropped unit retried up to 3×, and an honest `typed`/`wanted`/`complete`. `/gui/type` returns `ok:false` when `complete` is false |
| **#GUI3** 🟡 | `POST /win/tree` showed a Notepad document as 80 characters when the buffer held 132 — looked like corruption | `ui_elements` sliced every control value to 80 chars | full value + `value_len`; no silent truncation |

**The lesson worth keeping:** "the API returned ok" is not evidence a GUI action
worked. Only three things are: the control reads back the value you wrote, the
window/dialog is actually gone, or the file exists on disk. Everything in this
round moves the bridge from reporting attempts to reporting outcomes.

Still true / not fixable here: `/win/tree` can return a cached tree for a
window mid-transition (Explorer after a rename), so a *read* can still be stale
even though writes are now verified — confirm against the filesystem before
trusting a tree after a rename/move.
