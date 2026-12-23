"""Clean third-party `StrategyProvider` template implementing canonical `hpc-protocol`."""

from __future__ import annotations

from hpc_protocol import (
    DecisionTrace,
    EntityRef,
    GameAction,
    GameObservation,
    StrategyProvider,
)


class BurnMageStarterStrategy(StrategyProvider):
    """Minimal, readable Burn Mage strategy runnable in both SimEnv and LiveEnv."""

    provider_id = "community.burn-mage-starter"

    def decide(self, obs: GameObservation) -> DecisionTrace:
        # 1. Mulligan: keep Coin and <= 2 cost tempo/burn cards
        if obs.phase == "MULLIGAN":
            if obs.me is None:
                return DecisionTrace(action=GameAction.keep_mulligan(()), reason="空手牌确认")
            keep = tuple(c.slot for c in obs.me.hand if c.is_coin or c.cost <= 2)
            replace = tuple(c.slot for c in obs.me.hand if c.slot not in keep)
            return DecisionTrace(
                action=GameAction.keep_mulligan(keep, replace_slots=replace),
                winrate=0.5,
                reason="保留 1-2 费前期节奏与低费法术",
                provider_id=self.provider_id,
            )

        # 2. Discover / Choose One / Rewind
        if obs.phase == "CHOICE":
            first = obs.choice_options[0] if obs.choice_options else None
            return DecisionTrace(
                action=GameAction.choose_option(0, choice_card_id=first.card_id if first else ""),
                reason=f"选择选项 #1 ({first.name_zh or first.card_id})" if first else "选择首项",
                provider_id=self.provider_id,
            )

        if obs.phase == "TIMELINE":
            return DecisionTrace(
                action=GameAction(type="TIMELINE_DECISION", keep_timeline=True),
                reason="保留当前时间线",
                provider_id=self.provider_id,
            )

        legal = obs.legal_actions or ()
        if not legal:
            return DecisionTrace(action=GameAction.end_turn(), reason="无可用动作", provider_id=self.provider_id)

        # 3. Prioritize enemy-hero attacks (lethal/face pressure), then playable cards, then minion trades, then hero power
        face_attacks = [a for a in legal if a.type == "ATTACK" and a.target and a.target.zone == "ENEMY_HERO"]
        if face_attacks:
            return DecisionTrace(action=face_attacks[0], reason="随从打脸施压", provider_id=self.provider_id)

        plays = [a for a in legal if a.type == "PLAY_CARD"]
        if plays:
            # Prefer targeted face spells or highest-tempo plays
            face_spells = [a for a in plays if a.target and a.target.zone == "ENEMY_HERO"]
            chosen = face_spells[0] if face_spells else plays[0]
            return DecisionTrace(action=chosen, reason=f"出牌: {chosen.summary()}", provider_id=self.provider_id)

        trades = [a for a in legal if a.type == "ATTACK"]
        if trades:
            return DecisionTrace(action=trades[0], reason=f"随从交换: {trades[0].summary()}", provider_id=self.provider_id)

        hp_face = [a for a in legal if a.type == "USE_HERO_POWER" and a.target and a.target.zone == "ENEMY_HERO"]
        if hp_face:
            return DecisionTrace(action=hp_face[0], reason="英雄技能点脸", provider_id=self.provider_id)

        hp_any = [a for a in legal if a.type == "USE_HERO_POWER"]
        if hp_any:
            return DecisionTrace(action=hp_any[0], reason="使用英雄技能", provider_id=self.provider_id)

        return DecisionTrace(action=GameAction.end_turn(), reason="本回合行动完毕", provider_id=self.provider_id)
