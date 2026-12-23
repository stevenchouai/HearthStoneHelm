"""Tests for `hpc-protocol` models, manifest, wire framing, worker isolation, and recording."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from hpc_protocol import (
    CandidateScore,
    CardEntityView,
    ChoiceOptionView,
    DecisionTrace,
    EntityRef,
    GameAction,
    GameObservation,
    ManifestValidationError,
    MatchTrajectoryRecorder,
    PlayerSideView,
    PublicEvent,
    TurnPlan,
    UTF8_BOM,
    decode_message,
    encode_message,
    is_zstd_available,
    iter_match_records,
    load_manifest,
    read_match_frame_at,
    utf8_subprocess_env,
    write_match_frame,
)


def _sample_obs() -> GameObservation:
    fireball = CardEntityView(
        slot=0,
        entity_id=101,
        card_id="CORE_CS2_029",
        name_zh="火球术",
        card_type="SPELL",
        cost=4,
        can_use=True,
        card_text_zh="造成6点伤害。",
    )
    minion = CardEntityView(
        slot=0,
        entity_id=201,
        card_id="CS2_120",
        name_zh="淡水鳄",
        card_type="MINION",
        cost=2,
        atk=2,
        health=3,
        max_health=3,
        can_attack=True,
    )
    me = PlayerSideView(
        player_id=1,
        hero_class="MAGE",
        hero=CardEntityView(entity_id=11, card_id="HERO_08", name_zh="吉安娜", card_type="HERO", health=28, max_health=30, armor=2),
        hero_power=CardEntityView(entity_id=12, card_id="HERO_08bp", name_zh="火焰冲击", card_type="HERO_POWER", cost=2, can_use=True),
        mana=4,
        max_mana=4,
        hand=(fireball,),
        hand_count=1,
        board=(minion,),
        deck_count=22,
    )
    opp = PlayerSideView(
        player_id=2,
        hero_class="WARRIOR",
        hero=CardEntityView(entity_id=22, card_id="HERO_01", name_zh="加尔鲁什", card_type="HERO", health=10, max_health=30),
        mana=3,
        max_mana=3,
        hand=(),
        hand_count=4,
        board=(),
        deck_count=20,
        secret_count=1,
    )
    legal = (
        GameAction.play_card(
            0,
            entity_id=101,
            card_id="CORE_CS2_029",
            name="火球术",
            target=EntityRef(zone="ENEMY_HERO", slot=0, entity_id=22),
            label="火球术 -> 敌方英雄",
        ),
        GameAction.attack(
            EntityRef(zone="OWN_BOARD", slot=0, entity_id=201, name="淡水鳄"),
            EntityRef(zone="ENEMY_HERO", slot=0, entity_id=22),
            label="淡水鳄 -> 敌方英雄",
        ),
        GameAction.end_turn(),
    )
    return GameObservation(
        match_id="match-001",
        log_revision=17,
        game_format="STANDARD",
        phase="MAIN_ACTION",
        turn=4,
        is_my_turn=True,
        is_first_player=True,
        rope_remaining_sec=42.5,
        deck_name="直伤法",
        me=me,
        opponent=opp,
        choice_options=(ChoiceOptionView(slot=0, entity_id=301, card_id="TIME_000ta", name_zh="保留"),),
        events=(PublicEvent(turn=3, is_own=False, event_type="PLAY", source_card_id="UNKNOWN_SECRET"),),
        legal_actions=legal,
    )


def test_observation_action_trace_roundtrip():
    obs = _sample_obs()
    obs2 = GameObservation.from_dict(obs.to_dict())
    assert obs2 == obs
    prompt = obs.to_compact_prompt_view(include_card_text=True)
    assert prompt["turn"] == 4
    assert prompt["me"]["hand"][0]["text"] == "造成6点伤害。"
    assert len(prompt["legal_actions_menu"]) == 3

    trace = DecisionTrace(
        action=obs.legal_actions[0],
        winrate=0.81,
        confidence=0.95,
        reason="先火球压血线",
        plan_preview=("火球术 -> 敌方英雄", "淡水鳄 -> 敌方英雄"),
        candidates=(CandidateScore(label="火球打脸", action=obs.legal_actions[0], score=1.2, winrate=0.81, visits=64),),
        latency_ms=12.4,
        provider_id="test.mage",
    )
    trace2 = DecisionTrace.from_dict(trace.to_dict())
    assert trace2 == trace

    plan = TurnPlan(actions=(obs.legal_actions[0], obs.legal_actions[1]), reason="斩杀线", then="END_TURN")
    assert TurnPlan.from_dict(plan.to_dict()) == plan


def test_wire_bom_utf8():
    raw = UTF8_BOM + encode_message({"status": "ready", "name": "HearthPilot-Client · 对局"})
    decoded = decode_message(raw)
    assert decoded == {"status": "ready", "name": "HearthPilot-Client · 对局"}


def test_manifest_validation(tmp_path: Path):
    toml_file = tmp_path / "hpc.toml"
    toml_file.write_text(
        '[strategy]\nid = "demo.bot"\nname = "示例策略"\nentrypoint = "strategy:DemoStrategy"\n',
        encoding="utf-8",
    )
    m = load_manifest(tmp_path)
    assert m.id == "demo.bot"
    assert m.entrypoint == "strategy:DemoStrategy"
    assert m.transport == "subprocess"

    bad = tmp_path / "bad.toml"
    bad.write_text('[strategy]\nid = "bad id!"\n', encoding="utf-8")
    with pytest.raises(ManifestValidationError):
        load_manifest(bad)


def test_worker_subprocess_stdout_isolation_and_req_id(tmp_path: Path):
    (tmp_path / "hpc.toml").write_text(
        '[strategy]\nid = "demo.noisy"\nname = "Noisy Bot"\nentrypoint = "strategy:NoisyBot"\n',
        encoding="utf-8",
    )
    (tmp_path / "strategy.py").write_text(
        "from hpc_protocol import DecisionTrace, GameAction, StrategyProvider\n"
        "class NoisyBot(StrategyProvider):\n"
        "    def on_load(self):\n"
        "        print('stdout noise on load 中文测试')\n"
        "    def decide(self, obs):\n"
        "        print('stdout noise on decide turn=', obs.turn)\n"
        "        return DecisionTrace(action=GameAction.end_turn(), reason='收尾')\n",
        encoding="utf-8",
    )
    proc = subprocess.Popen(
        [sys.executable, "-m", "hpc_protocol.worker", "--strategy-dir", str(tmp_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        env=utf8_subprocess_env(),
    )
    assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
    try:
        ready = decode_message(proc.stdout.readline())
        assert ready["status"] == "ready"
        assert ready["manifest"]["id"] == "demo.noisy"

        obs = _sample_obs()
        proc.stdin.write(encode_message({"id": "req-42", "op": "decide", "obs": obs.to_dict()}))
        proc.stdin.flush()
        resp = decode_message(proc.stdout.readline())
        assert resp["id"] == "req-42"
        assert resp["ok"] is True
        assert resp["trace"]["action"]["type"] == "END_TURN"
        assert resp["trace"]["reason"] == "收尾"

        proc.stdin.write(encode_message({"id": "req-99", "op": "shutdown"}))
        proc.stdin.flush()
        bye = decode_message(proc.stdout.readline())
        assert bye["id"] == "req-99"
        assert bye["ok"] is True
        err_output = proc.stderr.read()
        assert "stdout noise on load" in err_output
        assert "stdout noise on decide" in err_output
    finally:
        proc.wait(timeout=5)


def test_trajectory_recording_and_seek(tmp_path: Path):
    obs = _sample_obs()
    trace = DecisionTrace(action=GameAction.end_turn(), winrate=0.55)
    rec = MatchTrajectoryRecorder(match_id="m-1", deck_name="直伤法", provider_id="test")
    rec.record_step(obs, trace, search_probs=[0.2, 0.8], search_visits=[10, 40], root_value_logit=0.3)
    entry = rec.flush(tmp_path, winner=1, prefer_zstd=True)
    loaded = read_match_frame_at(entry)
    assert loaded["match_id"] == "m-1"
    assert loaded["winner"] == 1
    assert len(loaded["steps"]) == 1

    # Multi-frame append & random-access seek test
    multi = tmp_path / ("multi.jsonl.zst" if is_zstd_available() else "multi.jsonl")
    e1 = write_match_frame(multi, {"match_id": "a", "winner": 1, "steps": []}, append=True)
    e2 = write_match_frame(multi, {"match_id": "b", "winner": 2, "steps": [{"turn": 2}]}, append=True)
    assert read_match_frame_at(e2)["match_id"] == "b"
    assert [r["match_id"] for r in iter_match_records(multi)] == ["a", "b"]
    assert e1.frame_offset == 0 and e2.frame_offset > 0
