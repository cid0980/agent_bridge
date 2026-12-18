"""
bridge_v3.py — local-system-bridge v3.2 · "god mode"
====================================================
Everything from v2 (persistent interactive shell, background jobs,
binary file transfer, screenshot, cron) PLUS:

  🔎 audit log     → every request logged to ~/local-mcp-bridge/audit.log (/admin/audit)
  🐚 multi-shell   → named independent shells: POST /shell/new {"session": "build"}
  🖱 GUI control   → 🔥 v3.1: Wayland-aware /screenshot & /shot (portal, black-screen-proof),
                     click via ydotool (/gui/click), SLOW reliable clicks (/gui/click2,
                     /gui/safeclick — defeats GNOME dock interception), key combos
                     (/gui/keys) and raw evdev codes (/gui/rawkeys), text typing (/gui/type),
                     /gui/open any app — see ISSUES.md for why these exist.
                     BONUS: tools_linux/ff_tabs.py = Firefox Marionette driver (DOM clicks
                     by button TEXT — the reliable escape hatch when pixels lose).

  ⚡ v3.2 SPEED  → /gui/batch (N GUI actions + verification shot in ONE request),
                     cropped/JPEG/downscaled screenshots (region=…), in-process
                     Marionette endpoints (/ff/tabs /ff/click /ff/close /ff/js /ff/state),
                     /status one-call dashboard, and a blast-radius guard that REFUSES
                     to kill the bridge or tunnel (/safe-kill for app cleanup).

  📦 self-install  → POST /install {"package": "htop", "manager": "apt|pip|snap"} runs as a job
  🧠 hot-load      → POST /tools/add {"name": "...", "code": "def run(p): ..."} adds a LIVE
                     endpoint with NO restart — the agent extends the bridge itself.
                     Saved to hot_tools.json so they survive restarts too.

Setup:  pip install fastapi uvicorn pexpect mss   (Linux GUI extras: ydotool + python3-gi)
Run:    python bridge_v3.py          (or BRIDGE_TOKEN=xxx python bridge_v3.py)
Tunnel: cloudflared tunnel --url http://127.0.0.1:8765     (named tunnel preferred!)
"""

from __future__ import annotations

import asyncio
import collections
import gc
import hashlib
import hmac
import io
import itertools
import json
import logging
import os
import platform
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import uuid
from pathlib import Path

import uvicorn
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Security, UploadFile
from fastapi.security import APIKeyHeader
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import AliasChoices, BaseModel, ConfigDict, Field

import server  # v1 tools — reused as plain functions


def _unwrap(tool):
    return getattr(tool, "fn", tool)


read_file_content = _unwrap(server.read_file_content)
list_directory = _unwrap(server.list_directory)
get_system_info = _unwrap(server.get_system_info)
run_command = _unwrap(server.run_command)

TOKEN = os.environ.get("BRIDGE_TOKEN") or secrets.token_urlsafe(24)
HOST, PORT = "127.0.0.1", 8765
STATE_DIR = Path.home() / "local-mcp-bridge"
STATE_DIR.mkdir(exist_ok=True)
AUDIT_LOG = STATE_DIR / "audit.log"
ERRORS_LOG = STATE_DIR / "errors.log"
HOT_TOOLS_FILE = STATE_DIR / "hot_tools.json"

if os.environ.get("BRIDGE_TRACEMALLOC") == "1":     # memory debugging (#FL1)
    import tracemalloc
    tracemalloc.start(8)

# Errors/tracebacks go to this logger. Under the Windows exe the launcher's
# root handler writes it into agent_bridge.log (#L1); standalone it goes to
# the console and errors.log.
log = logging.getLogger("agent-bridge.server")

app = FastAPI(title="local-system-bridge v3", docs_url=None, redoc_url=None)


# Declared as an API-key security scheme so /openapi.json says the header is
# REQUIRED (it used to list it as an optional parameter — #AUTH1).
_TOKEN_HEADER = APIKeyHeader(name="x-bridge-token", auto_error=False,
                             description="the bridge token (required on every call)")


async def auth(x_bridge_token: str | None = Security(_TOKEN_HEADER)):
    if not secrets.compare_digest(x_bridge_token or "", TOKEN):
        raise HTTPException(status_code=401, detail="invalid token")


# ======================================================================
# 🔎 AUDIT LOG — durable, on disk: ~/local-mcp-bridge/audit.log (+ .1 … .4)
#
#  * State-changing requests (POST/PUT/PATCH/DELETE) get a REQ line that is
#    flushed + fsync'd BEFORE the route runs, then a RES line with status and
#    duration. A command that hangs or crashes the bridge still leaves its REQ
#    line behind (#LOG1) — the old log only wrote after a successful response.
#  * 5xx and unhandled exceptions ARE logged (#L1): status, error text, and a
#    request id that points to the full traceback in errors.log / /admin/errors.
#  * Who: client IP (Cloudflare's cf-connecting-ip through the tunnel) + via.
#  * Bodies up to 2000 chars, one physical line each (\r \n escaped — raw
#    multipart bodies used to split entries across lines); uploads are logged as
#    field=value + <file name, size>, never the file bytes.
#  * GET query strings are logged (/files/download?path=… was invisible).
#  * The dashboard's 2-second polls (header X-Bridge-Client: dashboard) are not
#    logged unless they fail, so a tail of the log stays useful (#S3).
# ======================================================================
_AUDIT_LOCK = threading.Lock()
def _env_int(name: str, default: int) -> int:
    try:
        return max(1, int(os.environ.get(name, "") or default))
    except ValueError:
        return default


# audit.log rotates at 10 MB and keeps 5 old files → at most ~60 MB on disk.
_AUDIT_MAX_BYTES = _env_int("BRIDGE_AUDIT_MAX_MB", 10) * 2 ** 20
_AUDIT_KEEP = _env_int("BRIDGE_AUDIT_KEEP", 5)
_BODY_LOG_CHARS = 2000
# Request size limits (#X2): JSON bodies are read into memory, uploads stream.
_MAX_JSON_BYTES = _env_int("BRIDGE_MAX_BODY_MB", 64) * 2 ** 20
_MAX_UPLOAD_BYTES = _env_int("BRIDGE_MAX_UPLOAD_MB", 4096) * 2 ** 20
# Paths that work without the token. Everything else is refused BEFORE the
# request body is read (#X2) — /openapi.json included.
_PUBLIC_PATHS = {"/", "/ui", "/health", "/favicon.ico"}
# agent_bridge.log (the file the launcher banner names) gets one metadata line
# per request too — no bodies there (#LOG1).
alog = logging.getLogger("agent-bridge.audit")
RECENT_ERRORS: collections.deque = collections.deque(maxlen=50)


def _ts(t: float | None = None) -> str:
    t = time.time() if t is None else t
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t)) + f".{int(t % 1 * 1000):03d}"


def _one_line(text: str) -> str:
    return text.replace("\r", "\\r").replace("\n", "\\n").replace("\t", "\\t")


def _rotate(path: Path, max_bytes: int, keep: int) -> None:
    try:
        if not path.exists() or path.stat().st_size < max_bytes:
            return
        oldest = path.with_name(f"{path.name}.{keep}")
        oldest.unlink(missing_ok=True)
        for i in range(keep - 1, 0, -1):
            src = path.with_name(f"{path.name}.{i}")
            if src.exists():
                src.replace(path.with_name(f"{path.name}.{i + 1}"))
        path.replace(path.with_name(f"{path.name}.1"))
    except Exception:
        pass


def _audit_write(line: str, sync: bool = False) -> None:
    if TOKEN in line:                       # never store the token itself
        line = line.replace(TOKEN, "<bridge-token>")
    with _AUDIT_LOCK:
        try:
            _rotate(AUDIT_LOG, _AUDIT_MAX_BYTES, _AUDIT_KEEP)
            with AUDIT_LOG.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
                if sync:
                    f.flush()
                    os.fsync(f.fileno())
        except Exception:
            pass


_MP_FIELD = re.compile(rb'Content-Disposition: form-data; name="([^"]*)"'
                       rb'(?:; filename="([^"]*)")?\r\n(?:[^\r\n]+\r\n)*\r\n')


# Data-at-rest (#LOG1): typed text and clipboard text are often passwords, so
# they are stored as "<redacted N chars>"; fields whose NAME looks secret are
# redacted on every route. Commands (/run, /shell/run, /jobs/start) are kept
# in full — that is the record of what ran. BRIDGE_AUDIT_FULL=1 disables this.
_REDACT_TEXT_ROUTES = {"/gui/type", "/clipboard", "/shell/type", "/gui/batch",
                       "/ui/settext", "/ff/type"}
_SECRET_KEY = re.compile(r"(?i)pass(word|wd|phrase)?$|secret|token|api[_-]?key|"
                         r"authori[sz]ation|cookie|credential|private[_-]?key")


def _redact(obj, text_too: bool):
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if isinstance(v, (str, int, float)) and not isinstance(v, bool) and (
                    _SECRET_KEY.search(str(k)) or (text_too and k in ("text", "value"))):
                out[k] = f"<redacted {len(str(v))} chars>"
            else:
                out[k] = _redact(v, text_too)
        return out
    if isinstance(obj, list):
        return [_redact(x, text_too) for x in obj]
    return obj


def _body_summary(body: bytes, ctype: str, path: str = "") -> str:
    if not body:
        return ""
    if "json" in ctype and os.environ.get("BRIDGE_AUDIT_FULL") != "1":
        try:
            body = json.dumps(_redact(json.loads(body), path in _REDACT_TEXT_ROUTES),
                              ensure_ascii=False).encode()
        except Exception:
            pass
    if "multipart/form-data" in ctype:
        parts = []
        for m in _MP_FIELD.finditer(body):
            end = body.find(b"\r\n--", m.end())
            val = body[m.end(): end if end >= 0 else len(body)]
            name = m.group(1).decode("utf-8", "replace")
            if m.group(2) is not None:
                parts.append(f'{name}=<file "{m.group(2).decode("utf-8", "replace")}" {len(val)} bytes>')
            else:
                parts.append(f"{name}={val[:300].decode('utf-8', 'replace')}")
        return "multipart{" + ", ".join(parts) + "}"
    text = body.decode("utf-8", "replace")
    if len(text) > _BODY_LOG_CHARS:
        text = text[:_BODY_LOG_CHARS] + f"...(+{len(text) - _BODY_LOG_CHARS} chars)"
    return text


def _client(request: Request) -> tuple[str, str]:
    h = request.headers
    ip = (h.get("cf-connecting-ip") or h.get("x-forwarded-for", "").split(",")[0].strip()
          or (request.client.host if request.client else "?"))
    return ip, ("tunnel" if h.get("cf-ray") else "local")


def _where(exc: BaseException) -> str:
    try:
        fr = traceback.extract_tb(exc.__traceback__)[-1]
        return f"{os.path.basename(fr.filename)}:{fr.lineno} in {fr.name}"
    except Exception:
        return "?"


def _record_error(rid: str, method: str, target: str, exc: BaseException) -> None:
    tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    entry = {"ts": _ts(), "request_id": rid, "method": method, "path": target,
             "error": f"{type(exc).__name__}: {exc}", "where": _where(exc), "traceback": tb}
    RECENT_ERRORS.append(entry)
    log.error("[%s] %s %s failed: %s\n%s", rid, method, target, entry["error"], tb)
    try:
        _rotate(ERRORS_LOG, 5 * 2 ** 20, 2)
        with ERRORS_LOG.open("a", encoding="utf-8") as f:
            f.write(f"===== {entry['ts']} [{rid}] {method} {target}\n{tb}\n")
    except Exception:
        pass


# ---------- 🔐 wrong-token slowdown (#AUTH1, reworked for #AUTH2) ----------
# A wrong token is answered with 401 after a short delay that grows with that
# source's recent failures: 250 ms, 500 ms, 1 s, then 2 s each. A CORRECT
# token is NEVER delayed or refused — v3.4.0 locked the whole address out,
# and since many people can share one address (an agent sandbox's egress,
# NAT, a phone network) anyone could lock the real owner out with 10 junk
# requests (#AUTH2). The token is 192 random bits, so guessing it is hopeless
# anyway; the delay only makes junk traffic cheap for us and slow for them.
#
# Logging: each source's first 10 wrong tokens per 10 minutes get a DENY line,
# and at most 20 DENY lines per minute overall; the rest are counted and
# written as one summary line per minute — so junk can't flood real entries
# out of the rotating audit log.
_AUTH_LOCK = threading.Lock()
_AUTH_FAILS: dict[str, dict] = {}
_AUTH_WINDOW = 600.0          # failures counted over the last 10 minutes
_TARPIT_BASE = 0.25           # first wrong token waits 250 ms ...
_TARPIT_MAX = 2.0             # ... doubling up to 2 s
_TARPIT_SLOTS = 256           # at most this many delayed answers at once
_TARPIT_ACTIVE = {"n": 0}
_DENY_LOG_PER_SOURCE = 10
_DENY_LOG_PER_MIN = 20
_DENY_BUDGET = {"minute": 0, "used": 0, "suppressed": collections.Counter()}
_AUTH_STATS = {"failed": 0, "delayed_s": 0.0, "log_suppressed": 0}


