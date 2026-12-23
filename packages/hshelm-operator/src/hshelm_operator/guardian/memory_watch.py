# -*- coding: utf-8 -*-
"""进程内存观测：每局结束打一行 RSS，超过阈值时回收 OCR 引擎。

用户反馈「脚本运行久了占用的内存越来越多」。这里只做两件轻量的事：

1. 每局结束打一行 RSS（基线 / 峰值），让长跑趋势在日志里可见；
2. RSS 过高时给集成方一个回收回调（默认跳过），并打出回收后的读数。

纯 stdlib + 可选 psutil：psutil 不可用时所有读数返回 ``None``，调用方静默
降级，不影响对局流程。
"""

import gc
import os
import threading
import time

from hshelm_operator.perception import print_info


try:
    import psutil
except Exception:  # pragma: no cover - psutil 是可选依赖，缺了照常跑
    psutil = None

_MB = 1024.0 * 1024.0

# 阈值（MB）：整局结束时 RSS 超过回收阈值就让集成方回收 OCR 引擎；
# 回收后仍超过告警阈值，说明回收也压不下来，建议重启应用。
# 注意：Windows 下主进程常驻依赖 + PaddleOCR 基线本身可达 800~1200 MB，
# 因此回收/告警阈值同时结合基线增量（baseline + DELTA），避免常态下误触发
# 高频 reload() 导致 C++ native 堆碎片反而越回收越高。
MEMORY_RECYCLE_MB = 900
MEMORY_WARN_MB = 1400
MEMORY_MIDGAME_RECYCLE_MB = 1100
MEMORY_RECYCLE_DELTA_MB = 600
MEMORY_WARN_DELTA_MB = 900
MEMORY_WIN_HARD_RECYCLE_MB = 2200
MEMORY_WIN_HARD_RECYCLE_DELTA_MB = 1000
MEMORY_CHECK_INTERVAL_SECONDS = 60.0
MEMORY_RECYCLE_COOLDOWN_SECONDS = 600.0

# 进程内观测状态：基线 = 第一次观测到的 RSS；峰值 = 至今观测到的最大 RSS。
_baseline = None
_peak = None
_last_check_at = -1e9
_last_recycle_at = -1e9
_last_warn_at = -1e9
_lock = threading.Lock()


def _remember(rss):
    """把一次读数计入峰值（None 忽略）。"""
    global _peak
    if rss is None:
        return
    if _peak is None or rss > _peak:
        _peak = rss


def rss_mb():
    """当前进程 RSS（MB，float）；psutil 不可用或读取失败时返回 None。"""
    if psutil is None:
        return None
    try:
        return psutil.Process().memory_info().rss / _MB
    except Exception:
        return None


def baseline_mb():
    """基线 RSS（MB）：第一次调用时取当时的读数并记住，直到 ``reset()``。"""
    global _baseline
    if _baseline is None:
        current = rss_mb()
        if current is not None:
            _baseline = current
            _remember(current)
    return _baseline


def peak_mb():
    """至今观测到的最大 RSS（MB）；还没读到过任何读数时返回 None。"""
    return _peak


def reset():
    """清空基线 / 峰值（测试用；长跑进程不需要主动调用）。"""
    global _baseline, _peak, _last_check_at, _last_recycle_at, _last_warn_at
    with _lock:
        _baseline = None
        _peak = None
        _last_check_at = -1e9
        _last_recycle_at = -1e9
        _last_warn_at = -1e9


def trim_process_heap() -> bool:
    """触发 Python GC 并尝试把 C 运行时堆空闲页归还操作系统（安全降级）。"""
    try:
        gc.collect()
    except Exception:
        pass
    if os.name != "nt":
        return False
    try:
        import ctypes
        ucrt = ctypes.CDLL("ucrtbase")
        heapmin = getattr(ucrt, "_heapmin", None)
        if heapmin is not None:
            heapmin()
            return True
    except Exception:
        pass
    return False


def snapshot() -> dict:
    """返回当前内存观测快照（供状态接口/诊断用）。"""
    with _lock:
        baseline = _baseline
        peak = _peak
    return {
        "rss_mb": rss_mb(),
        "baseline_mb": baseline,
        "peak_mb": peak,
    }


