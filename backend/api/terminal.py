"""Terminal session minting (write-guarded HTTP) and the WebSocket bridge.

Two independent checks gate the WS connection, not just the token: the
Origin re-check here (WebSocket upgrades are GET requests, so they bypass
main.py's guard_writes CSRF middleware entirely -- that middleware only
inspects POST/PUT/PATCH/DELETE) and the token itself (minted only by the
CSRF-guarded POST below). Either one failing refuses the connection.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging

from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel

from backend import config
from backend.core import models
from backend.terminal.session import TerminalSession
from backend.terminal.tokens import TerminalSessionSpec, store

log = logging.getLogger("halo-suite.api.terminal")

router = APIRouter(prefix="/terminal", tags=["terminal"])


class SessionRequest(BaseModel):
    model: str | None = None


@router.post("/session")
async def create_session(request: Request, body: SessionRequest):
    """Mint a single-use WS token. Reaches this handler at all only if
    guard_writes already accepted the request (Origin + CSRF header)."""
    token = store.issue(TerminalSessionSpec(model=body.model))
    return models.ok({"token": token, "ttl_seconds": 30})


@router.websocket("/ws")
async def terminal_ws(websocket: WebSocket, token: str) -> None:
    origin = websocket.headers.get("origin")
    if origin and origin not in config.ALLOWED_ORIGINS:
        await websocket.close(code=4403, reason="origin not permitted")
        return

    spec = store.consume(token)
    if spec is None:
        await websocket.close(code=4401, reason="invalid or expired token")
        return

    ep = getattr(websocket.app.state, "lemonade_endpoint", None)
    if ep is None:
        await websocket.close(code=4503, reason="Lemonade endpoint not resolved yet")
        return

    await websocket.accept()
    loop = asyncio.get_running_loop()
    session = TerminalSession()
    try:
        session.start(ep, spec.model)
    except Exception:
        log.exception("[terminal] failed to start session")
        await websocket.close(code=1011, reason="failed to start terminal")
        return

    await websocket.send_text(
        json.dumps(
            {
                "type": "ready",
                "agent": session.agent,
                "fallback_reason": session.fallback_reason,
            }
        )
    )

    async def pump_output() -> None:
        while True:
            chunk = await session.read(loop)
            if not chunk:
                await websocket.send_text(json.dumps({"type": "exit"}))
                return
            await websocket.send_text(json.dumps({"type": "data", "data": base64.b64encode(chunk).decode()}))

    output_task = asyncio.create_task(pump_output())
    try:
        while True:
            raw = await websocket.receive_text()
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if msg.get("type") == "data":
                session.write(base64.b64decode(msg["data"]))
            elif msg.get("type") == "resize":
                rows, cols = int(msg.get("rows", 24)), int(msg.get("cols", 80))
                session.resize(rows, cols)
    except WebSocketDisconnect:
        pass
    except Exception:
        log.exception("[terminal] session loop failed")
    finally:
        output_task.cancel()
        try:
            await output_task
        except asyncio.CancelledError:
            pass  # expected: this is the task we just cancelled
        except Exception:
            log.exception("[terminal] output pump failed during shutdown")
        await session.close(loop)
        log.info("[terminal] session closed (agent=%s)", session.agent)
