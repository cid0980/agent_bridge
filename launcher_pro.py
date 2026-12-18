"""
launcher_pro.py — entry point of the PROFESSIONAL build (agent_bridge_pro.exe)
=============================================================================
Same bridge, tunnel, token, dashboard and console as the standard build
(launcher_win.py), but with the Mahiru companion replaced by the
agent-working status pill (status_overlay.py) — and that pill shows only
while the agent works; an idle screen shows nothing.

The only switch is AGENT_BRIDGE_PRO=1, set here before launcher_win is
imported. The standard build never sets it, so its behaviour and its
overlay.off state are untouched; the professional build never writes that
flag either (bridge_v3 checks the same variable).
"""

from __future__ import annotations

import os
import sys

os.environ["AGENT_BRIDGE_PRO"] = "1"

# Make sibling modules importable when run from source as well.
if not getattr(sys, "frozen", False):
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import launcher_win  # noqa: E402  (reads AGENT_BRIDGE_PRO at import time)


if __name__ == "__main__":
    if "--companion-test" in sys.argv:
        # Build-time asset check, identical to the standard build's spec.
        launcher_win._companion_test()
    else:
        launcher_win.main()
