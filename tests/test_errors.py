"""Unit tests for backend.core.errors' model_truncated() -- specifically the
distinction between "genuinely hit the requested max_tokens" and "stopped
early because the deployment's real (API-invisible) context window filled up
first". Both surface identically as finish_reason == "length" from the
server; conflating them sends the user to raise a setting that cannot help.
"""

from backend.core.errors import model_truncated


def test_genuine_cap_hit_reports_the_requested_limit():
    exc = model_truncated("some-model", 1600, completion_tokens=1598, prompt_tokens=2000)
    assert "1600" in exc.message
    assert "raise" in exc.hint.lower()


def test_context_ceiling_hit_short_of_the_requested_limit():
    """Reproduced directly: a request with max_tokens=40000 against a
    deployment whose real context window is 4096 stopped at
    completion_tokens=1694 (prompt_tokens=2402, 2402+1694=4096 exactly).
    Reporting "hit its cap (40000)" here is what actually happened live and
    is actively misleading -- the fix must name the real stopping point and
    must NOT tell the user to raise the completion limit, since that cannot
    move a ceiling the app has no visibility into."""
    exc = model_truncated("some-model", 40000, completion_tokens=1694, prompt_tokens=2402)
    assert "1694" in exc.message
    assert "40000" not in exc.message.split("requested up to")[0]  # not framed as the real stop point
    assert "raising the app's completion token limit will not help" in exc.hint.lower()
    assert exc.detail["completion_tokens"] == 1694
    assert exc.detail["prompt_tokens"] == 2402


def test_no_usage_info_falls_back_to_the_genuine_cap_message():
    """Older/unusual responses without a usage field -- can't distinguish
    the two cases, so this falls back to the original message rather than
    guessing."""
    exc = model_truncated("some-model", 1600)
    assert "1600" in exc.message
    assert exc.detail["completion_tokens"] is None
