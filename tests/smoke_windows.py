"""Windows smoke test for bridge_v3 — runs on the GitHub Actions Windows runner
(and on any Windows PC: `python tests/smoke_windows.py`). Drives the real
Win32 / PowerShell code paths that can't be exercised on Linux.

The CI runner is a service session, so clipboard / focus results there are
a useful signal, not proof — a FAIL here is a reason to look, not a verdict.
"""
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

if os.name != "nt":
    sys.exit("smoke_windows.py runs on Windows only (use tests/smoke_linux.py here)")

HOME = Path(tempfile.mkdtemp(prefix="bridge_home_"))
os.environ["USERPROFILE"] = str(HOME)
os.environ["HOME"] = str(HOME)
os.environ["BRIDGE_TOKEN"] = "t0k"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

import bridge_v3 as b  # noqa: E402
import platform_win as pw  # noqa: E402

H = {"X-Bridge-Token": "t0k"}
c = TestClient(b.app, raise_server_exceptions=False)
results = []


def check(name, cond, detail=""):
    results.append((name, bool(cond)))
    print(("PASS " if cond else "FAIL ") + name + (f"  -> {detail}" if (detail and not cond) else ""),
          flush=True)


def safe(name, fn):
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        check(name, False, f"{type(exc).__name__}: {exc}")


# --- #CB1: prototypes + clipboard round-trip (this used to kill the process) ---
import ctypes  # noqa: E402

check("GlobalLock returns a full pointer", pw.k32.GlobalLock.restype is ctypes.c_void_p)
check("GetClipboardData returns a full handle", pw.user32.GetClipboardData.restype is ctypes.c_void_p)


def clip():
    for i in range(10):
        txt = f"ground-truth-777 #{i} héllo ✓"
        r = c.post("/clipboard", headers=H, json={"text": txt})
        g = c.get("/clipboard", headers=H).json()
        if r.status_code != 200 or g.get("text") != txt:
            check("clipboard round-trip x10", False, (r.status_code, r.text[:200], g))
            return
    check("clipboard round-trip x10 (no crash)", True)


safe("clipboard round-trip x10", clip)

# --- #SH1: the persistent PowerShell session ---------------------------------
def shell():
    c.post("/shell/run", headers=H, json={"command": "$x = 41"})
    r = c.post("/shell/run", headers=H, json={"command": "$x + 1"}).json()
    check("/shell/run keeps variables", r.get("output", "").strip().splitlines()[-1:] == ["42"], r)
    c.post("/shell/run", headers=H, json={"command": "Set-Location $env:TEMP"})
    r = c.post("/shell/run", headers=H, json={"command": "(Get-Location).Path"}).json()
    check("/shell/run keeps cwd", Path(r.get("output", "").strip().splitlines()[-1]).resolve()
          == Path(tempfile.gettempdir()).resolve(), r)
    t = time.time()
    r = c.post("/shell/run", headers=H, json={"command": "Get-Item (", "timeout": 20})
    check("/shell/run parse error answers fast", r.status_code == 200 and time.time() - t < 15, r.text[:300])
    r = c.post("/shell/run", headers=H, json={"command": "'ünïcødé ✓'"}).json()
    check("/shell/run non-ASCII", "ünïcødé" in r.get("output", ""), r)


safe("/shell/run", shell)

# --- #RUN1 / #D1: /run exit codes, cmd + powershell --------------------------
r = c.post("/run", headers=H, json={"command": "echo hi & exit /b 3"}).json()
check("/run cmd exit code", r.get("exit_code") == 3 and "hi" in r.get("stdout", "") and r.get("shell") == "cmd", r)
r = c.post("/run", headers=H, json={"shell": "powershell", "command": "Write-Error boom"}).json()
check("/run powershell error -> exit 1, readable stderr", r.get("exit_code") == 1 and "boom" in r.get("stderr", "")
      and "CLIXML" not in r.get("stderr", ""), r)
r = c.post("/run", headers=H, json={"shell": "powershell", "command": "cmd /c exit 7"}).json()
check("/run powershell native exit code", r.get("exit_code") == 7, r)
r = c.post("/run", headers=H, json={"shell": "powershell",
                                    "command": "$a = 'it''s \"quoted\" & | <>'\n$a"}).json()
