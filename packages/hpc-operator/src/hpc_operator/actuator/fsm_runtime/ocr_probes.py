# -*- coding: utf-8 -*-
"""Turn-end & mulligan-confirm OCR/DOM probes extracted from FSM_action."""

from __future__ import annotations

import sys
import time


def ocr_line_texts(lines) -> list:
    texts = []
    for line in lines or ():
        text = str(getattr(line, "text", "") or "").strip()
        if text:
            texts.append(text)
    return texts


def ocr_text_summary(lines) -> str:
    return " / ".join(ocr_line_texts(lines))


def turn_end_lines_ready(fsm, lines) -> bool:
    texts = []
    for line in lines or ():
        confidence = float(getattr(line, "confidence", 0.0) or 0.0)
        if confidence < fsm._TURN_END_MIN_CONFIDENCE:
            continue
        text = fsm.normalize_card_name(getattr(line, "text", "") or "")
        if text:
            texts.append(text)
    if not texts:
        return False
    joined = "".join(texts)
    if any(keyword in joined for keyword in fsm._TURN_END_OPPONENT_KEYWORDS):
        return False
    if any(keyword in joined for keyword in fsm._TURN_END_KEYWORDS):
        return True
    lowered = joined.lower()
    if "endturn" in lowered or "end turn" in lowered:
        return True
    return any(keyword in joined for keyword in fsm._TURN_END_TRUNCATED_KEYWORDS)


def turn_end_read_preview(fsm) -> str:
    texts = [str(text or "").strip() for text in (fsm._turn_end_last_lines or ())]
    texts = [text for text in texts if text]
    if not texts:
        texts = [
            part.strip()
            for part in str(fsm._turn_end_last_text or "").split(" / ")
            if part.strip()
        ]
    if not texts:
        return "没读到文字"
    if len(texts) <= 2:
        return f"{len(texts)} 行：{' / '.join(texts)}"
    return f"{len(texts)} 行，前 2 行：{' / '.join(texts[:2])} …"


def end_turn_button_present(fsm) -> bool:
    texts = []
    for box in (fsm._turn_end_button_box(), fsm._turn_end_fallback_box()):
        lines = fsm._ocr_lines(box, fsm._TURN_END_OCR_SCALE, "turn_end")
        if lines is None:
            continue
        read = ocr_line_texts(lines)
        for text in read:
            if text not in texts:
                texts.append(text)
        if turn_end_lines_ready(fsm, lines):
            fsm._turn_end_last_lines = read
            fsm._turn_end_last_text = ocr_text_summary(lines)
            return True
    fsm._turn_end_last_lines = texts
    fsm._turn_end_last_text = " / ".join(texts)
    return False


def box_dom_text_hint(fsm) -> str:
    if not (fsm._box_dom_dom_only and fsm._box_dom_dom_reader is not None):
        return ""
    try:
        stable_probe = getattr(fsm._box_dom_dom_reader, "read_stable_dom_text", None)
        probe = (
            stable_probe
            if callable(stable_probe)
            else fsm._box_dom_dom_reader.read_dom_text
        )
        return "盒子 DOM 已有推荐文本" if probe() else "盒子 DOM 暂无推荐文本"
    except Exception:
        return "盒子 DOM 读取失败"


_TASKLIST_ONLY_GRACE_SECONDS = 10.0
_PTL_TURN_START_SETTLE_T1_SECONDS = 0.8
_PTL_TURN_START_SETTLE_OTHER_SECONDS = 0.35
_PTL_TURN_GRACE_T1_SECONDS = 16.0
_PTL_TURN_GRACE_OTHER_SECONDS = 10.0
_DOM_FALLBACK_READY_T1_SECONDS = 6.0
_DOM_FALLBACK_READY_OTHER_SECONDS = 3.5


