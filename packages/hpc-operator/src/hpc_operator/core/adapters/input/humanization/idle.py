"""In-turn micro-behaviors and interruptible 3-state opponent-turn idle machine."""

from __future__ import annotations

import random
import time
from enum import Enum
from typing import Callable

from .config import IdleConfig
from .mouse import HumanizedMouse
from .targeting import (
    BOARD_CORNER_BOXES,
    HISTORY_BAR_BOX,
    MY_DECK_BOX,
    MY_HERO_BOX,
    NEUTRAL_REST_BOXES,
    OPPO_DECK_BOX,
    OPPO_SECRET_BOX,
    Rect,
    hand_card_box,
    my_minion_box,
    oppo_minion_box,
    sample_point_in_box,
)
from .time_budget import TurnTimeBudgetGuard


class IdleState(str, Enum):
    """Three opponent-turn behavioral states."""

    BOARD_CLICK = "board_click"
    OBSERVE = "observe"
    AFK_EDGE = "afk_edge"


class HandHoverTracker:
    """Event-driven hand-hover gate with TTL, jittered cooldown, and per-turn caps."""

    def __init__(
        self,
        config: IdleConfig | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config = config or IdleConfig()
        self._clock = clock
        self._hand_event_at: float | None = None
        self._hand_focus_indices: tuple[int, ...] = ()
        self._oppo_minion_event_at: float | None = None
        self._last_hover_at: float | None = None
        self._next_allowed_at: float = 0.0
        self._my_turn_count: int = 0
        self._oppo_turn_count: int = 0

    def reset(self) -> None:
        self._hand_event_at = None
        self._hand_focus_indices = ()
        self._oppo_minion_event_at = None
        self._last_hover_at = None
        self._next_allowed_at = 0.0
        self._my_turn_count = 0
        self._oppo_turn_count = 0

    def on_turn_start(self) -> None:
        self._my_turn_count = 0

    def on_turn_end(self) -> None:
        self._oppo_turn_count = 0

    def notify_hand_cards_added(
        self,
        count: int = 1,
        new_indices: tuple[int, ...] | list[int] = (),
    ) -> None:
        if count <= 0 and not new_indices:
            return
        now = float(self._clock())
        self._hand_event_at = now
        cleaned = tuple(sorted({int(i) for i in new_indices if isinstance(i, int) and i >= 0}))
        if cleaned:
            self._hand_focus_indices = cleaned

    def notify_opponent_minion_played(self, count: int = 1) -> None:
        if count <= 0:
            return
        self._oppo_minion_event_at = float(self._clock())

    def _expire_stale(self, now: float) -> None:
        ttl = max(0.0, float(self.config.hand_hover_event_ttl))
        if self._hand_event_at is not None and (now - self._hand_event_at) > ttl:
            self._hand_event_at = None
            self._hand_focus_indices = ()
        if self._oppo_minion_event_at is not None and (now - self._oppo_minion_event_at) > ttl:
            self._oppo_minion_event_at = None

    def _under_cap(self, phase: str) -> bool:
        if phase == "opponent_turn":
            return self._oppo_turn_count < max(0, int(self.config.hand_hover_max_per_oppo_turn))
        return self._my_turn_count < max(0, int(self.config.hand_hover_max_per_my_turn))

    def decide_hand_hover(
        self,
        phase: str,
        rng: random.Random,
        *,
        now: float | None = None,
    ) -> tuple[bool, tuple[int, ...]]:
        """Decide whether to hover hand now; returns (should_hover, focus_indices)."""
        cur = float(self._clock()) if now is None else float(now)
        self._expire_stale(cur)
        if not self.config.hand_hover_enabled or not self._under_cap(phase):
            return (False, ())

        # 1. Pending newly acquired hand cards (respects shorter event cooldown)
        if self._hand_event_at is not None:
            min_cd = max(0.0, float(self.config.hand_hover_event_min_cooldown))
            if self._last_hover_at is None or (cur - self._last_hover_at) >= min_cd:
                focus = self._hand_focus_indices
                self._hand_event_at = None
                self._hand_focus_indices = ()
                prob = max(0.0, min(1.0, float(self.config.hand_hover_on_new_card_prob)))
                if rng.random() < prob:
                    return (True, focus)
                return (False, ())

        # 2. Pending opponent minion played (respects full jittered cooldown)
        if self._oppo_minion_event_at is not None:
            if self._last_hover_at is None or cur >= self._next_allowed_at:
                self._oppo_minion_event_at = None
                prob = max(0.0, min(1.0, float(self.config.hand_hover_on_oppo_minion_prob)))
                if rng.random() < prob:
                    return (True, ())
                return (False, ())

        # 3. Low-probability ambient fallback (respects full jittered cooldown)
        if self._last_hover_at is None or cur >= self._next_allowed_at:
            prob = max(0.0, min(1.0, float(self.config.hand_hover_ambient_prob)))
            if rng.random() < prob:
                return (True, ())
        return (False, ())

    def mark_hovered(
        self,
        phase: str,
        rng: random.Random,
        *,
        now: float | None = None,
    ) -> None:
        cur = float(self._clock()) if now is None else float(now)
        self._last_hover_at = cur
        lo = max(0.0, float(self.config.hand_hover_cooldown_min))
        hi = max(lo, float(self.config.hand_hover_cooldown_max))
        self._next_allowed_at = cur + rng.uniform(lo, hi)
        if phase == "opponent_turn":
            self._oppo_turn_count += 1
        else:
            self._my_turn_count += 1


def _pick_hand_sweep_indices(
    hand_size: int,
    min_cards: int,
    max_cards: int,
    rng: random.Random,
    focus_indices: tuple[int, ...] = (),
) -> list[int]:
    """Pick a contiguous sequence of adjacent hand indices (L->R or R->L) for sweeping."""
    count = max(1, min(10, int(hand_size)))
    if count == 1:
        return [0]
    valid_focus = [idx for idx in focus_indices if 0 <= idx < count]
    min_floor = 1 if valid_focus else 2
    lo = min(count, max(min_floor, int(min_cards)))
    hi = min(count, max(lo, int(max_cards)))
    k = rng.randint(lo, hi)
    if valid_focus:
        anchor = rng.choice(valid_focus)
        start_lo = max(0, anchor - k + 1)
        start_hi = min(count - k, anchor)
        start = rng.randint(start_lo, max(start_lo, start_hi))
    else:
        start = rng.randint(0, count - k)
    seq = list(range(start, start + k))
    if rng.random() < 0.5:
        seq.reverse()
    if k >= 3 and rng.random() < 0.25:
        seq.append(seq[-2])
    return seq


def _sweep_hand_cards(
    mouse: HumanizedMouse,
    config: IdleConfig,
    rng: random.Random,
    sleep_fn: Callable[[float], bool],
    *,
    hand_size: int,
    min_cards: int,
    max_cards: int,
    focus_indices: tuple[int, ...] = (),
    interrupt_check: Callable[[], bool] | None = None,
    deadline: float | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> bool:
    """Smoothly sweep across adjacent hand cards; returns True if interrupted."""
    count = max(1, min(10, int(hand_size)))
    seq = _pick_hand_sweep_indices(count, min_cards, max_cards, rng, focus_indices=focus_indices)
    total_steps = len(seq)
    for pos_i, idx in enumerate(seq):
        if interrupt_check is not None and interrupt_check():
            return True
        is_last = pos_i == total_steps - 1
        fast_glide = False
        if deadline is not None:
            rem = deadline - float(clock())
            if rem <= 0.08:
                break
            fast_glide = (not is_last) and rem < 0.85
        mouse.move_to(hand_card_box(idx, count), fast=fast_glide)
        if deadline is not None:
            rem = deadline - float(clock())
            if rem <= 0.0:
                break
            if is_last:
                lo = max(0.16, config.hand_sweep_hover_min * 0.7)
                hi = max(lo, min(0.50, config.hand_sweep_hover_max))
                hover = min(rem, rng.uniform(lo, hi))
            else:
                hover = min(rem, rng.uniform(0.09, 0.22))
        else:
            if is_last or rng.random() < 0.30:
                hover = rng.uniform(0.40, 0.85)
            else:
                hover = rng.uniform(0.14, 0.32)
        if sleep_fn(hover):
            return True
    return bool(interrupt_check is not None and interrupt_check())


class IdleBehaviorManager:
    """Low-frequency, non-intrusive micro-behaviors during the player's own turn."""

    def __init__(
        self,
        mouse: HumanizedMouse,
        config: IdleConfig | None = None,
        *,
        rng: random.Random | None = None,
        time_budget: TurnTimeBudgetGuard | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        hand_hover_tracker: HandHoverTracker | None = None,
    ) -> None:
        self.mouse = mouse
        self.config = config or IdleConfig()
        self.rng = rng or random.Random()
        self.time_budget = time_budget
        self.sleep = sleep_fn
        self.hand_hover_tracker = hand_hover_tracker or HandHoverTracker(self.config)

    def _interruptible_sleep(
        self,
        duration: float,
        interrupt_check: Callable[[], bool] | None,
        tick: Callable[[], None] | None,
    ) -> bool:
        remaining = max(0.0, float(duration))
        while remaining > 0.0:
            if interrupt_check is not None and interrupt_check():
                return True
            chunk = min(remaining, 0.25)
            self.sleep(chunk)
            remaining -= chunk
            if tick is not None:
                try:
                    tick()
                except Exception:
                    pass
        return bool(interrupt_check is not None and interrupt_check())

    def perform_thinking_window(
        self,
        total_duration: float,
        *,
        hand_size: int = 5,
        oppo_board_count: int = 0,
        my_board_count: int = 0,
        allow_hand_hover: bool = True,
        interrupt_check: Callable[[], bool] | None = None,
        tick: Callable[[], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> float:
        """Browse hand cards / inspect board within a single `total_duration` budget."""
        total = max(0.0, float(total_duration))
        if total <= 0.0:
            return 0.0
        started = float(clock())
        deadline = started + total

        can_browse = (
            (allow_hand_hover and self.config.hand_hover_enabled)
            or self.config.minion_hover_enabled
        ) and (self.time_budget is None or self.time_budget.allow_idle())
        if can_browse and self.config.hand_hover_mode == "legacy":
            if self.rng.random() < self.config.my_turn_micro_prob:
                choices: list[tuple[str, float]] = []
                if allow_hand_hover and self.config.hand_hover_enabled and hand_size >= 1:
                    choices.append(("hand_sweep", 0.72))
                rem_now = deadline - float(clock())
                if self.config.minion_hover_enabled and oppo_board_count > 0 and rem_now >= 0.70:
                    choices.append(("inspect_minion", 0.20))
                choices.append(("inspect_zone", 0.08))
                picked = self.rng.choices(
                    [c[0] for c in choices],
                    weights=[c[1] for c in choices],
                    k=1,
                )[0]
                if self._run_thinking_pick(
                    picked,
                    hand_size=hand_size,
                    oppo_board_count=oppo_board_count,
                    deadline=deadline,
                    interrupt_check=interrupt_check,
                    tick=tick,
                    clock=clock,
                ):
                    return max(0.0, float(clock()) - started)
        elif can_browse:
            picked: str | None = None
            focus_indices: tuple[int, ...] = ()
            if allow_hand_hover and self.config.hand_hover_enabled and hand_size >= 1:
                should_hover, focus_indices = self.hand_hover_tracker.decide_hand_hover(
                    "my_turn", self.rng, now=float(clock()),
                )
                if should_hover:
                    picked = "hand_sweep"
            if picked is None and self.rng.random() < self.config.my_turn_micro_prob:
                rem_now = deadline - float(clock())
                roll = self.rng.random()
                if self.config.minion_hover_enabled and oppo_board_count > 0 and rem_now >= 0.70 and roll < 0.18:
                    picked = "inspect_minion"
                elif roll < 0.25:
                    picked = "inspect_zone"
            if picked is not None:
                if picked == "hand_sweep":
                    self.hand_hover_tracker.mark_hovered("my_turn", self.rng, now=float(clock()))
                if self._run_thinking_pick(
                    picked,
                    hand_size=hand_size,
                    oppo_board_count=oppo_board_count,
                    deadline=deadline,
                    interrupt_check=interrupt_check,
                    tick=tick,
                    clock=clock,
                    min_cards=(1 if focus_indices else 2),
                    max_cards=3,
                    focus_indices=focus_indices,
                ):
                    return max(0.0, float(clock()) - started)

        while True:
            if interrupt_check is not None and interrupt_check():
                break
            rem = deadline - float(clock())
            if rem <= 0.0:
                break
            self.sleep(min(rem, 0.25))
            if tick is not None:
                try:
                    tick()
                except Exception:
                    pass
        return max(0.0, float(clock()) - started)

    def _run_thinking_pick(
        self,
        picked: str,
        *,
        hand_size: int,
        oppo_board_count: int,
        deadline: float,
        interrupt_check: Callable[[], bool] | None,
        tick: Callable[[], None] | None,
        clock: Callable[[], float],
        min_cards: int = 2,
        max_cards: int = 4,
        focus_indices: tuple[int, ...] = (),
    ) -> bool:
        if picked == "hand_sweep":
            return _sweep_hand_cards(
                self.mouse,
                self.config,
                self.rng,
                lambda dur: self._interruptible_sleep(dur, interrupt_check, tick),
                hand_size=hand_size,
                min_cards=min_cards,
                max_cards=max_cards,
                focus_indices=focus_indices,
                interrupt_check=interrupt_check,
                deadline=deadline,
                clock=clock,
            )
        if picked == "inspect_minion":
            rem = deadline - float(clock())
            if rem > 0.20 and not (interrupt_check is not None and interrupt_check()):
                idx = self.rng.randrange(oppo_board_count)
                self.mouse.move_to(oppo_minion_box(idx, oppo_board_count))
                rem = deadline - float(clock())
                if rem > 0.0:
                    lo = min(0.95, max(0.45, self.config.minion_hover_min))
                    hi = max(lo, min(1.05, max(0.60, self.config.minion_hover_max)))
                    hover = min(rem, self.rng.uniform(lo, hi))
                    interrupted = self._interruptible_sleep(hover, interrupt_check, tick)
                    if not interrupted:
                        self._rest_in_neutral(interrupt_check)
                    return interrupted
            return False
        rem = deadline - float(clock())
        if rem > 0.15 and not (interrupt_check is not None and interrupt_check()):
            zone = self.rng.choice(
                (OPPO_SECRET_BOX, HISTORY_BAR_BOX, MY_DECK_BOX, OPPO_DECK_BOX)
            )
            self.mouse.move_to(zone)
            rem = deadline - float(clock())
            if rem > 0.0:
                hover = min(
                    rem,
                    self.rng.uniform(
                        self.config.inspect_hover_min,
                        self.config.inspect_hover_max,
                    ),
                )
                interrupted = self._interruptible_sleep(hover, interrupt_check, tick)
                if not interrupted:
                    self._rest_in_neutral(interrupt_check)
                return interrupted
        return False

    def _rest_in_neutral(self, interrupt_check: Callable[[], bool] | None = None) -> None:
        """Move off tooltip-heavy regions (quests/minions/decks) into an unobstructed margin."""
        if interrupt_check is not None and interrupt_check():
            return
        self.mouse.move_to(self.rng.choice(NEUTRAL_REST_BOXES))

    def natural_rest(self) -> None:
        """Gently drift to a nearby unobstructed board margin when not resetting to corner."""
        if self.config.reset_mouse_to_corner:
            return
        if self.time_budget is not None and not self.time_budget.allow_idle():
            return
        if self.rng.random() < 0.65:
            self.mouse.move_to(self.rng.choice(NEUTRAL_REST_BOXES))


class OpponentTurnIdleStateMachine:
    """Interruptible 3-state idle behavior machine during opponent's turn."""

    def __init__(
        self,
        mouse: HumanizedMouse,
        config: IdleConfig | None = None,
        *,
        rng: random.Random | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        hand_hover_tracker: HandHoverTracker | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.mouse = mouse
        self.config = config or IdleConfig()
        self.rng = rng or random.Random()
        self.sleep = sleep_fn
        self._clock = clock
        self.hand_hover_tracker = hand_hover_tracker or HandHoverTracker(self.config, clock=clock)
        self.state: IdleState | None = None

    def enter_opponent_turn(self) -> IdleState:
        w_click, w_obs, w_rest = self.config.opponent_state_weights
        if not self.config.board_click_enabled:
            w_click = 0.0
        if w_click + w_obs + w_rest <= 0.0:
            w_obs = 1.0
        states = (IdleState.BOARD_CLICK, IdleState.OBSERVE, IdleState.AFK_EDGE)
        self.state = self.rng.choices(states, weights=(w_click, w_obs, w_rest), k=1)[0]
        return self.state

    def exit_opponent_turn(self) -> None:
        self.state = None

    def _sleep_interruptible(
        self,
        duration: float,
        interrupt_check: Callable[[], bool] | None,
    ) -> bool:
        remaining = max(0.0, float(duration))
        while remaining > 0.0:
            if interrupt_check is not None and interrupt_check():
                return True
            chunk = min(remaining, 0.2)
            self.sleep(chunk)
            remaining -= chunk
        return bool(interrupt_check is not None and interrupt_check())

    def step(
        self,
        *,
        interrupt_check: Callable[[], bool] | None = None,
        oppo_board_count: int = 0,
        my_board_count: int = 0,
        hand_size: int = 5,
        on_action: Callable[[str], None] | None = None,
    ) -> IdleState | None:
        """Run one interruptible chunk of the active opponent-turn state."""
        if not self.config.opponent_turn_enabled:
            return None
        if interrupt_check is not None and interrupt_check():
            return None
        if self.state is None:
            self.enter_opponent_turn()
        elif self.rng.random() < self.config.state_switch_prob:
            self.enter_opponent_turn()

        def _notify(kind: str) -> None:
            if on_action is not None:
                try:
                    on_action(kind)
                except Exception:
                    pass

        current = self.state
        if current == IdleState.BOARD_CLICK:
            if not self.config.board_click_enabled:
                return current
            if len(BOARD_CORNER_BOXES) >= 6:
                corner_weights = [0.20, 0.20, 0.20, 0.20, 0.10, 0.10]
                corner = self.rng.choices(BOARD_CORNER_BOXES, weights=corner_weights, k=1)[0]
            else:
                corner = self.rng.choice(BOARD_CORNER_BOXES)
            ax, ay = sample_point_in_box(corner, self.rng, self.mouse.config.click)
            cluster = Rect(
                max(corner.left, ax - 10.0),
                max(corner.top, ay - 10.0),
                min(corner.right, ax + 10.0),
                min(corner.bottom, ay + 10.0),
            )
            clicks = self.rng.randint(self.config.board_click_min, self.config.board_click_max)
            any_clicked = False
            for idx in range(clicks):
                if interrupt_check is not None and interrupt_check():
                    return current
                clicked = self.mouse.click(cluster, button="left")
                if clicked is None:
                    return current
                any_clicked = True
                if idx + 1 < clicks:
                    gap = self.rng.uniform(
                        self.config.board_click_gap_min,
                        self.config.board_click_gap_max,
                    )
                    if self._sleep_interruptible(gap, interrupt_check):
                        return current
            if any_clicked:
                _notify("board_click")
                cooldown = self.rng.uniform(0.6, 1.5)
                self._sleep_interruptible(cooldown, interrupt_check)
            return current

        if current == IdleState.OBSERVE:
            m_hi = max(self.config.minion_hover_min, self.config.minion_hover_max)
            m_lo = min(m_hi, max(self.config.minion_hover_min, 0.55))

            if self.config.hand_hover_mode == "legacy":
                choices: list[tuple[str, float]] = []
                if self.config.minion_hover_enabled and (oppo_board_count > 0 or my_board_count > 0):
                    choices.append(("minion", 0.42))
                if self.config.hand_hover_enabled and hand_size >= 1:
                    choices.append(("hand_sweep", 0.45))
                choices.append(("zone", 0.13))
                picked = self.rng.choices(
                    [c[0] for c in choices],
                    weights=[c[1] for c in choices],
                    k=1,
                )[0]
                focus_indices: tuple[int, ...] = ()
            else:
                focus_indices = ()
                if self.config.hand_hover_enabled and hand_size >= 1:
                    now = float(self._clock())
                    should_hover, focus_indices = self.hand_hover_tracker.decide_hand_hover(
                        "opponent_turn", self.rng, now=now,
                    )
                    if should_hover:
                        self.hand_hover_tracker.mark_hovered("opponent_turn", self.rng, now=now)
                        _sweep_hand_cards(
                            self.mouse,
                            self.config,
                            self.rng,
                            lambda dur: self._sleep_interruptible(dur, interrupt_check),
                            hand_size=hand_size,
                            min_cards=(1 if focus_indices else 2),
                            max_cards=3,
                            focus_indices=focus_indices,
                            interrupt_check=interrupt_check,
                        )
                        _notify("observe_hand_sweep")
                        return current
                choices = []
                if self.config.minion_hover_enabled and (oppo_board_count > 0 or my_board_count > 0):
                    choices.append(("minion", 0.35))
                choices.append(("zone", 0.12))
                choices.append(("quiet_wait", 0.53))
                picked = self.rng.choices(
                    [c[0] for c in choices],
                    weights=[c[1] for c in choices],
                    k=1,
                )[0]

            if picked == "quiet_wait":
                if self.rng.random() < 0.60:
                    self._drift_to_neutral(interrupt_check)
                self._sleep_interruptible(self.rng.uniform(1.0, 2.4), interrupt_check)
                return current

            if picked == "minion":
                targets: list[Rect] = []
                if oppo_board_count > 0:
                    want = 2 if (oppo_board_count >= 2 and self.rng.random() < 0.40) else 1
                    for idx in self.rng.sample(range(oppo_board_count), k=want):
                        targets.append(oppo_minion_box(idx, oppo_board_count))
                if my_board_count > 0 and (oppo_board_count == 0 or (len(targets) < 2 and self.rng.random() < 0.30)):
                    idx = self.rng.randrange(my_board_count)
                    targets.append(my_minion_box(idx, my_board_count))
                for box in targets:
                    if interrupt_check is not None and interrupt_check():
                        return current
                    self.mouse.move_to(box)
                    dur = self.rng.uniform(m_lo, m_hi)
                    if self._sleep_interruptible(dur, interrupt_check):
                        _notify("observe_minion")
                        return current
                if targets:
                    self._drift_to_neutral(interrupt_check)
                    _notify("observe_minion")
                return current

            if picked == "hand_sweep":
                _sweep_hand_cards(
                    self.mouse,
                    self.config,
                    self.rng,
                    lambda dur: self._sleep_interruptible(dur, interrupt_check),
                    hand_size=hand_size,
                    min_cards=(3 if self.config.hand_hover_mode == "legacy" else 2),
                    max_cards=(6 if self.config.hand_hover_mode == "legacy" else 3),
                    focus_indices=focus_indices,
                    interrupt_check=interrupt_check,
                )
                _notify("observe_hand_sweep")
                return current

            zone = self.rng.choice(
                (HISTORY_BAR_BOX, OPPO_SECRET_BOX, OPPO_DECK_BOX, MY_DECK_BOX, MY_HERO_BOX)
            )
            self.mouse.move_to(zone)
            _notify("observe_zone")
            if not self._sleep_interruptible(self.rng.uniform(0.45, 1.10), interrupt_check):
                self._drift_to_neutral(interrupt_check)
            return current

        # State C: Drift to an unobstructed board margin so tooltips never stay open over End Turn.
        if self.rng.random() < 0.60:
            self._drift_to_neutral(interrupt_check)
        rest = self.rng.uniform(self.config.afk_step_min, self.config.afk_step_max)
        self._sleep_interruptible(rest, interrupt_check)
        return current

    def _drift_to_neutral(self, interrupt_check: Callable[[], bool] | None = None) -> None:
        if interrupt_check is not None and interrupt_check():
            return
        self.mouse.move_to(self.rng.choice(NEUTRAL_REST_BOXES))
