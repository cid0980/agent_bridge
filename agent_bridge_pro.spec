# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec — builds agent_bridge_pro.exe, the PROFESSIONAL build:
# one self-contained file with the same bridge, tunnel, token, dashboard and
# console as agent_bridge.exe, but no companion on the desktop — only the
# agent-working status pill (status_overlay.py via launcher_pro.py), and only
# while the agent works. The standard build and its spec are untouched.
# Build on Windows:  pyinstaller agent_bridge_pro.spec
# The GitHub Actions workflow drops cloudflared.exe next to this spec first so
# it gets bundled and the exe is truly one click; if it isn't present the
# launcher finds cloudflared on PATH or winget-installs it on first run.

import os
from PyInstaller.utils.hooks import collect_submodules

if os.getenv('GITHUB_SHA'):
    with open('mahiru/revision.txt','w') as f: f.write(os.environ['GITHUB_SHA'])
hidden = []
for pkg in ("winrt", "uvicorn", "uiautomation", "comtypes"):
    try:
        hidden += collect_submodules(pkg)
    except Exception:
        pass
hidden += [
    "comtypes", "comtypes.client", "comtypes.stream",
    "mss", "mss.tools", "mss.windows",
    "PIL", "PIL.Image", "PIL.ImageDraw",
    "pexpect", "pexpect.popen_spawn",
    "psutil", "sqlite3", "tkinter",
    # our own modules (imported dynamically / conditionally)
    "bridge_v3", "server", "platform_win", "interaction_log", "dashboard",
    "overlay_char", "companion_state", "mahiru_desktop", "status_overlay",
    "PIL.ImageTk", "PIL.WebPImagePlugin", "PIL._tkinter_finder",
    "anyio", "click", "h11",
]

binaries = []
_cf = os.path.join(os.getcwd(), "cloudflared.exe")
if os.path.exists(_cf):
    binaries.append((_cf, "."))

a = Analysis(
    ["launcher_pro.py"],
    pathex=["."],
    binaries=binaries,
    datas=[("mahiru", "mahiru")],
    hiddenimports=hidden,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["fastmcp", "matplotlib", "numpy.testing", "pytest"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="agent_bridge_pro",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    runtime_tmpdir=None,
    console=True,           # console: shows the URL/token block and any startup error
    disable_windowed_traceback=False,
    icon="mahiru/mahiru.ico",
)

# Validate the bundled application in an isolated user directory before distributing it.
# Never open a tunnel, read the owner's settings or play audio for this check.
if os.name == 'nt':
    import subprocess, tempfile
    with tempfile.TemporaryDirectory() as scratch:
        env = dict(os.environ, APPDATA=scratch, USERPROFILE=scratch, HOME=scratch)
        subprocess.run([os.path.abspath(os.path.join(DISTPATH, 'agent_bridge_pro.exe')), '--companion-test'],
                       cwd=scratch, env=env, timeout=100, check=True)
