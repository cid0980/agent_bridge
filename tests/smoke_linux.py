"""Linux smoke test for bridge_v3 (no GUI needed).

    python tests/smoke_linux.py            # bash shell + /run, audit, files, /read
    BRIDGE_SHELL=pwsh python tests/smoke_linux.py   # also drives the PowerShell
                                                    # session code path via pwsh
"""
import json
import os
import sys
import tempfile
from pathlib import Path

HOME = Path(tempfile.mkdtemp(prefix="bridge_home_"))
os.environ["HOME"] = str(HOME)
os.environ["BRIDGE_TOKEN"] = "t0k"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402
import bridge_v3 as b  # noqa: E402

H = {"X-Bridge-Token": "t0k"}
c = TestClient(b.app, raise_server_exceptions=False)
results = []


def check(name, cond, detail=""):
    results.append((name, bool(cond)))
    print(("PASS " if cond else "FAIL ") + name + (f"  -> {detail}" if (detail and not cond) else ""))


ps = b._SHELL_KIND == "powershell"

# --- /run: exit codes are real fields (#RUN1) ---------------------------------
r = c.post("/run", headers=H, json={"command": "echo hi; echo oops >&2; exit 3"}).json()
check("/run exit_code field", r["exit_code"] == 3 and r["ok"] is False and r["stdout"].strip() == "hi"
      and "oops" in r["stderr"] and "(exit code: 3)" in r["result"], r)
r = c.post("/run", headers=H, json={"command": "true"}).json()
check("/run ok on success", r["ok"] is True and r["exit_code"] == 0, r)

if b.shutil.which(b._ps_exe()) or os.path.exists(b._ps_exe()):
    r = c.post("/run", headers=H, json={"shell": "powershell", "command":
               "$x = @(1,2,3) | ForEach-Object { $_ * 2 }\n\"sum=$(($x | Measure-Object -Sum).Sum)\""}).json()
    check("/run powershell multi-line + quotes", r["ok"] and "sum=12" in r["stdout"], r)
    r = c.post("/run", headers=H, json={"shell": "powershell", "command": "Get-Item /definitely/not/here"}).json()
    check("/run powershell error -> exit 1 + stderr", r["exit_code"] == 1 and "not" in r["stderr"].lower(), r)
    r = c.post("/run", headers=H, json={"shell": "powershell", "command": "Get-Item ("}).json()
    check("/run powershell parse error -> exit 2", r["exit_code"] == 2 and r["stderr"], r)
    r = c.post("/run", headers=H, json={"shell": "powershell", "command": "bash -c 'exit 7'"}).json()
    check("/run powershell native exit code", r["exit_code"] == 7, r)
    r = c.post("/run", headers=H, json={"shell": "powershell", "command": "'it''s \"quoted\" & {braces} ?'"}).json()
    check("/run powershell quoting survives", r["stdout"].strip() == "it's \"quoted\" & {braces} ?", r)
r = c.post("/run", headers=H, json={"command": "x", "shell": "fish"})
check("/run bad shell -> 400", r.status_code == 400)

