"""Single-use WebSocket session tokens.

A browser-reachable PTY is arbitrary code execution from a web page. The
mitigation here is two independent layers, neither sufficient alone:

1. The existing CSRF guard (backend/main.py's ``guard_writes``) already gates
   ``POST /terminal/session`` -- a page from another origin can't mint a token.
2. Even with a token, `WS /terminal/ws?token=...` is single-use and short-lived
   (30s), so a token leaked via a referrer header, a proxy log, or shoulder
   surfing a URL bar is worthless shortly after issuance, and can't be reused
   for a second connection even immediately.

Deliberately in-memory and per-process: a restart invalidates every
outstanding token, which is the correct behaviour (any WS session that
survived a restart would be attached to a dead PTY anyway).
"""

from __future__ import annotations

import secrets
import time
from dataclasses import dataclass

TOKEN_TTL_SECONDS = 30.0


@dataclass
class TerminalSessionSpec:
    model: str | None


class TokenStore:
    def __init__(self) -> None:
        self._tokens: dict[str, tuple[float, TerminalSessionSpec]] = {}

    def issue(self, spec: TerminalSessionSpec) -> str:
        self._sweep()
        token = secrets.token_urlsafe(32)
        self._tokens[token] = (time.monotonic() + TOKEN_TTL_SECONDS, spec)
        return token

    def consume(self, token: str) -> TerminalSessionSpec | None:
        """Validate and burn a token in one step -- there is no separate
        "peek" operation, so a token can never be checked-then-used twice."""
        self._sweep()
        entry = self._tokens.pop(token, None)
        if entry is None:
            return None
        expires_at, spec = entry
        if time.monotonic() > expires_at:
            return None
        return spec

    def _sweep(self) -> None:
        now = time.monotonic()
        expired = [t for t, (expires_at, _) in self._tokens.items() if now > expires_at]
        for t in expired:
            del self._tokens[t]


store = TokenStore()
