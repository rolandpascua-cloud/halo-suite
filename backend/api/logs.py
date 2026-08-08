"""Activity log endpoint.

Ported from lemonade-prompt-optimizer's server/routes/logs.js (MIT). The
`since` cursor is what makes UI polling incremental rather than re-fetching
the whole ring buffer every tick.
"""

from __future__ import annotations

from fastapi import APIRouter

from backend.core import activity, models

router = APIRouter(tags=["logs"])


@router.get("/logs")
async def get_logs(since: int | None = None):
    entries = activity.get(since)
    return models.ok({"entries": entries, "last_id": entries[-1]["id"] if entries else since})
