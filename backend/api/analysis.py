"""Model listing, analysis (SSE), and report retrieval."""

from __future__ import annotations

import json
import logging
from typing import Any

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel

from backend.agent import report as report_module
from backend.agent.analyzer import run_analysis
from backend.agent.lemonade import make_client
from backend.collectors import host
from backend.core import cancellation, errors, models
from backend.core.errors import ToolError
from backend.lemonade.endpoint import LemonadeEndpoint

log = logging.getLogger("halo-suite.api.analysis")

router = APIRouter(prefix="/analysis", tags=["analysis"])


def _endpoint(request: Request) -> LemonadeEndpoint:
    ep = getattr(request.app.state, "lemonade_endpoint", None)
    if ep is None:
        raise errors.lemonade_unreachable("(not yet resolved)", "Lemonade endpoint resolution has not completed yet")
    return ep


@router.get("/models")
async def list_models(request: Request):
    """The only trusted model catalog: GET /models on the resolved endpoint,
    filtered to weights that are actually on disk. A model appearing in
    Lemonade's static resources/server_models.json is not proof it can be
    loaded -- this always asks the live server."""
    ep = _endpoint(request)
    headers = {"Authorization": f"Bearer {ep.api_key}"}
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(f"{ep.base_url}/models", headers=headers)
            resp.raise_for_status()
    except httpx.HTTPError as exc:
        raise errors.lemonade_unreachable(ep.base_url, str(exc)) from exc

    data = resp.json().get("data", [])
    downloaded = [m for m in data if m.get("downloaded")]
    return models.ok({"models": downloaded, "endpoint_tier": ep.tier, "server_version": ep.version})


class RunRequest(BaseModel):
    model: str
    run_id: str | None = None


class CancelRequest(BaseModel):
    run_id: str


@router.post("/run/cancel")
async def cancel_run(body: CancelRequest):
    """Independent request-response call, not something inferred from the SSE
    connection's own state -- see backend/core/cancellation.py's docstring
    for why. The frontend calls this in addition to aborting its fetch."""
    cancellation.mark_cancelled(body.run_id)
    return models.ok({"cancelled": body.run_id})


def _build_report(
    model: str,
    body_text: str,
    ledger,
    *,
    truncated: bool,
    truncation_reason: str | None = None,
    truncation_hint: str | None = None,
):
    """Build, save, and describe the report -- shared by a clean finish, a
    truncated-but-salvageable one, and a cancelled one, so all three leave a
    real file behind and report identical token totals. Returns the payload
    dict rather than yielding it: the cancellation path (see `run` below)
    calls this to save what streamed before the client disconnected, at a
    point where yielding an SSE frame is pointless -- the connection is gone.

    The suggested next step (truncation_hint) comes from the ToolError
    itself rather than being hardcoded here: model_truncated() gives
    different advice depending on WHY it stopped (genuinely hit the
    requested cap vs. hit the deployment's real, API-invisible context
    ceiling well short of it) -- a single fixed suggestion here would
    sometimes tell the user to do something that directly contradicts the
    reason just given, which is exactly what shipped before this was fixed.
    """
    static_info = host.static_info()
    header = report_module.build_header(model=model, static_info=static_info)
    footer = report_module.build_token_footer(ledger)
    notice = (
        f"\n\n---\n\n> **Report cut short:** {truncation_reason or 'the model hit its completion token cap before finishing'}. "
        "What's above is real, generated content -- not a full report. "
        f"{truncation_hint or 'Raise the completion token limit and try again for a complete one.'}\n"
        if truncated
        else ""
    )
    full_text = header + body_text + notice + footer

    path = report_module.save_report(full_text)
    return {
        "type": "done",
        "report_id": path.stem,
        "truncated": truncated,
        "truncation_reason": truncation_reason if truncated else None,
        "truncation_hint": truncation_hint if truncated else None,
        "usage": ledger.totals,
        "rows": [
            {
                "stage": r.stage,
                "model": r.model,
                "prompt_tokens": r.prompt_tokens,
                "completion_tokens": r.completion_tokens,
                "total_tokens": r.total_tokens,
                "wall_ms": r.wall_ms,
            }
            for r in ledger.rows
        ],
    }


