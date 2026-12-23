from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

SCRIPTS_ROOT = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_ROOT))

import apply_patches  # noqa: E402
import sync_upstream  # noqa: E402


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return proc.stdout.strip()


def _init_git_repo(repo_dir: Path, files: dict[str, str], msg: str = "initial") -> str:
    repo_dir.mkdir(parents=True, exist_ok=True)
    _git(repo_dir, "init", "-b", "main")
    _git(repo_dir, "config", "user.email", "test@example.com")
    _git(repo_dir, "config", "user.name", "Test Bot")
    for rel, content in files.items():
        p = repo_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8", newline="\n")
    _git(repo_dir, "add", ".")
    _git(repo_dir, "commit", "-m", msg)
    return _git(repo_dir, "rev-parse", "HEAD")


def test_apply_patches_export_reset_and_idempotent_apply(tmp_path: Path):
    repo_root = tmp_path / "workspace"
    pilot_dir = repo_root / "HearthPilot"
    head = _init_git_repo(
        pilot_dir,
        {"exp/bridge.py": "def run():\n    return 'upstream'\n"},
    )
    # Untracked local checkpoint that reset MUST preserve
    ckpt = pilot_dir / "checkpoints" / "model.pt"
    ckpt.parent.mkdir(parents=True, exist_ok=True)
    ckpt.write_bytes(b"fake-weights")

    # 1. Empty patch queue succeeds cleanly
    res0 = apply_patches.apply_target(repo_root, "HearthPilot")
    assert res0["ok"] is True
    assert res0["results"] == []

    # 2. Edit tracked file and export as 0001-custom-fix.patch
    (pilot_dir / "exp" / "bridge.py").write_text(
        "def run():\n    return 'patched'\n", encoding="utf-8", newline="\n"
    )
    patch_file = apply_patches.export_patch(repo_root, "Custom Fix", "HearthPilot")
    assert patch_file.name == "0001-custom-fix.patch"
    assert patch_file.is_file()

    # 3. Reset reverts tracked file while preserving untracked checkpoints
    apply_patches.reset_target(repo_root, "HearthPilot")
    assert "upstream" in (pilot_dir / "exp" / "bridge.py").read_text(encoding="utf-8")
    assert ckpt.read_bytes() == b"fake-weights"

    # 4. First apply applies the patch
    res1 = apply_patches.apply_target(repo_root, "HearthPilot")
    assert res1["ok"] is True
    assert res1["applied"] == ["0001-custom-fix.patch"]
    assert res1["skipped"] == []
    assert "patched" in (pilot_dir / "exp" / "bridge.py").read_text(encoding="utf-8")

    # 5. Second apply is idempotent (skipped as already applied)
    res2 = apply_patches.apply_target(repo_root, "HearthPilot")
    assert res2["ok"] is True
    assert res2["applied"] == []
    assert res2["skipped"] == ["0001-custom-fix.patch"]

    # 6. Status reports head + applied state
    st = apply_patches.status_target(repo_root, "HearthPilot")
    assert st["ok"] is True
    assert st["head"] == head
    assert st["patches"] == [{"patch": "0001-custom-fix.patch", "state": "applied"}]


def test_should_ignore_path_rules():
    pats = ["tests", "overlay_qt.py", "*.bat", "docs"]
    assert sync_upstream.should_ignore_path("tests/test_a.py", pats) is True
    assert sync_upstream.should_ignore_path("overlay_qt.py", pats) is True
    assert sync_upstream.should_ignore_path("scripts/run.bat", pats) is True
    assert sync_upstream.should_ignore_path("docs/guide.md", pats) is True
    assert sync_upstream.should_ignore_path("click.py", pats) is False
    assert sync_upstream.should_ignore_path("src/hslegend/app.py", pats) is False


