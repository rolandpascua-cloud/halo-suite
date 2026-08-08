"""OpenAI function-calling schemas over the Step-2 collectors, plus a
name -> coroutine dispatch table.

Every tool result is JSON-serialised and truncated to a byte budget before
going back to the model -- a single fat `dmesg` dump or `dpkg -l` listing
must not blow the context window on its own. Truncation is on the serialised
JSON tail (state is normally front-loaded with the most decision-relevant
fields), and the truncation itself is reported in the payload so the model
knows the data is partial rather than silently trusting an incomplete count.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any

from backend import config
from backend.collectors import boot as boot_collector
from backend.collectors import history, npu, os_packages, rocm, services, uma
from backend.collectors import host as host_collector

# Sourced from config, not hardcoded here: see config.py's
# LEMONADE_TOOL_RESULT_MAX_BYTES for why this is deliberately tight (a
# verified small --ctx-size deployment, not a made-up number).
_MAX_RESULT_BYTES = config.LEMONADE_TOOL_RESULT_MAX_BYTES


async def _get_system_history() -> dict[str, Any]:
    return await history.history()


async def _get_os_and_packages() -> dict[str, Any]:
    pkgs = await os_packages.packages()
    apt = await os_packages.apt_history()
    static = host_collector.static_info()
    return {"static": static, "packages": pkgs, "apt_history": apt}


async def _get_uma_memory() -> dict[str, Any]:
    return await uma.uma()


async def _get_npu_status() -> dict[str, Any]:
    return await npu.npu()


async def _get_gpu_status() -> dict[str, Any]:
    return await rocm.info()


async def _get_services() -> dict[str, Any]:
    return await services.services()


async def _get_boot_config() -> dict[str, Any]:
    boot_data = await boot_collector.boot()
    iommu = host_collector.iommu()
    return {"boot": boot_data, "iommu": iommu}


TOOL_DISPATCH: dict[str, Callable[[], Awaitable[dict[str, Any]]]] = {
    "get_system_history": _get_system_history,
    "get_os_and_packages": _get_os_and_packages,
    "get_uma_memory": _get_uma_memory,
    "get_npu_status": _get_npu_status,
    "get_gpu_status": _get_gpu_status,
    "get_services": _get_services,
    "get_boot_config": _get_boot_config,
}


TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "get_system_history",
            "description": (
                "Recent shell command history (secrets already redacted), bucketed into "
                "workload signals (e.g. rocm_amd, local_llm, container, media, build). "
                "Use this to infer what the user actually does on this machine."
            ),
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_os_and_packages",
            "description": (
                "OS/kernel identity, installed AMD/ML-relevant packages (ROCm, XRT, "
                "amdgpu, PyTorch, Lemonade, containers), and recent apt install/remove history."
            ),
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_uma_memory",
            "description": (
                "Unified memory architecture state: the GTT/unified pool (primary, used by "
                "GPU compute), the small BIOS VRAM carveout (secondary, NOT a capacity limit), "
                "the TTM pages_limit ceiling, and a headroom verdict with a suggested "
                "amdgpu.gttsize/ttm.pages_limit cmdline change if installed RAM exceeds the ceiling."
            ),
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_npu_status",
            "description": (
                "XDNA2 NPU device presence, driver load state, permissions, RLIMIT_MEMLOCK "
                "headroom, and full `xrt-smi examine` output."
            ),
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_gpu_status",
            "description": "gfx1151 iGPU topology and capabilities from rocminfo.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_services",
            "description": (
                "Running systemd services, any failed units, and the slowest units at boot."
            ),
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_boot_config",
            "description": (
                "Bootloader (GRUB or systemd-boot, whichever is in use), kernel cmdline, "
                "IOMMU state, relevant kernel init log lines (amdgpu/IOMMU/NPU), and firmware "
                "(BIOS vendor/version/date)."
            ),
            "parameters": {"type": "object", "properties": {}},
        },
    },
]


def truncate_result(data: dict[str, Any], *, max_bytes: int = _MAX_RESULT_BYTES) -> str:
    """Serialise a tool result, truncating if it exceeds the byte budget.

    Truncation is reported inline (not silent) so the model doesn't treat a
    cut-off array as a complete one.
    """
    text = json.dumps(data, default=str)
    if len(text.encode("utf-8")) <= max_bytes:
        return text
    truncated = text.encode("utf-8")[:max_bytes].decode("utf-8", errors="ignore")
    return json.dumps({"_truncated": True, "_original_bytes": len(text.encode("utf-8")), "partial_json": truncated})


async def call_tool(name: str) -> str:
    """Run a tool by name and return its serialised, truncated result.

    All Step-2 collectors already degrade gracefully (available: False +
    reason, never a raised exception) for expected conditions, so this has
    no per-tool try/except -- an exception here is a genuine bug, not a
    degraded-but-understood state, and should propagate.
    """
    handler = TOOL_DISPATCH.get(name)
    if handler is None:
        return json.dumps({"error": f"unknown tool: {name}"})
    result = await handler()
    return truncate_result(result)
