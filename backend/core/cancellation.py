"""Explicit run cancellation, independent of the SSE connection's own state.

Verified directly, twice, before writing this: neither Starlette's automatic
disconnect-driven task cancellation NOR explicitly polling
`Request.is_disconnected()` after every streamed chunk ever detected a real
browser `AbortController.abort()` -- `is_disconnected()` returned `False` for
the entire remaining duration of the generation in every reproduction. This
appears to be uvicorn simply not delivering an `http.disconnect` ASGI message
while a response is actively streaming out (its disconnect watcher services
the receive channel primarily around request handling, not sustained
response writes), so anything relying on that signal is a dead end here
regardless of how it's wired up.

The fix that actually works: don't infer cancellation from the transport at
all. The frontend generates a run id, sends it with the run request, and on
Cancel POSTs that same id to a dedicated endpoint -- a completely independent
request-response round trip the server definitely receives, sidestepping the
unreliable disconnect-detection path entirely.
"""

from __future__ import annotations

import threading

_lock = threading.Lock()
_cancelled: set[str] = set()


def mark_cancelled(run_id: str) -> None:
    with _lock:
        _cancelled.add(run_id)


def is_cancelled(run_id: str) -> bool:
    with _lock:
        return run_id in _cancelled


def clear(run_id: str) -> None:
    """Call when a run ends (however it ends) so the set doesn't grow
    unboundedly over a long-running server process."""
    with _lock:
        _cancelled.discard(run_id)
