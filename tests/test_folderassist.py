import asyncio
import json

from backend.agent.folderassist import TOOL_SCHEMAS, build_dispatch, call_tool


def _sample_folder(tmp_path):
    (tmp_path / "notes.txt").write_text("hello world\n")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "data.csv").write_text("a,b\n1,2\n")
    return tmp_path


def test_every_schema_has_a_dispatch_entry(tmp_path):
    folder = _sample_folder(tmp_path)
    dispatch = build_dispatch(folder)
    schema_names = {s["function"]["name"] for s in TOOL_SCHEMAS}
    assert schema_names == set(dispatch.keys())


def test_get_file_tree_lists_real_files(tmp_path):
    folder = _sample_folder(tmp_path)
    dispatch = build_dispatch(folder)
    result = asyncio.run(call_tool(dispatch, "get_file_tree", "{}"))
    parsed = json.loads(result)
    assert any("notes.txt" in e for e in parsed["entries"])
    assert any("data.csv" in e for e in parsed["entries"])


def test_read_file_reads_real_content(tmp_path):
    folder = _sample_folder(tmp_path)
    dispatch = build_dispatch(folder)
    result = asyncio.run(call_tool(dispatch, "read_file", json.dumps({"path": "notes.txt"})))
    parsed = json.loads(result)
    assert parsed["content"] == "hello world\n"


def test_read_file_rejects_path_escape(tmp_path):
    folder = _sample_folder(tmp_path)
    dispatch = build_dispatch(folder)
    result = asyncio.run(call_tool(dispatch, "read_file", json.dumps({"path": "../../etc/passwd"})))
    assert "error" in json.loads(result)


def test_read_file_rejects_missing_file(tmp_path):
    folder = _sample_folder(tmp_path)
    dispatch = build_dispatch(folder)
    result = asyncio.run(call_tool(dispatch, "read_file", json.dumps({"path": "does-not-exist.txt"})))
    assert "error" in json.loads(result)
