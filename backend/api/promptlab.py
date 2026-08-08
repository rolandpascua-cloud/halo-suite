"""Prompt Lab: optimize an idea into a structured agent prompt (SSE), plus
saved-prompt retrieval, export, model ratings, and telemetry.

Mirrors api/analysis.py's shape deliberately -- same SSE framing, same
partial-salvage-on-error philosophy -- so both tabs behave identically from
the frontend's point of view.

Ported from lemonade-prompt-optimizer (MIT); see backend/agent/promptlab.py,
backend/promptlab/store.py and backend/promptlab/rating.py for what came from
where.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse
from pydantic import BaseModel

from backend import config
from backend.agent import promptlab
from backend.agent import report as report_module
from backend.agent.lemonade import UsageLedger, make_client, stream_complete
from backend.core import activity, cancellation, errors, models
from backend.core.errors import ToolError
from backend.lemonade.endpoint import LemonadeEndpoint
from backend.promptlab import rating, store

log = logging.getLogger("halo-suite.api.promptlab")

router = APIRouter(prefix="/promptlab", tags=["promptlab"])

MAX_IDEA_CHARS = 4000


def _endpoint(request: Request) -> LemonadeEndpoint:
    ep = getattr(request.app.state, "lemonade_endpoint", None)
    if ep is None:
        raise errors.lemonade_unreachable("(not yet resolved)", "Lemonade endpoint resolution has not completed yet")
    return ep


class OptimizeRequest(BaseModel):
    model: str
    idea: str
    run_id: str | None = None


class CancelRequest(BaseModel):
    run_id: str


@router.post("/optimize/cancel")
async def cancel_optimize(body: CancelRequest):
    """Independent request-response call, not something inferred from the SSE
    connection's own state -- see backend/core/cancellation.py's docstring
    for why. The frontend calls this in addition to aborting its fetch."""
    cancellation.mark_cancelled(body.run_id)
    return models.ok({"cancelled": body.run_id})


@router.get("/models")
async def rated_models(request: Request):
    """The Analysis tab's catalog, plus a per-model rating derived from what
    this app has actually measured locally (see promptlab/rating.py)."""
    ep = _endpoint(request)
    headers = {"Authorization": f"Bearer {ep.api_key}"}
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(f"{ep.base_url}/models", headers=headers)
            resp.raise_for_status()
    except httpx.HTTPError as exc:
        raise errors.lemonade_unreachable(ep.base_url, str(exc)) from exc

    downloaded = [m for m in resp.json().get("data", []) if m.get("downloaded")]
    stats = store.get_model_stats()
    rated = [{**m, "rating": rating.rate_model(m, stats.get(m["id"]))} for m in downloaded]
    return models.ok({"models": rated, "recommended": rating.pick_recommended(rated)})


@router.post("/optimize")
async def optimize(request: Request, body: OptimizeRequest):
    """SSE: raw generation progress, then the parsed agent prompt + breakdown.

    Progress is streamed as raw text rather than buffered silently: the model
    emits one big JSON object that only becomes meaningful once complete, but
    on local hardware that can take a minute or more, and a frozen screen is
    indistinguishable from a hung request.
    """
    ep = _endpoint(request)

    idea = body.idea.strip()
    if not idea:
        raise ToolError(code=errors.ErrorCode.INVALID_VALUE, message="idea must not be empty")
    if len(idea) > MAX_IDEA_CHARS:
        raise ToolError(
            code=errors.ErrorCode.INVALID_VALUE,
            message=f"idea is {len(idea)} characters; maximum is {MAX_IDEA_CHARS}",
            hint="Prompt Lab expands a short idea -- paste less, or summarise it first.",
        )

    client = make_client(ep)
    run_id = body.run_id

    def cancelled() -> bool:
        return bool(run_id) and cancellation.is_cancelled(run_id)

    async def event_stream():
        def sse(payload: dict[str, Any]) -> str:
            return f"data: {json.dumps(payload)}\n\n"

        ledger = UsageLedger()
        raw_text = ""
        started = time.monotonic()
        ttft_ms: float | None = None
        activity.info("Prompt Lab run started", model=body.model)

        try:
            yield sse({"type": "stage", "stage": "generating"})
            messages = [
                {"role": "system", "content": promptlab.META_PROMPT_SYSTEM},
                {"role": "user", "content": promptlab.build_user_message(idea)},
            ]
            stream = stream_complete(
                client,
                model=body.model,
                messages=messages,
                stage="prompt_optimization",
                ledger=ledger,
                max_tokens=config.LEMONADE_PROMPTLAB_MAX_TOKENS,
            )
            async for chunk in stream:
                if ttft_ms is None:
                    # Measured here rather than inside the client: TTFT is
                    # "how long until the user sees something", which is this
                    # loop, not the moment the HTTP response header arrived.
                    ttft_ms = (time.monotonic() - started) * 1000
                raw_text += chunk
                yield sse({"type": "chunk", "text": chunk})
                if cancelled():
                    # An explicit signal from POST /optimize/cancel, checked
                    # here rather than inferred from the connection -- see
                    # backend/core/cancellation.py's docstring for why: two
                    # different transport-disconnect-based approaches were
                    # each verified live to never fire, even minutes after a
                    # real browser abort(). Recorded as "cancelled", not
                    # "error": rating.py explicitly treats "cancelled every
                    # attempt" differently from "errored every attempt" (a
                    # model that's merely slow and got interrupted hasn't
                    # been shown to be broken), so mislabelling this would
                    # poison that model's rating unfairly.
                    log.info("[promptlab] optimize cancelled by client (model=%s)", body.model)
                    activity.info("Prompt Lab run cancelled", model=body.model)
                    if raw_text:
                        yield sse(
                            _build_report(
                                idea,
                                body.model,
                                raw_text,
                                ledger,
                                started,
                                ttft_ms,
                                truncated=True,
                                truncation_reason="cancelled by user",
                                truncation_hint="Run it again if you want a complete result.",
                                outcome="cancelled",
                            )
                        )
                    else:
                        store.record_attempt(model=body.model, outcome="cancelled")
                    return

            yield sse(_build_report(idea, body.model, raw_text, ledger, started, ttft_ms, truncated=False))
        except ToolError as exc:
            log.warning("[promptlab] optimize failed: %s", exc)
            activity.warn("Prompt Lab run failed", model=body.model, code=exc.code)
            # Same rule as api/analysis.py: if real text already streamed it
            # is worth keeping. Unlike a report, partial output here is very
            # likely unparseable JSON -- _build_report handles that by
            # surfacing the raw text rather than pretending it parsed.
            if raw_text:
                yield sse(
                    _build_report(
                        idea,
                        body.model,
                        raw_text,
                        ledger,
                        started,
                        ttft_ms,
                        truncated=True,
                        truncation_reason=exc.message,
                        truncation_hint=exc.hint,
                    )
                )
            else:
                store.record_attempt(model=body.model, outcome="error")
                yield sse({"type": "error", "error": exc.to_dict()})
        except Exception as exc:  # pragma: no cover - defensive
            log.exception("[promptlab] optimize failed with an unhandled exception")
            activity.error("Prompt Lab run crashed", model=body.model, error=str(exc))
            store.record_attempt(model=body.model, outcome="error")
            yield sse({"type": "error", "error": {"code": "INTERNAL", "message": str(exc)}})
        finally:
            await client.close()
            if run_id:
                cancellation.clear(run_id)

    return StreamingResponse(event_stream(), media_type="text/event-stream")


def _build_report(
    idea: str,
    model: str,
    raw_text: str,
    ledger: UsageLedger,
    started: float,
    ttft_ms: float | None,
    *,
    truncated: bool,
    truncation_reason: str | None = None,
    truncation_hint: str | None = None,
    outcome: str = "success",
):
    """Parse, save, and record an attempt -- shared by a clean finish, a
    truncated-but-salvageable one, and a cancelled one. Returns the payload
    dict rather than yielding it: the cancellation path (see `optimize`
    above) calls this to save what streamed before the client disconnected,
    at a point where yielding an SSE frame is pointless -- the connection is
    already gone.
    """
    total_ms = (time.monotonic() - started) * 1000
    totals = ledger.totals
    out_tokens = totals.get("completion_tokens") or 0
    tokens_per_sec = (out_tokens / (total_ms / 1000)) if total_ms > 0 and out_tokens else None

    parsed = promptlab.parse_optimizer_output(raw_text)

    # Recorded for EVERY finished run, parsed or not: the rating's "% valid
    # JSON" signal is precisely the difference between these two outcomes,
    # so only recording successes would make every model look perfect. The
    # outcome itself is caller-supplied ("cancelled" from a user-aborted run
    # must not be recorded as "success" -- that's still a real distinction
    # rating.py's "cancelled vs errored" logic depends on).
    store.record_attempt(
        model=model,
        outcome=outcome,
        ttft_ms=ttft_ms,
        total_ms=total_ms,
        tokens_per_sec=tokens_per_sec,
        parsed_ok=parsed is not None,
    )

    if parsed is None:
        # The model ignored the strict-JSON instruction (or was cut off
        # mid-object). Surface the raw text instead of an empty pane -- it is
        # usually still readable prose the user can salvage by hand.
        activity.warn("Prompt Lab output was not valid JSON", model=model)
        return {
            "type": "done",
            "parsed": False,
            "raw_text": raw_text,
            "truncated": truncated,
            "truncation_reason": truncation_reason,
            "truncation_hint": truncation_hint,
            "usage": totals,
        }

    markdown = promptlab.build_markdown(idea, parsed)
    if truncated:
        markdown += (
            f"\n\n---\n\n> **Cut short:** {truncation_reason or 'the model stopped before finishing'}. "
            f"{truncation_hint or ''}\n"
        )
    path = report_module.save_report(markdown, reports_dir=config.PROMPTS_DIR)

    store.insert_session(
        {
            "id": path.stem,
            "model": model,
            "input": idea,
            "agent_prompt": parsed.agent_prompt,
            "breakdown": parsed.breakdown,
            "raw_output": raw_text,
            "ttft_ms": ttft_ms,
            "total_ms": total_ms,
            "input_tokens": totals.get("prompt_tokens"),
            "output_tokens": out_tokens,
            "tokens_per_sec": tokens_per_sec,
        }
    )
    activity.info("Prompt Lab run complete", model=model, id=path.stem)

    return {
        "type": "done",
        "parsed": True,
        "prompt_id": path.stem,
        "agent_prompt": parsed.agent_prompt,
        "breakdown": parsed.breakdown,
        "truncated": truncated,
        "truncation_reason": truncation_reason,
        "truncation_hint": truncation_hint,
        "usage": totals,
        "ttft_ms": ttft_ms,
        "total_ms": total_ms,
        "tokens_per_sec": tokens_per_sec,
    }


@router.get("/prompts")
async def list_prompts():
    """Session rows (model, preview, metrics) rather than bare filenames --
    the markdown file remains the artifact, this is its index."""
    return models.ok(store.list_sessions())


@router.get("/prompts/export")
async def export_prompts(format: str = "json"):
    """Download every saved session. Declared BEFORE /prompts/{id} so the
    literal path wins over the parameterised one -- otherwise "export" is
    swallowed as a prompt_id and this 404s."""
    sessions = store.all_sessions_full()
    if format == "json":
        return JSONResponse(
            content=sessions,
            headers={"Content-Disposition": 'attachment; filename="promptlab-export.json"'},
        )
    if format == "md":
        parts = []
        for s in sessions:
            parts.append(
                f"# {s['id']}\n\n"
                f"- Model: `{s['model']}`\n- Generated: {s['timestamp']}\n\n"
                f"## Original idea\n\n> {(s['input'] or '').strip()}\n\n"
                f"## Optimized agent prompt\n\n{s['agent_prompt'] or ''}\n\n"
                f"## Breakdown\n\n{s['breakdown'] or ''}\n"
            )
        return PlainTextResponse(
            "\n\n---\n\n".join(parts) or "_No saved prompts._\n",
            headers={"Content-Disposition": 'attachment; filename="promptlab-export.md"'},
        )
    return JSONResponse(
        status_code=400,
        content=models.fail(
            ToolError(code=errors.ErrorCode.INVALID_VALUE, message=f"unsupported format {format!r}; use json or md")
        ),
    )


@router.get("/telemetry")
async def telemetry():
    return models.ok(store.get_telemetry())


@router.get("/prompts/{prompt_id}")
async def get_prompt(prompt_id: str):
    text = report_module.read_report(prompt_id, reports_dir=config.PROMPTS_DIR)
    if text is None:
        return JSONResponse(
            status_code=404,
            content=models.fail(
                ToolError(code=errors.ErrorCode.NOT_SUPPORTED, message=f"prompt {prompt_id!r} not found")
            ),
        )
    return models.ok({"id": prompt_id, "markdown": text})


@router.delete("/prompts/{prompt_id}")
async def delete_prompt(prompt_id: str):
    store.delete_session(prompt_id)
    return models.ok({"deleted": prompt_id})