def ocr_backend_is_cold_paddle(fsm) -> bool:
    """Return True when probing OCR would block ~15-40s cold-loading Windows PaddleOCR.

    macOS uses instant native Apple Vision (`_use_apple_vision=True`) and Box modes
    already have `backend.engine` initialized; Windows HearthPilot mode does not need
    PaddleOCR for Mulligan or PowerTaskList turn readiness and must not freeze the
    Mulligan rope cold-loading it.
    """
    if sys.platform == "darwin":
        return False
    reader = getattr(fsm, "mulligan_reader", None) or getattr(fsm, "recommendation_reader", None)
    backend = getattr(reader, "backend", None)
    if backend is None:
        return False
    if getattr(backend, "_use_apple_vision", False):
        return False
    return getattr(backend, "engine", None) is None and getattr(backend, "engine_factory", None) is None


def _hearthpilot_has_task_list_stream(fsm) -> bool:
    if getattr(getattr(fsm, "recommendation_flow", None), "box_ai", True):
        return False
    try:
        getter = getattr(fsm, "get_decision_engine", None)
        engine = getter() if callable(getter) else None
        tracker = getattr(engine, "tracker", None)
        return bool(tracker is not None and getattr(tracker, "has_task_list_stream", False))
    except Exception:
        return False


def _hearthpilot_tasklist_turn_ready(fsm) -> bool:
    """In HearthPilot mode, PowerTaskList.DebugPrintPower directly reports when client animations finish into MAIN_ACTION."""
    if getattr(getattr(fsm, "recommendation_flow", None), "box_ai", True):
        return False
    try:
        getter = getattr(fsm, "get_decision_engine", None)
        engine = getter() if callable(getter) else None
        if engine is not None:
            sync_fn = getattr(engine, "sync_power_log", None)
            if callable(sync_fn):
                sync_fn()
        tracker = getattr(engine, "tracker", None)
        if tracker is None:
            return False
        if not (
            getattr(tracker, "has_task_list_stream", False)
            and tracker.is_our_main_turn()
            and tracker.client_animations_idle()
        ):
            return False
        if getattr(tracker, "has_visual_step_stream", False):
            wait_fn = getattr(tracker, "turn_start_wait_remaining", None)
            if callable(wait_fn):
                clock_fn = getattr(engine, "_clock", None)
                now = float(clock_fn()) if callable(clock_fn) else float(time.monotonic())
                rem = wait_fn(now, settle_delay=0.0)
                if rem is None or rem > 0.0:
                    return False
        return True
    except Exception:
        return False


def _log_state_tasklist_verdict(fsm, snapshot, probe_key, now: float) -> str | None:
    """Use LogState's PowerTaskList visual stream for exact client turn readiness.

    Returns:
      - ``"ready"``: PowerTaskList reached ``STEP=MAIN_ACTION`` for the current turn and
        finished opening/end-of-turn animations (+ brief UI settle). Zero OCR needed.
      - ``"wait"``: PowerTaskList stream is active for this game, and client animations are
        still playing (e.g. T1 mulligan/coin/start-of-game intro lasting 3~14s, or opponent
        end-of-turn triggers). Blocks premature OCR false-positives until animations finish.
      - ``None``: PowerTaskList stream unavailable or grace window exceeded; fall through to
        legacy DOM/OCR probing.
    """
    log_st = getattr(fsm, "log_state", None)
    has_ptl = bool(
        getattr(snapshot, "has_task_list_stream", False)
        or getattr(log_st, "has_task_list_stream", False)
    )
    if not has_ptl:
        return None
    turn = int(getattr(snapshot, "game_num_turns_in_play", 0) or 0)
    if turn <= 0:
        return None
    visual_turn = int(
        getattr(snapshot, "visual_turn", 0)
        or getattr(log_st, "visual_turn", 0)
        or 0
    )
    visual_step = str(
        getattr(snapshot, "visual_step", "")
        or getattr(log_st, "visual_step", "")
        or ""
    )
    visual_main_at = float(
        getattr(snapshot, "visual_main_action_at", 0.0)
        or getattr(log_st, "visual_main_action_at", 0.0)
        or 0.0
    )
    anim_busy = bool(
        getattr(snapshot, "client_animation_busy", False)
        or getattr(log_st, "client_animation_busy", False)
    )
    if visual_turn == turn and visual_step == "MAIN_ACTION" and not anim_busy:
        settle = (
            _PTL_TURN_START_SETTLE_T1_SECONDS
            if turn == 1
            else _PTL_TURN_START_SETTLE_OTHER_SECONDS
        )
        if visual_main_at > 0.0 and 0.0 <= (now - visual_main_at) < settle:
            return "wait"
        return "ready"
    if getattr(fsm, "_turn_ptl_wait_key", None) != probe_key:
        fsm._turn_ptl_wait_key = probe_key
        fsm._turn_ptl_wait_started_at = now
    started_at = float(getattr(fsm, "_turn_ptl_wait_started_at", now) or now)
    grace = _PTL_TURN_GRACE_T1_SECONDS if turn == 1 else _PTL_TURN_GRACE_OTHER_SECONDS
    if (now - started_at) < grace:
        return "wait"
    return None


