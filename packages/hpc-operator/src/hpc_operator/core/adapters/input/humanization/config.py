"""Configuration dataclasses, presets, and backward-compatible parsing for humanization."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Mapping


def _clamp_float(value: Any, low: float, high: float, default: float) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    if num != num:  # NaN
        return default
    return max(low, min(high, num))


def _clamp_int(value: Any, low: int, high: int, default: int) -> int:
    try:
        num = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, num))


def _parse_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("1", "true", "yes", "on"):
            return True
        if text in ("0", "false", "no", "off", ""):
            return False
        return default
    if isinstance(value, (int, float)):
        return bool(value)
    return default


@dataclass(frozen=True)
class TrajectoryConfig:
    """Kinematics & Bezier trajectory parameters."""

    enabled: bool = True
    min_duration: float = 0.12
    max_duration: float = 0.34
    fitts_a: float = 0.065
    fitts_b: float = 0.065
    fitts_width_ref: float = 60.0
    duration_jitter_min: float = 0.82
    duration_jitter_max: float = 1.20
    curve_offset_min: float = 0.06
    curve_offset_max: float = 0.22
    jitter_sigma_px: float = 0.8
    jitter_start_u: float = 0.10
    jitter_end_u: float = 0.90
    overshoot_distance_ratio: float = 0.35
    overshoot_prob: float = 0.12
    overshoot_min_px: float = 10.0
    overshoot_max_px: float = 25.0
    screen_width: int = 1920
    screen_height: int = 1080
    base_step_interval: float = 0.011
    step_interval_jitter_sigma: float = 0.25
    fast_duration_scale: float = 0.50


@dataclass(frozen=True)
class ClickConfig:
    """Target sampling, dwell time, and drag/click mix parameters."""

    gaussian_center_bias_ratio: float = 0.04
    gaussian_spread_ratio: float = 0.11
    safe_margin_px: float = 6.0
    dwell_min: float = 0.038
    dwell_max: float = 0.095
    dwell_mean: float = 0.062
    dwell_sigma: float = 0.26
    drag_ratio: float = 0.50
    drag_hover_min: float = 0.060
    drag_hover_max: float = 0.140
    pre_click_settle_min: float = 0.010
    pre_click_settle_max: float = 0.030
    spell_fakeout_prob: float = 0.0
    spell_fakeout_max_pulls: int = 3
    target_hesitate_prob: float = 0.0


@dataclass(frozen=True)
class PacingConfig:
    """Heavy-tailed action delays, turn boundaries, and safe reordering."""

    action_delay_min: float = 0.25
    action_delay_max: float = 0.95
    action_delay_lognorm_mu: float = -0.65
    action_delay_lognorm_sigma: float = 0.38
    long_pause_prob: float = 0.04
    long_pause_min: float = 1.8
    long_pause_max: float = 3.4
    turn_start_min: float = 0.6
    turn_start_max: float = 1.6
    end_turn_min: float = 0.25
    end_turn_max: float = 0.90
    complexity_mana_weight: float = 0.025
    complexity_hand_weight: float = 0.020
    complexity_board_weight: float = 0.015
    complexity_max_multiplier: float = 1.25
    safe_reorder_prob: float = 0.35
    attack_interval_min: float = 0.16
    attack_interval_max: float = 1.15
    attack_interval_lognorm_mu: float = -0.95
    attack_interval_lognorm_sigma: float = 0.48


@dataclass(frozen=True)
class IdleConfig:
    """In-turn micro-behaviors and opponent-turn 3-state idle machine."""

    my_turn_micro_prob: float = 0.88
    hand_sweep_hover_min: float = 0.25
    hand_sweep_hover_max: float = 0.75
    inspect_hover_min: float = 0.25
    inspect_hover_max: float = 0.70
    fake_drag_cancel_prob: float = 0.0
    opponent_turn_enabled: bool = True
    opponent_state_weights: tuple[float, float, float] = (0.35, 0.50, 0.15)
    board_click_min: int = 2
    board_click_max: int = 5
    board_click_gap_min: float = 0.14
    board_click_gap_max: float = 0.40
    state_switch_prob: float = 0.15
    afk_step_min: float = 1.2
    afk_step_max: float = 3.0
    hand_hover_enabled: bool = True
    minion_hover_enabled: bool = True
    minion_hover_min: float = 0.55
    minion_hover_max: float = 1.45
    reset_mouse_to_corner: bool = False
    think_hand_hover_enabled: bool = True
    board_click_enabled: bool = True
    hand_hover_mode: str = "event_driven"
    hand_hover_on_new_card_prob: float = 0.65
    hand_hover_on_oppo_minion_prob: float = 0.40
    hand_hover_ambient_prob: float = 0.08
    hand_hover_cooldown_min: float = 6.0
    hand_hover_cooldown_max: float = 12.0
    hand_hover_event_min_cooldown: float = 2.5
    hand_hover_max_per_my_turn: int = 2
    hand_hover_max_per_oppo_turn: int = 1
    hand_hover_event_ttl: float = 8.0


@dataclass(frozen=True)
class TimeBudgetConfig:
    """Turn time budget & rope guard thresholds."""

    turn_budget_seconds: float = 75.0
    tight_remaining_seconds: float = 26.0
    rope_remaining_seconds: float = 16.0
    tight_delay_scale: float = 0.30
    rope_delay_scale: float = 0.06


@dataclass(frozen=True)
class SessionConfig:
    """Macro-rhythm: fatigue drift and scheduled inter-game breaks (off by default)."""

    fatigue_enabled: bool = False
    fatigue_rate_per_hour: float = 0.08
    fatigue_max_multiplier: float = 1.35
    auto_break_enabled: bool = False
    break_after_games: int = 8
    break_after_minutes: float = 45.0
    break_duration_min: float = 180.0
    break_duration_max: float = 420.0
    quiet_hours: tuple[int, ...] = ()


@dataclass(frozen=True)
class HumanizationConfig:
    """Top-level configuration aggregating all humanization subsystems."""

    enabled: bool = True
    preset: str = "balanced"
    seed: int | None = None
    trajectory: TrajectoryConfig = TrajectoryConfig()
    click: ClickConfig = ClickConfig()
    pacing: PacingConfig = PacingConfig()
    idle: IdleConfig = IdleConfig()
    time_budget: TimeBudgetConfig = TimeBudgetConfig()
    session: SessionConfig = SessionConfig()

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any] | None) -> "HumanizationConfig":
        """Build a validated config from ui_config['human_like'] (supports legacy flat keys)."""
        data = raw if isinstance(raw, Mapping) else {}
        preset_name = str(data.get("preset") or "balanced").strip().lower()
        if preset_name not in PRESETS:
            preset_name = "balanced"

        enabled = _parse_bool(data.get("enabled"), True)
        raw_seed = data.get("seed")
        seed: int | None = None
        if raw_seed is not None and not isinstance(raw_seed, bool) and str(raw_seed).strip() != "":
            try:
                seed = int(raw_seed)
            except (TypeError, ValueError):
                seed = None

        base = preset_config(preset_name, enabled=enabled, seed=seed)

        # Merge nested sections if provided
        traj = _merge_trajectory(base.trajectory, data.get("trajectory"))
        clk = _merge_click(base.click, data.get("click"))
        pac = _merge_pacing(base.pacing, data.get("pacing"))
        idl = _merge_idle(base.idle, data.get("idle"))
        tbg = _merge_time_budget(base.time_budget, data.get("time_budget"))
        ses = _merge_session(base.session, data.get("session"))

        # Map legacy flat keys from ui_config['human_like']
        if "hand_hover_enabled" in data:
            idl = replace(idl, hand_hover_enabled=_parse_bool(data.get("hand_hover_enabled"), idl.hand_hover_enabled))
        if "minion_hover_enabled" in data:
            idl = replace(idl, minion_hover_enabled=_parse_bool(data.get("minion_hover_enabled"), idl.minion_hover_enabled))
        if "post_delay_min" in data or "post_delay_max" in data:
            lo = _clamp_float(data.get("post_delay_min", pac.action_delay_min), 0.0, 30.0, pac.action_delay_min)
            hi = _clamp_float(data.get("post_delay_max", pac.action_delay_max), lo, 60.0, max(lo, pac.action_delay_max))
            pac = replace(pac, action_delay_min=lo, action_delay_max=hi)
        if "hover_min" in data or "hover_max" in data:
            h_lo = _clamp_float(data.get("hover_min", idl.hand_sweep_hover_min), 0.05, 10.0, idl.hand_sweep_hover_min)
            h_hi = _clamp_float(data.get("hover_max", idl.hand_sweep_hover_max), h_lo, 20.0, max(h_lo, idl.hand_sweep_hover_max))
            idl = replace(idl, hand_sweep_hover_min=h_lo, hand_sweep_hover_max=h_hi)
        if "minion_hover_min" in data or "minion_hover_max" in data:
            m_lo = _clamp_float(data.get("minion_hover_min", idl.minion_hover_min), 0.05, 10.0, idl.minion_hover_min)
            m_hi = _clamp_float(data.get("minion_hover_max", idl.minion_hover_max), m_lo, 20.0, max(m_lo, idl.minion_hover_max))
            idl = replace(idl, minion_hover_min=m_lo, minion_hover_max=m_hi)
        if "board_click_enabled" in data:
            idl = replace(idl, board_click_enabled=_parse_bool(data.get("board_click_enabled"), idl.board_click_enabled))
        if "think_hand_hover_enabled" in data:
            idl = replace(idl, think_hand_hover_enabled=_parse_bool(data.get("think_hand_hover_enabled"), idl.think_hand_hover_enabled))
        if "reset_mouse_to_corner" in data:
            idl = replace(idl, reset_mouse_to_corner=_parse_bool(data.get("reset_mouse_to_corner"), idl.reset_mouse_to_corner))
        if "drag_ratio" in data:
            raw_dr = _clamp_float(data.get("drag_ratio", clk.drag_ratio), 0.0, 100.0, clk.drag_ratio)
            if raw_dr > 1.0:
                raw_dr /= 100.0
            clk = replace(clk, drag_ratio=max(0.0, min(1.0, raw_dr)))
        if "fakeout_enabled" in data:
            fakeout_on = _parse_bool(data.get("fakeout_enabled"), False)
            raw_click = data.get("click") if isinstance(data.get("click"), Mapping) else {}
            if not fakeout_on:
                clk = replace(clk, spell_fakeout_prob=0.0, target_hesitate_prob=0.0)
            else:
                default_probs = {
                    "fast": (0.04, 0.06),
                    "balanced": (0.10, 0.12),
                    "casual": (0.16, 0.20),
                }.get(preset_name, (0.10, 0.12))
                clk = replace(
                    clk,
                    spell_fakeout_prob=clk.spell_fakeout_prob if "spell_fakeout_prob" in raw_click else default_probs[0],
                    target_hesitate_prob=clk.target_hesitate_prob if "target_hesitate_prob" in raw_click else default_probs[1],
                )

        return cls(
            enabled=enabled,
            preset=preset_name,
            seed=seed,
            trajectory=traj,
            click=clk,
            pacing=pac,
            idle=idl,
            time_budget=tbg,
            session=ses,
        )


def _merge_trajectory(base: TrajectoryConfig, raw: Any) -> TrajectoryConfig:
    if not isinstance(raw, Mapping):
        return base
    min_d = _clamp_float(raw.get("min_duration", base.min_duration), 0.02, 2.0, base.min_duration)
    max_d = _clamp_float(raw.get("max_duration", base.max_duration), min_d, 5.0, max(min_d, base.max_duration))
    over_min = _clamp_float(raw.get("overshoot_min_px", base.overshoot_min_px), 1.0, 100.0, base.overshoot_min_px)
    over_max = _clamp_float(raw.get("overshoot_max_px", base.overshoot_max_px), over_min, 150.0, max(over_min, base.overshoot_max_px))
    return replace(
        base,
        enabled=_parse_bool(raw.get("enabled"), base.enabled),
        min_duration=min_d,
        max_duration=max_d,
        fitts_a=_clamp_float(raw.get("fitts_a", base.fitts_a), 0.01, 1.0, base.fitts_a),
        fitts_b=_clamp_float(raw.get("fitts_b", base.fitts_b), 0.01, 1.0, base.fitts_b),
        jitter_sigma_px=_clamp_float(raw.get("jitter_sigma_px", base.jitter_sigma_px), 0.0, 5.0, base.jitter_sigma_px),
        overshoot_distance_ratio=_clamp_float(raw.get("overshoot_distance_ratio", base.overshoot_distance_ratio), 0.1, 1.0, base.overshoot_distance_ratio),
        overshoot_prob=_clamp_float(raw.get("overshoot_prob", base.overshoot_prob), 0.0, 1.0, base.overshoot_prob),
        overshoot_min_px=over_min,
        overshoot_max_px=over_max,
        base_step_interval=_clamp_float(raw.get("base_step_interval", base.base_step_interval), 0.004, 0.05, base.base_step_interval),
        fast_duration_scale=_clamp_float(raw.get("fast_duration_scale", base.fast_duration_scale), 0.1, 1.0, base.fast_duration_scale),
    )


def _merge_click(base: ClickConfig, raw: Any) -> ClickConfig:
    if not isinstance(raw, Mapping):
        return base
    d_min = _clamp_float(raw.get("dwell_min", base.dwell_min), 0.01, 0.5, base.dwell_min)
    d_max = _clamp_float(raw.get("dwell_max", base.dwell_max), d_min, 1.0, max(d_min, base.dwell_max))
    dh_min = _clamp_float(raw.get("drag_hover_min", base.drag_hover_min), 0.01, 1.0, base.drag_hover_min)
    dh_max = _clamp_float(raw.get("drag_hover_max", base.drag_hover_max), dh_min, 2.0, max(dh_min, base.drag_hover_max))
    return replace(
        base,
        gaussian_center_bias_ratio=_clamp_float(raw.get("gaussian_center_bias_ratio", base.gaussian_center_bias_ratio), 0.0, 0.4, base.gaussian_center_bias_ratio),
        gaussian_spread_ratio=_clamp_float(raw.get("gaussian_spread_ratio", base.gaussian_spread_ratio), 0.05, 0.6, base.gaussian_spread_ratio),
        safe_margin_px=_clamp_float(raw.get("safe_margin_px", base.safe_margin_px), 0.0, 30.0, base.safe_margin_px),
        dwell_min=d_min,
        dwell_max=d_max,
        drag_ratio=_clamp_float(raw.get("drag_ratio", base.drag_ratio), 0.0, 1.0, base.drag_ratio),
        drag_hover_min=dh_min,
        drag_hover_max=dh_max,
        spell_fakeout_prob=_clamp_float(raw.get("spell_fakeout_prob", base.spell_fakeout_prob), 0.0, 1.0, base.spell_fakeout_prob),
        spell_fakeout_max_pulls=_clamp_int(raw.get("spell_fakeout_max_pulls", base.spell_fakeout_max_pulls), 1, 5, base.spell_fakeout_max_pulls),
        target_hesitate_prob=_clamp_float(raw.get("target_hesitate_prob", base.target_hesitate_prob), 0.0, 1.0, base.target_hesitate_prob),
    )


def _merge_pacing(base: PacingConfig, raw: Any) -> PacingConfig:
    if not isinstance(raw, Mapping):
        return base
    a_min = _clamp_float(raw.get("action_delay_min", base.action_delay_min), 0.0, 10.0, base.action_delay_min)
    a_max = _clamp_float(raw.get("action_delay_max", base.action_delay_max), a_min, 20.0, max(a_min, base.action_delay_max))
    lp_min = _clamp_float(raw.get("long_pause_min", base.long_pause_min), a_min, 20.0, base.long_pause_min)
    lp_max = _clamp_float(raw.get("long_pause_max", base.long_pause_max), lp_min, 30.0, max(lp_min, base.long_pause_max))
    ts_min = _clamp_float(raw.get("turn_start_min", base.turn_start_min), 0.0, 15.0, base.turn_start_min)
    ts_max = _clamp_float(raw.get("turn_start_max", base.turn_start_max), ts_min, 20.0, max(ts_min, base.turn_start_max))
    et_min = _clamp_float(raw.get("end_turn_min", base.end_turn_min), 0.0, 10.0, base.end_turn_min)
    et_max = _clamp_float(raw.get("end_turn_max", base.end_turn_max), et_min, 15.0, max(et_min, base.end_turn_max))
    atk_min = _clamp_float(raw.get("attack_interval_min", base.attack_interval_min), 0.05, 5.0, base.attack_interval_min)
    atk_max = _clamp_float(raw.get("attack_interval_max", base.attack_interval_max), atk_min, 8.0, max(atk_min, base.attack_interval_max))
    return replace(
        base,
        action_delay_min=a_min,
        action_delay_max=a_max,
        long_pause_prob=_clamp_float(raw.get("long_pause_prob", base.long_pause_prob), 0.0, 0.5, base.long_pause_prob),
        long_pause_min=lp_min,
        long_pause_max=lp_max,
        turn_start_min=ts_min,
        turn_start_max=ts_max,
        end_turn_min=et_min,
        end_turn_max=et_max,
        safe_reorder_prob=_clamp_float(raw.get("safe_reorder_prob", base.safe_reorder_prob), 0.0, 1.0, base.safe_reorder_prob),
        attack_interval_min=atk_min,
        attack_interval_max=atk_max,
    )


def _merge_idle(base: IdleConfig, raw: Any) -> IdleConfig:
    if not isinstance(raw, Mapping):
        return base
    bc_min = _clamp_int(raw.get("board_click_min", base.board_click_min), 1, 10, base.board_click_min)
    bc_max = _clamp_int(raw.get("board_click_max", base.board_click_max), bc_min, 15, max(bc_min, base.board_click_max))
    raw_mode = str(raw.get("hand_hover_mode", base.hand_hover_mode) or base.hand_hover_mode).strip().lower()
    mode = raw_mode if raw_mode in ("event_driven", "legacy") else base.hand_hover_mode
    cd_min = _clamp_float(raw.get("hand_hover_cooldown_min", base.hand_hover_cooldown_min), 0.0, 60.0, base.hand_hover_cooldown_min)
    cd_max = _clamp_float(raw.get("hand_hover_cooldown_max", base.hand_hover_cooldown_max), cd_min, 120.0, max(cd_min, base.hand_hover_cooldown_max))
    return replace(
        base,
        my_turn_micro_prob=_clamp_float(raw.get("my_turn_micro_prob", base.my_turn_micro_prob), 0.0, 1.0, base.my_turn_micro_prob),
        fake_drag_cancel_prob=_clamp_float(raw.get("fake_drag_cancel_prob", base.fake_drag_cancel_prob), 0.0, 0.5, base.fake_drag_cancel_prob),
        opponent_turn_enabled=_parse_bool(raw.get("opponent_turn_enabled"), base.opponent_turn_enabled),
        board_click_min=bc_min,
        board_click_max=bc_max,
        state_switch_prob=_clamp_float(raw.get("state_switch_prob", base.state_switch_prob), 0.0, 1.0, base.state_switch_prob),
        hand_hover_enabled=_parse_bool(raw.get("hand_hover_enabled"), base.hand_hover_enabled),
        minion_hover_enabled=_parse_bool(raw.get("minion_hover_enabled"), base.minion_hover_enabled),
        reset_mouse_to_corner=_parse_bool(raw.get("reset_mouse_to_corner"), base.reset_mouse_to_corner),
        think_hand_hover_enabled=_parse_bool(raw.get("think_hand_hover_enabled"), base.think_hand_hover_enabled),
        board_click_enabled=_parse_bool(raw.get("board_click_enabled"), base.board_click_enabled),
        hand_hover_mode=mode,
        hand_hover_on_new_card_prob=_clamp_float(raw.get("hand_hover_on_new_card_prob", base.hand_hover_on_new_card_prob), 0.0, 1.0, base.hand_hover_on_new_card_prob),
        hand_hover_on_oppo_minion_prob=_clamp_float(raw.get("hand_hover_on_oppo_minion_prob", base.hand_hover_on_oppo_minion_prob), 0.0, 1.0, base.hand_hover_on_oppo_minion_prob),
        hand_hover_ambient_prob=_clamp_float(raw.get("hand_hover_ambient_prob", base.hand_hover_ambient_prob), 0.0, 1.0, base.hand_hover_ambient_prob),
        hand_hover_cooldown_min=cd_min,
        hand_hover_cooldown_max=cd_max,
        hand_hover_event_min_cooldown=_clamp_float(raw.get("hand_hover_event_min_cooldown", base.hand_hover_event_min_cooldown), 0.0, 30.0, base.hand_hover_event_min_cooldown),
        hand_hover_max_per_my_turn=_clamp_int(raw.get("hand_hover_max_per_my_turn", base.hand_hover_max_per_my_turn), 0, 20, base.hand_hover_max_per_my_turn),
        hand_hover_max_per_oppo_turn=_clamp_int(raw.get("hand_hover_max_per_oppo_turn", base.hand_hover_max_per_oppo_turn), 0, 20, base.hand_hover_max_per_oppo_turn),
        hand_hover_event_ttl=_clamp_float(raw.get("hand_hover_event_ttl", base.hand_hover_event_ttl), 0.5, 60.0, base.hand_hover_event_ttl),
    )


def _merge_time_budget(base: TimeBudgetConfig, raw: Any) -> TimeBudgetConfig:
    if not isinstance(raw, Mapping):
        return base
    return replace(
        base,
        turn_budget_seconds=_clamp_float(raw.get("turn_budget_seconds", base.turn_budget_seconds), 20.0, 120.0, base.turn_budget_seconds),
        tight_remaining_seconds=_clamp_float(raw.get("tight_remaining_seconds", base.tight_remaining_seconds), 5.0, 60.0, base.tight_remaining_seconds),
        rope_remaining_seconds=_clamp_float(raw.get("rope_remaining_seconds", base.rope_remaining_seconds), 2.0, 30.0, base.rope_remaining_seconds),
        tight_delay_scale=_clamp_float(raw.get("tight_delay_scale", base.tight_delay_scale), 0.05, 1.0, base.tight_delay_scale),
        rope_delay_scale=_clamp_float(raw.get("rope_delay_scale", base.rope_delay_scale), 0.01, 0.5, base.rope_delay_scale),
    )


def _merge_session(base: SessionConfig, raw: Any) -> SessionConfig:
    if not isinstance(raw, Mapping):
        return base
    quiet = base.quiet_hours
    if isinstance(raw.get("quiet_hours"), (list, tuple)):
        quiet = tuple(int(h) for h in raw["quiet_hours"] if isinstance(h, int) and 0 <= h <= 23)
    bd_min = _clamp_float(raw.get("break_duration_min", base.break_duration_min), 10.0, 3600.0, base.break_duration_min)
    bd_max = _clamp_float(raw.get("break_duration_max", base.break_duration_max), bd_min, 7200.0, max(bd_min, base.break_duration_max))
    return replace(
        base,
        fatigue_enabled=_parse_bool(raw.get("fatigue_enabled"), base.fatigue_enabled),
        fatigue_rate_per_hour=_clamp_float(raw.get("fatigue_rate_per_hour", base.fatigue_rate_per_hour), 0.0, 0.5, base.fatigue_rate_per_hour),
        fatigue_max_multiplier=_clamp_float(raw.get("fatigue_max_multiplier", base.fatigue_max_multiplier), 1.0, 2.5, base.fatigue_max_multiplier),
        auto_break_enabled=_parse_bool(raw.get("auto_break_enabled"), base.auto_break_enabled),
        break_after_games=_clamp_int(raw.get("break_after_games", base.break_after_games), 1, 100, base.break_after_games),
        break_after_minutes=_clamp_float(raw.get("break_after_minutes", base.break_after_minutes), 5.0, 600.0, base.break_after_minutes),
        break_duration_min=bd_min,
        break_duration_max=bd_max,
        quiet_hours=quiet,
    )


PRESETS: dict[str, HumanizationConfig] = {
    "fast": HumanizationConfig(
        enabled=True,
        preset="fast",
        trajectory=TrajectoryConfig(
            min_duration=0.09,
            max_duration=0.22,
            fitts_a=0.045,
            fitts_b=0.045,
            overshoot_prob=0.06,
            jitter_sigma_px=0.55,
            fast_duration_scale=0.55,
        ),
        click=ClickConfig(
            dwell_min=0.032,
            dwell_max=0.075,
            dwell_mean=0.050,
            drag_ratio=0.35,
            drag_hover_min=0.045,
            drag_hover_max=0.100,
            pre_click_settle_min=0.006,
            pre_click_settle_max=0.018,
            spell_fakeout_prob=0.0,
            target_hesitate_prob=0.0,
        ),
        pacing=PacingConfig(
            action_delay_min=0.15,
            action_delay_max=0.55,
            action_delay_lognorm_mu=-1.10,
            action_delay_lognorm_sigma=0.32,
            long_pause_prob=0.02,
            long_pause_min=1.2,
            long_pause_max=2.2,
            turn_start_min=0.35,
            turn_start_max=1.0,
            end_turn_min=0.15,
            end_turn_max=0.50,
            complexity_max_multiplier=1.15,
            attack_interval_min=0.12,
            attack_interval_max=0.65,
            attack_interval_lognorm_mu=-1.25,
        ),
        idle=IdleConfig(
            my_turn_micro_prob=0.65,
            hand_sweep_hover_min=0.18,
            hand_sweep_hover_max=0.45,
            inspect_hover_min=0.18,
            inspect_hover_max=0.45,
            opponent_turn_enabled=True,
            opponent_state_weights=(0.30, 0.52, 0.18),
            minion_hover_min=0.35,
            minion_hover_max=0.90,
            hand_hover_on_new_card_prob=0.45,
            hand_hover_on_oppo_minion_prob=0.25,
            hand_hover_ambient_prob=0.05,
            hand_hover_cooldown_min=8.0,
            hand_hover_cooldown_max=15.0,
            hand_hover_event_min_cooldown=3.5,
            hand_hover_max_per_my_turn=1,
            hand_hover_max_per_oppo_turn=1,
            hand_hover_event_ttl=6.0,
        ),
        time_budget=TimeBudgetConfig(
            turn_budget_seconds=75.0,
            tight_remaining_seconds=28.0,
            rope_remaining_seconds=17.0,
        ),
    ),
    "balanced": HumanizationConfig(
        enabled=True,
        preset="balanced",
    ),
    "casual": HumanizationConfig(
        enabled=True,
        preset="casual",
        trajectory=TrajectoryConfig(
            min_duration=0.18,
            max_duration=0.45,
            fitts_a=0.095,
            fitts_b=0.085,
            overshoot_prob=0.16,
            jitter_sigma_px=1.0,
            fast_duration_scale=0.50,
        ),
        click=ClickConfig(
            dwell_min=0.045,
            dwell_max=0.115,
            dwell_mean=0.075,
            drag_ratio=0.60,
            drag_hover_min=0.080,
            drag_hover_max=0.180,
            spell_fakeout_prob=0.0,
            target_hesitate_prob=0.0,
        ),
        pacing=PacingConfig(
            action_delay_min=0.45,
            action_delay_max=1.40,
            action_delay_lognorm_mu=-0.25,
            action_delay_lognorm_sigma=0.40,
            long_pause_prob=0.08,
            long_pause_min=2.5,
            long_pause_max=4.8,
            turn_start_min=1.0,
            turn_start_max=2.4,
            end_turn_min=0.45,
            end_turn_max=1.40,
            complexity_max_multiplier=1.35,
            attack_interval_min=0.22,
            attack_interval_max=1.45,
            attack_interval_lognorm_mu=-0.70,
        ),
        idle=IdleConfig(
            my_turn_micro_prob=0.92,
            hand_sweep_hover_min=0.35,
            hand_sweep_hover_max=1.0,
            inspect_hover_min=0.35,
            inspect_hover_max=0.95,
            opponent_turn_enabled=True,
            opponent_state_weights=(0.38, 0.48, 0.14),
            minion_hover_min=0.70,
            minion_hover_max=1.80,
            afk_step_min=1.6,
            afk_step_max=3.8,
            hand_hover_on_new_card_prob=0.75,
            hand_hover_on_oppo_minion_prob=0.50,
            hand_hover_ambient_prob=0.12,
            hand_hover_cooldown_min=4.5,
            hand_hover_cooldown_max=9.5,
            hand_hover_event_min_cooldown=2.0,
            hand_hover_max_per_my_turn=3,
            hand_hover_max_per_oppo_turn=2,
            hand_hover_event_ttl=10.0,
        ),
        time_budget=TimeBudgetConfig(
            turn_budget_seconds=75.0,
            tight_remaining_seconds=24.0,
            rope_remaining_seconds=15.0,
        ),
    ),
}


def preset_config(
    name: str = "balanced",
    *,
    enabled: bool = True,
    seed: int | None = None,
) -> HumanizationConfig:
    """Return a preset HumanizationConfig with optional enabled/seed overrides."""
    key = str(name or "balanced").strip().lower()
    base = PRESETS.get(key, PRESETS["balanced"])
    return replace(base, enabled=enabled, seed=seed)
