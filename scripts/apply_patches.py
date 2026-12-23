#!/usr/bin/env python3
"""Idempotent patch-queue manager for upstream submodules (e.g. `HearthPilot/`).

Usage:
    python3 scripts/apply_patches.py apply
    python3 scripts/apply_patches.py status
    python3 scripts/apply_patches.py reset
    python3 scripts/apply_patches.py export --name fix-something
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

DEFAULT_REPO_ROOT = Path(__file__).resolve().parent.parent


def _run_git(cwd: Path, args: list[str], *, check: bool = False) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=check,
    )


def _load_target_config(repo_root: Path, target: str) -> tuple[Path, Path]:
    upstream_file = repo_root / "UPSTREAM.json"
    if upstream_file.is_file():
        data = json.loads(upstream_file.read_text(encoding="utf-8"))
        entry = (data.get("upstreams") or {}).get(target)
        if isinstance(entry, dict):
            target_dir = repo_root / str(entry.get("dir") or target)
            patches_dir = repo_root / str(entry.get("patches_dir") or f"patches/{target}")
            return target_dir, patches_dir
    return repo_root / target, repo_root / "patches" / target


def list_patch_files(patches_dir: Path) -> list[Path]:
    if not patches_dir.is_dir():
        return []
    return sorted(p for p in patches_dir.iterdir() if p.is_file() and p.suffix == ".patch")


def _patch_state(target_dir: Path, patch_file: Path) -> str:
    rev = _run_git(target_dir, ["apply", "--reverse", "--check", str(patch_file)])
    if rev.returncode == 0:
        return "applied"
    fwd = _run_git(target_dir, ["apply", "--check", str(patch_file)])
    if fwd.returncode == 0:
        return "pending"
    fwd_3way = _run_git(target_dir, ["apply", "--3way", "--check", str(patch_file)])
    if fwd_3way.returncode == 0:
        return "pending-3way"
    return "conflict"


def apply_target(repo_root: Path, target: str = "HearthPilot") -> dict[str, Any]:
    target_dir, patches_dir = _load_target_config(repo_root, target)
    if not target_dir.is_dir():
        raise FileNotFoundError(
            f"Submodule directory not found: {target_dir}. "
            "Run `git submodule update --init --recursive` first."
        )

    patches = list_patch_files(patches_dir)
    results: list[dict[str, str]] = []
    if not patches:
        return {
            "ok": True,
            "target": target,
            "target_dir": str(target_dir),
            "patches_dir": str(patches_dir),
            "applied": [],
            "skipped": [],
            "failed": [],
            "results": results,
        }

    applied: list[str] = []
    skipped: list[str] = []
    failed: list[str] = []

    for patch in patches:
        state = _patch_state(target_dir, patch)
        if state == "applied":
            skipped.append(patch.name)
            results.append({"patch": patch.name, "status": "already_applied"})
            continue

        proc = _run_git(target_dir, ["apply", "--3way", str(patch)])
        if proc.returncode != 0:
            # Fallback to plain `git apply` (useful if patch lacks git index headers)
            proc2 = _run_git(target_dir, ["apply", str(patch)])
            if proc2.returncode != 0:
                failed.append(patch.name)
                results.append({
                    "patch": patch.name,
                    "status": "failed",
                    "error": (proc.stderr or proc2.stderr or "").strip(),
                })
                break
        applied.append(patch.name)
        results.append({"patch": patch.name, "status": "applied"})

    return {
        "ok": len(failed) == 0,
        "target": target,
        "target_dir": str(target_dir),
        "patches_dir": str(patches_dir),
        "applied": applied,
        "skipped": skipped,
        "failed": failed,
        "results": results,
    }


def status_target(repo_root: Path, target: str = "HearthPilot") -> dict[str, Any]:
    target_dir, patches_dir = _load_target_config(repo_root, target)
    if not target_dir.is_dir():
        return {"ok": False, "target": target, "error": f"Missing directory: {target_dir}"}

    head = _run_git(target_dir, ["rev-parse", "HEAD"]).stdout.strip()
    dirty = [
        line for line in _run_git(target_dir, ["status", "--porcelain"]).stdout.splitlines() if line.strip()
    ]
    patches = [
        {"patch": p.name, "state": _patch_state(target_dir, p)}
        for p in list_patch_files(patches_dir)
    ]
    return {
        "ok": True,
        "target": target,
        "head": head,
        "dirty_files": dirty,
        "patches": patches,
    }


def reset_target(repo_root: Path, target: str = "HearthPilot") -> dict[str, Any]:
    """Revert tracked edits inside the submodule without touching untracked checkpoints/builds."""
    target_dir, _ = _load_target_config(repo_root, target)
    if not target_dir.is_dir():
        raise FileNotFoundError(f"Missing directory: {target_dir}")
    # Unstage any 3-way index entries first, then checkout tracked files.
    _run_git(target_dir, ["reset", "--mixed", "HEAD"])
    proc = _run_git(target_dir, ["checkout", "--", "."])
    if proc.returncode != 0:
        raise RuntimeError(f"git checkout failed: {proc.stderr.strip()}")
    return {"ok": True, "target": target, "target_dir": str(target_dir)}


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", name.strip().lower()).strip("-._")
    if not slug:
        raise ValueError("Patch name must contain at least one alphanumeric character.")
    return slug


def _next_patch_number(patches_dir: Path) -> int:
    highest = 0
    for p in list_patch_files(patches_dir):
        m = re.match(r"^(\d+)-", p.name)
        if m:
            highest = max(highest, int(m.group(1)))
    return highest + 1


def export_patch(repo_root: Path, name: str, target: str = "HearthPilot") -> Path:
    target_dir, patches_dir = _load_target_config(repo_root, target)
    if not target_dir.is_dir():
        raise FileNotFoundError(f"Missing directory: {target_dir}")
    diff_proc = _run_git(target_dir, ["diff", "HEAD"])
    if diff_proc.returncode != 0:
        raise RuntimeError(f"git diff failed: {diff_proc.stderr.strip()}")
    diff_text = diff_proc.stdout
    if not diff_text.strip():
        raise RuntimeError(f"No tracked modifications in {target_dir} to export.")

    patches_dir.mkdir(parents=True, exist_ok=True)
    num = _next_patch_number(patches_dir)
    slug = _slugify(name)
    out_path = patches_dir / f"{num:04d}-{slug}.patch"
    out_path.write_text(diff_text, encoding="utf-8", newline="\n")
    return out_path


def _ensure_utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfig = getattr(stream, "reconfigure", None)
        if callable(reconfig):
            try:
                reconfig(encoding="utf-8", errors="replace")
            except Exception:
                pass


def main(argv: list[str] | None = None) -> int:
    _ensure_utf8_stdio()
    parser = argparse.ArgumentParser(description="HearthPilot-Client 上游 Submodule 补丁管理工具")
    parser.add_argument("--repo-root", default=str(DEFAULT_REPO_ROOT), help="仓库根目录")
    parser.add_argument("--target", default="HearthPilot", help="目标 submodule 名称（默认 HearthPilot）")

    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("apply", help="幂等应用 patches/<target>/*.patch")
    sub.add_parser("status", help="查看 submodule HEAD、脏状态与各补丁应用状态")
    sub.add_parser("reset", help="将 submodule 已跟踪文件还原到纯净上游 HEAD（保留权重与编译产物）")

    p_export = sub.add_parser("export", help="将当前 submodule 修改导出为带序号的 .patch 文件")
    p_export.add_argument("--name", required=True, help="补丁简称（如 fix-bf16-fallback）")

    args = parser.parse_args(argv)
    repo_root = Path(args.repo_root).resolve()

    if args.command == "apply":
        res = apply_target(repo_root, args.target)
        if not res["results"]:
            print(f"[PATCH] {args.target}: 补丁队列为空（纯净上游代码），无需打补丁。")
            return 0
        for item in res["results"]:
            extra = f" ({item['error']})" if item.get("error") else ""
            print(f"[PATCH] {args.target}/{item['patch']}: {item['status']}{extra}")
        return 0 if res["ok"] else 1

    if args.command == "status":
        res = status_target(repo_root, args.target)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1

    if args.command == "reset":
        reset_target(repo_root, args.target)
        print(f"[PATCH] 已还原 {args.target} 的已跟踪文件至纯净 HEAD（保留 checkpoints 与编译产物）。")
        return 0

    if args.command == "export":
        out = export_patch(repo_root, args.name, args.target)
        print(f"[PATCH] 已导出补丁：{out.relative_to(repo_root)}")
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
