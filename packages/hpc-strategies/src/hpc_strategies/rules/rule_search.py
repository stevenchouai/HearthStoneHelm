"""Pure-Python heuristic rule-search strategies implementing `StrategyProvider`.

Zero GPU and zero .NET dependencies: supports standalone live play, offline
SimEnv baselines, and millisecond local fast-fallback for MCP anti-rope takeover.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from hpc_protocol import (
    CandidateScore,
    CardEntityView,
    DecisionTrace,
    EntityRef,
    GameAction,
    GameObservation,
    StrategyProvider,
)


@dataclass(frozen=True)
class ArchetypeWeights:
    name: str
    label: str
    face_weight: float
    trade_weight: float
    tempo_weight: float
    mulligan_max_cost: int


ARCHETYPE_PRESETS: dict[str, ArchetypeWeights] = {
    "rule:tempo": ArchetypeWeights("tempo", "节奏规则 (Tempo)", face_weight=1.15, trade_weight=1.35, tempo_weight=1.40, mulligan_max_cost=3),
    "rule:aggro": ArchetypeWeights("aggro", "快攻抢血 (Aggro)", face_weight=2.10, trade_weight=0.75, tempo_weight=1.50, mulligan_max_cost=2),
    "rule:control": ArchetypeWeights("control", "控场解怪 (Control)", face_weight=0.65, trade_weight=2.10, tempo_weight=1.05, mulligan_max_cost=3),
    "rule:midrange": ArchetypeWeights("midrange", "中速交换 (Midrange)", face_weight=1.05, trade_weight=1.55, tempo_weight=1.30, mulligan_max_cost=3),
}


def _minion_threat(m: CardEntityView) -> float:
    score = float(m.atk) * 1.45 + float(m.health) * 0.95
    if m.taunt:
        score += 1.6
    if m.divine_shield:
        score += 1.5
    if m.poisonous:
        score += 2.2
    if m.lifesteal:
        score += 1.4
    if m.windfury:
        score += float(m.atk) * 0.9
    if m.spell_power:
        score += float(m.spell_power) * 1.8
    if m.reborn:
        score += 1.2
    return score


def _estimate_winrate(obs: GameObservation) -> float:
    if obs.me is None or obs.opponent is None:
        return 0.5
    my_board = sum(_minion_threat(m) for m in obs.me.board)
    opp_board = sum(_minion_threat(m) for m in obs.opponent.board)
    my_hp = obs.me.hero.health + obs.me.hero.armor
    opp_hp = obs.opponent.hero.health + obs.opponent.hero.armor
    diff = (my_board - opp_board) * 0.035 + (my_hp - opp_hp) * 0.012 + (obs.me.hand_count - obs.opponent.hand_count) * 0.025
    return max(0.05, min(0.95, 0.5 + diff))


class RuleSearchStrategy(StrategyProvider):
    """Fast deterministic heuristic strategy with lethal detection and board evaluation."""

    def __init__(self, preset_key: str = "rule:tempo") -> None:
        key = preset_key if preset_key in ARCHETYPE_PRESETS else "rule:tempo"
        self.weights = ARCHETYPE_PRESETS[key]
        self.provider_id = key

    def _decide_mulligan(self, obs: GameObservation) -> DecisionTrace:
        if obs.me is None:
            return DecisionTrace(action=GameAction.keep_mulligan(()), reason="空手牌直接确认", provider_id=self.provider_id)
        keep: list[int] = []
        replace: list[int] = []
        for c in obs.me.hand:
            if c.is_coin:
                keep.append(c.slot)
            elif c.cost <= self.weights.mulligan_max_cost:
                keep.append(c.slot)
            else:
                replace.append(c.slot)
        return DecisionTrace(
            action=GameAction.keep_mulligan(tuple(keep), replace_slots=tuple(replace)),
            winrate=0.5,
            reason=f"{self.weights.label}: 保留 <= {self.weights.mulligan_max_cost} 费前期曲线",
            provider_id=self.provider_id,
        )

    def _decide_choice(self, obs: GameObservation) -> DecisionTrace:
        if not obs.choice_options:
            return DecisionTrace(action=GameAction.choose_option(0), reason="默认选择首项", provider_id=self.provider_id)
        # Prefer TIME_000ta (keep) by default on rewind unless score says otherwise, or pick best option
        best_opt = obs.choice_options[0]
        for opt in obs.choice_options:
            if opt.card_id == "TIME_000ta":
                best_opt = opt
                break
        return DecisionTrace(
            action=GameAction.choose_option(best_opt.slot, choice_card_id=best_opt.card_id, target=best_opt.target_ref),
            winrate=_estimate_winrate(obs),
            reason=f"选择 {best_opt.name_zh or best_opt.card_id or ('#' + str(best_opt.slot + 1))}",
            provider_id=self.provider_id,
        )

    def _score_action(self, obs: GameObservation, action: GameAction) -> tuple[float, str]:
        w = self.weights
        if action.type == "END_TURN":
            return 0.0, "结束回合"
        if action.type == "CONCEDE":
            return -1000.0, "不主动投降"

        me = obs.me
        opp = obs.opponent
        if me is None or opp is None:
            return 0.1, action.summary()

        opp_ehp = opp.hero.health + opp.hero.armor
        has_taunt = any(m.taunt and not m.stealth and not m.dormant and not m.immune for m in opp.board)

        if action.type == "ATTACK" and action.source and action.target:
            attacker: Optional[CardEntityView] = None
            if action.source.zone == "OWN_HERO":
                attacker = me.hero
            elif action.source.zone == "OWN_BOARD" and 0 <= action.source.slot < len(me.board):
                attacker = me.board[action.source.slot]
            atk_val = attacker.atk if attacker else 2
            atk_hp = attacker.health if attacker else 2
            atk_shield = attacker.divine_shield if attacker else False
            atk_poison = attacker.poisonous if attacker else False

            if action.target.zone == "ENEMY_HERO":
                if has_taunt:
                    return -50.0, "敌方存在嘲讽"
                # Lethal priority!
                if atk_val >= opp_ehp:
                    return 500.0 + atk_val, f"斩杀敌方英雄 ({atk_val} >= {opp_ehp})"
                total_face_atk = sum(m.atk for m in me.board if m.can_attack and not m.rush_only) + (
                    me.hero.atk if me.hero.can_attack else 0
                )
                if total_face_atk >= opp_ehp:
                    return 300.0 + atk_val, f"叫杀路线打脸 ({total_face_atk} >= {opp_ehp})"
                return float(atk_val) * w.face_weight + 1.5, f"攻击敌方英雄造成 {atk_val} 伤害"

            if action.target.zone == "ENEMY_BOARD" and 0 <= action.target.slot < len(opp.board):
                defender = opp.board[action.target.slot]
                kills_def = (atk_val >= defender.health or atk_poison) and not defender.divine_shield
                dies_atk = (
                    defender.atk >= atk_hp or defender.poisonous
                ) and not atk_shield and action.source.zone == "OWN_BOARD"
                score = 0.0
                if kills_def:
                    score += _minion_threat(defender) * w.trade_weight * 1.4
                else:
                    score += min(atk_val, defender.health) * 0.65 * w.trade_weight
                if defender.taunt:
                    score += 4.0
                if dies_atk and attacker is not None:
                    score -= _minion_threat(attacker) * 0.95
                elif not dies_atk:
                    score += 2.5  # value trade / free kill
                if action.source.zone == "OWN_HERO" and defender.atk >= me.hero.health + me.hero.armor:
                    score -= 100.0
                return score, f"交换 {defender.name_zh or defender.card_id}"

        if action.type == "PLAY_CARD" and action.source and 0 <= action.source.slot < len(me.hand):
            card = me.hand[action.source.slot]
            score = (float(card.cost) * 1.8 + 2.0) * w.tempo_weight
            if card.card_type == "MINION":
                score += (card.atk * 0.9 + card.health * 0.7) * w.tempo_weight
                if len(me.board) >= 7:
                    return -50.0, "己方场面已满"
            elif card.card_type == "WEAPON":
                score += (card.atk * 1.2 + card.health * 0.9) * w.tempo_weight
            elif card.card_type == "LOCATION":
                score += 4.5 * w.tempo_weight
            elif card.card_type == "SPELL":
                score += 2.5
                if action.target and action.target.zone == "ENEMY_HERO":
                    score += 2.0 * w.face_weight
                elif action.target and action.target.zone == "ENEMY_BOARD" and 0 <= action.target.slot < len(opp.board):
                    score += _minion_threat(opp.board[action.target.slot]) * 0.6 * w.trade_weight
            if card.is_coin:
                # Only play Coin if it unlocks a higher-cost playable card
                unlocks = any(c.cost == me.mana + 1 and not c.is_coin for c in me.hand)
                score = 6.0 if unlocks else -2.0
            return score, f"打出 {card.name_zh or card.card_id} ({card.cost}费)"

        if action.type == "ACTIVATE_OBJECT":
            return 4.2 * w.tempo_weight, f"激活场上物件 {action.summary()}"

        if action.type == "USE_HERO_POWER":
            bonus = 1.2 * w.face_weight if (action.target and action.target.zone == "ENEMY_HERO") else 0.8
            return 1.6 + bonus, "使用英雄技能"

        if action.type in ("TRADE_CARD", "FORGE_CARD", "PREPARE_CARD"):
            return 1.2, action.summary()

        return 0.5, action.summary()

    def _fallback_enumerate(self, obs: GameObservation) -> list[GameAction]:
        me = obs.me
        opp = obs.opponent
        if me is None or opp is None:
            return [GameAction.end_turn()]
        actions: list[GameAction] = []
        taunts = [m for m in opp.board if m.taunt and not m.stealth and not m.dormant and not m.immune]
        attack_targets = taunts if taunts else [m for m in opp.board if not m.stealth and not m.dormant and not m.immune]

        for m in me.board:
            if not m.can_attack or m.frozen or m.dormant or m.atk <= 0:
                continue
            src = EntityRef(zone="OWN_BOARD", slot=m.slot, entity_id=m.entity_id, card_id=m.card_id, name=m.name_zh)
            if not taunts and not m.rush_only:
                actions.append(
                    GameAction.attack(
                        src,
                        EntityRef(zone="ENEMY_HERO", slot=0, entity_id=opp.hero.entity_id, name=opp.hero.name_zh),
                        label=f"{m.name_zh or m.card_id} -> 敌方英雄",
                    )
                )
            for em in attack_targets:
                actions.append(
                    GameAction.attack(
                        src,
                        EntityRef(zone="ENEMY_BOARD", slot=em.slot, entity_id=em.entity_id, card_id=em.card_id, name=em.name_zh),
                        label=f"{m.name_zh or m.card_id} -> {em.name_zh or em.card_id}",
                    )
                )

        if me.hero.can_attack and not me.hero.frozen and me.hero.atk > 0:
            hsrc = EntityRef(zone="OWN_HERO", slot=0, entity_id=me.hero.entity_id, name=me.hero.name_zh)
            if not taunts:
                actions.append(
                    GameAction.attack(
                        hsrc,
                        EntityRef(zone="ENEMY_HERO", slot=0, entity_id=opp.hero.entity_id, name=opp.hero.name_zh),
                        label="己方英雄 -> 敌方英雄",
                    )
                )
            for em in attack_targets:
                actions.append(
                    GameAction.attack(
                        hsrc,
                        EntityRef(zone="ENEMY_BOARD", slot=em.slot, entity_id=em.entity_id, card_id=em.card_id, name=em.name_zh),
                        label=f"己方英雄 -> {em.name_zh or em.card_id}",
                    )
                )

        for c in me.hand:
            if c.cost <= me.mana and (c.card_type != "MINION" or len(me.board) < 7):
                actions.append(
                    GameAction.play_card(
                        c.slot,
                        entity_id=c.entity_id,
                        card_id=c.card_id,
                        name=c.name_zh,
                        board_position=len(me.board) if c.card_type == "MINION" else None,
                    )
                )

        if me.hero_power is not None and me.hero_power.can_use and me.hero_power.cost <= me.mana:
            actions.append(
                GameAction.use_hero_power(
                    source=EntityRef(
                        zone="OWN_HERO_POWER",
                        slot=0,
                        entity_id=me.hero_power.entity_id,
                        card_id=me.hero_power.card_id,
                        name=me.hero_power.name_zh,
                    )
                )
            )
        actions.append(GameAction.end_turn())
        return actions

    def decide(self, obs: GameObservation) -> DecisionTrace:
        if obs.phase == "MULLIGAN":
            return self._decide_mulligan(obs)
        if obs.phase == "CHOICE":
            return self._decide_choice(obs)
        if obs.phase == "TIMELINE":
            return DecisionTrace(
                action=GameAction(type="TIMELINE_DECISION", keep_timeline=True, label="保留时间线"),
                winrate=_estimate_winrate(obs),
                reason="默认保留当前时间线",
                provider_id=self.provider_id,
            )

        legal = list(obs.legal_actions) if obs.legal_actions else self._fallback_enumerate(obs)
        scored: list[tuple[float, GameAction, str]] = []
        for act in legal:
            sc, why = self._score_action(obs, act)
            scored.append((sc, act, why))
        scored.sort(key=lambda item: item[0], reverse=True)
        best_score, best_act, best_why = scored[0]
        wr = _estimate_winrate(obs)
        top_cands = tuple(
            CandidateScore(label=why or act.summary(), action=act, score=round(sc, 3), winrate=round(wr, 3))
            for sc, act, why in scored[:4]
        )
        return DecisionTrace(
            action=best_act,
            winrate=round(wr, 4),
            confidence=min(0.99, max(0.5, 0.5 + abs(best_score) * 0.02)),
            reason=f"{self.weights.label}: {best_why}",
            plan_preview=tuple(act.summary() for _, act, _ in scored[:3]),
            candidates=top_cands,
            provider_id=self.provider_id,
        )
