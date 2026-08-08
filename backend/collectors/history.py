"""Shell history collector: recent commands as a workload signal.

Reads ~/.bash_history / ~/.zsh_history directly -- never shells out to read
another user's history, and never becomes a general file-read primitive.

Redaction happens here, before anything is handed to the report agent or
tool-calling model in Step 3. This is the one collector whose raw output
could contain a live credential, so what gets dropped -- and how much -- is
tracked and surfaced, rather than silently vanishing.
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from typing import Any

from backend import config
from backend.core.cache import cache

# Deliberately broad and case-insensitive: a false positive here costs one
# redacted command from a report the user can still see counted; a false
# negative leaks a secret into a model prompt (and the report). Bias toward
# over-redaction.
_SECRET_PATTERNS = [
    re.compile(r"(?i)\bpassword\s*[:=]"),
    re.compile(r"(?i)\btoken\s*[:=]"),
    re.compile(r"(?i)\bsecret\s*[:=]"),
    re.compile(r"(?i)\bapi[_-]?key\s*[:=]"),
    re.compile(r"(?i)bearer\s+\S+"),
    re.compile(r"(?i)\bssh\s+\S+@"),
    re.compile(r"curl\s+.*-u\s+\S+:\S+"),
    re.compile(r"(?i)--header\s+['\"]?authorization"),
    re.compile(r"(?i)\bAWS_SECRET_ACCESS_KEY\b"),
    # A long run of base64/hex-ish characters -- catches raw tokens pasted
    # inline that don't match a keyword pattern above.
    re.compile(r"[A-Za-z0-9_\-/+]{32,}"),
]

# Signals a command bucket into, for the workload-inference stage in Step 3.
# Order matters only for the (rare) command that matches more than one --
# first match wins, most specific first.
_WORKLOAD_SIGNALS: list[tuple[str, re.Pattern[str]]] = [
    ("container", re.compile(r"\b(docker|podman|nerdctl|kubectl|k9s)\b")),
    ("rocm_amd", re.compile(r"\b(rocm-smi|rocminfo|amd-smi|hipcc|xrt-smi|rocprof)\b")),
    ("local_llm", re.compile(r"\b(lemonade|ollama|llama-server|llama\.cpp|vllm|lm-studio)\b")),
    ("ml_python", re.compile(r"\b(torch|transformers|accelerate|peft|deepspeed|jupyter|conda|venv)\b")),
    ("media", re.compile(r"\b(ffmpeg|ffprobe|comfyui|stable-diffusion|blender)\b")),
    ("build", re.compile(r"\b(cmake|make|ninja|gcc|g\+\+|cargo|go build)\b")),
    ("package_management", re.compile(r"\b(apt|apt-get|dpkg|snap)\b")),
    ("git", re.compile(r"\bgit\b")),
]


def _strip_zsh_prefix(line: str) -> str:
    """Strip zsh's extended history prefix: ': <ts>:<dur>;<command>'."""
    match = re.match(r"^: \d+:\d+;(.*)$", line)
    return match.group(1) if match else line


def _find_history_file() -> Path | None:
    home = Path.home()
    for name in config.HISTORY_FILES:
        candidate = home / name
        if candidate.is_file():
            return candidate
    return None


def _redact(line: str) -> bool:
    """True if the line matches a secret pattern and should be dropped."""
    return any(p.search(line) for p in _SECRET_PATTERNS)


def _classify(line: str) -> str | None:
    for signal, pattern in _WORKLOAD_SIGNALS:
        if pattern.search(line):
            return signal
    return None


async def _fetch() -> dict[str, Any]:
    path = _find_history_file()
    if path is None:
        return {
            "available": False,
            "reason": "no ~/.bash_history or ~/.zsh_history found",
            "commands": [],
            "redacted_count": 0,
            "signals": {},
        }

    try:
        raw_lines = path.read_text(errors="replace").splitlines()
    except OSError as exc:
        return {
            "available": False,
            "reason": f"could not read {path}: {exc}",
            "commands": [],
            "redacted_count": 0,
            "signals": {},
        }

    raw_lines = raw_lines[-config.HISTORY_MAX_LINES :]

    kept: list[str] = []
    redacted_count = 0
    signal_counter: Counter[str] = Counter()
    command_counter: Counter[str] = Counter()

    for raw in raw_lines:
        line = _strip_zsh_prefix(raw).strip()
        if not line:
            continue
        if _redact(line):
            redacted_count += 1
            continue
        kept.append(line)
        # Tally by the first token (the actual command), not the full line,
        # so "rocm-smi --showmeminfo vram" and "rocm-smi -a" count together.
        first_token = line.split()[0] if line.split() else line
        command_counter[first_token] += 1
        if signal := _classify(line):
            signal_counter[signal] += 1

    return {
        "available": True,
        "source": str(path),
        "lines_scanned": len(raw_lines),
        "redacted_count": redacted_count,
        "top_commands": command_counter.most_common(20),
        "signals": dict(signal_counter.most_common()),
        # A bounded, redacted tail for the tool-calling model to skim
        # verbatim -- not the whole history, to keep the prompt budget sane.
        "recent_commands": kept[-100:],
    }


async def history(*, force: bool = False) -> dict[str, Any]:
    entry = await cache.get("history", _fetch, ttl=config.CACHE_TTL["history"], force=force)
    return entry.value
