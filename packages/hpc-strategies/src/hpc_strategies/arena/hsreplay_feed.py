"""Public Arena card & class statistics feed (HSReplay free public endpoint with 24h disk cache)."""

from __future__ import annotations

import gzip
import json
import math
import os
import shutil
import subprocess
import threading
import time
import unicodedata
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from ..paths import resolve_project_root, resolve_runtime_root

DEFAULT_HSREPLAY_ARENA_URL = "https://hsreplay.net/api/v1/arena/card_stats/free/"
DEFAULT_HSREPLAY_PACKAGES_URL = "https://hsreplay.net/api/v1/arena/card_packages/free/?format=json"
DEFAULT_CACHE_TTL_SECONDS = 24 * 3600.0
MAX_PAYLOAD_BYTES = 16 * 1024 * 1024
MAX_VALID_EPOCH = 4_102_444_800.0  # 2100-01-01T00:00:00Z

# Shared empirical-Bayes and normalization policy (single source of truth for feed + scorer).
MIN_STAT_GAMES = 10
SHRINK_GAMES_ALL = 60.0
SHRINK_GAMES_CLASS = 90.0
LOGISTIC_SLOPE = 1.702  # 100/(1+e^-1.702z) approximates normal CDF (+1 robust SD ~= 84.6)

ARENA_CLASSES: tuple[str, ...] = (
    "DEATHKNIGHT",
    "DRUID",
    "HUNTER",
    "MAGE",
    "PALADIN",
    "PRIEST",
    "ROGUE",
    "SHAMAN",
    "WARLOCK",
    "WARRIOR",
    "DEMONHUNTER",
)

CLASS_ZH_LABELS: dict[str, str] = {
    "DEATHKNIGHT": "死亡骑士",
    "DRUID": "德鲁伊",
    "HUNTER": "猎人",
    "MAGE": "法师",
    "PALADIN": "圣骑士",
    "PRIEST": "牧师",
    "ROGUE": "潜行者",
    "SHAMAN": "萨满祭司",
    "WARLOCK": "术士",
    "WARRIOR": "战士",
    "DEMONHUNTER": "恶魔猎手",
    "NEUTRAL": "中立",
}


def logistic_score(z: float) -> float:
    """Map a robust z-score onto (0, 100) via the normal-CDF-matched logistic curve."""
    clamped_z = max(-8.0, min(8.0, float(z)))
    return 100.0 / (1.0 + math.exp(-LOGISTIC_SLOPE * clamped_z))


def shrink_winrate(rate: float, games: int, target: float, k: float = SHRINK_GAMES_ALL) -> float:
    """Empirical-Bayes shrinkage toward `target` with `k` pseudo-games."""
    n = max(0, int(games))
    if n == 0 and k <= 0.0:
        return float(target)
    return (n * float(rate) + float(k) * float(target)) / (n + float(k))


def leave_one_out_target(
    total_rate: float,
    total_games: int,
    subset_rate: float,
    subset_games: int,
    fallback: float,
    min_games: int = MIN_STAT_GAMES,
) -> float:
    """Return the ALL-bucket win rate with the current class's own games subtracted out."""
    remaining_games = int(total_games) - int(subset_games)
    if remaining_games < min_games:
        return float(fallback)
    remaining = (total_games * float(total_rate) - subset_games * float(subset_rate)) / float(remaining_games)
    if 0.0 <= remaining <= 100.0:
        return remaining
    return float(fallback)


def _norm_card_name(text: Any) -> str:
    if not text:
        return ""
    s = unicodedata.normalize("NFKC", str(text)).lower()
    return "".join(ch for ch in s if ch.isalnum())


def _norm_race(raw_race: Any) -> str:
    ru = str(raw_race or "").strip().upper()
    if ru == "MECH":
        return "MECHANICAL"
    if ru == "PET":
        return "BEAST"
    return ru


def is_paladin_aura_card(card: dict[str, Any]) -> bool:
    """True only for actual Paladin Aura spells (NOT the 600+ passive minion `AURA` tags)."""
    mechs = {str(m).upper() for m in (card.get("mechanics") or ())}
    if "PALADIN_AURA" in mechs:
        return True
    if str(card.get("type") or "").upper() != "SPELL":
        return False
    name = str(card.get("name") or "")
    text = str(card.get("text") or "")
    return ("光环" in name or "aura" in name.lower()) and ("持续" in text or "lasts" in text.lower())


_DEFAULT_CARDS_CACHE: Optional[dict[str, dict[str, Any]]] = None
_DEFAULT_CARDS_LOCK = threading.Lock()


def _load_default_cards_by_id() -> dict[str, dict[str, Any]]:
    global _DEFAULT_CARDS_CACHE
    if _DEFAULT_CARDS_CACHE is not None:
        return _DEFAULT_CARDS_CACHE
    with _DEFAULT_CARDS_LOCK:
        if _DEFAULT_CARDS_CACHE is not None:
            return _DEFAULT_CARDS_CACHE
        env_cards = os.environ.get("HPC_CARDS_JSON", "").strip()
        proj_root = resolve_project_root()
        candidates: list[Path] = []
        if env_cards:
            candidates.append(Path(env_cards).expanduser())
        candidates.append(resolve_runtime_root() / "cards.json")
        candidates.append(proj_root / "cards.json")
        pkg_dir = proj_root / "packages"
        if pkg_dir.is_dir():
            candidates.extend(sorted(pkg_dir.glob("*/src/*/assets/cards.json")))
        loaded: dict[str, dict[str, Any]] = {}
        for path in candidates:
            try:
                if path.is_file():
                    raw = json.loads(path.read_text(encoding="utf-8"))
                    if isinstance(raw, list):
                        loaded = {
                            str(item["id"]): item
                            for item in raw
                            if isinstance(item, dict) and item.get("id")
                        }
                        break
            except Exception:
                continue
        _DEFAULT_CARDS_CACHE = loaded
        return loaded


