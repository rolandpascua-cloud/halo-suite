"""Tests for the ported model-rating logic.

The distinctions this locks in are the ones that were easy to get wrong when
porting: "failed every time" vs "cancelled every time" are very different
claims about a model, and only one of them is evidence of breakage.
"""

from backend.promptlab.rating import pick_recommended, rate_model


def test_untested_small_model_is_guessed_fast():
    r = rate_model({"id": "m", "size": 2.4}, None)
    assert r["tested"] is False
    assert r["tier"] == "good"
    assert "untested" in r["notes"]


def test_untested_large_model_is_guessed_slow():
    assert rate_model({"id": "m", "size": 30.0}, None)["tier"] == "poor"


def test_untested_unknown_size_is_unknown():
    assert rate_model({"id": "m"}, None)["tier"] == "unknown"


def test_model_that_only_ever_errored_is_broken():
    stats = {"attempts": 3, "successes": 0, "errors": 3}
    r = rate_model({"id": "m", "size": 2.0}, stats)
    assert r["tier"] == "broken"
    assert r["overall"] == 0


def test_model_that_was_only_ever_cancelled_is_not_called_broken():
    """Cancellation is not failure -- the model was never actually given a
    chance to fail. Calling it 'Fails to load' would be a false accusation
    that then suppresses it in the picker."""
    stats = {"attempts": 2, "successes": 0, "errors": 0, "cancellations": 2}
    r = rate_model({"id": "m", "size": 2.0}, stats)
    assert r["tier"] != "broken"
    assert r["tested"] is False
    assert "cancelled" in r["notes"]


def test_fast_accurate_model_scores_well():
    stats = {
        "attempts": 10,
        "successes": 10,
        "errors": 0,
        "avg_tokens_per_sec": 60.0,
        "avg_ttft_ms": 1000.0,
        "parse_success_rate": 1.0,
    }
    r = rate_model({"id": "m", "size": 2.0}, stats)
    assert r["tested"] is True
    assert r["overall"] >= 90
    assert r["accuracy_pct"] == 100


def test_slow_model_that_never_returns_valid_json_scores_badly():
    stats = {
        "attempts": 5,
        "successes": 5,
        "errors": 0,
        "avg_tokens_per_sec": 5.0,
        "avg_ttft_ms": 50000.0,
        "parse_success_rate": 0.0,
    }
    r = rate_model({"id": "m", "size": 20.0}, stats)
    assert r["overall"] < 35
    assert r["accuracy_pct"] == 0


def test_recommended_prefers_best_tested_over_smallest_untested():
    rated = [
        {"id": "tiny-untested", "size": 0.5, "rating": rate_model({"id": "t", "size": 0.5}, None)},
        {
            "id": "proven",
            "size": 8.0,
            "rating": rate_model(
                {"id": "p", "size": 8.0},
                {
                    "attempts": 4,
                    "successes": 4,
                    "errors": 0,
                    "avg_tokens_per_sec": 50.0,
                    "avg_ttft_ms": 2000.0,
                    "parse_success_rate": 1.0,
                },
            ),
        },
    ]
    assert pick_recommended(rated) == "proven"


def test_recommended_falls_back_to_smallest_when_nothing_tested():
    rated = [
        {"id": "big", "size": 20.0, "rating": rate_model({"id": "b", "size": 20.0}, None)},
        {"id": "small", "size": 2.0, "rating": rate_model({"id": "s", "size": 2.0}, None)},
    ]
    assert pick_recommended(rated) == "small"


def test_recommended_is_none_when_there_is_nothing_to_pick():
    assert pick_recommended([]) is None
