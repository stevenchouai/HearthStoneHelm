#!/usr/bin/env python3
"""Fast upstream model & HearthPilot upgrade tool for hs-mac-pilot.

Because the Operation Layer (`src/hslegend/operation_api.py` + HSLegendArriver)
is cleanly decoupled from the bundled `./HearthPilot/` submodule, you can
upgrade to new upstream checkpoints or new HearthPilot commits without touching
a single line of Operation Layer code!

Examples
--------
1. Check current bundled engine & available checkpoints:
       uv run python scripts/update_pilot.py status

2. Switch to (or import) a newly downloaded upstream `.pt` checkpoint:
       uv run python scripts/update_pilot.py use ~/Downloads/hearthpilot-v7-24k.pt

3. Sync upstream HearthPilot source (git URL or local clone) and rebuild Experiment.dll:
       uv run python scripts/update_pilot.py sync-upstream https://github.com/AmazingAmbudance/HearthPilot.git
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
for _pkg in ("hpc-protocol", "hpc-operator", "hpc-strategies", "hpc-sim-pilot"):
    _src = str(REPO_ROOT / "packages" / _pkg / "src")
    if _src not in sys.path:
        sys.path.insert(0, _src)

from hpc_operator.perception import config  # noqa: E402
from hpc_sim_pilot.planner import (  # noqa: E402
    list_checkpoints,
    probe_hearthpilot_environment,
    resolve_hearthpilot_paths,
)

REQUIRED_SABBERSTONE_XMLS = (
    "PlayErrors.xml",
    "LegacyGenerationV1.xml",
    "OfflinePoolCatalog.xml",
)
UPSTREAM_XML_BASE = (
    "https://raw.githubusercontent.com/AmazingAmbudance/HearthPilot/main/"
    "fasterstone/engine/SabberStoneCore/resources/Data"
)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def cmd_status(_args) -> int:
    info = probe_hearthpilot_environment()
    cfg = config.hearthpilot_settings()
    print(json.dumps({"environment": info, "config": cfg}, ensure_ascii=False, indent=2))
    return 0 if info["ready"] else 1


def cmd_use(args) -> int:
    paths = resolve_hearthpilot_paths()
    ckpt_dir = paths["pilot_root"] / "checkpoints"
    ckpt_dir.mkdir(parents=True, exist_ok=True)

    src = Path(args.checkpoint).expanduser()
    if not src.is_file():
        candidate = ckpt_dir / args.checkpoint
        if candidate.is_file():
            src = candidate
        else:
            print(f"[ERROR] 找不到模型权重文件：{args.checkpoint}", file=sys.stderr)
            return 1

    dest = ckpt_dir / src.name
    if src.resolve() != dest.resolve():
        shutil.copy2(src, dest)
        print(f"[OK] 已复制新模型权重到 {dest}")
    print(f"[INFO] SHA-256: {_sha256(dest)}")

    config.save_hearthpilot_settings({"checkpoint": dest.name})
    print(f"[OK] 已更新 ui_config.json -> hearthpilot.checkpoint = {dest.name}")

    if not args.skip_verify:
        return _run_smoke_replay(dest)
    return 0


def _ensure_sabberstone_xmls(pilot_root: Path) -> None:
    data_dir = pilot_root / "fasterstone" / "engine" / "SabberStoneCore" / "resources" / "Data"
    data_dir.mkdir(parents=True, exist_ok=True)
    for name in REQUIRED_SABBERSTONE_XMLS:
        target = data_dir / name
        if target.is_file():
            continue
        print(f"[WARN] 上游仓库缺少 {name}，尝试从官方主分支补全……")
        url = f"{UPSTREAM_XML_BASE}/{name}"
        subprocess.run(["curl", "-fsSL", url, "-o", str(target)], check=True)
        print(f"[OK] 已恢复 {target}")


def _rebuild_worker(pilot_root: Path) -> None:
    paths = resolve_hearthpilot_paths(pilot_root=pilot_root)
    dotnet = paths["dotnet_bin"]
    if not dotnet:
        raise RuntimeError("未找到 .NET 10 SDK (dotnet)，无法编译 Experiment.dll")
    csproj = pilot_root / "exp" / "Experiment.csproj"
    print(f"[BUILD] {dotnet} build {csproj} -c Release")
    subprocess.run([dotnet, "build", str(csproj), "-c", "Release"], check=True)


def _run_smoke_replay(checkpoint: Path) -> int:
    fixture = REPO_ROOT / "tests" / "fixtures" / "standard_cthun_druid_match.power.log"
    replay = SCRIPTS_DIR / "replay_pilot.py"
    if not fixture.is_file() or not replay.is_file():
        print("[WARN] 跳过回放校验（缺少 tests/fixtures 或 scripts/replay_pilot.py）")
        return 0
    print(f"[VERIFY] 用新权重 {checkpoint.name} 跑标准回放自测……")
    res = subprocess.run(
        [sys.executable, str(replay), "--log", str(fixture), "--checkpoint", str(checkpoint)],
        check=False,
    )
    return int(res.returncode)


def cmd_sync_upstream(args) -> int:
    pilot_root = resolve_hearthpilot_paths()["pilot_root"]
    source = str(args.source).strip()
    temp_dir = None
    try:
        src_path = Path(source).expanduser()
        if src_path.is_dir():
            upstream_root = src_path.resolve()
        else:
            temp_dir = tempfile.mkdtemp(prefix="hearthpilot-upstream-")
            print(f"[GIT] 克隆上游仓库 {source} ...")
            subprocess.run(["git", "clone", "--depth", "1", source, temp_dir], check=True)
            upstream_root = Path(temp_dir)
            if (upstream_root / "HearthPilot").is_dir():
                upstream_root = upstream_root / "HearthPilot"

        for sub in ("client", "exp", "fasterstone"):
            src_sub = upstream_root / sub
            if not src_sub.is_dir():
                print(f"[WARN] 上游目录中未找到 {sub}/，跳过")
                continue
            dst_sub = pilot_root / sub
            shutil.copytree(
                src_sub,
                dst_sub,
                dirs_exist_ok=True,
                ignore=shutil.ignore_patterns("bin", "obj", "__pycache__", "*.pyc", ".git"),
            )
            print(f"[SYNC] 已同步 {sub}/")

        _ensure_sabberstone_xmls(pilot_root)
        _rebuild_worker(pilot_root)

        ckpts = list_checkpoints(pilot_root)
        if not args.skip_verify and ckpts:
            return _run_smoke_replay(ckpts[0])
        print("[OK] 上游 HearthPilot 同步并重建完成！")
        return 0
    finally:
        if temp_dir:
            shutil.rmtree(temp_dir, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="hs-mac-pilot 上游模型与 HearthPilot 快速更新工具")
    sub = parser.add_subparsers(dest="command", required=True)

    p_status = sub.add_parser("status", help="查看当前权重、设备和 .NET Worker 状态")
    p_status.set_defaults(func=cmd_status)

    p_use = sub.add_parser("use", help="切换或导入新的上游 .pt 权重文件")
    p_use.add_argument("checkpoint", help="新的 .pt 权重路径（或 HearthPilot/checkpoints 下文件名）")
    p_use.add_argument("--skip-verify", action="store_true", help="跳过离线回放验证")
    p_use.set_defaults(func=cmd_use)

    p_sync = sub.add_parser("sync-upstream", help="同步上游 HearthPilot 代码并重新编译 Experiment.dll")
    p_sync.add_argument("source", help="上游 git URL 或本地 HearthPilot 目录路径")
    p_sync.add_argument("--skip-verify", action="store_true", help="跳过离线回放验证")
    p_sync.set_defaults(func=cmd_sync_upstream)

    args = parser.parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
