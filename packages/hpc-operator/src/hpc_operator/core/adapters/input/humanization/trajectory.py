"""Bezier trajectory generation with arc-length easing, mid-jitter, overshoot, and non-uniform dt."""

from __future__ import annotations

import bisect
import math
import random
from dataclasses import dataclass

from .config import TrajectoryConfig

Point2D = tuple[float, float]


@dataclass(frozen=True)
class TrajectoryPoint:
    """Single sampled cursor waypoint with its preceding time delta."""

    x: float
    y: float
    dt: float


@dataclass(frozen=True)
class TrajectoryResult:
    """Generated cursor path and metadata."""

    points: tuple[TrajectoryPoint, ...]
    total_duration: float
    overshot: bool
    overshoot_point: Point2D | None = None


def _cubic_bezier(p0: Point2D, p1: Point2D, p2: Point2D, p3: Point2D, t: float) -> Point2D:
    u = 1.0 - t
    u2 = u * u
    t2 = t * t
    b0 = u2 * u
    b1 = 3.0 * u2 * t
    b2 = 3.0 * u * t2
    b3 = t2 * t
    return (
        b0 * p0[0] + b1 * p1[0] + b2 * p2[0] + b3 * p3[0],
        b0 * p0[1] + b1 * p1[1] + b2 * p2[1] + b3 * p3[1],
    )


def _smootherstep(u: float) -> float:
    u = max(0.0, min(1.0, u))
    return u * u * u * (u * (u * 6.0 - 15.0) + 10.0)


_VARY_PROFILES = ("asymmetric_beta", "fast_start", "slow_start", "mid_dip", "smootherstep")
_VARY_WEIGHTS = (0.32, 0.24, 0.20, 0.14, 0.10)


def _eval_velocity_profile(u: float, profile: str, p1: float, p2: float) -> float:
    u = max(0.0, min(1.0, u))
    if u <= 0.0:
        return 0.0
    if u >= 1.0:
        return 1.0
    if profile == "asymmetric_beta":
        a = u ** p1
        b = (1.0 - u) ** p2
        denom = a + b
        return (a / denom) if denom > 1e-12 else u
    if profile == "fast_start":
        return 0.65 * (1.0 - (1.0 - u) ** p1) + 0.35 * _smootherstep(u)
    if profile == "slow_start":
        return 0.65 * (u ** p1) + 0.35 * _smootherstep(u)
    if profile == "mid_dip":
        # Monotonic smooth curve with a brief mid-flight deceleration plateau.
        base = _smootherstep(u)
        dip = 0.045 * math.sin(2.0 * math.pi * u)
        return max(0.0, min(1.0, base - dip))
    if profile == "unstable":
        a = u ** p1
        b = (1.0 - u) ** p2
        denom = a + b
        base = (a / denom) if denom > 1e-12 else _smootherstep(u)
        return max(0.0, min(1.0, base + 0.03 * math.sin(3.0 * math.pi * u) * (1.0 - u)))
    return _smootherstep(u)


def _arc_length_table(
    p0: Point2D, p1: Point2D, p2: Point2D, p3: Point2D, samples: int = 128
) -> tuple[list[float], list[float]]:
    ts = [i / samples for i in range(samples + 1)]
    cum = [0.0]
    prev = p0
    total = 0.0
    for t in ts[1:]:
        cur = _cubic_bezier(p0, p1, p2, p3, t)
        total += math.hypot(cur[0] - prev[0], cur[1] - prev[1])
        cum.append(total)
        prev = cur
    if total <= 1e-9:
        return ts, ts
    return ts, [c / total for c in cum]


def _t_for_arc(s: float, ts: list[float], arcs: list[float]) -> float:
    if s <= 0.0:
        return 0.0
    if s >= 1.0:
        return 1.0
    idx = bisect.bisect_right(arcs, s)
    if idx <= 0:
        return 0.0
    if idx >= len(arcs):
        return 1.0
    a0, a1 = arcs[idx - 1], arcs[idx]
    t0, t1 = ts[idx - 1], ts[idx]
    if a1 - a0 <= 1e-12:
        return t0
    frac = (s - a0) / (a1 - a0)
    return t0 + frac * (t1 - t0)


