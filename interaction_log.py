"""
interaction_log.py — a local recall store for the controlling agent
===================================================================
Every GUI / UI-Automation action the bridge performs is recorded to a small
SQLite file that lives next to the exe (sqlite3 ships with Python — nothing to
install). The agent can append its own notes, query what it did in a given app
or dialog last time ("where was the OK button in this window?"), and read a
plain success-rate summary per element.

This is RECALL, not machine learning. The bridge stores history; any learning
from it is done by the agent reading these records. The data never leaves the
PC — it is a file on disk, queried only through the token-protected endpoints.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from pathlib import Path

_IS_WIN = os.name == "nt"


def _db_path() -> Path:
    # Next to the exe when frozen; otherwise in the per-OS state dir.
    import sys
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "agent_bridge_memory.db"
    if _IS_WIN:
        base = Path(os.environ.get("APPDATA", str(Path.home()))) / "agent-bridge"
    else:
        base = Path.home() / "local-mcp-bridge"
    base.mkdir(parents=True, exist_ok=True)
    return base / "agent_bridge_memory.db"


_LOCK = threading.Lock()
_CONN: sqlite3.Connection | None = None


def _conn() -> sqlite3.Connection:
    global _CONN
    if _CONN is None:
        _CONN = sqlite3.connect(str(_db_path()), check_same_thread=False)
        _CONN.row_factory = sqlite3.Row
        _CONN.execute("""
            CREATE TABLE IF NOT EXISTS interactions (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                ts            TEXT NOT NULL,
                epoch         REAL NOT NULL,
                window        TEXT,
                element       TEXT,
                control_type  TEXT,
                coords        TEXT,
                action        TEXT NOT NULL,
                found         INTEGER,
                succeeded     INTEGER,
                window_changed INTEGER,
                detail        TEXT
            )""")
        _CONN.execute("CREATE INDEX IF NOT EXISTS ix_window ON interactions(window)")
        _CONN.execute("CREATE INDEX IF NOT EXISTS ix_element ON interactions(element)")
        _CONN.commit()
    return _CONN


def record(action: str, window: str | None = None, element: str | None = None,
           control_type: str | None = None, coords=None,
           found: bool | None = None, succeeded: bool | None = None,
           window_changed: bool | None = None, detail=None) -> dict:
    """Append one interaction row. Never raises — logging must not break an action."""
    try:
        if coords is not None and not isinstance(coords, str):
            coords = json.dumps(coords)
        if detail is not None and not isinstance(detail, str):
            detail = json.dumps(detail)[:500]
        with _LOCK:
            c = _conn()
            cur = c.execute(
                "INSERT INTO interactions (ts, epoch, window, element, control_type, "
                "coords, action, found, succeeded, window_changed, detail) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (time.strftime("%Y-%m-%d %H:%M:%S"), time.time(), window, element,
                 control_type, coords, action,
                 _b(found), _b(succeeded), _b(window_changed),
                 (detail or "")[:500]))
            c.commit()
            return {"logged": True, "id": cur.lastrowid}
    except Exception as e:
        return {"logged": False, "error": str(e)}


def _b(v):
    return None if v is None else (1 if v else 0)


def query(window: str | None = None, element: str | None = None,
          action: str | None = None, limit: int = 100) -> list[dict]:
    where, args = [], []
    if window:
        where.append("lower(window) LIKE ?"); args.append(f"%{window.lower()}%")
    if element:
        where.append("lower(element) LIKE ?"); args.append(f"%{element.lower()}%")
    if action:
        where.append("action = ?"); args.append(action)
    sql = "SELECT * FROM interactions"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(max(1, min(int(limit), 1000)))
    with _LOCK:
        rows = _conn().execute(sql, args).fetchall()
    return [dict(r) for r in rows]


def success_summary(window: str | None = None, limit: int = 50) -> list[dict]:
    """Per element+window: how often it was found and how often the action
    succeeded, plus the last coords seen. A quick 'did this usually work?'."""
    where, args = ["element IS NOT NULL AND element != ''"], []
    if window:
        where.append("lower(window) LIKE ?"); args.append(f"%{window.lower()}%")
    sql = f"""
        SELECT window, element, control_type,
               COUNT(*) AS attempts,
               SUM(COALESCE(found,0)) AS times_found,
               SUM(COALESCE(succeeded,0)) AS times_succeeded,
               MAX(coords) AS last_coords,
               MAX(ts) AS last_seen
        FROM interactions
        WHERE {" AND ".join(where)}
        GROUP BY window, element, control_type
        ORDER BY attempts DESC
        LIMIT ?"""
    args.append(max(1, min(int(limit), 500)))
    with _LOCK:
        rows = _conn().execute(sql, args).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        a = d["attempts"] or 1
        d["success_rate"] = round((d["times_succeeded"] or 0) / a, 2)
        out.append(d)
    return out
