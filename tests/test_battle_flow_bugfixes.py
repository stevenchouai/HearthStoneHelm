from __future__ import annotations

from types import SimpleNamespace

from hshelm_operator.actuator.fsm_runtime import ocr_probes
from hshelm_operator.core.adapters.legacy.actions import PlayCardAction
from hshelm_operator.core.adapters.legacy.recommendation import AdaptedAction
from hshelm_operator.core.application.recommendation_flow import (
    FlowStepStatus,
    RecommendationFlow,
)
from hshelm_operator.core.domain.recommendation import ActionKind, ProposedAction, SlotRef
from hshelm_operator.telemetry import battle_record


class _DummyFrame:
    def __init__(self, exact_hash: str) -> None:
        self.exact_hash = exact_hash


class _DummyCapture:
    crop_recommendation = (0, 0, 100, 100)

    def __init__(self, hash_fn) -> None:
        self._hash_fn = hash_fn

    def capture(self, **_kw):
        return _DummyFrame(self._hash_fn())


class _DummyReader:
    def __init__(self, text_fn) -> None:
        self._text_fn = text_fn

    def read(self, supplier, _crop):
        supplier()
        txt = self._text_fn()
        return SimpleNamespace(normalized_text=txt, lines=[], text=txt)

    def read_frame(self, _frame, _crop):
        txt = self._text_fn()
        return SimpleNamespace(normalized_text=txt, lines=[], text=txt)


class _DummyParser:
    def __init__(self, action_kind=ActionKind.PLAY_CARD, slot_index=6) -> None:
        self._kind = action_kind
        self._slot = slot_index

    def parse(self, evidence, turn_number: int, revision: int, **_kw):
        text = getattr(evidence, "normalized_text", str(evidence))
        return ProposedAction(
            action_id=f"box-{turn_number}-{revision}",
            frame_id="frame-1",
            created_at=1.0,
            turn_number=turn_number,
            log_revision=revision,
            action=self._kind,
            source=SlotRef("hand_slot", index=self._slot),
            raw_instruction=text,
            normalized_instruction=text,
        )


class _DummyValidator:
    def validate(self, proposed, adapted, _sf, _cf, _ce, _state, _rev, _phase, consumed, _stopped):
        key = consumed.key_for(proposed, adapted)
        if consumed.contains(key):
            return SimpleNamespace(accepted=False, code="already_consumed", value=None)
        return SimpleNamespace(accepted=True, code="ok", value=(adapted, key))


class _DummyController:
    def __init__(self) -> None:
        self.executed: list[str] = []
        self.logs: list[str] = []

    def execute(self, action, _state):
        ent = getattr(action, "hand_entity_id", None) or getattr(action, "attacker_entity_id", None)
        self.executed.append(str(ent))
        return SimpleNamespace(executed=True, cancelled=False, recovery_needed=False, message=f"已执行：{ent}")

    def output(self, msg: str) -> None:
        self.logs.append(msg)


def test_bug02_box_slot_lock_prevents_double_play_after_hand_shift():
    rec_text = "打出6号位法术"
    frame_hash = "h1"
    hand = [
        SimpleNamespace(entity_id=f"e{i}", card_id=f"C{i}", cardtype="SPELL", name=f"Card{i}", cost=1)
        for i in range(1, 8)
    ]
    state = SimpleNamespace(is_my_turn=True, game_num_turns_in_play=13, my_hand_cards=hand)
    rev = 10

    def adapter(proposed, st):
        card = st.my_hand_cards[proposed.source.index - 1]
        return AdaptedAction(
            PlayCardAction(proposed.source.index - 1, card.card_id, card.cardtype, hand_entity_id=card.entity_id),
            source_entity_id=card.entity_id,
            target_entity_id=None,
            postcondition="hand_card_left",
        )

    ctrl = _DummyController()
    flow = RecommendationFlow(
        capture=_DummyCapture(lambda: frame_hash),
        reader=_DummyReader(lambda: rec_text),
        parser=_DummyParser(ActionKind.PLAY_CARD, 6),
        state_supplier=lambda: (state, rev),
        adapter=adapter,
        validator=_DummyValidator(),
        controller=ctrl,
        sleep=lambda _s: None,
        clock=lambda: 100.0,
        box_ai=True,
        waiting_update_timeout=0.0,
    )

    # First execution plays entity e6
    res1 = flow.run_player_turn_step()
    assert res1.status in (FlowStepStatus.EXECUTED, FlowStepStatus.OBSERVE)
    assert ctrl.executed == ["e6"]

    # Simulate e6 leaving hand -> e7 shifts into slot 6, while Box UI hasn't refreshed!
    hand.pop(5)  # remove e6; slot 6 is now e7
    rev = 11
    res2 = flow.run_player_turn_step()
    assert res2.status == FlowStepStatus.OBSERVE
    assert res2.diagnostics == "waiting_recommendation_update"
    assert ctrl.executed == ["e6"]  # MUST NOT play e7!


