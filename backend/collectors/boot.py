"""Boot configuration: bootloader, cmdline, kernel init logs, firmware.

Bootloader detection matters more than it looks: stock Debian/Ubuntu installs
typically use GRUB (/etc/default/grub), but at least one real AMD Strix Halo
vendor distro observed during development boots via systemd-boot with a
Unified Kernel Image and has no /etc/default/grub at all. Assuming GRUB
unconditionally would silently produce an empty boot-config section on that
machine. Both are probed; neither being present is reported as such rather
than as an error.

Kernel ring-buffer access is similarly not guaranteed: kernel.dmesg_restrict=1
(the common default) blocks unprivileged `dmesg` and `journalctl -k` alike.
That is treated as an expected, reportable condition -- not a fault -- per
the "explicit unavailable, not a raised error" pattern the rest of this
package follows.
"""

from __future__ import annotations

import re
from typing import Any

from backend import config
from backend.core import hostroot
from backend.core.cache import cache
from backend.core.runner import run_tool

_RELEVANT_RE = re.compile(r"amdgpu|iommu|amdxdna|ttm|xdna", re.IGNORECASE)


def _read_cmdline() -> str:
    try:
        return hostroot.hpath(*config.PROC_CMDLINE).read_text().strip()
    except OSError:
        return ""


def _grub_config() -> dict[str, Any]:
    path = hostroot.hpath(*config.GRUB_DEFAULT)
    try:
        if not path.is_file():
            return {"available": False, "bootloader": "grub", "reason": f"{path} not found"}
        text = path.read_text(errors="replace")
    except OSError as exc:
        return {"available": False, "bootloader": "grub", "reason": str(exc)}

    cmdline_default = None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("GRUB_CMDLINE_LINUX_DEFAULT=") or line.startswith("GRUB_CMDLINE_LINUX="):
            cmdline_default = line.split("=", 1)[1].strip().strip('"')
            break

    return {"available": True, "bootloader": "grub", "source": str(path), "cmdline_default": cmdline_default}


def _systemd_boot_config() -> dict[str, Any]:
    # /boot and /efi mount points vary by install; check the common ones.
    # The EFI system partition is commonly mounted 0700 -- .is_dir() raises
    # PermissionError rather than returning False in that case, so every
    # check here is wrapped rather than assumed to fail silently to False.
    last_reason = "no loader/entries directory found"
    for candidate in (("boot", "loader", "entries"), ("efi", "loader", "entries"), ("boot", "efi", "loader", "entries")):
        entries_dir = hostroot.hpath(*candidate)
        try:
            if not entries_dir.is_dir():
                continue
            entries = sorted(p.name for p in entries_dir.glob("*.conf"))
        except PermissionError:
            last_reason = f"{entries_dir} exists but is not readable by this process"
            continue
        return {
            "available": True,
            "bootloader": "systemd-boot",
            "source": str(entries_dir),
            "entries": entries,
        }
    return {"available": False, "bootloader": "systemd-boot", "reason": last_reason}


async def _fetch_dmesg() -> dict[str, Any]:
    """Kernel init lines relevant to amdgpu/IOMMU/NPU, dmesg preferred,
    journalctl -k as fallback -- both can be blocked by dmesg_restrict.

    journalctl -k exits 0 with "-- No entries --" when this user lacks the
    adm/systemd-journal group rather than failing outright, so a 0-line
    result needs its own unavailable case -- otherwise it silently reads as
    "no amdgpu/IOMMU messages at boot" when the real story is "cannot see
    them" (verified: this is the common case for an unprivileged user, not a
    hypothetical).
    """
    result = await run_tool("dmesg")
    source = "dmesg"
    if not result.ok:
        result = await run_tool("journalctl", "-k", "-b", "--no-pager")
        source = "journalctl -k"

    if not result.ok:
        return {
            "available": False,
            "reason": "kernel log unreadable without elevated privileges (kernel.dmesg_restrict is likely set)",
            "lines": [],
        }

    if source == "journalctl -k" and "-- No entries --" in result.stdout:
        return {
            "available": False,
            "reason": (
                "journalctl ran but returned no entries -- this user is likely missing "
                "the 'adm' or 'systemd-journal' group needed to read other users' kernel messages"
            ),
            "lines": [],
        }

    lines = [ln for ln in result.stdout.splitlines() if _RELEVANT_RE.search(ln)]
    return {"available": True, "source": source, "lines": lines[-200:]}


def _dmi() -> dict[str, Any]:
    def read(rel: tuple[str, ...]) -> str | None:
        try:
            return hostroot.hpath(*rel).read_text().strip()
        except OSError:
            return None

    return {
        "bios_version": read(config.DMI_BIOS_VERSION),
        "bios_date": read(config.DMI_BIOS_DATE),
        "product_name": read(config.DMI_PRODUCT_NAME),
    }


async def _fetch() -> dict[str, Any]:
    grub = _grub_config()
    systemd_boot = _systemd_boot_config()
    return {
        "cmdline": _read_cmdline(),
        "grub": grub,
        "systemd_boot": systemd_boot,
        "bootloader_detected": (
            "grub" if grub["available"] else "systemd-boot" if systemd_boot["available"] else "unknown"
        ),
        "kernel_log": await _fetch_dmesg(),
        "dmi": _dmi(),
    }


async def boot(*, force: bool = False) -> dict[str, Any]:
    entry = await cache.get("boot", _fetch, ttl=config.CACHE_TTL["boot"], force=force)
    return entry.value
