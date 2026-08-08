import asyncio
import json

import pytest

from backend.agent.repoaudit import TOOL_SCHEMAS, build_dispatch, call_tool
from backend.repoaudit.scanner import (
    RepoPathError,
    dependency_manifests,
    entry_points,
    file_tree,
    hotspots,
    resolve_repo_path,
)


@pytest.fixture
def sample_repo(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.py").write_text("\n".join(f"line {i}" for i in range(50)))
    (tmp_path / "src" / "small.py").write_text("x = 1\n")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "junk.js").write_text("should be excluded")
    (tmp_path / "package.json").write_text(json.dumps({"name": "sample", "dependencies": {"react": "^18.0.0"}}))
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("excluded too")
    return tmp_path


def test_resolve_repo_path_rejects_missing_path(tmp_path):
    with pytest.raises(RepoPathError):
        resolve_repo_path(str(tmp_path / "does-not-exist"))


def test_resolve_repo_path_rejects_empty_string():
    with pytest.raises(RepoPathError):
        resolve_repo_path("")


def test_resolve_repo_path_rejects_a_file(tmp_path):
    f = tmp_path / "file.txt"
    f.write_text("x")
    with pytest.raises(RepoPathError):
        resolve_repo_path(str(f))


def test_file_tree_excludes_conventional_dirs(sample_repo):
    tree = file_tree(sample_repo)
    assert any("main.py" in e for e in tree["entries"])
    assert not any("node_modules" in e for e in tree["entries"])
    assert not any(".git" in e for e in tree["entries"])


def test_dependency_manifests_parses_package_json(sample_repo):
    result = dependency_manifests(sample_repo)
    manifests = result["manifests"]
    assert len(manifests) == 1
    assert manifests[0]["manifest"] == "package.json"
    assert manifests[0]["parsed"]["dependencies"] == {"react": "^18.0.0"}


def test_hotspots_ranks_by_line_count(sample_repo):
    result = hotspots(sample_repo)
    top = result["top_files_by_line_count"]
    assert top[0]["path"].endswith("main.py")
    assert top[0]["lines"] > top[-1]["lines"]


def test_entry_points_finds_main_py(sample_repo):
    result = entry_points(sample_repo)
    assert any(p.endswith("main.py") for p in result["likely_entry_points"])


def test_every_schema_has_a_dispatch_entry(sample_repo):
    dispatch = build_dispatch(sample_repo)
    schema_names = {s["function"]["name"] for s in TOOL_SCHEMAS}
    assert schema_names == set(dispatch.keys())


def test_read_file_rejects_path_escape(sample_repo):
    dispatch = build_dispatch(sample_repo)
    result = asyncio.run(call_tool(dispatch, "read_file", json.dumps({"path": "../../etc/passwd"})))
    assert "error" in json.loads(result)


def test_read_file_reads_a_real_file(sample_repo):
    dispatch = build_dispatch(sample_repo)
    result = asyncio.run(call_tool(dispatch, "read_file", json.dumps({"path": "src/small.py"})))
    parsed = json.loads(result)
    assert parsed["content"] == "x = 1\n"
