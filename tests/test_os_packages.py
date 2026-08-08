from pathlib import Path

from backend.collectors.os_packages import parse_apt_history

FIXTURES = Path(__file__).parent / "fixtures"


def test_parse_apt_history_real_fixture():
    """Fixture is a raw tail of /var/log/apt/history.log -- it deliberately
    starts mid-stanza (a Remove: line with no preceding Start-Date), which
    must not produce a bogus leading entry."""
    text = FIXTURES.joinpath("apt_history_sample.txt").read_text()
    events = parse_apt_history(text)

    assert len(events) == 3  # the 3 complete stanzas; the truncated one is dropped
    assert events[0]["commandline"] == "apt install ./abacusai-app_2.0.0_amd64.deb"
    assert events[0]["actions"] == ["Install: da-desktop:amd64 (2.0.0)"]
    assert events[-1]["commandline"] == "apt install ./z13ctl_1.2.1_linux_amd64.deb"
    assert events[-1]["end"] == "2026-08-02  09:32:35"


def test_parse_apt_history_empty_input():
    assert parse_apt_history("") == []


def test_parse_apt_history_respects_max_stanzas():
    stanza = (
        "Start-Date: 2026-01-01  00:00:00\n"
        "Commandline: apt install foo\n"
        "Requested-By: user (1000)\n"
        "Install: foo:amd64 (1.0)\n"
        "End-Date: 2026-01-01  00:00:01\n\n"
    )
    text = stanza * 5
    events = parse_apt_history(text, max_stanzas=2)
    assert len(events) == 2
