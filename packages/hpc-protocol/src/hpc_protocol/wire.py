"""BOM-safe strict UTF-8 JSON-Lines wire helpers for cross-process communication."""

from __future__ import annotations

import json
import os
from typing import Any, Optional, TextIO

UTF8_BOM = "\ufeff"


def utf8_subprocess_env(base_env: Optional[dict[str, str]] = None) -> dict[str, str]:
    """Return a subprocess environment forcing UTF-8 stdio (prevents Windows CP936/GBK errors)."""
    env = dict(os.environ if base_env is None else base_env)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def strip_utf8_bom(line: str) -> str:
    """Strip any leading UTF-8 BOM emitted by .NET or Windows hosts."""
    if line.startswith(UTF8_BOM):
        return line[1:]
    return line


def encode_message(payload: dict[str, Any]) -> str:
    """Encode a dict into one single-line UTF-8 JSON-Lines frame ending with `\\n`."""
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"


def decode_message(line: str) -> dict[str, Any]:
    """Decode one JSON-Lines string (stripping UTF-8 BOM and surrounding whitespace)."""
    cleaned = strip_utf8_bom(line).strip()
    if not cleaned:
        raise ValueError("Empty JSON-Lines frame")
    parsed = json.loads(cleaned)
    if not isinstance(parsed, dict):
        raise ValueError(f"Expected JSON object frame, got {type(parsed).__name__}")
    return parsed


def write_jsonl_line(stream: TextIO, payload: dict[str, Any]) -> None:
    """Write and flush one JSON-Lines frame to `stream`."""
    stream.write(encode_message(payload))
    stream.flush()


def read_jsonl_line(stream: TextIO) -> Optional[dict[str, Any]]:
    """Read next non-empty JSON-Lines frame from `stream`, or None on EOF."""
    while True:
        raw = stream.readline()
        if raw == "":
            return None
        cleaned = strip_utf8_bom(raw).strip()
        if not cleaned:
            continue
        return decode_message(cleaned)
