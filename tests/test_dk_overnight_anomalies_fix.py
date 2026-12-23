"""Regression tests for the 2026-12-23 overnight Unholy DK anomalies:

1. Going-first T1 opening animations (`PowerTaskList STEP=MAIN_ACTION` lagging 3~14s behind
   `GameState`) caused premature OCR readiness & swallowed first-turn plays/end-turn clicks.
2. Box DOM mode kept polling flaky OCR for '结束回合' even after PowerTaskList reached
   MAIN_ACTION / Box DOM already had recommendations (349/805 turns, up to 16s stalls).
3. Mid-turn Reborn/Deathrattle client animations (`PowerTaskList` open/lagging blocks) and
   missing `retry_attempt` / `_finish_attack` cleanup in Box mode caused repeated unconfirmed
   minion attack retries.
"""
from __future__ import annotations

from types import SimpleNamespace

from hpc_operator.actuator import click_driver
from hpc_operator.actuator.fsm_runtime import ocr_probes
from hpc_operator.actuator.manual_controller import ClickExecutor, Target
from hpc_operator.core.adapters.legacy.recommendation import AdaptedAction
from hpc_operator.core.application.recommendation_flow import (
    FlowStepStatus,
    RecommendationFlow,
)
from hpc_operator.core.domain.recommendation import (
    ActionKind,
    ProposedAction,
    SlotRef,
)
from hpc_operator.perception import log_op, log_state


def test_ptl_parser_tracks_visual_step_turn_and_blocks_without_mutating_revision():
    st = log_state.LogState()
    # Bootstrap GameEntity + CREATE_GAME via GameState
    for raw in (
        "D 03:07:36.9428529 GameState.DebugPrintPower() - CREATE_GAME",
        "D 03:07:36.9428529 GameState.DebugPrintPower() -     GameEntity EntityID=1",
        "D 03:07:37.2933515 GameState.DebugPrintPower() - TAG_CHANGE Entity=GameEntity tag=NUM_TURNS_IN_PLAY value=1 ",
        "D 03:07:37.2933515 GameState.DebugPrintPower() - TAG_CHANGE Entity=GameEntity tag=STEP value=MAIN_ACTION ",
    ):
        c = log_op.parse_line(raw)
        assert c is not None
        log_state.update_state(st, c)

    rev_before_ptl = st.revision
    assert st.has_task_list_stream is False
    assert st.visual_turn == 0
    assert st.visual_step == ""

    # PowerTaskList still in opening mulligan/MAIN_READY -> NOT ready yet, revision untouched!
    for raw in (
        "D 03:07:38.7270658 PowerTaskList.DebugPrintPower() -     TAG_CHANGE Entity=GameEntity tag=NEXT_STEP value=MAIN_READY",
        "D 03:07:48.8930483 PowerTaskList.DebugPrintPower() -     TAG_CHANGE Entity=GameEntity tag=STEP value=MAIN_READY",
        "D 03:07:48.8930483 PowerTaskList.DebugPrintPower() -     TAG_CHANGE Entity=GameEntity tag=NUM_TURNS_IN_PLAY value=1",
    ):
        c = log_op.parse_line(raw)
        if c is not None:
            log_state.update_state(st, c)

    assert st.revision == rev_before_ptl
    assert st.has_task_list_stream is True
    assert st.visual_turn == 1
    assert st.visual_step == "MAIN_READY"

    # Client reaches MAIN_ACTION
    c_ma = log_op.parse_line(
        "D 03:07:49.6259576 PowerTaskList.DebugPrintPower() -     TAG_CHANGE Entity=GameEntity tag=STEP value=MAIN_ACTION"
    )
    assert c_ma is not None
    log_state.update_state(st, c_ma)
    assert st.revision == rev_before_ptl
    assert st.visual_step == "MAIN_ACTION"
    assert st.visual_main_action_at > 0.0
    assert st.client_animation_busy is False

    # Mid-turn ATTACK + DEATHS + TRIGGER: GameState resolves immediately while PTL plays over seconds
    for raw in (
        "D 08:01:35.2770000 GameState.DebugPrintPower() - BLOCK_START BlockType=ATTACK Entity=[entityName=重生的翼手龙 id=61 zone=PLAY zonePos=5 cardId=TLC_436 player=2] EffectCardId=System.Collections.Generic.List`1[System.String] EffectIndex=0 Target=0 SubOption=-1 ",
        "D 08:01:35.2770000 GameState.DebugPrintPower() - BLOCK_END",
        "D 08:01:35.2770000 GameState.DebugPrintPower() - BLOCK_START BlockType=DEATHS Entity=GameEntity EffectCardId=System.Collections.Generic.List`1[System.String] EffectIndex=0 Target=0 SubOption=-1 ",
        "D 08:01:35.2770000 GameState.DebugPrintPower() - BLOCK_END",
    ):
        c = log_op.parse_line(raw)
        assert c is not None
        log_state.update_state(st, c)

    # GameState has 2 anim blocks pending in PTL -> busy!
    assert st.client_animation_busy is True

    # PTL plays ATTACK, DEATHS, and an open TRIGGER (预言师)
    for raw in (
        "D 08:01:35.2775987 PowerTaskList.DebugPrintPower() - BLOCK_START BlockType=ATTACK Entity=[entityName=重生的翼手龙 id=61]",
        "D 08:01:36.2298948 PowerTaskList.DebugPrintPower() - BLOCK_END",
        "D 08:01:36.2298948 PowerTaskList.DebugPrintPower() - BLOCK_START BlockType=DEATHS Entity=GameEntity",
        "D 08:01:36.2298948 PowerTaskList.DebugPrintPower() - BLOCK_END",
        "D 08:01:36.3965499 PowerTaskList.DebugPrintPower() - BLOCK_START BlockType=TRIGGER Entity=[entityName=预言师 id=6]",
    ):
        c = log_op.parse_line(raw)
        assert c is not None
        log_state.update_state(st, c)

    # ATTACK and DEATHS finished, but TRIGGER is still open -> STILL busy!
    assert st.client_animation_busy is True

    c_end = log_op.parse_line("D 08:01:40.0105499 PowerTaskList.DebugPrintPower() - BLOCK_END")
    assert c_end is not None
    log_state.update_state(st, c_end)
    assert st.client_animation_busy is False
    assert st.ptl_last_block_end_at > 0.0


