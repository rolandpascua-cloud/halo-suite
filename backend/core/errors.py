# Adapted from strix-dash (https://github.com/rolandpascua-cloud/strix-dash), MIT License.
"""Error taxonomy.

Every failure the UI can show the user is one of these codes. The frontend
switches on ``code`` and never string-matches a message, so wording can change
without breaking the UI.

Degraded-but-understood conditions (a tool that isn't installed, a daemon that
isn't running) are *not* HTTP errors -- they return 200 with ``ok: false`` so a
panel renders its own explanatory state instead of a network failure.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class ErrorCode:
    TOOL_MISSING = "TOOL_MISSING"
    TOOL_NOT_EXECUTABLE = "TOOL_NOT_EXECUTABLE"
    TOOL_TIMEOUT = "TOOL_TIMEOUT"
    TOOL_FAILED = "TOOL_FAILED"
    PARSE_ERROR = "PARSE_ERROR"
    PERMISSION_DENIED = "PERMISSION_DENIED"
    DAEMON_INACTIVE = "DAEMON_INACTIVE"
    MEMLOCK_TOO_LOW = "MEMLOCK_TOO_LOW"
    INVALID_VALUE = "INVALID_VALUE"
    NOT_SUPPORTED = "NOT_SUPPORTED"
    MODEL_LOAD_ERROR = "MODEL_LOAD_ERROR"
    MODEL_TRUNCATED = "MODEL_TRUNCATED"
    LEMONADE_UNREACHABLE = "LEMONADE_UNREACHABLE"
    INTERNAL = "INTERNAL"


# Conditions the user can act on, rather than faults. These stay HTTP 200.
DEGRADED_CODES = frozenset(
    {
        ErrorCode.TOOL_MISSING,
        ErrorCode.TOOL_NOT_EXECUTABLE,
        ErrorCode.DAEMON_INACTIVE,
        ErrorCode.MEMLOCK_TOO_LOW,
        ErrorCode.NOT_SUPPORTED,
    }
)


@dataclass
class ToolError(Exception):
    """A normalised failure with everything the UI needs to explain itself."""

    code: str
    message: str
    hint: str | None = None
    install_command: str | None = None
    retryable: bool = False
    detail: dict[str, Any] = field(default_factory=dict)

    def __str__(self) -> str:  # pragma: no cover - trivial
        return f"{self.code}: {self.message}"

    @property
    def degraded(self) -> bool:
        return self.code in DEGRADED_CODES

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "code": self.code,
            "message": self.message,
            "retryable": self.retryable,
        }
        if self.hint:
            out["hint"] = self.hint
        if self.install_command:
            out["install_command"] = self.install_command
        if self.detail:
            out["detail"] = self.detail
        return out


def tool_missing(name: str, *, install_command: str | None = None) -> ToolError:
    return ToolError(
        code=ErrorCode.TOOL_MISSING,
        message=f"{name} is not installed",
        hint=f"Install {name} to enable this panel.",
        install_command=install_command,
    )


def tool_not_executable(name: str, path: str) -> ToolError:
    return ToolError(
        code=ErrorCode.TOOL_NOT_EXECUTABLE,
        message=f"{name} exists at {path} but is not executable by this process",
        hint="Check the file's permissions, or that PATH did not resolve into an unreachable location.",
        detail={"path": path},
    )


def timeout(name: str, seconds: float) -> ToolError:
    return ToolError(
        code=ErrorCode.TOOL_TIMEOUT,
        message=f"{name} did not finish within {seconds:g}s",
        retryable=True,
        detail={"timeout_s": seconds},
    )


def parse_error(name: str, reason: str, raw: str = "") -> ToolError:
    return ToolError(
        code=ErrorCode.PARSE_ERROR,
        message=f"Could not parse {name} output: {reason}",
        hint="The tool's output format may have changed between versions.",
        # Bounded so a runaway tool can't inflate the response.
        detail={"raw_excerpt": raw[:2048]} if raw else {},
    )


def permission_denied(what: str) -> ToolError:
    return ToolError(
        code=ErrorCode.PERMISSION_DENIED,
        message=f"Permission denied running {what}",
        hint="Check the file's execute permission for the user running halo-suite.",
        detail={"target": what},
    )


def daemon_inactive(name: str, *, start_command: str) -> ToolError:
    return ToolError(
        code=ErrorCode.DAEMON_INACTIVE,
        message=f"The {name} daemon is not running",
        hint=f"Start it with: {start_command}",
        install_command=start_command,
    )


def invalid_value(what: str, reason: str, **detail: Any) -> ToolError:
    return ToolError(
        code=ErrorCode.INVALID_VALUE,
        message=f"Invalid value for {what}: {reason}",
        detail=detail,
    )


def not_supported(what: str, reason: str) -> ToolError:
    return ToolError(
        code=ErrorCode.NOT_SUPPORTED,
        message=f"{what} is not supported on this hardware",
        hint=reason,
    )


def model_load_error(model: str, message: str) -> ToolError:
    """Lemonade failed to load the requested model.

    Verified behaviour: this arrives as HTTP 500 (openai.InternalServerError)
    with a body shaped {"error": {"code": "model_load_error", "message": ...}}
    -- a model registered against a missing local path fails exactly this
    way. The message is surfaced verbatim; do not paraphrase it in the UI."""
    return ToolError(
        code=ErrorCode.MODEL_LOAD_ERROR,
        message=message,
        hint=f"'{model}' failed to load. Pick a different model, or check the Lemonade server log.",
        retryable=True,
        detail={"model": model},
    )


def model_truncated(
    model: str,
    max_tokens: int,
    *,
    completion_tokens: int | None = None,
    prompt_tokens: int | None = None,
) -> ToolError:
    """finish_reason == "length" means generation stopped due to SOME length
    limit -- not necessarily the requested max_tokens. It fires identically
    when the server's actual (API-invisible) context window fills up first,
    which happens well short of max_tokens whenever prompt_tokens +
    max_tokens exceeds that ceiling. Reproduced directly: a request with
    max_tokens=40000 stopped at completion_tokens=1694 (prompt_tokens=2402,
    total exactly 4096) -- reporting "hit its cap (40000)" there is actively
    wrong and sends the user to raise a setting that cannot fix it.

    completion_tokens/prompt_tokens, when available from the response's own
    usage field, let this distinguish the two cases and give the right advice
    for whichever one actually happened.
    """
    hit_context_ceiling = completion_tokens is not None and completion_tokens < max_tokens * 0.95

    if hit_context_ceiling:
        total = (prompt_tokens or 0) + completion_tokens
        message = (
            f"{model} stopped after {completion_tokens} tokens (requested up to {max_tokens}) -- "
            f"this is short of the requested limit, so it hit the deployment's actual context "
            f"window instead (prompt {prompt_tokens} + completion {completion_tokens} = {total})"
        )
        hint = (
            "Raising the app's completion token limit will not help -- the deployment's real "
            "context size is invisible through the API and is smaller than what was requested. "
            "Reduce the prompt (lower HALO_SUITE_TOOL_RESULT_MAX_BYTES) for a bit more headroom, "
            "or increase the model's context size in the Lemonade Server configuration itself."
        )
    else:
        message = f"{model} hit its token cap ({max_tokens}) before finishing"
        hint = "Raise the completion token limit or shorten the collected system state."

    return ToolError(
        code=ErrorCode.MODEL_TRUNCATED,
        message=message,
        hint=hint,
        retryable=True,
        detail={
            "model": model,
            "max_tokens": max_tokens,
            "completion_tokens": completion_tokens,
            "prompt_tokens": prompt_tokens,
        },
    )


def lemonade_unreachable(base_url: str, reason: str) -> ToolError:
    return ToolError(
        code=ErrorCode.LEMONADE_UNREACHABLE,
        message=f"Could not reach Lemonade at {base_url}: {reason}",
        hint="Confirm a Lemonade server is running, or check HALO_SUITE_VENDOR_DIR if relying on the bundled copy.",
        retryable=True,
        detail={"base_url": base_url},
    )