def _build_reprint_canonical_map(
    cards_by_id: dict[str, dict[str, Any]],
) -> tuple[dict[str, str], dict[str, tuple[str, ...]]]:
    """Map every equivalent collectible printing `card_id` to a deterministic canonical ID and group.

    Includes exact mana cost in the identity tuple so reworked cards sharing a name/class/type
    (e.g. 6-mana `CORE_ICC_910` vs 5-mana `ICC_910`) stay isolated rather than pooling different cards.
    """
    if not cards_by_id:
        return {}, {}
    by_identity: dict[tuple[str, str, str, int], list[str]] = {}
    for cid, card in cards_by_id.items():
        if not card.get("collectible"):
            continue
        if cid.startswith(("HERO_", "VAN_")) or str(card.get("set") or "").upper() == "VANILLA":
            continue
        raw_classes = card.get("classes")
        if isinstance(raw_classes, list) and raw_classes:
            cls_sig = "/".join(sorted(str(x).upper() for x in raw_classes if x))
        else:
            cls_sig = str(card.get("cardClass") or "NEUTRAL").upper()
        raw_cost = card.get("cost")
        try:
            cost_sig = int(raw_cost) if raw_cost is not None else -1
        except (TypeError, ValueError):
            cost_sig = -1
        key = (
            _norm_card_name(card.get("name")),
            cls_sig,
            str(card.get("type") or "").upper(),
            cost_sig,
        )
        if key[0]:
            by_identity.setdefault(key, []).append(cid)
    canon_map: dict[str, str] = {}
    groups: dict[str, tuple[str, ...]] = {}
    for group in by_identity.values():
        if len(group) < 2:
            continue
        group_sorted = tuple(sorted(group))
        canon = group_sorted[0]
        for cid in group_sorted:
            canon_map[cid] = canon
            groups[cid] = group_sorted
    return canon_map, groups


@dataclass(frozen=True)
class CardArenaStat:
    """Validated public Arena performance metrics for a single `card_id` within a class bucket."""

    card_id: str
    win_rate: float
    drawn_win_rate: float
    played_win_rate: float
    popularity: float
    avg_copies_in_deck: float
    num_games: int
    draft_only: bool = True
    package_only: bool = False
    package_key_card_ids: tuple[str, ...] = ()
    raw_drawn_win_rate: Optional[float] = None
    drawn_win_rate_is_fallback: bool = False
    source_card_ids: tuple[str, ...] = ()
    primary_games: int = -1
    outside_bucket_win_rate: Optional[float] = None
    outside_bucket_games: int = 0
    pick_rate: Optional[float] = None
    high_win_pick_rate: Optional[float] = None
    high_win_offered: int = 0

    def effective_source_ids(self) -> tuple[str, ...]:
        return self.source_card_ids if self.source_card_ids else (self.card_id,)

    def effective_primary_games(self) -> int:
        return self.primary_games if self.primary_games >= 0 else max(0, int(self.num_games))

    def to_dict(self) -> dict[str, Any]:
        return {
            "card_id": self.card_id,
            "win_rate": self.win_rate,
            "drawn_win_rate": self.drawn_win_rate,
            "raw_drawn_win_rate": self.raw_drawn_win_rate,
            "drawn_win_rate_is_fallback": self.drawn_win_rate_is_fallback,
            "played_win_rate": self.played_win_rate,
            "popularity": self.popularity,
            "avg_copies_in_deck": self.avg_copies_in_deck,
            "num_games": self.num_games,
            "draft_only": self.draft_only,
            "package_only": self.package_only,
            "package_key_card_ids": list(self.package_key_card_ids),
            "source_card_ids": list(self.effective_source_ids()),
            "outside_bucket_win_rate": self.outside_bucket_win_rate,
            "outside_bucket_games": self.outside_bucket_games,
            "pick_rate": self.pick_rate,
            "high_win_pick_rate": self.high_win_pick_rate,
            "high_win_offered": self.high_win_offered,
        }


def _dedup_same_id_stat(existing: CardArenaStat, candidate: CardArenaStat) -> CardArenaStat:
    """Idempotently resolve duplicate rows for the exact same `card_id` inside one bucket."""
    ex_key = (
        max(0, int(existing.num_games)),
        0 if existing.drawn_win_rate_is_fallback else 1,
        len(existing.package_key_card_ids),
    )
    ca_key = (
        max(0, int(candidate.num_games)),
        0 if candidate.drawn_win_rate_is_fallback else 1,
        len(candidate.package_key_card_ids),
    )
    winner = candidate if ca_key > ex_key else existing
    pkg_keys = tuple(dict.fromkeys((*existing.package_key_card_ids, *candidate.package_key_card_ids)))
    if pkg_keys == winner.package_key_card_ids:
        return winner
    return CardArenaStat(
        card_id=winner.card_id,
        win_rate=winner.win_rate,
        drawn_win_rate=winner.drawn_win_rate,
        played_win_rate=winner.played_win_rate,
        popularity=winner.popularity,
        avg_copies_in_deck=winner.avg_copies_in_deck,
        num_games=winner.num_games,
        draft_only=winner.draft_only,
        package_only=winner.package_only,
        package_key_card_ids=pkg_keys,
        raw_drawn_win_rate=winner.raw_drawn_win_rate,
        drawn_win_rate_is_fallback=winner.drawn_win_rate_is_fallback,
        source_card_ids=winner.effective_source_ids(),
        primary_games=winner.effective_primary_games(),
        outside_bucket_win_rate=winner.outside_bucket_win_rate,
        outside_bucket_games=winner.outside_bucket_games,
        pick_rate=winner.pick_rate,
        high_win_pick_rate=winner.high_win_pick_rate,
        high_win_offered=winner.high_win_offered,
    )


