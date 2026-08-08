"""Tests for the ported prompt-optimizer parser.

The parse-ordering behaviour here is the one genuinely subtle part of the
port, so it gets a dedicated test rather than being assumed correct.
"""

import json

from backend.agent.promptlab import build_markdown, parse_optimizer_output


def test_parses_plain_json():
    raw = json.dumps({"agent_prompt": "## Role\nYou are…", "breakdown": "### Variables"})
    result = parse_optimizer_output(raw)
    assert result is not None
    assert result.agent_prompt.startswith("## Role")
    assert result.breakdown == "### Variables"


def test_parses_json_wrapped_in_a_fence():
    raw = 'Here you go:\n\n```json\n{"agent_prompt": "P", "breakdown": "B"}\n```\n'
    result = parse_optimizer_output(raw)
    assert result is not None
    assert result.agent_prompt == "P"


def test_plain_json_wins_over_an_inner_fence():
    """The ordering that makes this correct rather than subtly broken.

    A valid JSON object whose agent_prompt legitimately contains a ```
    fence (e.g. demonstrating a desired output format) must parse as the
    outer object. A fence-first implementation would extract the inner
    fragment instead and either fail or return garbage.
    """
    inner = "## Output Format\nRespond like:\n```json\n{\"ok\": true}\n```"
    raw = json.dumps({"agent_prompt": inner, "breakdown": "B"})
    result = parse_optimizer_output(raw)
    assert result is not None
    assert result.agent_prompt == inner
    assert result.breakdown == "B"


def test_returns_none_on_unparseable_prose():
    assert parse_optimizer_output("Sure! Here's a prompt for you, no JSON though.") is None


def test_returns_none_on_truncated_json():
    """A cut-off response is the common local-model failure -- it must be
    reported as unparseable so the caller can show the raw text, not
    silently treated as an empty success."""
    assert parse_optimizer_output('{"agent_prompt": "## Role\\nYou are a') is None


def test_ignores_json_without_the_expected_keys():
    """Some models emit a JSON preamble/envelope of their own. Only an
    object that actually carries the contract's keys counts."""
    assert parse_optimizer_output('{"status": "thinking"}') is None


def test_missing_one_key_still_parses():
    result = parse_optimizer_output('{"agent_prompt": "P"}')
    assert result is not None
    assert result.agent_prompt == "P"
    assert result.breakdown == ""


def test_build_markdown_includes_idea_and_both_sections():
    from backend.agent.promptlab import OptimizedPrompt

    md = build_markdown("  a code reviewer  ", OptimizedPrompt(agent_prompt="PROMPT", breakdown="WHY"))
    assert "a code reviewer" in md
    assert "PROMPT" in md
    assert "WHY" in md
    assert "## Optimized agent prompt" in md
