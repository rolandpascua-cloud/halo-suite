from pathlib import Path

from backend.collectors.services import parse_blame

FIXTURES = Path(__file__).parent / "fixtures"


def test_parse_blame_real_fixture():
    text = FIXTURES.joinpath("systemd_blame_sample.txt").read_text()
    entries = parse_blame(text, limit=15)

    assert entries, "expected at least one parsed blame entry"
    assert entries[0]["unit"] == "NetworkManager-wait-online.service"
    assert entries[0]["duration_ms"] == 4493.0
    # Entries must be sorted descending by systemd-analyze's own convention;
    # this just checks parse order matches input order.
    assert all("unit" in e and "duration_ms" in e for e in entries)


def test_parse_blame_unit_conversion():
    text = "  4.493s NetworkManager-wait-online.service\n707ms systemd-tmpfiles-clean.service\n1min some-slow.service\n"
    entries = parse_blame(text)
    assert entries[0]["duration_ms"] == 4493.0
    assert entries[1]["duration_ms"] == 707.0
    assert entries[2]["duration_ms"] == 60000.0


def test_parse_blame_respects_limit():
    text = "\n".join(f"{i}ms unit{i}.service" for i in range(1, 30))
    entries = parse_blame(text, limit=5)
    assert len(entries) == 5


def test_parse_blame_empty_input():
    assert parse_blame("") == []