def merge_card_stats(a: CardArenaStat, b: CardArenaStat, *, sum_popularity: bool = True) -> CardArenaStat:
    """Combine two distinct printings of the same canonical card by summing counts.

    Primary representative `card_id` is chosen deterministically by largest single-printing
    `primary_games` (ties broken lexicographically), making 3+ printing merges order-independent.
    """
    n_a = max(0, int(a.num_games))
    n_b = max(0, int(b.num_games))
    total_n = n_a + n_b
    pg_a = a.effective_primary_games()
    pg_b = b.effective_primary_games()
    if (pg_a > pg_b) or (pg_a == pg_b and a.card_id <= b.card_id):
        primary = a
        primary_games = pg_a
    else:
        primary = b
        primary_games = pg_b

    if total_n > 0:
        wr = (a.win_rate * n_a + b.win_rate * n_b) / float(total_n)
        pwr = (a.played_win_rate * n_a + b.played_win_rate * n_b) / float(total_n)
        copies = (a.avg_copies_in_deck * n_a + b.avg_copies_in_deck * n_b) / float(total_n)
    else:
        wr = primary.win_rate
        pwr = primary.played_win_rate
        copies = primary.avg_copies_in_deck

    # Preserve authentic drawn_win_rate provenance instead of diluting with fallback inclusion WR
    a_real = (not a.drawn_win_rate_is_fallback) and n_a > 0
    b_real = (not b.drawn_win_rate_is_fallback) and n_b > 0
    if a_real and b_real:
        dwr = (a.drawn_win_rate * n_a + b.drawn_win_rate * n_b) / float(n_a + n_b)
        raw_dwr: Optional[float] = dwr
        dwr_fb = False
    elif a_real:
        dwr = a.drawn_win_rate
        raw_dwr = a.raw_drawn_win_rate if a.raw_drawn_win_rate is not None else a.drawn_win_rate
        dwr_fb = False
    elif b_real:
        dwr = b.drawn_win_rate
        raw_dwr = b.raw_drawn_win_rate if b.raw_drawn_win_rate is not None else b.drawn_win_rate
        dwr_fb = False
    else:
        dwr = (a.drawn_win_rate * n_a + b.drawn_win_rate * n_b) / float(total_n) if total_n > 0 else primary.drawn_win_rate
        raw_dwr = None
        dwr_fb = a.drawn_win_rate_is_fallback and b.drawn_win_rate_is_fallback

    pop = (
        (a.popularity + b.popularity)
        if sum_popularity
        else ((a.popularity * n_a + b.popularity * n_b) / float(total_n) if total_n > 0 else primary.popularity)
    )
    pkg_keys = tuple(dict.fromkeys((*a.package_key_card_ids, *b.package_key_card_ids)))
    src_ids = tuple(dict.fromkeys((*a.effective_source_ids(), *b.effective_source_ids())))

    ob_n_a = max(0, int(a.outside_bucket_games)) if a.outside_bucket_win_rate is not None else 0
    ob_n_b = max(0, int(b.outside_bucket_games)) if b.outside_bucket_win_rate is not None else 0
    ob_total = ob_n_a + ob_n_b
    if ob_total > 0:
        ob_wr: Optional[float] = (
            (float(a.outside_bucket_win_rate or 0.0) * ob_n_a + float(b.outside_bucket_win_rate or 0.0) * ob_n_b)
            / float(ob_total)
        )
    else:
        ob_wr = primary.outside_bucket_win_rate

    hw_n_a = max(0, int(a.high_win_offered)) if a.high_win_pick_rate is not None else 0
    hw_n_b = max(0, int(b.high_win_offered)) if b.high_win_pick_rate is not None else 0
    hw_total = hw_n_a + hw_n_b
    if hw_total > 0:
        hw_pr: Optional[float] = (
            (float(a.high_win_pick_rate or 0.0) * hw_n_a + float(b.high_win_pick_rate or 0.0) * hw_n_b)
            / float(hw_total)
        )
    else:
        hw_pr = primary.high_win_pick_rate

    pr_vals = [(float(x.pick_rate), max(1, int(x.num_games))) for x in (a, b) if x.pick_rate is not None]
    if pr_vals:
        pr_w = sum(w for _, w in pr_vals)
        merged_pr: Optional[float] = sum(v * w for v, w in pr_vals) / float(pr_w)
    else:
        merged_pr = None

    return CardArenaStat(
        card_id=primary.card_id,
        win_rate=wr,
        drawn_win_rate=dwr,
        played_win_rate=pwr,
        popularity=pop,
        avg_copies_in_deck=copies,
        num_games=total_n,
        draft_only=a.draft_only or b.draft_only,
        package_only=a.package_only and b.package_only,
        package_key_card_ids=pkg_keys,
        raw_drawn_win_rate=raw_dwr,
        drawn_win_rate_is_fallback=dwr_fb,
        source_card_ids=src_ids,
        primary_games=primary_games,
        outside_bucket_win_rate=ob_wr,
        outside_bucket_games=ob_total,
        pick_rate=merged_pr,
        high_win_pick_rate=hw_pr,
        high_win_offered=hw_total,
    )


@dataclass(frozen=True)
class ClassArenaTier:
    """Derived Arena class strength from per-class games-weighted public stats."""

    hero_class: str
    name_zh: str
    win_rate: float
    raw_weighted_win_rate: float
    score_100: float
    rank: int
    sample_games: int
    card_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "hero_class": self.hero_class,
            "name_zh": self.name_zh,
            "win_rate": round(self.win_rate, 2),
            "raw_weighted_win_rate": round(self.raw_weighted_win_rate, 2),
            "score_100": round(self.score_100, 1),
            "rank": int(self.rank),
            "sample_games": int(self.sample_games),
            "card_count": int(self.card_count),
        }


def _parse_selected_params_meta(selected_params: tuple[str, ...]) -> tuple[Optional[str], str, str]:
    """Decode HSReplay `selected_params` into `(arena_mode, window_label, human_summary)`."""
    joined = " ".join(selected_params).upper()
    data_mode: Optional[str] = None
    mode_zh = ""
    if "UNDERGROUND" in joined:
        data_mode = "underground"
        mode_zh = "地下竞技场"
    elif "BGT_ARENA" in joined or "NORMAL_ARENA" in joined:
        data_mode = "normal"
        mode_zh = "普通竞技场"

    window_zh = ""
    for token, zh in (
        ("LAST_4_DAYS", "近 4 日"),
        ("LAST_7_DAYS", "近 7 日"),
        ("LAST_14_DAYS", "近 14 日"),
        ("LAST_30_DAYS", "近 30 日"),
        ("CURRENT_PATCH", "当前补丁"),
    ):
        if token in joined:
            window_zh = zh
            break
    parts = [p for p in (mode_zh, window_zh) if p]
    return data_mode, window_zh, " · ".join(parts)


@dataclass(frozen=True)
class ArenaStatsSnapshot:
    """Parsed immutable snapshot of public Arena card statistics and legendary groups."""

    all_cards: dict[str, CardArenaStat]
    per_class: dict[str, dict[str, CardArenaStat]]
    pool_card_ids: frozenset[str]
    legendary_packages: dict[str, tuple[str, ...]]
    class_tiers: dict[str, ClassArenaTier]
    pool_median_drawn_wr: float
    pool_sigma_drawn_wr: float
    meta_period_id: Optional[int]
    selected_params: tuple[str, ...]
    fetched_at: float
    source: str  # "network" | "cache" | "injected"
    pool_mean_drawn_wr: float = 50.0
    class_tribe_shares: dict[str, dict[str, float]] = field(default_factory=dict)
    class_category_shares: dict[str, dict[str, float]] = field(default_factory=dict)
    reprint_groups: dict[str, tuple[str, ...]] = field(default_factory=dict)
    data_arena_mode: Optional[str] = None
    data_window_label: str = ""
    data_source_label: str = ""
    has_usable_stats: bool = True
    package_win_rates: dict[str, dict[str, float]] = field(default_factory=dict)

    def lookup_package_ids(self, key_card_id: str) -> tuple[str, ...]:
        """Resolve legendary companion cards by exact ID first, then legal reprint aliases."""
        cid = str(key_card_id or "").strip()
        if not cid:
            return ()
        direct = self.legendary_packages.get(cid)
        if direct:
            return tuple(direct)
        for alt in self.reprint_groups.get(cid, ()):
            found = self.legendary_packages.get(alt)
            if found:
                return tuple(found)
        return ()

    def lookup_package_win_rate(self, key_card_id: str, hero_class: str = "") -> Optional[float]:
        """Resolve measured whole-package (1+3) win rate for `key_card_id` in `hero_class` (falling back to ALL)."""
        cid = str(key_card_id or "").strip()
        if not cid or not self.package_win_rates:
            return None
        cls_key = str(hero_class or "").strip().upper()
        cands = [cid, *(alt for alt in self.reprint_groups.get(cid, ()) if alt != cid)]
        for bucket_key in ([cls_key, "ALL"] if cls_key and cls_key != "ALL" else ["ALL"]):
            bucket = self.package_win_rates.get(bucket_key)
            if not bucket:
                continue
            for key in cands:
                val = bucket.get(key)
                if val is not None:
                    return float(val)
        return None