check("/run powershell quoting", r.get("stdout", "").strip() == "it's \"quoted\" & | <>", r)

# --- #TMO1: timeout kills the tree and replies on time -----------------------
t = time.time()
r = c.post("/run", headers=H, json={"command": "ping -n 40 127.0.0.1", "timeout": 3}).json()
el = time.time() - t
time.sleep(1)
left = subprocess.run(["tasklist", "/FI", "IMAGENAME eq PING.EXE"], capture_output=True, text=True).stdout
check("/run timeout replies at the deadline", r.get("timed_out") and el < 12, (round(el, 1), r))
check("/run timeout kills ping.exe (grandchild)", "PING.EXE" not in left.upper(), left[-300:])

# --- #K1 ---------------------------------------------------------------------
check("key aliases", [pw.norm_key(k) for k in ("escape", "return", "Browser_Back")] == ["esc", "enter", "browserback"])
check("arrow keys are extended keys", pw._VK["left"] in pw._EXTENDED_VK)

# --- windows list / foreground ------------------------------------------------
safe("/win/list", lambda: check("/win/list", c.get("/win/list", headers=H).status_code == 200))
safe("foreground_info", lambda: check("foreground_info", isinstance(pw.foreground_info(), dict)))

# --- #PYW1: a launch that crashes comes back with its output -----------------
def launch():
    r = c.post("/win/launch", headers=H, json={
        "target": sys.executable, "args": ["-c", "import sys; print('boom-123'); sys.exit(3)"],
        "timeout": 15})
    j = r.json()
    check("/win/launch reports startup crash", j.get("ok") is False and j.get("exit_code") == 3
          and "boom-123" in (j.get("output_tail") or ""), j)


safe("/win/launch", launch)

# --- #HT1 / #SEC1 / #G1 -------------------------------------------------------
appdata = os.environ.get("APPDATA")
if appdata:
    r = c.post("/files/upload", headers=H, data={"path": str(Path(appdata) / "agent-bridge" / "token"),
                                                 "overwrite": "true"}, files={"file": ("t", b"x")})
    check("upload into %APPDATA%\\agent-bridge refused", r.status_code == 403, r.text[:200])
r = c.post("/files/upload", headers=H, data={"path": r"C:\Windows\bridge_evil.txt"}, files={"file": ("e", b"x")})
check("upload into C:\\Windows refused", r.status_code == 403, r.text[:200])
r = c.post("/run", headers=H, json={"shell": "powershell", "command": "Get-Process cloud* | Stop-Process -WhatIf"})
check("guard: wildcard kill refused", r.status_code == 409, r.text[:200])
r = c.post("/safe-kill", headers=H, json={"name": "cloud*"})
check("/safe-kill wildcard refused", r.status_code == 400, r.text[:200])

# --- status --------------------------------------------------------------------
st = c.get("/status", headers=H).json()
check("/status session name", st.get("session") not in (None, "?"), st.get("session"))
check("/status version", st.get("version") == "4.0.0", st.get("version"))

# --- #GUI1: type_text reports how much it actually sent ----------------------
r = pw.type_text("")
check("#GUI1 empty type is complete", r.get("complete") is True and r.get("typed") == 0, r)
r = pw.type_text("Verified reopen")
check("#GUI1 type_text reports full count",
      r.get("typed") == len("Verified reopen") and r.get("complete") is True, r)

# --- #GUI2a: ui_set_text must not claim success it cannot prove -------------
r = pw.ui_set_text("x", name="__definitely_not_a_control__")
check("#GUI2a missing field is ok:false", r.get("ok") is False, r)

# --- #GUI2c: close reports whether the window really went away --------------
r = pw.manage_window("close", handle=0x7FFFFFF)
check("#GUI2c close of dead handle is ok:false", r.get("ok") is False, r)

# --- #GUI3: element values are no longer sliced to 80 chars -----------------
import inspect as _inspect  # noqa: E402
check("#GUI3 ui_elements keeps full values",
      "value_len" in _inspect.getsource(pw.ui_elements), "value_len missing")

failed = [n for n, ok in results if not ok]
print(f"\n{len(results) - len(failed)}/{len(results)} passed")
Path("smoke_windows_result.json").write_text(json.dumps({"passed": len(results) - len(failed),
                                                         "total": len(results), "failed": failed}, indent=1))
sys.exit(1 if failed else 0)
