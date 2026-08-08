"""UMA (unified memory architecture) headroom analysis.

backend.collectors.memory.unified() already composes the GTT/VRAM/TTM/host
figures with the correct "GTT is primary, carveout is secondary" presentation
rule. This module builds one thing on top of that: a headroom verdict --
whether the TTM ceiling is leaving installed RAM on the table -- plus the
kernel cmdline parameters that control it, so the report's optimization
section can cite an exact line to change rather than a vague "increase the
GTT size" suggestion.
"""

from __future__ import annotations

import re
from typing import Any

from backend import config
from backend.collectors import memory
from backend.core import hostroot
from backend.core.cache import cache

# amdgpu.gttsize=<MiB> and ttm.pages_limit=<pages> are the two cmdline knobs
# that actually move the GTT ceiling on Strix Halo. Also check bare
# amdgpu.vramlimit, which some guides mistakenly point people at (it caps the
# BIOS carveout, not the shared pool, and is close to a no-op here).
_GTTSIZE_RE = re.compile(r"amdgpu\.gttsize=(\d+)")
_PAGES_LIMIT_RE = re.compile(r"ttm\.pages_limit=(\d+)")
_VRAMLIMIT_RE = re.compile(r"amdgpu\.vramlimit=(\d+)")

_HEADROOM_SLACK_GB = 4.0  # below this gap, don't bother flagging it


def _read_cmdline() -> str:
    try:
        return hostroot.hpath(*config.PROC_CMDLINE).read_text().strip()
    except OSError:
        return ""


def parse_cmdline_uma_params(cmdline: str) -> dict[str, int | None]:
    out: dict[str, int | None] = {"gttsize_mib": None, "ttm_pages_limit": None, "vramlimit_mib": None}
    if match := _GTTSIZE_RE.search(cmdline):
        out["gttsize_mib"] = int(match.group(1))
    if match := _PAGES_LIMIT_RE.search(cmdline):
        out["ttm_pages_limit"] = int(match.group(1))
    if match := _VRAMLIMIT_RE.search(cmdline):
        out["vramlimit_mib"] = int(match.group(1))
    return out


def _suggest_pages_limit(host_total_bytes: int) -> tuple[int, int]:
    """A conservative ttm.pages_limit suggestion: ~95% of installed RAM,
    leaving headroom for the OS. Returns (pages, equivalent_gib)."""
    page_size = 4096
    target_bytes = int(host_total_bytes * 0.95)
    pages = target_bytes // page_size
    return pages, round(target_bytes / 1024**3)


async def _fetch() -> dict[str, Any]:
    unified = await memory.unified()
    cmdline = _read_cmdline()
    params = parse_cmdline_uma_params(cmdline)

    host_total = unified["host"]["total"]
    gtt_total = unified["primary"]["total"]

    verdict = "unknown"
    headroom_gb = None
    suggestion = None
    if host_total and gtt_total:
        headroom_gb = round((host_total - gtt_total) / 1024**3, 1)
        if headroom_gb > _HEADROOM_SLACK_GB:
            verdict = "capped_below_installed_ram"
            pages, gib = _suggest_pages_limit(host_total)
            suggestion = {
                "grub_cmdline_append": f"amdgpu.gttsize={gib * 1024} ttm.pages_limit={pages}",
                "target_gib": gib,
            }
        else:
            verdict = "fully_utilized"

    return {
        "memory": unified,
        "cmdline_params": params,
        "cmdline_source": cmdline,
        "headroom_gb": headroom_gb,
        "verdict": verdict,
        "suggestion": suggestion,
    }


async def uma(*, force: bool = False) -> dict[str, Any]:
    entry = await cache.get("uma", _fetch, ttl=config.CACHE_TTL["uma"], force=force)
    return entry.value