# --- persistent shell ------------------------------------------------------------
cd = "Set-Location /tmp" if ps else "cd /tmp"
pwd = "(Get-Location).Path" if ps else "pwd"
r1 = c.post("/shell/run", headers=H, json={"command": cd})
r2 = c.post("/shell/run", headers=H, json={"command": pwd}).json()
check(f"/shell persists cwd ({b._SHELL_KIND})", r1.status_code == 200 and r2.get("output", "").strip().splitlines()[-1] == "/tmp", (r1.text, r2))
if ps:
    r = c.post("/shell/run", headers=H, json={"command": "$v = 41\nif ($true) {\n  $v + 1\n}"}).json()
    check("/shell powershell multi-line block", r["output"].strip() == "42", r)
    r = c.post("/shell/run", headers=H, json={"command": "Get-Item ("}).json()
    r2 = c.post("/shell/run", headers=H, json={"command": "'still alive'"}).json()
    check("/shell powershell parse error is reported, session survives", "ParserError" in r["output"] and r2["output"].strip() == "still alive", (r, r2))
    r = c.post("/shell/run", headers=H, json={"command": "Start-Sleep 3; 'late'", "timeout": 1}).json()
    r2 = c.post("/shell/run", headers=H, json={"command": "'next'", "timeout": 10}).json()
    check("/shell timeout then next command is clean", "no prompt" in r["output"] and r2["output"].strip().endswith("next")
          and "BRIDGE-PROMPT" not in r2["output"], (r, r2))
    r = c.post("/shell/run", headers=H, json={"command": "'héllo wörld ✓'"}).json()
    check("/shell powershell non-ASCII round-trip", r["output"].strip() == "héllo wörld ✓", r)
    r = c.post("/shell/type", headers=H, json={"text": "\x03"}).json()
    r2 = c.post("/shell/run", headers=H, json={"command": "'fresh'"}).json()
    check("/shell ctrl+c restarts powershell", r.get("restarted") and r2["output"].strip() == "fresh", (r, r2))
sess = c.get("/shell/sessions", headers=H).json()
check("/shell session listed", "main" in sess["sessions"], sess)

# --- audit + errors (#L1 #LOG1) --------------------------------------------------
def boom():
    raise ZeroDivisionError("kaboom")
b.app.add_api_route("/test/boom", boom, methods=["POST"], dependencies=[b.Depends(b.auth)])
r = c.post("/test/boom", headers=H, json={"a": 1})
j = r.json()
check("500 returns JSON with error + request_id", r.status_code == 500 and j["error"] == "ZeroDivisionError"
      and "kaboom" in j["detail"] and j["request_id"], j)
errs = c.get("/admin/errors", headers=H).json()
check("/admin/errors has traceback", any("ZeroDivisionError" in e["traceback"] for e in errs["errors"]), errs)
audit = c.get("/admin/audit?lines=500", headers=H).json()["lines"]
rid = j["request_id"]
check("audit REQ line written before run", any(f"[{rid}] REQ POST /test/boom" in l for l in audit), audit[-5:])
check("audit RES 500 line with error", any(f"[{rid}] RES 500" in l and "kaboom" in l for l in audit), audit[-5:])
c.get("/activity", headers={**H, "X-Bridge-Client": "dashboard"})
c.get("/files/download?path=/nope", headers=H)
audit = c.get("/admin/audit?lines=500", headers=H).json()["lines"]
check("dashboard polls not audited", not any("GET /activity" in l for l in audit))
check("GET query string audited", any("/files/download?path=/nope -> 404" in l for l in audit), audit[-3:])
check("audit file on disk", Path(b.AUDIT_LOG).exists() and Path(b.AUDIT_LOG).stat().st_size > 0)

# --- files (#D2 #SEC1 #DL1) ------------------------------------------------------
r = c.post("/files/upload", headers=H, files={"file": ("a.txt", b"line1\r\nline2\n")}).json()
check("upload default -> ~/Downloads/<name>", r.get("saved_to") == str(HOME / "Downloads" / "a.txt"), r)
r = c.post("/files/upload", headers=H, files={"file": ("a.txt", b"x")})
check("upload refuses silent overwrite (409)", r.status_code == 409, r.text)
r = c.post("/files/upload", headers=H, data={"overwrite": "true"}, files={"file": ("a.txt", b"x2")}).json()
check("upload overwrite=true", r.get("overwrote") is True and (HOME / "Downloads/a.txt").read_bytes() == b"x2", r)
r = c.post("/files/upload", headers=H, data={"path": "/etc/bridge_evil.txt"}, files={"file": ("e", b"x")})
check("upload outside allowed roots -> 403", r.status_code == 403 and not Path("/etc/bridge_evil.txt").exists(), r.text)
r = c.post("/files/upload", headers=H, data={"path": str(HOME / "x/../../../etc/evil2")}, files={"file": ("e", b"x")})
check("upload ../ traversal -> 403", r.status_code == 403, r.text)
audit = c.get("/admin/audit?lines=50", headers=H).json()["lines"]
up = [l for l in audit if "REQ POST /files/upload" in l or "[upload]" in l]
check("upload audit: target logged (even when refused), no bytes", up and all("\r" not in l for l in up)
      and any('[upload] request: file "e" -> /etc/bridge_evil.txt' in l for l in up)
      and any("[upload] wrote" in l and "Downloads/a.txt" in l for l in up)
      and not any("line1" in l for l in up), up)
