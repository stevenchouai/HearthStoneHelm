from __future__ import annotations

import io
import json
import os
import zipfile
from pathlib import Path
from typing import Any, Optional

PORTABLE_MANIFEST_FILENAME = "portable_model.json"
PORTABLE_FORMAT_VERSION = "hpc.portable_autostone.v1"


def is_portable_model_path(path: str | Path | None) -> bool:
    """Return True if `path` points to an unpacked portable model dir/manifest or a portable `.zip`."""
    if not path:
        return False
    p = Path(path)
    if p.is_dir():
        return (p / PORTABLE_MANIFEST_FILENAME).is_file()
    if p.name == PORTABLE_MANIFEST_FILENAME and p.is_file():
        return True
    if p.is_file() and p.suffix.lower() == ".zip":
        try:
            with zipfile.ZipFile(p, "r") as zf:
                return _find_manifest_member(zf) is not None
        except Exception:
            return False
    return False


def is_portable_zip_bytes(raw_bytes: bytes) -> bool:
    """Inspect in-memory ZIP bytes to check if they contain a portable model manifest."""
    if not raw_bytes or len(raw_bytes) < 22:
        return False
    try:
        with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zf:
            return _find_manifest_member(zf) is not None
    except Exception:
        return False


def _find_manifest_member(zf: zipfile.ZipFile) -> Optional[str]:
    names = zf.namelist()
    if PORTABLE_MANIFEST_FILENAME in names:
        return PORTABLE_MANIFEST_FILENAME
    for name in names:
        if Path(name).name == PORTABLE_MANIFEST_FILENAME and not Path(name).name.startswith("."):
            return name
    return None


def read_portable_manifest(path: str | Path) -> dict[str, Any]:
    """Read `portable_model.json` from a directory, manifest file, or `.zip` bundle."""
    p = Path(path)
    if p.is_dir():
        p = p / PORTABLE_MANIFEST_FILENAME
    if p.name == PORTABLE_MANIFEST_FILENAME and p.is_file():
        data = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("format") != PORTABLE_FORMAT_VERSION:
            raise ValueError(f"便携模型清单格式无效：{p}")
        return data
    if p.is_file() and p.suffix.lower() == ".zip":
        with zipfile.ZipFile(p, "r") as zf:
            member = _find_manifest_member(zf)
            if not member:
                raise ValueError(f"压缩包内未找到 {PORTABLE_MANIFEST_FILENAME}")
            data = json.loads(zf.read(member).decode("utf-8"))
            if not isinstance(data, dict) or data.get("format") != PORTABLE_FORMAT_VERSION:
                raise ValueError(f"便携模型清单格式无效：{p}")
            return data
    raise FileNotFoundError(f"未找到便携模型：{path}")


EVENT_PREFIX = "__HP_EVENT__"
RESUME_STATE_FILENAME = "resume_state.json"
OPTIMIZER_STATE_FILENAME = "optimizer.pt"


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)
