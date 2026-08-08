"""OS identity, kernel, and package state.

Kernel/os-release come from backend.collectors.host (already collected
there); this module owns dpkg package versions and apt history -- the
software side of "what is this machine actually running".
"""

from __future__ import annotations

import re
from typing import Any

from backend import config
from backend.core import hostroot
from backend.core.cache import cache
from backend.core.runner import run_tool

# Package name prefixes/patterns worth surfacing in the report. Broad dpkg -l
# output is thousands of lines; the model doesn't need libc6's version.
_PACKAGE_PATTERNS = [
    re.compile(r"^rocm-"),
    re.compile(r"^hip-"),
    re.compile(r"^xrt"),
    re.compile(r"^amdgpu-"),
    re.compile(r"^linux-image-"),
    re.compile(r"^lemonade"),
    re.compile(r"^python3-torch"),
    re.compile(r"^ffmpeg$"),
    re.compile(r"^docker"),
    re.compile(r"^podman"),
    re.compile(r"^nvidia-"),  # presence alone is worth flagging on an AMD box
    re.compile(r"^tuned"),
]

_APT_STANZA_RE = re.compile(
    r"Start-Date:\s*(?P<start>.+?)\n"
    r"(?:Commandline:\s*(?P<cmdline>.+?)\n)?"
    r"Requested-By:.*?\n"
    r"(?P<actions>(?:(?:Install|Upgrade|Remove|Purge):.*\n?)+)"
    r"End-Date:\s*(?P<end>.+?)\n",
    re.MULTILINE,
)


def _matches_any(name: str) -> bool:
    return any(p.match(name) for p in _PACKAGE_PATTERNS)


async def _fetch_packages() -> dict[str, Any]:
    result = await run_tool(
        "dpkg-query",
        "-W",
        "-f=${Package}\\t${Version}\\t${Status}\\n",
        parse="lines",
    )
    if not result.ok:
        return {"available": False, "error": result.error.to_dict() if result.error else None, "packages": []}

    packages = []
    for line in result.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        name, version, status = parts[0], parts[1], parts[2]
        if "installed" not in status:
            continue
        if _matches_any(name):
            packages.append({"name": name, "version": version})

    return {"available": True, "packages": sorted(packages, key=lambda p: p["name"])}


def parse_apt_history(text: str, *, max_stanzas: int = 30) -> list[dict[str, Any]]:
    """Parse the newest stanzas of /var/log/apt/history.log.

    Format is well-known and stable across apt versions; see man 5
    apt.conf / the apt source for the Start-Date/.../End-Date block shape.
    """
    stanzas = []
    for match in _APT_STANZA_RE.finditer(text):
        actions = [line.strip() for line in match.group("actions").splitlines() if line.strip()]
        stanzas.append(
            {
                "start": match.group("start").strip(),
                "end": match.group("end").strip(),
                "commandline": (match.group("cmdline") or "").strip() or None,
                "actions": actions,
            }
        )
    return stanzas[-max_stanzas:]


async def _fetch_apt_history() -> dict[str, Any]:
    path = hostroot.hpath(*config.APT_HISTORY)
    texts: list[str] = []
    if path.is_file():
        try:
            texts.append(path.read_text(errors="replace"))
        except OSError:
            pass
    # apt rotates history.log to history.log.1.gz etc; the plain .1 (already
    # decompressed) is included if present, gzip variants are skipped rather
    # than pulling in a dependency for one rarely-needed file.
    rotated = path.with_name(path.name + ".1")
    if rotated.is_file():
        try:
            texts.append(rotated.read_text(errors="replace"))
        except OSError:
            pass

    if not texts:
        return {"available": False, "reason": f"{path} not found", "events": []}

    combined = "\n".join(texts)
    return {"available": True, "source": str(path), "events": parse_apt_history(combined)}


async def packages(*, force: bool = False) -> dict[str, Any]:
    entry = await cache.get("os_packages", _fetch_packages, ttl=config.CACHE_TTL["os_packages"], force=force)
    return entry.value


async def apt_history(*, force: bool = False) -> dict[str, Any]:
    entry = await cache.get("apt_history", _fetch_apt_history, ttl=config.CACHE_TTL["os_packages"], force=force)
    return entry.value