def test_sync_arriver_fast_forward_and_three_way_merge(tmp_path: Path):
    # Create a mock upstream Gitee repo with base commit + 1 upstream commit
    upstream_repo = tmp_path / "upstream-arriver"
    base_sha = _init_git_repo(
        upstream_repo,
        {
            "untouched.py": "VAL = 1\n",
            "shared.py": "LINE1 = 'base'\nLINE2 = 'mid'\nLINE3 = 'mid2'\nLINE4 = 'end'\n",
            "to_delete.py": "OLD = True\n",
            "tests/up_test.py": "assert True\n",
        },
        msg="base v1",
    )

    # Upstream commit: updates untouched.py, edits bottom of shared.py, deletes to_delete.py, adds ignored bat
    (upstream_repo / "untouched.py").write_text("VAL = 2\n", encoding="utf-8", newline="\n")
    (upstream_repo / "shared.py").write_text(
        "LINE1 = 'base'\nLINE2 = 'mid'\nLINE3 = 'mid2'\nLINE4 = 'upstream-fix'\n",
        encoding="utf-8",
        newline="\n",
    )
    (upstream_repo / "to_delete.py").unlink()
    (upstream_repo / "launch.bat").write_text("@echo off\n", encoding="utf-8", newline="\n")
    _git(upstream_repo, "add", "-A")
    _git(upstream_repo, "commit", "-m", "upstream hotfix")
    new_sha = _git(upstream_repo, "rev-parse", "HEAD")

    # Create local HearthPilot-Client workspace with local edit at top of shared.py
    workspace = tmp_path / "hpc-workspace"
    local_arr = workspace / "hslegend-arriver"
    local_arr.mkdir(parents=True)
    (local_arr / "untouched.py").write_text("VAL = 1\n", encoding="utf-8", newline="\n")
    (local_arr / "shared.py").write_text(
        "LINE1 = 'macos-custom'\nLINE2 = 'mid'\nLINE3 = 'mid2'\nLINE4 = 'end'\n",
        encoding="utf-8",
        newline="\n",
    )
    (local_arr / "to_delete.py").write_text("OLD = True\n", encoding="utf-8", newline="\n")

    manifest = {
        "schema_version": 1,
        "upstreams": {
            "hslegend-arriver": {
                "repo": str(upstream_repo),
                "branch": "main",
                "dir": "hslegend-arriver",
                "mode": "three-way-merge",
                "commit": base_sha,
                "tag": "v1",
                "ignore_paths": ["tests", "*.bat"],
            }
        },
    }
    (workspace / "UPSTREAM.json").write_text(
        json.dumps(manifest, indent=2), encoding="utf-8", newline="\n"
    )

    # Check reports 1 commit behind + proper classification
    chk = sync_upstream.check_upstreams(workspace, only="arriver")
    arr_chk = chk["hslegend-arriver"]
    assert arr_chk["up_to_date"] is False
    assert arr_chk["commits_behind"] == 1
    assert "M:untouched.py" in arr_chk["files_fast_forward"]
    assert "M:shared.py" in arr_chk["files_three_way_merge"]
    assert "A:launch.bat" in arr_chk["files_ignored"]

    # Dry run leaves files untouched
    dry = sync_upstream.sync_arriver(workspace, dry_run=True)
    assert dry["ok"] is True
    assert (local_arr / "untouched.py").read_text(encoding="utf-8") == "VAL = 1\n"
    assert json.loads((workspace / "UPSTREAM.json").read_text(encoding="utf-8"))["upstreams"][
        "hslegend-arriver"
    ]["commit"] == base_sha

    # Real sync fast-forwards untouched.py, 3-way merges shared.py, deletes to_delete.py, ignores launch.bat
    res = sync_upstream.sync_arriver(workspace, dry_run=False)
    assert res["ok"] is True
    assert res["conflicts"] == []
    assert "untouched.py" in res["fast_forwarded"]
    assert "shared.py" in res["merged_cleanly"]
    assert "to_delete.py" in res["deleted"]
    assert not (local_arr / "launch.bat").exists()
    assert not (local_arr / "to_delete.py").exists()
    assert (local_arr / "untouched.py").read_text(encoding="utf-8") == "VAL = 2\n"
    merged_shared = (local_arr / "shared.py").read_text(encoding="utf-8")
    assert "LINE1 = 'macos-custom'" in merged_shared
    assert "LINE4 = 'upstream-fix'" in merged_shared
    assert json.loads((workspace / "UPSTREAM.json").read_text(encoding="utf-8"))["upstreams"][
        "hslegend-arriver"
    ]["commit"] == new_sha


