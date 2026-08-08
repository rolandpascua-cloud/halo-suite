"""Host-filesystem path resolution.

halo-suite ships as a bare-metal application (see docs/DISTRIBUTION.md) and
every collector today reads real absolute paths: ``/proc/cmdline``,
``/sys/module/ttm/parameters/pages_limit``, and so on. That works fine as long
as this process's mount namespace *is* the host's.

If halo-suite is ever run inside a container, the host filesystem is
reachable only via a bind mount (conventionally ``/:/host:ro``), and every one
of those hardcoded paths would need editing. Routing every path through this
one helper instead means that a container image is a config change
(``HALO_SUITE_HOST_ROOT=/host``), not a rewrite.

No container image ships today. This module costs nothing on bare metal --
``hpath("proc", "cmdline")`` resolves to ``Path("/proc/cmdline")`` unless the
env var is set -- so it is written now, before the collectors that would be
expensive to retrofit later.
"""

from __future__ import annotations

import os
from pathlib import Path


def host_root() -> Path:
    """The root the collectors should treat as '/'.

    Re-read on every call (not cached at import time) so tests can monkeypatch
    the env var without reloading the module.
    """
    return Path(os.environ.get("HALO_SUITE_HOST_ROOT", "/"))


def hpath(*parts: str) -> Path:
    """Join path components onto the host root.

    Always pass path components WITHOUT a leading slash, e.g.
    ``hpath("proc", "cmdline")`` not ``hpath("/proc/cmdline")`` -- joining an
    absolute path onto another with ``Path.__truediv__`` discards the first
    operand entirely, which would silently defeat the whole indirection.
    """
    root = host_root()
    for part in parts:
        if part.startswith("/"):
            raise ValueError(
                f"hpath() components must be relative, got {part!r}; "
                "an absolute component silently discards the host root"
            )
    return root.joinpath(*parts)