def test_player_turn_ready_holds_t1_until_ptl_main_action_and_skips_ocr_on_t2():
    now = [100.0]
    ocr_calls: list[float] = []
    ready_callbacks: list[tuple] = []
    outputs: list[str] = []

    fake_fsm = SimpleNamespace(
        log_state=SimpleNamespace(game_generation=1),
        player_turn_ready_key=None,
        _turn_ready_probe_key=None,
        _turn_ready_next_probe_at=0.0,
        _turn_end_last_text="",
        _turn_end_last_lines=[],
        time=SimpleNamespace(monotonic=lambda: now[0]),
        recommendation_config=SimpleNamespace(turn_start_probe_interval_seconds=2.0),
        recommendation_flow=SimpleNamespace(box_ai=True),
        end_turn_button_present=lambda: (ocr_calls.append(now[0]), True)[1],
        _report_automation_diagnostic=lambda _code, _msg: None,
        _on_player_turn_became_ready=lambda snap, key: ready_callbacks.append(key),
        manual_controller=SimpleNamespace(output=lambda m: outputs.append(m)),
        _box_dom_dom_only=True,
        _box_dom_dom_reader=SimpleNamespace(read_stable_dom_text=lambda: "打出4号位随从"),
    )

    # T1: GameState is turn 1, but PTL is still in BEGIN_MULLIGAN/MAIN_READY -> MUST wait & NOT call OCR!
    snap_t1 = SimpleNamespace(
        is_my_turn=True,
        game_num_turns_in_play=1,
        has_task_list_stream=True,
        visual_turn=0,
        visual_step="BEGIN_MULLIGAN",
        visual_main_action_at=0.0,
        client_animation_busy=False,
    )
    for dt in (0.0, 2.0, 5.0, 9.0):
        now[0] = 100.0 + dt
        assert ocr_probes.player_turn_ready(fake_fsm, snap_t1) is False
    assert ocr_calls == []

    # Client finally emits PTL turn=1, STEP=MAIN_ACTION at t=110.0 -> waits 0.8s settle, then ready with 0 OCR!
    snap_t1.visual_turn = 1
    snap_t1.visual_step = "MAIN_ACTION"
    snap_t1.visual_main_action_at = 110.0
    now[0] = 110.4
    assert ocr_probes.player_turn_ready(fake_fsm, snap_t1) is False
    now[0] = 110.9
    assert ocr_probes.player_turn_ready(fake_fsm, snap_t1) is True
    assert ocr_calls == []
    assert ready_callbacks == [(1, 1)]

    # T16: PTL immediately ready (0.35s settle) -> skips flaky OCR completely!
    snap_t16 = SimpleNamespace(
        is_my_turn=True,
        game_num_turns_in_play=16,
        has_task_list_stream=True,
        visual_turn=16,
        visual_step="MAIN_ACTION",
        visual_main_action_at=200.0,
        client_animation_busy=False,
    )
    now[0] = 200.4
    assert ocr_probes.player_turn_ready(fake_fsm, snap_t16) is True
    assert ocr_calls == []
    assert ready_callbacks == [(1, 1), (1, 16)]


