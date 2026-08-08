"""Lemonade model/context control: what's loaded, and loading at a chosen
context size.

Exposed app-wide (not under /analysis or /promptlab) because the loaded model
and its context size are global server state that both tabs share -- loading a
model from Prompt Lab changes what the Analysis tab will use, and the header
widget reflects that one truth.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Request
from pydantic import BaseModel

from backend.core import errors, models
from backend.lemonade import control
from backend.lemonade.endpoint import LemonadeEndpoint

log = logging.getLogger("halo-suite.api.lemonade")

router = APIRouter(prefix="/lemonade", tags=["lemonade"])


def _endpoint(request: Request) -> LemonadeEndpoint:
    ep = getattr(request.app.state, "lemonade_endpoint", None)
    if ep is None:
        raise errors.lemonade_unreachable("(not yet resolved)", "Lemonade endpoint resolution has not completed yet")
    return ep


@router.get("/status")
async def status(request: Request):
    return models.ok(await control.get_status(_endpoint(request)))


class LoadRequest(BaseModel):
    model_name: str
    ctx_size: int | None = None


@router.post("/load")
async def load(request: Request, body: LoadRequest):
    """Blocking: returns once the model is actually loaded (or failed).

    Deliberately synchronous rather than fire-and-forget -- the caller needs
    to know the real, post-load context size, and the frontend shows an
    indeterminate progress bar for the duration rather than a fake percentage
    (the server reports no granular load progress, so inventing one would be
    a lie).
    """
    return models.ok(await control.load_model(_endpoint(request), body.model_name, body.ctx_size))
