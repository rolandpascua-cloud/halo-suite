"""Folder Assistant: path validation, SSE open-ended Q&A run (with
cancellation), and session history -- mirrors backend/api/repoaudit.py's
shape (same _build_report/salvage pattern, same explicit-token cancellation
from backend/core/cancellation.py) with a free-form query in place of a
fixed 5-step audit."""

from __future__ import annotations

import json
import logging
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel

from backend import config
from backend.agent import report as report_module
from backend.agent.folderassist import run_folder_assist
from backend.agent.lemonade import make_client
from backend.core import cancellation, errors, models
from backend.core.errors import ToolError
from backend.lemonade.endpoint import LemonadeEndpoint
from backend.repoaudit.scanner import RepoPathError, resolve_repo_path

log = logging.getLogger("halo-suite.api.folderassist")

router = APIRouter(prefix="/folderassist", tags=["folderassist"])


def _endpoint(request: Request) -> LemonadeEndpoint:
    ep = getattr(request.app.state, "lemonade_endpoint", None)
    if ep is None:
        raise errors.lemonade_unreachable("(not yet resolved)", "Lemonade endpoint resolution has not completed yet")
    return ep


class ValidateRequest(BaseModel):
    path: str


@router.post("/validate")
async def validate_path(body: ValidateRequest):
    try:
        resolved = resolve_repo_path(body.path)
    except RepoPathError as exc:
        return models.ok({"valid": False, "reason": str(exc)})
    return models.ok({"valid": True, "resolved_path": str(resolved)})


class RunRequest(BaseModel):
    model: str
    path: str
    query: str
    run_id: str | None = None


class CancelRequest(BaseModel):
    run_id: str


@router.post("/run/cancel")
async def cancel_run(body: CancelRequest):
    cancellation.mark_cancelled(body.run_id)
    return models.ok({"cancelled": body.run_id})


def _build_report(
    model: str,
    folder_path: str,
    query: str,
    body_text: str,
    ledger,
    *,
    truncated: bool,
    truncation_reason: str | None = None,
    truncation_hint: str | None = None,
):
    """Same shared-shape helper as api/analysis.py's and api/repoaudit.py's --
    see analysis.py's docstring for why this returns a dict instead of
    yielding, and why the salvage rule applies uniformly to a clean finish,
    a truncated one, and a cancelled one."""
    header = (
        f"# Folder Assistant\n\n"
        f"| | |\n|---|---|\n"
        f"| Target folder | `{folder_path}` |\n"
        f"| Query | {query} |\n"
        f"| Model | `{model}` |\n\n"
        "---\n\n"
    )
    footer = report_module.build_token_footer(ledger)
    notice = (
        f"\n\n---\n\n> **Answer cut short:** {truncation_reason or 'the model hit its completion token cap before finishing'}. "
        "What's above is real, generated content -- not a complete answer. "
        f"{truncation_hint or 'Raise the completion token limit and try again for a complete one.'}\n"
        if truncated
        else ""
    )
    full_text = header + body_text + notice + footer

    path = report_module.save_report(full_text, reports_dir=config.FOLDERASSIST_DIR)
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
    """SSE stream of the answer -- same framing and cancellation mechanism as
    /analysis/run and /repoaudit/run (see backend/core/cancellation.py for
    why explicit tokens are used instead of transport-disconnect detection)."""
    if not body.query or not body.query.strip():
        return JSONResponse(
            status_code=400,
            content=models.fail(ToolError(code=errors.ErrorCode.NOT_SUPPORTED, message="query must not be empty")),
        )
    try:
        folder_path = resolve_repo_path(body.path)
    except RepoPathError as exc:
        return JSONResponse(
            status_code=400,
            content=models.fail(ToolError(code=errors.ErrorCode.NOT_SUPPORTED, message=str(exc))),
        )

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
            stream, ledger, _base_state = await run_folder_assist(client, body.model, folder_path, body.query)

            yield sse({"type": "stage", "stage": "generating"})
            async for chunk in stream:
                body_text += chunk
                yield sse({"type": "chunk", "text": chunk})
                if cancelled():
                    log.info("[folderassist] run cancelled by client (model=%s, path=%s)", body.model, folder_path)
                    if body_text and ledger is not None:
                        yield sse(
                            _build_report(
                                body.model,
                                str(folder_path),
                                body.query,
                                body_text,
                                ledger,
                                truncated=True,
                                truncation_reason="cancelled by user",
                                truncation_hint="Run it again if you want a complete answer.",
                            )
                        )
                    return

            yield sse(_build_report(body.model, str(folder_path), body.query, body_text, ledger, truncated=False))
        except ToolError as exc:
            log.warning("[folderassist] run failed: %s", exc)
            if body_text and ledger is not None:
                yield sse(
                    _build_report(
                        body.model,
                        str(folder_path),
                        body.query,
                        body_text,
                        ledger,
                        truncated=True,
                        truncation_reason=exc.message,
                        truncation_hint=exc.hint,
                    )
                )
            else:
                yield sse({"type": "error", "error": exc.to_dict()})
        except Exception as exc:  # pragma: no cover - defensive
            log.exception("[folderassist] run failed with an unhandled exception")
            yield sse({"type": "error", "error": {"code": "INTERNAL", "message": str(exc)}})
        finally:
            await client.close()
            if run_id:
                cancellation.clear(run_id)

    return StreamingResponse(event_stream(), media_type="text/event-stream")


@router.get("/reports")
async def list_reports():
    return models.ok(report_module.list_reports(reports_dir=config.FOLDERASSIST_DIR))


@router.get("/reports/{report_id}")
async def get_report(report_id: str):
    text = report_module.read_report(report_id, reports_dir=config.FOLDERASSIST_DIR)
    if text is None:
        return JSONResponse(
            status_code=404,
            content=models.fail(
                ToolError(code=errors.ErrorCode.NOT_SUPPORTED, message=f"report {report_id!r} not found")
            ),
        )
    return models.ok({"id": report_id, "markdown": text})
