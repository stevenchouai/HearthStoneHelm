#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""项目版本号的**唯一来源**：网页控制台、日志浮窗、CLI 都从这里取。"""

from __future__ import annotations

from pathlib import Path

#: ASCII 协议标识（供 HTTP BaseHTTPRequestHandler `Server:` 响应头使用，必须纯 ASCII 以满足 latin-1 规范）。
NAME = "HearthPilot-Client"

#: 面向界面展示的品牌名。
DISPLAY_NAME = "HearthPilot-Client"

#: 版本号 = 发布日期，格式 ``YYYY.MM.DD``。
VERSION = "2026.12.19"

from hshelm_operator.paths import resolve_runtime_dir as _resolve_runtime_dir
ROOT = _resolve_runtime_dir()


def version_label() -> str:
    """界面上的版本串，例如 ``v2026.12.16``。"""
    return f"v{VERSION}"


def version_info() -> dict:
    """给 HTTP 接口/CLI 用的结构化版本信息。"""
    return {
        "name": NAME,
        "display_name": DISPLAY_NAME,
        "version": VERSION,
        "label": version_label(),
    }