def test_box_dom_warm_ocr_fallback_releases_turn_when_dom_already_ready():
    now = [100.0]
    outputs: list[str] = []
    fake_fsm = SimpleNamespace(
        log_state=SimpleNamespace(game_generation=2),
        player_turn_ready_key=None,
        _turn_ready_probe_key=None,
        _turn_ready_next_probe_at=0.0,
        _turn_end_last_text="",
        _turn_end_last_lines=[],
        time=SimpleNamespace(monotonic=lambda: now[0]),
        recommendation_config=SimpleNamespace(turn_start_probe_interval_seconds=2.0),
        recommendation_flow=SimpleNamespace(box_ai=True),
        mulligan_reader=SimpleNamespace(backend=SimpleNamespace(_use_apple_vision=False, engine=object(), engine_factory=None)),
        recommendation_reader=None,
        end_turn_button_present=lambda: False,
        _report_automation_diagnostic=lambda _code, _msg: None,
        _on_player_turn_became_ready=lambda _s, _k: None,
        manual_controller=SimpleNamespace(output=lambda m: outputs.append(m)),
        _box_dom_dom_only=True,
        _box_dom_dom_reader=SimpleNamespace(read_stable_dom_text=lambda: "打出5号位随从"),
    )
    snap = SimpleNamespace(is_my_turn=True, game_num_turns_in_play=8, has_task_list_stream=False)

    now[0] = 100.0
    assert ocr_probes.player_turn_ready(fake_fsm, snap) is False
    now[0] = 102.1
    assert ocr_probes.player_turn_ready(fake_fsm, snap) is False
    now[0] = 104.2
    assert ocr_probes.player_turn_ready(fake_fsm, snap) is True
    assert any("盒子 DOM 已稳定输出推荐" in m for m in outputs)


