"""Two-stage analysis orchestration.

Stage 1 (Tool Calling) lets the model decide what to investigate and is
metered as its own ledger stage -- this is a real, separately-billed
round-trip, not a formality. Independently of what the model chose to call,
every Step-2 collector is also gathered directly (no tokens spent) so Stage 2
always has the complete picture even if the model declined every tool or ran
out of rounds -- a model that under-investigates should degrade the report's
insight, not its factual completeness.

Stage 2 (Report Generation) streams the Markdown body from the full state
plus the model's own Stage 1 notes.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import openai

from backend import config
from backend.agent import prompts, tools
from backend.agent.lemonade import UsageLedger, complete, stream_complete
from backend.core import errors

log = logging.getLogger("halo-suite.agent")

MAX_TOOL_ROUNDS = 4
# Sourced from config: see LEMONADE_*_MAX_TOKENS there for why these are
# deliberately conservative (a verified small --ctx-size deployment).
TOOL_CALLING_MAX_TOKENS = config.LEMONADE_TOOL_CALLING_MAX_TOKENS
REPORT_MAX_TOKENS = config.LEMONADE_REPORT_MAX_TOKENS


@dataclass
class AnalysisResult:
    report_body: str
    ledger: UsageLedger
    investigation_notes: str
    full_state: dict[str, Any]


async def _gather_full_state() -> dict[str, Any]:
    """Every collector, unconditionally, in parallel. This is what guarantees
    Stage 2 completeness regardless of Stage 1's tool-calling behaviour."""
    names = list(tools.TOOL_DISPATCH.keys())
    results = await asyncio.gather(*(tools.TOOL_DISPATCH[name]() for name in names))
    return dict(zip(names, results, strict=True))


async def _run_tool_calling_stage(
    client: openai.AsyncOpenAI, model: str, ledger: UsageLedger
) -> str:
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": prompts.TOOL_CALLING_SYSTEM},
        {"role": "user", "content": prompts.TOOL_CALLING_USER},
    ]

    for round_num in range(1, MAX_TOOL_ROUNDS + 1):
        try:
            result = await complete(
                client,
                model=model,
                messages=messages,
                stage="tool_calling",
                ledger=ledger,
                tools=tools.TOOL_SCHEMAS,
                max_tokens=TOOL_CALLING_MAX_TOKENS,
            )
        except errors.ToolError as exc:
            if not exc.retryable:
                raise  # e.g. model_load_error -- retrying would fail identically
            # Reproduced directly against this server: once the accumulated
            # tool-result context grows past a couple of rounds, a follow-up
            # call with `tools` attached can come back HTTP 200 with
            # choices=None -- consistently, not as a one-off flake (a bare
            # retry with the same request shape hit the same error). Retrying
            # WITHOUT `tools` sidesteps that combination and also naturally
            # ends the loop, since no further tool_calls can come back.
            log.warning(
                "[agent] tool-calling round %d failed (%s); retrying once without tools", round_num, exc
            )
            try:
                result = await complete(
                    client,
                    model=model,
                    messages=[*messages, {"role": "user", "content": "Summarise what you have found so far."}],
                    stage="tool_calling",
                    ledger=ledger,
                    max_tokens=TOOL_CALLING_MAX_TOKENS,
                )
                return result.text
            except errors.ToolError as retry_exc:
                # This stage's output is a "nice to have" narrative -- Stage 2
                # gets the complete, guaranteed-correct data regardless (see
                # _gather_full_state in run_analysis). Degrade to no notes
                # rather than failing the whole analysis over this stage.
                log.warning("[agent] tool-calling retry also failed (%s); continuing with no notes", retry_exc)
                return "(automated investigation failed; report is based on collected system state only)"

        if not result.tool_calls:
            return result.text

        # Record the assistant's tool-call turn, then each tool's result, in
        # the shape the API requires for a valid follow-up call.
        messages.append(
            {
                "role": "assistant",
                "content": result.text or None,
                "tool_calls": [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {"name": tc.function.name, "arguments": tc.function.arguments},
                    }
                    for tc in result.tool_calls
                ],
            }
        )
        for tc in result.tool_calls:
            log.info("[agent] tool call: %s", tc.function.name)
            try:
                tool_result = await tools.call_tool(tc.function.name)
            except Exception as exc:  # a genuine collector bug, not a degraded state
                tool_result = json.dumps({"error": str(exc)})
                log.exception("tool %s raised", tc.function.name)
            messages.append({"role": "tool", "tool_call_id": tc.id, "content": tool_result})

        if round_num == MAX_TOOL_ROUNDS:
            log.warning("[agent] hit MAX_TOOL_ROUNDS (%d) without a final answer", MAX_TOOL_ROUNDS)
            return result.text or "(model did not summarise its investigation within the round budget)"

    return ""  # unreachable, satisfies type checkers


async def run_analysis(
    client: openai.AsyncOpenAI, model: str
) -> tuple[AsyncIterator[str], UsageLedger, dict[str, Any]]:
    """Runs Stage 1 to completion (it's short), then returns an async
    iterator over Stage 2's streamed report text plus the shared ledger.

    Splitting the return this way lets the API layer start forwarding SSE
    events the moment Stage 2's first chunk arrives, rather than buffering
    the whole report before the first byte goes out.
    """
    ledger = UsageLedger()

    full_state, investigation_notes = await asyncio.gather(
        _gather_full_state(),
        _run_tool_calling_stage(client, model, ledger),
    )

    # full_state (returned to the caller below) stays untruncated -- but the
    # prompt embeds a per-collector-truncated copy via the same budget the
    # tool-calling stage uses (tools.truncate_result), for the same reason:
    # an untruncated ~40KB/~10K-token state blew straight past the verified
    # 4096-token deployment context here with no clean error, just an empty
    # response. See config.LEMONADE_TOOL_RESULT_MAX_BYTES.
    truncated_state = {name: json.loads(tools.truncate_result(value)) for name, value in full_state.items()}
    state_json = json.dumps(truncated_state, default=str)
    report_messages = [
        {"role": "system", "content": prompts.REPORT_SYSTEM},
        {"role": "user", "content": prompts.report_user_prompt(state_json, investigation_notes)},
    ]

    stream = stream_complete(
        client,
        model=model,
        messages=report_messages,
        stage="report_generation",
        ledger=ledger,
        max_tokens=REPORT_MAX_TOKENS,
    )
    return stream, ledger, full_state
