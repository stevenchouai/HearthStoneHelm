"""Strategy planner adapter delegating to bundled HearthPilotPlanner.

Preserves the legacy module import path (`hslegend.adapters.legacy.strategy_planner`)
while completely eliminating dependencies on stripped Windows `ai/` and `search/` trees.
"""

from __future__ import annotations

from hpc_sim_pilot.planner import HearthPilotPlanner


class LegacyStrategyPlanner(HearthPilotPlanner):
    """Compatibility alias backed by bundled `HearthPilotPlanner`."""

    def __init__(self, time_limit=None, strategy_key=None, **kwargs):
        del time_limit
        super().__init__(strategy_key=strategy_key, **kwargs)


__all__ = ["LegacyStrategyPlanner", "HearthPilotPlanner"]