def test_planner_start_client_passes_no_bf16_for_legacy_cuda_gpu(tmp_path: Path):
    from hpc_sim_pilot.planner import HearthPilotPlanner

    pilot_root = tmp_path / "HearthPilot"
    (pilot_root / "client").mkdir(parents=True)
    (pilot_root / "exp").mkdir(parents=True)
    ckpt = pilot_root / "model.pt"
    worker = pilot_root / "Experiment.dll"
    decks = pilot_root / "decks.json"
    for p in (ckpt, worker, decks):
        p.write_text("x", encoding="utf-8")

    captured: list[dict] = []

    class DummyClient:
        def __init__(self, cfg, client_dir):
            captured.append(cfg)

        def start(self):
            pass

    (pilot_root / "client" / "decision_client.py").write_text(
        "class DecisionClient:\n    pass\n", encoding="utf-8"
    )

    paths = {
        "pilot_root": pilot_root,
        "client_dir": pilot_root / "client",
        "exp_dir": pilot_root / "exp",
        "checkpoint": ckpt,
        "worker_dll": worker,
        "decks_file": decks,
        "dotnet_bin": None,
        "device": "cuda",
        "ev_rerank_top": 6,
        "ev_prior_lambda": 0.25,
    }

    fake_mod = type(sys)("decision_client")
    fake_mod.DecisionClient = DummyClient

    with (
        patch.dict(sys.modules, {"decision_client": fake_mod}),
        patch(
            "hpc_sim_pilot.hardware.probe_torch_runtime_subprocess",
            return_value={"torch_ok": True, "cuda_ok": True, "bf16_ok": False},
        ),
    ):
        HearthPilotPlanner.start_client(paths, device_override="cuda")
    assert "--no-bf16" in captured[-1]["backend_command"]

    with (
        patch.dict(sys.modules, {"decision_client": fake_mod}),
        patch(
            "hpc_sim_pilot.hardware.probe_torch_runtime_subprocess",
            return_value={"torch_ok": True, "cuda_ok": True, "bf16_ok": True},
        ),
    ):
        HearthPilotPlanner.start_client(paths, device_override="cuda")
    assert "--no-bf16" not in captured[-1]["backend_command"]


