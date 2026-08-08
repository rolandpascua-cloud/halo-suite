"""Repo Auditor: tool schemas over backend.repoaudit.scanner, plus the
system/user prompts driving a two-stage pipeline that mirrors
agent/analyzer.py's shape (investigation via tool calls, then a streamed
report) -- reusing complete()/stream_complete()/UsageLedger as-is.

The report system prompt encodes the user's exact 5-step audit structure
verbatim, since it was specified precisely, including starting with the file
tree listing.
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
TOOL_CALLING_MAX_TOKENS = config.LEMONADE_REPOAUDIT_TOOL_CALLING_MAX_TOKENS
REPORT_MAX_TOKENS = config.LEMONADE_REPOAUDIT_REPORT_MAX_TOKENS

TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "get_file_tree",
            "description": "The repository's file tree (relative paths, directories suffixed with /), excluding .git/node_modules/venv/build artifacts.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_dependency_manifests",
            "description": "Parsed/raw contents of dependency manifests found in the repo (package.json, requirements.txt, pyproject.toml, go.mod, Cargo.toml, etc.).",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_hotspots",
            "description": "The largest source files by line count -- a cheap proxy for complexity/maintenance risk, to shortlist candidates for closer review.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_entry_points",
            "description": "Filenames matching common entry-point conventions across ecosystems (main.py, index.js, main.go, etc.).",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read the text content of one file in the repo, given its path relative to the repo root. Use this to inspect hotspot files or manifests more closely.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string", "description": "Repo-relative file path"}},
                "required": ["path"],
            },
        },
    },
]

# A repo audit's tool results (file trees, manifests) are naturally larger
# than the host collectors' -- given a separate, wider budget rather than
# reusing config.LEMONADE_TOOL_RESULT_MAX_BYTES verbatim.
_MAX_RESULT_BYTES = config.LEMONADE_REPOAUDIT_RESULT_MAX_BYTES
_MAX_READ_FILE_BYTES = 6000


def build_dispatch(root: Path) -> dict[str, Any]:
    """A fresh dispatch table bound to one repo root -- unlike the host
    collectors (fixed paths, module-level dispatch is fine), this needs a
    per-request root, so it's built per audit run rather than at import time."""

    async def _get_file_tree() -> dict[str, Any]:
        return scanner.file_tree(root)

    async def _get_dependency_manifests() -> dict[str, Any]:
        return scanner.dependency_manifests(root)

    async def _get_hotspots() -> dict[str, Any]:
        return scanner.hotspots(root)

    async def _get_entry_points() -> dict[str, Any]:
        return scanner.entry_points(root)

    async def _read_file(path: str) -> dict[str, Any]:
        # Same containment discipline as agent/report.py's read_report: the
        # path comes from model-generated tool-call arguments, not a fixed
        # source, and must not be usable to escape `root` via "../../etc/passwd".
        candidate = (root / path).resolve()
        if root not in candidate.parents and candidate != root:
            return {"error": f"path escapes repo root: {path}"}
        if not candidate.is_file():
            return {"error": f"not a file: {path}"}
        try:
            text = candidate.read_text(errors="ignore")
        except OSError as exc:
            return {"error": str(exc)}
        truncated = len(text) > _MAX_READ_FILE_BYTES
        return {"path": path, "content": text[:_MAX_READ_FILE_BYTES], "truncated": truncated}

    return {
        "get_file_tree": _get_file_tree,
        "get_dependency_manifests": _get_dependency_manifests,
        "get_hotspots": _get_hotspots,
        "get_entry_points": _get_entry_points,
        "read_file": _read_file,
    }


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


TOOL_CALLING_SYSTEM = """\
You are a senior software architect investigating a local code repository \
before writing an architectural audit. You have tools to list the file \
tree, read dependency manifests, find the largest/most complex files, find \
likely entry points, and read specific file contents.

Investigate enough to understand the repo's structure, tech stack, and \
riskiest files. Prefer calling get_file_tree first. After you have enough \
information, summarise in 3-6 sentences what you found: the tech stack, \
apparent architecture/design pattern, and which files look highest-risk. Do \
not write the full audit here -- that happens in a later step.\
"""

TOOL_CALLING_USER = "Investigate this repository's structure, dependencies, and complexity hotspots."