def _auth_failed(ip: str) -> tuple[float, bool, str | None]:
    """Count one wrong token from `ip`.
    -> (delay seconds, write a DENY line?, summary line to write first or None)"""
    now = time.time()
    with _AUTH_LOCK:
        _AUTH_STATS["failed"] += 1
        if len(_AUTH_FAILS) > 5000:          # forget stale sources
            for k in [k for k, v in _AUTH_FAILS.items() if now - v["last"] > 3600]:
                _AUTH_FAILS.pop(k, None)
        st = _AUTH_FAILS.setdefault(ip, {"times": collections.deque(maxlen=64),
                                         "last": now, "total": 0})
        st["last"] = now
        st["total"] += 1
        while st["times"] and now - st["times"][0] > _AUTH_WINDOW:
            st["times"].popleft()
        st["times"].append(now)
        recent = len(st["times"])
        delay = min(_TARPIT_BASE * 2 ** (recent - 1), _TARPIT_MAX)
        if _TARPIT_ACTIVE["n"] >= _TARPIT_SLOTS:   # don't let delays pile up
            delay = 0.0
        # --- how much of this to log ---
        summary = None
        minute = int(now // 60)
        b = _DENY_BUDGET
        if minute != b["minute"]:
            if b["suppressed"]:
                parts = ", ".join(f"{k} x{n}" for k, n in b["suppressed"].most_common(10))
                summary = (f"DENY-SUMMARY {sum(b['suppressed'].values())} more wrong-token "
                           f"requests in the previous minute(s), not logged one by one: {parts}")
            b.update(minute=minute, used=0, suppressed=collections.Counter())
        log_it = recent <= _DENY_LOG_PER_SOURCE and b["used"] < _DENY_LOG_PER_MIN
        if log_it:
            b["used"] += 1
        else:
            b["suppressed"][ip] += 1
            _AUTH_STATS["log_suppressed"] += 1
        _AUTH_STATS["delayed_s"] = round(_AUTH_STATS["delayed_s"] + delay, 2)
    return delay, log_it, summary


def _auth_summary() -> dict:
    now = time.time()
    with _AUTH_LOCK:
        recent = {k: sum(1 for t in v["times"] if now - t < _AUTH_WINDOW)
                  for k, v in _AUTH_FAILS.items()}
        return {**_AUTH_STATS,
                "failed_last_hour": sum(v["total"] for v in _AUTH_FAILS.values()
                                        if now - v["last"] < 3600),
                "ips_last_hour": sorted(k for k, v in _AUTH_FAILS.items()
                                        if now - v["last"] < 3600)[:20],
                # sources whose next wrong token would wait the full 2 s
                "slowed": sorted(k for k, n in recent.items()
                                 if _TARPIT_BASE * 2 ** n >= _TARPIT_MAX)[:20],
                "policy": "wrong token: 401 after 0.25-2 s; correct token: never delayed"}


def _release_memory() -> None:
    """After a big request: free the cyclic garbage that still holds the body
    (exception tracebacks keep it alive until the next GC pass) and hand the
    freed pages back to the OS, so RSS returns to its baseline (#FL1)."""
    gc.collect()
    try:
        import ctypes
        if _IS_WIN:
            ctypes.cdll.ucrtbase._heapmin()
        elif sys.platform.startswith("linux"):
            ctypes.CDLL("libc.so.6").malloc_trim(0)
    except Exception:
        pass


_BIG_REQUEST = 4 * 2 ** 20


async def _read_capped(request: Request, cap: int) -> bytes | None:
    """Read the body, giving up (None) past `cap` bytes."""
    chunks, n = [], 0
    async for chunk in request.stream():
        n += len(chunk)
        if n > cap:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


@app.middleware("http")
async def _audit(request: Request, call_next):
    t0 = time.time()
    rid = secrets.token_hex(3)
    method = request.method
    mutating = method in ("POST", "PUT", "PATCH", "DELETE")
    path = request.url.path
    target = path + (f"?{request.url.query}" if request.url.query else "")
    ip, via = _client(request)
    ctype = request.headers.get("content-type", "")
    clen = request.headers.get("content-length")
    public = path in _PUBLIC_PATHS

    # ---- 1. token check BEFORE touching the body (#X2). A correct token is
    #         never delayed or refused; a wrong one waits 0.25-2 s (#AUTH2). ----
    if not public:
        token_ok = secrets.compare_digest(request.headers.get("x-bridge-token", ""), TOKEN)
        if not token_ok:
            delay, log_it, summary = _auth_failed(ip)
            if summary:
                _audit_write(f"{_ts()} [{rid}] {summary}")
                alog.warning(summary)
            if log_it:
                _audit_write(f"{_ts(t0)} [{rid}] DENY {method} {target} from={ip} via={via} "
                             f"auth=NO body={clen or 0}B(not read) delay={int(delay * 1000)}ms")
                alog.warning("DENY %s %s from=%s (wrong or missing token)", method, path, ip)
            if delay:
                _TARPIT_ACTIVE["n"] += 1
                try:
                    await asyncio.sleep(delay)
                finally:
                    _TARPIT_ACTIVE["n"] -= 1
            return JSONResponse(status_code=401, content={"detail": "invalid token"},
                                headers={"X-Request-Id": rid})
    token_ok = not public or secrets.compare_digest(request.headers.get("x-bridge-token", ""),
                                                    TOKEN)

    # Never log chat bodies or make them desktop activity events.
    control = path.startswith('/chat/') or path.startswith('/companion/') or path=='/agent/status'
    safe_read = method=='GET' and path in ('/', '/ui', '/health','/status','/agent/status','/activity',
        '/setup/overlay','/companion/settings','/activity/feed','/favicon.ico')
    def notice(response):
        if token_ok:
            a=COMPANION.attention()
            response.headers['X-Chat-Unread']=str(a['unread_count'])
            response.headers['X-Automation-State']=a['state']
            response.headers['Cache-Control']='no-store'
        return response
    def blocked():
        a=COMPANION.attention()
        return notice(JSONResponse(dict(ok=False,error='USER_'+a['state'].upper(),attention=a),status_code=409))
    if COMPANION.held and not (safe_read or path.startswith('/chat/') or path in ('/companion/chat','/companion/quit')):
        return blocked()
    epoch=COMPANION.epoch
    # ---- 2. read JSON bodies (capped); stream multipart straight to the route ----
    body = b""
    multipart = "multipart/form-data" in ctype
    if mutating:
        cap = _MAX_UPLOAD_BYTES if multipart else _MAX_JSON_BYTES
        try:
            too_big = clen is not None and int(clen) > cap
        except ValueError:
            too_big = False
        if not too_big and not multipart:
            got = await _read_capped(request, cap)
            too_big = got is None
            body = got or b""
            request._body = body       # Starlette replays a cached body to the route

            async def receive():       # re-inject so the route can read it again
                return {"type": "http.request", "body": body, "more_body": False}
            request._receive = receive
        if too_big:
            _audit_write(f"{_ts(t0)} [{rid}] REQ {method} {target} from={ip} via={via} auth=ok "
                         f"body={clen or '?'}B -> 413 (limit {cap // 2 ** 20} MB)", sync=True)
            return JSONResponse(status_code=413, headers={"X-Request-Id": rid}, content={
                "detail": f"request body over the {cap // 2 ** 20} MB limit",
                "hint": "BRIDGE_MAX_UPLOAD_MB / BRIDGE_MAX_BODY_MB on the PC raise it"})

    if control:
        if multipart or len(body)>32768 or (path.startswith('/chat/') and request.headers.get('origin')):
            return notice(JSONResponse({'ok':False,'error':'Invalid chat or control request'},status_code=400))
        try:
            data = json.loads(body or b'{}')
            if not isinstance(data,dict): raise ValueError()
            out = {'ok':True}
            c = COMPANION
            action = (method,path)
            if action == ('GET','/chat/status'): pass
            elif action in (('GET','/chat/unread'), ('GET','/chat/history')):
                out['messages']=c.retrieve(history=path.endswith('history'))
            elif action == ('POST','/chat/ack'): c.ack(data['ids'])
            elif action == ('POST','/chat/reply'): out['id']=c.add(data['text'],agent=True)
            elif action == ('GET','/agent/status'): out['activity']=c.activity()
            elif action == ('POST','/agent/status'):
                out['activity']=c.activity(data['state'],data.get('ttl_ms',90000)/1000)
            elif action == ('GET','/companion/settings'): out.update(c.settings())
            elif action == ('POST','/companion/settings') and not c.held: out.update(c.settings(data))
            elif action == ('POST','/companion/quit'):
                # The local owner must confirm in the native window. Never terminate by HTTP.
                if request.url.hostname not in ('127.0.0.1','localhost','::1') or request.headers.get('cf-connecting-ip'):
                    return notice(JSONResponse({'ok':False,'error':'Quit on the desktop'},status_code=403))
                c.quit_requested=True
            elif action == ('POST','/companion/chat'):
                c.open_chat=True
            elif action == ('POST','/companion/preview') and not c.held:
                with c.lock:
                    index=data['cue']
                    if index=='stop': c.cancel_preview()
                    elif index=='all' or (type(index)==int and 1<=index<=13):
                        c.preview=list(range(1,14)) if index=='all' else [index]
                        c.preview_total=len(c.preview); c.preview_index=0
                        if not _PRO_BUILD:
                            _OVERLAY_OFF_FLAG.unlink(missing_ok=True)
                    else: raise ValueError()
            else: return notice(JSONResponse({'ok':False,'error':'Unknown operation'},status_code=404))
            out['attention']=c.attention()
            return notice(JSONResponse(out))
        except (ValueError,KeyError,TypeError,OverflowError):
            return notice(JSONResponse({'ok':False,'error':'Invalid request or inbox full'},status_code=400))
    if not safe_read and (COMPANION.held or COMPANION.epoch!=epoch): return blocked()
    quiet = (method == "GET" and request.headers.get("x-bridge-client") == "dashboard")
    who = f"from={ip} via={via} auth={'ok' if token_ok else 'NO'}"
    summary = (f"multipart {clen or '?'}B (upload; target logged by the route)" if multipart
               else _body_summary(body, ctype, path))

    ev = _activity_start(method, path, request.query_params, body, ctype) \
        if (token_ok and not quiet) else None
    if mutating:
        _audit_write(f"{_ts(t0)} [{rid}] REQ {method} {target} {who} "
                     f"{_one_line(summary)}".rstrip(), sync=True)
    err = ""
    try:
        response = await call_next(request)
        status = response.status_code
    except Exception as exc:  # noqa: BLE001 — a route crashed: log it, answer with JSON
        status = 500
        err = f"{type(exc).__name__}: {exc}"
        _record_error(rid, method, target, exc)
        response = JSONResponse(status_code=500, content={
            "detail": err, "error": type(exc).__name__, "where": _where(exc),
            "request_id": rid,
            "hint": "full traceback: GET /admin/errors (also in errors.log / agent_bridge.log)"})
    if status >= 400 and not err:
        try:      # keep the error text for the log line (bodies of 4xx/5xx are small)
            raw = b"".join([c async for c in response.body_iterator])
            err = raw[:400].decode("utf-8", "replace")
            response = Response(content=raw, status_code=status, headers=dict(response.headers))
        except Exception:
            pass
    ms = int((time.time() - t0) * 1000)
    if not (quiet and status < 400):
        if mutating:
            line = f"{_ts()} [{rid}] RES {status} {ms}ms {method} {path}"
        else:
            line = f"{_ts(t0)} [{rid}] {method} {target} -> {status} {ms}ms {who}"
        if err:
            line += " err=" + _one_line(err)
        _audit_write(line)
        alog.info("%s %s -> %s %dms from=%s%s", method, path, status, ms, ip,
                  (" err=" + _one_line(err)[:200]) if err else "")
    if ev is not None:
        _activity_end(ev, status)
    response.headers["X-Request-Id"] = rid
    try:
        big_req = len(body) > _BIG_REQUEST or int(clen or 0) > 4 * _BIG_REQUEST
    except ValueError:
        big_req = False
    if big_req:
        body = b""
        request._body = b""
        await asyncio.to_thread(_release_memory)
    if token_ok and response.headers.get('content-type','').startswith('application/json') and not response.headers.get('content-disposition') and int(response.headers.get('content-length','0')) in range(1,2097153):
        raw=b''.join([chunk async for chunk in response.body_iterator]) if hasattr(response,'body_iterator') else response.body
        try:
            data=json.loads(raw)
            if isinstance(data,dict):
                data['attention']=COMPANION.attention()
                raw=json.dumps(data,ensure_ascii=False,separators=(',',':')).encode()
        except (ValueError,UnicodeError): pass
        headers=dict(response.headers); headers.pop('content-length',None)
        response=Response(raw,status_code=status,headers=headers)
    return notice(response)


@app.exception_handler(RequestValidationError)
async def _validation_error(request: Request, exc: RequestValidationError):
    """422 that says WHICH field is wrong and shows the endpoint's usage (#U2)."""
    raw_errs = []
    for e in exc.errors():
        e = dict(e)
        inp = e.get("input")
        if isinstance(inp, (str, bytes, list, dict)) and len(inp) > 300:
            # never echo a huge request back (a 20 MB body came back as a
            # 20 MB error and tripled the bridge's memory — #FL1)
            e["input"] = f"<{type(inp).__name__} of {len(inp)} items/chars — not echoed>"
        raw_errs.append(e)
    errs = jsonable_encoder(raw_errs)
    problems = []
    for e in errs:
        loc = ".".join(str(x) for x in (e.get("loc") or [])[1:]) or "body"
        problems.append(f"{loc}: {e.get('msg')}")
    route = request.scope.get("route")
    usage = (getattr(getattr(route, "endpoint", None), "__doc__", "") or "").strip()
    return JSONResponse(status_code=422, content={"detail": errs, "problems": problems,
                                                  "usage": usage})


@app.get("/admin/audit", dependencies=[Depends(auth)])
def admin_audit(lines: int = 50, grep: str | None = None):
    """Tail of the on-disk audit log. ?lines=200  ?grep=/run  (file keeps
    everything; rotates at 20 MB into audit.log.1 … .4)."""
    lines = max(1, min(int(lines), 5000))
    if not AUDIT_LOG.exists():
        return {"file": str(AUDIT_LOG), "lines": []}
    size = AUDIT_LOG.stat().st_size
    with AUDIT_LOG.open("rb") as f:
        if not grep:
            f.seek(max(0, size - lines * 700))
        data = f.read().decode("utf-8", "replace")
    rows = [r for r in data.split("\n") if r]          # \n only — \r is not a line break here
    if grep:
        rows = [r for r in rows if grep.lower() in r.lower()]
    return {"file": str(AUDIT_LOG), "bytes": size, "lines": rows[-lines:]}


@app.get("/admin/memory", dependencies=[Depends(auth)])
def admin_memory(collect: bool = False, top: int = 15):
    """Memory use of the bridge process (#FL1). collect=true runs the garbage
    collector first and shows before/after. Start the bridge with
    BRIDGE_TRACEMALLOC=1 to also get the top allocation sites."""
    def rss():
        try:
            import psutil
            mi = psutil.Process(os.getpid()).memory_info()
            return round(mi.rss / 2 ** 20, 1), round(getattr(mi, "peak_wset", 0) / 2 ** 20, 1) or None
        except Exception:
            return None, None
    before, peak = rss()
    out: dict = {"rss_mb": before, "peak_mb": peak, "threads": threading.active_count(),
                 "gc_counts": gc.get_count(), "shell_sessions": len(_SHELLS),
                 "jobs": len(JOBS), "activity_events": len(ACTIVITY)}
    if collect:
        out["gc_freed_objects"] = gc.collect()
        _release_memory()              # + give freed C-heap pages back to the OS
        out["rss_mb_after_collect"] = rss()[0]
    import tracemalloc
    if tracemalloc.is_tracing():
        snap = tracemalloc.take_snapshot()
        out["tracemalloc_top"] = [f"{st.size / 2 ** 20:.2f} MB  {st.count} blocks  {st.traceback}"
                                  for st in snap.statistics("lineno")[:max(1, min(top, 50))]]
        out["tracemalloc_total_mb"] = round(tracemalloc.get_traced_memory()[0] / 2 ** 20, 1)
    else:
        out["tracemalloc"] = "off — start the bridge with BRIDGE_TRACEMALLOC=1 to see allocation sites"
    return out


@app.get("/admin/errors", dependencies=[Depends(auth)])
def admin_errors(limit: int = 10):
    """Full tracebacks of the most recent server-side errors (every 500 carries
    a request_id that matches one of these)."""
    items = list(RECENT_ERRORS)[-max(1, min(limit, 50)):]
    out = {"file": str(ERRORS_LOG), "errors": items}
    if not items and ERRORS_LOG.exists():
        out["file_tail"] = ERRORS_LOG.read_text(encoding="utf-8", errors="replace")[-8000:]
    return out


# ======================================================================
# 🐚 PERSISTENT SHELLS — named sessions, each a living interactive shell
# ======================================================================
_SHELL_MARKER = "==BRIDGE-PROMPT-a91kx7=="
_ANSI = re.compile(r"\x1b\[[0-9;?]*[a-zA-Z]")
_IS_WIN = os.name == "nt"

# Windows OS-specific implementations (input, screenshot, kill, cron, install).
# On Linux this stays None and the existing ydotool/portal/pkill paths run.
winmod = None
if _IS_WIN:
    try:
        import platform_win as winmod
    except Exception as _winexc:  # pragma: no cover
        print(f"[warn] platform_win import failed: {_winexc}")
        winmod = None

# Local recall store (SQLite) — every GUI/UIA action is logged so the agent
# can look up what it did in an app before. Import never hard-fails.
try:
    import interaction_log as ilog
except Exception as _ilexc:  # pragma: no cover
    print(f"[warn] interaction_log import failed: {_ilexc}")
    ilog = None


try:
    from platform_win import norm_key as _norm_key
except Exception:  # pragma: no cover
    def _norm_key(k):
        return str(k).strip().lower()


def _fg_window() -> str:
    try:
        return winmod.foreground_title() if (_IS_WIN and winmod) else ""
    except Exception:
        return ""


# Live "is the agent doing something right now" signal — read by the web
# dashboard and by the floating desktop character (launcher_win.py).
LAST_ACTION = {"ts": 0.0, "action": None, "target": None}
ACTIVITY: collections.deque = collections.deque(maxlen=300)   # recent agent actions
BUSY = {"n": 0}                                                # requests in flight
LAST_SHOT = {"ts": 0.0, "png": b"", "w": 0, "h": 0}            # thumbnail of the last capture
_ACT_LOCK = threading.Lock()
_ACT_SEQ = itertools.count(1)
_ACT_SILENT = ("/activity", "/mem/", "/status", "/health", "/ui", "/admin/", "/shot/last",
               "/setup/overlay", "/tools")


def _short(text, n: int = 90) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


def _describe_request(method: str, path: str, qp, body: bytes, ctype: str):
    """(kind, human text) for the activity feed, or None for plumbing calls."""
    if path == "/" or any(path.startswith(p) for p in _ACT_SILENT):
        return None
    b: dict = {}
    if body and "json" in ctype:
        try:
            b = json.loads(body) or {}
            if not isinstance(b, dict):
                b = {}
        except Exception:
            b = {}
    if path in ("/run", "/shell/run", "/jobs/start"):
        return "command", "Running: " + _short(b.get("command"))
    if path == "/install":
        return "command", "Installing " + _short(b.get("package"), 40)
    if path == "/shell/type":
        return "type", "Answering the shell"
    if path in ("/shot", "/screenshot", "/gui/screenshot"):
        win = b.get("window") or qp.get("window")
        return "screenshot", f"Looking at {win}" if win else "Looking at the screen"
    if path == "/win/shot":
        return "screenshot", "Looking at " + _short(b.get("name") or b.get("handle") or "a window", 40)
    if path.startswith("/gui/click") or path == "/gui/safeclick":
        return "click", f"Clicking at ({b.get('x')}, {b.get('y')})"
    if path == "/ui/click":
        return "click", "Pressing “" + _short(b.get("name") or b.get("automation_id"), 40) + "”"
    if path == "/gui/type":
        return "type", f"Typing {len(str(b.get('text', '')))} characters"
    if path == "/ui/settext":
        return "type", "Filling in “" + _short(b.get("name") or b.get("automation_id"), 40) + "”"
    if path == "/gui/keys":
        return "keys", "Pressing " + _short(b.get("combo"), 30)
    if path == "/gui/batch":
        return "keys", f"Doing {len(b.get('steps') or [])} GUI steps"
    if path.startswith("/files/upload"):
        return "files", "Receiving a file"
    if path.startswith("/files/download"):
        target = b.get("path") or qp.get("path") or ""
        return "files", "Sending " + _short(Path(str(target)).name or "a file", 50)
    if path == "/read":
        return "files", "Reading " + _short(Path(str(qp.get("path") or "")).name, 50)
    if path == "/list":
        return "files", "Looking in " + _short(qp.get("path") or "~", 50)
    if path.startswith("/win/"):
        return "window", _short(path[5:].capitalize() + " " + str(b.get("name") or b.get("window")
                                                                     or b.get("target") or ""), 60)
    if path.startswith("/ff/"):
        return "browser", "Browser: " + path[4:]
    if path == "/clipboard":
        return "clipboard", "Using the clipboard"
    return "other", f"{method} {path}"


def _activity_start(method, path, qp, body, ctype):
    try:
        d = _describe_request(method, path, qp, body, ctype)
    except Exception:
        d = None
    if not d:
        return None
    ev = {"id": next(_ACT_SEQ), "ts": time.time(), "kind": d[0], "text": d[1],
          "status": None, "ok": None, "ms": None}
    with _ACT_LOCK:
        ACTIVITY.append(ev)
        BUSY["n"] += 1
    LAST_ACTION.update(ts=time.time(), action=d[0], target=d[1])
    return ev


def _activity_end(ev: dict, status: int) -> None:
    ev.update(status=status, ok=status < 400, ms=int((time.time() - ev["ts"]) * 1000))
    with _ACT_LOCK:
        BUSY["n"] = max(0, BUSY["n"] - 1)
    LAST_ACTION.update(ts=time.time())

# State dir for small UI flags (overlay on/off), per OS.
_UI_STATE_DIR = (winmod.APP_DIR if (_IS_WIN and winmod) else STATE_DIR)
_OVERLAY_OFF_FLAG = _UI_STATE_DIR / "overlay.off"
_PRO_BUILD = os.environ.get("AGENT_BRIDGE_PRO") == "1"  # professional exe: no companion, never writes the flag
from companion_state import Companion
COMPANION = Companion(_UI_STATE_DIR)
_RUNNING = set()


def stop_automation(quitting=False):
    """Only local Tk controls call this. Capture the current children, never the bridge."""
    if quitting:
        COMPANION.epoch+=1
    else:
        COMPANION.hold(True)
    processes = list(_RUNNING) + [j['proc'] for j in list(JOBS.values())]
    def finish():
        with _SHELLS_LOCK:
            shells = list(_SHELLS.values())
            _SHELLS.clear()
        for proc in processes:
            try:
                if proc.poll() is None: _kill_tree(proc)
            except OSError: pass
        for shell in shells:
            try: shell.close()
            except Exception: pass
    worker=threading.Thread(target=finish,daemon=True)
    worker.start()
    if quitting: worker.join(3)



def _log_action(action, before="", element=None, control_type=None,
                coords=None, found=None, succeeded=None, detail=None):
    """Append one row to the recall store, comparing the foreground window
    before and after to note whether the action changed the screen. Silent."""
    LAST_ACTION.update(ts=time.time(), action=action, target=element)
    if not ilog:
        return
    try:
        after = _fg_window()
        changed = (before != after) if (before or after) else None
        ilog.record(action, window=(before or after or None), element=element,
                    control_type=control_type, coords=coords, found=found,
                    succeeded=succeeded, window_changed=changed, detail=detail)
    except Exception:
        pass


def _ps_exe(kind: str = "powershell") -> str:
    """powershell.exe (Windows PowerShell 5.1) on Windows; pwsh elsewhere or on
    request. Override with BRIDGE_PS_EXE / BRIDGE_PWSH_EXE."""
    if kind == "pwsh":
        return os.environ.get("BRIDGE_PWSH_EXE") or shutil.which("pwsh") or "pwsh"
    return os.environ.get("BRIDGE_PS_EXE") or (
        "powershell.exe" if _IS_WIN else (shutil.which("pwsh") or "pwsh"))


# Linux can opt into a PowerShell session too (BRIDGE_SHELL=pwsh) — that is
# also how the Windows code path is exercised in tests on a Linux box.
_SHELL_KIND = "powershell" if (_IS_WIN or os.environ.get("BRIDGE_SHELL", "").lower()
                               in ("pwsh", "powershell")) else "bash"
_PS_SESSION_RUN = (
    "try {{ $__sb = [ScriptBlock]::Create([Text.Encoding]::UTF8.GetString("
    "[Convert]::FromBase64String('{b64}'))) }} catch {{ $__sb = $null; "
    "[Console]::Out.WriteLine('ParserError: ' + $(if ($_.Exception.InnerException) "
    "{{ $_.Exception.InnerException.Message }} else {{ $_.Exception.Message }})) }}; "
    "if ($__sb) {{ . $__sb }}")
_STALE_MARK = re.compile(re.escape(_SHELL_MARKER) + r"\d*\r?\n?")


class Shell:
    """A long-lived interactive shell. cwd / env / aliases persist per session.

    bash: the prompt (PS1) is the end-of-output marker.
    PowerShell (#SH1): powershell -Command - reads commands from stdin and
    NEVER calls the prompt() function, so the old prompt-marker never appeared
    and every /shell call timed out in the constructor -> 500. Each command is
    now followed by an explicit, numbered sentinel line instead."""

    def __init__(self, kind: str | None = None):
        import pexpect
        self.kind = kind or _SHELL_KIND
        self.lock = threading.Lock()
        self._n = 0
        if self.kind == "powershell":
            from pexpect.popen_spawn import PopenSpawn
            self.sh = PopenSpawn(
                [_ps_exe(), "-NoLogo", "-NoProfile", "-NoExit", "-Command", "-"],
                encoding="utf-8", codec_errors="replace", timeout=30, cwd=str(Path.home()))
            self.sh.sendline(
                "$ProgressPreference='SilentlyContinue'; "
                "try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false } catch {}")
            self._ps_sync(timeout=25)
        else:
            self.sh = pexpect.spawn(
                "/bin/bash", ["--norc", "-i"], encoding="utf-8", timeout=30,
                echo=True, cwd=str(Path.home()), dimensions=(40, 220))
            self.sh.sendline(
                f'export PS1="{_SHELL_MARKER}"; unset PROMPT_COMMAND; '
                "bind 'set enable-bracketed-paste off' 2>/dev/null")
            self.sh.expect(_SHELL_MARKER)                     # echoed setup line
            self.sh.expect(_SHELL_MARKER, timeout=10)         # fresh prompt
        self.sh.before = ""

    def _ps_sync(self, timeout: float) -> str:
        """Send a numbered sentinel and wait for it; return what came before.
        The blank line first closes any multi-line statement (a -Command -
        quirk); numbering means a late sentinel from a timed-out command can
        never be mistaken for this one."""
        self._n += 1
        tag = f"{_SHELL_MARKER}{self._n}"
        half = len(tag) // 2
        self.sh.sendline("")
        self.sh.sendline(f"[Console]::Out.WriteLine('{tag[:half]}' + '{tag[half:]}')")
        self.sh.expect(re.escape(tag) + r"\r?\n", timeout=timeout)
        return self.sh.before or ""

    def alive(self) -> bool:
        # PopenSpawn (Windows) has no isalive() — the old check always raised,
        # returned False, and a NEW shell was started for every single call,
        # so nothing (cwd, variables) ever persisted.
        try:
            if hasattr(self.sh, "isalive"):
                return self.sh.isalive()
            return self.sh.proc.poll() is None
        except Exception:
            return False

    def close(self) -> None:
        try:
            if hasattr(self.sh, "proc"):
                self.sh.proc.kill()
            else:
                self.sh.close(force=True)
        except Exception:
            pass

    @staticmethod
    def _clean(text: str) -> str:
        text = _STALE_MARK.sub("", _ANSI.sub("", text or "")).replace("\ufeff", "")
        return text.replace("\r\n", "\n").strip("\n")

    def _timeout_msg(self) -> str:
        partial = self._clean(self.sh.before or "")
        msg = ("Error: no prompt within the timeout — command may be "
               "running or waiting for input. Use /shell/drain, /shell/type"
               + (", or restart the session with /shell/type \"\\x03\"."
                  if self.kind == "powershell" else ", or \\x03 (Ctrl+C)."))
        return msg + (f"\nPartial output:\n{partial}" if partial else "")

    def run(self, command: str, timeout: int = 30) -> str:
        with self.lock:
            t = max(1, min(timeout, 600))
            if self.kind == "powershell":
                # The command travels base64-encoded and is parsed as ONE block:
                # a syntax error (e.g. an unclosed bracket) becomes an error
                # message instead of PowerShell waiting for more input and
                # swallowing the sentinel; multi-line text and non-ASCII
                # characters survive the stdin pipe unchanged. Dot-sourcing
                # keeps cwd/variables in the session.
                import base64 as _b64
                enc = _b64.b64encode(command.encode("utf-8")).decode("ascii")
                self.sh.sendline(_PS_SESSION_RUN.format(b64=enc))
                try:
                    return self._clean(self._ps_sync(t))
                except Exception:
                    return self._timeout_msg()
            self.sh.timeout = t
            self.sh.sendline(command)
            try:
                self.sh.expect(_SHELL_MARKER)
            except Exception:
                return self._timeout_msg()
            return self._clean(self.sh.before)

    def type(self, text: str, wait: bool = False, timeout: int = 15) -> str:
        with self.lock:
            self.sh.send(text)
            if wait:
                try:
                    if self.kind == "powershell":
                        self.sh.sendline("")
                        return self._clean(self._ps_sync(max(1, min(timeout, 600))))
                    self.sh.timeout = max(1, min(timeout, 600))
                    self.sh.expect(_SHELL_MARKER)
                    return self._clean(self.sh.before)
                except Exception:
                    pass
            time.sleep(0.25)
            return self._clean(self.drain())

    def drain(self) -> str:
        chunks = []
        try:
            while True:
                chunks.append(self.sh.read_nonblocking(size=8192, timeout=0.15))
        except Exception:
            pass
        return self._clean("".join(chunks))


_SHELLS: dict[str, Shell] = {}
_SHELLS_LOCK = threading.Lock()


def get_shell(session: str = "main") -> Shell:
    with _SHELLS_LOCK:
        sh = _SHELLS.get(session)
        if sh is None or not sh.alive():
            try:
                sh = Shell()
            except Exception as exc:
                raise HTTPException(500, f"could not start the {_SHELL_KIND} shell "
                                         f"session {session!r}: {type(exc).__name__}: {exc}")
            _SHELLS[session] = sh
        return sh


class ShellRun(BaseModel):
    command: str
    timeout: int = 30
    session: str = "main"
    force: bool = False     # bypass the bridge/tunnel self-kill guard (#S6)


class ShellType(BaseModel):
    text: str
    wait: bool = False
    session: str = "main"


class ShellNew(BaseModel):
    session: str


@app.post("/shell/new", dependencies=[Depends(auth)])
def shell_new(body: ShellNew):
    get_shell(body.session)
    return {"sessions": list(_SHELLS)}


@app.post("/shell/run", dependencies=[Depends(auth)])
def shell_run(body: ShellRun):
    warn = _blast_guard(body.command)
    if warn and not getattr(body, "force", False):
        raise HTTPException(409, warn)
    return {"session": body.session,
            "output": get_shell(body.session).run(body.command, body.timeout)}


@app.post("/shell/type", dependencies=[Depends(auth)])
def shell_type(body: ShellType):
    sh = get_shell(body.session)
    if body.text == "\x03" and sh.kind == "powershell":
        # Ctrl+C cannot travel through a pipe to PowerShell — restart instead.
        with _SHELLS_LOCK:
            sh.close()
            _SHELLS.pop(body.session, None)
        return {"session": body.session, "restarted": True,
                "output": "Ctrl+C can't be delivered to PowerShell through a pipe, so the "
                          "session was restarted (cwd and variables are reset)."}
    return {"session": body.session, "output": sh.type(body.text, body.wait)}


@app.get("/shell/drain", dependencies=[Depends(auth)])
def shell_drain(session: str = "main"):
    return {"session": session, "output": get_shell(session).drain()}


@app.get("/shell/sessions", dependencies=[Depends(auth)])
def shell_sessions():
    return {"sessions": list(_SHELLS)}


# ======================================================================
# ⚙ BACKGROUND JOBS — start, poll live, list, kill
# ======================================================================
JOBS_DIR = Path(tempfile.gettempdir()) / "bridge_jobs"
JOBS_DIR.mkdir(exist_ok=True)
JOBS: dict[str, dict] = {}


# One-shot commands. shell: "default" = cmd.exe on Windows (/bin/sh elsewhere)
# — the historical behaviour; "powershell" (or "pwsh") runs the command as a
# real PowerShell script: no cmd.exe layer, no quoting games, no 8191-char
# command-line wall (#D1/#LS1). The script travels in a temp file and is read
# by a short fixed runner, so ANY text works and exit codes are real.
_PS_RUNNER = (
    "$ProgressPreference='SilentlyContinue'; "
    "try {{ [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false }} catch {{}}; "
    "$__c = [IO.File]::ReadAllText('{path}', [Text.Encoding]::UTF8); "
    "try {{ $__sb = [ScriptBlock]::Create($__c) }} "
    "catch {{ [Console]::Error.WriteLine($_.Exception.Message); exit 2 }}; "
    "$__e = $Error.Count; $global:LASTEXITCODE = 0; "
    "try {{ . $__sb }} catch {{ [Console]::Error.WriteLine(($_ | Out-String).Trim()); exit 1 }}; "
    "if ($global:LASTEXITCODE) {{ exit $global:LASTEXITCODE }}; "
    "if ($Error.Count -gt $__e) {{ exit 1 }}; exit 0")
_SHELLS_ALLOWED = "default | cmd | powershell | pwsh | sh | bash"


def _shell_argv(command: str, shell: str | None, script_dir: Path, tag: str):
    """-> (argv-or-string, use_shell, shell_name, script_path_or_None)"""
    sh = (shell or "default").strip().lower()
    if sh in ("powershell", "ps", "ps1", "pwsh"):
        kind = "pwsh" if sh == "pwsh" else "powershell"
        script = script_dir / f"bridge_{tag}.ps1.txt"
        script.write_text(command, encoding="utf-8")
        runner = _PS_RUNNER.format(path=str(script).replace("'", "''"))
        return ([_ps_exe(kind), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", runner],
                False, kind, script)
    if sh in ("default", "", "cmd", "sh"):
        if sh == "cmd" and not _IS_WIN:
            raise HTTPException(400, "shell=cmd exists only on Windows (use sh or bash)")
        if sh == "sh" and _IS_WIN:
            raise HTTPException(400, "shell=sh does not exist on Windows (use cmd or powershell)")
        return command, True, ("cmd" if _IS_WIN else "sh"), None
    if sh == "bash":
        if _IS_WIN:
            raise HTTPException(400, "shell=bash is not available on Windows (use cmd or powershell)")
        return ["bash", "-c", command], False, "bash", None
    raise HTTPException(400, f"shell must be one of: {_SHELLS_ALLOWED}")


def _decode_out(data: bytes | None) -> str:
    if not data:
        return ""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        if _IS_WIN:      # cmd.exe tools print in the OEM code page
            try:
                import ctypes
                return data.decode(f"cp{ctypes.windll.kernel32.GetOEMCP()}", "replace")
            except Exception:
                pass
        return data.decode("utf-8", "replace")


def _unclixml(err: str) -> str:
    """Windows PowerShell sometimes serialises its error stream as CLIXML when
    stderr is a pipe. Turn that back into readable text."""
    if not err.lstrip().startswith("#< CLIXML"):
        return err
    import html
    parts = re.findall(r'<S S="Error">(.*?)</S>', err, flags=re.S)
    text = "".join(parts) if parts else re.sub(r"<[^>]+>", "", err.split("\n", 1)[-1])
    text = re.sub(r"_x([0-9A-Fa-f]{4})_", lambda m: chr(int(m.group(1), 16)), text)
    return html.unescape(text).strip()


_FIELD_CAP = 200_000


def _kill_tree(proc: subprocess.Popen) -> list[int]:
    """Kill a process AND everything it started (#TMO1). Killing only the
    direct child (cmd.exe / sh) left ping.exe & co. running and holding the
    output pipe, so the reply waited for them anyway."""
    killed: list[int] = []
    try:
        import psutil
        try:
            parent = psutil.Process(proc.pid)
            family = parent.children(recursive=True) + [parent]
        except psutil.NoSuchProcess:
            family = []
        for p in family:
            try:
                p.kill()
                killed.append(p.pid)
            except Exception:
                pass
    except ImportError:
        pass
    if _IS_WIN:
        try:            # also catches children psutil missed (belt and braces)
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                           capture_output=True, timeout=15)
        except Exception:
            pass
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)   # we started it as a session leader
        except Exception:
            pass
    try:
        proc.kill()
    except Exception:
        pass
    return killed