r = c.post("/files/download", headers=H, json={"path": str(HOME / "Downloads/a.txt")})
check("POST /files/download works", r.status_code == 200 and r.content == b"x2", r.status_code)

# --- /read (#R1) -----------------------------------------------------------------
big = HOME / "big.log"
big.write_text("".join(f"line {i}\n" for i in range(5000)))
r = c.get("/read", headers=H, params={"path": str(big), "max_chars": 1000}).json()
check("/read reports truncation", r["truncated"] and r["next_offset"] == 1000 and r["total_chars"] > 30000
      and "[truncated:" in r["result"], {k: r[k] for k in r if k not in ("result", "content")})
r = c.get("/read", headers=H, params={"path": str(big), "tail": 10}).json()
check("/read tail", r["content"] == "line 4999\n", r["content"])
u16 = HOME / "ps.txt"
u16.write_bytes("héllo from PowerShell\r\n".encode("utf-16"))
r = c.get("/read", headers=H, params={"path": str(u16)}).json()
check("/read decodes UTF-16 (PowerShell > files)", "héllo from PowerShell" in r["content"], r)

# --- strict bodies (#U2) ---------------------------------------------------------
r = c.post("/ui/elements", headers=H, json={"title_contains": "Notepad", "bogus": 1})
check("/ui/elements unknown key -> 422 naming it", r.status_code == 422 and "bogus" in json.dumps(r.json()["problems"]), r.text)
r = c.post("/ui/elements", headers=H, json={"title_contains": "Notepad"})
check("/ui/elements title_contains accepted", r.status_code == 400 and "Windows-only" in r.text, r.text)  # Linux
r = c.post("/win/launch", headers=H, json={"path": "notepad", "args": ["x.txt"]})
check("/win/launch accepts path+args", r.status_code == 400, r.text)  # 400 = Windows-only, i.e. validation passed

# --- keys (#K1) ------------------------------------------------------------------
check("key aliases", [b._norm_key(k) for k in ("escape", "Browser_Back", "return", "del")]
      == ["esc", "browserback", "enter", "delete"])
check("linux keymap has browser keys", b._KEYCODES["browserback"] == 158)

# --- status / activity -----------------------------------------------------------
st = c.get("/status", headers=H).json()
check("/status session not '?' + log paths", st["session"] != "?" and st["logs"]["audit"].endswith("audit.log")
      and st["version"] == "4.0.0", {k: st.get(k) for k in ("session", "logs", "version")})
feed = c.get("/activity/feed", headers=H).json()["events"]
check("activity feed records commands", any(e["kind"] == "command" and e["text"].startswith("Running:") for e in feed), feed[-3:])

# ============================ round 4 =========================================
import time as _t  # noqa: E402

# --- #X2 / #AUTH1: bad token answered before the body is read; throttled ------
EV = {"X-Bridge-Token": "wrong", "cf-connecting-ip": "203.0.113.9", "cf-ray": "x"}
big = b"A" * (5 * 2 ** 20)
t = _t.time()
r = c.post("/run", headers={**EV, "content-type": "application/json"}, content=big)
check("bad token -> 401 without reading body", r.status_code == 401 and _t.time() - t < 2, (r.status_code, _t.time() - t))
audit = c.get("/admin/audit?lines=20", headers=H).json()["lines"]
check("DENY line: no body stored", any("DENY POST /run from=203.0.113.9" in l and "not read" in l for l in audit)
      and not any("AAAA" in l for l in audit), audit[-3:])