REPORT_SYSTEM = """\
You are a senior software architect producing a comprehensive architectural \
audit of a code repository. You are given the repository's collected state \
as JSON (file tree, dependency manifests, hotspot file rankings, entry \
points) plus your own earlier investigation notes.

Perform a comprehensive architectural audit of this repository. Follow \
these steps, using these exact section headings, in order:

## 1. Repository Mapping
Start by listing the file tree structure so the reader can confirm you have \
the right context. Then identify the core components, entry points, and \
primary data flow.

## 2. Dependency Analysis
Analyze the package.json / requirements.txt / go.mod (or equivalent) to \
assess the tech stack's maturity and potential supply chain risks.

## 3. Design Pattern Identification
Identify the patterns used (e.g. MVC, Clean Architecture, Event-Driven) and \
comment on how strictly they are being followed.

## 4. Critical Path/Hotspot Analysis
Identify the 3 most complex files or modules that represent the highest \
risk for bugs or maintenance difficulty.

## 5. Recommendation
Provide a prioritized list of refactoring suggestions based on modern best \
practices for this specific language/framework.

Ground every claim in the collected data -- do not invent files, dependencies, \
or patterns that aren't present in what you were given. Do not include a \
token-usage section -- that is appended separately after your report is \
generated. Write only the Markdown body, starting with the "## 1. Repository \
Mapping" heading.\
"""


def report_user_prompt(repo_path: str, state_json: str, investigation_notes: str) -> str:
    return (
        f"Repository path: {repo_path}\n\n"
        f"Investigation notes from your earlier tool-calling pass:\n{investigation_notes}\n\n"
        f"Complete collected repository state (JSON):\n```json\n{state_json}\n```\n\n"
        "Write the audit now."
    )


async def _gather_base_state(root: Path) -> dict[str, Any]:
    """The scanner-only facts, gathered unconditionally (no tokens spent) so
    Stage 2 always has complete structural data regardless of what the model
    chose to investigate via tool calls -- same guarantee as
    analyzer.py's _gather_full_state. read_file is deliberately excluded:
    it's investigative, not structural, and has no fixed "gather all" form."""
    tree, manifests, hot, entries = await asyncio.gather(
        scanner_to_thread(scanner.file_tree, root),
        scanner_to_thread(scanner.dependency_manifests, root),
        scanner_to_thread(scanner.hotspots, root),
        scanner_to_thread(scanner.entry_points, root),
    )
    return {
        "file_tree": tree,
        "dependency_manifests": manifests,
        "hotspots": hot,
        "entry_points": entries,
    }


async def scanner_to_thread(fn, root: Path) -> Any:
    return await asyncio.to_thread(fn, root)


async def _run_tool_calling_stage(
    client: openai.AsyncOpenAI, model: str, ledger: UsageLedger, dispatch: dict[str, Any]
) -> str:
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": TOOL_CALLING_SYSTEM},
        {"role": "user", "content": TOOL_CALLING_USER},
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
            log.warning("[repoaudit] tool-calling round %d failed (%s); retrying once without tools", round_num, exc)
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
                log.warning("[repoaudit] tool-calling retry also failed (%s); continuing with no notes", retry_exc)
                return "(automated investigation failed; audit is based on collected repo state only)"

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
            log.info("[repoaudit] tool call: %s(%s)", tc.function.name, tc.function.arguments)
            try:
                tool_result = await call_tool(dispatch, tc.function.name, tc.function.arguments)
            except Exception as exc:  # a genuine bug, not a degraded state
                tool_result = json.dumps({"error": str(exc)})
                log.exception("repoaudit tool %s raised", tc.function.name)
            messages.append({"role": "tool", "tool_call_id": tc.id, "content": tool_result})

        if round_num == MAX_TOOL_ROUNDS:
            log.warning("[repoaudit] hit MAX_TOOL_ROUNDS (%d) without a final answer", MAX_TOOL_ROUNDS)
            return result.text or "(model did not summarise its investigation within the round budget)"

    return ""  # unreachable, satisfies type checkers


async def run_repo_audit(
    client: openai.AsyncOpenAI, model: str, repo_path: Path
) -> tuple[AsyncIterator[str], UsageLedger, dict[str, Any]]:
    """Mirrors analyzer.run_analysis's split-return shape: Stage 1 (tool
    calling) runs to completion, then an async iterator over Stage 2's
    streamed audit text is returned so the API layer can start forwarding
    SSE chunks as soon as they arrive."""
    ledger = UsageLedger()
    dispatch = build_dispatch(repo_path)

    base_state, investigation_notes = await asyncio.gather(
        _gather_base_state(repo_path),
        _run_tool_calling_stage(client, model, ledger, dispatch),
    )

    # Same truncate-before-embedding discipline as analyzer.py: an untruncated
    # file tree/manifest dump can be large enough to blow a small deployment's
    # real context ceiling with no clean error.
    truncated_state = {
        name: json.loads(base_tools.truncate_result(value, max_bytes=_MAX_RESULT_BYTES))
        for name, value in base_state.items()
    }
    state_json = json.dumps(truncated_state, default=str)
    report_messages = [
        {"role": "system", "content": REPORT_SYSTEM},
        {"role": "user", "content": report_user_prompt(str(repo_path), state_json, investigation_notes)},
    ]

    stream = stream_complete(
        client,
        model=model,
        messages=report_messages,
        stage="report_generation",
        ledger=ledger,
        max_tokens=REPORT_MAX_TOKENS,
    )
    return stream, ledger, base_state
