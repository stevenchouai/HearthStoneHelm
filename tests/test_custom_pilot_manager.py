from __future__ import annotations

import json
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for cand in (
    ROOT / "packages" / "hpc-protocol" / "src",
    ROOT / "packages" / "hpc-operator" / "src",
    ROOT / "packages" / "hpc-sim-pilot" / "src",
):
    s = str(cand)
    if cand.is_dir() and s not in sys.path:
        sys.path.insert(0, s)

from hpc_sim_pilot.custom_pilot import (  # noqa: E402
    CustomPilotManager,
    find_pilot_root_in_dir,
    parse_git_source,
)
from hpc_sim_pilot.training_service import HearthPilotTrainingService  # noqa: E402


def test_parse_git_source_handles_tree_branch_and_rejects_injection():
    clone_url, branch, label = parse_git_source(
        "https://github.com/Jassy930/HearthPilot/tree/native-sampling"
    )
    assert clone_url == "https://github.com/Jassy930/HearthPilot.git"
    assert branch == "native-sampling"
    assert label == "Jassy930/HearthPilot (native-sampling)"

    clone_url2, branch2, label2 = parse_git_source(
        "https://github.com/AmazingAmbudance/HearthPilot",
        explicit_branch="v8-main",
    )
    assert clone_url2 == "https://github.com/AmazingAmbudance/HearthPilot"
    assert branch2 == "v8-main"
    assert "v8-main" in label2

    with pytest.raises(ValueError):
        parse_git_source("--upload-pack=touch /tmp/pwn")
    with pytest.raises(ValueError):
        parse_git_source("file:///etc/passwd")
    with pytest.raises(ValueError):
        parse_git_source("https://github.com/a/b", explicit_branch="../bad")


def _make_fake_pilot_zip(out_zip: Path, *, zip_slip: bool = False) -> Path:
    with zipfile.ZipFile(out_zip, "w") as zf:
        if zip_slip:
            zf.writestr("../../escaped.txt", "boom")
            return out_zip
        zf.writestr("__MACOSX/._junk", "ignored")
        zf.writestr("MyFork/exp/autostone_advisor_bridge.py", "# stub bridge\n")
        zf.writestr("MyFork/exp/AutoStoneWorker.cs", "// modified C# feature encoding\n")
        zf.writestr("MyFork/exp/Experiment.csproj", "<Project />\n")
        zf.writestr("MyFork/exp/bin/Release/net10.0/Experiment.dll", b"FAKE_DLL")
        zf.writestr("MyFork/checkpoints/modded.pt", b"0" * 2048)
    return out_zip


def test_custom_pilot_manager_zip_import_list_and_delete(tmp_path):
    mgr = CustomPilotManager(project_root=tmp_path)

    # Zip Slip must be rejected cleanly
    bad_zip = _make_fake_pilot_zip(tmp_path / "evil.zip", zip_slip=True)
    with pytest.raises(ValueError, match="非法路径"):
        mgr.import_zip(file_path=str(bad_zip), auto_build=False)

    # Valid nested-root ZIP imports cleanly into isolated data/custom_pilots/<id>
    good_zip = _make_fake_pilot_zip(tmp_path / "HSTF-Fork.zip")
    res = mgr.import_zip(file_path=str(good_zip), custom_name="主厨德魔改引擎", auto_build=False)
    eng = res["engine"]
    assert eng["name"] == "主厨德魔改引擎"
    assert eng["source_type"] == "zip"
    assert eng["dll_ready"] is True
    assert eng["has_csproj"] is True
    assert eng["checkpoint_count"] == 1
    assert eng["checkpoints"] == ["modded.pt"]
    assert eng["csharp_feature_diff"] is True

    root_path = Path(eng["root_path"])
    assert root_path.is_dir()
    assert find_pilot_root_in_dir(root_path.parent) == root_path

    listed = mgr.list_engines(active_pilot_root=root_path)
    assert len(listed) == 1
    assert listed[0]["is_active"] is True

    del_res = mgr.delete_engine(eng["id"])
    assert del_res["ok"] is True
    assert not root_path.exists()
    assert mgr.list_engines() == []


