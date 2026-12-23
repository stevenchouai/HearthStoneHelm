"""Lazy PaddleOCR boundary with normalized evidence output."""

import cv2
import gc
import importlib.machinery
import importlib.util
import os
from pathlib import Path
import sys
import threading
import time

from hshelm_operator.actuator.recommendation_config import RecommendationConfig
from hshelm_strategies.hsbox.ocr import status as ocr_status
from hshelm_operator.core.adapters.legacy.evidence import OcrEvidence, OcrLine

from hshelm_operator.perception.config import OCR_MODEL_ROOT


class OcrUnavailableError(RuntimeError):
    pass


_SHARED_OCR_LOCK = threading.Lock()
_SHARED_OCR_ADAPTER: "PaddleOcrAdapter | None" = None


def get_shared_ocr_adapter() -> "PaddleOcrAdapter":
    """Return a process-wide shared PaddleOcrAdapter so ROI calibration and FSM never load duplicate models."""
    global _SHARED_OCR_ADAPTER
    adapter = _SHARED_OCR_ADAPTER
    if adapter is not None:
        return adapter
    with _SHARED_OCR_LOCK:
        if _SHARED_OCR_ADAPTER is None:
            _SHARED_OCR_ADAPTER = PaddleOcrAdapter()
        return _SHARED_OCR_ADAPTER


