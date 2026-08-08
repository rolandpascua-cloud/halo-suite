"""Lemonade chat-completion client + per-stage token accounting.

Uses AsyncOpenAI, not the sync client -- this app is FastAPI/async, and a
sync HTTP call blocking on a multi-minute generation would freeze the event
loop for every other request the whole time it ran (verified: report
generation runs several minutes at the ~7.4 tok/s measured on the loadable
model here).

Three response-shape behaviours below are handled because they were
reproduced directly against this server, not assumed:

1. ``delta.content``/``message.content`` can be empty while
   ``reasoning_content`` holds the entire response (Qwen3.6-27B-MTP is a
   reasoning model whose answer streams entirely through the latter field).
   Falling back to reasoning_content is required, not defensive.
2. ``finish_reason == "length"`` means the response was cut off mid-thought
   by the token cap -- shipping that as a "complete" report would be wrong,
   so it raises a typed error instead.
3. A model that fails to load (e.g. registered against a missing local path)
   surfaces as HTTP 500 (openai.InternalServerError) with a body shaped
   {"error": {"code": "model_load_error", "message": ...}} -- not a 200, and
   not a generic exception; caught explicitly so the UI can show Lemonade's
   own message verbatim instead of a stack trace.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any

import httpx
import openai

from backend import config
from backend.core import errors
from backend.lemonade.endpoint import LemonadeEndpoint

log = logging.getLogger("halo-suite.agent")


@dataclass
class UsageRow:
    stage: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    wall_ms: float


@dataclass
class UsageLedger:
    """Accumulates one row per (stage, model) call. Powers the report's
    'Token Usage Estimate' footer -- see agent/report.py."""

    rows: list[UsageRow] = field(default_factory=list)

    def record(self, stage: str, model: str, usage: Any, wall_ms: float) -> None:
        self.rows.append(
            UsageRow(
                stage=stage,
                model=model,
                prompt_tokens=getattr(usage, "prompt_tokens", 0) or 0,
                completion_tokens=getattr(usage, "completion_tokens", 0) or 0,
                total_tokens=getattr(usage, "total_tokens", 0) or 0,
                wall_ms=wall_ms,
            )
        )

    @property
    def totals(self) -> dict[str, int | float]:
        return {
            "prompt_tokens": sum(r.prompt_tokens for r in self.rows),
            "completion_tokens": sum(r.completion_tokens for r in self.rows),
            "total_tokens": sum(r.total_tokens for r in self.rows),
            "wall_ms": sum(r.wall_ms for r in self.rows),
        }


@dataclass
class CompletionResult:
    text: str
    finish_reason: str | None
    tool_calls: list[Any]
    usage: Any


def make_client(endpoint: LemonadeEndpoint) -> openai.AsyncOpenAI:
    return openai.AsyncOpenAI(
        base_url=endpoint.base_url,
        api_key=endpoint.api_key,
        # config.LEMONADE_REQUEST_TIMEOUT, not the more common 120s default
        # guidance: measured throughput on CPU/iGPU inference can be as low as
        # ~7.4 tok/s, so a large HALO_SUITE_REPORT_MAX_TOKENS can take many
        # minutes. A too-short timeout aborts generation mid-report and looks
        # like a connection failure, not what's actually happening.
        http_client=httpx.AsyncClient(timeout=config.LEMONADE_REQUEST_TIMEOUT),
    )


def _extract_text(message_or_delta: Any) -> str:
    """content, falling back to reasoning_content. Never treat an empty
    content as the final answer without checking the fallback first."""
    content = getattr(message_or_delta, "content", None) or ""
    if content:
        return content
    return getattr(message_or_delta, "reasoning_content", None) or ""


async def _wrap_call(coro, *, model: str, base_url: str):
    try:
        return await coro
    except openai.APIStatusError as exc:
        body = exc.body if isinstance(exc.body, dict) else {}
        # Lemonade's own error envelope: {"code": ..., "message": ..., "type": "model_load_error", ...}
        # (the SDK unwraps the outer {"error": {...}} already into exc.body).
        code = body.get("code") or body.get("type")
        message = body.get("message") or str(exc)
        if code == "model_load_error":
            raise errors.model_load_error(model, message) from exc
        raise errors.ToolError(
            code=errors.ErrorCode.TOOL_FAILED,
            message=f"Lemonade returned HTTP {exc.status_code} for {model}: {message}",
            retryable=exc.status_code >= 500,
            detail={"status_code": exc.status_code, "lemonade_code": code},
        ) from exc
    except (openai.APIConnectionError, httpx.HTTPError) as exc:
        raise errors.lemonade_unreachable(base_url, str(exc)) from exc


async def complete(
    client: openai.AsyncOpenAI,
    *,
    model: str,
    messages: list[dict[str, Any]],
    stage: str,
    ledger: UsageLedger,
    tools: list[dict[str, Any]] | None = None,
    max_tokens: int | None = None,
    temperature: float = 0.3,
) -> CompletionResult:
    """Non-streaming completion, for the tool-calling stage (short, and the
    caller needs the whole tool_calls list at once anyway -- there is no
    meaningful "partial" tool call to show a user)."""
    started = time.monotonic()
    kwargs: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
    }
    if tools:
        kwargs["tools"] = tools
        kwargs["tool_choice"] = "auto"
    if max_tokens:
        kwargs["max_tokens"] = max_tokens

    resp = await _wrap_call(client.chat.completions.create(**kwargs), model=model, base_url=str(client.base_url))
    wall_ms = (time.monotonic() - started) * 1000

    # Reproduced directly against this server: a malformed response can come
    # back as HTTP 200 with a well-formed envelope but choices=None/[] rather
    # than raising. Indexing that unconditionally crashes the whole analysis
    # on what should be a retryable, reported failure.
    if not resp.choices:
        raise errors.ToolError(
            code=errors.ErrorCode.TOOL_FAILED,
            message=f"{model} returned a response with no choices (stage={stage})",
            retryable=True,
            detail={"raw_response": resp.model_dump_json()[:1500]},
        )

    choice = resp.choices[0]
    ledger.record(stage, model, resp.usage, wall_ms)

    text = _extract_text(choice.message)
    tool_calls = list(choice.message.tool_calls or [])

    if choice.finish_reason == "length" and not tool_calls:
        raise errors.model_truncated(
            model,
            max_tokens or 0,
            completion_tokens=getattr(resp.usage, "completion_tokens", None),
            prompt_tokens=getattr(resp.usage, "prompt_tokens", None),
        )
    if not text and not tool_calls:
        raise errors.ToolError(
            code=errors.ErrorCode.TOOL_FAILED,
            message=f"{model} returned an empty response (finish_reason={choice.finish_reason})",
            retryable=True,
        )

    return CompletionResult(text=text, finish_reason=choice.finish_reason, tool_calls=tool_calls, usage=resp.usage)


async def stream_complete(
    client: openai.AsyncOpenAI,
    *,
    model: str,
    messages: list[dict[str, Any]],
    stage: str,
    ledger: UsageLedger,
    max_tokens: int | None = None,
    temperature: float = 0.4,
):
    """Streaming completion, for the (long) report-generation stage. Yields
    text chunks as they arrive so the UI can show live progress instead of a
    frozen screen for several minutes; records usage from the final chunk.

    Reproduced directly against this server: an empty streamed response
    (zero content chunks, finish_reason=None, HTTP 200 throughout) is
    possible on an otherwise-healthy connection, not just for the
    tool-calling stage -- see complete()'s analogous handling. One retry is
    attempted, but ONLY before any real content has been yielded to the
    caller: chunks already sent to an SSE client can't be un-sent, so a
    retry after partial output would either duplicate or corrupt what the
    user already saw. Once the first real piece arrives, this switches to a
    pure passthrough with no further retry.
    """
    for attempt in (1, 2):
        started = time.monotonic()
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if max_tokens:
            kwargs["max_tokens"] = max_tokens

        stream = await _wrap_call(
            client.chat.completions.create(**kwargs), model=model, base_url=str(client.base_url)
        )

        finish_reason: str | None = None
        usage = None
        full_text = ""
        mid_stream_error: openai.APIError | None = None
        try:
            async for chunk in stream:
                if chunk.usage:
                    usage = chunk.usage
                if not chunk.choices:
                    continue
                piece = _extract_text(chunk.choices[0].delta)
                if piece:
                    full_text += piece
                    yield piece
                if chunk.choices[0].finish_reason:
                    finish_reason = chunk.choices[0].finish_reason
        except openai.APIError as exc:
            # _wrap_call only covers the initial create() call, not iterating
            # the stream it returns -- a failure mid-iteration (reproduced
            # directly: "Context size has been exceeded" from llama-server,
            # raised by the SDK's streaming iterator, not a normal HTTP
            # error) bypassed error normalization entirely before this and
            # surfaced as a raw, untyped exception with no partial-content
            # salvage. Caught here so it gets the same typed-error treatment
            # as every other Lemonade failure; the caller (api/analysis.py)
            # already has whatever was yielded above via its own accumulator,
            # so nothing already streamed to the browser is lost.
            mid_stream_error = exc

        wall_ms = (time.monotonic() - started) * 1000
        if usage is not None:
            ledger.record(stage, model, usage, wall_ms)

        if mid_stream_error is not None:
            raise errors.ToolError(
                code=errors.ErrorCode.TOOL_FAILED,
                message=f"{model} stream failed: {mid_stream_error}",
                hint="The deployment's model server reported this mid-generation; it is not a bug in halo-suite's request.",
                retryable=True,
                detail={"model": model, "sdk_error": str(mid_stream_error)},
            )

        if finish_reason == "length":
            raise errors.model_truncated(
                model,
                max_tokens or 0,
                completion_tokens=getattr(usage, "completion_tokens", None),
                prompt_tokens=getattr(usage, "prompt_tokens", None),
            )

        # Reproduced directly, with real content genuinely cut off mid-sentence:
        # a stream can end -- no more chunks, HTTP connection closes cleanly --
        # without EVER sending a finish_reason or a usage chunk, despite
        # `stream_options: {include_usage: true}` being requested. Silently
        # treating this as success (the code here before this fix) means a
        # truncated report gets saved and shown as complete, and its token
        # cost vanishes from the ledger entirely -- worse than the ordinary
        # finish_reason="length" case, not better, because nothing signals
        # that anything went wrong. The server never confirmed *why* it
        # stopped, so this can't distinguish "hit max_tokens" from "hit the
        # real context ceiling" the way the finish_reason="length" branch
        # above can -- it reports the requested cap as the best available
        # explanation rather than claiming false certainty.
        if full_text and finish_reason is None and usage is None and max_tokens:
            log.warning(
                "[agent] %s stream for %s ended with content but no finish_reason/usage "
                "(stream_options.include_usage was set) -- treating as truncated",
                stage,
                model,
            )
            raise errors.model_truncated(model, max_tokens)

        if full_text:
            return  # happy path

        if attempt == 1:
            log.warning(
                "[agent] %s stage got an empty streamed response (finish_reason=%s); retrying once",
                stage,
                finish_reason,
            )
            continue

        raise errors.ToolError(
            code=errors.ErrorCode.TOOL_FAILED,
            message=f"{model} returned an empty streamed response (finish_reason={finish_reason})",
            retryable=True,
        )
