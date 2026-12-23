"""Parser and validator for external strategy `hpc.toml` manifests."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")
_VALID_MODES = frozenset({"actuate", "advise", "record"})
_VALID_TRANSPORTS = frozenset({"subprocess", "in_process", "http"})


class ManifestValidationError(ValueError):
    """Raised when `hpc.toml` is missing required fields or has invalid syntax."""


@dataclass(frozen=True)
class StrategyManifest:
    """Validated metadata parsed from a strategy package's `hpc.toml`."""

    id: str
    name: str
    version: str = "0.1.0"
    entrypoint: str = ""
    supported_formats: tuple[str, ...] = ("STANDARD",)
    modes: tuple[str, ...] = ("actuate", "advise")
    default_deck: str = ""
    deck_name: str = ""
    timeout_ms: int = 4000
    description: str = ""
    author: str = ""
    transport: str = "subprocess"
    command: tuple[str, ...] = ()
    http_url: str = ""
    root_dir: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "version": self.version,
            "entrypoint": self.entrypoint,
            "supported_formats": list(self.supported_formats),
            "modes": list(self.modes),
            "default_deck": self.default_deck,
            "deck_name": self.deck_name,
            "timeout_ms": int(self.timeout_ms),
            "description": self.description,
            "author": self.author,
            "transport": self.transport,
            "command": list(self.command),
            "http_url": self.http_url,
            "root_dir": self.root_dir,
            "extra": dict(self.extra),
        }


def load_manifest(path_or_dir: str | Path) -> StrategyManifest:
    """Load and validate `hpc.toml` from a file path or strategy root directory."""
    target = Path(path_or_dir).expanduser().resolve()
    manifest_file = target / "hpc.toml" if target.is_dir() else target
    if not manifest_file.is_file():
        raise ManifestValidationError(f"未找到策略清单文件: {manifest_file}")

    try:
        raw = tomllib.loads(manifest_file.read_text(encoding="utf-8-sig"))
    except Exception as exc:
        raise ManifestValidationError(f"解析 hpc.toml 失败: {exc}") from exc

    section = raw.get("strategy")
    if not isinstance(section, dict):
        raise ManifestValidationError("hpc.toml 必须包含 [strategy] 配置段")

    sid = str(section.get("id") or "").strip()
    if not sid or not _ID_RE.match(sid):
        raise ManifestValidationError(
            f"策略 id 无效 ({sid!r})，仅允许字母/数字/._-，长度 1-64"
        )

    name = str(section.get("name") or sid).strip()
    version = str(section.get("version") or "0.1.0").strip()
    transport = str(section.get("transport") or "subprocess").strip().lower()
    if transport not in _VALID_TRANSPORTS:
        raise ManifestValidationError(
            f"不支持的 transport={transport!r}，可选: {sorted(_VALID_TRANSPORTS)}"
        )

    entrypoint = str(section.get("entrypoint") or "").strip()
    command = tuple(str(x) for x in (section.get("command") or ()) if str(x).strip())
    http_url = str(section.get("http_url") or "").strip()

    if transport in ("subprocess", "in_process") and not entrypoint and not command:
        raise ManifestValidationError(
            "subprocess / in_process 策略必须指定 entrypoint (如 'strategy:MyStrategy') 或 command"
        )
    if transport == "http" and not http_url:
        raise ManifestValidationError("http 策略必须指定 http_url")

    formats = tuple(
        str(x).strip().upper()
        for x in (section.get("supported_formats") or ("STANDARD",))
        if str(x).strip()
    ) or ("STANDARD",)

    modes_raw = section.get("modes") or ("actuate", "advise")
    modes = tuple(str(x).strip().lower() for x in modes_raw if str(x).strip())
    invalid_modes = [m for m in modes if m not in _VALID_MODES]
    if invalid_modes:
        raise ManifestValidationError(f"不支持的 modes: {invalid_modes}")

    try:
        timeout_ms = int(section.get("timeout_ms", 4000))
    except (TypeError, ValueError) as exc:
        raise ManifestValidationError("timeout_ms 必须为整数") from exc
    timeout_ms = max(200, min(60000, timeout_ms))

    known_keys = {
        "id",
        "name",
        "version",
        "entrypoint",
        "supported_formats",
        "modes",
        "default_deck",
        "deck_name",
        "timeout_ms",
        "description",
        "author",
        "transport",
        "command",
        "http_url",
    }
    extra = {k: v for k, v in section.items() if k not in known_keys}

    return StrategyManifest(
        id=sid,
        name=name,
        version=version,
        entrypoint=entrypoint,
        supported_formats=formats,
        modes=modes or ("actuate", "advise"),
        default_deck=str(section.get("default_deck") or "").strip(),
        deck_name=str(section.get("deck_name") or "").strip(),
        timeout_ms=timeout_ms,
        description=str(section.get("description") or "").strip(),
        author=str(section.get("author") or "").strip(),
        transport=transport,
        command=command,
        http_url=http_url,
        root_dir=str(manifest_file.parent),
        extra=extra,
    )