def test_bug02_box_slot_lock_releases_after_grace_or_raw_text_change():
    now = [100.0]
    rec_text = ["打出2号位法术"]
    raw_text = ["打出2号位法术\n私藏魔杖"]
    frame_hash = ["h1"]
    hand = [
        SimpleNamespace(entity_id=f"e{i}", card_id=f"C{i}", cardtype="SPELL", name=f"Card{i}", cost=1)
        for i in range(1, 6)
    ]
    state = SimpleNamespace(is_my_turn=True, game_num_turns_in_play=14, my_hand_cards=hand)
    rev = [20]

    class _RawReader(_DummyReader):
        def read(self, supplier, _crop):
            supplier()
            return SimpleNamespace(normalized_text=rec_text[0], lines=[], text=raw_text[0])

        def read_frame(self, _frame, _crop):
            return SimpleNamespace(normalized_text=rec_text[0], lines=[], text=raw_text[0])

    def adapter(proposed, st):
        card = st.my_hand_cards[proposed.source.index - 1]
        return AdaptedAction(
            PlayCardAction(proposed.source.index - 1, card.card_id, card.cardtype, hand_entity_id=card.entity_id),
            source_entity_id=card.entity_id,
            target_entity_id=None,
            postcondition="hand_card_left",
        )

    # Case 1: Box explicitly updates raw card text -> immediate release without stalling.
    ctrl1 = _DummyController()
    flow1 = RecommendationFlow(
        capture=_DummyCapture(lambda: frame_hash[0]),
        reader=_RawReader(lambda: rec_text[0]),
        parser=_DummyParser(ActionKind.PLAY_CARD, 2),
        state_supplier=lambda: (state, rev[0]),
        adapter=adapter,
        validator=_DummyValidator(),
        controller=ctrl1,
        sleep=lambda _s: None,
        clock=lambda: now[0],
        box_ai=True,
        waiting_update_timeout=0.0,
    )
    flow1.run_player_turn_step()
    assert ctrl1.executed == ["e2"]

    hand.pop(1)  # e2 leaves hand; e3 shifts into slot 2
    rev[0] = 21
    raw_text[0] = "打出2号位法术\n奥术弹幕"
    flow1.run_player_turn_step()
    assert ctrl1.executed == ["e2", "e3"]

    # Case 2: Identical raw text (e.g. duplicate copy in hand) -> blocks briefly, then releases after grace+settle.
    hand.pop(1)  # e3 leaves hand; e4 shifts into slot 2
    rev[0] = 22
    res_block = flow1.run_player_turn_step()
    assert res_block.status == FlowStepStatus.OBSERVE
    assert res_block.diagnostics == "waiting_recommendation_update"
    assert ctrl1.executed == ["e2", "e3"]

    now[0] += 4.0  # past both 3.5s grace and 1.5s settle
    flow1.run_player_turn_step()
    assert ctrl1.executed == ["e2", "e3", "e4"]


