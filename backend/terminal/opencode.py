"""OpenCode provider config, generated per terminal session.

Verified directly against https://opencode.ai/docs/providers/ and
https://opencode.ai/docs/config/ before writing this -- two details that are
constraints, not style choices, and got this wrong on the first pass:

1. The config filename is ``opencode.json`` (or ``.jsonc``). ``.opencode`` is
   a *directory* mechanism; a file named ``.opencode.json`` is silently
   ignored, not an error.
2. OpenCode does **not** honor ``OPENAI_BASE_URL`` -- it only supports
   ``{env:VAR}`` substitution *inside* a config file. Env vars alone cannot
   redirect it; only this generated config can.

Injected via the ``OPENCODE_CONFIG_CONTENT`` env var (inline JSON), not a
written file: this way every terminal session picks up whatever model is
selected in the Analysis tab at spawn time, with nothing left on disk to go
stale between sessions.
"""

from __future__ import annotations

import json

from backend.lemonade.endpoint import LemonadeEndpoint


def build_config(endpoint: LemonadeEndpoint, model: str) -> dict:
    """Model IDs must exactly match what GET /models returns -- the caller is
    expected to have sourced `model` from that same endpoint (the terminal's
    model picker and the Analysis tab's both read /api/v1/analysis/models,
    so the two can't drift)."""
    return {
        "$schema": "https://opencode.ai/config.json",
        "provider": {
            "lemonade": {
                "npm": "@ai-sdk/openai-compatible",
                "name": "Lemonade (local)",
                "options": {
                    "baseURL": endpoint.base_url,
                    # Optional for the server (Lemonade accepted
                    # unauthenticated calls in testing here), but the
                    # @ai-sdk/openai-compatible client is happier with a
                    # non-empty value than a missing one.
                    "apiKey": endpoint.api_key or "lemonade",
                },
                "models": {model: {"name": model}},
            }
        },
        "model": f"lemonade/{model}",
    }


def build_config_content(endpoint: LemonadeEndpoint, model: str) -> str:
    return json.dumps(build_config(endpoint, model))