def test_box_mode_waits_for_client_animation_and_passes_retry_attempt():
    now = [100.0]
    rev = [50]
    state = SimpleNamespace(
        is_my_turn=True,
        game_num_turns_in_play=16,
        my_hand_cards=[],
        my_minions=[SimpleNamespace(entity_id="ghoul-1", num_attacks_this_turn=0, exhausted=0)],
        my_locations=[],
        my_hero=SimpleNamespace(entity_id="hero-1", num_attacks_this_turn=0),
        hand_entry_count=0,
        has_task_list_stream=True,
        client_animation_busy=True,
        client_animation_last_end_at=0.0,
    )

    def _sleep(sec: float):
        now[0] += sec
        # Mirror real G39T16: DEATHS ends at 100.30, chained TRIGGER opens 0.15s later (100.45..100.80)
        if 100.30 <= now[0] < 100.45:
            state.client_animation_busy = False
            state.client_animation_last_end_at = 100.30
        elif 100.45 <= now[0] < 100.80:
            state.client_animation_busy = True
        elif now[0] >= 100.80 and state.client_animation_busy:
            state.client_animation_busy = False
            state.client_animation_last_end_at = now[0]

    calls: list[tuple[float, int]] = []

    class _Ctrl:
        output = staticmethod(lambda _m: None)

        def execute(self, _action, _st, *, retry_attempt=0):
            calls.append((now[0], retry_attempt))
            return SimpleNamespace(executed=True, cancelled=False, recovery_needed=False, message="已执行攻击。")

    class _Frame:
        exact_hash = "f1"

    class _Capture:
        crop_recommendation = (0, 0, 10, 10)

        def capture(self, **_kw):
            return _Frame()

    class _Reader:
        def read(self, supplier, _crop):
            supplier()
            return SimpleNamespace(normalized_text="操作6号位随从攻击 目标是对方2号位", text="操作6号位随从攻击")

        def read_frame(self, _f, _c):
            return SimpleNamespace(normalized_text="操作6号位随从攻击 目标是对方2号位", text="操作6号位随从攻击")

    class _Parser:
        def parse(self, ev, turn, revision, **_kw):
            return ProposedAction(
                action_id="a1",
                frame_id="f1",
                created_at=now[0],
                turn_number=turn,
                log_revision=revision,
                action=ActionKind.ATTACK,
                source=SlotRef("board_slot", owner="friendly", index=1),
                target=SlotRef("board_slot", owner="enemy", index=1),
                raw_instruction=ev.normalized_text,
                normalized_instruction=ev.normalized_text,
            )

    class _Validator:
        def validate(self, proposed, adapted, _sf, _cf, _ce, _st, _rev, _ph, consumed, _stopped):
            key = consumed.key_for(proposed, adapted)
            if consumed.contains(key):
                return SimpleNamespace(accepted=False, code="already_consumed", value=None)
            return SimpleNamespace(accepted=True, code="ok", value=(adapted, key))

    flow = RecommendationFlow(
        capture=_Capture(),
        reader=_Reader(),
        parser=_Parser(),
        state_supplier=lambda: (state, rev[0]),
        adapter=lambda _p, _s: AdaptedAction(
            SimpleNamespace(attacker_entity_id="ghoul-1"),
            source_entity_id="ghoul-1",
            target_entity_id="enemy-2",
            postcondition="attacker_attacked",
        ),
        validator=_Validator(),
        controller=_Ctrl(),
        sleep=_sleep,
        clock=lambda: now[0],
        box_ai=True,
        pending_timeout=3.0,
        max_pending_retries=2,
        post_action_delay=0.0,
    )

    # First execution catches the chained TRIGGER opening during the 0.25s settle gap,
    # waits until it finishes at 100.80 + 0.25s settle (>= 101.05), retry_attempt=0
    flow.run_player_turn_step()
    assert len(calls) == 1
    assert calls[0][0] >= 101.05
    assert calls[0][1] == 0

    # Expire pending -> Box mode retry MUST pass retry_attempt=1 (triggers force_click click-click!)
    now[0] += 3.5
    flow.run_player_turn_step()
    assert len(calls) == 2
    assert calls[1][1] == 1


def test_humanized_attack_finishes_with_safe_cancel_and_retry_clears_dangling_arrow(monkeypatch):
    events: list[str] = []
    monkeypatch.setattr(
        click_driver,
        "_humanized_interact_boxes",
        lambda *a, **kw: events.append(f"interact:drag={kw.get('allow_drag', True)}") or True,
    )
    monkeypatch.setattr(click_driver, "_finish_attack", lambda: events.append("finish_attack"))

    click_driver.minion_beat_minion(0, 3, 1, 2)
    assert events == ["interact:drag=True", "finish_attack"]

    # On ClickExecutor retry (force_click=True), cancel_click fires before clicking attacker
    exec_events: list[str] = []

    class _FakeClick:
        def cancel_click(self):
            exec_events.append("cancel_click")

        def minion_beat_minion(self, *args, **kwargs):
            exec_events.append(f"attack:force_click={kwargs.get('force_click', False)}")

    ex = ClickExecutor(click_module=_FakeClick(), sleep_func=lambda _s: None)
    ex.attack(Target("friendly", "minion", 0), Target("enemy", "minion", 1), 3, 2, force_click=True)
    assert exec_events == ["cancel_click", "attack:force_click=True"]
