#!/usr/bin/env python3
"""Upstream tracking & 3-way merge sync tool for HearthPilot-Client.

Manages BOTH upstreams declared in `UPSTREAM.json`:
1. `HearthPilot` (`github.com/AmazingAmbudance/HearthPilot`):
   Pure git submodule + idempotent patch queue (`patches/HearthPilot/*.patch`).
2. `hslegend-arriver` (`gitee.com/donaldyip/hslegend-arriver`):
   Tracked in main repository; synced via `git merge-file` 3-way merge using the
   exact pinned baseline commit recorded in `UPSTREAM.json`.

Usage:
    python3 scripts/sync_upstream.py check
    python3 scripts/sync_upstream.py sync-pilot [--target <ref>] [--no-build]
    python3 scripts/sync_upstream.py sync-arriver [--target <ref>] [--dry-run]
    python3 scripts/sync_upstream.py arriver-diff
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
DEFAULT_REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import apply_patches  # noqa: E402


def _run(
    cmd: list[str],
    *,
    cwd: Path | None = None,
    check: bool = False,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=check,
    )


def _run_bytes(
    cmd: list[str],
    *,
    cwd: Path | None = None,
    check: bool = False,
) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        check=check,
    )


def load_manifest(repo_root: Path) -> dict[str, Any]:
    path = repo_root / "UPSTREAM.json"
    if not path.is_file():
        raise FileNotFoundError(f"UPSTREAM.json not found at {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def save_manifest(repo_root: Path, data: dict[str, Any]) -> None:
    path = repo_root / "UPSTREAM.json"
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def should_ignore_path(rel_path: str, ignore_patterns: list[str]) -> bool:
    norm = rel_path.replace("\\", "/").strip("/")
    if not norm:
        return True
    parts = norm.split("/")
    for raw_pat in ignore_patterns:
        pat = str(raw_pat).replace("\\", "/").strip("/")
        if not pat:
            continue
        # Direct match or directory prefix match (e.g. "tests" ignores "tests/foo.py")
        if norm == pat or norm.startswith(pat + "/"):
            return True
        if fnmatch.fnmatch(norm, pat):
            return True
        if any(fnmatch.fnmatch(part, pat) for part in parts):
            # Only match basename globs like "*.bat", "*.spec", "*.pyc"
            if "/" not in pat and ("*" in pat or "?" in pat):
                return True
    return False


def resolve_arriver_local_path(repo_root: Path, cfg: dict[str, Any], rel_path: str) -> Optional[Path]:
    """Resolve an upstream `hslegend-arriver` relative path to its migrated target path via `path_map`.

    Returns `None` when `cfg["dir"]` is empty (no legacy `hslegend-arriver/` directory)
    and the file has no `path_map` entry, so unmapped upstream files are never written
    accidentally into the repository root.
    """
    norm = rel_path.replace("\\", "/").lstrip("/")
    path_map = cfg.get("path_map") or {}
    if isinstance(path_map, dict):
        # 1. Exact file mapping
        if norm in path_map:
            return repo_root / str(path_map[norm])
        # 2. Longest directory-prefix mapping (e.g. "src/hslegend/adapters/hearthpilot/" before "src/hslegend/")
        prefixes = sorted(
            ((k, v) for k, v in path_map.items() if str(k).endswith("/")),
            key=lambda kv: len(kv[0]),
            reverse=True,
        )
        for prefix, target_prefix in prefixes:
            if norm.startswith(prefix):
                return repo_root / (str(target_prefix) + norm[len(prefix):])
    base_dir = str(cfg.get("dir") or "").strip()
    if not base_dir:
        return None
    return repo_root / base_dir / norm


def _git_ls_remote_head(repo_url: str, branch: str) -> str | None:
    proc = _run(["git", "ls-remote", repo_url, f"refs/heads/{branch}"])
    if proc.returncode != 0:
        return None
    for line in proc.stdout.splitlines():
        tokens = line.strip().split()
        if tokens:
            return tokens[0]
    return None


def _normalize_text_lf(data: bytes | None) -> bytes | None:
    """Normalize CRLF -> LF for non-binary blobs so Windows checkouts match Git LF blobs."""
    if data is None or b"\x00" in data:
        return data
    return data.replace(b"\r\n", b"\n")


def _git_show_blob(git_dir: Path, rev: str, rel_path: str) -> bytes | None:
    proc = _run_bytes(["git", "show", f"{rev}:{rel_path}"], cwd=git_dir)
    if proc.returncode != 0:
        return None
    return proc.stdout


def _clone_upstream_bare(repo_url: str, dest: Path) -> None:
    proc = _run(["git", "clone", "--bare", "--filter=blob:none", repo_url, str(dest)])
    if proc.returncode != 0:
        # Local file paths or older servers may reject partial clones; fall back cleanly.
        proc2 = _run(["git", "clone", "--bare", repo_url, str(dest)])
        if proc2.returncode != 0:
            raise RuntimeError(
                f"Failed to clone upstream {repo_url}: {(proc2.stderr or proc.stderr).strip()}"
            )


def _resolve_rev(git_dir: Path, ref: str) -> str:
    proc = _run(["git", "rev-parse", "--verify", ref], cwd=git_dir)
    if proc.returncode != 0:
        raise RuntimeError(f"Cannot resolve git ref {ref!r}: {proc.stderr.strip()}")
    return proc.stdout.strip()


def _tag_at_commit(git_dir: Path, sha: str) -> str | None:
    proc = _run(["git", "tag", "--points-at", sha], cwd=git_dir)
    if proc.returncode != 0:
        return None
    tags = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    return tags[-1] if tags else None


def _parse_name_status(git_dir: Path, base_sha: str, target_sha: str) -> list[tuple[str, str, str]]:
    """Return list of `(status, old_path, new_path)` for `base_sha..target_sha`."""
    proc = _run(
        ["git", "diff", "--name-status", "--find-renames", f"{base_sha}..{target_sha}"],
        cwd=git_dir,
        check=True,
    )
    entries: list[tuple[str, str, str]] = []
    for line in proc.stdout.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t")
        code = parts[0]
        if code.startswith("R") and len(parts) >= 3:
            entries.append(("R", parts[1], parts[2]))
        elif len(parts) >= 2:
            entries.append((code[0], parts[1], parts[1]))
    return entries


def check_upstreams(
    repo_root: Path,
    *,
    only: str | None = None,
    arriver_repo_override: str | None = None,
    pilot_repo_override: str | None = None,
) -> dict[str, Any]:
    manifest = load_manifest(repo_root)
    upstreams = manifest.get("upstreams") or {}
    report: dict[str, Any] = {"ok": True}

    if only in (None, "pilot") and "HearthPilot" in upstreams:
        cfg = upstreams["HearthPilot"]
        repo_url = pilot_repo_override or cfg["repo"]
        branch = cfg.get("branch", "main")
        pinned = cfg["commit"]
        sub_dir = repo_root / cfg.get("dir", "HearthPilot")
        local_head = (
            _run(["git", "rev-parse", "HEAD"], cwd=sub_dir).stdout.strip()
            if sub_dir.is_dir()
            else ""
        )
        remote_head = _git_ls_remote_head(repo_url, branch)
        report["HearthPilot"] = {
            "repo": repo_url,
            "branch": branch,
            "pinned_commit": pinned,
            "local_submodule_head": local_head,
            "remote_head": remote_head,
            "up_to_date": bool(remote_head and remote_head == pinned and local_head == pinned),
        }

    if only in (None, "arriver") and "hslegend-arriver" in upstreams:
        cfg = upstreams["hslegend-arriver"]
        repo_url = arriver_repo_override or cfg["repo"]
        branch = cfg.get("branch", "main")
        pinned = cfg["commit"]
        remote_head = _git_ls_remote_head(repo_url, branch)
        arr_info: dict[str, Any] = {
            "repo": repo_url,
            "branch": branch,
            "pinned_commit": pinned,
            "pinned_tag": cfg.get("tag", ""),
            "remote_head": remote_head,
            "up_to_date": bool(remote_head and remote_head == pinned),
        }
        if remote_head and remote_head != pinned:
            with tempfile.TemporaryDirectory(prefix="hshelm-arriver-check-") as td:
                bare = Path(td) / "upstream.git"
                _clone_upstream_bare(repo_url, bare)
                cnt = _run(["git", "rev-list", "--count", f"{pinned}..{remote_head}"], cwd=bare)
                log = _run(["git", "log", "--oneline", "-n", "20", f"{pinned}..{remote_head}"], cwd=bare)
                changes = _parse_name_status(bare, pinned, remote_head)
                ignore_pats = list(cfg.get("ignore_paths") or [])
                local_dir = repo_root / cfg.get("dir", "hslegend-arriver")
                fast_forward: list[str] = []
                three_way: list[str] = []
                ignored: list[str] = []
                for status, old_p, new_p in changes:
                    check_p = new_p if status != "D" else old_p
                    if should_ignore_path(check_p, ignore_pats):
                        ignored.append(f"{status}:{check_p}")
                        continue
                    local_file = resolve_arriver_local_path(repo_root, cfg, check_p)
                    if local_file is None:
                        ignored.append(f"{status}:{check_p}")
                        continue
                    base_bytes = _git_show_blob(bare, pinned, old_p) if status != "A" else None
                    local_bytes = local_file.read_bytes() if local_file.is_file() else None
                    if _normalize_text_lf(local_bytes) == _normalize_text_lf(base_bytes):
                        fast_forward.append(f"{status}:{check_p}")
                    else:
                        three_way.append(f"{status}:{check_p}")
                arr_info["commits_behind"] = int((cnt.stdout or "0").strip() or 0)
                arr_info["recent_commits"] = [l for l in log.stdout.splitlines() if l.strip()]
                arr_info["files_fast_forward"] = fast_forward
                arr_info["files_three_way_merge"] = three_way
                arr_info["files_ignored"] = ignored
        else:
            arr_info["commits_behind"] = 0
        report["hslegend-arriver"] = arr_info

    return report


def sync_arriver(
    repo_root: Path,
    *,
    target_ref: str | None = None,
    dry_run: bool = False,
    repo_url_override: str | None = None,
) -> dict[str, Any]:
    manifest = load_manifest(repo_root)
    cfg = manifest["upstreams"]["hslegend-arriver"]
    repo_url = repo_url_override or cfg["repo"]
    branch = cfg.get("branch", "main")
    base_sha = cfg["commit"]
    local_dir_rel = str(cfg.get("dir") or "").strip()
    local_dir = (repo_root / local_dir_rel) if local_dir_rel else None
    ignore_pats = list(cfg.get("ignore_paths") or [])

    if not cfg.get("path_map") and (local_dir is None or not local_dir.is_dir()):
        raise FileNotFoundError(f"Local arriver directory not found: {local_dir}")

    summary: dict[str, Any] = {
        "ok": True,
        "dry_run": dry_run,
        "base_commit": base_sha,
        "target_commit": "",
        "fast_forwarded": [],
        "merged_cleanly": [],
        "conflicts": [],
        "deleted": [],
        "kept_local_on_upstream_delete": [],
        "skipped_ignored": [],
    }

    with tempfile.TemporaryDirectory(prefix="hshelm-arriver-sync-") as td:
        td_path = Path(td)
        bare = td_path / "upstream.git"
        _clone_upstream_bare(repo_url, bare)

        resolved_target = _resolve_rev(bare, target_ref or f"refs/heads/{branch}")
        summary["target_commit"] = resolved_target
        if resolved_target == base_sha:
            summary["already_up_to_date"] = True
            return summary

        changes = _parse_name_status(bare, base_sha, resolved_target)
        for status, old_p, new_p in changes:
            target_rel = new_p if status != "D" else old_p
            if should_ignore_path(target_rel, ignore_pats):
                summary["skipped_ignored"].append(f"{status}:{target_rel}")
                continue

            local_path = resolve_arriver_local_path(repo_root, cfg, target_rel)
            if local_path is None:
                summary["skipped_ignored"].append(f"{status}:{target_rel}")
                continue
            base_bytes = _git_show_blob(bare, base_sha, old_p) if status != "A" else None
            target_bytes = _git_show_blob(bare, resolved_target, new_p) if status != "D" else None

            # Handle rename where old_path existed locally and matched base
            if status == "R" and old_p != new_p:
                old_local = resolve_arriver_local_path(repo_root, cfg, old_p)
                if old_local is not None and old_local.is_file():
                    old_local_bytes = old_local.read_bytes()
                    if not dry_run and not local_path.exists():
                        local_path.parent.mkdir(parents=True, exist_ok=True)
                        shutil.move(str(old_local), str(local_path))
                    elif old_local_bytes == base_bytes and not dry_run:
                        old_local.unlink()

            if status == "D":
                if not local_path.is_file():
                    continue
                if _normalize_text_lf(local_path.read_bytes()) == _normalize_text_lf(base_bytes):
                    if not dry_run:
                        local_path.unlink()
                    summary["deleted"].append(target_rel)
                else:
                    summary["kept_local_on_upstream_delete"].append(target_rel)
                continue

            assert target_bytes is not None
            if not local_path.is_file():
                if status == "A" or base_bytes is None:
                    if not dry_run:
                        local_path.parent.mkdir(parents=True, exist_ok=True)
                        local_path.write_bytes(target_bytes)
                    summary["fast_forwarded"].append(target_rel)
                else:
                    # File was intentionally removed locally; don't silently resurrect.
                    summary["kept_local_on_upstream_delete"].append(f"missing-locally:{target_rel}")
                continue

            local_bytes = local_path.read_bytes()
            norm_local = _normalize_text_lf(local_bytes)
            norm_target = _normalize_text_lf(target_bytes)
            norm_base = _normalize_text_lf(base_bytes)
            if norm_local == norm_target:
                continue
            if norm_base is not None and norm_local == norm_base:
                if not dry_run:
                    local_path.write_bytes(target_bytes)
                summary["fast_forwarded"].append(target_rel)
                continue

            # Local file has diverged from base -> 3-way merge using git merge-file!
            base_tmp = td_path / "base.tmp"
            target_tmp = td_path / "target.tmp"
            work_tmp = td_path / "work.tmp"
            base_tmp.write_bytes(norm_base or b"")
            target_tmp.write_bytes(norm_target or b"")
            work_tmp.write_bytes(norm_local or b"")

            merge_proc = _run(
                [
                    "git",
                    "merge-file",
                    "-L",
                    "HearthPilot-Client (local)",
                    "-L",
                    f"upstream-base ({base_sha[:8]})",
                    "-L",
                    f"upstream-new ({resolved_target[:8]})",
                    str(work_tmp),
                    str(base_tmp),
                    str(target_tmp),
                ]
            )
            if not dry_run:
                local_path.write_bytes(work_tmp.read_bytes())
            if merge_proc.returncode == 0:
                summary["merged_cleanly"].append(target_rel)
            else:
                summary["conflicts"].append(target_rel)

        if not dry_run and not summary["conflicts"]:
            cfg["commit"] = resolved_target
            tag = _tag_at_commit(bare, resolved_target)
            if tag:
                cfg["tag"] = tag
            save_manifest(repo_root, manifest)

    summary["ok"] = len(summary["conflicts"]) == 0
    return summary


def sync_pilot(
    repo_root: Path,
    *,
    target_ref: str | None = None,
    no_build: bool = False,
) -> dict[str, Any]:
    manifest = load_manifest(repo_root)
    cfg = manifest["upstreams"]["HearthPilot"]
    branch = cfg.get("branch", "main")
    pilot_dir = repo_root / cfg.get("dir", "HearthPilot")

    if not pilot_dir.is_dir():
        raise FileNotFoundError(
            f"HearthPilot submodule directory missing: {pilot_dir}. "
            "Run `git submodule update --init --recursive` first."
        )

    # Reset any previously applied local patches cleanly before advancing submodule HEAD.
    apply_patches.reset_target(repo_root, "HearthPilot")

    fetch_proc = _run(["git", "fetch", "origin"], cwd=pilot_dir)
    if fetch_proc.returncode != 0:
        raise RuntimeError(f"git fetch in HearthPilot failed: {fetch_proc.stderr.strip()}")

    checkout_ref = target_ref or f"origin/{branch}"
    co_proc = _run(["git", "checkout", checkout_ref], cwd=pilot_dir)
    if co_proc.returncode != 0:
        raise RuntimeError(f"git checkout {checkout_ref} failed: {co_proc.stderr.strip()}")

    new_sha = _run(["git", "rev-parse", "HEAD"], cwd=pilot_dir, check=True).stdout.strip()
    patch_res = apply_patches.apply_target(repo_root, "HearthPilot")

    cfg["commit"] = new_sha
    save_manifest(repo_root, manifest)

    rebuilt = False
    rebuilt_sim_host = False
    if not no_build and patch_res["ok"]:
        dotnet = shutil.which("dotnet") or str(Path.home() / ".dotnet" / "dotnet")
        csproj = pilot_dir / "exp" / "Experiment.csproj"
        if Path(dotnet).is_file() and csproj.is_file():
            build_proc = _run([dotnet, "build", str(csproj), "-c", "Release"], cwd=pilot_dir)
            if build_proc.returncode != 0:
                raise RuntimeError(f"dotnet build failed: {build_proc.stderr.strip()}")
            rebuilt = True
        sim_csproj = repo_root / "packages" / "hshelm-sim-pilot" / "dotnet" / "HsHelmSimHost.csproj"
        if Path(dotnet).is_file() and sim_csproj.is_file():
            sim_proc = _run(
                [dotnet, "build", str(sim_csproj), "-c", "Release", f"-p:HearthPilotDir={pilot_dir}"],
                cwd=sim_csproj.parent,
            )
            if sim_proc.returncode != 0:
                raise RuntimeError(f"HsHelmSimHost dotnet build failed: {sim_proc.stderr.strip()}")
            rebuilt_sim_host = True

    return {
        "ok": patch_res["ok"],
        "commit": new_sha,
        "patches": patch_res,
        "rebuilt_experiment_dll": rebuilt,
        "rebuilt_sim_host_dll": rebuilt_sim_host,
    }


def arriver_diff(repo_root: Path, *, repo_url_override: str | None = None) -> dict[str, Any]:
    manifest = load_manifest(repo_root)
    cfg = manifest["upstreams"]["hslegend-arriver"]
    repo_url = repo_url_override or cfg["repo"]
    base_sha = cfg["commit"]
    local_dir = repo_root / cfg.get("dir", "hslegend-arriver")
    ignore_pats = list(cfg.get("ignore_paths") or []) + [
        "__pycache__",
        "*.pyc",
        "*.egg-info",
        "log",
        "logs",
        "ui_config.json",
        "ui_log_last.txt",
        "cumulative_stats.json",
    ]

    modified: list[str] = []
    added: list[str] = []
    identical: int = 0

    with tempfile.TemporaryDirectory(prefix="hshelm-arriver-diff-") as td:
        bare = Path(td) / "upstream.git"
        _clone_upstream_bare(repo_url, bare)
        tree_proc = _run(["git", "ls-tree", "-r", "--name-only", base_sha], cwd=bare, check=True)
        upstream_files = {
            line.strip()
            for line in tree_proc.stdout.splitlines()
            if line.strip() and not should_ignore_path(line.strip(), ignore_pats)
        }

        for rel in sorted(upstream_files):
            real_local = resolve_arriver_local_path(repo_root, cfg, rel)
            if real_local is None or not real_local.is_file():
                continue
            eff_bytes = real_local.read_bytes()
            base_bytes = _git_show_blob(bare, base_sha, rel)
            if eff_bytes == base_bytes:
                identical += 1
            else:
                modified.append(rel)

        if local_dir.is_dir() and str(cfg.get("dir") or "").strip():
            for root, dirs, files in os.walk(local_dir):
                rel_root = Path(root).relative_to(local_dir).as_posix()
                dirs[:] = [
                    d
                    for d in dirs
                    if not should_ignore_path(
                        f"{rel_root}/{d}" if rel_root != "." else d, ignore_pats
                    )
                ]
                for fname in files:
                    rel = f"{rel_root}/{fname}" if rel_root != "." else fname
                    if should_ignore_path(rel, ignore_pats):
                        continue
                    if rel not in upstream_files:
                        added.append(rel)

    return {
        "ok": True,
        "base_commit": base_sha,
        "identical_files": identical,
        "modified_files": sorted(modified),
        "added_files": sorted(added),
    }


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
    parser = argparse.ArgumentParser(description="HearthPilot-Client 双上游检查与三方合并同步工具")
    parser.add_argument("--repo-root", default=str(DEFAULT_REPO_ROOT), help="仓库根目录")
    sub = parser.add_subparsers(dest="command", required=True)

    p_check = sub.add_parser("check", help="检查 HearthPilot 与 hslegend-arriver 上游是否有新提交")
    p_check.add_argument("--only", choices=["pilot", "arriver"], default=None)

    p_pilot = sub.add_parser("sync-pilot", help="更新 HearthPilot submodule 并自动重放本地补丁")
    p_pilot.add_argument("--target", default=None, help="指定目标提交/tag/分支（默认 origin/main）")
    p_pilot.add_argument("--no-build", action="store_true", help="跳过自动重编 Experiment.dll")

    p_arr = sub.add_parser("sync-arriver", help="拉取 Gitee hslegend-arriver 并执行三方合并")
    p_arr.add_argument("--target", default=None, help="指定上游目标提交/tag/分支（默认 main）")
    p_arr.add_argument("--dry-run", action="store_true", help="仅预演合并计划，不改写本地文件")
    p_arr.add_argument("--repo-url", default=None, help="可选：覆盖上游仓库地址（测试或镜像用）")

    p_diff = sub.add_parser("arriver-diff", help="对比当前 hslegend-arriver 与上游基线的所有本地改动")
    p_diff.add_argument("--repo-url", default=None, help="可选：覆盖上游仓库地址")

    args = parser.parse_args(argv)
    repo_root = Path(args.repo_root).resolve()

    if args.command == "check":
        res = check_upstreams(repo_root, only=args.only)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1

    if args.command == "sync-pilot":
        res = sync_pilot(repo_root, target_ref=args.target, no_build=args.no_build)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1

    if args.command == "sync-arriver":
        res = sync_arriver(
            repo_root,
            target_ref=args.target,
            dry_run=args.dry_run,
            repo_url_override=args.repo_url,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1

    if args.command == "arriver-diff":
        res = arriver_diff(repo_root, repo_url_override=args.repo_url)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
