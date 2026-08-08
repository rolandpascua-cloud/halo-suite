"""Read and control which model Lemonade has loaded, and at what context size.

The context size a model is loaded with is the single most consequential
runtime setting for this app, and it is NOT discoverable from the OpenAI
surface: `GET /models` reports `max_context_window`, the model's
*architectural* ceiling, while the running llama-server instance may have been
started with something far smaller. Verified on this machine: a model
advertising 40960 was serving 4096, and every report generated against it was
silently cut short.

`GET /health` is the endpoint that actually tells the truth --
`all_models_loaded[].recipe_options.ctx_size` is the real, in-effect value --
and `POST /load` accepts a top-level `ctx_size` to set it. Both shapes were
established empirically against a real server, not from documentation:

* `/load` requires `model_name` (NOT `model`, which returns HTTP 400
  "type must be string, but is null").
* `ctx_size` must be top-level. Nested under `recipe_options` it is accepted
  with HTTP 200 and then silently ignored -- the load succeeds and the old
  context size stays in effect, which is worse than an error.
* An explicit `POST /unload` first is required. Loading over an
  already-loaded model reports success without re-loading it at the new size.

Confirmed end to end: unload -> load with ctx_size=16384 -> a completion that
reached 4764 total tokens and stopped naturally, where the same request
previously hit a hard 4096 wall.
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

from backend.core import activity, errors
from backend.lemonade.endpoint import LemonadeEndpoint

log = logging.getLogger("halo-suite.lemonade.control")

# Loading a large model onto the iGPU is slow; this is a load timeout, not a
# generation timeout.
LOAD_TIMEOUT = 600.0
STATUS_TIMEOUT = 5.0


def _headers(endpoint: LemonadeEndpoint) -> dict[str, str]:
    return {"Authorization": f"Bearer {endpoint.api_key}"} if endpoint.api_key else {}


async def get_status(endpoint: LemonadeEndpoint) -> dict[str, Any]:
    """What is loaded right now, and at what context size."""
    try:
        async with httpx.AsyncClient(timeout=STATUS_TIMEOUT) as client:
            resp = await client.get(f"{endpoint.base_url}/health", headers=_headers(endpoint))
            resp.raise_for_status()
            payload = resp.json()
    except httpx.HTTPError as exc:
        raise errors.lemonade_unreachable(endpoint.base_url, str(exc)) from exc

    loaded_name = payload.get("model_loaded")
    entry: dict[str, Any] = {}
    for candidate in payload.get("all_models_loaded") or []:
        if candidate.get("model_name") == loaded_name:
            entry = candidate
            break

    return {
        "model": loaded_name,
        "ctx_size": (entry.get("recipe_options") or {}).get("ctx_size"),
        "device": entry.get("device"),
        "recipe": entry.get("recipe"),
        "server_version": payload.get("version"),
        "tier": endpoint.tier,
    }


async def load_model(endpoint: LemonadeEndpoint, model_name: str, ctx_size: int | None) -> dict[str, Any]:
    """Unload whatever is loaded, then load `model_name` at `ctx_size`.

    The unload is not defensive tidying -- without it, `/load` returns
    success while leaving the previous instance (and its context size)
    running, so the requested size never takes effect.
    """
    headers = _headers(endpoint)
    body: dict[str, Any] = {"model_name": model_name}
    if ctx_size:
        body["ctx_size"] = int(ctx_size)

    activity.info("Loading model", model=model_name, ctx_size=ctx_size)
    try:
        async with httpx.AsyncClient(timeout=LOAD_TIMEOUT) as client:
            await client.post(f"{endpoint.base_url}/unload", json={}, headers=headers)
            resp = await client.post(f"{endpoint.base_url}/load", json=body, headers=headers)
    except httpx.HTTPError as exc:
        activity.error("Model load failed", model=model_name, error=str(exc))
        raise errors.lemonade_unreachable(endpoint.base_url, str(exc)) from exc

    if resp.status_code >= 400:
        detail = resp.text[:500]
        activity.error("Model load rejected", model=model_name, status=resp.status_code)
        raise errors.ToolError(
            code=errors.ErrorCode.MODEL_LOAD_ERROR,
            message=f"Lemonade refused to load {model_name}: HTTP {resp.status_code} {detail}",
            hint="Check the requested context size fits the model and available memory.",
            retryable=True,
            detail={"model": model_name, "ctx_size": ctx_size, "status_code": resp.status_code},
        )

    status = await get_status(endpoint)
    # Report what actually took effect rather than what was asked for: a
    # server that quietly clamps or ignores the request must be visible here,
    # not assumed to have complied.
    activity.info("Model loaded", model=status.get("model"), ctx_size=status.get("ctx_size"))
    return status
