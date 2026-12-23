"""Canonical `StrategyProvider` wrapping the real `HearthPilotPlanner` engine."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Optional

from hpc_protocol import (
    DecisionTrace,
    EntityRef,
    GameAction,
    GameObservation,
    StrategyProvider,
)

from .planner import HearthPilotPlanner


def proposed_action_to_game_action(proposed: Any, obs: Optional[GameObservation] = None) -> GameAction:
    """Convert an internal `ProposedAction` emitted by `HearthPilotPlanner` to canonical `GameAction`."""
    raw_kind = getattr(proposed, "action", getattr(proposed, "kind", ""))
    kind = str(getattr(raw_kind, "value", raw_kind)).upper()
    raw = str(getattr(proposed, "raw_instruction", "") or "")
    ent_id_raw = getattr(proposed, "entity_id", None)
    ent_id = int(ent_id_raw) if ent_id_raw is not None and str(ent_id_raw).isdigit() else None

    if kind == "END_TURN":
        return GameAction.end_turn()
    if kind in ("TIMELINE_KEEP", "TIMELINE_UNDO"):
        return GameAction(type="TIMELINE_DECISION", keep_timeline=(kind == "TIMELINE_KEEP"), label=raw)
    if kind == "USE_HERO_POWER":
        tgt = _slot_ref_to_entity(getattr(proposed, "target", None))
        return GameAction.use_hero_power(target=tgt, label=raw)
    if kind == "PLAY_CARD":
        src = getattr(proposed, "source", None)
        slot = max(0, int(getattr(src, "index", 1) or 1) - 1) if src is not None else 0
        tgt = _slot_ref_to_entity(getattr(proposed, "target", None))
        dest = getattr(proposed, "destination", None)
        pos = (max(0, int(dest.index) - 1) if dest is not None and getattr(dest, "index", None) else None)
        return GameAction.play_card(
            slot,
            entity_id=ent_id,
            name=str(getattr(proposed, "source_name", "") or ""),
            target=tgt,
            board_position=pos,
            label=raw,
        )
    if kind == "ATTACK":
        src = _slot_ref_to_entity(getattr(proposed, "source", None)) or EntityRef(zone="OWN_HERO", slot=0)
        tgt = _slot_ref_to_entity(getattr(proposed, "target", None)) or EntityRef(zone="ENEMY_HERO", slot=0)
        return GameAction.attack(src, tgt, label=raw)
    if kind == "TRADE_CARD":
        src = getattr(proposed, "source", None)
        slot = max(0, int(getattr(src, "index", 1) or 1) - 1) if src is not None else 0
        return GameAction(type="TRADE_CARD", source=EntityRef(zone="HAND", slot=slot, entity_id=ent_id), label=raw)
    if kind in ("USE_LOCATION", "USE_MINION_ABILITY", "USE_ABILITY", "LAUNCH_STARSHIP"):
        src = _slot_ref_to_entity(getattr(proposed, "source", None)) or EntityRef(zone="OWN_BOARD", slot=0)
        tgt = _slot_ref_to_entity(getattr(proposed, "target", None))
        return GameAction(type="ACTIVATE_OBJECT", source=src, target=tgt, label=raw)
    if kind in ("CHOOSE_DISCOVER", "ASSEMBLE_CHOICE", "SELECT_TARGET"):
        src = getattr(proposed, "source", None)
        slot = max(0, int(getattr(src, "index", 1) or 1) - 1) if src is not None else 0
        return GameAction.choose_option(slot, choice_card_id=str(getattr(proposed, "choice_card_id", "") or ""), label=raw)
    return GameAction.end_turn()


def _slot_ref_to_entity(ref: Any) -> Optional[EntityRef]:
    if ref is None:
        return None
    owner = str(getattr(ref, "owner", "") or "").lower()
    kind = str(getattr(ref, "kind", "") or "").lower()
    idx = max(0, int(getattr(ref, "index", 1) or 1) - 1)
    is_own = owner in ("friendly", "self", "")
    if kind == "hero":
        return EntityRef(zone="OWN_HERO" if is_own else "ENEMY_HERO", slot=0)
    if kind in ("hand_slot", "hand"):
        return EntityRef(zone="HAND", slot=idx)
    if kind in ("board_slot", "board", "minion", "location"):
        return EntityRef(zone="OWN_BOARD" if is_own else "ENEMY_BOARD", slot=idx)
    if kind == "hero_power":
        return EntityRef(zone="OWN_HERO_POWER", slot=0)
    return None


class HearthPilotStrategy(StrategyProvider):
    """Real neural-search `StrategyProvider` backed by `HearthPilotPlanner` (`.NET 10` + PyTorch)."""

    def __init__(
        self,
        strategy_key: str,
        *,
        log_path: Optional[Path] = None,
        report: Callable[[str], None] = lambda _msg: None,
    ) -> None:
        self.provider_id = strategy_key
        self._planner = HearthPilotPlanner(strategy_key=strategy_key, log_path=log_path, report=report)

    @property
    def planner(self) -> HearthPilotPlanner:
        return self._planner

    def decide(self, obs: GameObservation) -> DecisionTrace:
        raw_state = (obs.metadata or {}).get("legacy_strategy_state")
        if raw_state is None:
            raise RuntimeError(
                "HearthPilotStrategy 需要关联真实 Power.log StrategyState 或通过 HearthstoneSimEnv 运行"
            )
        if obs.phase == "MULLIGAN":
            replace = tuple(int(s) for s in self._planner.choose_mulligan(raw_state))
            hand_len = len(obs.me.hand) if obs.me else 0
            keep = tuple(i for i in range(hand_len) if i not in replace)
            return DecisionTrace(
                action=GameAction.keep_mulligan(keep, replace_slots=replace),
                reason=f"HearthPilot 起手换牌: 替换 {list(replace)}",
                provider_id=self.provider_id,
            )
        actions, score = self._planner.plan(raw_state, 0)
        if not actions:
            return DecisionTrace(action=GameAction.end_turn(), winrate=score, provider_id=self.provider_id)
        primary = proposed_action_to_game_action(actions[0], obs)
        preview = tuple(str(getattr(a, "raw_instruction", a)) for a in actions[:4])
        return DecisionTrace(
            action=primary,
            winrate=float(score) if score is not None else None,
            reason=preview[0] if preview else primary.summary(),
            plan_preview=preview,
            provider_id=self.provider_id,
        )

    def close(self) -> None:
        self._planner.close()
