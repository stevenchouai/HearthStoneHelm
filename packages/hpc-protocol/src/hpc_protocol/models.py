"""Canonical data models for HearthPilot-Client Open SDK Protocol v1.0.

All coordinates are strictly pixel-free: entities are addressed via dual-addressing
`EntityRef(zone, slot, entity_id?, card_id?)` where `slot` is the 0-based left-to-right
visual index and optional `entity_id` allows drift-proof relocation against `Power.log`
or FasterStone simulator state.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Optional

PROTOCOL_SCHEMA_VERSION = "1.0"

DecisionPhase = Literal["MULLIGAN", "MAIN_ACTION", "CHOICE", "TIMELINE", "GAME_OVER"]
GameFormat = Literal["STANDARD", "WILD", "TWIST", "ARENA", "UNKNOWN"]
CardType = Literal["MINION", "SPELL", "WEAPON", "LOCATION", "HERO", "HERO_POWER", "UNKNOWN"]
ChoiceKind = Literal[
    "MULLIGAN",
    "DISCOVER",
    "CHOOSE_ONE",
    "TITAN",
    "ASSEMBLE",
    "TARGET_SELECT",
    "REWIND",
]
ActionType = Literal[
    "KEEP_MULLIGAN",
    "PLAY_CARD",
    "ATTACK",
    "USE_HERO_POWER",
    "ACTIVATE_OBJECT",
    "TRADE_CARD",
    "PREPARE_CARD",
    "FORGE_CARD",
    "CHOOSE_OPTION",
    "TIMELINE_DECISION",
    "END_TURN",
    "CONCEDE",
]
RefZone = Literal[
    "HAND",
    "OWN_BOARD",
    "ENEMY_BOARD",
    "OWN_HERO",
    "ENEMY_HERO",
    "OWN_HERO_POWER",
    "CHOICE",
]
TurnPlanContinuation = Literal["WAIT", "AUTO_FINISH", "END_TURN"]


def _opt_int(val: Any) -> Optional[int]:
    if val is None or val == "":
        return None
    return int(val)


def _opt_float(val: Any) -> Optional[float]:
    if val is None or val == "":
        return None
    return float(val)


def _int_tuple(vals: Any) -> Optional[tuple[int, ...]]:
    if vals is None:
        return None
    return tuple(int(v) for v in vals)


@dataclass(frozen=True)
class EntityRef:
    """Dual-addressed entity reference (`slot` + optional `entity_id`)."""

    zone: RefZone
    slot: int = 0
    entity_id: Optional[int] = None
    card_id: str = ""
    name: str = ""

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"zone": self.zone, "slot": int(self.slot)}
        if self.entity_id is not None:
            out["entity_id"] = int(self.entity_id)
        if self.card_id:
            out["card_id"] = self.card_id
        if self.name:
            out["name"] = self.name
        return out

    @classmethod
    def from_dict(cls, data: Optional[dict[str, Any]]) -> Optional["EntityRef"]:
        if data is None:
            return None
        return cls(
            zone=data["zone"],
            slot=int(data.get("slot", 0)),
            entity_id=_opt_int(data.get("entity_id")),
            card_id=str(data.get("card_id", "")),
            name=str(data.get("name", "")),
        )


@dataclass(frozen=True)
class CardEntityView:
    """Normalized public view of a hero, weapon, hero power, hand card, minion, or location."""

    slot: int = 0
    entity_id: Optional[int] = None
    card_id: str = ""
    name_zh: str = ""
    card_type: CardType = "UNKNOWN"
    cost: int = 0
    atk: int = 0
    health: int = 0
    max_health: int = 0
    armor: int = 0
    can_attack: bool = False
    can_use: bool = False
    rush_only: bool = False
    taunt: bool = False
    divine_shield: bool = False
    stealth: bool = False
    immune: bool = False
    frozen: bool = False
    poisonous: bool = False
    lifesteal: bool = False
    windfury: bool = False
    reborn: bool = False
    deathrattle: bool = False
    spell_power: int = 0
    tradeable: bool = False
    forgeable: bool = False
    prepareable: bool = False
    dormant: int = 0
    cooldown: int = 0
    is_coin: bool = False
    is_location: bool = False
    is_titan: bool = False
    card_text_zh: str = ""
    attached_ids: tuple[str, ...] = ()
    raw_tags: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "slot": int(self.slot),
            "entity_id": self.entity_id,
            "card_id": self.card_id,
            "name_zh": self.name_zh,
            "card_type": self.card_type,
            "cost": int(self.cost),
            "atk": int(self.atk),
            "health": int(self.health),
            "max_health": int(self.max_health),
            "armor": int(self.armor),
            "can_attack": bool(self.can_attack),
            "can_use": bool(self.can_use),
            "rush_only": bool(self.rush_only),
            "taunt": bool(self.taunt),
            "divine_shield": bool(self.divine_shield),
            "stealth": bool(self.stealth),
            "immune": bool(self.immune),
            "frozen": bool(self.frozen),
            "poisonous": bool(self.poisonous),
            "lifesteal": bool(self.lifesteal),
            "windfury": bool(self.windfury),
            "reborn": bool(self.reborn),
            "deathrattle": bool(self.deathrattle),
            "spell_power": int(self.spell_power),
            "tradeable": bool(self.tradeable),
            "forgeable": bool(self.forgeable),
            "prepareable": bool(self.prepareable),
            "dormant": int(self.dormant),
            "cooldown": int(self.cooldown),
            "is_coin": bool(self.is_coin),
            "is_location": bool(self.is_location),
            "is_titan": bool(self.is_titan),
            "card_text_zh": self.card_text_zh,
            "attached_ids": list(self.attached_ids),
            "raw_tags": {str(k): int(v) for k, v in self.raw_tags.items()},
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CardEntityView":
        return cls(
            slot=int(data.get("slot", 0)),
            entity_id=_opt_int(data.get("entity_id")),
            card_id=str(data.get("card_id", "")),
            name_zh=str(data.get("name_zh", "")),
            card_type=data.get("card_type", "UNKNOWN"),
            cost=int(data.get("cost", 0)),
            atk=int(data.get("atk", 0)),
            health=int(data.get("health", 0)),
            max_health=int(data.get("max_health", 0)),
            armor=int(data.get("armor", 0)),
            can_attack=bool(data.get("can_attack", False)),
            can_use=bool(data.get("can_use", False)),
            rush_only=bool(data.get("rush_only", False)),
            taunt=bool(data.get("taunt", False)),
            divine_shield=bool(data.get("divine_shield", False)),
            stealth=bool(data.get("stealth", False)),
            immune=bool(data.get("immune", False)),
            frozen=bool(data.get("frozen", False)),
            poisonous=bool(data.get("poisonous", False)),
            lifesteal=bool(data.get("lifesteal", False)),
            windfury=bool(data.get("windfury", False)),
            reborn=bool(data.get("reborn", False)),
            deathrattle=bool(data.get("deathrattle", False)),
            spell_power=int(data.get("spell_power", 0)),
            tradeable=bool(data.get("tradeable", False)),
            forgeable=bool(data.get("forgeable", False)),
            prepareable=bool(data.get("prepareable", False)),
            dormant=int(data.get("dormant", 0)),
            cooldown=int(data.get("cooldown", 0)),
            is_coin=bool(data.get("is_coin", False)),
            is_location=bool(data.get("is_location", False)),
            is_titan=bool(data.get("is_titan", False)),
            card_text_zh=str(data.get("card_text_zh", "")),
            attached_ids=tuple(str(x) for x in data.get("attached_ids", ())),
            raw_tags={str(k): int(v) for k, v in (data.get("raw_tags") or {}).items()},
        )


@dataclass(frozen=True)
class PlayerSideView:
    """Fair-visibility snapshot for one player side (`me` or `opponent`)."""

    player_id: int = 1
    hero_class: str = "UNKNOWN"
    hero: CardEntityView = field(default_factory=lambda: CardEntityView(card_type="HERO"))
    hero_power: Optional[CardEntityView] = None
    weapon: Optional[CardEntityView] = None
    mana: int = 0
    max_mana: int = 0
    overload_locked: int = 0
    overload_next: int = 0
    hand: tuple[CardEntityView, ...] = ()
    hand_count: int = 0
    board: tuple[CardEntityView, ...] = ()
    deck_count: int = 0
    known_deck_cards: dict[str, int] = field(default_factory=dict)
    secret_count: int = 0
    secrets: tuple[str, ...] = ()
    corpses: int = 0
    fatigue: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "player_id": int(self.player_id),
            "hero_class": self.hero_class,
            "hero": self.hero.to_dict(),
            "hero_power": self.hero_power.to_dict() if self.hero_power else None,
            "weapon": self.weapon.to_dict() if self.weapon else None,
            "mana": int(self.mana),
            "max_mana": int(self.max_mana),
            "overload_locked": int(self.overload_locked),
            "overload_next": int(self.overload_next),
            "hand": [c.to_dict() for c in self.hand],
            "hand_count": int(self.hand_count),
            "board": [b.to_dict() for b in self.board],
            "deck_count": int(self.deck_count),
            "known_deck_cards": {str(k): int(v) for k, v in self.known_deck_cards.items()},
            "secret_count": int(self.secret_count),
            "secrets": list(self.secrets),
            "corpses": int(self.corpses),
            "fatigue": int(self.fatigue),
        }

    @classmethod
    def from_dict(cls, data: Optional[dict[str, Any]]) -> Optional["PlayerSideView"]:
        if data is None:
            return None
        hp_raw = data.get("hero_power")
        wp_raw = data.get("weapon")
        hand = tuple(CardEntityView.from_dict(c) for c in data.get("hand", ()))
        return cls(
            player_id=int(data.get("player_id", 1)),
            hero_class=str(data.get("hero_class", "UNKNOWN")),
            hero=CardEntityView.from_dict(data["hero"])
            if isinstance(data.get("hero"), dict)
            else CardEntityView(card_type="HERO"),
            hero_power=CardEntityView.from_dict(hp_raw) if isinstance(hp_raw, dict) else None,
            weapon=CardEntityView.from_dict(wp_raw) if isinstance(wp_raw, dict) else None,
            mana=int(data.get("mana", 0)),
            max_mana=int(data.get("max_mana", 0)),
            overload_locked=int(data.get("overload_locked", 0)),
            overload_next=int(data.get("overload_next", 0)),
            hand=hand,
            hand_count=int(data.get("hand_count", len(hand))),
            board=tuple(CardEntityView.from_dict(b) for b in data.get("board", ())),
            deck_count=int(data.get("deck_count", 0)),
            known_deck_cards={
                str(k): int(v) for k, v in (data.get("known_deck_cards") or {}).items()
            },
            secret_count=int(data.get("secret_count", 0)),
            secrets=tuple(str(s) for s in data.get("secrets", ())),
            corpses=int(data.get("corpses", 0)),
            fatigue=int(data.get("fatigue", 0)),
        )


@dataclass(frozen=True)
class PublicEvent:
    """Publicly observable play/attack/trigger event (secrets redacted as UNKNOWN_SECRET)."""

    turn: int
    is_own: bool
    event_type: str
    source_card_id: str = ""
    target_card_id: str = ""
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "turn": int(self.turn),
            "is_own": bool(self.is_own),
            "event_type": self.event_type,
            "source_card_id": self.source_card_id,
            "target_card_id": self.target_card_id,
            "detail": self.detail,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PublicEvent":
        return cls(
            turn=int(data.get("turn", 0)),
            is_own=bool(data.get("is_own", False)),
            event_type=str(data.get("event_type", "")),
            source_card_id=str(data.get("source_card_id", "")),
            target_card_id=str(data.get("target_card_id", "")),
            detail=str(data.get("detail", "")),
        )


@dataclass(frozen=True)
class ChoiceOptionView:
    """Single option in a Discover / Choose One / Titan / Assemble / Rewind prompt."""

    slot: int
    entity_id: Optional[int] = None
    card_id: str = ""
    name_zh: str = ""
    card_text_zh: str = ""
    target_ref: Optional[EntityRef] = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "slot": int(self.slot),
            "entity_id": self.entity_id,
            "card_id": self.card_id,
            "name_zh": self.name_zh,
            "card_text_zh": self.card_text_zh,
        }
        if self.target_ref is not None:
            out["target_ref"] = self.target_ref.to_dict()
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ChoiceOptionView":
        return cls(
            slot=int(data.get("slot", 0)),
            entity_id=_opt_int(data.get("entity_id")),
            card_id=str(data.get("card_id", "")),
            name_zh=str(data.get("name_zh", "")),
            card_text_zh=str(data.get("card_text_zh", "")),
            target_ref=EntityRef.from_dict(data.get("target_ref")),
        )


@dataclass(frozen=True)
class GameAction:
    """Pixel-free semantic action shared identically by LiveEnv and SimEnv."""

    type: ActionType
    source: Optional[EntityRef] = None
    target: Optional[EntityRef] = None
    board_position: Optional[int] = None
    choose_one_index: Optional[int] = None
    choice_slot: Optional[int] = None
    choice_card_id: str = ""
    keep_slots: Optional[tuple[int, ...]] = None
    replace_slots: Optional[tuple[int, ...]] = None
    keep_timeline: Optional[bool] = None
    label: str = ""

    @classmethod
    def end_turn(cls) -> "GameAction":
        return cls(type="END_TURN", label="结束回合")

    @classmethod
    def concede(cls) -> "GameAction":
        return cls(type="CONCEDE", label="认输")

    @classmethod
    def keep_mulligan(
        cls,
        keep_slots: tuple[int, ...],
        *,
        replace_slots: Optional[tuple[int, ...]] = None,
    ) -> "GameAction":
        return cls(
            type="KEEP_MULLIGAN",
            keep_slots=tuple(int(s) for s in keep_slots),
            replace_slots=tuple(int(s) for s in replace_slots)
            if replace_slots is not None
            else None,
        )

    @classmethod
    def play_card(
        cls,
        slot: int,
        *,
        entity_id: Optional[int] = None,
        card_id: str = "",
        name: str = "",
        target: Optional[EntityRef] = None,
        board_position: Optional[int] = None,
        choose_one_index: Optional[int] = None,
        choice_card_id: str = "",
        label: str = "",
    ) -> "GameAction":
        return cls(
            type="PLAY_CARD",
            source=EntityRef(
                zone="HAND", slot=slot, entity_id=entity_id, card_id=card_id, name=name
            ),
            target=target,
            board_position=board_position,
            choose_one_index=choose_one_index,
            choice_card_id=choice_card_id,
            label=label,
        )

    @classmethod
    def attack(
        cls,
        source: EntityRef,
        target: EntityRef,
        *,
        label: str = "",
    ) -> "GameAction":
        return cls(type="ATTACK", source=source, target=target, label=label)

    @classmethod
    def use_hero_power(
        cls,
        *,
        source: Optional[EntityRef] = None,
        target: Optional[EntityRef] = None,
        choose_one_index: Optional[int] = None,
        choice_card_id: str = "",
        label: str = "",
    ) -> "GameAction":
        return cls(
            type="USE_HERO_POWER",
            source=source or EntityRef(zone="OWN_HERO_POWER", slot=0),
            target=target,
            choose_one_index=choose_one_index,
            choice_card_id=choice_card_id,
            label=label,
        )

    @classmethod
    def choose_option(
        cls,
        choice_slot: int,
        *,
        choice_card_id: str = "",
        target: Optional[EntityRef] = None,
        label: str = "",
    ) -> "GameAction":
        return cls(
            type="CHOOSE_OPTION",
            choice_slot=int(choice_slot),
            choice_card_id=choice_card_id,
            target=target,
            label=label,
        )

    def summary(self) -> str:
        if self.label:
            return self.label
        if self.type == "END_TURN":
            return "结束回合"
        if self.type == "CONCEDE":
            return "认输"
        if self.type == "KEEP_MULLIGAN":
            if self.replace_slots is not None:
                return (
                    f"换牌: 替换槽位 {list(self.replace_slots)}"
                    if self.replace_slots
                    else "换牌: 全部保留"
                )
            return f"换牌: 保留槽位 {list(self.keep_slots or ())}"
        if self.type == "CHOOSE_OPTION":
            suffix = f" ({self.choice_card_id})" if self.choice_card_id else ""
            return f"选择选项 #{self.choice_slot}{suffix}"
        if self.type == "TIMELINE_DECISION":
            return "时光回溯: 保留" if self.keep_timeline is not False else "时光回溯: 重来"
        src = (
            f"{self.source.name or self.source.card_id or self.source.zone}[{self.source.slot}]"
            if self.source
            else ""
        )
        dst = (
            f" -> {self.target.name or self.target.card_id or self.target.zone}[{self.target.slot}]"
            if self.target
            else ""
        )
        pos = f" @pos={self.board_position}" if self.board_position is not None else ""
        return f"{self.type} {src}{pos}{dst}".strip()

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"type": self.type}
        if self.source is not None:
            out["source"] = self.source.to_dict()
        if self.target is not None:
            out["target"] = self.target.to_dict()
        if self.board_position is not None:
            out["board_position"] = int(self.board_position)
        if self.choose_one_index is not None:
            out["choose_one_index"] = int(self.choose_one_index)
        if self.choice_slot is not None:
            out["choice_slot"] = int(self.choice_slot)
        if self.choice_card_id:
            out["choice_card_id"] = self.choice_card_id
        if self.keep_slots is not None:
            out["keep_slots"] = list(self.keep_slots)
        if self.replace_slots is not None:
            out["replace_slots"] = list(self.replace_slots)
        if self.keep_timeline is not None:
            out["keep_timeline"] = bool(self.keep_timeline)
        if self.label:
            out["label"] = self.label
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "GameAction":
        return cls(
            type=data["type"],
            source=EntityRef.from_dict(data.get("source")),
            target=EntityRef.from_dict(data.get("target")),
            board_position=_opt_int(data.get("board_position")),
            choose_one_index=_opt_int(data.get("choose_one_index")),
            choice_slot=_opt_int(data.get("choice_slot")),
            choice_card_id=str(data.get("choice_card_id", "")),
            keep_slots=_int_tuple(data.get("keep_slots")),
            replace_slots=_int_tuple(data.get("replace_slots")),
            keep_timeline=(
                bool(data["keep_timeline"]) if data.get("keep_timeline") is not None else None
            ),
            label=str(data.get("label", "")),
        )


@dataclass(frozen=True)
class GameObservation:
    """Isomorphic game state observation emitted by both LiveEnv and SimEnv."""

    schema_version: str = PROTOCOL_SCHEMA_VERSION
    match_id: str = ""
    log_revision: int = 0
    game_format: GameFormat = "STANDARD"
    phase: DecisionPhase = "MAIN_ACTION"
    turn: int = 1
    is_my_turn: bool = True
    is_first_player: bool = True
    rope_remaining_sec: Optional[float] = None
    rope_burning: bool = False
    deck_name: str = ""
    deck_code: str = ""
    me: Optional[PlayerSideView] = None
    opponent: Optional[PlayerSideView] = None
    choice_kind: Optional[ChoiceKind] = None
    choice_options: tuple[ChoiceOptionView, ...] = ()
    events: tuple[PublicEvent, ...] = ()
    legal_actions: Optional[tuple[GameAction, ...]] = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "match_id": self.match_id,
            "log_revision": int(self.log_revision),
            "game_format": self.game_format,
            "phase": self.phase,
            "turn": int(self.turn),
            "is_my_turn": bool(self.is_my_turn),
            "is_first_player": bool(self.is_first_player),
            "rope_remaining_sec": self.rope_remaining_sec,
            "rope_burning": bool(self.rope_burning),
            "deck_name": self.deck_name,
            "deck_code": self.deck_code,
            "me": self.me.to_dict() if self.me else None,
            "opponent": self.opponent.to_dict() if self.opponent else None,
            "choice_kind": self.choice_kind,
            "choice_options": [c.to_dict() for c in self.choice_options],
            "events": [e.to_dict() for e in self.events],
            "legal_actions": (
                [a.to_dict() for a in self.legal_actions]
                if self.legal_actions is not None
                else None
            ),
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "GameObservation":
        la_raw = data.get("legal_actions")
        return cls(
            schema_version=str(data.get("schema_version", PROTOCOL_SCHEMA_VERSION)),
            match_id=str(data.get("match_id", "")),
            log_revision=int(data.get("log_revision", 0)),
            game_format=data.get("game_format", "STANDARD"),
            phase=data.get("phase", "MAIN_ACTION"),
            turn=int(data.get("turn", 1)),
            is_my_turn=bool(data.get("is_my_turn", True)),
            is_first_player=bool(data.get("is_first_player", True)),
            rope_remaining_sec=_opt_float(data.get("rope_remaining_sec")),
            rope_burning=bool(data.get("rope_burning", False)),
            deck_name=str(data.get("deck_name", "")),
            deck_code=str(data.get("deck_code", "")),
            me=PlayerSideView.from_dict(data.get("me")),
            opponent=PlayerSideView.from_dict(data.get("opponent")),
            choice_kind=data.get("choice_kind"),
            choice_options=tuple(
                ChoiceOptionView.from_dict(c) for c in data.get("choice_options", ())
            ),
            events=tuple(PublicEvent.from_dict(e) for e in data.get("events", ())),
            legal_actions=(
                tuple(GameAction.from_dict(a) for a in la_raw)
                if la_raw is not None
                else None
            ),
            metadata=dict(data.get("metadata") or {}),
        )

    def to_compact_prompt_view(self, *, include_card_text: bool = True) -> dict[str, Any]:
        """Produce a compact, hallucination-resistant view for MCP / LLM agents."""

        def _fmt_card(c: CardEntityView) -> dict[str, Any]:
            item: dict[str, Any] = {
                "slot": c.slot,
                "card_id": c.card_id,
                "name": c.name_zh or c.card_id,
                "type": c.card_type,
                "cost": c.cost,
            }
            if c.entity_id is not None:
                item["entity_id"] = c.entity_id
            if c.card_type in ("MINION", "WEAPON", "HERO") or c.atk or c.health:
                item["atk"] = c.atk
                item["hp"] = f"{c.health}/{c.max_health}" if c.max_health else c.health
            flags = [
                k
                for k, v in (
                    ("can_attack", c.can_attack),
                    ("can_use", c.can_use),
                    ("rush_only", c.rush_only),
                    ("taunt", c.taunt),
                    ("divine_shield", c.divine_shield),
                    ("stealth", c.stealth),
                    ("immune", c.immune),
                    ("frozen", c.frozen),
                    ("poisonous", c.poisonous),
                    ("lifesteal", c.lifesteal),
                    ("windfury", c.windfury),
                    ("reborn", c.reborn),
                    ("deathrattle", c.deathrattle),
                    ("tradeable", c.tradeable),
                    ("forgeable", c.forgeable),
                    ("prepareable", c.prepareable),
                )
                if v
            ]
            if flags:
                item["flags"] = flags
            if c.spell_power:
                item["spell_power"] = c.spell_power
            if c.dormant:
                item["dormant"] = c.dormant
            if include_card_text and c.card_text_zh:
                item["text"] = c.card_text_zh
            return item

        me_view: dict[str, Any] = {}
        if self.me is not None:
            me_view = {
                "class": self.me.hero_class,
                "hp": self.me.hero.health,
                "armor": self.me.hero.armor,
                "atk": self.me.hero.atk,
                "mana": f"{self.me.mana}/{self.me.max_mana}",
                "deck_count": self.me.deck_count,
                "hand": [_fmt_card(c) for c in self.me.hand],
                "board": [_fmt_card(b) for b in self.me.board],
            }
            if self.me.hero_power is not None:
                me_view["hero_power"] = _fmt_card(self.me.hero_power)
            if self.me.weapon is not None:
                me_view["weapon"] = _fmt_card(self.me.weapon)

        opp_view: dict[str, Any] = {}
        if self.opponent is not None:
            opp_view = {
                "class": self.opponent.hero_class,
                "hp": self.opponent.hero.health,
                "armor": self.opponent.hero.armor,
                "atk": self.opponent.hero.atk,
                "mana": f"{self.opponent.mana}/{self.opponent.max_mana}",
                "hand_count": self.opponent.hand_count,
                "deck_count": self.opponent.deck_count,
                "secret_count": self.opponent.secret_count,
                "board": [_fmt_card(b) for b in self.opponent.board],
            }
            if self.opponent.weapon is not None:
                opp_view["weapon"] = _fmt_card(self.opponent.weapon)

        menu = [
            {"id": idx, "summary": act.summary(), "action": act.to_dict()}
            for idx, act in enumerate(self.legal_actions or ())
        ]
        out: dict[str, Any] = {
            "match_id": self.match_id,
            "log_revision": self.log_revision,
            "phase": self.phase,
            "turn": self.turn,
            "is_my_turn": self.is_my_turn,
            "rope_remaining_sec": self.rope_remaining_sec,
            "rope_burning": self.rope_burning,
            "me": me_view,
            "opponent": opp_view,
            "legal_actions_menu": menu,
        }
        if self.choice_options:
            out["choice_kind"] = self.choice_kind
            out["choice_options"] = [c.to_dict() for c in self.choice_options]
        if self.events:
            out["recent_events"] = [e.to_dict() for e in self.events[-12:]]
        return out


@dataclass(frozen=True)
class CandidateScore:
    """Optional scored candidate shown in overlay/logs/distillation."""

    label: str
    action: Optional[GameAction] = None
    score: Optional[float] = None
    winrate: Optional[float] = None
    visits: Optional[int] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "action": self.action.to_dict() if self.action else None,
            "score": self.score,
            "winrate": self.winrate,
            "visits": self.visits,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CandidateScore":
        act_raw = data.get("action")
        return cls(
            label=str(data.get("label", "")),
            action=GameAction.from_dict(act_raw) if isinstance(act_raw, dict) else None,
            score=_opt_float(data.get("score")),
            winrate=_opt_float(data.get("winrate")),
            visits=_opt_int(data.get("visits")),
        )


@dataclass(frozen=True)
class DecisionTrace:
    """Structured strategy decision output (`action` is the only required field)."""

    action: GameAction
    winrate: Optional[float] = None
    confidence: Optional[float] = None
    reason: str = ""
    plan_preview: tuple[str, ...] = ()
    candidates: tuple[CandidateScore, ...] = ()
    latency_ms: Optional[float] = None
    provider_id: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action.to_dict(),
            "winrate": self.winrate,
            "confidence": self.confidence,
            "reason": self.reason,
            "plan_preview": list(self.plan_preview),
            "candidates": [c.to_dict() for c in self.candidates],
            "latency_ms": self.latency_ms,
            "provider_id": self.provider_id,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "DecisionTrace":
        return cls(
            action=GameAction.from_dict(data["action"]),
            winrate=_opt_float(data.get("winrate")),
            confidence=_opt_float(data.get("confidence")),
            reason=str(data.get("reason", "")),
            plan_preview=tuple(str(x) for x in data.get("plan_preview", ())),
            candidates=tuple(
                CandidateScore.from_dict(c) for c in data.get("candidates", ())
            ),
            latency_ms=_opt_float(data.get("latency_ms")),
            provider_id=str(data.get("provider_id", "")),
            metadata=dict(data.get("metadata") or {}),
        )


@dataclass(frozen=True)
class TurnPlan:
    """Multi-step turn plan submitted by MCP/LLM agents for low-latency local execution."""

    actions: tuple[GameAction, ...]
    reason: str = ""
    then: TurnPlanContinuation = "WAIT"
    winrate: Optional[float] = None
    provider_id: str = "mcp:agent"

    def to_dict(self) -> dict[str, Any]:
        return {
            "actions": [a.to_dict() for a in self.actions],
            "reason": self.reason,
            "then": self.then,
            "winrate": self.winrate,
            "provider_id": self.provider_id,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TurnPlan":
        return cls(
            actions=tuple(GameAction.from_dict(a) for a in data.get("actions", ())),
            reason=str(data.get("reason", "")),
            then=data.get("then", "WAIT"),
            winrate=_opt_float(data.get("winrate")),
            provider_id=str(data.get("provider_id", "mcp:agent")),
        )
