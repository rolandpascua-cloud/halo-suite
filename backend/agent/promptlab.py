"""Prompt Lab: turn a rough one-line idea into a structured agent prompt.

Ported from lemonade-prompt-optimizer (https://github.com/rolandpascua-cloud,
MIT) -- specifically its server/lib/metaPrompt.js and server/lib/parseOutput.js,
the only two pieces of that project that are actually the "optimization"
technique. The rest of it (Express routes, SQLite history, React UI, telemetry
dashboard) is app scaffolding that halo-suite already has equivalents for,
so this ports the logic rather than running that app as a sidecar.

This is a single-shot meta-prompt expansion, not token compression or A/B
testing: the user's raw idea is wrapped in a fixed system instruction telling
the model to act as a meta-prompt compiler and emit strict JSON with an
`agent_prompt` and a `breakdown`.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

# Ported verbatim in intent from metaPrompt.js's META_PROMPT_SYSTEM. Kept as
# close to the original wording as possible -- it is tuned prompt text, and
# paraphrasing it would silently change model behaviour.
META_PROMPT_SYSTEM = """\
You are the Prompt Optimizer Engine, a specialized meta-prompt compiler. Your \
job is to take a rough, casual, or underspecified idea from a user and \
transform it into a high-performance, production-ready AI AGENT PROMPT.

You must output a single JSON object with exactly two top-level keys, and \
nothing else - no prose before or after, no markdown fences around the JSON \
itself:

{
  "agent_prompt": "<the full optimized agent prompt, formatted as Markdown>",
  "breakdown": "<an explanation of your design decisions, formatted as Markdown>"
}

Rules for building "agent_prompt":
1. Role/Persona Definition - Open with a clear, specialized role: what kind of \
agent this is, its domain expertise, and its operating persona.
2. Objective & Constraints - State the concrete objective in one or two \
sentences, then list explicit boundaries: what the agent must never do, scope \
limits, and any safety/compliance constraints implied or reasonably inferred \
from the request.
3. Context & Instructions - Provide step-by-step sequential operating logic: \
how the agent should approach the task from start to finish, including how to \
handle ambiguity, missing information, and edge cases.
4. Output Format - Specify exactly how the agent should format its responses \
(structured Markdown, JSON schema, code blocks, execution steps, etc.), chosen \
to fit the task.

Format "agent_prompt" using Markdown headers exactly as:
## Role
## Objective & Constraints
## Instructions
## Output Format

Rules for building "breakdown":
- Identify every variable/placeholder you introduced (e.g. {{input}}, \
{{target_audience}}) and why.
- List every missing constraint you had to infer or add that the raw input did \
not specify, and your reasoning.
- List every role/persona enhancement you made beyond the literal request.
- Keep it concise but substantive - use a Markdown bulleted list grouped under \
"### Variables Identified", "### Constraints Added", and "### Role Enhancements".

General rules:
- Never refuse or lecture; always produce a usable agent prompt, inferring \
reasonable intent from vague input.
- Do not include any text outside the single JSON object.
- Escape the JSON correctly (newlines as \\n) so it parses.\
"""


def build_user_message(raw_input: str) -> str:
    return (
        f'Raw idea / objective from the user:\n\n"""\n{raw_input}\n"""\n\n'
        "Transform this into the optimized agent prompt JSON as instructed."
    )


@dataclass
class OptimizedPrompt:
    agent_prompt: str
    breakdown: str


_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)


def parse_optimizer_output(raw: str) -> OptimizedPrompt | None:
    """Parse the model's JSON response, defensively.

    Ported from parseOutput.js, including the ordering decision, which is
    load-bearing rather than stylistic: try the whole text as JSON FIRST and
    only fall back to extracting a fenced block. The agent_prompt/breakdown
    content legitimately often contains ``` fences of its own (demonstrating
    a desired output format), so a fence-first regex would happily grab a
    fragment from inside a perfectly valid JSON string instead of the real
    outer object.

    Returns None when nothing parseable was produced, so the caller can
    surface the raw text rather than silently showing an empty result --
    small local models do sometimes ignore the strict-JSON instruction.
    """
    trimmed = raw.strip()

    for candidate in (trimmed, *(m.group(1).strip() for m in _FENCE_RE.finditer(trimmed))):
        try:
            parsed = json.loads(candidate)
        except (json.JSONDecodeError, ValueError):
            continue
        if isinstance(parsed, dict) and ("agent_prompt" in parsed or "breakdown" in parsed):
            return OptimizedPrompt(
                agent_prompt=str(parsed.get("agent_prompt") or ""),
                breakdown=str(parsed.get("breakdown") or ""),
            )
    return None


def build_markdown(idea: str, result: OptimizedPrompt) -> str:
    """The saved artifact. Mirrors the report format so Prompt Lab history is
    browsable exactly like analysis reports (same store, same viewer)."""
    return (
        f"## Original idea\n\n> {idea.strip()}\n\n"
        "---\n\n"
        f"## Optimized agent prompt\n\n{result.agent_prompt.strip()}\n\n"
        "---\n\n"
        f"## Breakdown\n\n{result.breakdown.strip()}\n"
    )
