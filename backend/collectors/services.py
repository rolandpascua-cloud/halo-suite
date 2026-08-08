"""systemd service health: running units, failed units, slowest boot units."""

from __future__ import annotations

import json
import re
from typing import Any

from backend import config
from backend.core.cache import cache
from backend.core.runner import run_tool

# systemd-analyze blame prints "<duration> <unit>" lines, right-aligned
# duration first, e.g. " 4.493s NetworkManager-wait-online.service".
_BLAME_LINE_RE = re.compile(r"^\s*([\d.]+)(ms|s|min)\s+(.+)$")


def _duration_to_ms(value: str, unit: str) -> float:
    n = float(value)
    if unit == "ms":
        return n
    if unit == "s":
        return n * 1000
    if unit == "min":
        return n * 60_000
    return n  # pragma: no cover - defensive


def parse_blame(text: str, *, limit: int = 15) -> list[dict[str, Any]]:
    out = []
    for line in text.splitlines():
        if match := _BLAME_LINE_RE.match(line):
            value, unit, name = match.groups()
            out.append({"unit": name.strip(), "duration_ms": round(_duration_to_ms(value, unit), 1)})
        if len(out) >= limit:
            break
    return out


async def _fetch() -> dict[str, Any]:
    running = await run_tool(
        "systemctl", "list-units", "--type=service", "--state=running", "--output=json", "--no-pager"
    )
    failed = await run_tool("systemctl", "--failed", "--output=json", "--no-pager")
    blame = await run_tool("systemd-analyze", "blame")

    running_units: list[dict[str, Any]] = []
    if running.ok:
        try:
            running_units = json.loads(running.stdout)
        except json.JSONDecodeError:
            pass

    failed_units: list[dict[str, Any]] = []
    if failed.ok:
        try:
            failed_units = json.loads(failed.stdout)
        except json.JSONDecodeError:
            pass

    slowest = parse_blame(blame.stdout) if blame.ok else []

    return {
        "running_count": len(running_units),
        "running": running_units,
        "failed": failed_units,
        "slowest_boot_units": slowest,
    }


async def services(*, force: bool = False) -> dict[str, Any]:
    entry = await cache.get("services", _fetch, ttl=config.CACHE_TTL["services"], force=force)
    return entry.value