def _valid_rate(val: Any) -> Optional[float]:
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num) or num <= 0.0 or num >= 100.0:
        return None
    return num


def _finite_nonneg(val: Any, default: float) -> float:
    try:
        num = float(val)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(num) or num < 0.0:
        return default
    return num


def _median_and_mad_sigma(values: list[float], *, min_sigma: float = 1.5) -> tuple[float, float]:
    if not values:
        return 50.0, 3.0
    ordered = sorted(values)
    n = len(ordered)
    mid = n // 2
    median = ordered[mid] if n % 2 == 1 else 0.5 * (ordered[mid - 1] + ordered[mid])
    abs_devs = sorted(abs(v - median) for v in ordered)
    mad = abs_devs[mid] if n % 2 == 1 else 0.5 * (abs_devs[mid - 1] + abs_devs[mid])
    sigma = max(min_sigma, mad * 1.4826)
    return median, sigma


def _parse_stat_row(raw: Any) -> Optional[CardArenaStat]:
    if not isinstance(raw, dict):
        return None
    cid = str(raw.get("card_id") or "").strip()
    if not cid or len(cid) > 64:
        return None
    wr = _valid_rate(raw.get("win_rate"))
    drawn = _valid_rate(raw.get("drawn_win_rate"))
    played = _valid_rate(raw.get("played_win_rate"))
    if wr is None and drawn is None:
        return None
    eff_wr = wr if wr is not None else float(drawn)  # type: ignore[arg-type]
    drawn_is_fallback = drawn is None
    eff_drawn = drawn if drawn is not None else eff_wr
    eff_played = played if played is not None else eff_wr
    try:
        games = int(raw.get("num_games") or 0)
    except (TypeError, ValueError):
        return None
    if games < 0:
        return None
    pop = _finite_nonneg(raw.get("popularity"), 0.0)
    copies = _finite_nonneg(raw.get("avg_copies_in_deck"), 1.0)
    pkg_keys_raw = raw.get("package_key_card_ids")
    pkg_keys: tuple[str, ...] = ()
    if isinstance(pkg_keys_raw, list):
        pkg_keys = tuple(str(x).strip() for x in pkg_keys_raw if str(x).strip())
    return CardArenaStat(
        card_id=cid,
        win_rate=eff_wr,
        drawn_win_rate=eff_drawn,
        played_win_rate=eff_played,
        popularity=pop,
        avg_copies_in_deck=copies,
        num_games=games,
        draft_only=bool(raw.get("draft_only", True)),
        package_only=bool(raw.get("package_only", False)),
        package_key_card_ids=pkg_keys,
        raw_drawn_win_rate=drawn,
        drawn_win_rate_is_fallback=drawn_is_fallback,
        source_card_ids=(cid,),
        primary_games=games,
    )


def _merge_bucket_reprints(
    raw_bucket: dict[str, CardArenaStat],
    canon_map: dict[str, str],
) -> tuple[dict[str, CardArenaStat], dict[str, CardArenaStat]]:
    """Merge multi-printing reprints by summing counts; return `(alias_indexed, unique_canonical)`."""
    by_canon: dict[str, CardArenaStat] = {}
    members_by_canon: dict[str, list[str]] = {}
    for cid, st in raw_bucket.items():
        canon = canon_map.get(cid, cid)
        members_by_canon.setdefault(canon, []).append(cid)
        if canon in by_canon:
            by_canon[canon] = merge_card_stats(by_canon[canon], st)
        else:
            by_canon[canon] = st

    alias_indexed: dict[str, CardArenaStat] = {}
    for canon, merged_st in by_canon.items():
        for cid in members_by_canon[canon]:
            alias_indexed[cid] = merged_st
    return alias_indexed, by_canon


def _compute_class_availability_shares(
    raw_per_class: dict[str, dict[str, CardArenaStat]],
    cards_by_id: dict[str, dict[str, Any]],
) -> tuple[dict[str, dict[str, float]], dict[str, dict[str, float]]]:
    """Measure per-class popularity-weighted deck shares (%) for tribes (excl. ALL amalgams) and categories."""
    if not cards_by_id:
        return {}, {}
    tribe_shares: dict[str, dict[str, float]] = {}
    cat_shares: dict[str, dict[str, float]] = {}

    for cls, bucket in raw_per_class.items():
        total_pop = 0.0
        by_race: dict[str, float] = {}
        by_cat: dict[str, float] = {}
        for cid, st in bucket.items():
            # Exclude package-only cards: they cannot be offered during regular picks 2..30.
            if st.package_only:
                continue
            pop = float(st.popularity)
            if pop <= 0.0 or not math.isfinite(pop):
                continue
            card = cards_by_id.get(cid)
            if not card:
                continue
            total_pop += pop
            raw_races = card.get("races") or ([card["race"]] if card.get("race") else [])
            seen_races: set[str] = set()
            for r in raw_races:
                nr = _norm_race(r)
                if not nr or nr == "ALL" or nr in seen_races:
                    continue
                seen_races.add(nr)
                by_race[nr] = by_race.get(nr, 0.0) + pop

            mechs = {str(m).upper() for m in (card.get("mechanics") or ())}
            if "SECRET" in mechs:
                by_cat["SECRET"] = by_cat.get("SECRET", 0.0) + pop
            if is_paladin_aura_card(card):
                by_cat["PALADIN_AURA"] = by_cat.get("PALADIN_AURA", 0.0) + pop

        if total_pop > 0.0:
            if by_race:
                tribe_shares[cls] = {r: round(100.0 * v / total_pop, 3) for r, v in by_race.items()}
            if by_cat:
                cat_shares[cls] = {k: round(100.0 * v / total_pop, 3) for k, v in by_cat.items()}

    return tribe_shares, cat_shares


