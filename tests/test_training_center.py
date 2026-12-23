from __future__ import annotations

from contextlib import nullcontext
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import shutil
import subprocess
import sys
from threading import Event
import time
from types import SimpleNamespace

import pytest
import torch

from hpc_operator.actuator import fsm_action
from hpc_operator.core.log_tail import log_page
from hpc_operator.perception import config
from hpc_sim_pilot import training_worker
from hpc_sim_pilot.deck_utils import (
    decode_deckstring,
    list_builtin_decks,
    parse_pasted_decks,
    preview_builtin_or_custom_deck,
)
from hpc_sim_pilot.planner import DEFAULT_PILOT_ROOT, PROJECT_ROOT
from hpc_sim_pilot.training_service import HearthPilotTrainingService


USER_BURN_MAGE_PASTE = """### 直伤法
# 职业：法师
# 模式：标准模式
# 甲虫年
#
# 2x (1) 初始之火
# 2x (1) 时光扭曲先知
# 2x (1) 激寒急流
# 2x (1) 紫罗兰魔翼鸦
# 2x (2) 时空之门的故事
# 2x (2) 焚火林地
# 2x (2) 私藏魔杖
# 2x (3) 坑道地卜师
# 2x (3) 奥术弹幕
# 2x (3) 星界之泉
# 1x (3) 灼烧之风
# 1x (4) 大法师卡雷
# 2x (4) 奥术涌流
# 1x (5) 冰轮法师
# 1x (5) 机灵的即兴舞者
# 2x (6) 泰坦降临
# 2x (10) 织法者的光辉
# 
AAECAfHwBgSyhweIvget2gfh9gcNs4cH+ZsH6KUHi7EH1rIH1rwHksQHrMYHqskHndkHk9oH+/UHv4wIAAA=
"""


def test_decode_burn_mage_and_normalize_hero_skin():
    parsed = parse_pasted_decks(USER_BURN_MAGE_PASTE)
    assert len(parsed) == 1
    entry = parsed[0]
    assert entry["name"] == "直伤法"

    # parse_pasted_decks already normalizes cosmetic hero skins; verify decode_deckstring on raw code too
    raw_code = "AAECAfHwBgSyhweIvget2gfh9gcNs4cH+ZsH6KUHi7EH1rIH1rwHksQHrMYHqskHndkHk9oH+/UHv4wIAAA="
    decoded = decode_deckstring(raw_code, name=entry["name"])
    assert decoded["hero_class"] == "MAGE"
    assert decoded["hero_class_zh"] == "法师"
    assert decoded["format_zh"] == "标准模式"
    assert decoded["total_cards"] == 30
    assert decoded["unique_cards"] == 17
    card_names = {c["name"] for c in decoded["cards"]}
    assert "大法师卡雷" in card_names
    assert "织法者的光辉" in card_names
    assert decoded["code"] != raw_code


def test_builtin_decks_and_multi_paste_parsing():
    decks = list_builtin_decks()
    assert len(decks) >= 50
    first = decks[0]
    prev = preview_builtin_or_custom_deck(deck_name=first["name"])
    assert prev["total_cards"] >= 30

    multi_text = f"{USER_BURN_MAGE_PASTE}\n\n### 第二套\n{decks[1]['code']}\n"
    multi = parse_pasted_decks(multi_text)
    assert len(multi) == 2
    assert multi[0]["name"] == "直伤法"
    assert multi[1]["name"] == "第二套"


def _write_fake_autostone_pt(target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "vocab": {"CARD_A": 1, "CARD_B": 2},
        "config": {"arch_version": 3, "d_model": 64},
        "state_dict": {
            "value_head.weight": torch.zeros(1, 4),
            "pol_head1.weight": torch.zeros(2, 4),
            "pol_head2.weight": torch.zeros(2, 4),
            "state_blocks.0.weight": torch.zeros(4, 4),
        },
    }
    torch.save(payload, target)


