"""Turn time budget & rope protection guard."""

from __future__ import annotations

import time
from enum import Enum
from typing import Callable

from .config import TimeBudgetConfig


class BudgetLevel(str, Enum):
    """Urgency level of the current player turn."""

    NORMAL = "normal"
    TIGHT = "tight"
    ROPE_URGENT = "rope_urgent"


class TurnTimeBudgetGuard:
    """Tracks elapsed turn time and compresses humanization delays near rope."""

    def __init__(
        self,
        config: TimeBudgetConfig | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
        rope_detector: Callable[[], bool] | None = None,
    ) -> None:
        self.config = config or TimeBudgetConfig()
        self._clock = clock
        self._rope_detector = rope_detector
        self._turn_started_at: float | None = None
        self._active_turn: int | None = None

    def on_turn_start(self, turn_number: int | None = None) -> None:
        """Mark the start of a player turn (idempotent within the same turn number)."""
        if turn_number is not None and self._active_turn == turn_number and self._turn_started_at is not None:
            return
        self._active_turn = turn_number
        self._turn_started_at = float(self._clock())

    def on_turn_end(self) -> None:
        """Reset turn timer when leaving player turn."""
        self._turn_started_at = None
        self._active_turn = None

    def elapsed_seconds(self) -> float:
        if self._turn_started_at is None:
            return 0.0
        return max(0.0, float(self._clock()) - self._turn_started_at)

    def remaining_seconds(self) -> float:
        return max(0.0, float(self.config.turn_budget_seconds) - self.elapsed_seconds())

    def level(self) -> BudgetLevel:
        if self._rope_detector is not None:
            try:
                if self._rope_detector():
                    return BudgetLevel.ROPE_URGENT
            except Exception:
                pass
        if self._turn_started_at is None:
            return BudgetLevel.NORMAL
        rem = self.remaining_seconds()
        if rem <= self.config.rope_remaining_seconds:
            return BudgetLevel.ROPE_URGENT
        if rem <= self.config.tight_remaining_seconds:
            return BudgetLevel.TIGHT
        return BudgetLevel.NORMAL

    def allow_idle(self) -> bool:
        return self.level() == BudgetLevel.NORMAL

    def delay_scale(self) -> float:
        lvl = self.level()
        if lvl == BudgetLevel.ROPE_URGENT:
            return float(self.config.rope_delay_scale)
        if lvl == BudgetLevel.TIGHT:
            return float(self.config.tight_delay_scale)
        return 1.0

    def use_fast_mouse(self) -> bool:
        return self.level() != BudgetLevel.NORMAL