def test_bug01_unconfirmed_pending_stops_after_max_retries_and_detects_turn_end():
    now = [0.0]
    turn_state = SimpleNamespace(
        is_my_turn=True,
        game_num_turns_in_play=10,
        my_hand_cards=[],
        my_minions=[],
        my_locations=[],
        my_hero=SimpleNamespace(entity_id="hero-1", num_attacks_this_turn=0),
    )
    rev = [100]
    ctrl = _DummyController()

    def adapter(proposed, st):
        return AdaptedAction(
            SimpleNamespace(attacker_entity_id="hero-1"),
            source_entity_id="hero-1",
            target_entity_id="oppo-hero",
            postcondition="attacker_attacked",
        )

    flow = RecommendationFlow(
        capture=_DummyCapture(lambda: "h-atk"),
        reader=_DummyReader(lambda: "操作我方英雄攻击"),
        parser=_DummyParser(ActionKind.ATTACK, 1),
        state_supplier=lambda: (turn_state, rev[0]),
        adapter=adapter,
        validator=_DummyValidator(),
        controller=ctrl,
        sleep=lambda _s: None,
        clock=lambda: now[0],
        box_ai=True,
        pending_timeout=3.0,
        max_pending_retries=2,
        fallback_enabled=False,
    )

    # Initial dispatch -> pending
    flow.run_player_turn_step()
    assert len(ctrl.executed) == 1

    # Advance past pending_timeout twice; revision stays stuck at 100
    for expected in (2, 3):
        now[0] += 3.5
        flow.run_player_turn_step()  # expires pending -> discards and clears
        flow.run_player_turn_step()  # replays
        assert len(ctrl.executed) == expected

    # On 3rd expiry (attempts == 2 == max_pending_retries), MUST stop replaying even without fallback_planner!
    now[0] += 3.5
    res = flow.run_player_turn_step()
    assert res.status == FlowStepStatus.OBSERVE
    assert res.diagnostics == "waiting_recommendation_update"
    assert flow.pending_action is None
    assert len(ctrl.executed) == 3

    # Also test turn-end idempotency fallback on fresh pending
    flow2 = RecommendationFlow(
        capture=_DummyCapture(lambda: "h-atk2"),
        reader=_DummyReader(lambda: "操作我方英雄攻击"),
        parser=_DummyParser(ActionKind.ATTACK, 1),
        state_supplier=lambda: (turn_state, rev[0]),
        adapter=adapter,
        validator=_DummyValidator(),
        controller=ctrl,
        sleep=lambda _s: None,
        clock=lambda: now[0],
        box_ai=True,
        pending_timeout=3.0,
        max_pending_retries=2,
    )
    flow2.run_player_turn_step()
    # Turn changes to opponent even if revision didn't advance past check
    turn_state.is_my_turn = False
    now[0] += 3.5
    res_turn = flow2.run_player_turn_step()
    assert res_turn.status == FlowStepStatus.OBSERVE
    assert len(ctrl.executed) == 4  # never replayed after turn ended


def test_bug04_battle_record_clears_transient_retry_detail_on_execution():
    records = [
        {
            "t": 1000.0,
            "level": "INFO",
            "kind": "recommendation",
            "text": "[推荐] 选择第1个选项",
            "info": {"text": "选择第1个选项"},
        },
        {
            "t": 1001.0,
            "level": "INFO",
            "kind": "retry",
            "text": "当前推荐暂不可执行，继续重试：choice_panel_pending",
            "info": {"reason": "choice_panel_pending"},
        },
        {
            "t": 1004.0,
            "level": "INFO",
            "kind": "execution",
            "text": "[执行] 选择1号位选项",
            "info": {"text": "选择1号位选项"},
        },
    ]
    blocks = battle_record.build_blocks(records)
    assert len(blocks) == 1
    step = blocks[0]["steps"][0]
    assert step["retry_reasons"] == {"choice_panel_pending": 1}
    assert step["detail"] == ""


