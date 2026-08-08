from backend.agent.lemonade import UsageLedger
from backend.agent.report import (
    build_header,
    build_token_footer,
    list_reports,
    read_report,
    save_report,
)


def test_build_header_contains_key_fields():
    header = build_header(
        model="Qwen3.6-27B-MTP-GGUF-Q8_0",
        static_info={"hostname": "amd-halo", "kernel": "6.18.35+rex+2-amd64", "os_pretty": "Debian"},
    )
    assert "amd-halo" in header
    assert "6.18.35+rex+2-amd64" in header
    assert "Qwen3.6-27B-MTP-GGUF-Q8_0" in header


def test_build_token_footer_empty_ledger():
    footer = build_token_footer(UsageLedger())
    assert "No usage data recorded" in footer


def test_build_token_footer_totals_match_ledger():
    from types import SimpleNamespace

    ledger = UsageLedger()
    ledger.record("tool_calling", "m", SimpleNamespace(prompt_tokens=100, completion_tokens=10, total_tokens=110), 1000.0)
    ledger.record(
        "report_generation", "m", SimpleNamespace(prompt_tokens=500, completion_tokens=200, total_tokens=700), 30000.0
    )
    footer = build_token_footer(ledger)
    assert "Tool Calling" in footer
    assert "Report Generation" in footer
    assert "810" in footer  # total_tokens sum: 110 + 700


def test_save_list_read_report_round_trip(tmp_path):
    text = "# Test Report\n\nhello world\n"
    path = save_report(text, reports_dir=tmp_path)
    assert path.exists()

    listed = list_reports(reports_dir=tmp_path)
    assert len(listed) == 1
    assert listed[0]["id"] == path.stem

    fetched = read_report(path.stem, reports_dir=tmp_path)
    assert fetched == text


def test_read_report_rejects_path_traversal(tmp_path):
    (tmp_path / "real.md").write_text("real content")
    outside = tmp_path.parent / "outside.md"
    outside.write_text("should not be reachable")
    try:
        assert read_report("../outside", reports_dir=tmp_path) is None
        assert read_report("../../etc/passwd", reports_dir=tmp_path) is None
    finally:
        outside.unlink(missing_ok=True)


def test_read_report_missing_returns_none(tmp_path):
    assert read_report("does-not-exist", reports_dir=tmp_path) is None


def test_list_reports_empty_dir(tmp_path):
    assert list_reports(reports_dir=tmp_path / "nonexistent") == []
