"""Tests for the activity ring buffer (backend/core/activity.py)."""

from backend.core import activity


def setup_function():
    activity.clear()


def test_emit_assigns_increasing_ids():
    e1 = activity.info("first")
    e2 = activity.info("second")
    assert e2["id"] > e1["id"]


def test_unknown_level_falls_back_to_info():
    e = activity.emit("bogus", "message")
    assert e["level"] == "info"


def test_get_since_returns_only_newer_entries():
    e1 = activity.info("a")
    activity.info("b")
    e3 = activity.info("c")
    newer = activity.get(since=e1["id"])
    assert [e["message"] for e in newer] == ["b", "c"]
    assert all(e["id"] > e1["id"] for e in newer)
    assert e3["id"] in [e["id"] for e in newer]


def test_get_without_since_returns_everything():
    activity.info("a")
    activity.warn("b")
    assert len(activity.get()) == 2


def test_ring_buffer_is_bounded():
    for i in range(activity.MAX_ENTRIES + 50):
        activity.info(f"entry-{i}")
    entries = activity.get()
    assert len(entries) == activity.MAX_ENTRIES
    # Oldest entries were dropped; the buffer keeps the most recent ones.
    assert entries[-1]["message"] == f"entry-{activity.MAX_ENTRIES + 49}"


def test_context_is_preserved():
    e = activity.warn("failed", model="x", code="TOOL_FAILED")
    assert e["context"] == {"model": "x", "code": "TOOL_FAILED"}