def maybe_recycle(
    on_shrink=None,
    on_recycle=None,
    rss_reader=rss_mb,
    clock=time.monotonic,
    check_interval: float = MEMORY_CHECK_INTERVAL_SECONDS,
    recycle_cooldown: float = MEMORY_RECYCLE_COOLDOWN_SECONDS,
    threshold_mb: float = MEMORY_MIDGAME_RECYCLE_MB,
) -> str:
    """周期性内存护栏（默认每 60s 查一次，长跑不靠“打完一局”才回收）。

    返回值：``"skipped"`` / ``"unavailable"`` / ``"ok"`` / ``"shrunk"`` /
    ``"cooldown"`` / ``"recycled"``。所有异常均兜底，绝不打断自动化。
    """
    global _baseline, _last_check_at, _last_recycle_at, _last_warn_at
    try:
        now = float(clock())
        with _lock:
            if now - _last_check_at < float(check_interval):
                return "skipped"
            _last_check_at = now
        try:
            rss = rss_reader()
        except Exception:
            return "unavailable"
        if rss is None:
            return "unavailable"
        _remember(rss)
        if _baseline is None:
            _baseline = rss
        effective_threshold = float(threshold_mb)
        if effective_threshold == float(MEMORY_MIDGAME_RECYCLE_MB):
            effective_threshold = max(
                effective_threshold, float(_baseline) + float(MEMORY_RECYCLE_DELTA_MB)
            )
        if rss < effective_threshold:
            return "ok"

        if on_shrink is not None:
            try:
                on_shrink()
            except Exception:
                pass
            trim_process_heap()
            try:
                after = rss_reader()
            except Exception:
                after = None
            if after is not None:
                _remember(after)
                if after < effective_threshold:
                    print_info.info_print(
                        f"[SYS] 内存轻回收：RSS {rss:.0f} → {after:.0f} MB")
                    return "shrunk"
                rss = after

        # Windows 上 PaddlePaddle C++ predictor 销毁重建不会把 native 堆还给 OS，
        # 高频 mid-game reload 反而制造碎片并导致局中卡顿；仅在确实异常暴涨时重建。
        if os.name == "nt":
            win_hard_threshold = max(
                float(MEMORY_WIN_HARD_RECYCLE_MB),
                float(_baseline) + float(MEMORY_WIN_HARD_RECYCLE_DELTA_MB),
            )
            if rss < win_hard_threshold:
                return "shrunk"

        with _lock:
            if now - _last_recycle_at < float(recycle_cooldown):
                return "cooldown"
            _last_recycle_at = now

        if on_recycle is not None:
            try:
                on_recycle()
            except Exception:
                pass
        trim_process_heap()
        try:
            after = rss_reader()
        except Exception:
            after = None
        if after is not None:
            _remember(after)
            print_info.info_print(
                f"[SYS] 内存周期回收：RSS {rss:.0f} → {after:.0f} MB")
            rss = after
        effective_warn_mb = max(
            float(MEMORY_WARN_MB), float(_baseline) + float(MEMORY_WARN_DELTA_MB)
        )
        if rss >= effective_warn_mb:
            should_warn = False
            with _lock:
                if now - _last_warn_at >= float(recycle_cooldown):
                    _last_warn_at = now
                    should_warn = True
            if should_warn:
                print_info.warn_print(
                    f"[WARN] 内存占用偏高（{rss:.0f} MB），"
                    f"建议重启 HearthPilot-Client 应用释放内存")
        return "recycled"
    except Exception:
        return "unavailable"


def note_game_end(on_recycle=None, rss_reader=rss_mb):
    """每局结束调用：打一行 RSS；过高时先回收 OCR 引擎再诊断。

    - 总是打一行 ``[SYS] 内存 RSS … MB（较基线 … MB / 峰值 … MB）``；
    - RSS 超过回收阈值（且相对基线显著上涨）时调 ``on_recycle()``；
    - 回收后 RSS 仍超过告警阈值：warn 建议重启应用。

    ``rss_reader`` 可注入（默认 :func:`rss_mb`）便于测试；回收回调抛异常也
    不影响本局收尾。所有异常都在这里兜住，观测逻辑绝不能打断对局循环。
    """
    global _baseline
    try:
        try:
            rss = rss_reader()
        except Exception:
            return
        if rss is None:
            return
        _remember(rss)
        if _baseline is None:
            _baseline = rss
        baseline = _baseline
        peak = _peak if _peak is not None else rss
        print_info.info_print(
            f"[SYS] 内存 RSS {rss:.0f} MB（较基线 {rss - baseline:+.0f} MB / "
            f"峰值 {peak:.0f} MB）")
        effective_recycle_mb = max(
            float(MEMORY_RECYCLE_MB),
            float(baseline) + float(MEMORY_RECYCLE_DELTA_MB),
        )
        if os.name == "nt":
            effective_recycle_mb = max(
                effective_recycle_mb,
                float(MEMORY_WIN_HARD_RECYCLE_MB),
                float(baseline) + float(MEMORY_WIN_HARD_RECYCLE_DELTA_MB),
            )
        if rss >= effective_recycle_mb:
            if on_recycle is not None:
                try:
                    on_recycle()
                except Exception:
                    pass
            try:
                after = rss_reader()
            except Exception:
                after = None
            if after is not None:
                _remember(after)
                print_info.info_print(
                    f"[SYS] 内存回收后：RSS {rss:.0f} → {after:.0f} MB")
                rss = after
        effective_warn_mb = max(
            float(MEMORY_WARN_MB),
            float(baseline) + float(MEMORY_WARN_DELTA_MB),
        )
        if rss >= effective_warn_mb:
            print_info.warn_print(
                f"[WARN] 内存占用偏高（{rss:.0f} MB），"
                f"建议重启 HearthPilot-Client 应用释放内存")
    except Exception:
        # 观测 / 日志失败一律不外溢：每局收尾不能被内存观测打断。
        pass