def parse_hsreplay_arena_payload(
    payload: dict[str, Any],
    *,
    fetched_at: Optional[float] = None,
    source: str = "network",
    cards_by_id: Optional[dict[str, dict[str, Any]]] = None,
    packages_payload: Optional[dict[str, Any]] = None,
) -> ArenaStatsSnapshot:
    """Validate and index an HSReplay `api/v1/arena/card_stats/free/` JSON payload."""
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), dict):
        raise ValueError("HSReplay Arena payload missing 'data' object")

    raw_data: dict[str, Any] = payload["data"]
    raw_all_cards: dict[str, CardArenaStat] = {}
    raw_per_class: dict[str, dict[str, CardArenaStat]] = {}
    pool_ids: set[str] = set()

    for bucket_name, rows in raw_data.items():
        bkey = str(bucket_name or "").strip().upper()
        if bkey != "ALL" and bkey not in ARENA_CLASSES:
            continue
        if not isinstance(rows, list):
            continue
        parsed_bucket: dict[str, CardArenaStat] = {}
        for row in rows:
            st = _parse_stat_row(row)
            if st is None:
                continue
            if st.card_id in parsed_bucket:
                # Duplicate row with the exact same card_id in one bucket -> idempotent dedup, never sum!
                parsed_bucket[st.card_id] = _dedup_same_id_stat(parsed_bucket[st.card_id], st)
            else:
                parsed_bucket[st.card_id] = st
            pool_ids.add(st.card_id)
        if bkey == "ALL":
            raw_all_cards = parsed_bucket
        elif bkey in ARENA_CLASSES:
            raw_per_class[bkey] = parsed_bucket

    if not raw_all_cards and raw_per_class:
        # Synthesize ALL from per-class buckets using games-weighted averages (never summing class % popularity)
        for bucket in raw_per_class.values():
            for cid, st in bucket.items():
                if cid in raw_all_cards:
                    raw_all_cards[cid] = merge_card_stats(raw_all_cards[cid], st, sum_popularity=False)
                else:
                    raw_all_cards[cid] = st

    eff_cards_db = cards_by_id if cards_by_id is not None else _load_default_cards_by_id()
    canon_map, reprint_groups = _build_reprint_canonical_map(eff_cards_db)

    all_cards, unique_all = _merge_bucket_reprints(raw_all_cards, canon_map)
    per_class: dict[str, dict[str, CardArenaStat]] = {}
    for cls, rbucket in raw_per_class.items():
        merged_cls, _ = _merge_bucket_reprints(rbucket, canon_map)
        per_class[cls] = merged_cls

    # Reconstruct Legendary Package Groups from `package_key_card_ids`:
    # - Normal packages have 3 companion slots (1+3), allowing 2+1 or 3x duplicates of non-elite companions.
    # - Fabled (`奇闻`) legendaries come with their exact 2 unique elite companion cards (1+2), never duplicated!
    pkg_members: dict[str, list[CardArenaStat]] = {}
    seen_pairs: set[tuple[str, str]] = set()
    for bucket in [raw_all_cards, *raw_per_class.values()]:
        for st in bucket.values():
            canon_member = canon_map.get(st.card_id, st.card_id)
            for pk in st.package_key_card_ids:
                pair = (pk, canon_member)
                if pair not in seen_pairs:
                    seen_pairs.add(pair)
                    pkg_members.setdefault(pk, []).append(all_cards.get(st.card_id, raw_all_cards.get(st.card_id, st)))

    legendary_packages: dict[str, tuple[str, ...]] = {}
    for pk, members in pkg_members.items():
        if not members:
            continue
        ordered = sorted(members, key=lambda m: (-m.avg_copies_in_deck, m.card_id))
        pk_card = eff_cards_db.get(pk) or {}
        pk_mechs = {str(m).upper() for m in (pk_card.get("mechanics") or ())}
        is_fabled_key = "FABLED" in pk_mechs or "奇闻" in str(pk_card.get("text") or "")
        if len(ordered) >= 3:
            legendary_packages[pk] = tuple(m.card_id for m in ordered[:3])
        elif len(ordered) == 2:
            both_unique_elite = all(
                bool((eff_cards_db.get(m.card_id) or {}).get("elite")) and m.avg_copies_in_deck < 1.25
                for m in ordered
            )
            if is_fabled_key or both_unique_elite:
                legendary_packages[pk] = (ordered[0].card_id, ordered[1].card_id)
            else:
                # Normal 2+1 legendary package: higher avg_copies companion has 2 copies
                legendary_packages[pk] = (ordered[0].card_id, ordered[0].card_id, ordered[1].card_id)
        elif len(ordered) == 1:
            if is_fabled_key or bool((eff_cards_db.get(ordered[0].card_id) or {}).get("elite")):
                legendary_packages[pk] = (ordered[0].card_id,)
            else:
                # Single non-elite companion repeated 3 times (e.g., 3x Fireball or 3x Eye of Chaos)
                legendary_packages[pk] = (ordered[0].card_id, ordered[0].card_id, ordered[0].card_id)

    # Authoritative HSReplay `api/v1/arena/card_packages/free/` overlay:
    # supplies exact 1+3 companion lists (incl. exact duplicate counts) and measured whole-package win rates.
    package_win_rates: dict[str, dict[str, float]] = {}
    if isinstance(packages_payload, dict) and isinstance(packages_payload.get("data"), dict):
        pkg_data = packages_payload["data"]
        # Process ALL first, then class buckets so class-specific definitions refine ALL if present
        ordered_pkg_buckets = ["ALL", *[c for c in ARENA_CLASSES if c in pkg_data]]
        for bkey in ordered_pkg_buckets:
            rows = pkg_data.get(bkey)
            if not isinstance(rows, list):
                continue
            cls_wr_map = package_win_rates.setdefault(bkey, {})
            for row in rows:
                if not isinstance(row, dict):
                    continue
                pk = str(row.get("package_key_card_id") or "").strip()
                if not pk:
                    continue
                raw_ids = row.get("package_card_ids")
                if isinstance(raw_ids, list) and raw_ids:
                    clean_ids = tuple(str(x).strip() for x in raw_ids if str(x).strip())
                    if clean_ids:
                        legendary_packages[pk] = clean_ids
                pwr = _valid_rate(row.get("win_rate"))
                if pwr is not None:
                    cls_wr_map[pk] = pwr

    # Derive games-weighted class winrates and remove the pooled winning-run bias
    # (weighted by total games across all classes, matching HdtArenaHelper RecentreClassWinRates).
    raw_class_scores: list[tuple[float, float, int, int, str]] = []
    pooled_wins = 0.0
    pooled_games = 0
    for cls in ARENA_CLASSES:
        c_rows = list((raw_per_class.get(cls) or {}).values())
        tot_games = sum(r.num_games for r in c_rows)
        if tot_games > 0:
            cls_wins = sum(r.win_rate * r.num_games for r in c_rows)
            weighted_wr = cls_wins / float(tot_games)
            pooled_wins += cls_wins
            pooled_games += tot_games
        else:
            cls_wins = 0.0
            weighted_wr = 50.0
        raw_class_scores.append((weighted_wr, cls_wins, tot_games, len(c_rows), cls))

    pooled_offset = ((pooled_wins / float(pooled_games)) - 50.0) if pooled_games > 0 else 0.0
    centered_valid = [
        raw_wr - pooled_offset
        for raw_wr, _w, tot_g, _c, _cls in raw_class_scores
        if tot_g > 0
    ]
    cls_median, cls_sigma = _median_and_mad_sigma(centered_valid, min_sigma=1.8)
    raw_class_scores.sort(
        key=lambda item: (item[2] > 0, (item[0] - pooled_offset) if item[2] > 0 else -1e9, item[2]),
        reverse=True,
    )

    class_tiers: dict[str, ClassArenaTier] = {}
    for rank_idx, (raw_wr, _cls_wins, tot_games, card_cnt, cls) in enumerate(raw_class_scores, start=1):
        centered_wr = (raw_wr - pooled_offset) if tot_games > 0 else 50.0
        if tot_games > 0 and len(centered_valid) >= 2:
            hero_score = max(5.0, min(95.0, logistic_score((centered_wr - cls_median) / cls_sigma)))
        else:
            hero_score = 50.0
        class_tiers[cls] = ClassArenaTier(
            hero_class=cls,
            name_zh=CLASS_ZH_LABELS.get(cls, cls),
            win_rate=centered_wr,
            raw_weighted_win_rate=raw_wr,
            score_100=hero_score,
            rank=rank_idx,
            sample_games=tot_games,
            card_count=card_cnt,
        )

    # Anchor pool median & robust sigma on shrunk unique canonical ALL rates (authentic drawn WR, non-package-only).
    authentic_measured = [
        st
        for st in unique_all.values()
        if st.num_games >= MIN_STAT_GAMES and not st.package_only and not st.drawn_win_rate_is_fallback
    ]
    measured_unique = authentic_measured or [
        st for st in unique_all.values() if st.num_games >= MIN_STAT_GAMES and not st.package_only
    ] or [
        st for st in unique_all.values() if st.num_games > 0 and not st.package_only
    ]
    has_usable_stats = any(st.num_games > 0 for st in unique_all.values()) or any(
        st.num_games > 0 for bucket in per_class.values() for st in bucket.values()
    )
    if len(measured_unique) >= 3:
        global_mean = sum(st.drawn_win_rate for st in measured_unique) / float(len(measured_unique))
        shrunk_pool_wrs = [
            shrink_winrate(st.drawn_win_rate, st.num_games, global_mean, SHRINK_GAMES_ALL)
            for st in measured_unique
        ]
        median_wr, sigma_wr = _median_and_mad_sigma(shrunk_pool_wrs, min_sigma=1.5)
    elif measured_unique:
        # Very tiny synthetic pool (1-2 cards): anchor mean gently toward neutral 50 so one 1-game 80% card doesn't skew scale
        global_mean = sum(
            shrink_winrate(st.drawn_win_rate, st.num_games, 50.0, SHRINK_GAMES_ALL) for st in measured_unique
        ) / float(len(measured_unique))
        shrunk_pool_wrs = [
            shrink_winrate(st.drawn_win_rate, st.num_games, 50.0, SHRINK_GAMES_ALL) for st in measured_unique
        ]
        median_wr, sigma_wr = _median_and_mad_sigma(shrunk_pool_wrs, min_sigma=1.5)
    else:
        global_mean, median_wr, sigma_wr = 50.0, 50.0, 3.0

    class_tribe_shares, class_category_shares = _compute_class_availability_shares(
        raw_per_class, eff_cards_db
    )

    meta = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
    period_raw = meta.get("meta_period_id")
    try:
        period_id = int(period_raw) if period_raw is not None else None
    except (TypeError, ValueError):
        period_id = None

    sel_params_raw = payload.get("selected_params")
    sel_params = (
        tuple(str(x) for x in sel_params_raw)
        if isinstance(sel_params_raw, list)
        else ()
    )
    data_mode, data_win_lbl, data_src_lbl = _parse_selected_params_meta(sel_params)
    now_ts = time.time()
    eff_fetched = float(fetched_at) if (fetched_at is not None and math.isfinite(float(fetched_at))) else now_ts

    return ArenaStatsSnapshot(
        all_cards=all_cards,
        per_class=per_class,
        pool_card_ids=frozenset(pool_ids),
        legendary_packages=legendary_packages,
        class_tiers=class_tiers,
        pool_median_drawn_wr=median_wr,
        pool_sigma_drawn_wr=sigma_wr,
        pool_mean_drawn_wr=global_mean,
        class_tribe_shares=class_tribe_shares,
        class_category_shares=class_category_shares,
        reprint_groups=reprint_groups,
        data_arena_mode=data_mode,
        data_window_label=data_win_lbl,
        data_source_label=data_src_lbl,
        has_usable_stats=has_usable_stats,
        meta_period_id=period_id,
        selected_params=sel_params,
        fetched_at=eff_fetched,
        source=source,
        package_win_rates=package_win_rates,
    )