class _Drain(threading.Thread):
    """Reads one output pipe in the background, keeping at most `cap` bytes
    (the rest is counted and dropped, so a chatty command can't eat RAM —
    #FL1). Daemon: if a detached process still holds the pipe we return
    without it; the thread ends when that process does."""

    def __init__(self, f, cap: int):
        super().__init__(daemon=True)
        self.f, self.cap, self.buf, self.dropped = f, cap, bytearray(), 0

    def run(self):
        try:
            read = getattr(self.f, "read1", None) or self.f.read
            while True:
                chunk = read(65536)
                if not chunk:
                    break
                room = self.cap - len(self.buf)
                if room > 0:
                    self.buf += chunk[:room]
                self.dropped += max(0, len(chunk) - max(room, 0))
        except Exception:
            pass
        finally:
            try:
                self.f.close()
            except Exception:
                pass

    def data(self) -> bytes:
        return bytes(self.buf)


def _popen_group_kwargs() -> dict:
    """Start the command in its own process group so the WHOLE tree can be
    killed on timeout."""
    if _IS_WIN:
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def _run_structured(command: str, cwd: str | None, shell: str | None, timeout: int) -> dict:
    workdir = Path(cwd).expanduser() if cwd else Path.home()
    if not workdir.exists():
        msg = f"Error: working directory not found -> {workdir}"
        return {"result": msg, "ok": False, "exit_code": None, "stdout": "", "stderr": msg}
    timeout = max(1, min(int(timeout or 60), 600))
    argv, use_shell, kind, script = _shell_argv(command, shell, Path(tempfile.gettempdir()),
                                                secrets.token_hex(4))
    t0 = time.time()
    timed_out = False
    killed: list[int] = []
    held = False
    dropped = 0
    try:
        proc = subprocess.Popen(argv, shell=use_shell, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                                cwd=str(workdir), **_popen_group_kwargs())
        _RUNNING.add(proc)
        if COMPANION.held: _kill_tree(proc)
        d_out, d_err = _Drain(proc.stdout, _FIELD_CAP * 4), _Drain(proc.stderr, _FIELD_CAP * 4)
        d_out.start()
        d_err.start()
        try:
            rc = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out, rc = True, None
            killed = _kill_tree(proc)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        # The command is done (or killed). If something it started in the
        # background still holds the pipe, don't wait for it (#TMO1).
        d_out.join(3)
        d_err.join(3)
        held = d_out.is_alive() or d_err.is_alive()
        out, err = _decode_out(d_out.data()), _decode_out(d_err.data())
        dropped = d_out.dropped + d_err.dropped
    except OSError as e:          # not found, command line too long (E2BIG / 8191 chars), ...
        hint = (" — for long scripts use \"shell\": \"powershell\" (sent as a file, no length "
                "limit) or upload a script and run it" if getattr(e, "errno", None) == 7
                or getattr(e, "winerror", None) == 206 else "")
        out, err, rc = "", f"could not start {kind}: {e}{hint}", None
    finally:
        if "proc" in locals(): _RUNNING.discard(proc)
        if script:
            try:
                script.unlink()
            except Exception:
                pass
    if kind in ("powershell", "pwsh"):
        err = _unclixml(err)
    legacy = (f"STDOUT:\n{out}\n" if out else "") + (f"STDERR:\n{err}\n" if err else "")
    legacy += (f"Error: command timed out after {timeout}s" if timed_out
               else f"(exit code: {rc})")
    truncated = len(out) > _FIELD_CAP or len(err) > _FIELD_CAP or dropped > 0
    res = {"result": server._truncate(legacy), "ok": rc == 0, "exit_code": rc,
           "stdout": out[:_FIELD_CAP], "stderr": err[:_FIELD_CAP], "shell": kind,
           "timed_out": timed_out, "truncated": truncated,
           "ms": int((time.time() - t0) * 1000)}
    if timed_out:
        res["killed_pids"] = killed
        res["note"] = (f"timed out after {timeout}s — the command and everything it started "
                       f"were killed. Use /jobs/start for long work.")
    elif held:
        res["note"] = ("the command finished, but something it started is still running in the "
                       "background and holding its output; returned without waiting for it")
    return res


class JobStart(BaseModel):
    command: str
    cwd: str | None = None
    force: bool = False     # bypass the bridge/tunnel self-kill guard (#S6)
    shell: str = "default"  # default (cmd/sh) | powershell | pwsh | bash


def _job_view(jid: str, job: dict) -> dict:
    rc = job["proc"].poll()
    return {"job_id": jid, "cmd": job["cmd"], "started": job["started"],
            "running": rc is None, "exit_code": rc}


