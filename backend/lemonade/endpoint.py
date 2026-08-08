"""Three-tier Lemonade endpoint resolution.

halo-suite is distributed to machines that may or may not already have a
Lemonade server running. Rather than assume either, resolution tries three
things in order and settles on the first that works, logging the decision so
"why is it talking to :13305 / :random-port" is answerable from the console:

1. ``LEMONADE_BASE_URL`` env var, if set -- an explicit override always wins,
   with no probing.
2. The well-known system-wide Lemonade Server port (``:13305``). If something
   answers ``/health`` there, adopt it -- this is what happens on a dev box
   that already runs Lemonade Server, and it avoids spawning a redundant
   second copy with its own model cache.
3. The bundled embeddable ``lemond`` under ``vendor/lemonade/``, spawned as a
   private subprocess on a free port with a fresh API key. This is what a
   fresh GitHub clone gets.

Every caller downstream (the agent, the terminal's OpenCode config) consumes
only the resulting :class:`LemonadeEndpoint` and never knows which tier
produced it.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

import httpx

from backend import config
from backend.lemonade.launcher import LemonadeLauncher, ensure_backend_and_model

log = logging.getLogger("halo-suite.lemonade")


@dataclass
class LemonadeEndpoint:
    base_url: str
    api_key: str
    tier: str  # "override" | "system" | "bundled"
    owns_process: bool
    version: str | None = None


async def _probe_health(base_url: str, api_key: str | None, timeout: float) -> str | None:
    """Return the reported server version on HTTP 200, else None.

    Never raises -- an unreachable tier-2 candidate is an expected, common
    outcome (no system Lemonade installed), not a fault.
    """
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.get(f"{base_url}/health", headers=headers)
        if resp.status_code == 200:
            return resp.json().get("version")
    except (httpx.HTTPError, ValueError):
        pass
    return None


async def resolve() -> tuple[LemonadeEndpoint, LemonadeLauncher | None]:
    """Resolve the endpoint to use for this run of the app.

    Returns the endpoint plus the launcher that owns it (None unless tier 3),
    so the caller can register the launcher's shutdown with the app lifespan.
    """
    # Tier 1: explicit override, no probing.
    if config.LEMONADE_BASE_URL_OVERRIDE:
        base_url = config.LEMONADE_BASE_URL_OVERRIDE
        version = await _probe_health(base_url, None, config.LEMONADE_HEALTH_TIMEOUT)
        log.info("[lemonade] using LEMONADE_BASE_URL override: %s (version=%s)", base_url, version)
        return LemonadeEndpoint(base_url=base_url, api_key="lemonade", tier="override", owns_process=False, version=version), None

    # Tier 2: adopt an already-running system-wide server.
    version = await _probe_health(config.LEMONADE_SYSTEM_URL, None, config.LEMONADE_HEALTH_TIMEOUT)
    if version is not None:
        log.info("[lemonade] adopted system server at %s (version=%s)", config.LEMONADE_SYSTEM_URL, version)
        return (
            LemonadeEndpoint(base_url=config.LEMONADE_SYSTEM_URL, api_key="lemonade", tier="system", owns_process=False, version=version),
            None,
        )
    log.info("[lemonade] no system server at %s; falling back to bundled lemond", config.LEMONADE_SYSTEM_URL)

    # Tier 3: spawn the bundled embeddable binary.
    launcher = LemonadeLauncher()
    base_url, api_key = await launcher.start()
    version = await _probe_health(base_url, api_key, config.LEMONADE_HEALTH_TIMEOUT)
    log.info("[lemonade] spawned bundled lemond on %s (version=%s)", base_url, version)

    # health=200 means the server is up, not that inference will work: a
    # fresh tier-3 spawn has zero models downloaded, and the Analysis tab's
    # picker only lists downloaded models -- without this, a first-time
    # GitHub user would see an empty model dropdown with no way to populate
    # it. Best-effort: a failure here shouldn't prevent the app from starting,
    # only leave the user to pick/pull a model manually.
    try:
        await ensure_backend_and_model(base_url, api_key)
    except Exception:
        log.exception("[lemonade] default model setup failed; the model picker may be empty")

    return LemonadeEndpoint(base_url=base_url, api_key=api_key, tier="bundled", owns_process=True, version=version), launcher
