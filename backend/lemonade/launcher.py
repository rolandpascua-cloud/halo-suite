"""Tier-3 launcher: supervises a bundled ``lemond`` subprocess.

Only used when no ``LEMONADE_BASE_URL`` override is set and no system-wide
Lemonade Server answers on :13305 (see endpoint.py). This is the path a fresh
GitHub clone with no prior Lemonade install takes.

Adapted from the reference launcher pattern in the amd-skills
local-ai-app-integration skill (subprocess + fresh API key + free-port probe +
health poll), with logging expanded to cover every lifecycle stage per that
skill's guidance -- spawn, health, backend install, model pull, first
inference -- since a local integration's most common failure mode is a
silent, unexplained blank result.
"""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
import socket
import subprocess

import httpx

from backend import config
from backend.core import errors

log = logging.getLogger("halo-suite.lemonade")

_LEMOND_BIN_NAMES = ("lemond", "lemond.exe")


def _lemond_binary() -> str | None:
    for name in _LEMOND_BIN_NAMES:
        candidate = config.VENDOR_DIR / name
        if candidate.is_file():
            return str(candidate)
    return None


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class LemonadeLauncher:
    """Owns a single bundled ``lemond`` subprocess for the app's lifetime."""

    def __init__(self) -> None:
        self._proc: subprocess.Popen[bytes] | None = None
        self.port: int | None = None
        self.api_key: str | None = None

    async def start(self, attempts: int = 3) -> tuple[str, str]:
        binary = _lemond_binary()
        if binary is None:
            raise errors.lemonade_unreachable(
                "vendor/lemonade/lemond",
                "bundled binary not found -- run scripts/fetch-lemonade.sh (or scripts/bootstrap.sh) first",
            )

        config.LEMONADE_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        last_error: Exception | None = None

        for attempt in range(1, attempts + 1):
            port = _free_port()
            key = secrets.token_urlsafe(32)
            log.info("[lemond] starting on port %d (attempt %d/%d)", port, attempt, attempts)
            try:
                proc = subprocess.Popen(
                    [binary, str(config.LEMONADE_CACHE_DIR), "--port", str(port), "--host", "127.0.0.1"],
                    env={**_base_env(), "LEMONADE_API_KEY": key},
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except OSError as exc:
                last_error = exc
                log.warning("[lemond] failed to spawn: %s", exc)
                continue

            base_url = f"http://127.0.0.1:{port}/api/v1"
            healthy = await self._wait_healthy(base_url, key, first_run=(attempt == 1))
            if healthy:
                self._proc = proc
                self.port = port
                self.api_key = key
                log.info("[lemond] healthy on port %d", port)
                return base_url, key

            # Likely a port race (something else bound it between _free_port()
            # and lemond's own bind) or a slow first-run extraction that still
            # hasn't finished within the timeout. Kill this attempt and retry
            # with a fresh port rather than leaving a half-started process.
            log.warning("[lemond] did not become healthy on port %d; retrying", port)
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)

        raise errors.lemonade_unreachable(
            "bundled lemond", f"failed to reach a healthy state after {attempts} attempts"
        ) from last_error

    async def _wait_healthy(self, base_url: str, key: str, *, first_run: bool) -> bool:
        deadline_s = config.LEMONADE_FIRST_RUN_HEALTH_TIMEOUT if first_run else config.LEMONADE_HEALTH_TIMEOUT_WARM
        headers = {"Authorization": f"Bearer {key}"}
        loop = asyncio.get_event_loop()
        started = loop.time()
        async with httpx.AsyncClient(timeout=2.0) as client:
            while loop.time() - started < deadline_s:
                try:
                    resp = await client.get(f"{base_url}/health", headers=headers)
                    if resp.status_code == 200:
                        return True
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(0.5)
        return False

    async def stop(self) -> None:
        """Terminate the owned subprocess and wait for it -- never orphan it."""
        if self._proc is None:
            return
        log.info("[lemond] stopping (pid=%d)", self._proc.pid)
        self._proc.terminate()
        try:
            await asyncio.get_event_loop().run_in_executor(None, self._proc.wait, 5)
        except subprocess.TimeoutExpired:
            log.warning("[lemond] did not exit within 5s; killing")
            self._proc.kill()
            await asyncio.get_event_loop().run_in_executor(None, self._proc.wait, 5)
        self._proc = None


def _base_env() -> dict[str, str]:
    return dict(os.environ)


async def ensure_backend_and_model(endpoint_base_url: str, api_key: str) -> None:
    """First-run setup for a freshly spawned bundled lemond: install a
    backend if needed and pull the default model so the first inference
    isn't a silent blank result.

    Per the local-ai-app-integration skill: health=200 means the server is
    up, not that inference will work. A model that exists in the catalog but
    was never pulled returns an empty completion with HTTP 200 -- there is no
    error to catch, so this step is not optional.
    """
    headers = {"Authorization": f"Bearer {api_key}"}
    async with httpx.AsyncClient(timeout=600.0, headers=headers) as client:
        # show_all=true is required here, not optional: plain GET /models
        # returns only already-downloaded weights, which on a genuinely fresh
        # tier-3 spawn is empty -- that made the "is target pullable" check
        # below backwards, always concluding nothing was pullable and
        # silently skipping the pull on every real first run. Reproduced
        # directly: a bare GET /models returned 4 entries (all
        # already-downloaded) while GET /models?show_all=true returned 137.
        models_resp = await client.get(f"{endpoint_base_url}/models", params={"show_all": "true"})
        models_resp.raise_for_status()
        catalog = {m["id"] for m in models_resp.json().get("data", [])}

        target = config.LEMONADE_DEFAULT_MODEL
        if target not in catalog:
            log.warning(
                "[lemond] default model %s not in catalog (%d models); skipping auto-pull, user must pick one",
                target,
                len(catalog),
            )
            return

        log.info("[lemond] pulling model %s...", target)
        pull_resp = await client.post(f"{endpoint_base_url}/pull", json={"model": target})
        if pull_resp.status_code >= 400:
            log.warning("[lemond] pull returned %d for %s: %s", pull_resp.status_code, target, pull_resp.text[:500])
            return
        log.info("[lemond] model %s ready", target)