def test_single_deck_paired_eval_builds_targeted_job_spec(tmp_path, monkeypatch):
    # Prepare fake pilot decks + fake checkpoints + monkeypatch subprocess.Popen
    exp_dir = tmp_path / "pilot" / "exp"
    exp_dir.mkdir(parents=True)
    decks_path = exp_dir / "standard-decks-v3722.json"
    decks_path.write_text(
        json.dumps({"主厨德": "AAECAZICTEST1", "防战": "AAECAQcTEST2"}, ensure_ascii=False),
        encoding="utf-8",
    )
    dll_path = exp_dir / "bin" / "Release" / "net10.0" / "Experiment.dll"
    dll_path.parent.mkdir(parents=True)
    dll_path.write_bytes(b"DLL")
    ckpt_a = tmp_path / "pilot" / "checkpoints" / "hearthpilot-r12a-eotv3-mild-18k.pt"
    ckpt_b = tmp_path / "pilot" / "checkpoints" / "zhuchude.pt"
    ckpt_a.parent.mkdir(parents=True)
    ckpt_a.write_bytes(b"A" * 2048)
    ckpt_b.write_bytes(b"B" * 2048)

    fake_paths = {
        "pilot_root": tmp_path / "pilot",
        "exp_dir": exp_dir,
        "client_dir": tmp_path / "pilot" / "client",
        "worker_dll": dll_path,
        "decks_file": decks_path,
        "checkpoint": ckpt_a,
        "dotnet_bin": "/usr/bin/dotnet",
        "device": "cpu",
    }

    import hpc_sim_pilot.training_service as ts_mod

    monkeypatch.setattr(ts_mod, "resolve_hearthpilot_paths", lambda **kwargs: fake_paths)
    monkeypatch.setattr(ts_mod, "DEFAULT_PILOT_ROOT", tmp_path / "pilot")

    svc = HearthPilotTrainingService(project_root=tmp_path)
    svc.environment_overview = lambda: {  # type: ignore[method-assign]
        "online_ready": True,
        "offline_ready": True,
        "summary": "ok",
        "hardware": {"device": "cpu"},
    }

    # Missing deck must raise ValueError cleanly before spawning anything
    with pytest.raises(ValueError, match="不存在"):
        svc.start_evaluation({
            "before_model_id": "official:hearthpilot-r12a-eotv3-mild-18k.pt",
            "after_model_id": "official:zhuchude.pt",
            "scope": "deck",
            "primary_deck": "不存在的卡组",
            "games_per_model": 4,
        })

    # Valid single-deck selection writes exact `primary_deck="主厨德"` into job.json
    captured_jobs: list[dict] = []

    class _FakeProc:
        stdout = None

        def poll(self):
            return 0

    def _fake_popen(cmd, **kwargs):
        job_idx = cmd.index("--job-file") + 1
        captured_jobs.append(json.loads(Path(cmd[job_idx]).read_text(encoding="utf-8")))
        return _FakeProc()

    monkeypatch.setattr(ts_mod.subprocess, "Popen", _fake_popen)
    monkeypatch.setattr(svc, "_watch_eval_process", lambda *a, **kw: None)

    st = svc.start_evaluation({
        "before_model_id": "official:hearthpilot-r12a-eotv3-mild-18k.pt",
        "after_model_id": "official:zhuchude.pt",
        "scope": "deck",
        "primary_deck": "主厨德",
        "games_per_model": 4,
    })
    assert st["scope"] == "deck"
    assert len(captured_jobs) == 1
    job = captured_jobs[0]
    assert job["scope"] == "deck"
    assert job["primary_deck"] == "主厨德"
    assert job["primary_deck_label"] == "主厨德"
    assert job["scope_label"] == "定向单卡组评测（主厨德）"
