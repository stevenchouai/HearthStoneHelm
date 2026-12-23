"""Scheduled start/stop task controller for the desktop engine."""

from __future__ import annotations

import threading
import time
from datetime import datetime
from typing import Any, Optional

from hshelm_operator.perception import config as cfg_mod
from hshelm_operator.perception import hs_logging

from . import arena, automation, resident, state

RESIDENT_SCHEDULE_START_TIMEOUT_SECONDS = 600.0
RESIDENT_SCHEDULE_START_POLL_SECONDS = 0.5


def _clear_plan() -> None:
    with state.CTRL.lock:
        state.CTRL.phase = "idle"
        state.CTRL.schedule = {"start": None, "end": None}
    try:
        state.persist_schedule(None, None)
    except Exception:
        hs_logging.log_exception("控制台未捕获异常", emit_fn=state.log)


def _skip(message: str, level: str = "WARN") -> bool:
    state.log(level, message)
    _clear_plan()
    return False


def _delegate_to_resident(res_state: str) -> bool:
    state.log("SYS", f"定时启动：常驻状态为 {res_state}，交由常驻接管本次启动……")
    if res_state == "paused":
        with state.CTRL.lock:
            if state.CTRL.stopped_by == "schedule":
                state.CTRL.stopped_by = None
    resident.set_arm_pending(True)
    resident.resume()
    deadline = time.monotonic() + max(0.0, float(RESIDENT_SCHEDULE_START_TIMEOUT_SECONDS))
    while True:
        with state.CTRL.lock:
            if state.CTRL.automation_thread is not None:
                state.log("SYS", "定时评测：守护已拉起 AI 实测，继续监控结束时间。")
                return True
        current, _ = resident.window_state()
        if current in ("paused", "paused_exhausted", "error", "cancelled", "disabled"):
            return _skip(f"定时启动：常驻已转入 {current}，本次定时窗口不启动。")
        if time.monotonic() >= deadline:
            resident.set_arm_pending(False)
            resident.request_pause("定时启动超时")
            return _skip(
                f"定时评测：等待守护拉起 AI 实测超时（{RESIDENT_SCHEDULE_START_TIMEOUT_SECONDS:.0f}s），本次不启动。",
                "ERROR",
            )
        time.sleep(max(0.0, float(RESIDENT_SCHEDULE_START_POLL_SECONDS)))


def _wait_automation_thread(start_dt: datetime):
    deadline = time.monotonic() + max(0.0, float(RESIDENT_SCHEDULE_START_TIMEOUT_SECONDS))
    while True:
        with state.CTRL.lock:
            if state.CTRL.schedule.get("start") != start_dt:
                return "cancelled", None
            thread = state.CTRL.automation_thread
        if thread is not None:
            return "found", thread
        if time.monotonic() >= deadline:
            return "timeout", None
        time.sleep(max(0.0, float(RESIDENT_SCHEDULE_START_POLL_SECONDS)))


def _legacy_start() -> bool:
    ok, msg = automation.start_automation()
    if not ok:
        with state.CTRL.lock:
            state.CTRL.phase = "idle"
            state.CTRL.schedule = {"start": None, "end": None}
            state.CTRL.last_error = msg
        state.persist_schedule(None, None)
        state.log("ERROR", f"定时启动失败：{msg}")
        return False
    return True


def _start_at_window() -> bool:
    state.log("SYS", "到达计划开始时间，启动 AI 实测。")
    with state.CTRL.lock:
        running = state.CTRL.automation_thread is not None
        starting = bool(state.CTRL.starting)
    if running or starting:
        state.log("SYS", "定时评测：AI 实测已在运行/正在启动，跳过本次启动。")
        return True
    res_cfg = resident.resident_settings()
    if not bool(res_cfg.get("enabled")):
        return _legacy_start()
    cur_state, paused_reason = resident.window_state()
    if not bool(res_cfg.get("dry_run")):
        if cur_state in ("waiting_schedule", "countdown") or (
            cur_state == "paused" and str(paused_reason or "") == "schedule"
        ):
            return _delegate_to_resident(cur_state)
        if cur_state in ("paused", "paused_exhausted", "error"):
            return _skip("定时启动：常驻已暂停，本次定时窗口不启动。")
    return _legacy_start()


def _schedule_worker(start_dt: datetime, end_dt: Optional[datetime]) -> None:
    try:
        while True:
            with state.CTRL.lock:
                if state.CTRL.schedule.get("start") != start_dt:
                    return
                if datetime.now() >= start_dt:
                    break
            time.sleep(0.5)
        if not _start_at_window():
            return
        if end_dt is None:
            return
        while datetime.now() < end_dt:
            with state.CTRL.lock:
                if state.CTRL.schedule.get("start") != start_dt:
                    return
            time.sleep(0.5)
        state.log("SYS", "到达计划结束时间：等待本局对战打完再停止。")
        with state.CTRL.lock:
            state.CTRL.phase = "stopping"
            state.CTRL.stopped_by = "schedule"
        status, _ = _wait_automation_thread(start_dt)
        if status == "cancelled":
            return
        if status == "timeout":
            _clear_plan()
            state.log("WARN", "到达计划结束时间但无运行中的 AI 实测线程可停，已取消本次定时计划。")
            return
        try:
            state.CTRL.fsm.request_stop_after_game()
        except Exception as exc:
            state.log("ERROR", f"发送停止请求失败：{exc}")
        while True:
            with state.CTRL.lock:
                if state.CTRL.schedule.get("start") != start_dt:
                    return
                t = state.CTRL.automation_thread
            if t is None or not t.is_alive():
                break
            time.sleep(1)
    except Exception:
        hs_logging.log_exception("控制台未捕获异常", emit_fn=state.log)


