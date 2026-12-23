# -*- coding: utf-8 -*-
"""盒子 CEF DevTools 读 DOM 文本与全局结构化上下文（R20+）。

对外入口：
  * :class:`src.box_api.reader.BoxApiRecommendationReader`：DOM 优先、失败回退 OCR（懒加载，避免纯数据模块被迫引入 cv2）；
  * :class:`src.box_api.reader.BoxDomSource`：单次 DOM 读取；
  * :mod:`src.box_api.global_context`：全局盒子结构化信息（战网号、段位、初始卡表、牌库、坟场、对手、胜率、环境梯队）；
  * :func:`src.box_api.dom_text.clean_dom_text`：DOM 文本清洗；
  * :func:`src.box_api.devtools.list_pages` 与 :class:`~src.box_api.devtools.DevToolsSocket`：最小 CDP 客户端。
"""

from __future__ import annotations

from hpc_strategies.hsbox.box_api.devtools import (
    BOX_META_EXPRESSION,
    DEFAULT_EXPRESSION,
    DEFAULT_PORT,
    TRACKER_STATE_EXPRESSION,
    DevToolsError,
    DevToolsSocket,
    list_pages,
)
from hpc_strategies.hsbox.box_api.dom_text import clean_dom_text
from hpc_strategies.hsbox.box_api.global_context import (
    clear_global_box_context,
    collect_global_box_context,
    get_global_box_context,
    summarize_global_box_context,
    update_global_box_context,
)


def __getattr__(name: str):
    if name in ("BoxApiRecommendationReader", "BoxDomSource"):
        from hpc_strategies.hsbox.box_api.reader import BoxApiRecommendationReader, BoxDomSource

        return (
            BoxApiRecommendationReader
            if name == "BoxApiRecommendationReader"
            else BoxDomSource
        )
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "BOX_META_EXPRESSION",
    "DEFAULT_EXPRESSION",
    "TRACKER_STATE_EXPRESSION",
    "DEFAULT_PORT",
    "DevToolsError",
    "DevToolsSocket",
    "BoxApiRecommendationReader",
    "BoxDomSource",
    "clean_dom_text",
    "list_pages",
    "clear_global_box_context",
    "collect_global_box_context",
    "get_global_box_context",
    "summarize_global_box_context",
    "update_global_box_context",
]