def test_bug07_turn_end_probe_throttles_identical_warnings():
    reports: list[str] = []
    now = [0.0]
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
        end_turn_button_present=lambda: False,
        _report_automation_diagnostic=lambda _code, msg: reports.append(msg),
        manual_controller=SimpleNamespace(output=lambda _m: None),
        _box_dom_dom_only=False,
        _box_dom_dom_reader=None,
    )
    snap = SimpleNamespace(is_my_turn=True, game_num_turns_in_play=4, log_revision=1)
    for i in range(12):
        now[0] = i * 2.5
        ocr_probes.player_turn_ready(fake_fsm, snap)
    # 12 polls with unchanged text -> only 1st and 10th logged!
    assert len(reports) == 2


def test_box_dom_unsupported_banner_and_choice_fallback_for_assemble_discover_timeline():
    """When HSBox shows '推荐打法暂未适配当前版本' or repeatedly fails while a GENERAL choice
    (2x2 Assemble like BE_087 至暗深处, Discover 1-4, or Timeline) is open, automatically pick
    a valid option instead of stalling the turn until rope."""
    from hshelm_operator.core.adapters.legacy.actions import AssembleChoiceAction, DiscoverChoiceAction
    from hshelm_operator.core.adapters.legacy.recommendation import RecommendationAdapter
    from hshelm_strategies.hsbox.box_api.reader import BoxApiRecommendationReader, BoxDomSource
    from hshelm_strategies.hsbox.ocr.stable_reader import OcrRejectedError

    # 1) BoxDomSource + BoxApiRecommendationReader detects '推荐打法暂未适配当前版本' and skips OCR
    class _UnsupportedDom(BoxDomSource):
        def _page_list(self, now):
            return [{"url": "https://hs-web-embed.lushi.163.com/client-jipaiqi/analysis"}]

        def _evaluate_page(self, page, now):
            return "对手记牌器 推荐打法 Beta 推荐打法暂未适配当前版本，请留意后续更新公告"

    ocr_calls = {"n": 0}
    fake_ocr = SimpleNamespace(
        backend=SimpleNamespace(),
        read=lambda *a, **kw: (ocr_calls.__setitem__("n", ocr_calls["n"] + 1), None)[1],
        read_frame=lambda *a, **kw: (ocr_calls.__setitem__("n", ocr_calls["n"] + 1), None)[1],
    )
    reader = BoxApiRecommendationReader(
        config={},
        fallback=fake_ocr,
        source=_UnsupportedDom(),
        allow_ocr_fallback=True,
        stable_interval_seconds=0.0,
        stable_attempts=1,
    )
    raised = None
    try:
        reader.read(lambda: SimpleNamespace(exact_hash="h", frame_id="f"), lambda f: f)
    except OcrRejectedError as exc:
        raised = exc
    assert raised is not None and "box_recommendation_unsupported" in str(raised)
    assert ocr_calls["n"] == 0

    # 2) Assemble choice fallback (BE_087 至暗深处 with paired cardIds TIME_100 / CS3_025)
    now = [100.0]
    rev = [10]
    state = SimpleNamespace(
        game_num_turns_in_play=7,
        is_my_turn=True,
        my_hand_cards=[],
        my_minions=[],
        my_locations=[],
        oppo_minions=[],
        oppo_locations=[],
        my_hero=None,
        oppo_hero=None,
        hand_entry_count=0,
        reset_count=0,
        discover_choice_count=4,
        discover_choice_pending=False,
        general_choice_seq=4,
        general_choice_source_card_id="BE_087",
        general_choice_cards={0: "TIME_100", 1: "TIME_100", 2: "CS3_025", 3: "CS3_025"},
        general_choice_entity_ids={0: "98", 1: "99", 2: "100", 3: "101"},
        power_options={},
    )

    class _FailingReader:
        def __init__(self, exc_code: str) -> None:
            self.exc_code = exc_code

        def read(self, frame_supplier, crop_fn):
            raise OcrRejectedError(self.exc_code, (None,))

        def read_frame(self, frame, crop_fn):
            raise OcrRejectedError(self.exc_code, (None,))

    class _ChoiceController:
        def __init__(self) -> None:
            self.executed = []

        def execute(self, action, _st):
            self.executed.append(action)
            rev[0] += 1
            state.discover_choice_count = None
            state.general_choice_cards = {}
            state.general_choice_entity_ids = {}
            return SimpleNamespace(executed=True, recovery_needed=False, message="ok")

    ctrl = _ChoiceController()
    fail_reader = _FailingReader("box_recommendation_unsupported")
    flow = RecommendationFlow(
        capture=_DummyCapture(lambda: "h-asm"),
        reader=fail_reader,
        parser=_DummyParser(ActionKind.ASSEMBLE_CHOICE, 1),
        state_supplier=lambda: (SimpleNamespace(**vars(state)), rev[0]),
        adapter=RecommendationAdapter(),
        validator=_DummyValidator(),
        controller=ctrl,
        sleep=lambda _s: None,
        clock=lambda: now[0],
        box_ai=True,
        post_action_delay=0.0,
    )
    # 1st tick observes unsupported -> waits briefly; 2nd tick triggers AssembleChoiceAction(0)
    r1 = flow.run_player_turn_step()
    assert r1.status == FlowStepStatus.RETRY and len(ctrl.executed) == 0
    now[0] += 0.5
    r2 = flow.run_player_turn_step()
    assert r2.status == FlowStepStatus.EXECUTED
    assert len(ctrl.executed) == 1
    assert isinstance(ctrl.executed[0], AssembleChoiceAction)
    assert ctrl.executed[0].choice_index == 0
    assert ctrl.executed[0].choice_entity_id == "98"

    # 3) Normal 3-option Discover fallback after generic recommendation_not_stable >= 5s
    fail_reader.exc_code = "recommendation_not_stable"
    state.discover_choice_count = 3
    state.general_choice_seq = 5
    state.general_choice_source_card_id = "Core_UNG_072"
    state.general_choice_cards = {0: "DEEP_027", 1: "CORE_CS2_179", 2: "CORE_LOOT_013"}
    state.general_choice_entity_ids = {0: "81", 1: "84", 2: "85"}
    r3 = flow.run_player_turn_step()
    assert r3.status == FlowStepStatus.RETRY and len(ctrl.executed) == 1
    now[0] += 5.5
    r4 = flow.run_player_turn_step()
    assert r4.status == FlowStepStatus.EXECUTED
    assert len(ctrl.executed) == 2
    assert isinstance(ctrl.executed[1], DiscoverChoiceAction)
    assert ctrl.executed[1].choice_index == 0 and ctrl.executed[1].choice_count == 3

    # 4) Timeline (TIME_000ta/TIME_000tb) always picks Keep (TIME_000ta)
    fail_reader.exc_code = "box_recommendation_unsupported"
    state.discover_choice_count = 2
    state.general_choice_seq = 6
    state.general_choice_source_card_id = "TIME_000"
    state.general_choice_cards = {0: "TIME_000tb", 1: "TIME_000ta"}
    state.general_choice_entity_ids = {0: "201", 1: "202"}
    flow.run_player_turn_step()
    now[0] += 2.0
    r5 = flow.run_player_turn_step()
    assert r5.status == FlowStepStatus.EXECUTED
    assert isinstance(ctrl.executed[2], DiscoverChoiceAction)
    assert ctrl.executed[2].timeline_card_id == "TIME_000ta"

    # 5) Safety guard: never fires on hearthstone_not_foreground
    fail_reader.exc_code = "hearthstone_not_foreground"
    state.discover_choice_count = 3
    state.general_choice_seq = 7
    state.general_choice_cards = {0: "A", 1: "B", 2: "C"}
    state.general_choice_entity_ids = {0: "301", 1: "302", 2: "303"}
    flow.run_player_turn_step()
    now[0] += 10.0
    r6 = flow.run_player_turn_step()
    assert r6.status == FlowStepStatus.RETRY and len(ctrl.executed) == 3