def _fitts_duration(distance: float, cfg: TrajectoryConfig, rng: random.Random) -> float:
    if distance <= 1.0:
        return 0.0
    raw = cfg.fitts_a + cfg.fitts_b * math.log2(1.0 + distance / max(1.0, cfg.fitts_width_ref))
    clamped = max(cfg.min_duration, min(cfg.max_duration, raw))
    jitter = rng.uniform(cfg.duration_jitter_min, cfg.duration_jitter_max)
    return max(0.03, clamped * jitter)


def _build_segment(
    start: Point2D,
    end: Point2D,
    duration: float,
    cfg: TrajectoryConfig,
    rng: random.Random,
    *,
    jitter_scale: float = 1.0,
    profile: str = "smootherstep",
    instability: float = 0.0,
) -> list[TrajectoryPoint]:
    dx = end[0] - start[0]
    dy = end[1] - start[1]
    dist = math.hypot(dx, dy)
    if dist < 1.0 or duration <= 0.0:
        return [TrajectoryPoint(end[0], end[1], max(0.0, duration))]

    instab = max(0.0, float(instability or 0.0))
    # Unit normal perpendicular to start -> end
    nx, ny = -dy / dist, dx / dist
    sign = 1.0 if rng.random() < 0.5 else -1.0
    offset_scale = 1.0 + 1.1 * instab
    off1 = sign * dist * rng.uniform(cfg.curve_offset_min, cfg.curve_offset_max) * offset_scale
    # Usually same-side arc, higher S-curve chance when hesitating/unstable
    s_curve_prob = 0.55 if instab > 0.0 else 0.25
    sign2 = -sign if rng.random() < s_curve_prob else sign
    off2_mag = rng.uniform(cfg.curve_offset_min * 0.5, cfg.curve_offset_max * 0.9) * offset_scale
    off2 = sign2 * dist * off2_mag

    t1 = rng.uniform(0.20, 0.42)
    t2 = rng.uniform(0.58, 0.85)
    p1 = (start[0] + dx * t1 + nx * off1, start[1] + dy * t1 + ny * off1)
    p2 = (start[0] + dx * t2 + nx * off2, start[1] + dy * t2 + ny * off2)

    ts, arcs = _arc_length_table(start, p1, p2, end)
    steps = max(4, min(140, int(round(duration / max(0.004, cfg.base_step_interval)))))

    # Sample non-uniform step intervals normalized to `duration`
    dt_sigma = cfg.step_interval_jitter_sigma * (1.0 + 0.9 * instab)
    raw_dts = [
        max(0.45, min(1.80, rng.gauss(1.0, dt_sigma)))
        for _ in range(steps)
    ]
    dt_sum = sum(raw_dts)
    dts = [duration * (d / dt_sum) for d in raw_dts]

    if profile == "fast_start":
        prof_p1, prof_p2 = rng.uniform(2.2, 3.3), 1.0
    elif profile == "slow_start":
        prof_p1, prof_p2 = rng.uniform(1.8, 2.7), 1.0
    elif profile in ("asymmetric_beta", "unstable"):
        prof_p1 = rng.uniform(1.5, 2.8)
        prof_p2 = rng.uniform(1.5, 2.8)
    else:
        prof_p1, prof_p2 = 2.0, 2.0

    wobble_freq = rng.uniform(1.2, 2.6) if instab > 0.0 else 0.0
    wobble_phase = rng.uniform(0.0, 2.0 * math.pi) if instab > 0.0 else 0.0
    wobble_amp = rng.uniform(6.0, 16.0) * instab if instab > 0.0 else 0.0

    points: list[TrajectoryPoint] = []
    elapsed = 0.0
    u_lo = cfg.jitter_start_u
    u_hi = cfg.jitter_end_u
    u_span = max(1e-6, u_hi - u_lo)
    sigma = cfg.jitter_sigma_px * jitter_scale * (1.0 + 2.2 * instab)

    for idx in range(steps):
        elapsed += dts[idx]
        u = min(1.0, elapsed / duration) if idx < steps - 1 else 1.0
        s = _eval_velocity_profile(u, profile, prof_p1, prof_p2)
        t = _t_for_arc(s, ts, arcs)
        x, y = _cubic_bezier(start, p1, p2, end, t)

        if idx < steps - 1 and wobble_amp > 0.0:
            wobble = math.sin(2.0 * math.pi * wobble_freq * u + wobble_phase) * wobble_amp * math.sin(math.pi * u)
            x += nx * wobble
            y += ny * wobble

        if idx < steps - 1 and u_lo < u < u_hi and sigma > 0.0:
            win = math.sin(math.pi * (u - u_lo) / u_span) ** 2
            x += rng.gauss(0.0, sigma * win)
            y += rng.gauss(0.0, sigma * win)

        if idx == steps - 1:
            x, y = end[0], end[1]

        points.append(TrajectoryPoint(x, y, dts[idx]))

    return points