def _download_gzip_json_bytes(url: str, timeout: float = 20.0) -> bytes:
    """Download `url` politely with gzip compression (`curl` primary for Cloudflare TLS, `urllib` fallback)."""
    curl_bin = shutil.which("curl")
    last_err: Optional[Exception] = None
    if curl_bin:
        try:
            proc = subprocess.run(
                [
                    curl_bin,
                    "-sS",
                    "-L",
                    "--compressed",
                    "--max-time",
                    str(max(5, int(timeout))),
                    "--max-filesize",
                    str(MAX_PAYLOAD_BYTES),
                    "-H",
                    "Accept: application/json",
                    url,
                ],
                capture_output=True,
                timeout=max(8.0, timeout + 4.0),
                check=False,
            )
            if proc.returncode == 0 and proc.stdout and proc.stdout.lstrip().startswith(b"{"):
                if len(proc.stdout) > MAX_PAYLOAD_BYTES:
                    raise ValueError("Arena stats payload exceeded safety byte cap")
                return proc.stdout
            if proc.stderr:
                last_err = RuntimeError(proc.stderr.decode("utf-8", errors="ignore").strip() or f"curl rc={proc.returncode}")
        except Exception as exc:
            last_err = exc

    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "HearthPilot-Client/1.4 (+https://github.com/xingbofeng/HearthPilot-Client)",
            "Accept": "application/json",
            "Accept-Encoding": "gzip",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(MAX_PAYLOAD_BYTES + 1)
            if len(raw) > MAX_PAYLOAD_BYTES:
                raise ValueError("Compressed Arena stats payload exceeded safety byte cap")
            encoding = str(resp.headers.get("Content-Encoding") or "").lower()
            if "gzip" in encoding or raw[:2] == b"\x1f\x8b":
                with gzip.GzipFile(fileobj=_BytesReader(raw)) as gz:
                    uncompressed = gz.read(MAX_PAYLOAD_BYTES + 1)
                if len(uncompressed) > MAX_PAYLOAD_BYTES:
                    raise ValueError("Decompressed Arena stats payload exceeded safety byte cap")
                return uncompressed
            return raw
    except Exception as exc:
        if last_err is not None:
            raise RuntimeError(f"下载竞技场公开统计失败: {exc} (curl: {last_err})") from exc
        raise


