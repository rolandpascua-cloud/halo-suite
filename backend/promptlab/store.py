"""SQLite persistence for Prompt Lab sessions, attempts, and telemetry.

Ported from lemonade-prompt-optimizer's server/lib/db.js (MIT). That used
better-sqlite3; this uses Python's stdlib ``sqlite3``, so the feature adds no
new dependency to halo-suite.

Two tables, and the split between them is the load-bearing part:

* ``sessions``      -- runs that actually produced output, with their metrics.
* ``model_attempts`` -- EVERY attempt including errors and cancellations.

Rating models from ``sessions`` alone would silently ignore models that
reliably fail to load (they never get a session row), which is exactly the
population the rating is most useful for -- hence the second table.
"""

from __future__ import annotations

import datetime
import sqlite3
import threading
from pathlib import Path
from typing import Any

from backend import config

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    timestamp TEXT NOT NULL,
    model TEXT NOT NULL,
    input TEXT NOT NULL,
    agent_prompt TEXT,
    breakdown TEXT,
    raw_output TEXT,
    ttft_ms INTEGER,
    total_ms INTEGER,
    input_tokens INTEGER,
    output_tokens INTEGER,
    tokens_per_sec REAL
);
CREATE TABLE IF NOT EXISTS model_attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    model TEXT NOT NULL,
    outcome TEXT NOT NULL,          -- 'success' | 'error' | 'cancelled'
    ttft_ms INTEGER,
    total_ms INTEGER,
    tokens_per_sec REAL,
    parsed_ok INTEGER               -- 1/0, only meaningful when outcome='success'
);
"""

# One connection, guarded by a lock. uvicorn runs single-worker here (see
# main.py's docstring), but FastAPI still serves requests concurrently on the
# event loop, and sqlite3 connections are not safe to share across threads
# without this.
_lock = threading.Lock()
_conn: sqlite3.Connection | None = None


def _now() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def connect(db_path: Path | None = None) -> sqlite3.Connection:
    global _conn
    if _conn is not None and db_path is None:
        return _conn
    path = db_path or config.PROMPTLAB_DB
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.executescript(_SCHEMA)
    conn.commit()
    if db_path is None:
        _conn = conn
    return conn


def _preview(text: str, words: int = 10) -> str:
    stripped = text.strip()
    head = " ".join(stripped.split()[:words])
    return f"{head}…" if len(head) < len(stripped) else head


def insert_session(session: dict[str, Any], *, conn: sqlite3.Connection | None = None) -> None:
    c = conn or connect()
    with _lock:
        c.execute(
            """INSERT OR REPLACE INTO sessions
               (id, timestamp, model, input, agent_prompt, breakdown, raw_output,
                ttft_ms, total_ms, input_tokens, output_tokens, tokens_per_sec)
               VALUES (:id, :timestamp, :model, :input, :agent_prompt, :breakdown, :raw_output,
                       :ttft_ms, :total_ms, :input_tokens, :output_tokens, :tokens_per_sec)""",
            {"timestamp": _now(), **session},
        )
        c.commit()


def list_sessions(*, conn: sqlite3.Connection | None = None) -> list[dict[str, Any]]:
    c = conn or connect()
    rows = c.execute(
        """SELECT id, timestamp, model, input, ttft_ms, total_ms, output_tokens, tokens_per_sec
           FROM sessions ORDER BY timestamp DESC"""
    ).fetchall()
    return [
        {
            "id": r["id"],
            "timestamp": r["timestamp"],
            "model": r["model"],
            "preview": _preview(r["input"]),
            "ttft_ms": r["ttft_ms"],
            "total_ms": r["total_ms"],
            "output_tokens": r["output_tokens"],
            "tokens_per_sec": r["tokens_per_sec"],
        }
        for r in rows
    ]


def get_session(session_id: str, *, conn: sqlite3.Connection | None = None) -> dict[str, Any] | None:
    c = conn or connect()
    row = c.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
    return dict(row) if row else None


def delete_session(session_id: str, *, conn: sqlite3.Connection | None = None) -> bool:
    c = conn or connect()
    with _lock:
        cur = c.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
        c.commit()
    return cur.rowcount > 0


def record_attempt(
    *,
    model: str,
    outcome: str,
    ttft_ms: float | None = None,
    total_ms: float | None = None,
    tokens_per_sec: float | None = None,
    parsed_ok: bool | None = None,
    conn: sqlite3.Connection | None = None,
) -> None:
    c = conn or connect()
    with _lock:
        c.execute(
            """INSERT INTO model_attempts
               (timestamp, model, outcome, ttft_ms, total_ms, tokens_per_sec, parsed_ok)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                _now(),
                model,
                outcome,
                ttft_ms,
                total_ms,
                tokens_per_sec,
                None if parsed_ok is None else int(parsed_ok),
            ),
        )
        c.commit()


def get_model_stats(*, conn: sqlite3.Connection | None = None) -> dict[str, dict[str, Any]]:
    """Per-model aggregates for the rating. Speed/load averages come only
    from successful runs; the success rate itself spans all attempts, so a
    model that reliably fails to load is scored on that fact."""
    c = conn or connect()
    rows = c.execute(
        """SELECT model,
                  COUNT(*) AS attempts,
                  SUM(CASE WHEN outcome='success' THEN 1 ELSE 0 END) AS successes,
                  SUM(CASE WHEN outcome='error' THEN 1 ELSE 0 END) AS errors,
                  SUM(CASE WHEN outcome='cancelled' THEN 1 ELSE 0 END) AS cancellations,
                  AVG(CASE WHEN outcome='success' THEN ttft_ms END) AS avg_ttft_ms,
                  AVG(CASE WHEN outcome='success' THEN tokens_per_sec END) AS avg_tokens_per_sec,
                  AVG(CASE WHEN outcome='success' THEN parsed_ok END) AS parse_success_rate
           FROM model_attempts GROUP BY model"""
    ).fetchall()
    return {r["model"]: dict(r) for r in rows}


def get_telemetry(*, conn: sqlite3.Connection | None = None) -> dict[str, Any]:
    c = conn or connect()
    totals = c.execute(
        """SELECT COUNT(*) AS total,
                  AVG(tokens_per_sec) AS avg_tokens_per_sec,
                  AVG(total_ms) AS avg_total_ms,
                  AVG(ttft_ms) AS avg_ttft_ms
           FROM sessions"""
    ).fetchone()
    usage = c.execute(
        "SELECT model, COUNT(*) AS count FROM sessions GROUP BY model ORDER BY count DESC"
    ).fetchall()
    recent = c.execute(
        """SELECT id, timestamp, model, ttft_ms, total_ms, input_tokens, output_tokens, tokens_per_sec
           FROM sessions ORDER BY timestamp DESC LIMIT 25"""
    ).fetchall()
    return {
        "total_prompts": totals["total"] or 0,
        "avg_tokens_per_sec": totals["avg_tokens_per_sec"] or 0,
        "avg_total_ms": totals["avg_total_ms"] or 0,
        "avg_ttft_ms": totals["avg_ttft_ms"] or 0,
        "model_usage": [dict(r) for r in usage],
        "recent": [dict(r) for r in recent],
    }


def all_sessions_full(*, conn: sqlite3.Connection | None = None) -> list[dict[str, Any]]:
    c = conn or connect()
    return [dict(r) for r in c.execute("SELECT * FROM sessions ORDER BY timestamp DESC").fetchall()]