def player_turn_ready(fsm, snapshot) -> bool:
    turn = snapshot.game_num_turns_in_play
    probe_key = (fsm.log_state.game_generation, turn)
    if fsm.player_turn_ready_key == probe_key:
        return True
    if _hearthpilot_tasklist_turn_ready(fsm):
        fsm.player_turn_ready_key = probe_key
        if turn is not None and int(turn) > 0:
            fsm.manual_controller.output(f"[SYS] 回合 {int(turn)} 客户端动画已就绪（PowerTaskList），开始执行策略推荐。")
        else:
            fsm.manual_controller.output("[SYS] 客户端动画已就绪（PowerTaskList），开始执行策略推荐。")
        fsm._on_player_turn_became_ready(snapshot, probe_key)
        return True
    now = fsm.time.monotonic()
    ptl_verdict = _log_state_tasklist_verdict(fsm, snapshot, probe_key, now)
    if ptl_verdict == "ready":
        fsm.player_turn_ready_key = probe_key
        if turn is not None and int(turn) > 0:
            fsm.manual_controller.output(
                f"[SYS] 回合 {int(turn)} 客户端动画已就绪（PowerTaskList），开始本轮推荐读取。"
            )
        else:
            fsm.manual_controller.output(
                "[SYS] 客户端动画已就绪（PowerTaskList），开始本轮推荐读取。"
            )
        fsm._on_player_turn_became_ready(snapshot, probe_key)
        return True
    if ptl_verdict == "wait":
        return False
    # In Windows HearthPilot mode with active PowerTaskList streaming, wait for client
    # animations via PowerTaskList rather than triggering a ~35s cold PaddleOCR load on T2.
    if (
        not getattr(getattr(fsm, "recommendation_flow", None), "box_ai", True)
        and _hearthpilot_has_task_list_stream(fsm)
        and ocr_backend_is_cold_paddle(fsm)
    ):
        if getattr(fsm, "_turn_tasklist_wait_key", None) != probe_key:
            fsm._turn_tasklist_wait_key = probe_key
            fsm._turn_tasklist_wait_started_at = now
        started_at = float(getattr(fsm, "_turn_tasklist_wait_started_at", now) or now)
        if now - started_at < _TASKLIST_ONLY_GRACE_SECONDS:
            return False
    # Windows 盒子 DOM 模式：若 PaddleOCR 仍在后台冷启动加载（35-44s），不要同步阻塞
    # 去 OCR 右侧「结束回合」按钮！等过短暂的回合切换动画（2.0s）且盒子 DOM 已输出推荐
    # （或满 2.8s 兜底）后直接放行，避免首局第 1/2 回合原地卡死烧绳。
    if (
        getattr(fsm, "_box_dom_dom_only", False)
        and getattr(fsm, "_box_dom_dom_reader", None) is not None
        and ocr_backend_is_cold_paddle(fsm)
    ):
        if getattr(fsm, "_turn_box_dom_wait_key", None) != probe_key:
            fsm._turn_box_dom_wait_key = probe_key
            fsm._turn_box_dom_wait_started_at = now
        elapsed = now - float(getattr(fsm, "_turn_box_dom_wait_started_at", now) or now)
        if elapsed < 2.0:
            return False
        dom_ready = box_dom_text_hint(fsm) == "盒子 DOM 已有推荐文本"
        if dom_ready or elapsed >= 2.8:
            fsm.player_turn_ready_key = probe_key
            if turn is not None and int(turn) > 0:
                fsm.manual_controller.output(
                    f"[SYS] 回合 {int(turn)} 盒子 DOM 已就绪（跳过冷启动 OCR 等待），开始本轮推荐读取。"
                )
            else:
                fsm.manual_controller.output(
                    "[SYS] 盒子 DOM 已就绪（跳过冷启动 OCR 等待），开始本轮推荐读取。"
                )
            fsm._on_player_turn_became_ready(snapshot, probe_key)
            return True
        return False
    if fsm._turn_ready_probe_key != probe_key:
        fsm._turn_ready_probe_key = probe_key
        fsm._turn_ready_next_probe_at = now
    if now < fsm._turn_ready_next_probe_at:
        return False
    interval = float(fsm.recommendation_config.turn_start_probe_interval_seconds)
    if not getattr(getattr(fsm, "recommendation_flow", None), "box_ai", True):
        interval = min(interval, 0.35)
    fsm._turn_ready_next_probe_at = now + interval
    fsm._turn_end_last_text = ""
    fsm._turn_end_last_lines = []
    if not fsm.end_turn_button_present():
        seen = turn_end_read_preview(fsm)
        dom_hint = box_dom_text_hint(fsm)
        if dom_hint == "盒子 DOM 已有推荐文本":
            if getattr(fsm, "_turn_dom_fallback_key", None) != probe_key:
                fsm._turn_dom_fallback_key = probe_key
                fsm._turn_dom_fallback_started_at = now
            dom_wait = now - float(getattr(fsm, "_turn_dom_fallback_started_at", now) or now)
            dom_limit = (
                _DOM_FALLBACK_READY_T1_SECONDS
                if int(turn or 0) == 1
                else _DOM_FALLBACK_READY_OTHER_SECONDS
            )
            if dom_wait >= dom_limit:
                fsm.player_turn_ready_key = probe_key
                if turn is not None and int(turn) > 0:
                    fsm.manual_controller.output(
                        f"[SYS] 回合 {int(turn)} 盒子 DOM 已稳定输出推荐（跳过 OCR 误读等待），开始本轮推荐读取。"
                    )
                else:
                    fsm.manual_controller.output(
                        "[SYS] 盒子 DOM 已稳定输出推荐（跳过 OCR 误读等待），开始本轮推荐读取。"
                    )
                fsm._on_player_turn_became_ready(snapshot, probe_key)
                return True
        if dom_hint:
            seen = f"{seen}；{dom_hint}"
        # Throttle identical "waiting_turn_end_button" diagnostics within the same turn
        # so 2s polling doesn't flood battle logs (log 1st, every 10th, or on text change).
        prev_key = getattr(fsm, "_turn_end_log_key", None)
        prev_seen = getattr(fsm, "_turn_end_log_seen", None)
        count = int(getattr(fsm, "_turn_end_log_count", 0) or 0) + 1
        if prev_key != probe_key or prev_seen != seen:
            count = 1
        fsm._turn_end_log_key = probe_key
        fsm._turn_end_log_seen = seen
        fsm._turn_end_log_count = count
        if count == 1 or count % 10 == 0:
            fsm._report_automation_diagnostic(
                "waiting_turn_end_button",
                f"[SYS] 尚未检测到「结束回合」（OCR 读到：{seen}），每 {interval:g}s 复查一次。",
            )
        return False
    fsm.player_turn_ready_key = probe_key
    if turn is not None and int(turn) > 0:
        fsm.manual_controller.output(f"[SYS] 回合 {int(turn)} 已检测到「结束回合」，开始本轮推荐读取。")
    else:
        fsm.manual_controller.output("[SYS] 已检测到「结束回合」，开始本轮推荐读取。")
    fsm._on_player_turn_became_ready(snapshot, probe_key)
    return True


