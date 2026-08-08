"""Model rating for the Prompt Lab picker.

Ported from lemonade-prompt-optimizer's server/lib/modelRating.js (MIT).

This rates "how good is this model for turning an idea into structured JSON,
interactively, on THIS machine" -- it is not a general LLM leaderboard. That
framing matters for halo-suite specifically, where several catalog models
either fail to load outright or burn their whole budget on chain-of-thought
before emitting any JSON; measured local behaviour is the only thing that
surfaces that.
"""

from __future__ import annotations

from typing import Any

# Reference ceilings for THIS workload (a few hundred tokens of structured
# text), not universal benchmarks.
SPEED_REFERENCE_TOK_S = 60.0
LOAD_REFERENCE_MS = 60000.0

_TIERS = ((75, "excellent", "Excellent"), (55, "good", "Good"), (35, "fair", "Fair"), (0, "poor", "Poor"))


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))


def _tier_for(score: float) -> tuple[str, str]:
    for minimum, tier, label in _TIERS:
        if score >= minimum:
            return tier, label
    return "poor", "Poor"


def _untested(size_gb: float | None, notes: str | None = None) -> dict[str, Any]:
    """Size heuristic for a model that has never been run here. Smaller
    generally means faster to load and cheaper for a task this small."""
    if size_gb is None:
        tier, label, default_notes = "unknown", "Untested", "No usage data yet"
    elif size_gb <= 3:
        tier, label, default_notes = "good", "Likely fast", f"{size_gb:.1f} GB · untested"
    elif size_gb <= 8:
        tier, label, default_notes = "fair", "Likely balanced", f"{size_gb:.1f} GB · untested"
    else:
        tier, label, default_notes = "poor", "Likely slow (large model)", f"{size_gb:.1f} GB · untested"
    return {
        "tier": tier,
        "label": label,
        "notes": notes or default_notes,
        "overall": None,
        "tested": False,
        "speed_tok_per_sec": None,
        "load_ms": None,
        "accuracy_pct": None,
    }


def rate_model(model: dict[str, Any], stats: dict[str, Any] | None) -> dict[str, Any]:
    size = model.get("size")
    size_gb = float(size) if isinstance(size, (int, float)) else None

    if not stats or not stats.get("attempts"):
        return _untested(size_gb)

    attempts = stats["attempts"]
    successes = stats.get("successes") or 0
    errs = stats.get("errors") or 0

    # Only a genuine load/HTTP error proves a model broken. A model merely
    # cancelled every time (slow, or the app restarted mid-request) has not
    # actually been shown to fail, and must not be labelled as broken.
    if successes == 0 and errs > 0:
        return {
            "tier": "broken",
            "label": "Fails to load",
            "notes": f"Failed {errs}/{attempts} attempt{'' if attempts == 1 else 's'}",
            "overall": 0,
            "tested": True,
            "speed_tok_per_sec": None,
            "load_ms": None,
            "accuracy_pct": None,
        }
    if successes == 0:
        prefix = f"{size_gb:.1f} GB · " if size_gb is not None else ""
        return _untested(size_gb, notes=f"{prefix}cancelled every attempt so far")

    success_rate = successes / attempts
    avg_tps = stats.get("avg_tokens_per_sec") or 0.0
    avg_ttft = stats.get("avg_ttft_ms")
    accuracy = stats.get("parse_success_rate") or 0.0

    speed_score = _clamp(avg_tps / SPEED_REFERENCE_TOK_S, 0, 1)
    load_score = _clamp(1 - (avg_ttft if avg_ttft is not None else LOAD_REFERENCE_MS) / LOAD_REFERENCE_MS, 0, 1)
    overall = round(100 * (0.35 * speed_score + 0.25 * load_score + 0.25 * accuracy + 0.15 * success_rate))
    tier, label = _tier_for(overall)

    notes = []
    if avg_ttft is not None:
        notes.append(f"{round(avg_ttft / 1000)}s load")
    notes.append(f"{round(avg_tps)} tok/s")
    notes.append(f"{round(accuracy * 100)}% valid JSON")
    if success_rate < 1:
        notes.append(f"{round(success_rate * 100)}% success rate")

    return {
        "tier": tier,
        "label": label,
        "notes": " · ".join(notes),
        "overall": overall,
        "tested": True,
        "speed_tok_per_sec": avg_tps,
        "load_ms": avg_ttft,
        "accuracy_pct": round(accuracy * 100),
    }


def pick_recommended(rated: list[dict[str, Any]]) -> str | None:
    """Exactly one model flagged as recommended: the best-rated tested model,
    else the smallest untested one as a best guess."""
    tested = [m for m in rated if m["rating"]["tested"] and m["rating"]["overall"] is not None]
    if tested:
        return max(tested, key=lambda m: m["rating"]["overall"])["id"]
    with_size = [m for m in rated if isinstance(m.get("size"), (int, float))]
    if with_size:
        return min(with_size, key=lambda m: m["size"])["id"]
    return None