def generate_trajectory(
    start: Point2D,
    end: Point2D,
    cfg: TrajectoryConfig,
    rng: random.Random,
    *,
    fast: bool = False,
    speed_multiplier: float = 1.0,
    profile: str | None = None,
    vary_profile: bool = False,
    instability: float = 0.0,
    allow_overshoot: bool = True,
) -> TrajectoryResult:
    """Generate a humanized Bezier trajectory from `start` to `end`."""
    dx = end[0] - start[0]
    dy = end[1] - start[1]
    dist = math.hypot(dx, dy)

    if dist < 1.5 or not cfg.enabled:
        return TrajectoryResult(
            points=(TrajectoryPoint(end[0], end[1], 0.0),),
            total_duration=0.0,
            overshot=False,
            overshoot_point=None,
        )

    duration = _fitts_duration(dist, cfg, rng) * max(0.5, speed_multiplier)
    if fast:
        duration *= cfg.fast_duration_scale

    chosen_profile = profile
    if chosen_profile is None:
        if vary_profile:
            chosen_profile = rng.choices(_VARY_PROFILES, weights=_VARY_WEIGHTS, k=1)[0]
        else:
            chosen_profile = "smootherstep"

    instab = max(0.0, float(instability or 0.0))
    threshold = cfg.overshoot_distance_ratio * float(cfg.screen_width)
    if not allow_overshoot:
        should_overshoot = False
    elif chosen_profile == "unstable" and instab > 0.0:
        should_overshoot = not fast and dist >= 90.0 and rng.random() < 0.35
    else:
        should_overshoot = (
            not fast
            and dist >= threshold
            and cfg.overshoot_prob > 0.0
            and rng.random() < cfg.overshoot_prob
        )

    if not should_overshoot:
        pts = _build_segment(
            start, end, duration, cfg, rng, profile=chosen_profile, instability=instab
        )
        return TrajectoryResult(
            points=tuple(pts),
            total_duration=sum(p.dt for p in pts),
            overshot=False,
            overshoot_point=None,
        )

    # Compute overshoot waypoint slightly past `end` along approach direction
    angle = math.atan2(dy, dx) + rng.uniform(-0.22, 0.22)
    ov_dist = rng.uniform(cfg.overshoot_min_px, cfg.overshoot_max_px) * (1.0 + 0.4 * instab)
    ov_x = max(0.0, min(float(cfg.screen_width), end[0] + math.cos(angle) * ov_dist))
    ov_y = max(0.0, min(float(cfg.screen_height), end[1] + math.sin(angle) * ov_dist))
    overshoot_pt = (ov_x, ov_y)

    primary_dur = duration * 0.80
    corr_dur = max(0.055, duration * 0.20)
    pts1 = _build_segment(
        start, overshoot_pt, primary_dur, cfg, rng, jitter_scale=1.0, profile=chosen_profile, instability=instab
    )
    pts2 = _build_segment(
        overshoot_pt, end, corr_dur, cfg, rng, jitter_scale=0.35, profile="smootherstep", instability=instab * 0.3
    )
    combined = tuple(pts1 + pts2)
    return TrajectoryResult(
        points=combined,
        total_duration=sum(p.dt for p in combined),
        overshot=True,
        overshoot_point=overshoot_pt,
    )