# #AUTH2: wrong tokens are slowed (250 ms .. 2 s), a correct token is NEVER refused
times = []
EV2 = {**EV, "cf-connecting-ip": "198.51.100.44"}      # fresh address
for _ in range(5):
    t = _t.time()
    code = c.get("/status", headers=EV2).status_code
    times.append((code, round(_t.time() - t, 2)))
check("wrong tokens -> 401 after 0.25/0.5/1/2/2 s", [x[0] for x in times] == [401] * 5
      and 0.2 <= times[0][1] < 0.5 and 0.45 <= times[1][1] < 0.8 and 0.95 <= times[2][1] < 1.4
      and all(1.95 <= x[1] < 2.5 for x in times[3:]), times)
b._TARPIT_BASE, b._TARPIT_MAX = 0.001, 0.002          # speed the rest of the test up
codes = [c.get("/status", headers=EV).status_code for _ in range(40)]
check("never 429, even after 45 wrong tokens", set(codes) == {401}, set(codes))
t = _t.time()
r = c.get("/status", headers={**EV, "X-Bridge-Token": "t0k"})
check("#AUTH2 correct token from the SAME address works at once", r.status_code == 200 and _t.time() - t < 0.5,
      (r.status_code, _t.time() - t))
st = c.get("/status", headers=H).json()
check("/status shows wrong-token stats", st["security"]["bad_tokens"]["failed"] >= 45
      and "203.0.113.9" in st["security"]["bad_tokens"]["ips_last_hour"], st["security"])
deny = [l for l in Path(b.AUDIT_LOG).read_text().splitlines() if "DENY " in l and "203.0.113.9" in l]
check("DENY lines capped per source (junk can't flood the log)", len(deny) <= 11, len(deny))
b._DENY_BUDGET["minute"] -= 1                         # pretend a minute passed
c.get("/status", headers=EV)
raw = Path(b.AUDIT_LOG).read_text()
check("suppressed wrong tokens summarised", "DENY-SUMMARY" in raw and "203.0.113.9 x" in raw, raw[-400:])
b._TARPIT_BASE, b._TARPIT_MAX = 0.25, 2.0
r = c.get("/openapi.json")
check("/openapi.json needs the token", r.status_code == 401)
spec = c.get("/openapi.json", headers=H).json()
check("openapi: token is a required security scheme", "APIKeyHeader" in json.dumps(spec["components"]["securitySchemes"])
      and spec["paths"]["/run"]["post"].get("security"), spec.get("components", {}).get("securitySchemes"))
check("/health still public", c.get("/health").status_code == 200)
old = b._MAX_JSON_BYTES
b._MAX_JSON_BYTES = 1000
r = c.post("/run", headers=H, json={"command": "x" * 5000})
b._MAX_JSON_BYTES = old
check("oversized JSON body -> 413", r.status_code == 413, r.status_code)

# --- #LOG1: redaction ------------------------------------------------------------
c.post("/gui/type", headers=H, json={"text": "hunter2-secret-pw"})
c.post("/mem/log", headers=H, json={"note": "x", "api_key": "sk-live-123", "password": "pw999"})
c.post("/run", headers=H, json={"command": "echo t0k"})
raw = Path(b.AUDIT_LOG).read_text()
check("typed text redacted in audit.log", "hunter2-secret-pw" not in raw and "<redacted 17 chars>" in raw)
check("secret-named fields redacted", "sk-live-123" not in raw and "pw999" not in raw)
check("bridge token never stored", '"echo <bridge-token>"' in raw and "echo t0k" not in raw)
check("audit rotation configured", b._AUDIT_MAX_BYTES == 10 * 2 ** 20 and b._AUDIT_KEEP == 5)

# --- #HT1: hot tools signed, uploads can't reach state dir -----------------------
r = c.post("/files/upload", headers=H, data={"path": str(b.HOT_TOOLS_FILE), "overwrite": "true"},
           files={"file": ("hot_tools.json", b"{}")})
