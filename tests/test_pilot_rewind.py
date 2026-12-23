"""Rewind lethal checks using offline decision clients."""

from types import SimpleNamespace

import pytest

from hpc_operator.core.domain.recommendation import ActionKind
from hpc_sim_pilot.planner import HearthPilotPlanner


@pytest.mark.parametrize(
    "board_win, lethal, expected",
    [
        (0.88, True, ActionKind.TIMELINE_KEEP),
        (0.88, False, ActionKind.TIMELINE_UNDO),
        (0.88, None, ActionKind.TIMELINE_UNDO),
        (0.97, False, ActionKind.TIMELINE_KEEP),
    ],
)
def test_rewind_checks_for_lethal_only_before_undo(board_win, lethal, expected):
    searches = []
    reports = []

    def advise(req):
        searches.append(req)
        if lethal is None:
            raise RuntimeError("search unavailable")
        # Even a rounded 100% estimate alone does not prove lethal.
        return {"ok": True, "lethal": lethal, "winProb": 1.0}

    client = SimpleNamespace(
        predict_winrate=lambda req: {"ok": True, "winProb": board_win},
        advise=advise,
    )
    planner = HearthPilotPlanner(
        client=client,
        respect_wall_timers=False,
        report=reports.append,
    )
    planner._tracker.build_winrate_request = lambda: {"type": "winrate"}
    planner._tracker.build_advise_request = lambda: {"type": "advise", "pendingChoice": True}
    planner._last_win_prob = 99.98
    planner._last_win_prob_turn = 15
    state = SimpleNamespace(general_choice_id=11)
    decision = planner._decide_rewind_timeline(state, 15)
    assert decision[0] == expected
    assert planner._decide_rewind_timeline(state, 15) == decision
    assert len(searches) == (1 if board_win == 0.88 else 0)
    if searches:
        assert searches[0]["pendingChoice"] is False
    if lethal:
        assert decision[1] == planner.win_prob_for_turn(15) == 100.0
        # Emit a single clean recommendation report instead of duplicate lines.
        rec_lines = [line for line in reports if line.startswith("[策略推荐]")]
        assert len(rec_lines) == 1
        assert "斩杀线" in rec_lines[0]


def test_rewind_reuses_advise_only_result():
    searches = []

    def advise(req):
        searches.append(req)
        return {"ok": True, "lethal": False, "winProb": 0.31}

    planner = HearthPilotPlanner(client=SimpleNamespace(advise=advise), respect_wall_timers=False)
    planner._tracker.build_advise_request = lambda: {"type": "advise", "pendingChoice": True}
    planner._last_win_prob = 52.0
    decision, _ = planner._decide_rewind_timeline(SimpleNamespace(general_choice_id=9), 6)
    assert decision == ActionKind.TIMELINE_UNDO
    assert searches == [{"type": "advise", "pendingChoice": False}]
