"""Unit tests for the token-accounting and text-extraction logic in
backend.agent.lemonade -- the pieces that don't require a live model.
"""

import asyncio
from types import SimpleNamespace

import pytest

from backend.agent.lemonade import UsageLedger, _extract_text, stream_complete
from backend.core.errors import ErrorCode, ToolError


def test_extract_text_prefers_content():
    msg = SimpleNamespace(content="hello", reasoning_content="thinking...")
    assert _extract_text(msg) == "hello"


def test_extract_text_falls_back_to_reasoning_content():
    """Reproduced directly against Qwen3.6-27B-MTP: content is '' while the
    entire answer streams through reasoning_content. This is the behaviour
    that makes the fallback non-optional."""
    msg = SimpleNamespace(content="", reasoning_content="the actual answer")
    assert _extract_text(msg) == "the actual answer"


def test_extract_text_empty_when_both_absent():
    msg = SimpleNamespace(content=None, reasoning_content=None)
    assert _extract_text(msg) == ""


def test_extract_text_handles_missing_reasoning_content_attr():
    """A non-reasoning model's delta/message may not have the attribute at all."""
    msg = SimpleNamespace(content="hi")
    assert _extract_text(msg) == "hi"


def test_usage_ledger_records_and_sums():
    ledger = UsageLedger()
    usage1 = SimpleNamespace(prompt_tokens=100, completion_tokens=20, total_tokens=120)
    usage2 = SimpleNamespace(prompt_tokens=200, completion_tokens=80, total_tokens=280)

    ledger.record("tool_calling", "model-a", usage1, wall_ms=500.0)
    ledger.record("report_generation", "model-a", usage2, wall_ms=30000.0)

    assert len(ledger.rows) == 2
    totals = ledger.totals
    assert totals["prompt_tokens"] == 300
    assert totals["completion_tokens"] == 100
    assert totals["total_tokens"] == 400
    assert totals["wall_ms"] == 30500.0


def test_usage_ledger_empty_totals():
    ledger = UsageLedger()
    totals = ledger.totals
    assert totals == {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "wall_ms": 0}


def _chunk(content=None, finish_reason=None, usage=None):
    choices = [SimpleNamespace(delta=SimpleNamespace(content=content, reasoning_content=None), finish_reason=finish_reason)]
    return SimpleNamespace(usage=usage, choices=choices)


class _FakeStream:
    """Async-iterates the given chunks once, matching the shape stream_complete
    consumes (`async for chunk in stream`)."""

    def __init__(self, chunks):
        self._chunks = chunks

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        for c in self._chunks:
            yield c


class _FakeClient:
    """Minimal stand-in for openai.AsyncOpenAI exposing just what
    stream_complete touches: client.chat.completions.create(...) and
    client.base_url."""

    def __init__(self, batches):
        # One list of chunks per call to create() -- lets a test simulate the
        # internal retry (attempt 1 fails empty, attempt 2 succeeds).
        self._batches = list(batches)
        self.base_url = "http://x/api/v1"
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    async def _create(self, **kwargs):
        return _FakeStream(self._batches.pop(0))


def _run_stream(batches, max_tokens=100):
    client = _FakeClient(batches)
    ledger = UsageLedger()

    async def drain():
        text = ""
        async for piece in stream_complete(
            client, model="m", messages=[], stage="report_generation", ledger=ledger, max_tokens=max_tokens
        ):
            text += piece
        return text

    return asyncio.run(drain()), ledger


def test_stream_complete_happy_path_records_usage():
    usage = SimpleNamespace(prompt_tokens=50, completion_tokens=10, total_tokens=60)
    batches = [[_chunk("hello "), _chunk("world"), _chunk(finish_reason="stop", usage=usage)]]
    text, ledger = _run_stream(batches)
    assert text == "hello world"
    assert len(ledger.rows) == 1
    assert ledger.rows[0].completion_tokens == 10


def test_stream_complete_raises_typed_error_on_finish_reason_length():
    usage = SimpleNamespace(prompt_tokens=50, completion_tokens=100, total_tokens=150)
    batches = [[_chunk("partial"), _chunk(finish_reason="length", usage=usage)]]
    with pytest.raises(ToolError) as exc_info:
        _run_stream(batches)
    assert exc_info.value.code == ErrorCode.MODEL_TRUNCATED
    assert "100" in exc_info.value.message  # the real completion_tokens, not a guess


def test_stream_complete_raises_when_stream_ends_with_no_closing_metadata():
    """Reproduced directly against a real deployment: the stream can end --
    no more chunks, connection closes cleanly -- having yielded real content,
    without EVER sending a finish_reason or a usage chunk, despite
    stream_options.include_usage having been requested. Silently treating
    this as success would save a report that is actually cut off mid-sentence
    and lose its token cost from the ledger entirely."""
    batches = [[_chunk("this trails off and then the stream just ends")]]
    with pytest.raises(ToolError) as exc_info:
        _run_stream(batches, max_tokens=1600)
    assert exc_info.value.code == ErrorCode.MODEL_TRUNCATED
    assert "1600" in exc_info.value.message


def test_stream_complete_retries_once_on_a_genuinely_empty_response():
    """Distinct from the above: here NOTHING was ever yielded (full_text is
    empty), so a retry is safe -- nothing already reached the caller to
    duplicate or corrupt."""
    usage = SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15)
    batches = [
        [_chunk(finish_reason=None, usage=None)],  # attempt 1: nothing at all
        [_chunk("recovered"), _chunk(finish_reason="stop", usage=usage)],  # attempt 2: succeeds
    ]
    text, ledger = _run_stream(batches)
    assert text == "recovered"
    assert len(ledger.rows) == 1