def test_sync_arriver_path_map_merges_into_migrated_packages_and_preserves_shims(tmp_path: Path):
    upstream_repo = tmp_path / "upstream_arriver"
    base_sha = _init_git_repo(
        upstream_repo,
        {
            "FSM_action.py": "import click\n\ndef step():\n    return 'v1'\n",
            "src/box_api/reader.py": "VAL = 1\n",
        },
        msg="base",
    )
    (upstream_repo / "FSM_action.py").write_text(
        "import click\n\ndef step():\n    return 'v2-upstream'\n", encoding="utf-8"
    )
    (upstream_repo / "src/box_api/reader.py").write_text("VAL = 2\n", encoding="utf-8")
    _git(upstream_repo, "add", ".")
    _git(upstream_repo, "commit", "-m", "upstream update")
    new_sha = _git(upstream_repo, "rev-parse", "HEAD")

    ws = tmp_path / "workspace"
    shim_fsm = ws / "hslegend-arriver" / "FSM_action.py"
    shim_fsm.parent.mkdir(parents=True)
    shim_text = "import sys as _sys\nimport hpc_operator.actuator.fsm_action as _target\n_sys.modules[__name__] = _target\n"
    shim_fsm.write_text(shim_text, encoding="utf-8")

    real_fsm = ws / "packages/hpc-operator/src/hpc_operator/actuator/fsm_action.py"
    real_fsm.parent.mkdir(parents=True)
    real_fsm.write_text(
        "from hpc_operator.actuator import click_driver as click\n\ndef step():\n    return 'v1'\n",
        encoding="utf-8",
    )
    real_reader = ws / "packages/hpc-strategies/src/hpc_strategies/hsbox/box_api/reader.py"
    real_reader.parent.mkdir(parents=True)
    real_reader.write_text("VAL = 1\n", encoding="utf-8")

    (ws / "UPSTREAM.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "upstreams": {
                    "hslegend-arriver": {
                        "repo": str(upstream_repo),
                        "branch": "main",
                        "dir": "hslegend-arriver",
                        "mode": "three-way-merge",
                        "commit": base_sha,
                        "path_map": {
                            "FSM_action.py": "packages/hpc-operator/src/hpc_operator/actuator/fsm_action.py",
                            "src/box_api/": "packages/hpc-strategies/src/hpc_strategies/hsbox/box_api/",
                        },
                        "ignore_paths": [],
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    res = sync_upstream.sync_arriver(ws, dry_run=False)
    assert res["ok"] is True
    assert res["conflicts"] == []
    # Real migrated files received upstream updates
    merged = real_fsm.read_text(encoding="utf-8")
    assert "from hpc_operator.actuator import click_driver as click" in merged
    assert "return 'v2-upstream'" in merged
    assert real_reader.read_text(encoding="utf-8") == "VAL = 2\n"
    # Shim in hslegend-arriver/ remained 100% untouched!
    assert shim_fsm.read_text(encoding="utf-8") == shim_text
    assert json.loads((ws / "UPSTREAM.json").read_text(encoding="utf-8"))["upstreams"]["hslegend-arriver"]["commit"] == new_sha


def test_sync_arriver_empty_dir_maps_directly_into_packages_and_skips_unmapped(tmp_path: Path):
    upstream_repo = tmp_path / "upstream_arriver_direct"
    base_sha = _init_git_repo(
        upstream_repo,
        {
            "FSM_action.py": "VAL = 1\n",
            "unmapped_legacy.py": "OLD = 1\n",
        },
        msg="base",
    )
    (upstream_repo / "FSM_action.py").write_text("VAL = 2\n", encoding="utf-8")
    (upstream_repo / "unmapped_legacy.py").write_text("OLD = 2\n", encoding="utf-8")
    _git(upstream_repo, "add", ".")
    _git(upstream_repo, "commit", "-m", "upstream update")
    new_sha = _git(upstream_repo, "rev-parse", "HEAD")

    ws = tmp_path / "workspace_direct"
    real_fsm = ws / "packages/hpc-operator/src/hpc_operator/actuator/fsm_action.py"
    real_fsm.parent.mkdir(parents=True)
    real_fsm.write_text("VAL = 1\n", encoding="utf-8")

    (ws / "UPSTREAM.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "upstreams": {
                    "hslegend-arriver": {
                        "repo": str(upstream_repo),
                        "branch": "main",
                        "dir": "",
                        "mode": "three-way-merge",
                        "commit": base_sha,
                        "path_map": {
                            "FSM_action.py": "packages/hpc-operator/src/hpc_operator/actuator/fsm_action.py",
                        },
                        "ignore_paths": [],
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    res = sync_upstream.sync_arriver(ws, dry_run=False)
    assert res["ok"] is True
    assert real_fsm.read_text(encoding="utf-8") == "VAL = 2\n"
    assert not (ws / "unmapped_legacy.py").exists()
    assert json.loads((ws / "UPSTREAM.json").read_text(encoding="utf-8"))["upstreams"]["hslegend-arriver"]["commit"] == new_sha


def test_repo_upstream_json_path_map_targets_all_exist():
    repo_root = Path(__file__).resolve().parents[1]
    manifest = sync_upstream.load_manifest(repo_root)
    cfg = manifest["upstreams"]["hslegend-arriver"]
    path_map = cfg.get("path_map") or {}
    assert len(path_map) >= 30
    for src_rel, dst_rel in path_map.items():
        target = repo_root / dst_rel
        if str(src_rel).endswith("/"):
            assert target.is_dir(), f"Missing mapped dir for {src_rel}: {target}"
        else:
            assert target.is_file(), f"Missing mapped file for {src_rel}: {target}"
