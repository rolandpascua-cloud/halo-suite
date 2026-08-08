"""_gather_full_state runs every real Step-2 collector (no network, no
Lemonade) -- this is a cheap, deterministic-shape integration check that it
returns exactly the tool set the schemas advertise, on whatever machine the
suite runs on.
"""

import asyncio

from backend.agent.analyzer import _gather_full_state
from backend.agent.tools import TOOL_DISPATCH


def test_gather_full_state_returns_every_tool_key():
    full_state = asyncio.run(_gather_full_state())
    assert set(full_state.keys()) == set(TOOL_DISPATCH.keys())
    # Every collector must produce a JSON-serialisable dict, since this feeds
    # straight into json.dumps() in run_analysis -- a non-dict return would
    # signal a broken collector contract.
    for name, value in full_state.items():
        assert isinstance(value, dict), f"{name} returned {type(value)}, expected dict"
