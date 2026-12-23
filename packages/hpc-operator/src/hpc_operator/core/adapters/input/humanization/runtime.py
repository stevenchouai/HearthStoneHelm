"""Cohesive runtime coordinator owning humanization config, RNG, budget guard, and session state."""

from __future__ import annotations

import random
import time
from typing import Any, Callable

from .config import HumanizationConfig
from .idle import HandHoverTracker, IdleBehaviorManager, OpponentTurnIdleStateMachine
from .mouse import HumanizedMouse, MouseBackend
from .pacing import PacingController, TurnContext
from .session import SessionRhythmManager
from .time_budget import TurnTimeBudgetGuard
from .trajectory import Point2D


class HumanizationRuntime:
    """Single stateful owner for humanization components during a run."""

    def __init__(
        self,
        config: HumanizationConfig | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
        rope_detector: Callable[[], bool] | None = None,
    ) -> None:
        self.config: HumanizationConfig = config or HumanizationConfig()
        self._clock = clock
        self.rng = random.Random(self.config.seed)
        self._last_seed = self.config.seed
        self.time_budget = TurnTimeBudgetGuard(
            self.config.time_budget, clock=clock, rope_detector=rope_detector
        )
        self.session_rhythm = SessionRhythmManager(
            self.config.session, rng=self.rng, clock=clock
        )
        self.hand_hover_tracker = HandHoverTracker(self.config.idle, clock=clock)
        self._opponent_idle: OpponentTurnIdleStateMachine | None = None
        self.last_cursor_pos: Point2D | None = None

    def record_cursor_pos(self, pos: Point2D | None) -> None:
        if pos is None:
            return
        self.last_cursor_pos = (float(pos[0]), float(pos[1]))

    def get_last_cursor_pos(self) -> Point2D | None:
        return self.last_cursor_pos

    def configure(self, config: HumanizationConfig) -> None:
        """Apply updated config without resetting active turn/session counters."""
        self.config = config
        if config.seed is not None and config.seed != self._last_seed:
            self.rng.seed(config.seed)
            self._last_seed = config.seed
        self.time_budget.config = config.time_budget
        self.session_rhythm.config = config.session
        self.hand_hover_tracker.config = config.idle
        if self._opponent_idle is not None:
            self._opponent_idle.config = config.idle

    def create_mouse(
        self,
        backend: MouseBackend,
        *,
        sleep_fn: Callable[[float], None] = time.sleep,
        cancel_check: Callable[[], None] | None = None,
        coord_transform: Callable[[float, float], tuple[int, int]] | None = None,
        inverse_coord_transform: Callable[[float, float], Point2D] | None = None,
        point_guard: Callable[[int, int], bool] | None = None,
        move_guard: Callable[[], bool] | None = None,
        button_resolver: Callable[[Any], Any] | None = None,
        track_cursor: bool = True,
    ) -> HumanizedMouse:
        return HumanizedMouse(
            backend,
            self.config,
            rng=self.rng,
            time_budget=self.time_budget,
            session_rhythm=self.session_rhythm,
            sleep_fn=sleep_fn,
            cancel_check=cancel_check,
            coord_transform=coord_transform,
            inverse_coord_transform=inverse_coord_transform,
            point_guard=point_guard,
            move_guard=move_guard,
            initial_pos=(self.last_cursor_pos if track_cursor else None),
            on_pos_update=(self.record_cursor_pos if track_cursor else None),
            button_resolver=button_resolver,
        )

    def should_reset_to_corner(self) -> bool:
        """Whether cursor should snap/reset to top-left corner after actions/hovers."""
        return not self.config.enabled or bool(self.config.idle.reset_mouse_to_corner)

    def create_pacing(self) -> PacingController:
        return PacingController(
            self.config.pacing,
            rng=self.rng,
            time_budget=self.time_budget,
            session_rhythm=self.session_rhythm,
        )

    def create_idle_manager(
        self,
        mouse: HumanizedMouse,
        *,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> IdleBehaviorManager:
        return IdleBehaviorManager(
            mouse,
            self.config.idle,
            rng=self.rng,
            time_budget=self.time_budget,
            sleep_fn=sleep_fn,
            hand_hover_tracker=self.hand_hover_tracker,
        )

    def opponent_idle(
        self,
        mouse: HumanizedMouse,
        *,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> OpponentTurnIdleStateMachine:
        if self._opponent_idle is None:
            self._opponent_idle = OpponentTurnIdleStateMachine(
                mouse,
                self.config.idle,
                rng=self.rng,
                sleep_fn=sleep_fn,
                hand_hover_tracker=self.hand_hover_tracker,
                clock=self._clock,
            )
        else:
            self._opponent_idle.mouse = mouse
            self._opponent_idle.config = self.config.idle
            self._opponent_idle.sleep = sleep_fn
            self._opponent_idle.hand_hover_tracker = self.hand_hover_tracker
        return self._opponent_idle

    def on_turn_start(self, turn_number: int | None = None) -> None:
        self.time_budget.on_turn_start(turn_number)
        self.hand_hover_tracker.on_turn_start()
        if self._opponent_idle is not None:
            self._opponent_idle.exit_opponent_turn()

    def on_turn_end(self) -> None:
        self.time_budget.on_turn_end()
        self.hand_hover_tracker.on_turn_end()

    def notify_hand_cards_added(
        self,
        count: int = 1,
        new_indices: tuple[int, ...] | list[int] = (),
    ) -> None:
        self.hand_hover_tracker.notify_hand_cards_added(count, new_indices)

    def notify_opponent_minion_played(self, count: int = 1) -> None:
        self.hand_hover_tracker.notify_opponent_minion_played(count)

    def reset_match_state(self) -> None:
        self.hand_hover_tracker.reset()
        self.reset_opponent_idle()

    def reset_opponent_idle(self) -> None:
        if self._opponent_idle is not None:
            self._opponent_idle.exit_opponent_turn()

    def sample_turn_start_delay(self, ctx: TurnContext | None = None) -> float:
        return self.create_pacing().sample_turn_start_delay(ctx)

    def sample_action_delay(self, ctx: TurnContext | None = None) -> float:
        return self.create_pacing().sample_action_delay(ctx)

    def sample_end_turn_delay(self) -> float:
        return self.create_pacing().sample_end_turn_delay()

    def sample_attack_interval(self, ctx: TurnContext | None = None) -> float:
        return self.create_pacing().sample_attack_interval(ctx)

    def record_game_completed(self) -> float:
        """Record finished match and return scheduled break seconds (0.0 if none)."""
        self.session_rhythm.record_game_completed()
        return self.session_rhythm.check_scheduled_break()