@router.post("/run")
async def run(request: Request, body: RunRequest):
    """SSE stream of the analysis: report text chunks as they generate, then
    a final event with the saved report id and token totals.

    Not a native EventSource (those can't POST or carry the CSRF header this
    write path requires) -- the frontend reads this via fetch()'s streaming
    body instead. Framed as newline-delimited "data: <json>\\n\\n" regardless,
    so either consumption style works.
    """
    ep = _endpoint(request)
    client = make_client(ep)
    run_id = body.run_id

    def cancelled() -> bool:
        return bool(run_id) and cancellation.is_cancelled(run_id)

    async def event_stream():
        def sse(payload: dict[str, Any]) -> str:
            return f"data: {json.dumps(payload)}\n\n"

        body_text = ""
        ledger = None
        try:
            yield sse({"type": "stage", "stage": "collecting"})
            stream, ledger, _full_state = await run_analysis(client, body.model)

            yield sse({"type": "stage", "stage": "generating"})
            async for chunk in stream:
                body_text += chunk
                yield sse({"type": "chunk", "text": chunk})
                if cancelled():
                    # An explicit signal from POST /run/cancel, checked here
                    # rather than inferred from the connection -- see
                    # backend/core/cancellation.py's docstring for why: two
                    # different transport-disconnect-based approaches were
                    # each verified live to never fire, even minutes after a
                    # real browser abort(). Yielding the frame below may
                    # land on a connection the client has already abandoned
                    # (harmless no-op) or may not -- either way this is the
                    # signal that's actually reliable, so acting on it here
                    # is correct regardless.
                    log.info("[agent] analysis cancelled by client (model=%s)", body.model)
                    if body_text and ledger is not None:
                        yield sse(
                            _build_report(
                                body.model,
                                body_text,
                                ledger,
                                truncated=True,
                                truncation_reason="cancelled by user",
                                truncation_hint="Run it again if you want a complete report.",
                            )
                        )
                    return

            yield sse(_build_report(body.model, body_text, ledger, truncated=False))
        except ToolError as exc:
            log.warning("[agent] analysis failed: %s", exc)
            # A real, already-streamed report is worth more than nothing: the
            # browser has already rendered body_text live by this point, and
            # discarding it in favour of a bare error box throws away content
            # the user watched generate correctly. This isn't specific to
            # MODEL_TRUNCATED -- reproduced directly with a *different* error
            # (TOOL_FAILED, from a mid-stream "Context size has been
            # exceeded" the model server raised after real content had
            # already streamed) hitting the exact same situation: there was a
            # real partial report worth keeping regardless of which error
            # code ended it. The condition that actually matters is just
            # "is there anything to salvage", not which specific failure this
            # is -- an error before any content streamed (model_load_error,
            # connection failure, an empty-response retry exhausted) has
            # nothing to save and correctly falls through to a hard error.
            if body_text and ledger is not None:
                yield sse(
                    _build_report(
                        body.model, body_text, ledger, truncated=True, truncation_reason=exc.message, truncation_hint=exc.hint
                    )
                )
            else:
                yield sse({"type": "error", "error": exc.to_dict()})
        except Exception as exc:  # pragma: no cover - defensive
            log.exception("[agent] analysis failed with an unhandled exception")
            yield sse({"type": "error", "error": {"code": "INTERNAL", "message": str(exc)}})
        finally:
            await client.close()
            if run_id:
                cancellation.clear(run_id)

    return StreamingResponse(event_stream(), media_type="text/event-stream")


@router.get("/reports")
async def list_reports():
    return models.ok(report_module.list_reports())


@router.get("/reports/{report_id}")
async def get_report(report_id: str):
    text = report_module.read_report(report_id)
    if text is None:
        return JSONResponse(
            status_code=404,
            content=models.fail(
                ToolError(code=errors.ErrorCode.NOT_SUPPORTED, message=f"report {report_id!r} not found")
            ),
        )
    return models.ok({"id": report_id, "markdown": text})