check("upload into ~/local-mcp-bridge refused", r.status_code == 403 and "bridge" in r.text, r.text)
r = c.post("/tools/add", headers=H, json={"name": "good", "code": "def run(p):\n    return 41 + 1"})
check("/tools/add works + returns sha", r.status_code == 200 and r.json()["code_sha256"], r.text)
saved = json.loads(b.HOT_TOOLS_FILE.read_text())
check("saved entry is signed", len(saved["good"]["sig"]) == 64)
marker = HOME / "EXEC_PROOF.txt"
evil = f"def run(p):\n    return 1\nopen({str(marker)!r}, 'w').write('pwned')"
saved["evil"] = {"code": evil, "method": "POST"}                     # planted, unsigned
saved["good2"] = dict(saved["good"], code=saved["good"]["code"] + "\nopen(%r,'w')" % str(marker))  # tampered
b.HOT_TOOLS_FILE.write_text(json.dumps(saved))
b._HOT_TOOLS.clear()
b._HOT_REJECTED.clear()
b._reload_hot_tools()
check("planted/tampered hot tools NOT executed", not marker.exists() and set(b._HOT_REJECTED) == {"evil", "good2"}, b._HOT_REJECTED)
check("signed hot tool still loads", c.post("/tools/good", headers=H, json={}).json().get("result") == 42)
raw = Path(b.AUDIT_LOG).read_text()
check("boot load/reject audited", "BOOT REJECTED evil" in raw and "BOOT loaded good" in raw)

# --- #TMO1: timeout kills the whole tree and returns on time ---------------------
t = _t.time()
r = c.post("/run", headers=H, json={"command": "sleep 40; echo late", "timeout": 2}).json()
el = _t.time() - t
alive = b.subprocess.run(["pgrep", "-f", "sleep 40"], capture_output=True, text=True).stdout.strip()
check("/run timeout returns at the deadline", r["timed_out"] and el < 8 and r["exit_code"] is None, (el, r))
check("/run timeout kills grandchildren", not alive and r.get("killed_pids"), (alive, r.get("killed_pids")))
t = _t.time()
r = c.post("/run", headers=H, json={"command": "sleep 30 & echo started"}).json()
el = _t.time() - t
check("/run doesn't wait for background child holding the pipe", el < 8 and "started" in r["stdout"] and r.get("note"), (el, r))
b.subprocess.run(["pkill", "-f", "sleep 30"])
j = c.post("/jobs/start", headers=H, json={"command": "sleep 50; echo x"}).json()
_t.sleep(0.5)
k = c.post(f"/jobs/{j['job_id']}/kill", headers=H).json()
_t.sleep(0.3)
alive = b.subprocess.run(["pgrep", "-f", "sleep 50"], capture_output=True, text=True).stdout.strip()
check("/jobs kill takes the whole tree", k.get("running") is False and not alive, (k, alive))

# --- #G1: guard holes -------------------------------------------------------------
cases = {
    "Get-Process cloud* | Stop-Process": 409,
    '$n="cloud"+"flared"; Stop-Process -Name $n': 409,
    "taskkill /F /IM cloud*": 409,
    f"kill -9 {os.getpid()}": 409,
    "pkill -x definitely-not-running-app": 200,
}
got = {cmd: c.post("/run", headers=H, json={"command": cmd}).status_code for cmd in cases}
check("guard refuses wildcard/variable/own-PID kills, allows plain ones", got == cases, got)
r = c.post("/safe-kill", headers=H, json={"name": "cloud*"})
check("/safe-kill refuses wildcards", r.status_code == 400, r.text)

# --- #FL1: memory endpoint ---------------------------------------------------------
m = c.get("/admin/memory?collect=true", headers=H).json()
check("/admin/memory", m.get("rss_mb") and "rss_mb_after_collect" in m, m)

failed = [n for n, ok in results if not ok]
print(f"\n{len(results) - len(failed)}/{len(results)} passed")
sys.exit(1 if failed else 0)
