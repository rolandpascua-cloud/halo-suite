"""PTY-backed subprocess session, bridged to a WebSocket by backend/api/terminal.py.

Launch order is opencode -> aider -> plain bash, never silently degrading:
the caller gets back which one actually started so the frontend can show it,
rather than a shell that looks like it's running an AI agent but isn't.
"""

from __future__ import annotations

import asyncio
import fcntl
import logging
import os
import pty
import shutil
import signal
import struct
import termios
from dataclasses import dataclass

from backend import config
from backend.lemonade.endpoint import LemonadeEndpoint
from backend.terminal.opencode import build_config_content

log = logging.getLogger("halo-suite.terminal")

REAP_TIMEOUT = 3.0


@dataclass
class LaunchResult:
    agent: str  # "opencode" | "aider" | "bash"
    fallback_reason: str | None


def _augmented_path() -> str:
    """System PATH with scripts/install-opencode.sh's local vendor bin
    prepended, so a locally-vendored opencode (no sudo required to install)
    is found the same way a system-PATH one would be -- see config.py's
    OPENCODE_VENDOR_BIN for why a global `npm install -g` isn't used."""
    vendor_bin = config.OPENCODE_VENDOR_BIN.resolve()
    system_path = os.environ.get("PATH", "")
    return f"{vendor_bin}:{system_path}" if vendor_bin.is_dir() else system_path


def _pick_agent(path: str) -> LaunchResult:
    if shutil.which("opencode", path=path):
        return LaunchResult(agent="opencode", fallback_reason=None)
    if shutil.which("aider", path=path):
        return LaunchResult(agent="aider", fallback_reason="opencode not found on PATH")
    return LaunchResult(agent="bash", fallback_reason="neither opencode nor aider found on PATH")


def _build_env(endpoint: LemonadeEndpoint, model: str | None, agent: str, path: str) -> dict[str, str]:
    env = dict(os.environ)
    env["PATH"] = path
    env["TERM"] = "xterm-256color"
    # Purely for the Aider fallback and ad-hoc curl/model CLIs in the shell --
    # OpenCode does NOT honor these (see terminal/opencode.py's docstring), so
    # its routing depends entirely on OPENCODE_CONFIG_CONTENT below.
    env["OPENAI_BASE_URL"] = endpoint.base_url
    env["OPENAI_API_KEY"] = endpoint.api_key or "lemonade"
    if model:
        env["OPENAI_MODEL"] = model

    if agent == "opencode" and model:
        env["OPENCODE_CONFIG_CONTENT"] = build_config_content(endpoint, model)

    # Never expose sudo credential prompting to a session reachable from a
    # browser tab; the PTY runs as the invoking user, not root, and this
    # closes off the one path that could otherwise silently escalate.
    env.pop("SUDO_ASKPASS", None)
    env["PATH"] = ":".join(p for p in env.get("PATH", "").split(":") if p and "sudo" not in p.lower())
    return env


class TerminalSession:
    def __init__(self) -> None:
        self.master_fd: int | None = None
        self.pid: int | None = None
        self.agent: str = "bash"
        self.fallback_reason: str | None = None

    def start(self, endpoint: LemonadeEndpoint, model: str | None) -> None:
        path = _augmented_path()
        launch = _pick_agent(path)
        self.agent = launch.agent
        self.fallback_reason = launch.fallback_reason
        env = _build_env(endpoint, model, launch.agent, path)

        argv = {"opencode": ["opencode"], "aider": ["aider"], "bash": ["bash", "-l"]}[launch.agent]

        pid, master_fd = pty.fork()
        if pid == 0:  # child
            try:
                os.execvpe(argv[0], argv, env)
            except OSError:
                os._exit(127)  # pragma: no cover - exec failure in child

        self.pid = pid
        self.master_fd = master_fd
        os.set_blocking(master_fd, False)
        if launch.fallback_reason:
            log.info("[terminal] launched %s (%s)", launch.agent, launch.fallback_reason)
        else:
            log.info("[terminal] launched %s", launch.agent)

    def resize(self, rows: int, cols: int) -> None:
        if self.master_fd is None:
            return
        winsize = struct.pack("HHHH", rows, cols, 0, 0)
        fcntl.ioctl(self.master_fd, termios.TIOCSWINSZ, winsize)

    def write(self, data: bytes) -> None:
        if self.master_fd is not None:
            os.write(self.master_fd, data)

    async def read(self, loop: asyncio.AbstractEventLoop) -> bytes:
        """One chunk of PTY output, or b"" on EOF (process exited)."""
        future: asyncio.Future[bytes] = loop.create_future()

        def _on_readable() -> None:
            loop.remove_reader(self.master_fd)
            try:
                chunk = os.read(self.master_fd, 65536)
            except OSError:
                chunk = b""
            if not future.done():
                future.set_result(chunk)

        loop.add_reader(self.master_fd, _on_readable)
        try:
            return await future
        except asyncio.CancelledError:
            loop.remove_reader(self.master_fd)
            raise

    async def close(self, loop: asyncio.AbstractEventLoop) -> None:
        """Terminate the process group and always reap -- an orphaned PTY
        child is exactly the failure mode a browser-facing terminal must not
        leave behind."""
        if self.master_fd is not None:
            loop.remove_reader(self.master_fd)
            try:
                os.close(self.master_fd)
            except OSError:
                pass
            self.master_fd = None

        if self.pid is None:
            return
        try:
            os.killpg(self.pid, signal.SIGHUP)
        except ProcessLookupError:
            self.pid = None
            return

        for _ in range(int(REAP_TIMEOUT * 10)):
            try:
                reaped_pid, _ = os.waitpid(self.pid, os.WNOHANG)
            except ChildProcessError:
                self.pid = None
                return
            if reaped_pid == self.pid:
                self.pid = None
                return
            await asyncio.sleep(0.1)

        try:
            os.killpg(self.pid, signal.SIGKILL)
            os.waitpid(self.pid, 0)
        except (ProcessLookupError, ChildProcessError):
            pass
        self.pid = None
