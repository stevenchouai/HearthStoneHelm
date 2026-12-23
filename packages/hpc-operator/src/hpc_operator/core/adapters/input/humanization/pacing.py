"""Heavy-tailed decision pacing, situation-aware delays, and conservative action reordering."""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from typing import Any, Sequence

from .config import PacingConfig
from .session import SessionRhythmManager
from .time_budget import TurnTimeBudgetGuard


@dataclass(frozen=True)
class TurnContext:
    """Lightweight snapshot of current turn complexity."""

    mana: int = 0
    max_mana: int = 0
    hand_size: int = 0
    my_board_size: int = 0
    oppo_board_size: int = 0
    turn_number: int = 1


@dataclass(frozen=True)
class ReorderableAction:
    """Wrapper declaring whether an action may be safely reordered within a group."""

    payload: Any
    reorder_group: str | None = None
    is_pure_independent: bool = False
    has_side_effect: bool = True


def safe_reorder_actions(
    actions: Sequence[ReorderableAction],
    rng: random.Random,
    prob: float = 0.35,
) -> list[ReorderableAction]:
    """Conservatively reorder ONLY contiguous actions explicitly marked pure & independent.

    Any action lacking `is_pure_independent=True`, having `has_side_effect=True`,
    or with `reorder_group is None` stays strictly in its original position.
    """
    result = list(actions)
    n = len(result)
    i = 0
    while i < n:
        item = result[i]
        if (
            item.is_pure_independent
            and not item.has_side_effect
            and item.reorder_group is not None
        ):
            grp = item.reorder_group
            j = i + 1
            while (
                j < n
                and result[j].is_pure_independent
                and not result[j].has_side_effect
                and result[j].reorder_group == grp
            ):
                j += 1
            if j - i >= 2 and rng.random() < prob:
                chunk = result[i:j]
                rng.shuffle(chunk)
                result[i:j] = chunk
            i = j
        else:
            i += 1
    return result


class PacingController:
    """Generates heavy-tailed, context-weighted, budget-aware human thinking delays."""

    def __init__(
        self,
        config: PacingConfig | None = None,
        *,
        rng: random.Random | None = None,
        time_budget: TurnTimeBudgetGuard | None = None,
        session_rhythm: SessionRhythmManager | None = None,
    ) -> None:
        self.config = config or PacingConfig()
        self.rng = rng or random.Random()
        self.time_budget = time_budget
        self.session_rhythm = session_rhythm

    def complexity_multiplier(self, ctx: TurnContext | None) -> float:
        if ctx is None:
            return 1.0
        c = self.config
        raw = (
            1.0
            + max(0, ctx.mana) * c.complexity_mana_weight
            + max(0, ctx.hand_size) * c.complexity_hand_weight
            + max(0, ctx.my_board_size + ctx.oppo_board_size) * c.complexity_board_weight
        )
        return max(1.0, min(c.complexity_max_multiplier, raw))

    def _effective_scale(self, ctx: TurnContext | None) -> float:
        scale = self.complexity_multiplier(ctx)
        if self.session_rhythm is not None:
            scale *= self.session_rhythm.fatigue_speed_multiplier()
        if self.time_budget is not None:
            scale *= self.time_budget.delay_scale()
        return max(0.02, scale)

    def sample_action_delay(self, ctx: TurnContext | None = None) -> float:
        """Mixture heavy-tail delay: mostly [0.4, 1.5]s log-normal, rare [3.0, 6.0]s pause."""
        c = self.config
        budget_scale = self.time_budget.delay_scale() if self.time_budget is not None else 1.0
        allow_long = self.time_budget.allow_idle() if self.time_budget is not None else True

        if allow_long and c.long_pause_prob > 0.0 and self.rng.random() < c.long_pause_prob:
            base = self.rng.uniform(c.long_pause_min, c.long_pause_max)
            return max(0.05, base * budget_scale)

        raw = self.rng.lognormvariate(c.action_delay_lognorm_mu, max(0.05, c.action_delay_lognorm_sigma))
        base = max(c.action_delay_min, min(c.action_delay_max, raw))
        return max(0.03, base * self._effective_scale(ctx))

    def sample_turn_start_delay(self, ctx: TurnContext | None = None) -> float:
        """Reaction delay after player turn & draw settle (default 1.0-3.5s)."""
        c = self.config
        # Log-normal biased toward lower-mid of [turn_start_min, turn_start_max]
        mid = math.sqrt(max(0.05, c.turn_start_min) * max(0.05, c.turn_start_max))
        raw = self.rng.lognormvariate(math.log(mid), 0.35)
        base = max(c.turn_start_min, min(c.turn_start_max, raw))
        return max(0.05, base * self._effective_scale(ctx))

    def sample_end_turn_delay(self) -> float:
        """Brief confirmation pause before clicking End Turn (default 0.5-2.0s)."""
        c = self.config
        mid = math.sqrt(max(0.05, c.end_turn_min) * max(0.05, c.end_turn_max))
        raw = self.rng.lognormvariate(math.log(mid), 0.35)
        base = max(c.end_turn_min, min(c.end_turn_max, raw))
        scale = self.time_budget.delay_scale() if self.time_budget is not None else 1.0
        return max(0.04, base * scale)

    def sample_attack_interval(self, ctx: TurnContext | None = None) -> float:
        """Variable inter-attack interval so consecutive attacks do not have uniform gaps."""
        c = self.config
        budget_scale = self.time_budget.delay_scale() if self.time_budget is not None else 1.0
        allow_idle = self.time_budget.allow_idle() if self.time_budget is not None else True
        if allow_idle and self.rng.random() < 0.08:
            base = self.rng.uniform(0.85, min(max(0.90, c.attack_interval_max), 1.35))
        else:
            raw = self.rng.lognormvariate(
                c.attack_interval_lognorm_mu,
                max(0.05, c.attack_interval_lognorm_sigma),
            )
            base = max(c.attack_interval_min, min(c.attack_interval_max, raw))
        fatigue = self.session_rhythm.fatigue_speed_multiplier() if self.session_rhythm is not None else 1.0
        scaled = base * budget_scale * (1.0 + 0.35 * max(0.0, fatigue - 1.0))
        return max(0.08, min(c.attack_interval_max, scaled))
