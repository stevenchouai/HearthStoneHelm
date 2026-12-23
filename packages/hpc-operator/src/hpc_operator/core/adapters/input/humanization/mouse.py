"""Humanized mouse controller wrapping a minimal MouseBackend protocol."""

from __future__ import annotations

import math
import random
import time
from typing import Any, Callable, Protocol, Sequence, Union

from .config import HumanizationConfig
from .session import SessionRhythmManager
from .targeting import Rect, sample_point_in_box
from .time_budget import TurnTimeBudgetGuard
from .trajectory import Point2D, TrajectoryResult, generate_trajectory

TargetLike = Union[Point2D, Rect]


class MouseBackend(Protocol):
    """Minimal mouse driver interface (compatible with pynput.mouse.Controller)."""

    @property
    def position(self) -> Any:
        ...

    @position.setter
    def position(self, value: tuple[int, int]) -> None:
        ...

    def press(self, button: Any) -> None:
        ...

    def release(self, button: Any) -> None:
        ...


class HumanizedMouse:
    """Executes Bezier cursor moves, Gaussian box clicks, dwell timing, and mixed drags."""

    def __init__(
        self,
        backend: MouseBackend,
        config: HumanizationConfig | None = None,
        *,
        rng: random.Random | None = None,
        time_budget: TurnTimeBudgetGuard | None = None,
        session_rhythm: SessionRhythmManager | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        cancel_check: Callable[[], None] | None = None,
        coord_transform: Callable[[float, float], tuple[int, int]] | None = None,
        inverse_coord_transform: Callable[[float, float], Point2D] | None = None,
        point_guard: Callable[[int, int], bool] | None = None,
        move_guard: Callable[[], bool] | None = None,
        initial_pos: Point2D | None = None,
        on_pos_update: Callable[[Point2D], None] | None = None,
        button_resolver: Callable[[Any], Any] | None = None,
    ) -> None:
        self.backend = backend
        self.config = config or HumanizationConfig(enabled=True)
        self.rng = rng or random.Random(self.config.seed)
        self.time_budget = time_budget
        self.session_rhythm = session_rhythm
        self.sleep = sleep_fn
        self.cancel_check = cancel_check
        self.coord_transform = coord_transform
        self.inverse_coord_transform = inverse_coord_transform
        self.point_guard = point_guard
        self.move_guard = move_guard
        self.on_pos_update = on_pos_update
        self.button_resolver = button_resolver
        self._current_pos: Point2D | None = initial_pos

    def _check_cancel(self) -> None:
        if self.cancel_check is not None:
            self.cancel_check()

    def _can_move(self) -> bool:
        if self.move_guard is None:
            return True
        try:
            return bool(self.move_guard())
        except Exception:
            return False

    def _can_target_point(self, sx: int, sy: int) -> bool:
        if self.point_guard is None:
            return True
        try:
            return bool(self.point_guard(int(sx), int(sy)))
        except Exception:
            return False

    def _resolve_button(self, button: Any) -> Any:
        if self.button_resolver is not None:
            return self.button_resolver(button)
        return button

    def _record_pos(self, pos: Point2D) -> None:
        self._current_pos = pos
        if self.on_pos_update is not None:
            try:
                self.on_pos_update(pos)
            except Exception:
                pass

    def _current_client_pos(self) -> Point2D:
        live_pos: Point2D | None = None
        try:
            pos = self.backend.position
            if (
                isinstance(pos, (tuple, list))
                and len(pos) >= 2
                and isinstance(pos[0], (int, float))
                and isinstance(pos[1], (int, float))
            ):
                if self.inverse_coord_transform is not None:
                    cx, cy = self.inverse_coord_transform(float(pos[0]), float(pos[1]))
                    live_pos = (float(cx), float(cy))
                else:
                    live_pos = (float(pos[0]), float(pos[1]))
        except Exception:
            live_pos = None

        if self._current_pos is not None:
            if live_pos is None:
                return self._current_pos
            if math.hypot(live_pos[0] - self._current_pos[0], live_pos[1] - self._current_pos[1]) <= 4.0:
                return self._current_pos
            return live_pos
        if live_pos is not None:
            return live_pos
        return (960.0, 540.0)

    def _resolve_target(self, target: TargetLike) -> Point2D:
        if isinstance(target, Rect):
            return sample_point_in_box(target, self.rng, self.config.click)
        return (float(target[0]), float(target[1]))

    def _to_backend_point(self, x: float, y: float) -> tuple[int, int]:
        if self.coord_transform is not None:
            return self.coord_transform(x, y)
        return (int(round(x)), int(round(y)))

    def _speed_multiplier(self) -> float:
        mult = 1.0
        if self.session_rhythm is not None:
            mult *= self.session_rhythm.fatigue_speed_multiplier()
        return mult

    def _is_fast(self, fast: bool) -> bool:
        if fast:
            return True
        if self.time_budget is not None and self.time_budget.use_fast_mouse():
            return True
        return False

    def move_to(
        self,
        target: TargetLike,
        *,
        fast: bool = False,
        profile: str | None = None,
        vary_profile: bool = False,
        instability: float = 0.0,
        allow_overshoot: bool = True,
    ) -> TrajectoryResult:
        """Smoothly move cursor to `target` (point or Rect) along a Bezier trajectory."""
        self._check_cancel()
        if not self._can_move():
            pos = self._current_client_pos()
            return TrajectoryResult(points=(), total_duration=0.0, overshot=False)
        start = self._current_client_pos()
        end = self._resolve_target(target)
        traj = generate_trajectory(
            start,
            end,
            self.config.trajectory,
            self.rng,
            fast=self._is_fast(fast),
            speed_multiplier=self._speed_multiplier(),
            profile=profile,
            vary_profile=vary_profile,
            instability=instability,
            allow_overshoot=allow_overshoot,
        )
        use_wall_pacing = (
            self.sleep is time.sleep
            or getattr(self.sleep, "__name__", "") == "_wait_delay"
        )
        t_cursor = time.monotonic() if use_wall_pacing else 0.0
        last_guard_at = t_cursor
        for idx, pt in enumerate(traj.points):
            self._check_cancel()
            if use_wall_pacing:
                now_pre = time.monotonic()
                if (now_pre - last_guard_at) >= 0.08:
                    last_guard_at = now_pre
                    if not self._can_move():
                        break
            else:
                if not self._can_move():
                    break
            if pt.dt > 0:
                if use_wall_pacing:
                    t_cursor += pt.dt
                    rem = t_cursor - time.monotonic()
                    if rem > 0.0005:
                        self.sleep(rem)
                else:
                    self.sleep(pt.dt)
                self._check_cancel()
                if not use_wall_pacing and not self._can_move():
                    break
            self.backend.position = self._to_backend_point(pt.x, pt.y)
            self._record_pos((pt.x, pt.y))
        return traj

    def sample_dwell_time(self) -> float:
        """Sample physical mouse button press duration (macOS Unity floor >= 68ms)."""
        import sys
        c = self.config.click
        mu = math.log(max(0.005, c.dwell_mean))
        val = self.rng.lognormvariate(mu, max(0.01, c.dwell_sigma))
        floor = max(c.dwell_min, 0.068) if sys.platform == "darwin" else c.dwell_min
        return max(floor, min(max(c.dwell_max, floor), val))

    def click(
        self,
        target: TargetLike,
        *,
        button: Any = "left",
        fast: bool = False,
    ) -> Point2D | None:
        """Move to target, settle briefly, press, hold for dwell time, and release."""
        end_pt = self._resolve_target(target)
        sx, sy = self._to_backend_point(end_pt[0], end_pt[1])
        if not self._can_target_point(sx, sy):
            return None
        traj = self.move_to(end_pt, fast=fast)
        if not traj.points or not self._can_target_point(sx, sy):
            return None
        c = self.config.click
        settle = self.rng.uniform(c.pre_click_settle_min, c.pre_click_settle_max)
        if self._is_fast(fast):
            settle *= 0.4
        if settle > 0:
            self.sleep(settle)
        self._check_cancel()
        if not self._can_target_point(sx, sy):
            return None
        btn = self._resolve_button(button)
        self.backend.press(btn)
        try:
            dwell = self.sample_dwell_time()
            if dwell > 0:
                self.sleep(dwell)
        finally:
            self.backend.release(btn)
        return end_pt

    def click_in_place(
        self,
        *,
        button: Any = "left",
        fast: bool = False,
    ) -> Point2D | None:
        """Click at the current cursor position without relocating first."""
        self._check_cancel()
        if not self._can_move():
            return None
        cur = self._current_client_pos()
        sx, sy = self._to_backend_point(cur[0], cur[1])
        if not self._can_target_point(sx, sy):
            return None
        c = self.config.click
        settle = self.rng.uniform(c.pre_click_settle_min, c.pre_click_settle_max) * 0.5
        if self._is_fast(fast):
            settle *= 0.4
        if settle > 0:
            self.sleep(settle)
        self._check_cancel()
        if not self._can_target_point(sx, sy):
            return None
        btn = self._resolve_button(button)
        self.backend.press(btn)
        try:
            dwell = self.sample_dwell_time()
            if dwell > 0:
                self.sleep(dwell)
        finally:
            self.backend.release(btn)
        return cur

    def _hesitation_sequence(
        self,
        hesitation_targets: Sequence[TargetLike] | None,
        *,
        fast: bool,
    ) -> list[Point2D]:
        if (
            fast
            or not hesitation_targets
            or self.config.click.target_hesitate_prob <= 0.0
            or (self.time_budget is not None and not self.time_budget.allow_idle())
            or self.rng.random() >= self.config.click.target_hesitate_prob
        ):
            return []
        pool = list(hesitation_targets)
        k = min(len(pool), 2 if (len(pool) >= 2 and self.rng.random() < 0.45) else 1)
        picked = self.rng.sample(pool, k=k)
        seq = [self._resolve_target(t) for t in picked]
        if len(seq) == 2 and self.rng.random() < 0.35:
            seq.append(seq[0])
        return seq

    def _run_hesitation_moves(self, seq: list[Point2D], *, fast: bool) -> bool:
        for dec_pt in seq:
            dec_sx, dec_sy = self._to_backend_point(dec_pt[0], dec_pt[1])
            if not self._can_target_point(dec_sx, dec_sy):
                continue
            traj = self.move_to(dec_pt, fast=fast, profile="unstable", instability=1.0)
            if not traj.points or not self._can_move():
                return False
            pause = self.rng.uniform(0.12, 0.34)
            if pause > 0:
                self.sleep(pause)
                self._check_cancel()
                if not self._can_move():
                    return False
        return True

    def drag(
        self,
        source: TargetLike,
        target: TargetLike,
        *,
        button: Any = "left",
        hold_range: tuple[float, float] | None = None,
        fast: bool = False,
        hesitation_targets: Sequence[TargetLike] | None = None,
        vary_profile: bool = True,
    ) -> tuple[Point2D, Point2D] | None:
        """Move to source, press, drag along Bezier curve to target, hover, and release."""
        src_pt = self._resolve_target(source)
        dst_pt = self._resolve_target(target)
        src_sx, src_sy = self._to_backend_point(src_pt[0], src_pt[1])
        dst_sx, dst_sy = self._to_backend_point(dst_pt[0], dst_pt[1])
        if not self._can_target_point(src_sx, src_sy) or not self._can_target_point(dst_sx, dst_sy):
            return None
        is_hand_src = src_pt[1] >= 920.0
        if is_hand_src:
            # Never sweep horizontally across the hand fan (which pops up 2.5x neighbor card
            # previews and hijacks clicks): lift above the fan first, then drop straight down
            # without overshoot onto the intended card.
            cur = self._current_client_pos()
            if cur[1] >= 890.0 and abs(cur[0] - src_pt[0]) > 42.0:
                entry_pt = (src_pt[0], 845.0)
                esx, esy = self._to_backend_point(entry_pt[0], entry_pt[1])
                if self._can_target_point(esx, esy):
                    self.move_to(entry_pt, fast=True, allow_overshoot=False)
            traj_src = self.move_to(src_pt, fast=fast, allow_overshoot=False)
        else:
            traj_src = self.move_to(src_pt, fast=fast)
        if not traj_src.points or not self._can_target_point(src_sx, src_sy):
            return None
        if is_hand_src:
            # Brief hover settle so Unity locks selection onto the target hand card before press.
            self.sleep(0.045)
        self._check_cancel()
        hesitate_seq = self._hesitation_sequence(hesitation_targets, fast=fast)
        btn = self._resolve_button(button)
        drag_completed = False
        self.backend.press(btn)
        try:
            pre_drag = self.rng.uniform(0.03, 0.07)
            self.sleep(pre_drag)
            if hesitate_seq:
                if not self._run_hesitation_moves(hesitate_seq, fast=fast):
                    return None
                traj_dst = self.move_to(
                    dst_pt, fast=fast, profile="unstable", instability=0.65
                )
            else:
                traj_dst = self.move_to(dst_pt, fast=fast, vary_profile=vary_profile)
            if traj_dst.points and self._can_move() and self._can_target_point(dst_sx, dst_sy):
                c = self.config.click
                lo, hi = hold_range if hold_range is not None else (c.drag_hover_min, c.drag_hover_max)
                hold = self.rng.uniform(lo, hi)
                if self._is_fast(fast) and hold_range is None:
                    hold *= 0.5
                if hold > 0:
                    self.sleep(hold)
                drag_completed = self._can_move() and self._can_target_point(dst_sx, dst_sy)
        finally:
            self.backend.release(btn)
        return (src_pt, dst_pt) if drag_completed else None

    def interact(
        self,
        source: TargetLike,
        target: TargetLike,
        *,
        button: Any = "left",
        allow_drag: bool = True,
        fast: bool = False,
        hesitation_targets: Sequence[TargetLike] | None = None,
    ) -> str | None:
        """Mix drag-and-drop and click-then-click according to `click.drag_ratio`.

        On macOS Unity, always prefer Bezier drag when `allow_drag` is True so enlarged
        hand-card previews never intercept board clicks.
        """
        import sys
        use_drag = allow_drag and (
            sys.platform == "darwin" or self.rng.random() < self.config.click.drag_ratio
        )
        if use_drag:
            return (
                "drag"
                if self.drag(
                    source,
                    target,
                    button=button,
                    fast=fast,
                    hesitation_targets=hesitation_targets,
                )
                is not None
                else None
            )
        if self.click(source, button=button, fast=fast) is None:
            return None
        gap = self.rng.uniform(0.06, 0.16)
        if self._is_fast(fast):
            gap *= 0.5
        self.sleep(gap)
        hesitate_seq = self._hesitation_sequence(hesitation_targets, fast=fast)
        if hesitate_seq:
            if not self._run_hesitation_moves(hesitate_seq, fast=fast):
                return None
        if self.click(target, button=button, fast=fast) is None:
            return None
        return "click_click"

    def spell_pullout_fakeout(
        self,
        source: TargetLike,
        preview_zone: TargetLike,
        *,
        button: Any = "left",
        fast: bool = False,
    ) -> int:
        """Drag a spell out of hand to preview, hover briefly, and pull back into hand.

        More pullouts shorten each individual hover so total wasted turn time stays bounded.
        """
        if (
            fast
            or self.config.click.spell_fakeout_prob <= 0.0
            or (self.time_budget is not None and not self.time_budget.allow_idle())
            or self.rng.random() >= self.config.click.spell_fakeout_prob
        ):
            return 0
        max_pulls = max(1, min(5, int(self.config.click.spell_fakeout_max_pulls or 3)))
        weights = (0.55, 0.30, 0.15, 0.05, 0.02)[:max_pulls]
        pulls = self.rng.choices(range(1, max_pulls + 1), weights=weights, k=1)[0]
        budget_scale = self.time_budget.delay_scale() if self.time_budget is not None else 1.0
        base_total = self.rng.uniform(1.3, 2.4) * budget_scale
        per_hover = max(
            0.24,
            min(2.0, (base_total / (pulls ** 1.15)) * self.rng.uniform(0.85, 1.15)),
        )
        btn = self._resolve_button(button)
        right_btn = self._resolve_button("right")
        completed = 0

        for idx in range(pulls):
            if self.time_budget is not None and not self.time_budget.allow_idle():
                break
            src_pt = self._resolve_target(source)
            src_pt = (src_pt[0], max(950.0, src_pt[1]))
            dst_pt = self._resolve_target(preview_zone)
            src_sx, src_sy = self._to_backend_point(src_pt[0], src_pt[1])
            dst_sx, dst_sy = self._to_backend_point(dst_pt[0], dst_pt[1])
            if not self._can_target_point(src_sx, src_sy) or not self._can_target_point(dst_sx, dst_sy):
                break
            traj_src = self.move_to(src_pt, fast=fast)
            if not traj_src.points or not self._can_target_point(src_sx, src_sy):
                break
            self._check_cancel()
            returned_safely = False
            self.backend.press(btn)
            try:
                self.sleep(self.rng.uniform(0.03, 0.06))
                traj_out = self.move_to(dst_pt, fast=fast, vary_profile=True)
                if traj_out.points and self._can_move():
                    half = per_hover * 0.5
                    self.sleep(half)
                    self._check_cancel()
                    if self._can_move():
                        nudge = (
                            dst_pt[0] + self.rng.uniform(-20.0, 20.0),
                            max(500.0, dst_pt[1] + self.rng.uniform(-14.0, 14.0)),
                        )
                        n_sx, n_sy = self._to_backend_point(nudge[0], nudge[1])
                        if self._can_target_point(n_sx, n_sy):
                            self.move_to(nudge, fast=True)
                    rem = max(0.0, per_hover - half)
                    if rem > 0 and self._can_move():
                        self.sleep(rem)
                return_pt = (
                    max(400.0, min(1520.0, src_pt[0] + self.rng.uniform(-10.0, 10.0))),
                    max(955.0, src_pt[1]),
                )
                traj_back = self.move_to(return_pt, fast=fast, vary_profile=True)
                cur = self._current_client_pos()
                if traj_back.points and cur[1] >= 920.0:
                    self.sleep(self.rng.uniform(0.04, 0.08))
                    returned_safely = True
                    completed += 1
            finally:
                cur_after = self._current_client_pos()
                if not returned_safely and cur_after[1] < 920.0:
                    try:
                        self.backend.press(right_btn)
                        self.backend.release(right_btn)
                    except Exception:
                        pass
                self.backend.release(btn)
            if idx + 1 < pulls and self._can_move():
                self.sleep(self.rng.uniform(0.12, 0.28) / pulls)
        return completed
