"""SHA-256 C# source fingerprint detector & automatic `dotnet build` guard."""

from __future__ import annotations

import hashlib
import json
import subprocess
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Optional

from .paths import resolve_dotnet_cli

_SOURCE_SUFFIXES = {".cs", ".csproj", ".props", ".targets", ".sln"}
_IGNORED_PARTS = {"bin", "obj", ".git", ".vs", "checkpoints", "logs"}


@dataclass
class DllGuardStatus:
    source_root: str
    dll_path: str
    source_fingerprint: str
    recorded_fingerprint: str
    dll_exists: bool
    is_stale: bool
    rebuilt: bool
    rebuild_ok: bool
    message: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def compute_csharp_source_fingerprint(source_roots: list[Path] | Path) -> tuple[str, float]:
    roots = [source_roots] if isinstance(source_roots, Path) else list(source_roots)
    entries: list[tuple[str, Path]] = []
    for root in roots:
        resolved = root.expanduser().resolve()
        if not resolved.is_dir():
            continue
        for p in resolved.rglob("*"):
            if not p.is_file() or p.suffix.lower() not in _SOURCE_SUFFIXES:
                continue
            rel_parts = set(p.relative_to(resolved).parts)
            if rel_parts & _IGNORED_PARTS:
                continue
            entries.append((f"{resolved.name}/{p.relative_to(resolved).as_posix()}", p))
    entries.sort(key=lambda item: item[0])
    if not entries:
        return "", 0.0

    hasher = hashlib.sha256()
    latest_mtime = 0.0
    for key, f in entries:
        hasher.update(key.encode("utf-8"))
        hasher.update(b"\x00")
        hasher.update(hashlib.sha256(f.read_bytes()).digest())
        hasher.update(b"\n")
        latest_mtime = max(latest_mtime, f.stat().st_mtime)
    return hasher.hexdigest(), latest_mtime


def check_and_rebuild_dotnet_project(
    *,
    csproj_path: str | Path,
    dll_path: str | Path,
    source_roots: list[Path],
    extra_build_args: Optional[list[str]] = None,
    auto_rebuild: bool = True,
    run_cmd: Optional[Callable[[list[str], Path], tuple[int, str]]] = None,
) -> DllGuardStatus:
    csproj = Path(csproj_path).expanduser().resolve()
    dll = Path(dll_path).expanduser().resolve()
    marker = dll.parent / f".hpc_fp_{dll.stem}.json"

    src_fp, latest_mtime = compute_csharp_source_fingerprint(source_roots)
    recorded_fp = ""
    if marker.is_file():
        try:
            recorded_fp = str(json.loads(marker.read_text(encoding="utf-8")).get("source_fingerprint") or "")
        except Exception:
            recorded_fp = ""

    dll_exists = dll.is_file()
    dll_mtime = dll.stat().st_mtime if dll_exists else 0.0
    is_stale = (
        not dll_exists
        or (bool(recorded_fp) and recorded_fp != src_fp)
        or (not recorded_fp and latest_mtime > dll_mtime + 0.5)
    )

    if not is_stale:
        if not recorded_fp and dll_exists and src_fp:
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text(
                json.dumps({"source_fingerprint": src_fp, "verified_at": time.time()}, indent=2) + "\n",
                encoding="utf-8",
            )
        return DllGuardStatus(
            source_root=str(csproj.parent),
            dll_path=str(dll),
            source_fingerprint=src_fp,
            recorded_fingerprint=recorded_fp or src_fp,
            dll_exists=True,
            is_stale=False,
            rebuilt=False,
            rebuild_ok=True,
            message=f"{dll.name} 与 C# 源码指纹一致",
        )

    if not auto_rebuild:
        return DllGuardStatus(
            source_root=str(csproj.parent),
            dll_path=str(dll),
            source_fingerprint=src_fp,
            recorded_fingerprint=recorded_fp,
            dll_exists=dll_exists,
            is_stale=True,
            rebuilt=False,
            rebuild_ok=False,
            message=f"检测到 C# 源码变化，{dll.name} 已过期",
        )

    if not csproj.is_file():
        return DllGuardStatus(
            source_root=str(csproj.parent),
            dll_path=str(dll),
            source_fingerprint=src_fp,
            recorded_fingerprint=recorded_fp,
            dll_exists=dll_exists,
            is_stale=True,
            rebuilt=False,
            rebuild_ok=False,
            message=f"未找到工程文件: {csproj}",
        )

    dotnet = resolve_dotnet_cli()
    if run_cmd is None and not dotnet:
        return DllGuardStatus(
            source_root=str(csproj.parent),
            dll_path=str(dll),
            source_fingerprint=src_fp,
            recorded_fingerprint=recorded_fp,
            dll_exists=dll_exists,
            is_stale=True,
            rebuilt=False,
            rebuild_ok=False,
            message="本机未检测到 dotnet SDK，无法编译 C# 模拟器",
        )

    cmd = [dotnet or "dotnet", "build", str(csproj), "-c", "Release", *(extra_build_args or ())]
    if run_cmd is not None:
        rc, out = run_cmd(cmd, csproj.parent)
    else:
        proc = subprocess.run(
            cmd,
            cwd=str(csproj.parent),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        rc = proc.returncode
        out = (proc.stdout or "") + "\n" + (proc.stderr or "")

    rebuild_ok = rc == 0 and dll.is_file()
    if rebuild_ok and src_fp:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(
            json.dumps({"source_fingerprint": src_fp, "rebuilt_at": time.time()}, indent=2) + "\n",
            encoding="utf-8",
        )

    return DllGuardStatus(
        source_root=str(csproj.parent),
        dll_path=str(dll),
        source_fingerprint=src_fp,
        recorded_fingerprint=src_fp if rebuild_ok else recorded_fp,
        dll_exists=dll.is_file(),
        is_stale=not rebuild_ok,
        rebuilt=True,
        rebuild_ok=rebuild_ok,
        message=f"已自动编译最新 {dll.name}" if rebuild_ok else f"dotnet build 失败: {out.strip()[-500:]}",
    )


def check_and_rebuild_experiment_dll(
    hearthpilot_dir: str | Path,
    *,
    auto_rebuild: bool = True,
    run_cmd: Optional[Callable[[list[str], Path], tuple[int, str]]] = None,
) -> DllGuardStatus:
    root = Path(hearthpilot_dir).expanduser().resolve()
    csproj = root / "exp" / "Experiment.csproj"
    dll = root / "exp" / "bin" / "Release" / "net10.0" / "Experiment.dll"
    return check_and_rebuild_dotnet_project(
        csproj_path=csproj,
        dll_path=dll,
        source_roots=[root / "exp", root / "fasterstone"],
        auto_rebuild=auto_rebuild,
        run_cmd=run_cmd,
    )