class _BytesReader:
    """Minimal BytesIO wrapper for `gzip.GzipFile`."""

    def __init__(self, data: bytes) -> None:
        import io

        self._buf = io.BytesIO(data)

    def read(self, size: int = -1) -> bytes:
        return self._buf.read(size)


class HsReplayArenaStatsFeed:
    """Thread-safe public Arena statistics manager with 24-hour disk cache and fail-soft offline mode."""

    def __init__(
        self,
        *,
        url: Optional[str] = None,
        packages_url: Optional[str] = None,
        cache_path: Optional[Path] = None,
        ttl_seconds: float = DEFAULT_CACHE_TTL_SECONDS,
        fetcher: Optional[Callable[[str], bytes]] = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.url = str(url or os.environ.get("HS_ARENA_STATS_URL") or DEFAULT_HSREPLAY_ARENA_URL).strip()
        explicit_pkg_url = packages_url or os.environ.get("HS_ARENA_PACKAGES_URL")
        self.packages_url = str(explicit_pkg_url or DEFAULT_HSREPLAY_PACKAGES_URL).strip()
        # Only auto-fetch the secondary packages endpoint when using the default live fetcher
        # or when caller explicitly passed `packages_url` (keeps custom single-URL test fetchers isolated).
        self._fetch_packages_enabled = bool(explicit_pkg_url) or (fetcher is None)
        default_cache = resolve_runtime_root() / "cache" / "hsreplay_arena_card_stats.json"
        self.cache_path = Path(cache_path).resolve() if cache_path is not None else default_cache
        self.ttl_seconds = max(60.0, float(ttl_seconds))
        self._fetcher = fetcher or _download_gzip_json_bytes
        self._clock = clock
        self._lock = threading.RLock()
        self._refresh_lock = threading.Lock()
        self._snapshot: Optional[ArenaStatsSnapshot] = None
        self._disk_cache_sig: Optional[tuple[int, int]] = None
        self._disk_cached_snap: Optional[ArenaStatsSnapshot] = None
        self._disk_cache_has_packages_meta: bool = True
        self.last_error: str = ""

    def _publish_snapshot(self, snap: ArenaStatsSnapshot, *, force_replace: bool = False) -> ArenaStatsSnapshot:
        """Atomically publish `snap` without allowing stale reads to roll back a newer snapshot."""
        with self._lock:
            if (
                not force_replace
                and self._snapshot is not None
                and self._snapshot.has_usable_stats
                and math.isfinite(self._snapshot.fetched_at)
                and snap.fetched_at < self._snapshot.fetched_at
            ):
                return self._snapshot
            self._snapshot = snap
            return snap

    def load_from_payload(
        self,
        payload: dict[str, Any],
        *,
        packages_payload: Optional[dict[str, Any]] = None,
        source: str = "injected",
    ) -> ArenaStatsSnapshot:
        snap = parse_hsreplay_arena_payload(
            payload,
            fetched_at=self._clock(),
            source=source,
            packages_payload=packages_payload,
        )
        if not snap.pool_card_ids or not snap.has_usable_stats:
            raise ValueError("Arena stats payload contained zero usable cards")
        with self._lock:
            self._snapshot = snap
            self.last_error = ""
        return snap

    def is_fresh(self, snapshot: ArenaStatsSnapshot) -> bool:
        now = float(self._clock())
        ts = float(snapshot.fetched_at)
        if not math.isfinite(ts) or ts <= 0.0 or ts > MAX_VALID_EPOCH or ts > now + 300.0:
            return False
        return (now - ts) < self.ttl_seconds

    def snapshot(self, *, allow_network: bool = True) -> Optional[ArenaStatsSnapshot]:
        with self._lock:
            if self._snapshot is not None and self._snapshot.has_usable_stats and self.is_fresh(self._snapshot):
                return self._snapshot

        cached_snap = self._try_read_disk_cache()
        needs_pkg_backfill = bool(
            allow_network
            and self._fetch_packages_enabled
            and not self._disk_cache_has_packages_meta
        )
        if cached_snap is not None and self.is_fresh(cached_snap) and not needs_pkg_backfill:
            return self._publish_snapshot(cached_snap)

        if not allow_network:
            if cached_snap is not None:
                return self._publish_snapshot(cached_snap)
            with self._lock:
                return self._snapshot

        try:
            # Non-forced refresh coalesces concurrent cold-start callers behind `_refresh_lock`.
            # Disk was already checked right above; avoid redundant disk reads while holding `_refresh_lock`.
            return self.refresh(force=needs_pkg_backfill, _check_disk=False)
        except Exception:
            if cached_snap is not None:
                return self._publish_snapshot(cached_snap)
            with self._lock:
                return self._snapshot

    def refresh(self, *, force: bool = False, _check_disk: bool = True) -> ArenaStatsSnapshot:
        with self._refresh_lock:
            if not force:
                with self._lock:
                    if self._snapshot is not None and self._snapshot.has_usable_stats and self.is_fresh(self._snapshot):
                        return self._snapshot
                if _check_disk:
                    disk = self._try_read_disk_cache()
                    if disk is not None and disk.has_usable_stats and self.is_fresh(disk):
                        return self._publish_snapshot(disk)
            try:
                raw_bytes = self._fetcher(self.url)
                decoded = json.loads(raw_bytes.decode("utf-8"))
                packages_decoded: Optional[dict[str, Any]] = None
                if self._fetch_packages_enabled and self.packages_url:
                    try:
                        pkg_bytes = self._fetcher(self.packages_url)
                        pkg_obj = json.loads(pkg_bytes.decode("utf-8"))
                        if isinstance(pkg_obj, dict) and isinstance(pkg_obj.get("data"), dict):
                            packages_decoded = pkg_obj
                    except Exception:
                        packages_decoded = None
                fetched_at = self._clock()
                snap = parse_hsreplay_arena_payload(
                    decoded,
                    fetched_at=fetched_at,
                    source="network",
                    packages_payload=packages_decoded,
                )
                if not snap.pool_card_ids or not snap.has_usable_stats:
                    raise ValueError("Arena stats payload contained zero usable cards")
                self._write_disk_cache(decoded, fetched_at, packages_payload=packages_decoded)
                with self._lock:
                    self._snapshot = snap
                    self.last_error = ""
                return snap
            except Exception as exc:
                with self._lock:
                    self.last_error = f"{type(exc).__name__}: {exc}"
                raise

    def _try_read_disk_cache(self) -> Optional[ArenaStatsSnapshot]:
        try:
            if not self.cache_path.is_file():
                return None
            st_info = self.cache_path.stat()
            if st_info.st_size > MAX_PAYLOAD_BYTES:
                return None
            sig = (int(st_info.st_mtime_ns), int(st_info.st_size))
            with self._lock:
                if self._disk_cache_sig == sig and self._disk_cached_snap is not None:
                    return self._disk_cached_snap

            wrapper = json.loads(self.cache_path.read_text(encoding="utf-8"))
            mtime_ts = float(st_info.st_mtime)
            now = float(self._clock())
            if isinstance(wrapper, dict) and isinstance(wrapper.get("payload"), dict):
                cached_url = str(wrapper.get("url") or "").strip()
                if cached_url and cached_url != self.url:
                    return None
                raw_ts = wrapper.get("fetched_at")
                try:
                    ts = float(raw_ts) if raw_ts is not None else mtime_ts
                except (TypeError, ValueError):
                    ts = mtime_ts
                # Treat non-finite, out-of-range, or absurdly future timestamps as expired (never fresh, never OverflowError)
                if not math.isfinite(ts) or ts <= 0.0 or ts > MAX_VALID_EPOCH or ts > now + 300.0:
                    ts = min(mtime_ts, max(1.0, now - self.ttl_seconds - 1.0))
                fetched_at = ts
                payload = wrapper["payload"]
                packages_payload = wrapper.get("packages_payload") if isinstance(wrapper.get("packages_payload"), dict) else None
                has_pkg_meta = ("packages_fetched" in wrapper) or (packages_payload is not None)
            elif isinstance(wrapper, dict) and isinstance(wrapper.get("data"), dict):
                fetched_at = mtime_ts if (math.isfinite(mtime_ts) and 0.0 < mtime_ts <= MAX_VALID_EPOCH) else 1.0
                payload = wrapper
                packages_payload = None
                has_pkg_meta = False
            else:
                return None
            snap = parse_hsreplay_arena_payload(
                payload,
                fetched_at=fetched_at,
                source="cache",
                packages_payload=packages_payload,
            )
            if not snap.pool_card_ids or not snap.has_usable_stats:
                return None
            with self._lock:
                self._disk_cache_sig = sig
                self._disk_cached_snap = snap
                self._disk_cache_has_packages_meta = has_pkg_meta
            return snap
        except Exception:
            return None

    def _write_disk_cache(
        self,
        payload: dict[str, Any],
        fetched_at: float,
        *,
        packages_payload: Optional[dict[str, Any]] = None,
    ) -> None:
        tmp = self.cache_path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.{time.time_ns()}.tmp")
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            envelope: dict[str, Any] = {
                "fetched_at": fetched_at,
                "url": self.url,
                "payload": payload,
                "packages_fetched": bool(packages_payload is not None),
            }
            if packages_payload is not None:
                envelope["packages_payload"] = packages_payload
            tmp.write_text(json.dumps(envelope, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.cache_path)
            with self._lock:
                self._disk_cache_sig = None
                self._disk_cached_snap = None
                self._disk_cache_has_packages_meta = True
        except OSError:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass

    def status_dict(self, *, allow_network: bool = False) -> dict[str, Any]:
        snap = self.snapshot(allow_network=allow_network)
        now = float(self._clock())
        if snap is None or not snap.pool_card_ids or not snap.has_usable_stats:
            return {
                "loaded": False,
                "source": "offline_fallback",
                "url": self.url,
                "card_count": 0,
                "package_count": 0,
                "meta_period_id": None,
                "selected_params": [],
                "data_arena_mode": None,
                "data_window_label": "",
                "data_source_label": "",
                "updated_at": None,
                "cache_age_hours": None,
                "class_tiers": [],
                "last_error": self.last_error,
            }
        ts = float(snap.fetched_at)
        iso_time: Optional[str] = None
        cache_age: Optional[float] = None
        if math.isfinite(ts) and 0.0 < ts <= MAX_VALID_EPOCH:
            try:
                iso_time = datetime.fromtimestamp(ts, tz=timezone.utc).astimezone().isoformat(timespec="seconds")
                cache_age = round(max(0.0, (now - ts) / 3600.0), 2)
            except (OverflowError, OSError, ValueError):
                iso_time = None
                cache_age = None
        tiers_sorted = sorted(
            (t for t in snap.class_tiers.values() if t.sample_games > 0),
            key=lambda t: t.rank,
        )
        return {
            "loaded": True,
            "source": snap.source,
            "url": self.url,
            "card_count": len(snap.pool_card_ids),
            "package_count": len(snap.legendary_packages),
            "meta_period_id": snap.meta_period_id,
            "selected_params": list(snap.selected_params),
            "data_arena_mode": snap.data_arena_mode,
            "data_window_label": snap.data_window_label,
            "data_source_label": snap.data_source_label,
            "updated_at": iso_time,
            "cache_age_hours": cache_age,
            "class_tiers": [t.to_dict() for t in tiers_sorted],
            "last_error": self.last_error,
        }


_DEFAULT_FEED: Optional[HsReplayArenaStatsFeed] = None
_DEFAULT_FEED_LOCK = threading.Lock()


def default_arena_stats_feed() -> HsReplayArenaStatsFeed:
    global _DEFAULT_FEED
    with _DEFAULT_FEED_LOCK:
        if _DEFAULT_FEED is None:
            _DEFAULT_FEED = HsReplayArenaStatsFeed()
        return _DEFAULT_FEED