def ocr_confirm_button_present(fsm) -> bool:
    try:
        import cv2
        import numpy as np
        from PIL import ImageGrab
    except Exception:
        return False
    try:
        from hpc_operator.viewport.display_mapping import box_to_screen, display_mapping

        box = fsm.recommendation_config.mulligan_confirm_roi
        screen_box = box_to_screen(box, display_mapping())
        if sys.platform == "darwin":
            from hpc_operator.core.adapters.platform.macos import grab_screen_region_bgr
            img = grab_screen_region_bgr(tuple(int(v) for v in screen_box))
        else:
            with ImageGrab.grab(
                bbox=tuple(int(v) for v in screen_box), all_screens=True
            ) as shot:
                rgb = np.asarray(shot)
            img = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
        evidence = fsm.mulligan_reader.backend.recognize(
            img, f"confirm-{time.time():.3f}", "confirm"
        )
    except Exception:
        return False
    return any("确认" in line.text and line.confidence >= 0.5 for line in evidence.lines)


def log_mulligan_confirm_present(fsm) -> bool | None:
    state = fsm.log_state
    if not getattr(state, "available", False):
        return None
    if getattr(state, "is_my_mulligan_done", False):
        return False
    if getattr(state, "is_my_mulligan_input", False):
        return True
    return None


