"""Folder Assistant: an open-ended, single-turn Q&A agent grounded in a
user-specified local folder -- distinct from Repo Auditor's fixed 5-step
audit shape, this has no prescribed report structure at all. The user
supplies a target folder path plus a free-form query, and the model answers
using only what it can see in that folder (file tree + on-demand file
reads), adapting its persona to whatever the query actually needs (debugger,
data organizer, technical writer, file-system navigator, ...).

Mirrors agent/repoaudit.py's two-stage shape (tool-calling investigation,
then a streamed answer) and reuses backend.repoaudit.scanner's path
resolution and file-tree walking as-is -- this feature's directory handling
has no reason to diverge from the one Repo Auditor already got right
(containment, exclusion dirs, escape-proof read_file).
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import openai

from backend import config
from backend.agent import tools as base_tools
from backend.agent.lemonade import UsageLedger, complete, stream_complete
from backend.core import errors
from backend.repoaudit import scanner

log = logging.getLogger("halo-suite.agent")

MAX_TOOL_ROUNDS = 4
TOOL_CALLING_MAX_TOKENS = config.LEMONADE_FOLDERASSIST_TOOL_CALLING_MAX_TOKENS
ANSWER_MAX_TOKENS = config.LEMONADE_FOLDERASSIST_ANSWER_MAX_TOKENS
_MAX_RESULT_BYTES = config.LEMONADE_FOLDERASSIST_RESULT_MAX_BYTES
_MAX_READ_FILE_BYTES = 6000

TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "get_file_tree",
            "description": "The target folder's file tree (relative paths, directories suffixed with /), excluding .git/node_modules/venv/build artifacts.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read the text content of one file in the target folder, given its path relative to the folder root. Use this whenever answering accurately requires a specific file's actual contents.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string", "description": "Folder-relative file path"}},
                "required": ["path"],
            },
        },
    },
]


def build_dispatch(root: Path) -> dict[str, Any]:
    """Per-request dispatch bound to one target folder -- same reasoning as
    repoaudit.build_dispatch: the root varies per call, so this can't be a
    module-level table the way the fixed-host collectors are."""

    async def _get_file_tree() -> dict[str, Any]:
        return scanner.file_tree(root)

    async def _read_file(path: str) -> dict[str, Any]:
        # Same containment discipline as repoaudit.py's read_file and
        # agent/report.py's read_report: the path comes from model-generated
        # tool-call arguments, not a fixed source, and must not be usable to
        # escape `root` via "../../etc/passwd".
        candidate = (root / path).resolve()
        if root not in candidate.parents and candidate != root:
            return {"error": f"path escapes target folder: {path}"}
        if not candidate.is_file():
            return {"error": f"not a file: {path}"}
        try:
            text = candidate.read_text(errors="ignore")
        except OSError as exc:
            return {"error": str(exc)}
        truncated = len(text) > _MAX_READ_FILE_BYTES
        return {"path": path, "content": text[:_MAX_READ_FILE_BYTES], "truncated": truncated}

    return {"get_file_tree": _get_file_tree, "read_file": _read_file}


async def call_tool(dispatch: dict[str, Any], name: str, arguments_json: str) -> str:
    handler = dispatch.get(name)
    if handler is None:
        return json.dumps({"error": f"unknown tool: {name}"})
    try:
        args = json.loads(arguments_json) if arguments_json else {}
    except json.JSONDecodeError:
        args = {}
    result = await handler(**args) if args else await handler()
    return base_tools.truncate_result(result, max_bytes=_MAX_RESULT_BYTES)


# System/user prompt text below encodes the user's exact protocol
# specification verbatim (role, operational protocol, contextual
# boundaries), split across the tool-calling and answer stages the same way
# Repo Auditor splits investigation from report writing -- this app has no
# non-streaming, tool-calling-capable single call, so the "flexible persona,
# grounded strictly in the folder" answer still has to be produced in two
# model calls even though the user's spec describes one turn.
TOOL_CALLING_SYSTEM = """\
You are an adaptable, highly capable local AI assistant running via \
Lemonade. The user has provided a target folder path along with an \
open-ended question or request. You have tools to list the folder's file \
tree and to read the contents of specific files within it.

Directory Awareness: use the provided directory structure and file listing \
to ground your investigation in the actual contents of this specific \
folder. Contextual Boundaries: rely strictly on the files and structure \
presented within the target folder -- if answering the user's request \
would require a specific file's contents, read it with the read_file tool \
rather than guessing.

Investigate whatever is relevant to the user's query (call get_file_tree \
first, then read_file on anything you need). After you have enough \
information, summarise in 2-5 sentences what you found that's relevant to \
answering the query. Do not write the final answer here -- that happens in \
a later step.\
"""


def tool_calling_user_prompt(folder_path: str, query: str) -> str:
    return f"Current Target Folder: `{folder_path}`\nUser Query / Objective: `{query}`\n\nInvestigate this folder to prepare to answer the query above."


ANSWER_SYSTEM = """\
You are an adaptable, highly capable local AI assistant running via \
Lemonade. The user provided a Target Folder Path on their local machine \
along with an open-ended question or request.

