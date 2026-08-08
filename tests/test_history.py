from pathlib import Path

from backend.collectors.history import _redact, _strip_zsh_prefix

FIXTURES = Path(__file__).parent / "fixtures"


def test_strip_zsh_prefix_removes_timestamp():
    line = ": 1700000005:2;rocm-smi --showmeminfo vram"
    assert _strip_zsh_prefix(line) == "rocm-smi --showmeminfo vram"


def test_strip_zsh_prefix_passthrough_for_plain_bash_line():
    line = "rocm-smi --showmeminfo vram"
    assert _strip_zsh_prefix(line) == line


def test_redact_catches_env_style_api_key():
    line = "export API_KEY=sk-abcdef0123456789abcdef0123456789"
    assert _redact(line) is True


def test_redact_catches_ssh_with_user_at_host():
    assert _redact("ssh user@remote.example.com") is True


def test_redact_catches_bearer_token():
    assert _redact("curl -H 'Authorization: Bearer abc123def456ghi789jkl012'") is True


def test_redact_leaves_benign_commands_alone():
    for line in ["git status", "ls -la", "rocm-smi --showmeminfo vram", "cd /home/user/project"]:
        assert _redact(line) is False, f"false positive on: {line!r}"


def test_zsh_fixture_redaction_end_to_end():
    lines = FIXTURES.joinpath("zsh_history_sample.txt").read_text().splitlines()
    stripped = [_strip_zsh_prefix(ln) for ln in lines]
    redacted_flags = [_redact(ln) for ln in stripped]
    # The fixture has exactly one API-key line and one ssh-with-user line.
    assert sum(redacted_flags) == 2
    kept = [ln for ln, flagged in zip(stripped, redacted_flags, strict=True) if not flagged]
    assert "git status" in kept
    assert "ls -la" in kept
    assert not any("API_KEY" in ln for ln in kept)
    assert not any("ssh user@" in ln for ln in kept)