def api_schedule(body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    if arena.is_arena_busy():
        return {"ok": False, "error": "请先停止竞技场任务，再设置定时任务。"}
    if state.CTRL.advisor is not None:
        return {"ok": False, "error": state.CLOSE_ADVISOR_ERROR}
    body = body or {}
    req_strat = str(body.get("strategy") or "").strip()
    if req_strat:
        if (state.CTRL.starting or state.CTRL.automation_thread is not None) and cfg_mod.uses_box_ai(
            req_strat
        ) != cfg_mod.uses_box_ai():
            return {"ok": False, "error": "请停止 AI 实测后再切换定时评测的策略来源。"}
        try:
            cfg_mod.save_strategy_setting(req_strat)
        except KeyError:
            return {"ok": False, "error": f"未知的训练卡组：{req_strat}"}
    if not cfg_mod.strategy_setting():
        return {"ok": False, "error": "请先选择并确认要用于定时任务的训练卡组。"}
    start_text = str(body.get("start") or "").strip()
    end_text = str(body.get("end") or "").strip()
    try:
        start_dt = datetime.fromisoformat(start_text)
    except ValueError:
        return {"ok": False, "error": "开始时间格式不正确。"}
    end_dt = None
    if end_text:
        try:
            end_dt = datetime.fromisoformat(end_text)
        except ValueError:
            return {"ok": False, "error": "结束时间格式不正确。"}
    if start_dt < datetime.now():
        return {"ok": False, "error": "开始时间不能早于当前时间。"}
    if end_dt is not None and end_dt <= start_dt:
        return {"ok": False, "error": "结束时间必须晚于开始时间。"}
    with state.CTRL.lock:
        if arena.is_arena_busy() or state.CTRL.automation_thread is not None:
            return {"ok": False, "error": "AI 实测运行中，请先停止后再设置定时评测计划。"}
        if state.CTRL.advisor is not None:
            return {"ok": False, "error": state.CLOSE_ADVISOR_ERROR}
        state.CTRL.schedule = {"start": start_dt, "end": end_dt}
        state.CTRL.phase = "waiting"
        state.CTRL.stopped_by = None
        state.CTRL.last_summary = None
    state.persist_schedule(start_dt, end_dt)
    t = threading.Thread(target=_schedule_worker, args=(start_dt, end_dt), name="hs-scheduler", daemon=True)
    state.CTRL.scheduler_thread = t
    t.start()
    state.ensure_macos_awake()
    end_desc = f"，{end_dt:%m-%d %H:%M} 结束" if end_dt else "，不设结束时间（运行至手动停止）"
    state.log("SYS", f"定时任务已设置：{start_dt:%m-%d %H:%M} 开始{end_desc}。")
    return {"ok": True, "message": "定时任务已设置，请保持本程序运行。"}


def api_cancel_schedule() -> dict[str, Any]:
    with state.CTRL.lock:
        if state.CTRL.automation_thread is not None:
            return {"ok": False, "error": "AI 实测运行中；如需停止请使用停止按钮。"}
        state.CTRL.schedule = {"start": None, "end": None}
        state.CTRL.phase = "idle"
        state.CTRL.scheduler_thread = None
    state.persist_schedule(None, None)
    state.log("SYS", "定时任务已取消。")
    return {"ok": True, "message": "定时任务已取消"}


def boot_resume_schedule() -> None:
    cfg = state.load_config()
    s, e = cfg.get("schedule_start"), cfg.get("schedule_end")
    if not s:
        return
    try:
        start_dt = datetime.fromisoformat(s)
        end_dt = datetime.fromisoformat(e) if e else None
    except Exception:
        return
    if datetime.now() < start_dt:
        with state.CTRL.lock:
            state.CTRL.schedule = {"start": start_dt, "end": end_dt}
            state.CTRL.phase = "waiting"
        t = threading.Thread(target=_schedule_worker, args=(start_dt, end_dt), name="hs-scheduler", daemon=True)
        state.CTRL.scheduler_thread = t
        t.start()
        state.log("SYS", f"恢复未完成的定时任务：{start_dt:%m-%d %H:%M} 开始。")
    else:
        state.persist_schedule(None, None)
        state.log("WARN", "上次保存的定时任务已过期，已自动取消，请在页面重新设置。")