@app.post("/jobs/start", dependencies=[Depends(auth)])
def jobs_start(body: JobStart):
    warn = _blast_guard(body.command)
    if warn and not getattr(body, "force", False):
        raise HTTPException(409, warn)
    cwd = Path(body.cwd).expanduser() if body.cwd else Path.home()
    if not cwd.exists():
        raise HTTPException(400, f"cwd not found: {cwd}")
    jid = uuid.uuid4().hex[:8]
    argv, use_shell, kind, _script = _shell_argv(body.command, body.shell, JOBS_DIR, jid)
    joblog = open(JOBS_DIR / f"{jid}.log", "w", buffering=1, encoding="utf-8", errors="replace")
    proc = subprocess.Popen(argv, shell=use_shell, stdout=joblog, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL, cwd=str(cwd), text=True,
                            **_popen_group_kwargs())
    JOBS[jid] = {"proc": proc, "log": joblog, "cmd": body.command, "shell": kind,
                 "started": time.strftime("%H:%M:%S")}
    if COMPANION.held: _kill_tree(proc)
    return {"job_id": jid, "hint": f"poll GET /jobs/{jid}?offset=0"}


@app.get("/jobs", dependencies=[Depends(auth)])
def jobs_list():
    """Beacon: one call shows every job's state."""
    return {"jobs": [_job_view(j, jv) for j, jv in JOBS.items()]}


@app.get("/jobs/{jid}", dependencies=[Depends(auth)])
def jobs_status(jid: str, offset: int = 0):
    job = JOBS.get(jid)
    if not job:
        raise HTTPException(404, "unknown job_id")
    log_path = JOBS_DIR / f"{jid}.log"
    size = log_path.stat().st_size if log_path.exists() else 0
    chunk = ""
    if size > offset:
        with open(log_path, "rb") as f:
            f.seek(offset)
            chunk = f.read(size - offset).decode("utf-8", "replace")
    view = _job_view(jid, job)
    view["output_since_offset"] = chunk
    view["next_offset"] = size
    return view


@app.post("/jobs/{jid}/kill", dependencies=[Depends(auth)])
def jobs_kill(jid: str):
    job = JOBS.get(jid)
    if not job:
        raise HTTPException(404, "unknown job_id")
    try:
        pids = _kill_tree(job["proc"])          # the whole tree, not just cmd.exe (#TMO1)
        try:
            job["proc"].wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        return {"killed": jid, "pids": pids, "running": job["proc"].poll() is None}
    except Exception as exc:
        return {"killed": False, "detail": str(exc)}


# ======================================================================
# 📁 FILE TRANSFER
# ======================================================================
@app.get("/files/download", dependencies=[Depends(auth)])
def files_download(path: str):
    """GET /files/download?path=<url-encoded>  (or POST {"path": "..."})."""
    p = Path(path).expanduser()
    if not p.exists() or not p.is_file():
        raise HTTPException(404, f"file not found: {p}")
    return FileResponse(p, filename=p.name)


class DownloadBody(BaseModel):
    path: str


@app.post("/files/download", dependencies=[Depends(auth)])
def files_download_post(body: DownloadBody):
    """Same as GET, for clients that send JSON (#DL1)."""
    return files_download(body.path)


def _write_roots() -> list[str] | None:
    """Folders /files/upload may write into (#SEC1). Default: your user folder
    and the temp folder — which blocks C:\\Windows, Program Files and other
    users' folders even when the bridge runs elevated. Override with
    BRIDGE_WRITE_ROOTS (os.pathsep-separated list; "*" = anywhere)."""
    raw = os.environ.get("BRIDGE_WRITE_ROOTS", "").strip()
    if raw == "*":
        return None
    roots = [x for x in raw.split(os.pathsep) if x.strip()] if raw else \
        [str(Path.home()), tempfile.gettempdir()]
    return [os.path.normcase(str(Path(r).expanduser().resolve())) for r in roots]


