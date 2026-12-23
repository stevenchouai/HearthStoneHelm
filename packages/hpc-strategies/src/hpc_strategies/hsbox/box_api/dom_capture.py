"""DOM-first frame evidence with lazy screenshot fallback.

推荐/换牌优先从盒子覆盖层 DOM 拿文本，但流程仍然需要一个「帧」来做证据
新鲜度/前台/面板判定。正常 DOM 命中时这里只查窗口状态，**不抓一个像素**；
只有 DOM 不稳定并真正进入 OCR 兜底、OCR reader 请求 ROI 像素时，才调用注入的
桌面 capture 截取推荐小区域。
"""

from __future__ import annotations

import time
import uuid

from hpc_operator.core.adapters.legacy.evidence import FrameEvidence
from hpc_operator.viewport.capture.desktop_capture import (
    CaptureEnvironmentError,
    _default_process_checker,
    _default_window_reader,
    _unpack_window_reader,
)


class DomOnlyCapture:
    """DOM 优先 capture；截图只在 OCR 真正请求 ROI 时懒加载。

    类名保留以兼容现有接线/历史配置。``ocr_capture=None`` 时仍是严格纯 DOM：
    ``crop_recommendation`` 会明确报错，避免误用空白图跑 OCR。
    """

    def __init__(self, config, clock=time.time, window_reader=None,
                 process_checker=None, ocr_capture=None, roi=None):
        self.config = config
        self.clock = clock
        self.window_reader = window_reader or _default_window_reader
        self.process_checker = process_checker or _default_process_checker
        self.ocr_capture = ocr_capture
        self.roi = tuple(int(v) for v in (roi if roi is not None else config.recommendation_roi))

    def capture(self, ocr_panel_ok: bool = False) -> FrameEvidence:
        if not self.process_checker():
            raise CaptureEnvironmentError("required_process_missing")
        hwnd, foreground, client_size = _unpack_window_reader(
            self.window_reader())
        if not hwnd:
            raise CaptureEnvironmentError("hearthstone_window_missing")
        if not foreground:
            raise CaptureEnvironmentError("hearthstone_not_foreground")
        # panel_visible 在 DOM 路径由「能不能读到推荐文本」判定（reader 的双读
        # 一致闸门），这里不再用像素判红头，避免为了判面板提前截图。
        return FrameEvidence(
            frame_id=f"dom-{uuid.uuid4()}",
            captured_at=self.clock(),
            desktop_size=tuple(int(v) for v in self.config.desktop_size),
            dpi=int(getattr(self.config, "desktop_dpi", 96)),
            window_handle=int(hwnd),
            foreground=True,
            recommendation_roi=self.roi,
            exact_hash="",
            perceptual_hash="",
            panel_visible=True,
            pixels=None,
            # OCR reader 会按 client_size 补偿小窗口下的放大倍率；DOM 命中时
            # validator 也能用同一尺寸确认证据确实来自当前炉石客户区。
            client_size=(tuple(int(v) for v in client_size)
                         if client_size is not None else None),
        )

    def crop_recommendation(self, frame):
        """OCR 兜底专用：此时才截取当前推荐区域。

        正常 DOM 读取不会调用本方法。OCR 的稳定 reader 每次尝试都会请求一次
        ROI，所以这里直接复用桌面 capture 的前台/客户区检查，并只抓配置的小框。
        """
        if self.ocr_capture is None:
            raise CaptureEnvironmentError("ocr_fallback_disabled")
        if self.ocr_capture is self:
            raise CaptureEnvironmentError("ocr_fallback_recursive")
        fallback_frame = self.ocr_capture.capture(ocr_panel_ok=True)
        return self.ocr_capture.crop_recommendation(fallback_frame)


__all__ = ["DomOnlyCapture"]
