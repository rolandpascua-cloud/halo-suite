# Adapted from strix-dash (https://github.com/rolandpascua-cloud/strix-dash), MIT License.
"""Read-only telemetry endpoints backing the Overview tab and feeding the
Step 3 agent's tool-calling collectors.
"""

from __future__ import annotations

from fastapi import APIRouter

from backend.collectors import boot as boot_collector
from backend.collectors import history, npu, os_packages, rocm, services, uma
from backend.collectors import host as host_collector
from backend.core import models

router = APIRouter(prefix="/telemetry", tags=["telemetry"])


@router.get("/host")
async def get_host():
    return models.ok(host_collector.snapshot())


@router.get("/host/static")
async def get_host_static():
    return models.ok(host_collector.static_info())


@router.get("/host/iommu")
async def get_iommu():
    return models.ok(host_collector.iommu())


@router.get("/host/fans")
async def get_fans():
    return models.ok(host_collector.fans())


@router.get("/gpu")
async def get_gpu():
    return models.ok(await rocm.live())


@router.get("/gpu/info")
async def get_gpu_info():
    return models.ok(await rocm.info())


@router.get("/uma")
async def get_uma():
    return models.ok(await uma.uma())


@router.get("/npu")
async def get_npu():
    return models.ok(await npu.npu())


@router.get("/history")
async def get_history():
    return models.ok(await history.history())


@router.get("/packages")
async def get_packages():
    return models.ok(await os_packages.packages())


@router.get("/packages/apt-history")
async def get_apt_history():
    return models.ok(await os_packages.apt_history())


@router.get("/services")
async def get_services():
    return models.ok(await services.services())


@router.get("/boot")
async def get_boot():
    return models.ok(await boot_collector.boot())


@router.get("/all")
async def get_all():
    """One round trip for the Overview poller -- the fast, pollable subset
    only. History/packages/services/boot are comparatively slow or
    subprocess-heavy and are fetched on demand by their own routes and by
    the Step 3 agent's tool calls, not on every 2s tick."""
    return models.ok(
        {
            "host": host_collector.snapshot(),
            "uma": await uma.uma(),
            "gpu": await rocm.live(),
            "npu": await npu.npu(),
        }
    )