def _protected_dirs() -> list[str]:
    """Folders /files/upload never writes into, whatever BRIDGE_WRITE_ROOTS says:
    the bridge's own state (audit log, hot_tools.json), the launcher's config
    (token, tunnel files) and the Windows Startup folders (#HT1)."""
    dirs = [STATE_DIR]
    appdata = os.environ.get("APPDATA")
    if appdata:
        dirs += [Path(appdata) / "agent-bridge",
                 Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"]
    progdata = os.environ.get("PROGRAMDATA")
    if progdata:
        dirs.append(Path(progdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "StartUp")
    out = []
    for d in dirs:
        try:
            out.append(os.path.normcase(str(Path(d).resolve())))
        except Exception:
            pass
    return out


def _inside(cand: str, root: str) -> bool:
    try:
        return os.path.commonpath([cand, root]) == root
    except ValueError:                      # different drive
        return False


def _check_write(dest: Path) -> Path:
    real = dest.expanduser().resolve()      # defeats ../ and symlink tricks
    cand0 = os.path.normcase(str(real))
    for d in _protected_dirs():
        if _inside(cand0, d):
            raise HTTPException(403, {"why": f"refusing to write into the bridge's own / startup "
                                             f"folder: {real}",
                                      "hint": "uploads can't change the bridge's state, "
                                              "hot tools, token or autostart (#HT1)"})
    roots = _write_roots()
    if roots is None:
        return real
    cand = os.path.normcase(str(real))
    for r in roots:
        try:
            if os.path.commonpath([cand, r]) == r:
                return real
        except ValueError:                  # different drive
            continue
    raise HTTPException(403, {"why": f"refusing to write outside the allowed folders: {real}",
                              "allowed": roots,
                              "hint": "set BRIDGE_WRITE_ROOTS (or '*') on the PC to change this"})


@app.post("/files/upload", dependencies=[Depends(auth)])
async def files_upload(file: UploadFile = File(...), path: str | None = Form(None),
                       overwrite: bool = Form(False), allow_overwrite: bool = Form(False)):
    """multipart/form-data: file=@local.bin (required), path=<dest file or
    folder> (optional; default ~/Downloads/<file name>), overwrite=true to
    replace an existing file. Writes only inside your user folder / temp
    unless BRIDGE_WRITE_ROOTS says otherwise (#D2/#SEC1)."""
    name = Path(file.filename or "upload.bin").name or "upload.bin"
    if not path:
        dest = Path.home() / "Downloads" / name
    else:
        dest = Path(path).expanduser()
        if path.endswith(("/", "\\")) or dest.is_dir():
            dest = dest / name
    _audit_write(f"{_ts()} [upload] request: file \"{name}\" -> {dest}"
                 f"{' (overwrite=true)' if (overwrite or allow_overwrite) else ''}", sync=True)
    dest = _check_write(dest)
    existed = dest.exists()
    if existed and dest.is_dir():
        raise HTTPException(400, f"{dest} is a folder — give a file path or end path with /")
    if existed and not (overwrite or allow_overwrite):
        raise HTTPException(409, f"{dest} already exists — send overwrite=true to replace it")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f"{dest.name}.part-{secrets.token_hex(3)}")
    size = 0
    try:
        with open(tmp, "wb") as f:
            while chunk := await file.read(1024 * 1024):
                f.write(chunk)
                size += len(chunk)
        os.replace(tmp, dest)               # never leaves a half-written file behind
    finally:
        tmp.unlink(missing_ok=True)
    _audit_write(f"{_ts()} [upload] wrote {dest} ({size} bytes, from file \"{name}\""
                 f"{', replaced existing' if existed else ''})", sync=True)
    return {"saved_to": str(dest), "bytes": size, "overwrote": existed}


# ======================================================================
# 🖱 GUI — screenshot + open apps + click/type (ydotool on Linux)
# ======================================================================
_KNOWN_APPS = {
    "chrome": ["google-chrome", "google-chrome-stable", "chromium-browser", "chromium"],
    "firefox": ["firefox"],
    "files": ["nautilus"],
    "terminal": ["gnome-terminal"],
    "code": ["code"],
}


class GuiOpen(BaseModel):
    target: str   # "chrome", "firefox", any binary name, or a file/URL


@app.post("/gui/open", dependencies=[Depends(auth)])
def gui_open(body: GuiOpen):
    system = platform.system()
    target = body.target
    try:
        if system == "Darwin":
            subprocess.Popen(["open", target], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif _IS_WIN:
            subprocess.Popen(f'start "" "{target}"', shell=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            cmd = target
            for name, candidates in _KNOWN_APPS.items():
                if target.lower() == name:
                    cmd = next((c for c in candidates if shutil.which(c)), target)
                    break
            subprocess.Popen(cmd, shell=True, start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return {"opened": target}
    except Exception as exc:
        raise HTTPException(500, f"could not open {target}: {exc}")


# ------------------------------------------------------------------ #
# SCREENSHOTS — v3.1: Wayland-aware (ISSUES.md #W1).                    #
# On Wayland: mss = black 6 KB frame, gnome-screenshot segfaults.       #
# The working path on GNOME/Wayland = xdg portal screenshot             #
# (tools_linux/portal_shot.py — subscribe-before-call pattern),         #
# invoked with the SYSTEM python3 (needs python3-gi).                   #
# ------------------------------------------------------------------ #
def _is_wayland() -> bool:
    return bool(os.environ.get("WAYLAND_DISPLAY")) or \
        os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland"


def _portal_shot(dest: Path) -> bool:
    helper = Path(__file__).parent / "tools_linux" / "portal_shot.py"
    if not helper.exists():
        helper = Path.home() / "local-mcp-bridge" / "tools_linux" / "portal_shot.py"
    env = dict(os.environ)
    env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path={env['XDG_RUNTIME_DIR']}/bus")
    try:
        r = subprocess.run(["/usr/bin/python3", str(helper), str(dest)],
                           env=env, capture_output=True, text=True, timeout=40)
        return r.returncode == 0 and dest.exists() and dest.stat().st_size > 10000
    except Exception:
        return False


def _do_screenshot(dest: Path) -> Path:
    # Windows → mss directly (no Wayland portal; the Linux portal path below
    # calls os.getuid(), which does not exist on Windows).
    if _IS_WIN and winmod:
        return winmod.screenshot(dest)
    # Wayland → portal first, ALWAYS. Legacy tools only as X11 fallbacks.
    if _is_wayland() and _portal_shot(dest):
        return dest
    if not _is_wayland():
        for cmd in (["gnome-screenshot", "-f", str(dest)], ["scrot", str(dest)]):
            try:
                subprocess.run(cmd, check=True, timeout=15, capture_output=True)
                if dest.exists() and dest.stat().st_size > 10000:
                    return dest
            except Exception:
                continue
    # last-resort fallbacks (may black-frame on Wayland — caller checks size)
    if _portal_shot(dest):
        return dest
    try:
        import mss
        with mss.mss() as sct:
            sct.shot(output=str(dest))
        if dest.exists() and dest.stat().st_size > 10000:
            return dest
    except Exception:
        pass
    raise HTTPException(500, "no working screenshot path. On Wayland install "
                             "python3-gi + keep tools_linux/portal_shot.py beside the bridge. "
                             "See ISSUES.md #W1.")


# ------------------------------------------------------------------ #
# 🖼 VISION — v3.2: CROP / DOWNSCALE / JPEG.                            #
# A full 1920×1080 PNG costs ~2 MB down the tunnel and ~1–2 s. A       #
# 900×40 crop of a tab strip costs ~4 KB and answers the same         #
# question. ALWAYS pass a region when you know where to look.          #
#   POST /shot {"region":"0,0,900,40","format":"jpg","quality":70}    #
#   POST /shot {"max_width":960}          ← whole screen, half bytes  #
#   scale: multiply region coords (HiDPI boxes — this PC = 1.204)     #
# ------------------------------------------------------------------ #
def _img_mod():
    try:
        from PIL import Image  # pillow — optional, degrades gracefully
        return Image
    except Exception:
        return None


class ShotOpts(BaseModel):
    region: str | None = None       # "x,y,w,h" crop
    format: str = "png"             # png | jpg
    quality: int = 75               # jpg quality
    max_width: int | None = None    # downscale to this width
    scale: float = 1.0              # region coord multiplier (HiDPI)
    window: str | None = None       # Windows: crop to this window (title substring) (#SHOT1)
    handle: int | None = None       # Windows: …or to this window handle
    focus: bool = False             # bring that window to the front first
    keep_overlay: bool = False      # do NOT hide the companion for this grab
                                    # (verification/debugging only — the default
                                    # hide exists to stop the monitor showing a
                                    # picture of itself, see #DPI3)


def _remember_shot(blob: bytes) -> None:
    """Keep a small thumbnail of the latest capture for the dashboard and the
    desktop character ('she looks at what the agent sees')."""
    Image = _img_mod()
    if Image is None:
        return
    try:
        im = Image.open(io.BytesIO(blob)).convert("RGB")
        im.thumbnail((360, 240))
        buf = io.BytesIO()
        im.save(buf, "PNG")
        LAST_SHOT.update(ts=time.time(), png=buf.getvalue(), w=im.width, h=im.height)
    except Exception:
        pass


def _overlay_hidden_for_shot(keep: bool = False):
    """Context manager: hide the desktop-companion window while we grab the
    screen, so (a) the agent's screenshots never contain the companion and
    (b) the companion's own monitor can't show a recursive mirror of itself.
    Silently does nothing if the overlay isn't running."""
    class _H:
        def __enter__(self):
            if keep:
                return self
            try:
                import overlay_char
                overlay_char.hide_for_capture()
            except Exception:
                pass
            return self
        def __exit__(self, *exc):
            if keep:
                return False
            try:
                import overlay_char
                overlay_char.show_after_capture()
            except Exception:
                pass
            return False
    return _H()


def _capture(opts: ShotOpts | None = None) -> tuple[bytes, str, dict]:
    """Screenshot → (bytes, mime, meta). Crop/resize/re-encode when asked."""
    o = opts or ShotOpts()
    win_crop = bool(o.window or o.handle)
    meta: dict = {}
    if win_crop:
        if not (_IS_WIN and winmod):
            raise HTTPException(400, 'window=/handle= cropping is Windows-only; use region="x,y,w,h"')
        if o.focus:
            f = winmod.focus_window(name=o.window, handle=o.handle)
            meta["focused"] = bool(f.get("ok"))
            if not f.get("ok"):
                meta["focus_warning"] = f.get("why")
            time.sleep(0.15)
    dest = Path(tempfile.gettempdir()) / f"shot_{int(time.time() * 1000)}.png"
    with _overlay_hidden_for_shot(keep=bool(o.keep_overlay)):
        _do_screenshot(dest)
    raw = dest.read_bytes()
    try:
        dest.unlink()
    except Exception:
        pass
    meta["captured_bytes"] = len(raw)
    want_more = bool(o.region or o.max_width or win_crop or o.format.lower() in ("jpg", "jpeg"))
    if not want_more:
        _remember_shot(raw)
        return raw, "image/png", meta
    Image = _img_mod()
    if Image is None:
        meta["note"] = "pillow not installed — full PNG returned (pip install pillow)"
        return raw, "image/png", meta
    import io as _io
    img = Image.open(_io.BytesIO(raw)).convert("RGB")
    meta["w"], meta["h"] = img.size
    if win_crop:
        # rect AFTER the capture: mss has made the process DPI-aware by now, so
        # window coordinates and screenshot pixels are the same units.
        found = winmod.window_rect(name=o.window, handle=o.handle)
        if not found:
            raise HTTPException(404, f"no window matching {o.window or o.handle!r} (GET /win/list)")
        hwnd, (l, t, r, b) = found
        ox, oy = winmod.virtual_origin()
        box = (max(0, l - ox), max(0, t - oy), min(img.width, r - ox), min(img.height, b - oy))
        if box[2] <= box[0] or box[3] <= box[1]:
            raise HTTPException(409, "that window is off-screen or minimized — restore it first")
        img = img.crop(box)
        meta.update(window_handle=hwnd, window_rect=[l, t, r, b])
    if o.region:
        try:
            vals = [float(v) for v in o.region.replace(" ", "").split(",")]
            if len(vals) != 4:
                raise ValueError
        except ValueError:
            raise HTTPException(400, 'region must be "x,y,w,h", e.g. "0,0,900,40"')
        sc = o.scale or 1.0
        x, y, w, h = [int(v * sc) for v in vals]
        x, y = max(x, 0), max(y, 0)
        img = img.crop((x, y, min(x + w, img.width), min(y + h, img.height)))
        meta["region"] = [x, y, img.width, img.height]
    if o.max_width and img.width > o.max_width:
        ratio = o.max_width / img.width
        img = img.resize((int(o.max_width), max(1, int(img.height * ratio))))
    buf = _io.BytesIO()
    if o.format.lower() in ("jpg", "jpeg"):
        img.save(buf, "JPEG", quality=max(1, min(o.quality, 95)), optimize=True)
        mime = "image/jpeg"
    else:
        img.save(buf, "PNG", optimize=True)
        mime = "image/png"
    blob = buf.getvalue()
    meta["sent_bytes"] = len(blob)
    _remember_shot(blob)
    return blob, mime, meta


@app.get("/screenshot", dependencies=[Depends(auth)])
@app.get("/gui/screenshot", dependencies=[Depends(auth)])
def screenshot(region: str | None = None, format: str = "png",
               quality: int = 75, max_width: int | None = None, scale: float = 1.0,
               window: str | None = None, handle: int | None = None, focus: bool = False,
               keep_overlay: bool = False):
    blob, mime, _ = _capture(ShotOpts(region=region, format=format, quality=quality,
                                      max_width=max_width, scale=scale, window=window,
                                      handle=handle, focus=focus,
                                      keep_overlay=keep_overlay))
    dest = Path(tempfile.gettempdir()) / f"out_{int(time.time() * 1000)}"
    dest = dest.with_suffix(".jpg" if mime == "image/jpeg" else ".png")
    dest.write_bytes(blob)
    return FileResponse(dest, filename=dest.name, media_type=mime)


@app.post("/shot", dependencies=[Depends(auth)])
def shot_b64(opts: ShotOpts | None = None):
    """One-call vision. Returns base64 + size (and 'captured_bytes' before processing,
    so you can SEE how much the crop saved)."""
    import base64 as _b64
    blob, mime, meta = _capture(opts)
    out = {"bytes": len(blob), "mime": mime, "b64": _b64.b64encode(blob).decode(), **meta}
    if mime == "image/png":
        out["png_b64"] = out["b64"]          # v3.1 compat
    return out


# ------------------------------------------------------------------ #
# POINTER/KEYBOARD — via ydotool (v3.1 hardening; see ISSUES.md).      #
# #G1: bare `click 0xC0` press+release bursts get dropped on some      #
# Wayland stacks => click2 = human press-hold-release.                 #
# #G2: the auto-hide GNOME dock EATS clicks near the screen bottom     #
# => safeclick = park mid-screen, let the dock retract, then click.    #
# #D2: ydotool needs YDOTOOL_SOCKET env if the daemon uses a custom    #
# socket — honored here automatically.                                 #
# ------------------------------------------------------------------ #
_YDO_ENV = dict(os.environ)
_YDO_ENV.setdefault("YDOTOOL_SOCKET", "/tmp/.ydotool_socket")


def _ydo(*args: str) -> str:
    try:
        r = subprocess.run(["ydotool", *args], capture_output=True, text=True, timeout=10, env=_YDO_ENV)
    except FileNotFoundError:
        raise HTTPException(500, "ydotool not installed. Run: POST /install "
                                 '{"package":"ydotool","manager":"apt"} '
                                 "(and ensure ydotoold is running — see ISSUES.md #D1)")
    if r.returncode != 0:
        raise HTTPException(500, f"ydotool failed: {r.stderr.strip()} (ydotoold running? stale socket? ISSUES.md #D2)")
    return r.stdout


_BTN_LEFT = 272  # evdev BTN_LEFT


# ---- cross-platform input primitives: Windows -> SendInput, else ydotool ----
def _p_move(x: int, y: int) -> dict:
    if _IS_WIN and winmod:
        return winmod.move(x, y)
    _ydo("mousemove", "-a", str(int(x)), str(int(y)))
    return {"moved": [int(x), int(y)]}


def _p_type(text: str) -> dict:
    before = _fg_window()
    if _IS_WIN and winmod:
        fg = winmod.foreground_info()
        r = _with_target(winmod.type_text(text), fg)
    else:
        _ydo("type", "--", text)
        r = {"typed": len(text)}
    # #GUI1: never report success when characters were dropped. The caller can
    # ask for the rest, or fall back to /ui/settext.
    complete = r.get("complete", True) and r.get("typed", len(text)) == len(text)
    if not complete:
        r["ok"] = False
        r.setdefault("why", f"only {r.get('typed')} of {len(text)} characters were sent")
        r.setdefault("hint", "re-send the missing tail, or use /ui/settext")
    else:
        r.setdefault("ok", True)
    _log_action("type", before, detail={"chars": len(text)}, succeeded=complete)
    return r


def _p_scroll(dy: int) -> dict:
    before = _fg_window()
    if _IS_WIN and winmod:
        r = winmod.scroll(dy)
    else:
        btn = "0x04" if int(dy) > 0 else "0x05"   # ydotool wheel: 0x04 up, 0x05 down
        for _ in range(abs(int(dy)) or 1):
            _ydo("click", btn)
            time.sleep(0.05)
        r = {"scrolled": int(dy)}
    _log_action("scroll", before, detail={"dy": int(dy)}, succeeded=True)
    return r


def _p_burst_click(x: int, y: int) -> dict:
    before = _fg_window()
    if _IS_WIN and winmod:
        r = winmod.click(x, y, "burst")
    else:
        _ydo("mousemove", "-a", str(int(x)), str(int(y)))
        _ydo("click", "0xC0")
        r = {"clicked": [int(x), int(y)], "mode": "burst"}
    _log_action("click", before, coords=[int(x), int(y)], succeeded=True)
    return r


class GuiKeys(BaseModel):
    combo: str    # e.g. "ctrl+shift+t", "alt+f4", "f5", "esc"
    window: str | None = None   # Windows: focus+verify this window first (#U3)
    handle: int | None = None


def _pin_window(window, handle) -> dict | None:
    """Focus the requested window and VERIFY it before any key goes out. If
    Windows refuses, nothing is sent — 409 instead of typing into the wrong app."""
    if not window and not handle:
        return None
    if not (_IS_WIN and winmod):
        raise HTTPException(400, "window/handle pinning is Windows-only")
    r = winmod.focus_window(name=window, handle=handle)
    if not r.get("ok"):
        raise HTTPException(409, {"why": "could not focus the target window — nothing was sent",
                                  **r})
    return r


def _with_target(r: dict, before: dict | None) -> dict:
    """Attach which window actually received the input (#U3)."""
    if _IS_WIN and winmod:
        after = winmod.foreground_info()
        r["target_window"] = before or after
        if before and after and before.get("handle") != after.get("handle"):
            r["warning"] = ("the foreground window changed while sending: now "
                            f"{after.get('title')!r} — some input may have gone there")
    return r


class GuiXY(BaseModel):
    x: int
    y: int


# full evdev map — proven in live session
_KEYCODES = {
    "esc": 1, "enter": 28, "tab": 15, "space": 57, "backspace": 14,
    "left": 105, "right": 106, "up": 103, "down": 108,
    "home": 102, "end": 107, "pageup": 104, "pagedown": 109,
    "delete": 111, "insert": 110, "minus": 12, "equal": 13,
    **{c: k for c, k in zip("abcdefghijklmnopqrstuvwxyz",
        [30, 48, 46, 32, 18, 33, 34, 35, 23, 36, 37, 38, 50, 49, 24, 25, 16, 19, 31, 20, 22, 47, 17, 45, 21, 44])},
    **{str(d): k for d, k in enumerate([11, 2, 3, 4, 5, 6, 7, 8, 9, 10])},  # 0..9
    **{f"f{i}": (58 + i if i <= 10 else 86 + (i - 10)) for i in range(1, 13)},  # f1=59..f10=68, f11=87, f12=88
    # v3.4 (#K1): browser keys + punctuation/locks, same names as Windows
    "browserback": 158, "browserforward": 159, "browserrefresh": 173, "browserhome": 172,
    "capslock": 58, "printscreen": 99, "pause": 119, "menu": 127, "numlock": 69,
    "scrolllock": 70, "comma": 51, "period": 52, "slash": 53, "semicolon": 39,
    "quote": 40, "bracketleft": 26, "bracketright": 27, "backslash": 43, "backquote": 41,
    "volumeup": 115, "volumedown": 114, "volumemute": 113,
}
_MODS = {"ctrl": 29, "alt": 56, "shift": 42, "super": 125, "meta": 125}


def _send_keycodes(codes: list[int], hold_s: float = 0.08) -> None:
    for c in codes:
        _ydo("key", f"{c}:1")
    time.sleep(hold_s)
    for c in reversed(codes):
        _ydo("key", f"{c}:0")


@app.post("/gui/keys", dependencies=[Depends(auth)])
def gui_keys(body: GuiKeys):
    """{"combo": "ctrl+w"} — optional "window": "Notepad" / "handle": N focuses
    and verifies that window first (nothing is sent if Windows refuses).
    Aliases: escape, return, del, pgup/pgdn; browser keys: browserback,
    browserforward, browserrefresh. The reply names the window that received it."""
    pinned = _pin_window(body.window, body.handle)
    try:
        r = _key_combo(body.combo)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return r | ({"focused": pinned} if pinned else {})


@app.post("/gui/rawkeys", dependencies=[Depends(auth)])
def gui_rawkeys(body: dict):
    """Arbitrary evdev codes: {"codes": "29:1 12:1 12:0 29:0"} — full-power mode.
    Linux only (evdev); on Windows use /gui/keys with named combos."""
    if _IS_WIN:
        raise HTTPException(400, "rawkeys is Linux-only (raw evdev codes). "
                                 "On Windows use /gui/keys with named combos, e.g. "
                                 '{"combo":"ctrl+shift+t"}')
    codes = (body.get("codes") or "").split()
    if not codes:
        raise HTTPException(400, "pass codes like '29:1 12:1 12:0 29:0'")
    for c in codes:
        if not re.fullmatch(r"\d+:[01]", c):
            raise HTTPException(400, f"bad code {c!r} (want N:1/N:0)")
    _ydo("key", *codes)
    return {"sent": codes}


@app.post("/gui/click2", dependencies=[Depends(auth)])
def gui_click2(body: GuiXY):
    """Human-like click: move, settle, press, hold, release."""
    r = _slow_click(body.x, body.y)
    return {"slow_clicked": r["clicked"]}


@app.post("/gui/safeclick", dependencies=[Depends(auth)])
def gui_safeclick(body: GuiXY):
    """Dock-proof click: park the pointer mid-screen first so the GNOME
    auto-hide dash retracts, THEN approach the target directly and click."""
    r = _safe_click(body.x, body.y)
    return {"safe_clicked": r["clicked"]}


class GuiType(BaseModel):
    text: str
    window: str | None = None   # Windows: focus+verify this window first (#F2/#U3)
    handle: int | None = None


class GuiClick(BaseModel):
    x: int
    y: int


@app.post("/gui/type", dependencies=[Depends(auth)])
def gui_type(body: GuiType):
    """{"text": "..."} — add "window": "Notepad" (or "handle") to focus and
    verify the target first; the reply's target_window says where it went.
    ok:false + typed/wanted means the receiver dropped characters (#GUI1)."""
    pinned = _pin_window(body.window, body.handle)
    return _p_type(body.text) | ({"focused": pinned} if pinned else {})


@app.post("/gui/click", dependencies=[Depends(auth)])
def gui_click(body: GuiClick):
    # legacy burst click. If it ever silently no-ops on a Wayland desktop,
    # switch to /gui/click2 (slow) or /gui/safeclick (dock-proof). #G1/#G2
    r = _p_burst_click(body.x, body.y)
    r["hint"] = "if the target ignores this, use /gui/click2 or /gui/safeclick"
    return r


# ======================================================================
# ⚡ v3.2 SPEED LAYER
# The v3.1 lesson: a whole GUI sequence cost 10+ round trips because each
# action needed a follow-up screenshot to confirm it. Fixes here:
#   /gui/batch  → N actions + a verification shot in ONE request
#   /ff/*       → Firefox DOM control (no pixels, no coordinate drift)
#   /status     → one call tells you everything (incl. tunnel URL)
#   blast guard → /run and friends REFUSE to kill the bridge/tunnel
# ======================================================================

# ---------- shared pointer/keyboard primitives (no HTTP in here) ----------
def _slow_click(x: int, y: int) -> dict:
    """Human-like: move → settle → press → hold → release. Defeats #G1."""
    before = _fg_window()
    if _IS_WIN and winmod:
        r = winmod.click(x, y, "slow")
    else:
        _ydo("mousemove", "-a", str(x), str(y))
        time.sleep(0.25)
        _ydo("key", f"{_BTN_LEFT}:1")
        time.sleep(0.12)
        _ydo("key", f"{_BTN_LEFT}:0")
        r = {"clicked": [x, y], "mode": "slow"}
    _log_action("click", before, coords=[x, y], succeeded=True)
    return r


def _safe_click(x: int, y: int) -> dict:
    """Dock-proof: park mid-screen so the GNOME dash retracts, then click. #G2.
    Windows has no auto-hide dock stealing clicks, so a solid slow click is enough."""
    before = _fg_window()
    if _IS_WIN and winmod:
        r = winmod.click(x, y, "safe")
    else:
        park_y = max(min(y - 140, 300), 60)
        _ydo("mousemove", "-a", str(x), str(park_y))
        time.sleep(1.2)
        _ydo("mousemove", "-a", str(x), str(y))
        time.sleep(0.25)
        _ydo("key", f"{_BTN_LEFT}:1")
        time.sleep(0.12)
        _ydo("key", f"{_BTN_LEFT}:0")
        r = {"clicked": [x, y], "mode": "safe"}
    _log_action("click", before, coords=[x, y], succeeded=True)
    return r


def _key_combo(combo: str) -> dict:
    before = _fg_window()
    if _IS_WIN and winmod:
        fg = winmod.foreground_info()
        r = _with_target(winmod.key_combo(combo), fg)   # raises ValueError on an unknown key
        _log_action("key", before, detail={"combo": combo}, succeeded=True)
        return r
    parts = [_norm_key(k) for k in combo.split("+") if k.strip()]
    mods, keys = [], []
    for k in parts:
        if k in _MODS:
            mods.append(_MODS[k])
        elif k in _KEYCODES:
            keys.append(_KEYCODES[k])
        else:
            raise ValueError(f"unknown key: {k} (mods: {sorted(_MODS)}; keys: {sorted(_KEYCODES)})")
    if not keys:
        raise ValueError("combo needs at least one non-modifier key")
    _send_keycodes(mods + keys)
    _log_action("key", before, detail={"combo": combo}, succeeded=True)
    return {"sent": combo, "codes": mods + keys}


# ---------- 🚀 ONE CALL = A WHOLE GUI SEQUENCE ----------
@app.post("/gui/batch", dependencies=[Depends(auth)])
def gui_batch(body: dict):
    """Run a list of GUI actions in ONE round trip.

    {"stop_on_error": true, "steps": [
        {"op":"click","x":120,"y":40},                  # slow click (default)
        {"op":"click","x":120,"y":40,"safe":true},      # dock-proof
        {"op":"move","x":900,"y":500},
        {"op":"key","combo":"ctrl+w"},
        {"op":"type","text":"hello"},
        {"op":"scroll","dy":-5},                        # negative = down
        {"op":"sleep","s":0.4},
        {"op":"shot","region":"0,0,900,40","format":"jpg"}   # inline verify
    ]}
    Every step returns ok/ms; 'shot' steps return base64 inline.
    RULE: plan the whole sequence, put ONE shot at the end. Not one shot per step.
    """
    steps = body.get("steps") or []
    if not isinstance(steps, list) or not steps:
        raise HTTPException(400, 'need {"steps": [...]} — see endpoint docstring')
    stop = bool(body.get("stop_on_error", True))
    t0, out = time.time(), []
    epoch=COMPANION.epoch
    for i, st in enumerate(steps):
        if COMPANION.held or epoch!=COMPANION.epoch: raise HTTPException(409,"Batch paused locally")
        op = str(st.get("op", "")).lower()
        t = time.time()
        try:
            if op == "move":
                r = _p_move(int(st["x"]), int(st["y"]))
            elif op == "click":
                x, y = int(st["x"]), int(st["y"])
                if st.get("safe"):
                    r = _safe_click(x, y)
                elif st.get("slow", True):
                    r = _slow_click(x, y)
                else:
                    r = _p_burst_click(x, y)
            elif op in ("key", "keys"):
                _pin_window(st.get("window"), st.get("handle"))
                r = _key_combo(str(st["combo"]))
            elif op == "rawkeys":
                if _IS_WIN:
                    raise ValueError("rawkeys is Linux-only; use a 'key' step with a named combo")
                codes = str(st.get("codes", "")).split()
                if not codes or not all(re.fullmatch(r"\d+:[01]", c) for c in codes):
                    raise ValueError("codes must look like '29:1 12:1 12:0 29:0'")
                _ydo("key", *codes)
                r = {"sent": codes}
            elif op == "type":
                _pin_window(st.get("window"), st.get("handle"))
                r = _p_type(str(st.get("text", "")))
            elif op == "focus":
                r = _pin_window(st.get("window") or st.get("name"), st.get("handle")) or {}
            elif op == "sleep":
                s = float(st.get("s", 0.4))
                time.sleep(max(0.0, min(s, 30.0)))
                r = {"slept": s}
            elif op == "scroll":
                r = _p_scroll(int(st.get("dy", -1)))
            elif op == "shot":
                o = ShotOpts(**{k: v for k, v in st.items() if k in ShotOpts.model_fields})
                blob, mime, meta = _capture(o)
                import base64 as _b64
                r = {"bytes": len(blob), "mime": mime, "b64": _b64.b64encode(blob).decode(), **meta}
            else:
                raise ValueError(f"unknown op {op!r} (move|click|key|rawkeys|type|focus|sleep|scroll|shot)")
            out.append({"i": i, "op": op, "ok": True, "ms": int((time.time() - t) * 1000), **r})
        except Exception as e:
            out.append({"i": i, "op": op, "ok": False, "ms": int((time.time() - t) * 1000),
                        "error": str(e)})
            if stop:
                break
    return {"steps": out, "ran": len(out), "of": len(steps),
            "ms": int((time.time() - t0) * 1000)}


# ---------- 🦊 FIREFOX VIA MARIONETTE (in-process, no subprocess) ----------
_FF_PORT = int(os.environ.get("FF_MARIONETTE_PORT", "2828"))

_FF_STATE_JS = r"""
const heads=[...document.querySelectorAll('h1,h2,h3')].map(e=>(e.textContent||'').trim()).filter(t=>t&&t.length<90).slice(0,4).join(' | ');
const btns=[...document.querySelectorAll('button,a')].filter(e=>e.offsetParent&&e.offsetHeight>4).map(e=>(e.textContent||'').trim()).filter(t=>t&&t.length<70).slice(0,16).join(', ');
return 'HEADS: '+heads+' || BTNS: '+btns;
"""

_FF_CLICK_JS = r"""
const want = arguments[0];
const els = [...document.querySelectorAll('button,a,div[role=button],[class*=btn]')].filter(e=>e.offsetParent && e.offsetHeight>4);
let b = els.find(e => new RegExp(want,'i').test((e.textContent||'').trim()) && (e.textContent||'').trim().length < 80);
if(!b) return 'NOTFOUND';
const rect = b.getBoundingClientRect();
const cx = rect.left + rect.width/2, cy = rect.top + rect.height/2;
for(const t of ['pointerover','pointermove','pointerdown','mousedown','pointerup','mouseup','click']){
  const Ctor = t.startsWith('pointer') ? PointerEvent : MouseEvent;
  b.dispatchEvent(new Ctor(t,{bubbles:true,cancelable:true,clientX:cx,clientY:cy}));
}
b.click();
return 'CLICKED|'+(b.textContent||'').trim().slice(0,50);
"""


class _Marionette:
    def __init__(self, port: int = _FF_PORT):
        import socket as _socket
        self.s = _socket.create_connection(("127.0.0.1", port), 5)
        self.f = self.s.makefile("rb")
        self._i = 0
        self._recv()                       # greeting

    def _recv(self):
        ln = b""
        while True:
            c = self.f.read(1)
            if not c:
                raise IOError("marionette closed")
            if c == b":":
                break
            ln += c
        return json.loads(self.f.read(int(ln)).decode())

    def cmd(self, name: str, params: dict | None = None):
        self._i += 1
        b = json.dumps([0, self._i, name, params or {}]).encode()
        self.s.sendall(str(len(b)).encode() + b":" + b)
        r = self._recv()
        if len(r) > 2 and r[2]:
            raise RuntimeError(f"marionette {name}: {r[2]}")
        d = r[3] if len(r) > 3 else {}
        return d.get("value", d) if isinstance(d, dict) else d

    def close(self):
        try:
            self.s.close()
        except Exception:
            pass


def _ff() -> _Marionette:
    try:
        mc = _Marionette()
    except OSError as e:
        raise HTTPException(503, f"Marionette not listening on 127.0.0.1:{_FF_PORT} — start "
                                 f"Firefox with --marionette (tools_linux/ff_tabs.py marionette-on). "
                                 f"ISSUES.md #F1/#F2. ({e})")
    try:
        mc.cmd("WebDriver:NewSession", {"capabilities": {}})
    except Exception:
        pass                            # session already exists — fine
    return mc


def _ff_tabs(mc: _Marionette) -> list[dict]:
    tabs = []
    for hid in mc.cmd("WebDriver:GetWindowHandles"):
        mc.cmd("WebDriver:SwitchToWindow", {"handle": hid})
        # NOTE: GetCurrentUrl is unreliable (returns None) — titles only. ISSUES.md #F2
        tabs.append({"id": hid, "title": str(mc.cmd("WebDriver:GetTitle") or "")})
    return tabs


def _ff_target(mc: _Marionette, needle: str | None) -> str:
    """Resolve a tab by id-prefix OR title substring; default = current tab."""
    tabs = _ff_tabs(mc)
    if not needle:
        if not tabs:
            raise HTTPException(404, "no tabs open")
        mc.cmd("WebDriver:SwitchToWindow", {"handle": tabs[0]["id"]})
        return tabs[0]["id"]
    n = needle.lower()
    for t in tabs:
        if t["id"].startswith(needle) or n in t["title"].lower():
            mc.cmd("WebDriver:SwitchToWindow", {"handle": t["id"]})
            return t["id"]
    raise HTTPException(404, f"no tab matches {needle!r}. open tabs: "
                             + ", ".join(t["title"][:40] for t in tabs))


@app.get("/ff/tabs", dependencies=[Depends(auth)])
def ff_tabs_list():
    mc = _ff()
    try:
        return {"tabs": _ff_tabs(mc), "count": len(_ff_tabs(mc))}
    finally:
        mc.close()


@app.post("/ff/state", dependencies=[Depends(auth)])
def ff_state(body: dict):
    mc = _ff()
    try:
        _ff_target(mc, body.get("tab"))
        return {"state": mc.cmd("WebDriver:ExecuteScript", {"script": _FF_STATE_JS, "args": []})}
    finally:
        mc.close()


@app.post("/ff/js", dependencies=[Depends(auth)])
def ff_js(body: dict):
    """Arbitrary JS in a tab: {"tab": "gmail", "script": "return document.title"}"""
    script = body.get("script")
    if not script:
        raise HTTPException(400, 'need {"script": "return ..."}')
    mc = _ff()
    try:
        _ff_target(mc, body.get("tab"))
        return {"result": mc.cmd("WebDriver:ExecuteScript",
                                 {"script": script, "args": body.get("args") or []})}
    finally:
        mc.close()


@app.post("/ff/click", dependencies=[Depends(auth)])
def ff_click(body: dict):
    """Click by visible TEXT — immune to dock/focus/zoom. {"tab": "...", "text": "Continue"}"""
    text = str(body.get("text") or "")
    if not text:
        raise HTTPException(400, 'need {"text": "button label"}')
    mc = _ff()
    try:
        _ff_target(mc, body.get("tab"))
        r = mc.cmd("WebDriver:ExecuteScript", {"script": _FF_CLICK_JS, "args": [text]})
        if str(r).startswith("NOTFOUND"):
            return {"ok": False, "result": r, "hint": "check /ff/state for real button labels"}
        return {"ok": True, "result": r}
    finally:
        mc.close()


@app.post("/ff/close", dependencies=[Depends(auth)])
def ff_close(body: dict):
    """Close tabs BY TITLE — one call, many tabs. {"tabs": ["Just a moment", "Domain Portfolio"]}
    or {"tab": "<id-prefix|title>"} for a single one. Never closes the last remaining window."""
    needles = body.get("tabs") or ([body["tab"]] if body.get("tab") else [])
    if not needles:
        raise HTTPException(400, 'need {"tabs": ["title substring", ...]}')
    mc = _ff()
    closed, failed = [], []
    try:
        for needle in needles:
            try:
                tabs = _ff_tabs(mc)
                targets = [t for t in tabs
                           if str(t["id"]).startswith(str(needle))
                           or str(needle).lower() in t["title"].lower()]
                if not targets:
                    failed.append({"needle": needle, "why": "no match"})
                    continue
                if len(tabs) - len(targets) < 1:      # keep at least one window
                    targets = targets[:max(1, len(tabs) - 1)]
                for t in targets:
                    mc.cmd("WebDriver:SwitchToWindow", {"handle": t["id"]})
                    mc.cmd("WebDriver:CloseWindow", {})
                    closed.append(t["title"][:60])
            except Exception as e:
                failed.append({"needle": needle, "why": str(e)})
        remaining = [t["title"][:40] for t in _ff_tabs(mc)]
        return {"closed": closed, "failed": failed, "remaining": remaining}
    finally:
        mc.close()


@app.post("/ff/open", dependencies=[Depends(auth)])
def ff_open(body: dict):
    """Open a URL in a new tab: {"url": "https://..."}"""
    url = str(body.get("url") or "")
    if not url:
        raise HTTPException(400, 'need {"url": "..."}')
    mc = _ff()
    try:
        mc.cmd("WebDriver:NewWindow", {"type": "tab"})
        mc.cmd("WebDriver:NavigateTo", {"url": url})
        return {"opened": url, "title": str(mc.cmd("WebDriver:GetTitle") or "")}
    finally:
        mc.close()


# ---------- 🪟 WINDOWS UI AUTOMATION — click by NAME, not pixels ----------
# So an agent can press "OK" without screenshotting the whole screen and
# guessing coordinates. Windows only; /shot + /gui/click stay as the
# fallback for apps that expose no accessibility tree (games, custom UIs).
def _require_uia():
    if not _IS_WIN or not winmod:
        raise HTTPException(400, "This endpoint is Windows-only (UI Automation / "
                                 "window control). On Linux use /ff/* for browsers, "
                                 "or /shot + /gui/click.")


# Request bodies for /ui/* and /win/* are validated (#U2): an unknown key is a
# 422 that names it, instead of being silently dropped while the call quietly
# acts on whatever window happens to be in front. Common spellings of the
# window scope (window / title / title_contains) are all accepted.
class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


_WIN_KEYS = AliasChoices("window", "title", "title_contains")


class UiElementsBody(_Strict):
    window: str | None = Field(None, validation_alias=_WIN_KEYS)
    handle: int | None = None
    max_elements: int = 200
    clickable_only: bool = False


class UiClickBody(_Strict):
    name: str | None = None
    automation_id: str | None = None
    control_type: str | None = None
    window: str | None = Field(None, validation_alias=_WIN_KEYS)
    handle: int | None = None
    index: int | None = None        # pick one when several controls match


class UiSetTextBody(UiClickBody):
    text: str


class WinTargetBody(_Strict):
    name: str | None = Field(None, validation_alias=AliasChoices(
        "name", "window", "title", "title_contains"))
    handle: int | None = None


class WinManageBody(WinTargetBody):
    action: str
    x: int | None = None
    y: int | None = None
    w: int | None = None
    h: int | None = None


class WinTreeBody(_Strict):
    window: str | None = Field(None, validation_alias=_WIN_KEYS)
    handle: int | None = None
    max_elements: int = 400


class WinWaitBody(_Strict):
    window: str | None = Field(None, validation_alias=_WIN_KEYS)
    element: str | None = None
    automation_id: str | None = None
    enabled: bool = False
    timeout: float = 15.0


class WinLaunchBody(_Strict):
    target: str = Field(validation_alias=AliasChoices("target", "path", "app", "command"))
    args: list[str] | str | None = None
    cwd: str | None = None
    window: str | None = Field(None, validation_alias=_WIN_KEYS)
    timeout: float = 20.0


class ClipboardBody(_Strict):
    text: str


@app.post("/ui/elements", dependencies=[Depends(auth)])
def ui_elements(body: UiElementsBody | None = None):
    """List controls of the foreground (or named) window as structured JSON.
    {"window": "Save As", "max_elements": 200, "clickable_only": true}
    (window = title substring; "handle": N also works). A window that is not
    found is an error — it no longer falls back to the foreground window."""
    _require_uia()
    b = body or UiElementsBody()
    try:
        return winmod.ui_elements(window=b.window, max_elements=b.max_elements,
                                  clickable_only=b.clickable_only, handle=b.handle)
    except RuntimeError as e:
        raise HTTPException(500, str(e))


@app.post("/ui/click", dependencies=[Depends(auth)])
def ui_click(body: UiClickBody):
    """Invoke a control by name/automation id — no coordinates.
    {"name": "OK"}  or  {"automation_id": "okButton"}  (+ optional
    "control_type": "Button", "window": "Dialog title", "index": N).
    Several matches -> ok:false + candidates (it no longer clicks the first)."""
    _require_uia()
    before = _fg_window()
    label = body.name or body.automation_id
    try:
        r = winmod.ui_click(name=body.name, automation_id=body.automation_id,
                            control_type=body.control_type, window=body.window,
                            handle=body.handle, index=body.index)
    except (ValueError, RuntimeError) as e:
        raise HTTPException(400, str(e))
    _log_action("ui_click", before, element=label, control_type=body.control_type,
                found=r.get("ok"), succeeded=r.get("ok"),
                detail={"via": r.get("via"), "why": r.get("why")})
    return r


@app.post("/ui/settext", dependencies=[Depends(auth)])
def ui_settext(body: UiSetTextBody):
    """Type into a named field without clicking it first.
    {"name": "File name:", "text": "report.pdf"} (+ "window", "control_type", "index")"""
    _require_uia()
    before = _fg_window()
    label = body.name or body.automation_id
    try:
        r = winmod.ui_set_text(text=body.text, name=body.name,
                               automation_id=body.automation_id, window=body.window,
                               handle=body.handle, control_type=body.control_type,
                               index=body.index)
    except (ValueError, RuntimeError) as e:
        raise HTTPException(400, str(e))
    _log_action("ui_settext", before, element=label, found=r.get("ok"), succeeded=r.get("ok"))
    return r


# ---------- 🪟 WINDOW ACCESS — list / focus / manage / wait / clipboard ----------
@app.get("/win/list", dependencies=[Depends(auth)])
def win_list(visible_only: bool = True):
    """All open windows: title, process, pid, rect/size, which is focused."""
    _require_uia()
    return winmod.list_windows(visible_only=visible_only)


@app.post("/win/focus", dependencies=[Depends(auth)])
def win_focus(body: WinTargetBody):
    """Bring a window to the front. {"name": "Notepad"} or {"handle": 12345}.
    ok:true only when Windows really made it the foreground window (#F2/#W3);
    otherwise ok:false + the window that still has focus."""
    _require_uia()
    return winmod.focus_window(name=body.name, handle=body.handle)


@app.post("/win/manage", dependencies=[Depends(auth)])
def win_manage(body: WinManageBody):
    """Move/resize/minimize/maximize/restore/close a window.
    {"action":"move","name":"Notepad","x":0,"y":0,"w":900,"h":600}
    action: minimize|maximize|restore|show|hide|close|move|resize."""
    _require_uia()
    return winmod.manage_window(body.action, name=body.name, handle=body.handle,
                                x=body.x, y=body.y, w=body.w, h=body.h)


@app.post("/win/tree", dependencies=[Depends(auth)])
def win_tree(body: WinTreeBody | None = None):
    """Full accessibility tree of a window as structured JSON — read this
    instead of a screenshot. {"window": "Save As", "max_elements": 400}."""
    _require_uia()
    b = body or WinTreeBody()
    try:
        return winmod.ui_elements(window=b.window, max_elements=b.max_elements,
                                  clickable_only=False, handle=b.handle)
    except RuntimeError as e:
        raise HTTPException(500, str(e))


@app.post("/win/wait", dependencies=[Depends(auth)])
def win_wait(body: WinWaitBody):
    """Wait for a window or an element. {"window":"Save As","timeout":15} or
    {"element":"OK","enabled":true,"window":"Save As","timeout":10}.
    Failures say whether the WINDOW or the ELEMENT was missing (#X1)."""
    _require_uia()
    if body.element or body.automation_id:
        try:
            return winmod.wait_for_element(name=body.element, automation_id=body.automation_id,
                                           window=body.window, enabled=body.enabled,
                                           timeout=body.timeout)
        except RuntimeError as e:
            raise HTTPException(500, str(e))
    if body.window:
        return winmod.wait_for_window(body.window, timeout=body.timeout)
    raise HTTPException(400, 'need {"window": ...} or {"element": ...}')


@app.post("/win/launch", dependencies=[Depends(auth)])
def win_launch(body: WinLaunchBody):
    """Launch an app and wait for its window.
    {"target":"notepad","window":"Notepad","timeout":20}  (+ "args": [...], "cwd").
    A startup crash returns ok:false + exit_code + output_tail + log (#PYW1)."""
    _require_uia()
    args = [body.args] if isinstance(body.args, str) else body.args
    return winmod.launch_and_wait(body.target, window=body.window, timeout=body.timeout,
                                  args=args, cwd=body.cwd)


@app.post("/win/shot", dependencies=[Depends(auth)])
def win_shot(body: WinTargetBody):
    """Screenshot ONE window (base64), not the whole screen.
    {"name":"Notepad"} or {"handle":12345}. (POST /shot {"window": ...} crops
    without changing focus.)"""
    _require_uia()
    dest = Path(tempfile.gettempdir()) / f"winshot_{int(time.time()*1000)}.png"
    r = winmod.screenshot_window(dest, name=body.name, handle=body.handle)
    if not r.get("ok"):
        return r
    import base64 as _b64
    blob = dest.read_bytes()
    _remember_shot(blob)
    out = {k: v for k, v in r.items() if k != "path"}
    return out | {"bytes": len(blob), "mime": "image/png", "b64": _b64.b64encode(blob).decode()}


@app.get("/clipboard", dependencies=[Depends(auth)])
def clipboard_read():
    """Read the clipboard text."""
    _require_uia()
    try:
        return {"ok": True, "text": winmod.clipboard_get()}
    except RuntimeError as e:
        return {"ok": False, "text": "", "why": str(e)}


@app.post("/clipboard", dependencies=[Depends(auth)])
def clipboard_write(body: ClipboardBody):
    """Set the clipboard text. {"text": "..."} — verified by reading it back."""
    _require_uia()
    ok = winmod.copy_to_clipboard(body.text)
    if not ok:
        return {"ok": False, "why": "Windows refused the clipboard write (held by another app?)"}
    try:
        verified = winmod.clipboard_get() == body.text
    except RuntimeError:
        verified = None
    return {"ok": True, "verified": verified}


# ---------- 🧠 RECALL STORE — the agent's memory of past interactions ----------
# A local SQLite history (NOT machine learning): the bridge records every GUI
# and UIA action; the agent queries it to recall where a control was and
# whether an action worked last time, then does its own learning from that.
@app.post("/mem/log", dependencies=[Depends(auth)])
def mem_log(body: dict):
    """Append an interaction the agent wants remembered.
    {"action":"click","window":"Save As","element":"OK","succeeded":true}"""
    if not ilog:
        raise HTTPException(500, "interaction log unavailable")
    action = str(body.get("action") or "").strip()
    if not action:
        raise HTTPException(400, 'need {"action": "..."}')
    return ilog.record(action, window=body.get("window"), element=body.get("element"),
                       control_type=body.get("control_type"), coords=body.get("coords"),
                       found=body.get("found"), succeeded=body.get("succeeded"),
                       window_changed=body.get("window_changed"),
                       detail=body.get("detail"))


@app.get("/mem/query", dependencies=[Depends(auth)])
def mem_query(window: str | None = None, element: str | None = None,
              action: str | None = None, limit: int = 100):
    """Recall past interactions, e.g. ?window=Save As&element=OK — tells the
    agent where the OK button was and whether clicking it worked before."""
    if not ilog:
        raise HTTPException(500, "interaction log unavailable")
    return {"interactions": ilog.query(window=window, element=element,
                                       action=action, limit=limit)}


@app.get("/mem/summary", dependencies=[Depends(auth)])
def mem_summary(window: str | None = None, limit: int = 50):
    """Per element+window success rate: 'did clicking this usually work?'."""
    if not ilog:
        raise HTTPException(500, "interaction log unavailable")
    return {"summary": ilog.success_summary(window=window, limit=limit)}


# ---------- 🟢 LIVE ACTIVITY — 'is the agent doing something right now?' ----------
@app.get("/activity", dependencies=[Depends(auth)])
def activity(window_s: float = 3.0):
    """Active = a request is running now, or an action happened within the
    last `window_s` seconds. Powers the dashboard and the desktop character."""
    age = time.time() - (LAST_ACTION["ts"] or 0)
    busy = BUSY["n"]
    return {"active": busy > 0 or (LAST_ACTION["ts"] > 0 and age <= window_s),
            "busy": busy, "last_action": LAST_ACTION["action"],
            "last_target": LAST_ACTION["target"],
            "age_s": round(age, 2) if LAST_ACTION["ts"] else None,
            "last_shot_ts": LAST_SHOT["ts"] or None}


@app.get("/activity/feed", dependencies=[Depends(auth)])
def activity_feed(after: int = 0, limit: int = 60):
    """What the agent did, newest last: [{id, ts, kind, text, status, ok, ms}].
    Poll with ?after=<last id> to get only new events."""
    with _ACT_LOCK:
        items = [dict(e) for e in ACTIVITY if e["id"] > after]
    return {"events": items[-max(1, min(limit, 300)):], "busy": BUSY["n"]}


@app.get("/shot/last", dependencies=[Depends(auth)])
def shot_last():
    """Thumbnail (PNG) of the most recent screenshot the agent took."""
    if not LAST_SHOT["png"]:
        raise HTTPException(404, "no screenshot taken yet")
    return Response(content=LAST_SHOT["png"], media_type="image/png",
                    headers={"Cache-Control": "no-store",
                             "X-Shot-Ts": str(LAST_SHOT["ts"])})


@app.get("/setup/overlay", dependencies=[Depends(auth)])
def overlay_get():
    """Is the floating desktop indicator enabled? (default on).
    The professional build has no companion: it always reports disabled and
    never touches the flag the standard build reads."""
    if _PRO_BUILD:
        return {"enabled": False, "pro": True}
    return {"enabled": not _OVERLAY_OFF_FLAG.exists()}


@app.post("/setup/overlay", dependencies=[Depends(auth)])
def overlay_set(body: dict):
    """Turn the floating desktop indicator on/off. {"enabled": false} hides it."""
    if _PRO_BUILD:
        return {"enabled": False, "pro": True}   # no companion; leave the flag alone
    enabled = bool(body.get("enabled", True))
    try:
        if enabled:
            _OVERLAY_OFF_FLAG.unlink(missing_ok=True)
        else:
            _OVERLAY_OFF_FLAG.parent.mkdir(parents=True, exist_ok=True)
            _OVERLAY_OFF_FLAG.write_text("off", encoding="utf-8")
    except Exception as e:
        raise HTTPException(500, f"could not update overlay flag: {e}")
    return {"enabled": enabled}


# ---------- ♻ SELF-UPDATE (#KILL1) ----------
# Why this is not just "taskkill then start": the exe that serves these requests
# cannot replace itself. Three failure modes, proved the hard way:
#   1. any launcher started from /run is a CHILD of this process, so taskkill /T
#      takes it down mid-script;
#   2. the running image is locked, so a copy issued before the kill silently
#      fails and the relaunch starts the OLD build (looks like success);
#   3. port 8765 decides who owns the tunnel, so a surviving instance keeps the
#      URL while the new build sits on 8766 with no tunnel.
# The fix is to hand the work to a process we do not own: a .cmd written to
# %TEMP% and launched through WMI (Win32_Process.Create), which re-parents it to
# WmiPrvSE so killing this process tree cannot touch it. It then waits, kills
# us, copies to a FRESH filename (never the locked one), and starts that.

class UpdateBody(BaseModel):
    url: str | None = None          # optional download URL; default = latest release
    restart: bool = True            # False = swap the file but leave this process up
    verify_sha256: str | None = None


_UPDATE_SCRIPT = r"""@echo off
setlocal
set LOG=%~dp0ab_update.log
echo ===== update start %DATE% %TIME% > "%LOG%"
set "OLD={old}"
set "NEW={new}"
set "SRC={src}"
set "PID_={pid}"
if not exist "%SRC%" ( echo ERROR source missing >> "%LOG%" & exit /b 1 )
for /f "tokens=*" %%i in ('dir /b /o:n "%SRC%"') do set "SIZECHK=%%~zi"
echo waiting for parent %PID_% to exit >> "%LOG%"
set /a n=0
:waitloop
set /a n+=1
tasklist /FI "PID eq %PID_%" /NH 2>nul | findstr /I "%PID_%" >nul
if not errorlevel 1 (
  if %n% lss 45 ( timeout /t 2 /nobreak >nul & goto waitloop )
  echo parent still alive after 90s, killing >> "%LOG%"
)
taskkill /PID %PID_% /F /T >> "%LOG%" 2>&1
timeout /t 3 /nobreak >nul
echo copying to fresh name >> "%LOG%"
set /a n=0
:copyloop
set /a n+=1
copy /Y "%SRC%" "%NEW%" >> "%LOG%" 2>&1
if errorlevel 1 (
  if %n% lss 20 ( timeout /t 2 /nobreak >nul & goto copyloop )
  echo COPY FAILED after %n% attempts >> "%LOG%"
  exit /b 2
)
echo copy ok after %n% attempts >> "%LOG%"
for %%A in ("%NEW%") do echo new size %%~zA >> "%LOG%"
timeout /t 1 /nobreak >nul
echo launching %NEW% >> "%LOG%"
start "" "%NEW%"
echo ===== update done %DATE% %TIME% >> "%LOG%"
"""    

_UPDATE_LOG = Path(tempfile.gettempdir()) / "ab_update.log"


@app.post("/self-update", dependencies=[Depends(auth)])
def self_update(body: UpdateBody):
    """Download a new build and restart into it without stranding the session.

    The swap runs in a detached .cmd (see the block comment): it survives this
    process being killed, copies to a NEW filename, and launches that. Poll
    /health afterwards — a new tunnel URL appears, which is expected because the
    tunnel belongs to the process.

    Body: {"url": "https://…/agent_bridge.exe", "restart": true}
    """
    if not _IS_WIN:
        raise HTTPException(400, "self-update is Windows-only for now")
    import urllib.request
    url = body.url or "https://github.com/cid0980/agent_bridge/releases/latest/download/agent_bridge.exe"
    tmp = Path(tempfile.gettempdir())
    src = tmp / f"ab_update_{int(time.time())}.exe"
    try:
        with urllib.request.urlopen(url, timeout=180) as r, open(src, "wb") as f:
            shutil.copyfileobj(r, f)
    except Exception as e:
        raise HTTPException(502, f"download failed: {e}")
    size = src.stat().st_size
    if size < 10 * 2 ** 20:
        src.unlink(missing_ok=True)
        raise HTTPException(502, f"downloaded file too small ({size} bytes) — not a build")
    if body.verify_sha256:
        import hashlib
        h = hashlib.sha256(src.read_bytes()).hexdigest()
        if h.lower() != body.verify_sha256.lower():
            src.unlink(missing_ok=True)
            raise HTTPException(409, f"sha256 mismatch: got {h}")
    old = Path(sys.executable) if getattr(sys, "frozen", False) else Path.cwd() / "bridge_v3.py"
    new = old.with_name(f"{old.stem}_v{int(time.time())}{old.suffix}")
    cmd_path = tmp / "ab_update.cmd"
    cmd_path.write_text(_UPDATE_SCRIPT.format(old=old, new=new, src=src, pid=os.getpid()),
                        encoding="utf-8")
    launched = False
    why = ""
    if not body.restart:
        return {"ok": True, "downloaded": str(src), "bytes": size,
                "old": str(old), "new": str(new), "restart": False,
                "note": "restart=false — file verified and kept, nothing was replaced"}
    try:
        # WMI Create re-parents the process to WmiPrvSE.exe, so it is NOT a
        # descendant of this one and survives our process tree being killed.
        ps = (f'Invoke-CimMethod -ClassName Win32_Process -MethodName Create '
              f'-Arguments @{{CommandLine=\'cmd.exe /c ""{cmd_path}""\'}} | '
              f'Select-Object -ExpandProperty ProcessId')
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                           capture_output=True, text=True, timeout=25)
        launched = r.returncode == 0
        why = (r.stdout or "").strip()[:200] or (r.stderr or "").strip()[:200]
    except Exception as e:
        why = str(e)[:200]
    if not launched:
        # fall back to a detached direct spawn; worse isolation, still correct order
        try:
            subprocess.Popen(["cmd.exe", "/c", str(cmd_path)],
                             creationflags=0x00000008 | 0x00000200,  # DETACHED|NEW_GROUP
                             close_fds=True)
            launched = True
            why = "WMI unavailable; used detached spawn"
        except Exception as e:
            raise HTTPException(500, f"could not launch updater: {e}")
    return {"ok": True, "downloaded": str(src), "bytes": size,
            "old": str(old), "new": str(new), "updater": str(cmd_path),
            "log": str(_UPDATE_LOG), "launched": launched, "detail": why,
            "note": "this process will exit in a few seconds; a NEW tunnel URL "
                    "will appear because the tunnel belongs to the process"}


@app.get("/self-update/log", dependencies=[Depends(auth)])
def self_update_log():
    """Tail of the last self-update attempt (survives the restart)."""
    p = _UPDATE_LOG
    if not p.exists():
        return {"exists": False, "log": ""}
    return {"exists": True, "path": str(p),
            "log": p.read_text(encoding="utf-8", errors="replace")[-4000:]}


# ---------- 🖥 LOCAL WEB DASHBOARD (the user-friendly UI) ----------
from fastapi.responses import HTMLResponse, RedirectResponse  # noqa: E402
try:
    import dashboard as _dashboard
except Exception as _dexc:  # pragma: no cover
    print(f"[warn] dashboard import failed: {_dexc}")
    _dashboard = None


@app.get("/", include_in_schema=False)
def _root():
    return RedirectResponse(url="/ui")


@app.get("/ui", include_in_schema=False)
def dashboard_page():
    """The dashboard HTML (no token in the URL path). The page reads the token
    from its URL #fragment, which the browser never sends to the server."""
    if not _dashboard:
        return HTMLResponse("<h1>dashboard unavailable</h1>", status_code=500)
    return HTMLResponse(_dashboard.HTML)


# ---------- 🛡 BLAST RADIUS GUARD ----------
# We killed our own tunnel once with a broad pkill (ISSUES.md #S6).
# These commands are refused unless force=true.
_GUARD_CRITICAL = ("cloudflared", "agent-tunnel", "agent-bridge", "bridge_v3",
                   "launcher_win")
# Linux verbs + Windows verbs (taskkill, Stop-Process, Stop-Service, tskill).
_GUARD_VERB = re.compile(
    r"(?i)(\b(pkill|killall|kill|systemctl|systemd-run|sudo\s+kill|xkill"
    r"|taskkill|tskill|pskill|stop-process|stop-service|spps|wmic|invoke-cimmethod"
    r"|remove-ciminstance|terminate(process)?)\b|\.kill\s*\(|\.terminate\s*\()")
# Ways to name a target the guard can't read: wildcards, variables,
# concatenation, string formatting, encoded/evaluated code, cmd %vars%,
# PowerShell backtick escapes, pipelines from Get-Process/Get-CimInstance.
_GUARD_INDIRECT = re.compile(
    r"(?i)[*?]|\$|%[a-z_][a-z0-9_]*%|`|\+\s*['\"]|['\"]\s*\+|-join\b|-f\b|-replace\b"
    r"|\biex\b|invoke-expression|frombase64string|-e(nc(odedcommand)?)?\s|\bget-process\b|"
    r"\bgps\b|\bps\b\s|get-ciminstance|get-wmiobject|\bgwmi\b|\bxargs\b|\bpgrep\b|/fi\b")


def _protected_pids() -> dict[int, str]:
    """PIDs that must survive: this bridge, its parents (the exe launcher) and
    every cloudflared. Read live from the process table, not from the command."""
    out: dict[int, str] = {os.getpid(): "this bridge"}
    try:
        import psutil
        me = psutil.Process(os.getpid())
        for p in me.parents()[:3]:
            out.setdefault(p.pid, f"bridge parent ({p.name()})")
        for p in psutil.process_iter(["name"]):
            if "cloudflared" in (p.info.get("name") or "").lower():
                out[p.pid] = "cloudflared (the tunnel)"
    except Exception:
        out.setdefault(os.getppid(), "bridge parent")
    return out


def _blast_guard(cmd: str) -> str | None:
    """A TRIPWIRE against the agent cutting its own connection by mistake —
    NOT a security boundary: anyone with the token has a full shell and can
    always get around a text filter (#G1). It refuses, unless force=true:
      * a kill/stop verb plus a bridge/tunnel name,
      * a kill/stop verb plus the live PID of the bridge, its launcher or
        cloudflared,
      * a kill/stop verb whose target it can't read (wildcard, $variable,
        concatenation, Get-Process pipeline, encoded command, ...)."""
    if not cmd or not _GUARD_VERB.search(cmd):
        return None
    low = cmd.lower()
    hits = [n for n in _GUARD_CRITICAL if n in low]
    tail = (" — that severs the agent's only connection (ISSUES.md #S6). Use /safe-kill for "
            "app cleanup. Pass force=true if you truly mean it.")
    if hits:
        return "⛔ REFUSED: this command can kill the bridge or the tunnel (" + \
            ", ".join(hits) + ")" + tail
    prot = _protected_pids()
    pid_hits = [f"{n} = {prot[int(n)]}" for n in re.findall(r"\b\d{2,7}\b", cmd)
                if int(n) in prot]
    if pid_hits:
        return "⛔ REFUSED: this command names a protected process (PID " + \
            "; ".join(pid_hits) + ")" + tail
    m = _GUARD_INDIRECT.search(cmd)
    if m:
        return ("⛔ REFUSED: this command stops/kills processes, but its target is not spelled "
                f"out (found {m.group(0).strip()!r}: wildcard / variable / pipeline), so the "
                "guard can't tell whether it hits the tunnel — `Get-Process cloud* | "
                "Stop-Process` would. Name the process or PID literally, use /safe-kill, or "
                "pass force=true if you checked.")
    return None


@app.post("/safe-kill", dependencies=[Depends(auth)])
def safe_kill(body: dict):
    """Kill an APP by name, refusing anything that carries the bridge/tunnel."""
    name = str(body.get("name") or "").strip()
    if not name:
        raise HTTPException(400, 'need {"name": "firefox"}')
    if any(n in name.lower() for n in _GUARD_CRITICAL):
        raise HTTPException(403, f"{name!r} is critical to the remote session — refusing.")
    if re.search(r"[*?%$]", name):           # taskkill /IM cloud* would hit the tunnel (#G1)
        raise HTTPException(400, f"{name!r}: wildcards are not allowed — give the exact name")
    try:                                      # check what the name resolves to, live
        import psutil
        want = name.lower()
        want_exe = want if want.endswith(".exe") else want + ".exe"
        prot = _protected_pids()
        bad = [f"{p.pid} ({prot[p.pid]})" for p in psutil.process_iter(["name"])
               if p.pid in prot and (p.info.get("name") or "").lower() in (want, want_exe)]
        if bad:
            raise HTTPException(403, f"{name!r} matches a protected process: " + ", ".join(bad))
    except ImportError:
        pass
    if _IS_WIN and winmod:
        return winmod.kill_app(name)
    r = subprocess.run(["pkill", "-x", name], capture_output=True, text=True, timeout=10)
    alive = subprocess.run(["pgrep", "-x", name], capture_output=True, text=True, timeout=10)
    return {"killed": name, "rc": r.returncode,
            "still_running": bool(alive.stdout.strip()),
            "stderr": r.stderr.strip()[:200]}


# ---------- 🩺 ONE-CALL STATUS ----------
STARTED = time.time()
BRIDGE_VERSION = "4.0.0"


def _tunnel_info() -> dict:
    """Current + previous tunnel URLs (the launcher records every URL it gets).
    A quick-tunnel URL changes on every restart — agents should re-read it here
    after a reconnect instead of trusting a cached one (#S3)."""
    if not (_IS_WIN and winmod):
        return {}
    try:
        hist = json.loads((winmod.APP_DIR / "tunnel_history.json").read_text(encoding="utf-8"))
    except Exception:
        return {}
    if not isinstance(hist, list) or not hist:
        return {}
    cur = hist[-1]
    info = {"tunnel_since": cur.get("at"), "tunnel_history": hist[-5:]}
    if len(hist) > 1:
        info["previous_tunnel_url"] = hist[-2].get("url")
        info["tunnel_changed"] = hist[-2].get("url") != cur.get("url")
    return info


def _tunnel_url() -> str | None:
    if _IS_WIN and winmod:
        return winmod.tunnel_url()   # launcher writes the live URL to a file
    try:
        r = subprocess.run(["journalctl", "--user", "-u", "agent-tunnel", "-n", "200", "--no-pager"],
                           capture_output=True, text=True, timeout=5)
        found = re.findall(r"https://[a-z0-9-]+\.trycloudflare\.com", r.stdout or "")
        return found[-1] if found else None
    except Exception:
        return None


@app.get("/status", dependencies=[Depends(auth)])
def status():
    """Everything about the box in ONE call — use this first after a reconnect."""
    session = (os.environ.get("SESSIONNAME") if _IS_WIN
               else os.environ.get("XDG_SESSION_TYPE")) or None
    if _IS_WIN and not session:      # no SESSIONNAME (service / some elevated starts)
        try:
            import ctypes
            sid = ctypes.c_ulong()
            if ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(sid)):
                session = ("services (session 0 — no desktop: GUI calls won't work)"
                           if sid.value == 0 else f"session {sid.value}")
        except Exception:
            pass
    # Which port are we ACTUALLY bound to, and does a public URL exist? (#PORT1)
    # A second instance used to start on the next free port with no tunnel while
    # the dashboard still said "online" — the wrong process got debugged for an
    # hour. Report the truth so the mismatch is visible at a glance.
    try:
        bound_port = _BOUND_PORT if "_BOUND_PORT" in globals() else PORT
    except Exception:
        bound_port = PORT
    public_url = None
    try:
        p = Path(os.environ.get("APPDATA", str(Path.home()))) / "agent-bridge" / "tunnel.url"
        if p.exists():
            public_url = p.read_text(encoding="utf-8", errors="replace").strip() or None
    except Exception:
        pass
    out: dict = {"version": BRIDGE_VERSION, "uptime_s": int(time.time() - STARTED),
                 "pid": os.getpid(), "session": session,
                 "port": bound_port, "public_url": public_url,
                 # a bridge with no tunnel row is NOT "online" to the outside world
                 "tunnel": bool(public_url),
                 "wayland": _is_wayland(), "hot_tools": list(_HOT_TOOLS),
                 "busy": BUSY["n"],
                 "logs": {"audit": str(AUDIT_LOG), "errors": str(ERRORS_LOG),
                          "bridge": os.environ.get("BRIDGE_LOG_FILE")},
                 "recent_errors": len(RECENT_ERRORS),
                 "security": {"bad_tokens": _auth_summary(),
                              "hot_tools_rejected": _HOT_REJECTED,
                              "hot_tools_enabled": _hot_enabled()}}
    try:
        import psutil
        out["rss_mb"] = round(psutil.Process(os.getpid()).memory_info().rss / 2 ** 20, 1)
    except Exception:
        pass

    def _probe(key, fn):
        try:
            out[key] = fn()
        except Exception as e:
            out[key] = f"ERR: {type(e).__name__}: {e}"

    out["platform"] = "windows" if _IS_WIN else platform.system().lower()
    if _IS_WIN and winmod:
        out["admin"] = winmod.is_admin()
    _probe("tunnel_url", _tunnel_url)
    out.update(_tunnel_info())
    if _IS_WIN:
        out["ydotoold"] = "n/a (Windows uses SendInput)"
        _probe("firefox", lambda: winmod.proc_running("firefox.exe"))
    else:
        _probe("ydotoold", lambda: subprocess.run(["pgrep", "-x", "ydotoold"],
                                                  capture_output=True, timeout=3).returncode == 0)
        _probe("firefox", lambda: subprocess.run(["pgrep", "-x", "firefox"],
                                                 capture_output=True, timeout=3).returncode == 0)
    _probe("disk_free_gb", lambda: round(shutil.disk_usage(str(Path.home())).free / 2 ** 30, 1))

    def _ff_count():
        mc = _ff()
        try:
            tabs = _ff_tabs(mc)
            return {"count": len(tabs), "titles": [t["title"][:45] for t in tabs]}
        finally:
            mc.close()
    _probe("ff_tabs", _ff_count)
    out["jobs_running"] = sum(1 for j in JOBS.values() if j["proc"].poll() is None)
    return out


# ======================================================================
# 📦 SELF-INSTALL — agent installs what it needs, as a background job
# ======================================================================
class InstallBody(BaseModel):
    package: str
    manager: str = "pip"   # Linux: pip | apt | snap   Windows: winget | pip


@app.post("/install", dependencies=[Depends(auth)])
def install_pkg(body: InstallBody):
    import sys
    pkg = body.package.strip()
    if not pkg:
        raise HTTPException(400, "empty package")
    if _IS_WIN and winmod:
        # apt/snap have no Windows equivalent -> winget; pip only outside the exe.
        try:
            cmd = winmod.install_cmd(pkg, body.manager)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return jobs_start(JobStart(command=cmd)) | {
            "note": "winget background job — poll it. winget elevates on its own "
                    "when the package needs admin."}
    if body.manager == "pip":
        cmd = f"{sys.executable} -m pip install {pkg}"
    elif body.manager == "apt":
        cmd = f"sudo -n apt-get install -y {pkg} || echo NEEDS_SUDO_PASSWORD"
    elif body.manager == "snap":
        cmd = f"sudo -n snap install {pkg} || echo NEEDS_SUDO_PASSWORD"
    else:
        raise HTTPException(400, "manager must be pip | apt | snap")
    return jobs_start(JobStart(command=cmd)) | {
        "note": "it's a background job — poll it. If output says NEEDS_SUDO_PASSWORD, "
                "run it in /shell/run and answer via /shell/type"}


# ======================================================================
# 🧠 HOT-LOAD TOOLS — agent writes NEW endpoints into the running bridge
#    POST /tools/add {"name":"clean_tmp","code":"def run(p):\n    ..."}
#    code must define run(params: dict) — params = JSON body or query args
# ======================================================================
_HOT_TOOLS: dict[str, dict] = {}


class ToolAdd(BaseModel):
    name: str
    code: str
    method: str = "POST"   # POST or GET


def _make_handler(fn):
    async def handler(request: Request):
        params = dict(request.query_params)
        if request.method in ("POST", "PUT", "PATCH"):
            try:
                params.update(await request.json())
            except Exception:
                pass
        try:
            result = fn(params)
            if asyncio.iscoroutine(result):
                result = await result
            return {"result": result}
        except Exception as exc:
            raise HTTPException(500, f"tool error: {exc}")
    handler.__name__ = "hot_tool"
    return handler


# hot_tools.json is exec'd at every start, so a file planted there (it used to
# be one /files/upload away) ran silently with the bridge's rights (#HT1).
# Now every entry carries an HMAC made with hot_tools.key, which only
# /tools/add writes; uploads can't touch either file (_protected_dirs), entries
# without a valid signature are NOT run, and every load is in the audit log.
# Turn the feature off entirely with BRIDGE_HOT_TOOLS=0.
HOT_TOOLS_KEY = STATE_DIR / "hot_tools.key"
_HOT_REJECTED: dict[str, str] = {}


def _hot_enabled() -> bool:
    return os.environ.get("BRIDGE_HOT_TOOLS", "1").strip().lower() not in ("0", "off", "no", "false")


def _hot_key() -> bytes:
    try:
        k = HOT_TOOLS_KEY.read_text(encoding="ascii").strip()
        if len(k) >= 32:
            return k.encode()
    except FileNotFoundError:
        pass
    k = secrets.token_hex(32)
    HOT_TOOLS_KEY.write_text(k, encoding="ascii")
    try:
        os.chmod(HOT_TOOLS_KEY, 0o600)
    except Exception:
        pass
    return k.encode()


def _hot_sig(name: str, method: str, code: str) -> str:
    msg = f"{name}\0{method.upper()}\0{code}".encode("utf-8")
    return hmac.new(_hot_key(), msg, hashlib.sha256).hexdigest()


def _sha(code: str) -> str:
    return hashlib.sha256(code.encode("utf-8")).hexdigest()[:16]


def _save_hot_tools() -> None:
    data = {n: {**spec, "sig": _hot_sig(n, spec["method"], spec["code"])}
            for n, spec in _HOT_TOOLS.items()}
    HOT_TOOLS_FILE.write_text(json.dumps(data, indent=1))


def _register_tool(name: str, code: str, method: str, persist: bool = True) -> str:
    import textwrap
    g: dict = {}
    exec(textwrap.dedent(code), g)
    fn = g.get("run")
    if not callable(fn):
        raise HTTPException(400, "code must define: def run(params: dict)")
    path = f"/tools/{name}"
    app.routes[:] = [r for r in app.routes if getattr(r, "path", None) != path]
    app.add_api_route(path, _make_handler(fn), methods=[method.upper()],
                      dependencies=[Depends(auth)])
    _HOT_TOOLS[name] = {"code": code, "method": method.upper()}
    if persist:
        _save_hot_tools()
    return path


@app.post("/tools/add", dependencies=[Depends(auth)])
def tools_add(body: ToolAdd):
    if not _hot_enabled():
        raise HTTPException(403, "hot tools are turned off on this PC (BRIDGE_HOT_TOOLS=0)")
    if not re.fullmatch(r"[a-zA-Z0-9_\-]+", body.name):
        raise HTTPException(400, "name: letters, digits, _ - only")
    if body.method.upper() not in ("GET", "POST"):
        raise HTTPException(400, "method: GET or POST")
    added = _register_tool(body.name, body.code, body.method)
    _audit_write(f"{_ts()} [hot-tool] ADDED {body.name} method={body.method.upper()} "
                 f"code_sha256={_sha(body.code)} chars={len(body.code)} "
                 f"(runs now and at every start)", sync=True)
    return {"added": added, "code_sha256": _sha(body.code),
            "call": f"{body.method.upper()} /tools/{body.name} (token header)"}


@app.get("/tools", dependencies=[Depends(auth)])
def tools_list():
    return {"hot_tools": list(_HOT_TOOLS), "enabled": _hot_enabled(),
            "rejected_at_start": _HOT_REJECTED,
            "file": str(HOT_TOOLS_FILE)}


@app.post("/tools/remove", dependencies=[Depends(auth)])
def tools_remove(body: ShellNew):   # reuse {session} shape: session=name
    name = body.session
    _HOT_TOOLS.pop(name, None)
    _save_hot_tools()
    _audit_write(f"{_ts()} [hot-tool] REMOVED {name}", sync=True)
    path = f"/tools/{name}"
    app.routes[:] = [r for r in app.routes if getattr(r, "path", None) != path]
    return {"removed": name}


def _reload_hot_tools():
    """Re-load saved hot tools at start — ONLY entries signed by /tools/add."""
    if not HOT_TOOLS_FILE.exists():
        return
    if not _hot_enabled():
        _audit_write(f"{_ts()} [hot-tool] BOOT hot tools disabled (BRIDGE_HOT_TOOLS=0) — "
                     f"{HOT_TOOLS_FILE} not loaded")
        return
    try:
        saved = json.loads(HOT_TOOLS_FILE.read_text())
        if not isinstance(saved, dict):
            raise ValueError("not a JSON object")
    except Exception as exc:
        _audit_write(f"{_ts()} [hot-tool] BOOT {HOT_TOOLS_FILE} unreadable ({exc}) — nothing loaded")
        return
    for name, spec in saved.items():
        try:
            code, method = str(spec["code"]), str(spec.get("method", "POST")).upper()
            if not re.fullmatch(r"[a-zA-Z0-9_\-]+", str(name)) or method not in ("GET", "POST"):
                raise ValueError("bad name or method")
            sig = str(spec.get("sig") or "")
            if not sig or not hmac.compare_digest(sig, _hot_sig(name, method, code)):
                why = "no signature" if not sig else "signature does not match"
                _HOT_REJECTED[name] = why
                _audit_write(f"{_ts()} [hot-tool] BOOT REJECTED {name} ({why} — NOT run; it was "
                             f"not saved by /tools/add on this PC) code_sha256={_sha(code)}",
                             sync=True)
                log.warning("hot tool %r in %s NOT loaded: %s", name, HOT_TOOLS_FILE, why)
                continue
            _register_tool(name, code, method, persist=False)
            _audit_write(f"{_ts()} [hot-tool] BOOT loaded {name} method={method} "
                         f"code_sha256={_sha(code)}")
        except Exception as exc:
            _HOT_REJECTED[str(name)] = f"failed to load: {exc}"
            _audit_write(f"{_ts()} [hot-tool] BOOT failed {name}: {_one_line(str(exc))}")


_reload_hot_tools()          # survive restarts


# ======================================================================
# cron (from v2) + v1 compat endpoints
# ======================================================================
def _crontab_read() -> str:
    try:
        r = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=15)
    except FileNotFoundError:
        raise HTTPException(500, "cron not installed: sudo apt install cron")
    return r.stdout or ""


def _crontab_write(tab: str) -> None:
    r = subprocess.run(["crontab", "-"], input=tab, capture_output=True, text=True, timeout=15)
    if r.returncode != 0:
        raise HTTPException(500, f"crontab rejected it: {r.stderr.strip()}")


@app.get("/cron", dependencies=[Depends(auth)])
def cron_list():
    if _IS_WIN and winmod:
        return winmod.cron_list()
    return {"crontab": _crontab_read()}


class CronLine(BaseModel):
    # Linux: pass a raw crontab line. Windows: pass name/schedule/command/time.
    line: str | None = None
    name: str | None = None
    schedule: str | None = None       # MINUTE|HOURLY|DAILY|WEEKLY|ONLOGON|ONSTART
    command: str | None = None
    time: str | None = None           # HH:MM for DAILY/WEEKLY


@app.post("/cron/add", dependencies=[Depends(auth)])
def cron_add(body: CronLine):
    if _IS_WIN and winmod:
        try:
            return winmod.cron_add(name=body.name, schedule=body.schedule or "DAILY",
                                   command=body.command, time_of_day=body.time)
        except (ValueError, RuntimeError) as e:
            raise HTTPException(400, str(e))
    if not body.line:
        raise HTTPException(400, 'need {"line": "<crontab line>"}')
    tab = _crontab_read()
    new = (tab.rstrip("\n") + "\n" if tab.strip() else "") + body.line + "\n"
    _crontab_write(new)
    return {"crontab": _crontab_read()}


@app.post("/cron/remove", dependencies=[Depends(auth)])
def cron_remove(body: CronLine):
    if _IS_WIN and winmod:
        if not body.name:
            raise HTTPException(400, 'need {"name": "<task name>"}')
        try:
            return winmod.cron_remove(body.name)
        except (ValueError, RuntimeError) as e:
            raise HTTPException(400, str(e))
    if not body.line:
        raise HTTPException(400, 'need {"line": "<substring to remove>"}')
    kept = [l for l in _crontab_read().splitlines() if body.line not in l]
    _crontab_write("\n".join(kept) + "\n")
    return {"crontab": _crontab_read()}


# ---------- 🪟 WINDOWS SETUP — security pages + optional elevated autostart ----------
# These open Settings pages and create a logon task. They NEVER disable or
# bypass Defender, SmartScreen, UAC or any security control.
@app.post("/setup/security", dependencies=[Depends(auth)])
def setup_security(body: dict | None = None):
    """Open the Windows security Settings pages for the user to toggle
    themselves, and return a checklist with the folder path. Changes nothing."""
    if not _IS_WIN or not winmod:
        raise HTTPException(400, "Windows only.")
    which = (body or {}).get("pages")
    return winmod.open_security_pages(which)


@app.post("/setup/autostart", dependencies=[Depends(auth)])
def setup_autostart(body: dict | None = None):
    """Create a logon scheduled task so the bridge starts when the user logs in.
    {"admin": true} runs it with highest privileges (one-time UAC consent, done
    by the user). {"remove": true} deletes the task."""
    if not _IS_WIN or not winmod:
        raise HTTPException(400, "Windows only.")
    b = body or {}
    if b.get("remove"):
        return winmod.remove_run_at_login()
    try:
        return winmod.install_run_at_login(admin=bool(b.get("admin", True)))
    except RuntimeError as e:
        raise HTTPException(400, str(e))


@app.get("/health")
def health():
    # Unauthenticated — keep it minimal. Tool names and shell sessions live
    # behind /status (which requires the token).
    return {"ok": True, "server": "local-system-bridge"}


@app.get("/system-info", dependencies=[Depends(auth)])
def system_info():
    return get_system_info()


@app.get("/list", dependencies=[Depends(auth)])
def ls(path: str = "~"):
    return {"result": list_directory(path)}


def _decode_text(raw: bytes) -> tuple[str, str]:
    """Bytes -> (text, encoding). Honours BOMs — PowerShell's > and Out-File
    write UTF-16, which used to come back as mojibake."""
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw[3:].decode("utf-8", "replace"), "utf-8-sig"
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", "replace"), "utf-16"
    try:
        return raw.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        pass
    if len(raw) > 8 and raw[1::2].count(0) > len(raw) // 4:
        return raw.decode("utf-16-le", "replace"), "utf-16-le"
    return raw.decode("utf-8", "replace"), "utf-8 (with replacements)"


_READ_MAX_BYTES = 100 * 2 ** 20


@app.get("/read", dependencies=[Depends(auth)])
def read(path: str, offset: int = 0, max_chars: int = 20000, tail: int | None = None):
    """Read a text file. Big files come in pages: the reply says total_chars,
    truncated and next_offset (#R1).  ?offset=20000  ?max_chars=100000
    ?tail=5000 (last N chars — handy for logs)."""
    p = Path(path).expanduser()
    if not p.exists():
        return {"result": f"Error: file not found -> {p}", "ok": False}
    if p.is_dir():
        return {"result": f"Error: {p} is a directory. Use /list instead.", "ok": False}
    size = p.stat().st_size
    if size > _READ_MAX_BYTES:
        return {"result": f"Error: {p} is {size} bytes — too big for /read; use "
                          "/files/download or a /jobs command", "ok": False, "total_bytes": size}
    try:
        raw = p.read_bytes()
    except Exception as exc:
        return {"result": f"Error reading {p}: {exc}", "ok": False}
    text, enc = _decode_text(raw)
    total = len(text)
    max_chars = max(1, min(int(max_chars), 2_000_000))
    start = max(0, total - int(tail)) if tail else max(0, min(int(offset), total))
    end = min(total, start + max_chars)
    chunk = text[start:end]
    truncated = start > 0 or end < total
    header = f"# {p} ({total} chars, {len(raw)} bytes, {enc})"
    if truncated:
        header += f" — showing chars {start}..{end}"
    result = f"{header}\n\n{chunk}"
    if end < total:
        result += (f"\n\n… [truncated: {total - end} more chars — "
                   f"GET /read?path=…&offset={end}]")
    return {"result": result, "ok": True, "path": str(p), "content": chunk,
            "encoding": enc, "total_bytes": len(raw), "total_chars": total,
            "offset": start, "returned_chars": len(chunk), "truncated": truncated,
            "next_offset": end if end < total else None}


class RunBody(BaseModel):
    command: str
    cwd: str | None = None
    force: bool = False       # bypass the bridge/tunnel self-kill guard (#S6)
    shell: str = "default"    # default (cmd.exe on Windows, sh on Linux) | powershell | pwsh | bash
    timeout: int = 60         # seconds (max 600; for longer work use /jobs/start)


@app.post("/run", dependencies=[Depends(auth)])
def run(body: RunBody):
    """One-shot command. {"command": "dir", "shell": "cmd"|"powershell"}.
    The DEFAULT shell on Windows is cmd.exe (not PowerShell) — pass
    "shell": "powershell" for PowerShell (#D1). HTTP 200 means the bridge ran
    it; check "exit_code" / "ok" for whether the COMMAND succeeded (#RUN1).
    "result" keeps the old STDOUT/STDERR text for older clients."""
    warn = _blast_guard(body.command)
    if warn and not body.force:
        raise HTTPException(409, warn)
    return _run_structured(body.command, body.cwd, body.shell, body.timeout)


# ======================================================================
if __name__ == "__main__":
    src = "BRIDGE_TOKEN env" if os.environ.get("BRIDGE_TOKEN") else "random per start"
    plat = "Windows" if _IS_WIN else platform.system()
    print("=" * 66)
    print(f"  local-system-bridge v{BRIDGE_VERSION} · god mode ({plat})")
    print(f"  TOKEN ({src}): {TOKEN}")
    print("  shells (multi) · jobs · files · screenshot/shot · cron/schtasks")
    print("  GUI: open/click/click2/safeclick/type/keys · /gui/batch")
    if _IS_WIN:
        print("  UIA: /ui/elements /ui/click /ui/settext  (click by NAME, no pixels)")
    print("  FF : /ff/tabs /ff/click /ff/close /ff/js  (Marionette, no pixels)")
    print("  MEM: /mem/log /mem/query /mem/summary  (local recall store)")
    print("  INFO: /status · /safe-kill · /tools/add")
    print("  UPDATE: POST /self-update  (downloads latest release, swaps to a new")
    print("          filename via a detached updater, relaunches — see #KILL1)")
    if _IS_WIN:
        print("  SETUP: /setup/security /setup/autostart  (opens pages; disables nothing)")
    print("  audit log:", AUDIT_LOG)
    if not _IS_WIN:
        print("  tunnel: cloudflared tunnel --url http://127.0.0.1:8765")
    print("  READ ISSUES.md FIRST — it encodes a full day of debugging pain.")
    print("=" * 66)
    uvicorn.run(app, host=HOST, port=PORT, log_level="warning")
