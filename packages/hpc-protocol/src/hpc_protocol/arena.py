"""Canonical Arena drafting models for HearthPilot-Client Open SDK Protocol."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Optional

ArenaMode = Literal["normal", "underground"]
DraftPhase = Literal[
    "LOBBY",
    "HERO_PICK",
    "LEGENDARY_PACKAGE_PICK",
    "CARD_PICK",
    "REDRAFT_PICK",
    "REDRAFT_CUT",
    "READY_UP",
    "IN_MATCH",
    "REWARDS",
]


@dataclass(frozen=True)
class DraftCandidate:
    """One selectable hero, card, legendary package group, or deck-cut option."""

    slot: int
    card_id: str = ""
    name_zh: str = ""
    hero_class: str = ""
    card_type: str = ""
    cost: Optional[int] = None
    package_card_ids: tuple[str, ...] = ()
    package_names_zh: tuple[str, ...] = ()
    click_point: Optional[tuple[int, int]] = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "slot": int(self.slot),
            "card_id": self.card_id,
            "name_zh": self.name_zh,
            "hero_class": self.hero_class,
            "card_type": self.card_type,
            "cost": self.cost,
            "package_card_ids": list(self.package_card_ids),
            "package_names_zh": list(self.package_names_zh),
        }
        if self.click_point is not None:
            out["click_point"] = [int(self.click_point[0]), int(self.click_point[1])]
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "DraftCandidate":
        pt = data.get("click_point")
        click_pt = (int(pt[0]), int(pt[1])) if isinstance(pt, (list, tuple)) and len(pt) == 2 else None
        raw_cost = data.get("cost")
        return cls(
            slot=int(data.get("slot", 0)),
            card_id=str(data.get("card_id", "")),
            name_zh=str(data.get("name_zh", "")),
            hero_class=str(data.get("hero_class", "")),
            card_type=str(data.get("card_type", "")),
            cost=int(raw_cost) if raw_cost is not None and raw_cost != "" else None,
            package_card_ids=tuple(str(x) for x in (data.get("package_card_ids") or ())),
            package_names_zh=tuple(str(x) for x in (data.get("package_names_zh") or ())),
            click_point=click_pt,
        )


@dataclass(frozen=True)
class DraftCandidateEval:
    """Scored evaluation for one candidate option in an Arena draft step."""

    slot: int
    card_id: str
    name_zh: str
    total_score: float
    base_score: float
    curve_delta: float = 0.0
    synergy_delta: float = 0.0
    drawn_win_rate: Optional[float] = None
    deck_win_rate: Optional[float] = None
    num_games: int = 0
    from_public_stats: bool = True
    package_card_ids: tuple[str, ...] = ()
    package_names_zh: tuple[str, ...] = ()
    fit_notes: tuple[str, ...] = ()
    class_rank: Optional[int] = None
    reason: str = ""
    package_mean_score: Optional[float] = None
    win_rate_metric: str = "drawn"  # "drawn" | "deck" | "class" | "none"
    data_source_note: str = ""
    source_scores: tuple[dict[str, Any], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "slot": int(self.slot),
            "card_id": self.card_id,
            "name_zh": self.name_zh,
            "total_score": round(float(self.total_score), 2),
            "base_score": round(float(self.base_score), 2),
            "curve_delta": round(float(self.curve_delta), 2),
            "synergy_delta": round(float(self.synergy_delta), 2),
            "drawn_win_rate": round(float(self.drawn_win_rate), 2) if self.drawn_win_rate is not None else None,
            "deck_win_rate": round(float(self.deck_win_rate), 2) if self.deck_win_rate is not None else None,
            "num_games": int(self.num_games),
            "from_public_stats": bool(self.from_public_stats),
            "package_card_ids": list(self.package_card_ids),
            "package_names_zh": list(self.package_names_zh),
            "fit_notes": list(self.fit_notes),
            "class_rank": int(self.class_rank) if self.class_rank is not None else None,
            "reason": self.reason,
            "package_mean_score": round(float(self.package_mean_score), 2) if self.package_mean_score is not None else None,
            "win_rate_metric": self.win_rate_metric,
            "data_source_note": self.data_source_note,
            "source_scores": [dict(item) for item in self.source_scores],
        }


@dataclass(frozen=True)
class DraftObservation:
    """Pixel-free Arena draft state passed to `ArenaDraftProvider.decide_draft`."""

    phase: DraftPhase
    arena_mode: ArenaMode = "underground"
    hero_class: str = ""
    pick_index: int = 1
    total_picks: int = 30
    drafted_card_ids: tuple[str, ...] = ()
    candidates: tuple[DraftCandidate, ...] = ()
    wins: int = 0
    losses: int = 0
    redraft_cuts_remaining: Optional[int] = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "phase": self.phase,
            "arena_mode": self.arena_mode,
            "hero_class": self.hero_class,
            "pick_index": int(self.pick_index),
            "total_picks": int(self.total_picks),
            "drafted_card_ids": list(self.drafted_card_ids),
            "candidates": [c.to_dict() for c in self.candidates],
            "wins": int(self.wins),
            "losses": int(self.losses),
            "redraft_cuts_remaining": int(self.redraft_cuts_remaining) if self.redraft_cuts_remaining is not None else 0,
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class DraftDecision:
    """Structured Arena draft recommendation / action output."""

    phase: DraftPhase
    chosen_slot: int
    chosen_card_id: str = ""
    chosen_name_zh: str = ""
    score: float = 50.0
    reason: str = ""
    evaluations: tuple[DraftCandidateEval, ...] = ()
    cut_card_ids: tuple[str, ...] = ()
    provider_id: str = "hsreplay_public"

    def to_dict(self) -> dict[str, Any]:
        return {
            "phase": self.phase,
            "chosen_slot": int(self.chosen_slot),
            "chosen_card_id": self.chosen_card_id,
            "chosen_name_zh": self.chosen_name_zh,
            "score": round(float(self.score), 2),
            "reason": self.reason,
            "evaluations": [e.to_dict() for e in self.evaluations],
            "cut_card_ids": list(self.cut_card_ids),
            "provider_id": self.provider_id,
        }
