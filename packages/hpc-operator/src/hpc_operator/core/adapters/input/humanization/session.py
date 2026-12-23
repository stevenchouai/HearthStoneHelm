"""Macro-session rhythm manager: fatigue drift & inter-game scheduled breaks."""

from __future__ import annotations

import random
import time
from typing import Callable

from .config import SessionConfig


class SessionRhythmManager:
    """Tracks multi-game session duration for gentle fatigue drift and scheduled breaks."""

    def __init__(
        self,
        config: SessionConfig | None = None,
        *,
        rng: random.Random | None = None,
        clock: Callable[[], float] = time.monotonic,
        wall_hour_fn: Callable[[], int] | None = None,
    ) -> None:
        self.config = config or SessionConfig()
        self._rng = rng or random.Random()
        self._clock = clock
        self._wall_hour_fn = wall_hour_fn or (lambda: time.localtime().tm_hour)
        now = float(self._clock())
        self._session_started_at: float = now
        self._last_break_at: float = now
        self._games_since_break: int = 0
        self._total_games: int = 0

    def record_game_completed(self) -> None:
        self._games_since_break += 1
        self._total_games += 1

    def fatigue_speed_multiplier(self) -> float:
        """Return >=1.0 multiplier reflecting gradual fatigue over session uptime."""
        if not self.config.fatigue_enabled:
            return 1.0
        elapsed_hours = max(0.0, (float(self._clock()) - self._session_started_at) / 3600.0)
        mult = 1.0 + elapsed_hours * float(self.config.fatigue_rate_per_hour)
        return min(float(self.config.fatigue_max_multiplier), max(1.0, mult))

    def check_scheduled_break(self) -> float:
        """Return recommended break duration in seconds (0.0 if no break is due)."""
        if not self.config.auto_break_enabled:
            return 0.0
        now = float(self._clock())
        minutes_since_break = max(0.0, (now - self._last_break_at) / 60.0)
        due_by_games = self._games_since_break >= self.config.break_after_games
        due_by_time = minutes_since_break >= self.config.break_after_minutes
        due_by_hour = False
        if self.config.quiet_hours:
            try:
                due_by_hour = int(self._wall_hour_fn()) in self.config.quiet_hours
            except Exception:
                due_by_hour = False
        if not (due_by_games or due_by_time or due_by_hour):
            return 0.0
        return self._rng.uniform(
            float(self.config.break_duration_min),
            float(self.config.break_duration_max),
        )

    def mark_break_taken(self) -> None:
        self._last_break_at = float(self._clock())
        self._games_since_break = 0