def _recommended_threads() -> int:
    """按机器实际情况推荐 OpenMP/MKL 线程数。

    必须为炉石传说、网易盒子与桌面客户端预留至少 2 个逻辑核（例如 6 核 6 线程的
    i5-9600KF 若开满 6 线程，OpenMP 忙等会与炉石/盒子激烈抢核，导致单帧 OCR 暴涨至
    15~28s 并拖慢 /api/status 与停止指令）。高核数机器仍受 ocr_thread_max 约束，
    避免 per-thread 缓冲池成倍吃内存。
    """
    cfg = RecommendationConfig()
    minimum = max(1, int(getattr(cfg, "ocr_thread_min", 4) or 4))
    maximum = max(minimum, int(getattr(cfg, "ocr_thread_max", 6) or 6))
    logical = os.cpu_count() or 0
    physical = None
    try:
        import psutil

        physical = psutil.cpu_count(logical=False)
        if not logical:
            logical = psutil.cpu_count(logical=True) or 0
    except Exception:
        pass
    if logical and logical <= 8:
        # 6 核 6 线程等无超线程或低逻辑核 CPU：至多占用半数~总核-2（最低 2 核），避免卡死游戏与 RPC
        headroom = 3 if (physical and physical == logical and logical <= 6) else max(2, logical - 2)
        return max(1, min(maximum, headroom))
    if physical:
        return max(minimum, min(maximum, int(physical)))
    logical = logical or minimum
    return max(minimum, min(maximum, logical // 2))


def _external_click_module():
    """Load PyPI's click package instead of this project's click.py."""
    from hshelm_strategies.paths import resolve_runtime_root
    project_root = os.path.normcase(str(resolve_runtime_root()))
    search_path = [
        entry for entry in sys.path
        if entry and os.path.normcase(os.path.abspath(entry)) != project_root
    ]
    spec = importlib.machinery.PathFinder.find_spec("click", search_path)
    if spec is None or spec.loader is None or not spec.origin:
        raise OcrUnavailableError("external click package not found")
    module = importlib.util.module_from_spec(spec)
    previous = sys.modules.get("click")
    sys.modules["click"] = module
    try:
        spec.loader.exec_module(module)
    finally:
        if previous is not None:
            sys.modules["click"] = previous
        else:
            sys.modules.pop("click", None)
    return module


class PaddleOcrAdapter:
    name = "apple_vision" if sys.platform == "darwin" else "paddleocr"

    def __init__(self, engine=None, clock=time.time, engine_factory=None,
                 model_root=None, shrink_every=None, auto_memory_guard=True):
        self.engine = engine
        self.clock = clock
        self.engine_factory = engine_factory
        self._use_apple_vision = (
            sys.platform == "darwin" and engine is None and engine_factory is None
        )
        if self._use_apple_vision:
            self.name = "apple_vision"
        else:
            self.name = "paddleocr"
        self._lock = threading.RLock()
        self._warmup_thread = None
        self._recognize_count = 0
        if shrink_every is None:
            try:
                shrink_every = int(os.environ.get("HS_OCR_SHRINK_EVERY", "16"))
            except (TypeError, ValueError):
                shrink_every = 16
        self._shrink_every = max(0, int(shrink_every))
        self._auto_memory_guard = bool(auto_memory_guard)
        # 每次 OCR 的输入图按顺序存盘（会话子目录，便于调试查看到底
        # 识别了多大的图）。优先级：
        #   1. 环境变量 OCR_FRAME_DIR
        #   2. config.ocr_frame_dump_dir（可清空关闭）
        frame_root = os.environ.get(
            "OCR_FRAME_DIR", RecommendationConfig().ocr_frame_dump_dir)
        self._frame_counter = 0
        self._frame_dir = None
        if frame_root and frame_root != "0":
            run_dir = Path(frame_root) / time.strftime("run_%H%M%S")
            run_dir.mkdir(parents=True, exist_ok=True)
            self._frame_dir = run_dir
            print(f"[OCR] 本会话自动保存截图: {run_dir}")
        default_root = Path(OCR_MODEL_ROOT)
        self.model_root = Path(model_root or default_root).resolve()

    def load(self):
        with self._lock:
            if self._use_apple_vision:
                return self
            if self.engine is not None:
                return self
            project_click = sys.modules.get("click")
            click_replaced = False
            try:
                # Multi-threaded OpenMP inference (measured 4.5x faster than the
                # single-threaded default on a 16-core machine). Threads adapt to
                # the machine's physical core count (clamped by ocr_thread_min/max);
                # use setdefault so an explicit user override still wins.
                threads = str(_recommended_threads())
                os.environ.setdefault("OMP_NUM_THREADS", threads)
                os.environ.setdefault("MKL_NUM_THREADS", threads)
                try:
                    cpu_threads = max(
                        1, int(os.environ.get("OMP_NUM_THREADS") or threads))
                except (TypeError, ValueError):
                    cpu_threads = max(1, int(threads))
                print(f"[OCR] 推理线程 OMP={os.environ['OMP_NUM_THREADS']}")
                if self.engine_factory is None:
                    # PaddlePaddle may import httpx, whose CLI accesses
                    # click.command.  Keep PyPI click installed throughout both
                    # the lazy import and engine construction; this project also
                    # has a click.py which must not leak into that dependency.
                    external_click = _external_click_module()
                    sys.modules["click"] = external_click
                    click_replaced = True
                    # Windows Paddle and PyTorch both ship OpenMP DLLs. If the
                    # optional engine is installed, load PyTorch before Paddle.
                    if sys.platform == "win32":
                        try:
                            import torch  # noqa: F401
                        except ImportError:
                            pass
                    from paddleocr import PaddleOCR
                    self.engine_factory = PaddleOCR
                self.model_root.mkdir(parents=True, exist_ok=True)
                self.engine = self.engine_factory(
                    use_angle_cls=False, lang="ch", show_log=False,
                    cpu_threads=cpu_threads, enable_mkldnn=False,
                    det_model_dir=str(self.model_root / "det_ch_ppocrv4"),
                    rec_model_dir=str(self.model_root / "rec_ch_ppocrv4"),
                    cls_model_dir=str(self.model_root / "cls_ch_mobile_v2"),
                )
            except Exception as exc:
                raise OcrUnavailableError(
                    f"PaddleOCR unavailable: {type(exc).__name__}: {exc}") from exc
            finally:
                if click_replaced:
                    if project_click is not None:
                        sys.modules["click"] = project_click
                    else:
                        sys.modules.pop("click", None)
            return self

    def is_ready(self) -> bool:
        """Non-blocking check: True when Apple Vision is active or PaddleOCR engine is loaded."""
        return bool(self._use_apple_vision or self.engine is not None)

    def is_warming_up(self) -> bool:
        """Non-blocking check: True while background warmup thread is still loading PaddleOCR."""
        if self._use_apple_vision or self.engine is not None:
            return False
        t = self._warmup_thread
        return bool(t is not None and t.is_alive())

    def warmup_async(self) -> bool:
        """Start loading PaddleOCR in a background thread so Turn 1/2 never stalls ~35-44s."""
        if self._use_apple_vision or self.engine is not None:
            return False
        with self._lock:
            if self.engine is not None:
                return False
            existing = self._warmup_thread
            if existing is not None and existing.is_alive():
                return False

            def _run():
                try:
                    self.load()
                except Exception:
                    pass

            thread = threading.Thread(
                target=_run, name="hs-paddle-warmup", daemon=True
            )
            self._warmup_thread = thread
            thread.start()
            return True

    def shrink_memory(self) -> int:
        """收缩 Paddle predictor 内部临时张量与内存池（不销毁引擎）。"""
        with self._lock:
            engine = self.engine
            if engine is None:
                return 0
            shrunk = 0
            for attr in ("text_detector", "text_recognizer", "text_classifier"):
                component = getattr(engine, attr, None)
                if component is None:
                    continue
                predictor = getattr(component, "predictor", None)
                if predictor is None:
                    continue
                called = False
                for method_name in ("clear_intermediate_tensor",
                                    "try_shrink_memory"):
                    fn = getattr(predictor, method_name, None)
                    if callable(fn):
                        try:
                            fn()
                            called = True
                        except Exception:
                            pass
                if called:
                    shrunk += 1
            return shrunk

    def reload(self):
        """丢弃已加载的 OCR 引擎，下次 ``recognize()`` 重新 ``load()``。

        用途是**跨局回收 OCR 引擎占用的内存**：PaddleOCR 的模型权重与推理
        缓冲常驻，长跑时按需重建能把这部分交还系统。测试里注入引擎
        （``engine=...``）的场景同样适用：置空后下一次识别仍走 ``load()``
        的注入/重建路径，不会复用旧引擎。
        """
        with self._lock:
            self.shrink_memory()
            engine = self.engine
            if engine is not None:
                for attr in ("text_detector", "text_recognizer",
                             "text_classifier"):
                    component = getattr(engine, attr, None)
                    if component is not None:
                        try:
                            component.predictor = None
                        except Exception:
                            pass
                    try:
                        setattr(engine, attr, None)
                    except Exception:
                        pass
            self.engine = None
            gc.collect()
            return self

    def recognize(self, image, frame_id, preprocessing):
        started = time.perf_counter()
        if self._use_apple_vision:
            from hshelm_operator.core.adapters.platform.macos import vision_ocr_lines
            try:
                raw_vision = vision_ocr_lines(image)
            except Exception as exc:
                raise OcrUnavailableError(
                    f"Apple Vision OCR failed: {type(exc).__name__}: {exc}") from exc
            lines = [
                OcrLine(str(text).strip(), float(conf), tuple((float(x), float(y)) for x, y in quad))
                for text, conf, quad in raw_vision
            ]
        else:
            with self._lock:
                self.load()
                try:
                    raw = self.engine.ocr(image, cls=False)
                except Exception as exc:
                    raise OcrUnavailableError(
                        f"PaddleOCR recognition failed: {type(exc).__name__}: {exc}") from exc
                finally:
                    self._recognize_count += 1
                    if (self._shrink_every > 0
                            and self._recognize_count % self._shrink_every == 0):
                        self.shrink_memory()
            lines = []
            for page in raw or []:
                for item in page or []:
                    box, pair = item
                    text, confidence = pair
                    lines.append(OcrLine(
                        str(text).strip(), float(confidence),
                        tuple((float(x), float(y)) for x, y in box)))
        lines.sort(key=lambda item: min(
            (point[1] for point in item.box), default=0.0))
        normalized = "\n".join(line.text for line in lines if line.text)
        confidence = min((line.confidence for line in lines), default=0.0)
        height, width = image.shape[:2] if image is not None else (0, 0)
        if preprocessing not in ("turn_end", "confirm") or os.environ.get("HS_VERBOSE_OCR") == "1":
            print(f"[OCR] 图 {width}x{height} 行 {len(lines)} 置信 {confidence:.2f} "
                  f"耗时 {(time.perf_counter() - started) * 1000:.0f}ms "
                  f"({preprocessing})")
        # 旁路记录给浮窗「OCR 扫描」框（用户 2026-10-31 要求：日志里只有“行 2
        # 置信 0.91”，看不出到底读到了什么）。记录失败绝不影响识别本身。
        try:
            ocr_status.record(
                preprocessing, (width, height),
                [(line.text, line.confidence) for line in lines],
                elapsed_ms=(time.perf_counter() - started) * 1000.0)
        except Exception:
            pass
        if self._frame_dir is not None:
            self._frame_counter += 1
            safe_name = str(preprocessing or "frame").replace("/", "_")
            cv2.imwrite(
                str(self._frame_dir / f"{self._frame_counter:03d}_{safe_name}.png"),
                image)
        if self._auto_memory_guard:
            try:
                from hshelm_operator.guardian import memory_watch
                memory_watch.maybe_recycle(
                    on_shrink=self.shrink_memory,
                    on_recycle=self.reload,
                )
            except Exception:
                pass
        return OcrEvidence(
            frame_id, self.clock(), tuple(lines), normalized, confidence,
            self.name, preprocessing)

