import time

from backend.terminal.tokens import TerminalSessionSpec, TokenStore


def test_issue_then_consume_returns_the_spec():
    store = TokenStore()
    token = store.issue(TerminalSessionSpec(model="Qwen3-4B-GGUF"))
    spec = store.consume(token)
    assert spec is not None
    assert spec.model == "Qwen3-4B-GGUF"


def test_a_token_is_single_use():
    store = TokenStore()
    token = store.issue(TerminalSessionSpec(model=None))
    assert store.consume(token) is not None
    # The whole point: a second consume of the same token, even immediately
    # after a successful first one, must fail -- a leaked token (referrer
    # header, proxy log) is worthless once used once.
    assert store.consume(token) is None


def test_an_unknown_token_is_rejected():
    store = TokenStore()
    assert store.consume("not-a-real-token") is None


def test_an_expired_token_is_rejected():
    store = TokenStore()
    token = store.issue(TerminalSessionSpec(model=None))
    # Directly backdate the expiry rather than sleeping 30s in a test.
    _expires_at, spec = store._tokens[token]
    store._tokens[token] = (time.monotonic() - 1.0, spec)
    assert store.consume(token) is None
