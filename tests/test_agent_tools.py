import json

from backend.agent.tools import TOOL_DISPATCH, TOOL_SCHEMAS, truncate_result


def test_every_schema_has_a_dispatch_entry():
    schema_names = {s["function"]["name"] for s in TOOL_SCHEMAS}
    assert schema_names == set(TOOL_DISPATCH.keys())


def test_truncate_result_passes_through_small_payloads():
    data = {"a": 1, "b": [1, 2, 3]}
    out = truncate_result(data, max_bytes=8000)
    assert json.loads(out) == data


def test_truncate_result_truncates_oversized_payloads():
    data = {"lines": ["x" * 100 for _ in range(500)]}  # ~50KB
    out = truncate_result(data, max_bytes=1000)
    parsed = json.loads(out)
    assert parsed["_truncated"] is True
    assert parsed["_original_bytes"] > 1000
    assert len(out.encode("utf-8")) < 1200  # bounded, not the full 50KB
