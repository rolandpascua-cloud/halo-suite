"""Tests for backend/lemonade/control.py's response-shape handling.

The request-shape facts this module encodes (model_name not model, ctx_size
top-level not nested, unload-before-load) were established empirically
against a real server -- see control.py's module docstring. These tests
cover the parts that don't need a live model: parsing /health into a status
dict, and surfacing a rejected /load as a typed error.
"""

import asyncio

import httpx
import pytest

from backend.core.errors import ErrorCode, ToolError
from backend.lemonade import control
from backend.lemonade.endpoint import LemonadeEndpoint


def _endpoint():
    return LemonadeEndpoint(base_url="http://x/api/v1", api_key="k", tier="system", owns_process=False, version="1.0")


class _FakeClient:
    def __init__(self, handler):
        self._handler = handler

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def get(self, url, **kwargs):
        return self._handler("GET", url, None)

    async def post(self, url, json=None, **kwargs):
        return self._handler("POST", url, json)


def _resp(status_code, json_body):
    request = httpx.Request("GET", "http://x")
    return httpx.Response(status_code, json=json_body, request=request)


def test_get_status_extracts_the_loaded_models_ctx_size(monkeypatch):
    health_body = {
        "status": "ok",
        "version": "10.5.1",
        "model_loaded": "Qwen3-Coder-30B-A3B-Instruct-Q8_0-GGUF-Q8_0",
        "all_models_loaded": [
            {
                "model_name": "Qwen3-Coder-30B-A3B-Instruct-Q8_0-GGUF-Q8_0",
                "recipe": "llamacpp",
                "recipe_options": {"ctx_size": 32768},
                "device": "gpu",
            }
        ],
    }

    def handler(method, url, body):
        assert url.endswith("/health")
        return _resp(200, health_body)

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: _FakeClient(handler))

    status = asyncio.run(control.get_status(_endpoint()))
    assert status["model"] == "Qwen3-Coder-30B-A3B-Instruct-Q8_0-GGUF-Q8_0"
    assert status["ctx_size"] == 32768
    assert status["device"] == "gpu"


def test_get_status_when_nothing_is_loaded(monkeypatch):
    def handler(method, url, body):
        return _resp(200, {"status": "ok", "version": "10.5.1", "model_loaded": None, "all_models_loaded": []})

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: _FakeClient(handler))

    status = asyncio.run(control.get_status(_endpoint()))
    assert status["model"] is None
    assert status["ctx_size"] is None


def test_load_model_sends_model_name_and_top_level_ctx_size(monkeypatch):
    """Reproduced empirically: `model` (not `model_name`) gets HTTP 400, and
    `ctx_size` nested under recipe_options is silently ignored. Both facts
    are encoded directly in the request this sends."""
    calls = []

    def handler(method, url, body):
        calls.append((method, url, body))
        if url.endswith("/unload"):
            return _resp(200, {"status": "success"})
        if url.endswith("/load"):
            return _resp(200, {"status": "success", "model_name": "m", "recipe": "llamacpp"})
        if url.endswith("/health"):
            return _resp(
                200,
                {
                    "status": "ok",
                    "version": "1.0",
                    "model_loaded": "m",
                    "all_models_loaded": [{"model_name": "m", "recipe_options": {"ctx_size": 16384}}],
                },
            )
        raise AssertionError(f"unexpected call to {url}")

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: _FakeClient(handler))

    status = asyncio.run(control.load_model(_endpoint(), "m", 16384))

    load_call = next(c for c in calls if c[1].endswith("/load"))
    assert load_call[2] == {"model_name": "m", "ctx_size": 16384}
    assert any(c[1].endswith("/unload") for c in calls), "must unload before loading"
    assert status["ctx_size"] == 16384


def test_load_model_without_ctx_size_omits_the_field(monkeypatch):
    """No ctx_size means 'use the server's default' -- must not send ctx_size:
    null or 0, which could be interpreted as an explicit tiny context."""
    calls = []

    def handler(method, url, body):
        calls.append((method, url, body))
        if url.endswith("/health"):
            return _resp(200, {"status": "ok", "version": "1.0", "model_loaded": "m", "all_models_loaded": []})
        return _resp(200, {"status": "success"})

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: _FakeClient(handler))

    asyncio.run(control.load_model(_endpoint(), "m", None))
    load_call = next(c for c in calls if c[1].endswith("/load"))
    assert "ctx_size" not in load_call[2]


def test_load_model_raises_a_typed_error_on_rejection(monkeypatch):
    def handler(method, url, body):
        if url.endswith("/load"):
            return _resp(400, {"error": {"message": "bad ctx_size"}})
        return _resp(200, {"status": "success"})

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: _FakeClient(handler))

    with pytest.raises(ToolError) as exc_info:
        asyncio.run(control.load_model(_endpoint(), "m", 999999999))
    assert exc_info.value.code == ErrorCode.MODEL_LOAD_ERROR
