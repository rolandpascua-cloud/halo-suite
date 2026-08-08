"""Tests for backend/promptlab/store.py against an isolated in-memory DB --
never the module-level singleton, so tests can't see each other's data."""

from backend.promptlab import store


def make_conn():
    import sqlite3

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(store._SCHEMA)
    conn.commit()
    return conn


def test_insert_and_list_session():
    conn = make_conn()
    store.insert_session(
        {
            "id": "s1",
            "model": "m",
            "input": "an idea " * 20,
            "agent_prompt": "P",
            "breakdown": "B",
            "raw_output": "{}",
            "ttft_ms": 500,
            "total_ms": 2000,
            "input_tokens": 100,
            "output_tokens": 50,
            "tokens_per_sec": 25.0,
        },
        conn=conn,
    )
    rows = store.list_sessions(conn=conn)
    assert len(rows) == 1
    assert rows[0]["id"] == "s1"
    assert rows[0]["model"] == "m"
    # Preview is truncated to the first ~10 words with an ellipsis.
    assert rows[0]["preview"].endswith("…")


def test_get_session_returns_full_row():
    conn = make_conn()
    store.insert_session(
        {
            "id": "s1",
            "model": "m",
            "input": "short idea",
            "agent_prompt": "P",
            "breakdown": "B",
            "raw_output": "{}",
            "ttft_ms": None,
            "total_ms": None,
            "input_tokens": None,
            "output_tokens": None,
            "tokens_per_sec": None,
        },
        conn=conn,
    )
    got = store.get_session("s1", conn=conn)
    assert got["agent_prompt"] == "P"
    assert store.get_session("missing", conn=conn) is None


def test_delete_session():
    conn = make_conn()
    store.insert_session(
        {
            "id": "s1",
            "model": "m",
            "input": "x",
            "agent_prompt": "",
            "breakdown": "",
            "raw_output": "",
            "ttft_ms": None,
            "total_ms": None,
            "input_tokens": None,
            "output_tokens": None,
            "tokens_per_sec": None,
        },
        conn=conn,
    )
    assert store.delete_session("s1", conn=conn) is True
    assert store.delete_session("s1", conn=conn) is False  # already gone
    assert store.list_sessions(conn=conn) == []


def test_record_attempt_and_get_model_stats():
    conn = make_conn()
    store.record_attempt(model="m", outcome="success", ttft_ms=1000, total_ms=3000, tokens_per_sec=20.0, parsed_ok=True, conn=conn)
    store.record_attempt(model="m", outcome="success", ttft_ms=1200, total_ms=3200, tokens_per_sec=18.0, parsed_ok=False, conn=conn)
    store.record_attempt(model="m", outcome="error", conn=conn)

    stats = store.get_model_stats(conn=conn)
    assert stats["m"]["attempts"] == 3
    assert stats["m"]["successes"] == 2
    assert stats["m"]["errors"] == 1
    assert stats["m"]["parse_success_rate"] == 0.5  # 1 of 2 successes parsed


def test_telemetry_aggregates_across_sessions():
    conn = make_conn()
    for i in range(3):
        store.insert_session(
            {
                "id": f"s{i}",
                "model": "m",
                "input": "x",
                "agent_prompt": "",
                "breakdown": "",
                "raw_output": "",
                "ttft_ms": 1000,
                "total_ms": 2000,
                "input_tokens": 10,
                "output_tokens": 20,
                "tokens_per_sec": 10.0,
            },
            conn=conn,
        )
    telemetry = store.get_telemetry(conn=conn)
    assert telemetry["total_prompts"] == 3
    assert telemetry["avg_tokens_per_sec"] == 10.0
    assert telemetry["model_usage"] == [{"model": "m", "count": 3}]
    assert len(telemetry["recent"]) == 3