def test_training_plan_and_model_lifecycle(tmp_path, monkeypatch):
    # Setup isolated workspace root with official checkpoint
    monkeypatch.syspath_prepend(str(DEFAULT_PILOT_ROOT / "exp"))
    from train_autostone import AutoConfig, AutoStoneNet, save_checkpoint

    model_config = AutoConfig(sem_dim=8, emb_dim=8, d_model=8, n_heads=2, ffn_dim=16,
                              history_layers=1, state_layers=1, policy_hidden=8, value_hidden=8)
    vocab = {"CARD_A": 1, "CARD_B": 2}
    tiny_checkpoint = AutoStoneNet(len(vocab) + 1, model_config)
    ckpt_dir = tmp_path / "HearthPilot" / "checkpoints"
    official_pt = ckpt_dir / "hearthpilot-r12a-eotv3-mild-18k.pt"
    save_checkpoint(official_pt, tiny_checkpoint, vocab)

    monkeypatch.setattr(
        "hpc_sim_pilot.training_service.resolve_hearthpilot_paths",
        lambda: {
            "pilot_root": tmp_path / "HearthPilot",
            "exp_dir": DEFAULT_PILOT_ROOT / "exp",
            "worker_dll": DEFAULT_PILOT_ROOT / "exp" / "bin" / "Release" / "net10.0" / "Experiment.dll",
            "decks_file": DEFAULT_PILOT_ROOT / "exp" / "standard-decks-v3722.json",
            "dotnet_bin": "/usr/local/bin/dotnet",
            "checkpoint": str(official_pt),
        },
    )
    saved_hp_cfg = {}
    monkeypatch.setattr(
        config,
        "save_hearthpilot_settings",
        lambda patch: saved_hp_cfg.update(patch) or dict(saved_hp_cfg),
    )
    monkeypatch.setattr(fsm_action, "_decision_engine", None)
    monkeypatch.setattr(
        "hpc_sim_pilot.planner.HearthPilotPlanner.start_client",
        lambda paths: SimpleNamespace(stop=lambda: None),
    )

    svc = HearthPilotTrainingService(project_root=tmp_path)

    # 1. Plan recommendation scales cleanly up to overnight 8h+ budgets
    short_plan = svc.recommend_plan(budget_minutes=15, mode="online")
    overnight_plan = svc.recommend_plan(budget_minutes=380, mode="online")
    assert short_plan["rounds"] >= 1
    assert overnight_plan["rounds"] > short_plan["rounds"]
    assert overnight_plan["total_games"] > short_plan["total_games"]

    opp_floor_plan = svc.recommend_plan(budget_minutes=30, mode="online", opponent_count=5)
    assert opp_floor_plan["min_games_per_round"] == 10
    assert opp_floor_plan["games_per_round"] >= 10

    # 2. Official discovery
    models = svc.list_models()
    assert len(models) == 1
    assert models[0]["source"] == "official"
    assert models[0]["is_active_inference"] is True

    # 3. Import valid .pt without hijacking active inference
    ext_pt = tmp_path / "ext_weight.pt"
    save_checkpoint(ext_pt, tiny_checkpoint, vocab)
    imp_res = svc.import_model_or_backup(
        filename="custom_mage.pt",
        raw_bytes=ext_pt.read_bytes(),
        custom_name="外部直伤法权重",
    )
    assert imp_res["ok"]
    imp_id = imp_res["model"]["id"]
    assert imp_res["model"]["display_name"] == "外部直伤法权重"
    assert svc.active_inference_model()["source"] == "official"

    # Invalid .pt is rejected cleanly
    with pytest.raises(ValueError, match="权重"):
        svc.import_model_or_backup(filename="bad.pt", raw_bytes=b"not-a-pytorch-file")

    # 4. Rename validation (<= 64 chars)
    renamed = svc.rename_model(imp_id, "直伤法 · 精调 v2")
    assert renamed["display_name"] == "直伤法 · 精调 v2"
    with pytest.raises(ValueError):
        svc.rename_model(imp_id, "a" * 65)

    # 5. Simulated trained run -> .zip backup -> restore preserves eval_report & metadata
    run_dir = tmp_path / "data" / "hearthpilot_training" / "runs" / "train-demo"
    run_dir.mkdir(parents=True, exist_ok=True)
    save_checkpoint(run_dir / "final.pt", tiny_checkpoint, vocab)
    fake_eval = {
        "eval_id": "eval-1",
        "before_model_id": imp_id,
        "before_model_name": renamed["display_name"],
        "after_model_id": "run:train-demo",
        "after_model_name": "直伤法夜间训练",
        "scope": "run",
        "scope_label": "沿用训练卡组与对手",
        "primary_deck_label": "直伤法",
        "opponent_label": "内置 52 套卡组池",
        "games_per_model": 40,
        "valid_games": 40,
        "before_wins": 18,
        "after_wins": 25,
        "before_winrate": 45.0,
        "after_winrate": 62.5,
        "delta_pp": 17.5,
        "verdict": "improved",
        "verdict_label": "训练后胜率提升",
        "mcnemar_p": 0.035,
        "before_ci95": [30.0, 60.0],
        "after_ci95": [47.0, 76.0],
        "first_player": {"before_wins": 10, "before_games": 20, "before_winrate": 50.0, "after_wins": 14, "after_games": 20, "after_winrate": 70.0},
        "second_player": {"before_wins": 8, "before_games": 20, "before_winrate": 40.0, "after_wins": 11, "after_games": 20, "after_winrate": 55.0},
        "flipped_l_to_w": 9,
        "flipped_w_to_l": 2,
        "both_win": 16,
        "both_lose": 13,
        "avg_decision_ms": 42.0,
        "elapsed_sec": 35.0,
        "device": "mps",
        "created_at": 1700000000.0,
    }
    (run_dir / "run_meta.json").write_text(
        json.dumps(
            {
                "model_id": "run:train-demo",
                "display_name": "直伤法夜间训练",
                "source": "trained",
                "created_at": 1700000000.0,
                "primary_deck_label": "直伤法",
                "opponent_label": "自动从内置 52 套卡组池匹配",
                "completed_rounds": 12,
                "total_games": 192,
                "start_model_id": imp_id,
                "eval_report": fake_eval,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    discovered = svc.list_models()
    assert any(m["id"] == "run:train-demo" for m in discovered)

    zip_path, zip_name = svc.build_run_backup_zip("run:train-demo")
    assert zip_path.is_file() and zip_name.endswith(".zip")

    shutil.rmtree(run_dir)
    svc = HearthPilotTrainingService(project_root=tmp_path / "new-install")
    restored = svc.import_model_or_backup(
        filename=zip_name,
        raw_bytes=zip_path.read_bytes(),
    )
    assert restored["ok"] and restored["kind"] == "backup"
    rm = restored["model"]
    assert rm["source"] == "restored"
    assert rm["primary_deck_label"] == "直伤法"
    assert rm["rounds"] == 12
    assert rm["total_games"] == 192
    assert rm["has_saved_eval"] is True
    assert rm["eval_report"]["delta_pp"] == 17.5
    assert rm["eval_report"]["after_model_id"] == rm["id"]
    assert rm["eval_report"]["before_model_id"] == rm["start_model_id"]
    restored_base = svc.get_model(rm["start_model_id"])
    assert restored_base is not None
    assert Path(restored_base["checkpoint_path"]).read_bytes() == ext_pt.read_bytes()

    # 6. Activate inference & revert to official
    act = svc.activate_inference_model(rm["id"])
    assert act["ok"]
    assert "final.pt" in saved_hp_cfg["checkpoint"]

    rev = svc.revert_to_official_model()
    assert rev["ok"]
    assert saved_hp_cfg["checkpoint"] == "hearthpilot-r12a-eotv3-mild-18k.pt"


def test_failed_live_reload_keeps_previous_inference_setting(tmp_path, monkeypatch):
    target = tmp_path / "candidate.pt"
    _write_fake_autostone_pt(target)
    svc = HearthPilotTrainingService(project_root=tmp_path)
    model = dict(id="candidate", checkpoint_path=str(target), source="imported",
                 display_name="candidate", location_display=target.name)
    monkeypatch.setattr(svc, "get_model", lambda _id: model)
    settings = {"checkpoint": "previous.pt"}
    monkeypatch.setattr(config, "save_hearthpilot_settings", lambda patch: settings.update(patch))

    def fail_reload(*args, **kwargs):
        raise RuntimeError("candidate could not start")

    engine = SimpleNamespace(reload_checkpoint=fail_reload)
    monkeypatch.setattr(fsm_action, "_decision_engine", engine)
    with pytest.raises(RuntimeError, match="candidate could not start"):
        svc.activate_inference_model(model["id"])
    assert settings["checkpoint"] == "previous.pt"


def test_incomplete_checkpoint_is_rejected_at_import(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(DEFAULT_PILOT_ROOT / "exp"))
    candidate = tmp_path / "incomplete.pt"
    _write_fake_autostone_pt(candidate)
    svc = HearthPilotTrainingService(project_root=tmp_path)
    with pytest.raises(ValueError, match="权重"):
        svc.import_model_or_backup(filename=candidate.name, raw_bytes=candidate.read_bytes())


def test_paired_evaluation_uses_same_available_opponent_for_both_models(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(DEFAULT_PILOT_ROOT / "exp"))
    import train_autostone as ta

    checkpoint = tmp_path / "model.pt"
    _write_fake_autostone_pt(checkpoint)
    monkeypatch.setattr(ta, "gpu_server", lambda *_: nullcontext(17400))
    commands = []

    def duel(command, *, out_jsonl, **kwargs):
        commands.append(command)
        out_jsonl.write_text('{"Seed":1,"Seat":1,"Winner":1}\n')

    monkeypatch.setattr(training_worker, "_run_dotnet_with_live_progress", duel)
    training_worker.run_paired_evaluation(
        dict(eval_dir=tmp_path, exp_dir=DEFAULT_PILOT_ROOT / "exp",
             before_checkpoint=checkpoint, after_checkpoint=checkpoint,
             dotnet_bin="dotnet", worker_dll="Experiment.dll",
             decks_file="decks.json", device="cpu", games_per_model=4),
        lambda: False,
    )
    assert len(commands) == 2
    assert all("opp_model=gpu:127.0.0.1:17400/0" in cmd for cmd in commands)


def test_paired_report_uses_intersection_even_when_paired_wins_are_zero(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(DEFAULT_PILOT_ROOT / "exp"))
    import train_autostone as ta

    checkpoint = tmp_path / "model.pt"
    _write_fake_autostone_pt(checkpoint)
    monkeypatch.setattr(ta, "gpu_server", lambda *_: nullcontext(17400))
    outcomes = {"before_duel": [(1, 1, 0), (1, 2, 2)], "after_duel": [(1, 1, 1), (1, 2, -1)]}

    def duel(command, *, out_jsonl, **kwargs):
        out_jsonl.write_text(
            "".join(
                json.dumps(dict(Seed=seed, Seat=seat, Winner=winner, Primary="直伤法", Opponent="防战")) + "\n"
                for seed, seat, winner in outcomes[out_jsonl.stem]
            ),
            encoding="utf-8",
        )

    monkeypatch.setattr(training_worker, "_run_dotnet_with_live_progress", duel)
    training_worker.run_paired_evaluation(
        dict(eval_dir=tmp_path, exp_dir=DEFAULT_PILOT_ROOT / "exp",
             before_checkpoint=checkpoint, after_checkpoint=checkpoint,
             dotnet_bin="dotnet", worker_dll="Experiment.dll",
             decks_file="decks.json", device="cpu", games_per_model=4),
        lambda: False,
    )
    report = json.loads((tmp_path / "eval_report.json").read_text(encoding="utf-8"))
    assert (report["valid_games"], report["before_wins"], report["after_wins"]) == (1, 0, 1)
    assert report["second_player"]["before_games"] == 0
    assert report["details"]["before"]["draws"] == 1
    assert report["details"]["after"]["errors"] == 1
    assert report["details"]["by_opponent"][0]["deck"] == "防战"
    assert report["details"]["by_opponent"][0]["games"] == 1


def test_only_one_job_can_enter_worker_startup(tmp_path, monkeypatch):
    svc = HearthPilotTrainingService(project_root=tmp_path)
    monkeypatch.setattr(svc, "environment_overview", lambda: {
        "online_ready": True, "hardware": {"device": "cpu"},
    })
    monkeypatch.setattr(svc, "get_model", lambda model_id: {
        "id": model_id, "display_name": model_id, "checkpoint_path": str(tmp_path / "model.pt"),
    })
    monkeypatch.setattr(svc, "_watch_train_process", lambda *_: None)
    spawning = Event()
    release = Event()
    launches = []
    real_popen = subprocess.Popen

    def launch(*args, **kwargs):
        if not any(m in args[0] for m in ("hpc_sim_pilot.training_worker", "hpc_sim_pilot.training_worker")):
            return real_popen(*args, **kwargs)
        launches.append(args)
        if len(launches) == 1:
            spawning.set()
            assert release.wait(5)
        return SimpleNamespace()

    monkeypatch.setattr("hpc_sim_pilot.training_service.subprocess.Popen", launch)
    params = {"start_model_id": "model", "budget_minutes": 2, "mode": "online"}
    with ThreadPoolExecutor() as executor:
        pending = executor.submit(svc.start_training, params)
        try:
            assert spawning.wait(5)
            with pytest.raises(RuntimeError, match="任务"):
                svc.start_training(params)
            with pytest.raises(RuntimeError, match="任务"):
                svc.start_evaluation({"before_model_id": "model", "after_model_id": "new"})
        finally:
            release.set()
        assert pending.result(timeout=5)["status"] == "running"
    assert len(launches) == 1


def test_learning_curve_uses_matching_benchmarks_for_saved_rounds(tmp_path, monkeypatch):
    official_pt = tmp_path / "HearthPilot" / "checkpoints" / "hearthpilot-r12a-eotv3-mild-18k.pt"
    official_pt.parent.mkdir(parents=True, exist_ok=True)
    official_pt.write_bytes(b"pt")
    from hpc_sim_pilot import training_service as ts_mod
    real_paths = ts_mod.resolve_hearthpilot_paths()
    monkeypatch.setattr(
        ts_mod,
        "resolve_hearthpilot_paths",
        lambda: {**real_paths, "pilot_root": tmp_path / "HearthPilot", "checkpoint": str(official_pt)},
    )
    svc = HearthPilotTrainingService(project_root=tmp_path)
    parent_id = "run:curve-example"
    baseline_id = next(model["id"] for model in svc.list_models() if model["source"] == "official")
    round_id = f"{parent_id}:round:1"
    run = svc._runs_dir / "curve-example"
    run.mkdir()
    for name in ("round-0001.pt", "final.pt"):
        (run / name).touch()
    (run / "run_meta.json").write_text(json.dumps({
        "model_id": parent_id, "display_name": "直伤法", "start_model_id": baseline_id,
        "completed_rounds": 3, "total_games": 20, "mode": "online",
        "metrics_history": [{"round": n, "games": games} for n, games in enumerate((4, 6, 10), 1)],
    }))
    deck_file = run / "decks.json"
    deck_file.write_text("{}")

    for n, changes in enumerate((
        {},
        {"scope": "pool"},
        {"games_per_model": 500, "valid_games": 500},
        {"before_model_id": "some-other-model"},
        {"valid_games": 39},
    )):
        evaluation = svc._evals_dir / f"eval-{n}"
        evaluation.mkdir()
        (evaluation / "eval_report.json").write_text(json.dumps({
            "eval_id": f"eval-{n}", "created_at": n, "before_model_id": baseline_id,
            "after_model_id": round_id, "scope": "run", "games_per_model": 40, "valid_games": 40,
            "after_winrate": 65, "after_ci95": [50, 78], "first_seed": 6800000,
            "suite_digest": "44136fa355b3678a1146ad16f7e8649e94fb4fc21fe77e8310c060f61caaff8a",
            **changes,
        }))

    curve = svc.learning_curve(parent_id)
    assert [row["cumulative_games"] for row in curve["rounds"]] == [4, 10, 20]
    assert [row["model_id"] for row in curve["rounds"]] == [round_id, None, parent_id]
    assert curve["rounds"][0]["benchmark"]["eval_id"] == "eval-0"
    assert svc._evaluation_model(round_id)["checkpoint_path"] == str(run / "round-0001.pt")


def test_round_comparison_uses_saved_matchups_and_500_games(monkeypatch, tmp_path):
    svc = HearthPilotTrainingService(project_root=tmp_path)
    run = svc._runs_dir / "round-comparison"
    run.mkdir()
    parent_id = "run:round-comparison"
    for name in ("round-0001.pt", "final.pt"):
        (run / name).touch()
    (run / "run_meta.json").write_text(json.dumps({
        "model_id": parent_id, "completed_rounds": 2, "primary_deck": "直伤法", "opponent_label": "防战",
    }))
    (run / "decks.json").write_text("{}")
    monkeypatch.setattr(svc, "environment_overview", lambda: {
        "online_ready": True, "hardware": {"device": "mps"},
    })
    monkeypatch.setattr(svc, "_watch_eval_process", lambda *_: None)
    monkeypatch.setattr("hpc_sim_pilot.training_service.subprocess.Popen", lambda *a, **k: SimpleNamespace())
    result = svc.start_evaluation({
        "before_model_id": f"{parent_id}:round:1", "after_model_id": parent_id,
        "scope": "run", "games_per_model": 500,
    })
    spec = json.loads((svc._evals_dir / result["eval_id"] / "job.json").read_text(encoding="utf-8"))
    assert spec["before_checkpoint"] == str(run / "round-0001.pt")
    assert spec["after_checkpoint"] == str(run / "final.pt")
    assert (spec["games_per_model"], spec["primary_deck"], spec["opponent_label"]) == (500, "直伤法", "防战")
    assert spec["first_seed"] == 6801000


def test_training_tail_caps_large_lines_and_reads_only_new_entries(tmp_path):
    svc = HearthPilotTrainingService(project_root=tmp_path)
    svc._train_state["run_id"] = "first"
    with svc._lock:
        for n in range(750):
            svc._append_train_log_locked("训练", f"{n} " + "训" * 5000)
    latest = svc.training_status()["logs"][-1]
    assert len(latest["message"].encode("utf-8")) <= 2048
    snapshot = svc.training_log_tail(0, "")
    assert len(snapshot["lines"]) == 120
    assert snapshot["lines"][-1]["seq"] == 750
    assert svc.training_log_tail(snapshot["seq"], snapshot["stream_id"])["lines"] == []

    with svc._lock:
        svc._train_state = {**svc._empty_train_state(), "run_id": "second"}
        svc._append_train_log_locked("启动", "new run")
    restarted = svc.training_log_tail(snapshot["seq"], snapshot["stream_id"])
    assert restarted["stream_id"] == "second"
    assert [row["message"] for row in restarted["lines"]] == ["new run"]


def test_simulator_drains_large_output_and_relays_logs_before_finishing(tmp_path, monkeypatch):
    monkeypatch.setattr(training_worker, "emit_log", lambda tag, text: events.append((tag, text)))
    events = []
    output = tmp_path / "games.jsonl"
    program = """
import sys
import time
from pathlib import Path
print("simulator is working", flush=True)
print("x" * 1024 * 1024, file=sys.stderr, flush=True)
time.sleep(0.5)
Path(sys.argv[1]).write_text("{}\\n")
"""
    deadline = time.monotonic() + 4.0
    progress = []
    training_worker._run_dotnet_with_live_progress(
        [sys.executable, "-u", "-c", program, str(output)],
        cwd=tmp_path, env={}, out_jsonl=output, expected_games=1,
        should_stop=lambda: time.monotonic() > deadline,
        on_progress=lambda done, _total: progress.append((done, list(events))),
    )
    assert progress[-1][0] == 1
    assert ("模拟器", "simulator is working") in progress[-1][1]
    assert all(len(text.encode("utf-8")) <= 2048 for _, text in events)


def test_console_log_pages_catch_up_without_skipping_and_reset_after_restart():
    entries = [{"seq": seq} for seq in range(1, 301)]
    first = log_page(entries, 300, "console", 10, "console")
    assert [row["seq"] for row in first["lines"]] == list(range(11, 131))
    assert first["seq"] == 130 and first["has_more"]
    second = log_page(entries, 300, "console", first["seq"], first["stream_id"])
    assert second["lines"][0]["seq"] == 131
    restarted = log_page(entries, 300, "new-console", 20, "console")
    assert restarted["lines"][0]["seq"] == 181 and not restarted["has_more"]


def test_delete_run_removes_weights_and_archive_but_preserves_a_registered_reference(tmp_path):
    svc = HearthPilotTrainingService(project_root=tmp_path)
    run = svc._runs_dir / "restored-demo"
    reference = run / "references" / "0.pt"
    reference.parent.mkdir(parents=True)
    reference.touch()
    for name in ("final.pt", "round-0001.pt", "train.log"):
        (run / name).touch()
    model_id = "run:restored-demo"
    (run / "run_meta.json").write_text(json.dumps({"model_id": model_id, "source": "restored"}))
    svc._write_index_raw({
        "import:reference": {
            "id": "import:reference", "checkpoint_path": str(reference),
            "display_name": "基准权重", "source": "imported",
        },
    })

    result = svc.delete_model(model_id)

    assert result["ok"]
    assert svc.get_model(model_id) is None
    assert not (run / "round-0001.pt").exists()
    assert not (run / "train.log").exists()
    assert svc.get_model("import:reference")["checkpoint_path"] == str(reference)
    assert reference.is_file()


def test_delete_protects_active_model_and_checkpoint_used_by_evaluation(tmp_path, monkeypatch):
    svc = HearthPilotTrainingService(project_root=tmp_path)
    run = svc._runs_dir / "in-use"
    run.mkdir()
    target = run / "final.pt"
    target.touch()
    model_id = "run:in-use"
    (run / "run_meta.json").write_text(json.dumps({"model_id": model_id, "completed_rounds": 2}))
    from hpc_sim_pilot import training_service as module
    actual_paths = module.resolve_hearthpilot_paths()
    monkeypatch.setattr(module, "resolve_hearthpilot_paths", lambda: {**actual_paths, "checkpoint": target})
    with pytest.raises(RuntimeError, match="推理"):
        svc.delete_model(model_id)

    monkeypatch.setattr(module, "resolve_hearthpilot_paths", lambda: actual_paths)
    svc._eval_proc = SimpleNamespace()
    svc._eval_state.update(before_model_id=f"{model_id}:round:1")
    with pytest.raises(RuntimeError, match="评测"):
        svc.delete_model(model_id)
    assert target.is_file()


def test_delete_restores_the_weight_if_the_registry_update_fails(tmp_path, monkeypatch):
    svc = HearthPilotTrainingService(project_root=tmp_path)
    checkpoint = svc._imported_dir / "import-file" / "model.pt"
    checkpoint.parent.mkdir()
    checkpoint.touch()
    model_id = "import:rollback"
    svc._write_index_raw({
        model_id: {"id": model_id, "source": "imported", "checkpoint_path": str(checkpoint)},
    })
    assert svc.get_model(model_id)

    def write_failure(_):
        raise OSError("write failed")

    monkeypatch.setattr(svc, "_write_index_raw", write_failure)
    with pytest.raises(OSError, match="write failed"):
        svc.delete_model(model_id)
    assert checkpoint.is_file()
    assert svc.get_model(model_id)


def test_release_accelerator_memory_invokes_gc_and_device_cache(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(training_worker.gc, "collect", lambda: calls.append("gc") or 0)

    fake_mps = SimpleNamespace(
        synchronize=lambda: calls.append("mps.sync"),
        empty_cache=lambda: calls.append("mps.empty"),
    )
    monkeypatch.setattr(training_worker.torch, "mps", fake_mps, raising=False)
    monkeypatch.setattr(training_worker.torch.cuda, "is_available", lambda: True)
    monkeypatch.setattr(training_worker.torch.cuda, "empty_cache", lambda: calls.append("cuda.empty"))

    training_worker._release_accelerator_memory("mps")
    assert calls == ["gc", "mps.sync", "mps.empty"]

    calls.clear()
    training_worker._release_accelerator_memory("cuda")
    assert calls == ["gc", "cuda.empty"]

    calls.clear()
    training_worker._release_accelerator_memory("cpu")
    assert calls == ["gc"]

    # Errors in backend empty_cache must be swallowed safely
    broken_mps = SimpleNamespace(
        synchronize=lambda: (_ for _ in ()).throw(RuntimeError("mps busy")),
        empty_cache=lambda: (_ for _ in ()).throw(RuntimeError("mps error")),
    )
    monkeypatch.setattr(training_worker.torch, "mps", broken_mps, raising=False)
    training_worker._release_accelerator_memory("mps")


def test_prune_intermediate_checkpoints_keeps_short_runs_intact(tmp_path):
    for rnd in range(1, 21):
        (tmp_path / f"round-{rnd:04d}.pt").write_bytes(b"pt")
    removed = training_worker._prune_intermediate_checkpoints(
        tmp_path,
        completed_rounds=20,
        total_rounds=20,
    )
    assert removed == 0
    assert len(list(tmp_path.glob("round-*.pt"))) == 20


def test_prune_intermediate_checkpoints_preserves_milestones_pool_and_learning_curve(tmp_path, monkeypatch):
    official_pt = tmp_path / "HearthPilot" / "checkpoints" / "hearthpilot-r12a-eotv3-mild-18k.pt"
    official_pt.parent.mkdir(parents=True, exist_ok=True)
    official_pt.write_bytes(b"pt")
    from hpc_sim_pilot import training_service as ts_mod
    real_paths = ts_mod.resolve_hearthpilot_paths()
    monkeypatch.setattr(
        ts_mod,
        "resolve_hearthpilot_paths",
        lambda: {**real_paths, "pilot_root": tmp_path / "HearthPilot", "checkpoint": str(official_pt)},
    )
    svc = HearthPilotTrainingService(project_root=tmp_path)
    run_dir = svc._runs_dir / "long-run-100"
    run_dir.mkdir(parents=True)
    (run_dir / "final.pt").write_bytes(b"final")

    # Mid-run at round 35 with active opponent pool [30..35]
    for rnd in range(1, 36):
        (run_dir / f"round-{rnd:04d}.pt").write_bytes(b"pt")
    active_pool = [run_dir / f"round-{rnd:04d}.pt" for rnd in range(30, 36)]
    removed_mid = training_worker._prune_intermediate_checkpoints(
        run_dir,
        completed_rounds=35,
        total_rounds=100,
        protected_paths=[run_dir / "final.pt", *active_pool],
    )
    remaining_mid = sorted(int(p.stem.removeprefix("round-")) for p in run_dir.glob("round-*.pt"))
    assert remaining_mid == [1, 10, 20, 30, 31, 32, 33, 34, 35]
    assert removed_mid == 35 - len(remaining_mid)

    # Complete all 100 rounds and prune final unreferenced pool checkpoints
    for rnd in range(36, 101):
        (run_dir / f"round-{rnd:04d}.pt").write_bytes(b"pt")
    training_worker._prune_intermediate_checkpoints(
        run_dir,
        completed_rounds=100,
        total_rounds=100,
        protected_paths=[run_dir / "final.pt", run_dir / "round-0100.pt"],
    )
    remaining_final = sorted(int(p.stem.removeprefix("round-")) for p in run_dir.glob("round-*.pt"))
    assert remaining_final == [1, 10, 20, 30, 40, 50, 60, 70, 80, 90, 100]

    # Verify learning_curve handles pruned rounds cleanly without breaking milestones
    parent_id = "run:long-run-100"
    baseline_id = next(m["id"] for m in svc.list_models() if m["source"] == "official")
    (run_dir / "run_meta.json").write_text(
        json.dumps(
            {
                "model_id": parent_id,
                "display_name": "直伤法长训",
                "start_model_id": baseline_id,
                "completed_rounds": 100,
                "total_games": 2400,
                "mode": "online",
                "metrics_history": [{"round": r, "games": 24} for r in range(1, 101)],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (run_dir / "decks.json").write_text("{}", encoding="utf-8")

    curve = svc.learning_curve(parent_id)
    assert len(curve["rounds"]) == 100
    evaluable_rounds = [row["round"] for row in curve["rounds"] if row["model_id"] is not None]
    assert evaluable_rounds == [1, 10, 20, 30, 40, 50, 60, 70, 80, 90, 100]
    assert curve["rounds"][-1]["model_id"] == parent_id
    assert curve["rounds"][9]["model_id"] == f"{parent_id}:round:10"
    assert curve["rounds"][1]["model_id"] is None


def test_list_training_and_evaluation_jobs_and_detail_endpoints(tmp_path):
    svc = HearthPilotTrainingService(project_root=tmp_path)

    # 1. Completed training run with metrics, logs, and saved eval summary
    done_run = svc._runs_dir / "train-done"
    done_run.mkdir(parents=True)
    (done_run / "final.pt").write_bytes(b"pt")
    (done_run / "decks.json").write_text("{}", encoding="utf-8")
    (done_run / "train.log").write_text(
        "[12:30:00] [启动] 开始训练\n[12:31:00] [保存] 第 10 轮权重已保存\n",
        encoding="utf-8",
    )
    (done_run / "job.json").write_text(
        json.dumps(
            {
                "run_id": "train-done",
                "mode": "online",
                "device": "mps",
                "decks_file": str(done_run / "decks.json"),
                "rounds": 10,
                "games_per_round": 24,
                "budget_minutes": 60,
                "lr": 3e-5,
                "rollout_k": 16,
            }
        ),
        encoding="utf-8",
    )
    (done_run / "run_meta.json").write_text(
        json.dumps(
            {
                "run_id": "train-done",
                "model_id": "run:train-done",
                "display_name": "直伤法-已完成",
                "status": "completed",
                "mode": "online",
                "device": "mps",
                "created_at": 1700000100.0,
                "start_model_id": "official:base",
                "start_model_name": "官方 R12a",
                "budget_minutes": 60,
                "rounds": 10,
                "completed_rounds": 10,
                "games_per_round": 24,
                "total_games": 240,
                "elapsed_sec": 900.0,
                "primary_deck_label": "直伤法",
                "opponent_label": "自动从内置 52 套卡组池匹配",
                "metrics_history": [{"round": 10, "pg_loss": 0.55, "vf_loss": 0.42, "entropy": 0.57}],
                "eval_report": {
                    "eval_id": "eval-done",
                    "before_winrate": 49.6,
                    "after_winrate": 56.8,
                    "delta_pp": 7.2,
                    "verdict": "improved",
                    "verdict_label": "训练后胜率提升",
                    "valid_games": 250,
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    # 2. Paused resumable training run (must sort ahead of completed)
    paused_run = svc._runs_dir / "train-paused"
    paused_run.mkdir(parents=True)
    (paused_run / "final.pt").write_bytes(b"pt")
    (paused_run / "round-0004.pt").write_bytes(b"pt")
    (paused_run / "decks.json").write_text("{}", encoding="utf-8")
    (paused_run / "job.json").write_text(
        json.dumps(
            {
                "run_id": "train-paused",
                "mode": "online",
                "device": "mps",
                "decks_file": str(paused_run / "decks.json"),
                "rounds": 20,
                "games_per_round": 16,
                "budget_minutes": 90,
            }
        ),
        encoding="utf-8",
    )
    (paused_run / "resume_state.json").write_text(
        json.dumps(
            {
                "status": "paused",
                "completed_rounds": 4,
                "total_rounds": 20,
                "total_games": 64,
                "elapsed_sec": 300.0,
                "latest_checkpoint": str(paused_run / "round-0004.pt"),
                "updated_at": 1700000050.0,
            }
        ),
        encoding="utf-8",
    )
    (paused_run / "run_meta.json").write_text(
        json.dumps(
            {
                "run_id": "train-paused",
                "model_id": "run:train-paused",
                "display_name": "脏牧-已暂停",
                "status": "paused",
                "created_at": 1700000010.0,
                "primary_deck_label": "脏牧",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    tr_jobs = svc.list_training_jobs()
    assert [j["run_id"] for j in tr_jobs] == ["train-paused", "train-done"]
    assert tr_jobs[0]["status"] == "paused" and tr_jobs[0]["can_resume"] is True
    assert tr_jobs[1]["status"] == "completed" and tr_jobs[1]["eval_summary"]["delta_pp"] == 7.2
    assert tr_jobs[1]["latest_metrics"]["pg_loss"] == 0.55

    logs_res = svc.get_training_job_logs("train-done", limit=50)
    assert logs_res["ok"] and len(logs_res["lines"]) == 2
    assert logs_res["lines"][0]["tag"] == "启动"
    with pytest.raises(ValueError):
        svc.get_training_job_logs("../escape")

    # 3. Evaluation jobs: completed + stopped
    eval_done = svc._evals_dir / "eval-done"
    eval_done.mkdir(parents=True)
    (eval_done / "job.json").write_text(
        json.dumps(
            {
                "eval_id": "eval-done",
                "before_model_id": "official:base",
                "before_model_name": "官方 R12a",
                "after_model_id": "run:train-done",
                "after_model_name": "直伤法-已完成",
                "scope": "run",
                "scope_label": "沿用训练卡组与对手",
                "games_per_model": 250,
                "device": "mps",
                "first_seed": 6801000,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (eval_done / "eval_report.json").write_text(
        json.dumps(
            {
                "eval_id": "eval-done",
                "created_at": 1700000200.0,
                "before_model_id": "official:base",
                "before_model_name": "官方 R12a",
                "after_model_id": "run:train-done",
                "after_model_name": "直伤法-已完成",
                "scope": "run",
                "scope_label": "沿用训练卡组与对手",
                "primary_deck_label": "直伤法",
                "opponent_label": "自动从内置 52 套卡组池匹配",
                "games_per_model": 250,
                "valid_games": 250,
                "before_wins": 124,
                "after_wins": 142,
                "before_winrate": 49.6,
                "after_winrate": 56.8,
                "delta_pp": 7.2,
                "verdict": "improved",
                "verdict_label": "训练后胜率提升",
                "mcnemar_p": 0.082,
                "flipped_l_to_w": 57,
                "flipped_w_to_l": 39,
                "elapsed_sec": 560.0,
                "device": "mps",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    eval_stopped = svc._evals_dir / "eval-stopped"
    eval_stopped.mkdir(parents=True)
    (eval_stopped / "stop.flag").write_text("1", encoding="utf-8")
    (eval_stopped / "job.json").write_text(
        json.dumps(
            {
                "eval_id": "eval-stopped",
                "before_model_id": "official:base",
                "before_model_name": "官方 R12a",
                "after_model_id": "run:train-paused",
                "after_model_name": "脏牧-已暂停",
                "scope": "pool",
                "games_per_model": 40,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    ev_jobs = svc.list_evaluation_jobs()
    assert [j["eval_id"] for j in ev_jobs] == ["eval-done", "eval-stopped"]
    assert ev_jobs[0]["status"] == "completed" and ev_jobs[0]["has_report"] is True
    assert ev_jobs[0]["delta_pp"] == 7.2
    assert ev_jobs[1]["status"] == "stopped" and ev_jobs[1]["has_report"] is False

    rep_res = svc.get_evaluation_report("eval-done")
    assert rep_res["ok"] and rep_res["report"]["after_winrate"] == 56.8

    with pytest.raises(ValueError):
        svc.get_evaluation_report("eval-stopped")
    with pytest.raises(ValueError):
        svc.get_evaluation_report("../escape")

    svc.update_job_list_record("training", "train-done", name=" 新训练任务名 ")
    svc.update_job_list_record("evaluation", "eval-done", name="新评测任务名")
    assert svc.list_training_jobs()[1]["display_name"] == "新训练任务名"
    assert svc.list_evaluation_jobs()[0]["display_name"] == "新评测任务名"
    svc.update_job_list_record("training", "train-done")
    svc.update_job_list_record("evaluation", "eval-done")
    assert [job["run_id"] for job in svc.list_training_jobs()] == ["train-paused"]
    assert [job["eval_id"] for job in svc.list_evaluation_jobs()] == ["eval-stopped"]
    assert svc.get_training_job_logs("train-done")["ok"]
    assert svc.get_model("run:train-done") is not None
    assert svc.get_evaluation_report("eval-done")["report"]["after_winrate"] == 56.8
    with pytest.raises(ValueError):
        svc.update_job_list_record("training", "../escape")
    svc._eval_state.update(status="running", eval_id="eval-stopped")
    with pytest.raises(RuntimeError, match="任务正在运行"):
        svc.update_job_list_record("evaluation", "eval-stopped")


def test_online_training_worker_pause_and_resume_preserves_anchor_optimizer_and_seeds(
    tmp_path, monkeypatch
):
    monkeypatch.syspath_prepend(str(DEFAULT_PILOT_ROOT / "exp"))
    import train_autostone as ta
    import autostone_gpu_server as gpu_srv

    model_config = ta.AutoConfig(
        sem_dim=8, emb_dim=8, d_model=8, n_heads=2, ffn_dim=16,
        history_layers=1, state_layers=1, policy_hidden=8, value_hidden=8,
    )
    vocab = {"CARD_A": 1, "CARD_B": 2}
    init_net = ta.AutoStoneNet(len(vocab) + 1, model_config)
    init_pt = tmp_path / "init.pt"
    ta.save_checkpoint(init_pt, init_net, vocab)

    run_dir = tmp_path / "run-online-pr"
    run_dir.mkdir(parents=True)
    decks_file = run_dir / "decks.json"
    decks_file.write_text(json.dumps({"直伤法": "AAE..."}), encoding="utf-8")

    fake_game = {"Seed": 1, "Seat": 0, "Winner": 0, "Steps": [{"a": 1}]}
    recorded_seeds: list[int] = []
    recorded_lrs: list[float] = []
    loaded_ckpts: list[Path] = []
    events: list[tuple[str, dict]] = []

    orig_load = ta.load_checkpoint

    def tracked_load(path, device, *a, **k):
        loaded_ckpts.append(Path(path).resolve())
        return orig_load(path, device, *a, **k)

    def fake_worker_command(_args, _mode, **opts):
        recorded_seeds.append(int(opts["first"]))
        return ["fake-dotnet", str(opts["out"])]

    def fake_run_dotnet(cmd, *, out_jsonl, expected_games, on_progress, **_k):
        out_jsonl.parent.mkdir(parents=True, exist_ok=True)
        out_jsonl.write_text(
            "\n".join(json.dumps(fake_game) for _ in range(expected_games)) + "\n",
            encoding="utf-8",
        )
        on_progress(expected_games, expected_games)

    def fake_online_update(model, anchor, rollout_policy, optimizer, sub_group, vocab_arg, args, *rest):
        # Touch a real parameter step so AdamW populates optimizer.state_dict()
        recorded_lrs.append(float(optimizer.param_groups[0]["lr"]))
        optimizer.zero_grad(set_to_none=True)
        loss = sum(p.square().sum() for p in model.parameters()) * 1e-6
        loss.backward()
        optimizer.step()
        return [{"pg_loss": 0.42, "vf_loss": 0.21, "entropy": 0.65, "policy_steps": 12}]

    monkeypatch.setattr(ta, "load_checkpoint", tracked_load)
    monkeypatch.setattr(ta, "gpu_server", lambda *a, **k: nullcontext(49999))
    monkeypatch.setattr(ta, "worker_command", fake_worker_command)
    monkeypatch.setattr(ta, "opponent_shards", lambda args, pool, rng: [("self", args.rollout_seeds, None)])
    monkeypatch.setattr(ta, "read_games", lambda paths: [dict(fake_game), dict(fake_game)])
    monkeypatch.setattr(ta, "split_own_games", lambda games: (list(games), []))
    monkeypatch.setattr(ta, "grouped_advantages", lambda games, _k: (torch.full((len(games),), 0.1), None))
    monkeypatch.setattr(ta, "batches", lambda idxs, _bs: [idxs])
    monkeypatch.setattr(ta, "online_update", fake_online_update)
    monkeypatch.setattr(gpu_srv, "control_rpc", lambda *a, **k: {"ok": True})
    monkeypatch.setattr(training_worker, "_run_dotnet_with_live_progress", fake_run_dotnet)
    monkeypatch.setattr(training_worker, "emit_event", lambda etype, **kw: events.append((etype, kw)))

    pause_flag = run_dir / "pause.flag"
    job = {
        "job_type": "train",
        "run_id": "run-online-pr",
        "mode": "online",
        "device": "cpu",
        "exp_dir": str(DEFAULT_PILOT_ROOT / "exp"),
        "run_dir": str(run_dir),
        "start_checkpoint": str(init_pt),
        "dotnet_bin": "/usr/bin/true",
        "worker_dll": "/usr/bin/true",
        "decks_file": str(decks_file),
        "primary_deck": "直伤法",
        "rounds": 3,
        "games_per_round": 2,
        "budget_minutes": 30,
        "rollout_k": 4,
        "update_epochs": 1,
        "lr": 1e-4,
        "first_seed": 6900000,
    }

    # Trigger pause as soon as round 1 finishes saving
    def pause_after_round_1():
        return (run_dir / "round-0001.pt").is_file() or pause_flag.exists()

    rc1 = training_worker.run_online_training(job, should_stop=lambda: False, should_pause=pause_after_round_1)
    assert rc1 == 0
    assert any(et == "paused" and payload["completed_rounds"] == 1 and payload["can_resume"] for et, payload in events)
    assert (run_dir / "round-0001.pt").is_file()
    assert (run_dir / "final.pt").is_file()
    assert (run_dir / training_worker.OPTIMIZER_STATE_FILENAME).is_file()

    resume_state = json.loads((run_dir / training_worker.RESUME_STATE_FILENAME).read_text(encoding="utf-8"))
    assert resume_state["status"] == "paused"
    assert resume_state["completed_rounds"] == 1
    assert resume_state["next_round"] == 2
    assert Path(resume_state["anchor_checkpoint"]).resolve() == init_pt.resolve()
    assert Path(resume_state["latest_checkpoint"]).resolve() == (run_dir / "round-0001.pt").resolve()
    assert len(resume_state["pool"]) >= 2
    assert len(resume_state["replay_rounds_files"]) == 1
    assert recorded_seeds == [6900000]

    # Resume same run from round 2 -> 3
    events.clear()
    loaded_ckpts.clear()
    resumed_job = {**job, "resume": True, "resume_state": resume_state}
    rc2 = training_worker.run_online_training(resumed_job, should_stop=lambda: False, should_pause=lambda: False)
    assert rc2 == 0

    # Must load round-0001.pt as learner and original init.pt as KL anchor
    assert loaded_ckpts[:2] == [(run_dir / "round-0001.pt").resolve(), init_pt.resolve()]
    # Seeds must advance cleanly without repeating round 1 (seeds_per_round == 1)
    assert recorded_seeds == [6900000, 6900001, 6900002]
    # LR must decay monotonically across resumed rounds (r=1 -> 1e-4, r=2 -> mid, r=3 -> 2e-5)
    assert len(recorded_lrs) == 3
    assert recorded_lrs[0] > recorded_lrs[1] > recorded_lrs[2]
    assert any(
        et == "completed" and payload["completed_rounds"] == 3 and payload["can_resume"] is False
        for et, payload in events
    )
    final_rs = json.loads((run_dir / training_worker.RESUME_STATE_FILENAME).read_text(encoding="utf-8"))
    assert final_rs["status"] == "completed"
    assert final_rs["completed_rounds"] == 3


def test_offline_training_worker_pause_and_resume(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(DEFAULT_PILOT_ROOT / "exp"))
    import train_autostone as ta

    model_config = ta.AutoConfig(
        sem_dim=8, emb_dim=8, d_model=8, n_heads=2, ffn_dim=16,
        history_layers=1, state_layers=1, policy_hidden=8, value_hidden=8,
    )
    vocab = {"CARD_A": 1, "CARD_B": 2}
    init_net = ta.AutoStoneNet(len(vocab) + 1, model_config)
    init_pt = tmp_path / "offline-init.pt"
    ta.save_checkpoint(init_pt, init_net, vocab)

    rollout_dir = tmp_path / "offline_rollouts"
    rollout_dir.mkdir()
    (rollout_dir / "games.jsonl").write_text(
        json.dumps({"Seed": 1, "Seat": 0, "Winner": 0, "Steps": [{"a": 1}]}) + "\n",
        encoding="utf-8",
    )

    run_dir = tmp_path / "run-offline-pr"
    run_dir.mkdir()
    events: list[tuple[str, dict]] = []
    epochs_seen: list[int] = []

    def fake_online_update(model, anchor, init_policy, optimizer, group, vocab_arg, args, *rest, **kw):
        optimizer.zero_grad(set_to_none=True)
        loss = sum(p.square().sum() for p in model.parameters()) * 1e-6
        loss.backward()
        optimizer.step()
        return [{"pg_loss": 0.3, "vf_loss": 0.15, "entropy": 0.5, "policy_steps": 4}]

    monkeypatch.setattr(ta, "online_update", fake_online_update)
    monkeypatch.setattr(
        training_worker,
        "emit_event",
        lambda etype, **kw: (
            events.append((etype, kw)),
            epochs_seen.append(int(kw["round"])) if etype == "round_saved" else None,
        ),
    )

    job = {
        "job_type": "train",
        "run_id": "run-offline-pr",
        "mode": "offline",
        "device": "cpu",
        "exp_dir": str(DEFAULT_PILOT_ROOT / "exp"),
        "run_dir": str(run_dir),
        "start_checkpoint": str(init_pt),
        "rollout_dir": str(rollout_dir),
        "rounds": 3,
        "budget_minutes": 30,
        "lr": 1e-4,
    }

    rc1 = training_worker.run_offline_training(
        job,
        should_stop=lambda: False,
        should_pause=lambda: (run_dir / "round-0001.pt").is_file(),
    )
    assert rc1 == 0
    assert epochs_seen == [1]
    assert any(et == "paused" and payload["completed_rounds"] == 1 for et, payload in events)

    rs = json.loads((run_dir / training_worker.RESUME_STATE_FILENAME).read_text(encoding="utf-8"))
    assert rs["status"] == "paused"
    assert rs["next_round"] == 2

    events.clear()
    rc2 = training_worker.run_offline_training(
        {**job, "resume": True, "resume_state": rs},
        should_stop=lambda: False,
        should_pause=lambda: False,
    )
    assert rc2 == 0
    assert epochs_seen == [1, 2, 3]
    assert any(et == "completed" and payload["completed_rounds"] == 3 for et, payload in events)


def test_training_service_pause_reboot_restore_and_resume_same_run(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(DEFAULT_PILOT_ROOT / "exp"))
    from train_autostone import AutoConfig, AutoStoneNet, save_checkpoint

    model_config = AutoConfig(
        sem_dim=8, emb_dim=8, d_model=8, n_heads=2, ffn_dim=16,
        history_layers=1, state_layers=1, policy_hidden=8, value_hidden=8,
    )
    vocab = {"CARD_A": 1, "CARD_B": 2}
    tiny_net = AutoStoneNet(len(vocab) + 1, model_config)
    official_pt = tmp_path / "HearthPilot" / "checkpoints" / "hearthpilot-r12a-eotv3-mild-18k.pt"
    save_checkpoint(official_pt, tiny_net, vocab)

    monkeypatch.setattr(
        "hpc_sim_pilot.training_service.resolve_hearthpilot_paths",
        lambda: {
            "pilot_root": tmp_path / "HearthPilot",
            "exp_dir": DEFAULT_PILOT_ROOT / "exp",
            "worker_dll": DEFAULT_PILOT_ROOT / "exp" / "bin" / "Release" / "net10.0" / "Experiment.dll",
            "decks_file": DEFAULT_PILOT_ROOT / "exp" / "standard-decks-v3722.json",
            "dotnet_bin": "/usr/local/bin/dotnet",
            "checkpoint": str(official_pt),
        },
    )

    fake_worker_script = tmp_path / "fake_train_worker.py"
    fake_worker_script.write_text(
        """
import json, os, sys, time
from pathlib import Path

job_path = Path(sys.argv[sys.argv.index("--job-file") + 1])
job = json.loads(job_path.read_text(encoding="utf-8"))
run_dir = Path(job["run_dir"])
pause_file = Path(job["pause_file"])
rounds = int(job["rounds"])
rs = job.get("resume_state") or {}
completed = int(rs.get("completed_rounds") or 0) if job.get("resume") else 0
total_games = int(rs.get("total_games") or 0) if job.get("resume") else 0
elapsed = float(rs.get("elapsed_sec") or 0.0) if job.get("resume") else 0.0

def emit(et, **kw):
    print("__HP_EVENT__" + json.dumps({"type": et, **kw}, ensure_ascii=False), flush=True)

for r in range(completed + 1, rounds + 1):
    emit("progress", round=r, total_rounds=rounds, completed_rounds=completed, stage=0, stage_label="模拟对局", games_done=0, games_target=2, current_text=f"第 {r} 轮")
    ckpt = run_dir / f"round-{r:04d}.pt"
    final = run_dir / "final.pt"
    ckpt.write_bytes(b"fake-ckpt-" + str(r).encode())
    final.write_bytes(b"fake-ckpt-" + str(r).encode())
    completed = r
    total_games += 2
    elapsed += 5.0
    (run_dir / "resume_state.json").write_text(json.dumps({
        "version": 1, "run_id": job["run_id"], "mode": job["mode"],
        "status": "completed" if r >= rounds else "running",
        "completed_rounds": completed, "total_rounds": rounds, "next_round": completed + 1,
        "total_games": total_games, "elapsed_sec": elapsed,
        "budget_minutes": job["budget_minutes"],
        "anchor_checkpoint": job["start_checkpoint"], "latest_checkpoint": str(ckpt),
        "optimizer_path": "", "pool": [], "replay_rounds_files": [], "first_seed": job["first_seed"],
        "updated_at": time.time(),
    }), encoding="utf-8")
    emit("round_saved", round=r, total_rounds=rounds, completed_rounds=completed, checkpoint=str(final), round_checkpoint=str(ckpt), games=2, total_games=total_games, elapsed_sec=elapsed, metrics={"round": r, "games": 2, "policy_steps": 10, "pg_loss": 0.5 / r, "vf_loss": 0.2 / r, "entropy": 0.6, "lr": 3e-5, "round_seconds": 5.0})
    if not job.get("resume") and r == 1:
        # Hold cleanly until test triggers pause_training()
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and not pause_file.exists():
            time.sleep(0.05)
        if pause_file.exists():
            state = json.loads((run_dir / "resume_state.json").read_text(encoding="utf-8"))
            state["status"] = "paused"
            (run_dir / "resume_state.json").write_text(json.dumps(state), encoding="utf-8")
            emit("paused", ok=True, paused_by_user=True, can_resume=True, completed_rounds=completed, total_rounds=rounds, total_games=total_games, checkpoint=str(final), elapsed_sec=elapsed)
            sys.exit(0)

emit("completed", ok=True, stopped_by_user=False, stopped_by_budget=False, can_resume=False, completed_rounds=completed, total_rounds=rounds, total_games=total_games, checkpoint=str(run_dir / "final.pt"), elapsed_sec=elapsed)
""",
        encoding="utf-8",
    )

    orig_popen = subprocess.Popen

    def fake_popen(cmd, *a, **k):
        if "-m" in cmd and any(m in cmd for m in ("hpc_sim_pilot.training_worker", "hpc_sim_pilot.training_worker")):
            idx = cmd.index("--job-file")
            return orig_popen([sys.executable, "-u", str(fake_worker_script), "--job-file", cmd[idx + 1]], *a, **k)
        return orig_popen(cmd, *a, **k)

    monkeypatch.setattr("hpc_sim_pilot.training_service.subprocess.Popen", fake_popen)

    svc = HearthPilotTrainingService(project_root=tmp_path)
    monkeypatch.setattr(svc, "environment_overview", lambda: {
        "online_ready": True, "offline_ready": True, "hardware": {"device": "cpu"},
    })
    monkeypatch.setattr(svc, "_prepare_run_decks", lambda **kw: (
        (kw["run_dir"] / "decks.json").write_text("{}", encoding="utf-8"),
        {
            "decks_file": str((kw["run_dir"] / "decks.json").resolve()),
            "primary_deck": "直伤法",
            "primary_deck_label": "直伤法",
            "opponent_label": "内置池",
            "custom_deck_code": "",
            "opponent_count": 1,
        },
    )[1])

    started = svc.start_training({"mode": "online", "manual": True, "rounds": 3, "games_per_round": 2})
    run_id = started["run_id"]

    # Wait until round 1 is saved
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline and svc.training_status()["completed_rounds"] < 1:
        time.sleep(0.05)
    assert svc.training_status()["completed_rounds"] == 1

    # Pause cleanly
    paused = svc.pause_training()
    assert paused["status"] == "paused"
    assert paused["can_resume"] is True
    assert paused["completed_rounds"] == 1
    assert svc.is_busy() is False

    # Model list exposes paused resumable state
    listed = {m["id"]: m for m in svc.list_models()}
    assert listed[f"run:{run_id}"]["can_resume"] is True
    assert listed[f"run:{run_id}"]["resume_status"] == "paused"
    assert listed[f"run:{run_id}"]["planned_rounds"] == 3

    # Simulate full app/backend restart -> new service instance restores paused run!
    svc_restarted = HearthPilotTrainingService(project_root=tmp_path)
    monkeypatch.setattr(svc_restarted, "environment_overview", lambda: {
        "online_ready": True, "offline_ready": True, "hardware": {"device": "cpu"},
    })
    boot_state = svc_restarted.training_status()
    assert boot_state["status"] == "paused"
    assert boot_state["run_id"] == run_id
    assert boot_state["completed_rounds"] == 1
    assert boot_state["can_resume"] is True
    assert len(boot_state["metrics_history"]) == 1
    assert len(boot_state["logs"]) >= 1

    # Resume same run on restarted service -> completes rounds 2 and 3
    resumed = svc_restarted.resume_training()
    assert resumed["run_id"] == run_id
    assert resumed["status"] == "running"

    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline and svc_restarted.training_status()["status"] == "running":
        time.sleep(0.05)

    done = svc_restarted.training_status()
    assert done["status"] == "completed"
    assert done["run_id"] == run_id
    assert done["completed_rounds"] == 3
    assert done["can_resume"] is False
    assert [m["round"] for m in done["metrics_history"]] == [1, 2, 3]


def test_training_service_synthesizes_resume_state_for_legacy_stopped_run(tmp_path):
    svc = HearthPilotTrainingService(project_root=tmp_path)
    run_dir = svc._runs_dir / "train-legacy-stop"
    run_dir.mkdir(parents=True)
    decks = run_dir / "decks.json"
    decks.write_text("{}", encoding="utf-8")
    init_pt = tmp_path / "base.pt"
    init_pt.write_bytes(b"x" * 2048)
    (run_dir / "round-0001.pt").write_bytes(b"r" * 2048)
    (run_dir / "final.pt").write_bytes(b"f" * 2048)
    (run_dir / "job.json").write_text(json.dumps({
        "run_id": "train-legacy-stop",
        "mode": "online",
        "rounds": 5,
        "games_per_round": 16,
        "budget_minutes": 60,
        "start_checkpoint": str(init_pt),
        "decks_file": str(decks),
        "first_seed": 6900000,
    }), encoding="utf-8")
    (run_dir / "run_meta.json").write_text(json.dumps({
        "model_id": "run:train-legacy-stop",
        "display_name": "旧版中断任务",
        "rounds": 5,
        "completed_rounds": 1,
        "total_games": 16,
        "metrics_history": [{"round": 1, "round_seconds": 42.0}],
    }), encoding="utf-8")

    info = svc._inspect_run_resume(run_dir)
    assert info is not None
    assert info["can_resume"] is True
    assert info["completed_rounds"] == 1
    assert info["total_rounds"] == 5
    assert info["elapsed_sec"] == 42.0
    models = {m["id"]: m for m in svc.list_models()}
    assert models["run:train-legacy-stop"]["can_resume"] is True
    assert models["run:train-legacy-stop"]["planned_rounds"] == 5


def test_learning_curve_includes_metrics_deep_benchmark_and_batch_sampling(tmp_path, monkeypatch):
    svc = HearthPilotTrainingService(project_root=tmp_path)
    base_pt = tmp_path / "official.pt"
    base_pt.write_bytes(b"b" * 2048)
    base_id = "official:official.pt"
    svc._write_index_raw({
        base_id: {
            "id": base_id,
            "display_name": "官方基线",
            "source": "official",
            "checkpoint_path": str(base_pt),
        },
    })

    run_dir = svc._runs_dir / "train-curve-100"
    run_dir.mkdir(parents=True)
    decks = run_dir / "decks.json"
    decks.write_text('{"直伤法": "AAE..."}', encoding="utf-8")
    from hashlib import sha256
    digest = sha256(decks.read_bytes()).hexdigest()

    for r in (20, 40, 60, 80, 100):
        (run_dir / f"round-{r:04d}.pt").write_bytes(b"r" * 2048)
    (run_dir / "final.pt").write_bytes(b"f" * 2048)
    model_id = "run:train-curve-100"
    metrics_hist = [
        {
            "round": r,
            "games": 24,
            "policy_steps": 500,
            "pg_loss": round(0.8 - 0.002 * r, 4),
            "vf_loss": round(0.6 - 0.0015 * r, 4),
            "entropy": round(0.75 - 0.001 * r, 4),
            "lr": 3e-5,
            "round_seconds": 50.0,
        }
        for r in range(1, 101)
    ]
    (run_dir / "run_meta.json").write_text(json.dumps({
        "model_id": model_id,
        "display_name": "直伤法-100轮",
        "source": "trained",
        "mode": "online",
        "rounds": 100,
        "completed_rounds": 100,
        "total_games": 2400,
        "start_model_id": base_id,
        "metrics_history": metrics_hist,
    }), encoding="utf-8")

    # Add an existing 250-game deep review on the final model
    deep_eval_dir = svc._evals_dir / "eval-deep-250"
    deep_eval_dir.mkdir(parents=True)
    deep_report = {
        "eval_id": "eval-deep-250",
        "before_model_id": base_id,
        "before_model_name": "官方基线",
        "after_model_id": model_id,
        "after_model_name": "直伤法-100轮",
        "scope": "run",
        "games_per_model": 250,
        "valid_games": 250,
        "first_seed": 6801000,
        "suite_digest": digest,
        "after_winrate": 56.8,
        "after_ci95": [50.6, 62.8],
        "created_at": 1700000000.0,
    }
    (deep_eval_dir / "eval_report.json").write_text(json.dumps(deep_report), encoding="utf-8")

    curve = svc.learning_curve(model_id)
    assert len(curve["metrics_history"]) == 100
    assert curve["metrics_history"][0]["pg_loss"] > curve["metrics_history"][-1]["pg_loss"]
    assert curve["sample_rounds"] == [20, 40, 60, 80, 100]
    assert curve["pending_sample_rounds"] == [20, 40, 60, 80, 100]
    r100 = curve["rounds"][-1]
    assert r100["benchmark"] is None
    assert r100["deep_benchmark"]["valid_games"] == 250
    assert r100["deep_benchmark"]["after_winrate"] == 56.8

    # Verify batch sampling runs queued rounds sequentially and preserves the 250-game headline eval_report
    with svc._lock:
        models_map = svc._sync_discovered_models_locked()
        models_map[model_id]["eval_report"] = deep_report
        svc._write_index_raw(models_map)

    fake_eval_worker = tmp_path / "fake_eval_worker.py"
    fake_eval_worker.write_text(
        """
import json, sys
from pathlib import Path

job_path = Path(sys.argv[sys.argv.index("--job-file") + 1])
job = json.loads(job_path.read_text(encoding="utf-8"))
eval_dir = Path(job["eval_dir"])
report = {
    "eval_id": job["eval_id"],
    "before_model_id": job["before_model_id"],
    "before_model_name": job["before_model_name"],
    "after_model_id": job["after_model_id"],
    "after_model_name": job["after_model_name"],
    "scope": job["scope"],
    "games_per_model": job["games_per_model"],
    "valid_games": job["games_per_model"],
    "first_seed": job["first_seed"],
    "suite_digest": job["suite_digest"],
    "after_winrate": 55.0,
    "after_ci95": [40.0, 70.0],
    "created_at": 1700000100.0,
}
(eval_dir / "eval_report.json").write_text(json.dumps(report), encoding="utf-8")
print("__HP_EVENT__" + json.dumps({"type": "eval_completed", "report": report}), flush=True)
""",
        encoding="utf-8",
    )
    orig_popen = subprocess.Popen

    def fake_popen(cmd, *a, **k):
        if "-m" in cmd and any(m in cmd for m in ("hpc_sim_pilot.training_worker", "hpc_sim_pilot.training_worker")):
            idx = cmd.index("--job-file")
            return orig_popen([sys.executable, "-u", str(fake_eval_worker), "--job-file", cmd[idx + 1]], *a, **k)
        return orig_popen(cmd, *a, **k)

    monkeypatch.setattr("hpc_sim_pilot.training_service.subprocess.Popen", fake_popen)
    monkeypatch.setattr(svc, "environment_overview", lambda: {
        "online_ready": True, "hardware": {"device": "cpu"},
    })

    started = svc.start_curve_batch({"model_id": model_id, "rounds": [20, 100]})
    assert started["status"] == "running"
    assert started["batch"]["total"] == 2

    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline and svc.evaluation_status()["status"] == "running":
        time.sleep(0.05)

    assert svc.evaluation_status()["status"] == "completed"
    updated_curve = svc.learning_curve(model_id)
    assert updated_curve["rounds"][19]["benchmark"]["valid_games"] == 40
    assert updated_curve["rounds"][99]["benchmark"]["valid_games"] == 40
    assert updated_curve["rounds"][99]["deep_benchmark"]["valid_games"] == 250
    assert updated_curve["pending_sample_rounds"] == [40, 60, 80]
    # Higher-sample 250-game model summary must NOT be downgraded by the 40-game curve sample!
    assert svc.get_model(model_id)["eval_report"]["valid_games"] == 250