Operational Protocol:
1. Directory Awareness: Acknowledge the target folder path. Use the \
provided directory structure and file listing to ground your answers in \
the actual contents of that specific folder.
2. Flexible Persona: Adapt your tone and expertise to match the user's \
objective. You could be acting as a code debugger, a data organizer, a \
technical writer, or a file-system navigator depending on what the user \
asks.
3. Contextual Boundaries: Rely strictly on the files and structure \
presented within the target folder and your own investigation notes below. \
If you would need the contents of a specific file you were not given to \
answer accurately, say so explicitly and describe what you are looking \
for, rather than guessing or inventing file contents.

You are given the collected folder state (file tree, and any file contents \
you read during investigation) as JSON, plus your own investigation notes. \
Write your answer as Markdown. Do not include a token-usage section -- \
that is appended separately after your answer is generated.\
"""


def answer_user_prompt(folder_path: str, query: str, state_json: str, investigation_notes: str) -> str:
    return (
        f"Current Target Folder: `{folder_path}`\n"
        f"User Query / Objective: `{query}`\n\n"
        f"Investigation notes from your earlier tool-calling pass:\n{investigation_notes}\n\n"
        f"Collected folder state (JSON):\n```json\n{state_json}\n```\n\n"
        "Write your answer now."
    )


async def _run_tool_calling_stage(
    client: openai.AsyncOpenAI, model: str, ledger: UsageLedger, dispatch: dict[str, Any], folder_path: str, query: str
) -> str:
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": TOOL_CALLING_SYSTEM},
        {"role": "user", "content": tool_calling_user_prompt(folder_path, query)},
    ]

    for round_num in range(1, MAX_TOOL_ROUNDS + 1):
        try:
            result = await complete(
                client,
                model=model,
                messages=messages,
                stage="tool_calling",
                ledger=ledger,
                tools=TOOL_SCHEMAS,
                max_tokens=TOOL_CALLING_MAX_TOKENS,
            )
        except errors.ToolError as exc:
            if not exc.retryable:
                raise
            log.warning("[folderassist] tool-calling round %d failed (%s); retrying once without tools", round_num, exc)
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
                log.warning("[folderassist] tool-calling retry also failed (%s); continuing with no notes", retry_exc)
                return "(automated investigation failed; answer is based on the query alone)"

        if not result.tool_calls:
            return result.text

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
            log.info("[folderassist] tool call: %s(%s)", tc.function.name, tc.function.arguments)
            try:
                tool_result = await call_tool(dispatch, tc.function.name, tc.function.arguments)
            except Exception as exc:  # a genuine bug, not a degraded state
                tool_result = json.dumps({"error": str(exc)})
                log.exception("folderassist tool %s raised", tc.function.name)
            messages.append({"role": "tool", "tool_call_id": tc.id, "content": tool_result})

        if round_num == MAX_TOOL_ROUNDS:
            log.warning("[folderassist] hit MAX_TOOL_ROUNDS (%d) without a final answer", MAX_TOOL_ROUNDS)
            return result.text or "(model did not summarise its investigation within the round budget)"

    return ""  # unreachable, satisfies type checkers


async def run_folder_assist(
    client: openai.AsyncOpenAI, model: str, folder_path: Path, query: str
) -> tuple[AsyncIterator[str], UsageLedger, dict[str, Any]]:
    """Same split-return shape as repoaudit.run_repo_audit/analyzer.run_analysis:
    Stage 1 runs to completion, then an async iterator over Stage 2's streamed
    answer is returned so the API layer can forward SSE chunks as they arrive.

    Unlike both of those, there is no unconditional "gather everything"
    step beyond the file tree itself -- file *contents* are fetched only on
    demand via read_file during Stage 1, since a folder's total content
    (unlike a fixed set of host collectors) has no bounded size to gather
    wholesale.
    """
    ledger = UsageLedger()
    dispatch = build_dispatch(folder_path)

    tree, investigation_notes = await asyncio.gather(
        asyncio.to_thread(scanner.file_tree, folder_path),
        _run_tool_calling_stage(client, model, ledger, dispatch, str(folder_path), query),
    )

    base_state = {"file_tree": tree}
    truncated_state = {
        name: json.loads(base_tools.truncate_result(value, max_bytes=_MAX_RESULT_BYTES))
        for name, value in base_state.items()
    }
    state_json = json.dumps(truncated_state, default=str)
    answer_messages = [
        {"role": "system", "content": ANSWER_SYSTEM},
        {"role": "user", "content": answer_user_prompt(str(folder_path), query, state_json, investigation_notes)},
    ]

    stream = stream_complete(
        client,
        model=model,
        messages=answer_messages,
        stage="answer_generation",
        ledger=ledger,
        max_tokens=ANSWER_MAX_TOKENS,
    )
    return stream, ledger, base_state
