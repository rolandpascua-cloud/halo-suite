# Adapted from strix-dash (https://github.com/rolandpascua-cloud/strix-dash), MIT License.
"""Read-only sysfs/proc access.

halo-suite never writes to sysfs -- it recommends tuning changes in the
generated report, it does not apply them (see docs/DISTRIBUTION.md and the
plan's "Out of scope" section). strix-dash's write-allowlist machinery for fan
curves, charge limits, and keyboard backlight is therefore not carried over;
this module is reads only.

Every read function accepts either a resolved :class:`Path` (e.g. from
:func:`find_hwmon`, which discovers its target at runtime and cannot be a
static tuple) or a tuple of path components relative to the host root, which
is resolved through :func:`backend.core.hostroot.hpath`. Prefer the tuple form
for anything declared in :mod:`backend.config` -- it is what keeps a future
container image (see hostroot.py) a config change instead of a rewrite.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from backend.core import hostroot

PathLike = "Path | tuple[str, ...]"


def _resolve(path: Path | tuple[str, ...]) -> Path:
    if isinstance(path, tuple):
        return hostroot.hpath(*path)
    return path


def memlock_limit() -> tuple[int | None, bool]:
    """This process's RLIMIT_MEMLOCK as (bytes, is_unlimited).

    Distinct from what `flm validate` reports, which is the limit of whichever
    shell ran it. The service gets its own, set by LimitMEMLOCK= in the unit --
    /etc/security/limits.conf is applied by PAM and does not reach services.
    """
    import resource

    soft, _hard = resource.getrlimit(resource.RLIMIT_MEMLOCK)
    if soft == resource.RLIM_INFINITY:
        return None, True
    return soft, False


def find_hwmon(driver_name: str, hwmon_root: Path | tuple[str, ...] = ("sys", "class", "hwmon")) -> Path | None:
    """Resolve a hwmon directory by its driver name.

    hwmon indices are assigned in probe order and are NOT stable across boots --
    hardcoding an index would break on any reboot that probes devices in a
    different order.
    """
    root = _resolve(hwmon_root)
    if not root.is_dir():
        return None
    for entry in sorted(root.iterdir()):
        name_file = entry / "name"
        try:
            if name_file.read_text().strip() == driver_name:
                return entry.resolve()
        except OSError:
            continue
    return None


def read_text(path: Path | tuple[str, ...]) -> str | None:
    try:
        return _resolve(path).read_text().strip()
    except (OSError, UnicodeDecodeError):
        return None


def read_int(path: Path | tuple[str, ...]) -> int | None:
    raw = read_text(path)
    if raw is None:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def read_choices(path: Path | tuple[str, ...]) -> list[str]:
    raw = read_text(path)
    return raw.split() if raw else []


def describe(path: Path | tuple[str, ...]) -> dict[str, object]:
    """Presence/permission/value snapshot used by collectors and diagnostics."""
    import os

    resolved = _resolve(path)
    exists = resolved.exists()
    return {
        "path": str(resolved),
        "exists": exists,
        "readable": exists and os.access(resolved, os.R_OK),
        "value": read_text(resolved) if exists else None,
    }


def all_present(paths: Iterable[Path | tuple[str, ...]]) -> bool:
    return all(_resolve(p).exists() for p in paths)
