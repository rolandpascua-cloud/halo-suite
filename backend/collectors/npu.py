"""XDNA2 NPU status: device presence, driver, power mode, memlock headroom.

backend.collectors.xrt already parses `xrt-smi examine`; this module adds the
device-node/driver checks and the memlock rlimit check that xrt-smi itself
depends on (see sysfs.memlock_limit -- a too-low RLIMIT_MEMLOCK is a known,
easy-to-hit cause of NPU workloads failing to allocate, and it is invisible
from `xrt-smi examine` output alone).
"""

from __future__ import annotations

from typing import Any

from backend import config
from backend.collectors import xrt
from backend.core import errors, hostroot, sysfs
from backend.core.cache import cache

# The 64 MiB MAP_LOCKED region xrt-smi itself maps, per strix-dash's docs --
# config.MEMLOCK_MINIMUM adds headroom above that so a tight-but-passing
# limit doesn't get flagged.
MEMLOCK_MINIMUM = 128 * 1024 * 1024


def _device_present() -> bool:
    return hostroot.hpath(*config.NPU_DEVICE).exists()


def _module_loaded() -> bool:
    return hostroot.hpath("sys", "module", "amdxdna").is_dir()


async def _fetch() -> dict[str, Any]:
    device_present = _device_present()
    module_loaded = _module_loaded()

    try:
        xrt_report = await xrt.examine()
    except errors.ToolError as exc:
        # Reproduced directly: xrt-smi can genuinely fail with a device-busy
        # IOCTL error while the NPU is actively serving a loaded model (e.g.
        # an flm/NPU-recipe model loaded via the new Load control) -- not a
        # missing-tool case, but the same "degrade this section, don't crash
        # the whole collection" contract every other collector already
        # follows (see rocm.memory()) applies here too. Losing the whole
        # Analysis/Prompt Lab run over a busy device that will free up again
        # in seconds would be a worse outcome than an "unavailable" NPU panel.
        xrt_report = {"available": False, "reason": str(exc)}

    memlock_bytes, memlock_unlimited = sysfs.memlock_limit()
    memlock_ok = memlock_unlimited or (memlock_bytes is not None and memlock_bytes >= MEMLOCK_MINIMUM)

    device_path = hostroot.hpath(*config.NPU_DEVICE)
    permissions = None
    if device_present:
        import os
        import stat

        st = device_path.stat()
        permissions = {
            "mode": stat.filemode(st.st_mode),
            "readable": os.access(device_path, os.R_OK),
            "writable": os.access(device_path, os.W_OK),
        }

    return {
        "device_present": device_present,
        "device_path": str(device_path),
        "driver_loaded": module_loaded,
        "permissions": permissions,
        "memlock": {
            "unlimited": memlock_unlimited,
            "bytes": memlock_bytes,
            "minimum_required_bytes": MEMLOCK_MINIMUM,
            "sufficient": memlock_ok,
        },
        "xrt_examine": xrt_report,
    }


async def npu(*, force: bool = False) -> dict[str, Any]:
    entry = await cache.get("npu", _fetch, ttl=config.CACHE_TTL["npu"], force=force)
    return entry.value
