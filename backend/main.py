# Adapted from strix-dash (https://github.com/rolandpascua-cloud/strix-dash), MIT License.
"""halo-suite FastAPI application.

Single uvicorn worker only. backend.core.cache is per-process and provides
single-flight de-duplication of subprocess calls; running multiple workers
gives each its own cache (and its own Lemonade launcher!) and multiplies both
the tool invocations and the number of bundled lemond processes spawned.
"""

from __future__ import annotations

import asyncio
import logging
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from backend import config
from backend.core import models
from backend.core.errors import ErrorCode, ToolError
from backend.lemonade import endpoint as lemonade_endpoint

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("halo-suite")

STARTED_AT = time.time()
VERSION = "0.1.0"


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Resolve the Lemonade endpoint and warm slow caches without delaying
    the port bind.

    Resolution can take a while on a cold tier-3 spawn (first-run backend
    extraction), so it runs as a background task: uvicorn accepts connections
    immediately, the UI shows "connecting to Lemonade..." rather than hanging,
    and the app has a real port to answer /api/v1/health on even before
    Lemonade itself is ready.
    """
    from backend.collectors import rocm

    async def _warm() -> None:
        try:
            ep, launcher = await lemonade_endpoint.resolve()
            app.state.lemonade_endpoint = ep
            app.state.lemonade_launcher = launcher
        except Exception:
            log.exception("Lemonade endpoint resolution failed")
            app.state.lemonade_endpoint = None
            app.state.lemonade_launcher = None
        try:
            # rocminfo is slow (seconds) and cached forever (CACHE_TTL=None);
            # pay that cost here rather than on the first Overview page load.
            await rocm.info()
            log.info("rocminfo warm-up complete")
        except Exception:
            log.exception("rocminfo warm-up failed")

    app.state.lemonade_endpoint = None
    app.state.lemonade_launcher = None
    task = asyncio.create_task(_warm())
    yield
    task.cancel()
    launcher = getattr(app.state, "lemonade_launcher", None)
    if launcher is not None:
        await launcher.stop()


app = FastAPI(
    title="halo-suite",
    version=VERSION,
    lifespan=lifespan,
    docs_url=f"{config.API_PREFIX}/docs",
    openapi_url=f"{config.API_PREFIX}/openapi.json",
)


@app.middleware("http")
async def guard_writes(request: Request, call_next):
    """CSRF guard for state-changing requests.

    Binding to loopback does NOT stop a page in the user's browser from POSTing
    here, and these endpoints kick off model inference and spawn terminal
    sessions. Writes must carry a custom header (which forces a preflight
    cross-origin) and, when an Origin is present, it must be ours.
    """
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        origin = request.headers.get("origin")
        if origin and origin not in config.ALLOWED_ORIGINS:
            return JSONResponse(
                status_code=403,
                content=models.fail(
                    ToolError(
                        code=ErrorCode.PERMISSION_DENIED,
                        message="Cross-origin write rejected",
                        hint=f"Origin {origin} is not permitted.",
                    )
                ),
            )
        if config.WRITE_HEADER.lower() not in (k.lower() for k in request.headers):
            return JSONResponse(
                status_code=403,
                content=models.fail(
                    ToolError(
                        code=ErrorCode.PERMISSION_DENIED,
                        message="Missing required request header",
                        hint=f"State-changing requests must send {config.WRITE_HEADER}.",
                    )
                ),
            )
    return await call_next(request)


@app.exception_handler(ToolError)
async def tool_error_handler(request: Request, exc: ToolError) -> JSONResponse:
    return models.respond(exc)


@app.exception_handler(Exception)
async def unhandled_handler(request: Request, exc: Exception) -> JSONResponse:
    """Never leak a traceback to the browser; log it with a correlation id."""
    correlation = f"{int(time.time() * 1000):x}"
    log.exception("unhandled error [%s] on %s", correlation, request.url.path)
    return JSONResponse(
        status_code=500,
        content=models.fail(
            ToolError(
                code=ErrorCode.INTERNAL,
                message="Internal error",
                hint=f"Check the log for correlation id {correlation}.",
                detail={"correlation_id": correlation},
            )
        ),
    )


@app.get(f"{config.API_PREFIX}/health")
async def health() -> dict:
    ep = getattr(app.state, "lemonade_endpoint", None)
    return models.ok(
        {
            "status": "ok",
            "version": VERSION,
            "uptime_s": round(time.time() - STARTED_AT, 1),
            "api_prefix": config.API_PREFIX,
            "lemonade": {
                "connected": ep is not None,
                "tier": ep.tier if ep else None,
                "base_url": ep.base_url if ep else None,
                "server_version": ep.version if ep else None,
            },
        }
    )


def _mount_routers() -> None:
    """Attach routers that exist. Built incrementally, phase by phase."""
    for module_name, attr in (
        ("backend.api.telemetry", "router"),
        ("backend.api.lemonade", "router"),
        ("backend.api.analysis", "router"),
        ("backend.api.promptlab", "router"),
        ("backend.api.repoaudit", "router"),
        ("backend.api.folderassist", "router"),
        ("backend.api.logs", "router"),
        ("backend.api.terminal", "router"),
    ):
        try:
            module = __import__(module_name, fromlist=[attr])
        except ImportError:
            continue
        app.include_router(getattr(module, attr), prefix=config.API_PREFIX)


_mount_routers()


class RevalidatingStatic(StaticFiles):
    """Serve assets with must-revalidate.

    The frontend is plain ES modules and one stylesheet, with no content
    hashing in their filenames. Left to default caching, a browser keeps
    serving the old bundle after an upgrade.
    """

    async def get_response(self, path: str, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
        return response


# Static frontend last, so it cannot shadow the API routes above.
if config.FRONTEND_DIST.is_dir():
    app.mount(
        "/static",
        RevalidatingStatic(directory=str(config.FRONTEND_DIST)),
        name="static",
    )

    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(config.FRONTEND_DIST / "index.html")
else:  # pragma: no cover - dev convenience
    log.warning("frontend not found at %s; API only", config.FRONTEND_DIST)
