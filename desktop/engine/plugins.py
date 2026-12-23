"""External strategy plugin endpoints for the desktop engine (local dir / zip / remote HTTP)."""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any, Optional

from hpc_operator.perception.config import save_strategy_setting
from hpc_operator.runtime import sdk_host


def api_plugins_overview() -> dict[str, Any]:
    return sdk_host.plugins_overview_payload()


def api_plugins_mount_dir(body: Optional[dict[str, Any]] = None) -> tuple[dict[str, Any], int]:
    body = body or {}
    dir_path = str(body.get("path") or "").strip()
    if not dir_path:
        return {"ok": False, "error": "请提供包含 hpc.toml 的策略目录路径"}, 400
    try:
        rec = sdk_host.get_plugin_registry().mount_local_dir(dir_path)
        if body.get("activate"):
            save_strategy_setting(rec.key)
        overview = api_plugins_overview()
        overview["plugin"] = rec.to_dict()
        overview["message"] = f"已挂载外部策略「{rec.name}」（子进程隔离运行）"
        return overview, 200
    except Exception as exc:
        return {"ok": False, "error": str(exc)}, 400


def api_plugins_import_zip(
    body: Optional[dict[str, Any]] = None,
    *,
    raw_bytes: Optional[bytes] = None,
) -> tuple[dict[str, Any], int]:
    body = body or {}
    filename = str(body.get("filename") or "strategy.zip")
    file_path = str(body.get("file_path") or "").strip()
    if raw_bytes is None and file_path:
        p = Path(file_path).expanduser()
        if not p.is_file():
            return {"ok": False, "error": f"压缩包文件不存在：{file_path}"}, 400
        if p.stat().st_size > 256 * 1024 * 1024:
            return {"ok": False, "error": "压缩包超过 256MB 限制"}, 400
        filename = filename or p.name
        try:
            rec = sdk_host.get_plugin_registry().import_zip_package(p)
            if body.get("activate"):
                save_strategy_setting(rec.key)
            overview = api_plugins_overview()
            overview["plugin"] = rec.to_dict()
            overview["message"] = f"已安全导入并挂载策略包「{rec.name}」"
            return overview, 200
        except Exception as exc:
            return {"ok": False, "error": str(exc)}, 400

    if raw_bytes is None:
        b64 = str(body.get("content_base64") or "").strip()
        if not b64:
            return {"ok": False, "error": "缺少压缩包内容或本地路径"}, 400
        try:
            raw_bytes = base64.b64decode(b64)
        except Exception as exc:
            return {"ok": False, "error": f"Base64 解码失败: {exc}"}, 400
    try:
        rec = sdk_host.import_zip_bytes(filename, raw_bytes)
        if body.get("activate"):
            save_strategy_setting(rec.key)
        overview = api_plugins_overview()
        overview["plugin"] = rec.to_dict()
        overview["message"] = f"已安全导入并挂载策略包「{rec.name}」"
        return overview, 200
    except Exception as exc:
        return {"ok": False, "error": str(exc)}, 400


def api_plugins_mount_http(body: Optional[dict[str, Any]] = None) -> tuple[dict[str, Any], int]:
    body = body or {}
    try:
        rec = sdk_host.get_plugin_registry().mount_remote_http(
            strategy_id=str(body.get("id") or ""),
            name=str(body.get("name") or ""),
            url=str(body.get("url") or ""),
            timeout_ms=int(body.get("timeout_ms") or 4000),
            deck_name=str(body.get("deck_name") or ""),
            deck_code=str(body.get("deck_code") or ""),
        )
        if body.get("activate"):
            save_strategy_setting(rec.key)
        overview = api_plugins_overview()
        overview["plugin"] = rec.to_dict()
        overview["message"] = f"已挂载远程 HTTP 策略「{rec.name}」"
        return overview, 200
    except Exception as exc:
        return {"ok": False, "error": str(exc)}, 400


def api_plugins_reload(body: Optional[dict[str, Any]] = None) -> tuple[dict[str, Any], int]:
    key = str((body or {}).get("key") or "").strip()
    if not key:
        return {"ok": False, "error": "缺少策略 key"}, 400
    try:
        rec = sdk_host.get_plugin_registry().reload_plugin(key)
        return {"ok": True, "plugin": rec.to_dict(), "message": f"已热重载外部策略「{rec.name}」"}, 200
    except Exception as exc:
        return {"ok": False, "error": str(exc)}, 400


def api_plugins_remove(body: Optional[dict[str, Any]] = None) -> tuple[dict[str, Any], int]:
    body = body or {}
    key = str(body.get("key") or "").strip()
    if not key:
        return {"ok": False, "error": "缺少策略 key"}, 400
    removed = sdk_host.get_plugin_registry().remove_plugin(
        key, delete_files=bool(body.get("delete_files", True))
    )
    if not removed:
        return {"ok": False, "error": f"未找到已挂载策略: {key}"}, 404
    overview = api_plugins_overview()
    overview["message"] = f"已卸载外部策略 {key}"
    return overview, 200