def confirm_button_present(fsm) -> bool:
    log_verdict = fsm._log_mulligan_confirm_present()
    if log_verdict is not None:
        return log_verdict
    if fsm._box_dom_mulligan_reader is not None:
        try:
            raw = fsm._box_dom_mulligan_reader.read_raw_text(
                fsm._BOX_DOM_CONFIRM_PREFER
            )
        except Exception:
            raw = ""
        if (
            raw
            and any(word in raw for word in fsm._BOX_DOM_CONFIRM_WORDS)
            and any(word in raw for word in fsm._BOX_DOM_MULLIGAN_WORDS)
        ):
            return True
        if not fsm._box_dom_ocr_fallback:
            return False
    if (
        (
            not getattr(getattr(fsm, "recommendation_flow", None), "box_ai", True)
            and getattr(getattr(fsm, "log_state", None), "available", False)
        )
        or (
            getattr(fsm, "_box_dom_dom_only", False)
            and getattr(fsm, "_box_dom_mulligan_reader", None) is not None
        )
    ) and ocr_backend_is_cold_paddle(fsm):
        return False
    return fsm._ocr_confirm_button_present()


def wait_confirm_panel_ready(fsm, timeout=None, interval=None, probe=None, sleep=None) -> bool:
    timeout = (
        fsm._MULLIGAN_PANEL_WAIT_SECONDS if timeout is None else float(timeout)
    )
    interval = (
        fsm._MULLIGAN_PANEL_POLL_SECONDS if interval is None else float(interval)
    )
    probe = fsm.confirm_button_present if probe is None else probe
    sleep = fsm.time.sleep if sleep is None else sleep
    interval = max(0.01, interval)
    attempts = max(1, int(round(timeout / interval)) + 1)
    for index in range(attempts):
        if fsm.quitting_flag:
            sys.exit(0)
        if probe():
            return True
        if index + 1 < attempts:
            sleep(interval)
    return False
