"""In-memory activity ring buffer, surfaced in the UI.

Ported from lemonade-prompt-optimizer's server/lib/logger.js (MIT), and
generalised slightly: it's app-wide here rather than Lemonade-specific, so
any subsystem can push to it.

Deliberately NOT persisted and deliberately bounded: this answers "what did
this app just do" for someone watching the UI, it is not an audit trail.
Python's own logging still goes to the journal as before -- this is additive,
and `emit` mirrors into the standard logger so nothing is only visible here.
"""

from __future__ import annotations

import datetime
import itertools
import logging
import threading
from typing import Any

MAX_ENTRIES = 500
_LEVELS = {"info", "warn", "error"}

_log = logging.getLogger("halo-suite.activity")
_lock = threading.Lock()
_buffer: list[dict[str, Any]] = []
_ids = itertools.count(1)


def emit(level: str, message: str, **context: Any) -> dict[str, Any]:
    entry = {
        "id": next(_ids),
        "timestamp": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "level": level if level in _LEVELS else "info",
        "message": message,
        "context": context,
    }
    with _lock:
        _buffer.append(entry)
        if len(_buffer) > MAX_ENTRIES:
            del _buffer[: len(_buffer) - MAX_ENTRIES]
    _log.log(
        {"info": logging.INFO, "warn": logging.WARNING, "error": logging.ERROR}[entry["level"]],
        "%s %s",
        message,
        context or "",
    )
    return entry


def info(message: str, **context: Any) -> dict[str, Any]:
    return emit("info", message, **context)


def warn(message: str, **context: Any) -> dict[str, Any]:
    return emit("warn", message, **context)


def error(message: str, **context: Any) -> dict[str, Any]:
    return emit("error", message, **context)


def get(since: int | None = None) -> list[dict[str, Any]]:
    """Entries newer than `since` (an id), or everything. The id-based cursor
    is what lets the UI poll incrementally instead of re-fetching the buffer."""
    with _lock:
        if since is None:
            return list(_buffer)
        return [e for e in _buffer if e["id"] > since]


def clear() -> None:
    with _lock:
        _buffer.clear()
