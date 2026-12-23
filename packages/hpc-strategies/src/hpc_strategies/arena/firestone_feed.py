"""Firestone (`static.zerotoheroes.com`) public Arena statistics feed.

Independently fetches Firestone's publicly served gzipped JSON snapshots for both
Normal (`arena`) and Underground (`arena-underground`) Hearthstone Arena modes:
- Class winrates: `classes/{mode}/{period}/overview.gz.json`
- Per-class card match stats: `cards/{mode}/{period}/{class}.gz.json`
  (`drawn` / `drawnThenWin`, `decksWithCardOutsideBucket` / `decksWithCardOutsideBucketThenWin`,
  `decksWithCard` / `decksWithCardThenWin`, `played` / `playedThenWin`)
- Per-class draft pick stats: `draft/{mode}/{period}/{class}.gz.json`
  (`statsByWins` -> overall `pick_rate` and high-win 6+ `high_win_pick_rate`)

Includes mode-isolated 12-hour disk caching, automatic patch-window fallback
(`last-patch` -> `past-7` -> `past-3`), and fail-soft offline operation.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import threading
import time
from typing import Any, Callable, Optional

from ..paths import resolve_runtime_root
from .hsreplay_feed import (
    ARENA_CLASSES,
    CLASS_ZH_LABELS,
    MAX_PAYLOAD_BYTES,
    MAX_VALID_EPOCH,
    MIN_STAT_GAMES,
    SHRINK_GAMES_ALL,
    ArenaStatsSnapshot,
    CardArenaStat,
    ClassArenaTier,
    _build_reprint_canonical_map,
    _compute_class_availability_shares,
    _dedup_same_id_stat,
    _download_gzip_json_bytes,
    _load_default_cards_by_id,
    _median_and_mad_sigma,
    _merge_bucket_reprints,
    logistic_score,
    merge_card_stats,
    shrink_winrate,
)

DEFAULT_FIRESTONE_BASE_URL = "https://static.zerotoheroes.com/api/arena/stats"
DEFAULT_FIRESTONE_CACHE_TTL_SECONDS = 12 * 3600.0
FIRESTONE_PERIOD_FALLBACKS: tuple[str, ...] = ("last-patch", "past-7", "past-3")
MIN_OVERVIEW_GAMES_FOR_LAST_PATCH = 2000
HIGH_WIN_THRESHOLD_UNDERGROUND = 6
HIGH_WIN_THRESHOLD_NORMAL = 3
HIGH_WIN_MIN_OFFERED = 30

_PERIOD_ZH_LABELS: dict[str, str] = {
    "last-patch": "当前补丁",
    "past-7": "近 7 日",
    "past-3": "近 3 日",
    "past-20": "近 20 日",
}


def _mode_slug(arena_mode: str) -> str:
    return "arena-underground" if str(arena_mode or "").strip().lower() == "underground" else "arena"


def _norm_arena_mode(arena_mode: str) -> str:
    return "underground" if str(arena_mode or "").strip().lower() == "underground" else "normal"


def _extract_draft_pick_metrics(
    draft_row: Optional[dict[str, Any]],
    *,
    arena_mode: str,
) -> tuple[Optional[float], Optional[float], int]:
    """Return `(pick_rate_pct, high_win_pick_rate_pct, high_win_offered)` from Firestone `draft` stats."""
    if not isinstance(draft_row, dict):
        return None, None, 0
    by_wins = draft_row.get("statsByWins")
    if not isinstance(by_wins, dict):
        return None, None, 0

    def _entry_pair(bucket: Any) -> tuple[int, int]:
        if not isinstance(bucket, dict):
            return 0, 0
        # Prefer standalone (non-package) counts when present to avoid legendary-bundle pick skew
        src = bucket.get("standalone") if isinstance(bucket.get("standalone"), dict) else bucket
        try:
            offered = int(src.get("offered") or 0)
            picked = int(src.get("picked") or 0)
        except (TypeError, ValueError):
            return 0, 0
        if offered <= 0 or picked < 0:
            return 0, 0
        return offered, min(picked, offered)

    off0, pick0 = _entry_pair(by_wins.get("0") or by_wins.get(0))
    pick_rate = (100.0 * pick0 / float(off0)) if off0 > 0 else None

    primary_th = HIGH_WIN_THRESHOLD_UNDERGROUND if arena_mode == "underground" else HIGH_WIN_THRESHOLD_NORMAL
    fallback_thresholds = (primary_th, 4, 3) if arena_mode == "underground" else (primary_th, 4, 2)
    hw_rate: Optional[float] = None
    hw_off = 0
    for th in fallback_thresholds:
        off_h, pick_h = _entry_pair(by_wins.get(str(th)) or by_wins.get(th))
        if off_h >= HIGH_WIN_MIN_OFFERED:
            hw_rate = 100.0 * pick_h / float(off_h)
            hw_off = off_h
            break
    return pick_rate, hw_rate, hw_off


def _parse_firestone_card_row(
    row: Any,
    draft_row: Optional[dict[str, Any]],
    *,
    arena_mode: str,
    class_total_decks: float,
) -> Optional[CardArenaStat]:
    if not isinstance(row, dict):
        return None
    cid = str(row.get("cardId") or "").strip()
    if not cid or len(cid) > 64:
        return None
    st = row.get("stats")
    if not isinstance(st, dict):
        return None

    try:
        drawn = max(0, int(st.get("drawn") or 0))
        drawn_win = max(0, int(st.get("drawnThenWin") or 0))
        decks = max(0, int(st.get("decksWithCard") or 0))
        decks_win = max(0, int(st.get("decksWithCardThenWin") or 0))
        out_decks = max(0, int(st.get("decksWithCardOutsideBucket") or 0))
        out_win = max(0, int(st.get("decksWithCardOutsideBucketThenWin") or 0))
        played = max(0, int(st.get("played") or 0))
        played_win = max(0, int(st.get("playedThenWin") or 0))
        in_start = max(0, int(st.get("inStartingDeck") or 0))
    except (TypeError, ValueError):
        return None

    if drawn <= 0 and decks <= 0 and out_decks <= 0:
        return None

    deck_wr: Optional[float] = (100.0 * decks_win / float(decks)) if decks > 0 else None
    out_wr: Optional[float] = (100.0 * out_win / float(out_decks)) if out_decks > 0 else None
    drawn_wr: Optional[float] = (100.0 * drawn_win / float(drawn)) if drawn > 0 else None
    played_wr: Optional[float] = (100.0 * played_win / float(played)) if played > 0 else None

    eff_deck_wr = deck_wr if deck_wr is not None else (out_wr if out_wr is not None else float(drawn_wr or 50.0))
    if not (0.0 < eff_deck_wr < 100.0):
        eff_deck_wr = max(1.0, min(99.0, eff_deck_wr))

    if drawn_wr is not None and 0.0 < drawn_wr < 100.0:
        eff_drawn = drawn_wr
        raw_drawn: Optional[float] = drawn_wr
        drawn_fb = False
        num_games = drawn
    else:
        eff_drawn = out_wr if (out_wr is not None and 0.0 < out_wr < 100.0) else eff_deck_wr
        raw_drawn = None
        drawn_fb = True
        num_games = out_decks if out_decks > 0 else decks

    eff_played = played_wr if (played_wr is not None and 0.0 < played_wr < 100.0) else eff_deck_wr
    has_out_field = "decksWithCardOutsideBucket" in st
    is_pkg_only = bool(has_out_field and decks > 0 and out_decks == 0)
    pop_decks = out_decks if has_out_field else decks
    pop = (100.0 * pop_decks / class_total_decks) if class_total_decks > 0.0 else float(pop_decks)
    copies = (float(in_start) / float(decks)) if (in_start > 0 and decks > 0) else 1.0
    pick_rate, hw_pick_rate, hw_offered = _extract_draft_pick_metrics(draft_row, arena_mode=arena_mode)

    return CardArenaStat(
        card_id=cid,
        win_rate=eff_deck_wr,
        drawn_win_rate=eff_drawn,
        played_win_rate=eff_played,
        popularity=pop,
        avg_copies_in_deck=max(1.0, min(5.0, copies)),
        num_games=num_games,
        draft_only=True,
        package_only=is_pkg_only,
        package_key_card_ids=(),
        raw_drawn_win_rate=raw_drawn,
        drawn_win_rate_is_fallback=drawn_fb,
        source_card_ids=(cid,),
        primary_games=num_games,
        outside_bucket_win_rate=out_wr if (out_wr is not None and 0.0 < out_wr < 100.0) else None,
        outside_bucket_games=out_decks if (out_wr is not None and 0.0 < out_wr < 100.0) else 0,
        pick_rate=pick_rate,
        high_win_pick_rate=hw_pick_rate,
        high_win_offered=hw_offered,
    )


def parse_firestone_arena_payload(
    *,
    arena_mode: str,
    period: str = "last-patch",
    classes_payload: Optional[dict[str, Any]] = None,
    cards_by_class: Optional[dict[str, dict[str, Any]]] = None,
    draft_by_class: Optional[dict[str, dict[str, Any]]] = None,
    fetched_at: Optional[float] = None,
    source: str = "network",
    cards_by_id: Optional[dict[str, dict[str, Any]]] = None,
) -> ArenaStatsSnapshot:
    """Parse Firestone class overview + per-class cards/draft payloads into an `ArenaStatsSnapshot`."""
    norm_mode = _norm_arena_mode(arena_mode)
    mode_zh = "地下竞技场" if norm_mode == "underground" else "普通竞技场"
    win_zh = _PERIOD_ZH_LABELS.get(period, period)

    eff_cards_db = cards_by_id if cards_by_id is not None else _load_default_cards_by_id()
    canon_map, reprint_groups = _build_reprint_canonical_map(eff_cards_db)

    raw_per_class: dict[str, dict[str, CardArenaStat]] = {}
    raw_all_cards: dict[str, CardArenaStat] = {}
    pool_ids: set[str] = set()

    draft_index: dict[str, dict[str, dict[str, Any]]] = {}
    for cls_raw, d_payload in (draft_by_class or {}).items():
        cls_key = str(cls_raw or "").strip().upper()
        if cls_key not in ARENA_CLASSES or not isinstance(d_payload, dict):
            continue
        rows = d_payload.get("stats")
        if not isinstance(rows, list):
            continue
        draft_index[cls_key] = {
            str(r.get("cardId") or "").strip(): r
            for r in rows
            if isinstance(r, dict) and str(r.get("cardId") or "").strip()
        }

    for cls_raw, c_payload in (cards_by_class or {}).items():
        cls_key = str(cls_raw or "").strip().upper()
        if cls_key not in ARENA_CLASSES or not isinstance(c_payload, dict):
            continue
        rows = c_payload.get("stats")
        if not isinstance(rows, list):
            continue
        max_decks = 0.0
        for row in rows:
            if isinstance(row, dict) and isinstance(row.get("stats"), dict):
                try:
                    max_decks = max(max_decks, float(row["stats"].get("decksWithCard") or 0))
                except (TypeError, ValueError):
                    pass
        bucket: dict[str, CardArenaStat] = {}
        cls_draft_map = draft_index.get(cls_key) or {}
        for row in rows:
            cid = str(row.get("cardId") or "").strip() if isinstance(row, dict) else ""
            parsed = _parse_firestone_card_row(
                row,
                cls_draft_map.get(cid),
                arena_mode=norm_mode,
                class_total_decks=max_decks,
            )
            if parsed is None:
                continue
            pool_ids.add(parsed.card_id)
            if parsed.card_id in bucket:
                bucket[parsed.card_id] = _dedup_same_id_stat(bucket[parsed.card_id], parsed)
            else:
                bucket[parsed.card_id] = parsed
            if parsed.card_id in raw_all_cards:
                raw_all_cards[parsed.card_id] = merge_card_stats(
                    raw_all_cards[parsed.card_id], parsed, sum_popularity=False
                )
            else:
                raw_all_cards[parsed.card_id] = parsed
        if bucket:
            raw_per_class[cls_key] = bucket

    all_cards, unique_all = _merge_bucket_reprints(raw_all_cards, canon_map)
    per_class: dict[str, dict[str, CardArenaStat]] = {}
    unique_per_class: dict[str, dict[str, CardArenaStat]] = {}
    for cls_key, bucket in raw_per_class.items():
        per_class[cls_key], unique_per_class[cls_key] = _merge_bucket_reprints(bucket, canon_map)

    # Parse true mode-specific class winrates from Firestone `overview.gz.json`
    class_agg: dict[str, tuple[int, int]] = {}
    if isinstance(classes_payload, dict) and isinstance(classes_payload.get("stats"), list):
        for row in classes_payload["stats"]:
            if not isinstance(row, dict):
                continue
            cls_key = str(row.get("playerClass") or "").strip().upper()
            if cls_key not in ARENA_CLASSES:
                continue
            try:
                games = max(0, int(row.get("totalGames") or 0))
                wins = max(0, int(row.get("totalsWins") or 0))
            except (TypeError, ValueError):
                continue
            if games <= 0:
                continue
            prev_g, prev_w = class_agg.get(cls_key, (0, 0))
            class_agg[cls_key] = (prev_g + games, prev_w + min(wins, games))

    # Fallback: if overview missing, approximate class strength from per-class cards
    class_raw_wrs: dict[str, tuple[float, int, int]] = {}
    for cls_key in ARENA_CLASSES:
        g_tot, w_tot = class_agg.get(cls_key, (0, 0))
        c_cnt = len(unique_per_class.get(cls_key) or {})
        if g_tot > 0:
            class_raw_wrs[cls_key] = (100.0 * w_tot / float(g_tot), g_tot, c_cnt)
        elif c_cnt > 0:
            cards_u = list(unique_per_class[cls_key].values())
            tot_n = sum(st.num_games for st in cards_u if st.num_games > 0)
            if tot_n > 0:
                wr = sum(st.win_rate * st.num_games for st in cards_u if st.num_games > 0) / float(tot_n)
                class_raw_wrs[cls_key] = (wr, tot_n, c_cnt)

    measured_cls_wrs = [wr for wr, g, _ in class_raw_wrs.values() if g > 0]
    cls_med, cls_sig = _median_and_mad_sigma(measured_cls_wrs, min_sigma=1.5) if len(measured_cls_wrs) >= 3 else (50.0, 2.5)
    ranked_cls = sorted(
        ((cls, wr, g, cnt) for cls, (wr, g, cnt) in class_raw_wrs.items() if g > 0),
        key=lambda item: (-item[1], -item[2], item[0]),
    )
    class_tiers: dict[str, ClassArenaTier] = {}
    for idx, (cls_key, wr, g, cnt) in enumerate(ranked_cls, start=1):
        z = (wr - cls_med) / max(0.5, cls_sig)
        class_tiers[cls_key] = ClassArenaTier(
            hero_class=cls_key,
            name_zh=CLASS_ZH_LABELS.get(cls_key, cls_key),
            win_rate=wr,
            raw_weighted_win_rate=wr,
            score_100=max(5.0, min(95.0, logistic_score(z))),
            rank=idx,
            sample_games=g,
            card_count=cnt,
        )

    authentic_measured = [
        st
        for st in unique_all.values()
        if st.num_games >= MIN_STAT_GAMES and not st.package_only and not st.drawn_win_rate_is_fallback
    ]
    measured_unique = (
        authentic_measured
        or [st for st in unique_all.values() if st.num_games >= MIN_STAT_GAMES and not st.package_only]
        or [st for st in unique_all.values() if st.num_games > 0 and not st.package_only]
        or [st for st in unique_all.values() if st.num_games > 0]
    )
    has_usable = bool(measured_unique or class_tiers)
    if len(measured_unique) >= 3:
        global_mean = sum(st.drawn_win_rate for st in measured_unique) / float(len(measured_unique))
        shrunk_pool_wrs = [
            shrink_winrate(st.drawn_win_rate, st.num_games, global_mean, SHRINK_GAMES_ALL)
            for st in measured_unique
        ]
        median_wr, sigma_wr = _median_and_mad_sigma(shrunk_pool_wrs, min_sigma=1.5)
    elif measured_unique:
        global_mean = sum(
            shrink_winrate(st.drawn_win_rate, st.num_games, 50.0, SHRINK_GAMES_ALL) for st in measured_unique
        ) / float(len(measured_unique))
        shrunk_pool_wrs = [
            shrink_winrate(st.drawn_win_rate, st.num_games, 50.0, SHRINK_GAMES_ALL) for st in measured_unique
        ]
        median_wr, sigma_wr = _median_and_mad_sigma(shrunk_pool_wrs, min_sigma=1.5)
    else:
        global_mean, median_wr, sigma_wr = 50.0, 50.0, 3.0

    class_tribe_shares, class_category_shares = _compute_class_availability_shares(raw_per_class, eff_cards_db)

    now_ts = time.time()
    eff_fetched = float(fetched_at) if (fetched_at is not None and math.isfinite(float(fetched_at))) else now_ts

    return ArenaStatsSnapshot(
        all_cards=all_cards,
        per_class=per_class,
        pool_card_ids=frozenset(pool_ids),
        legendary_packages={},
        class_tiers=class_tiers,
        pool_median_drawn_wr=median_wr,
        pool_sigma_drawn_wr=sigma_wr,
        pool_mean_drawn_wr=global_mean,
        class_tribe_shares=class_tribe_shares,
        class_category_shares=class_category_shares,
        reprint_groups=reprint_groups,
        data_arena_mode=norm_mode,
        data_window_label=win_zh,
        data_source_label=f"Firestone · {mode_zh} · {win_zh}",
        has_usable_stats=has_usable,
        meta_period_id=None,
        selected_params=(f"firestone:{_mode_slug(norm_mode)}", f"period:{period}"),
        fetched_at=eff_fetched,
        source=source,
    )


class FirestoneArenaStatsFeed:
    """Thread-safe Firestone Arena public stats manager (supports both `normal` & `underground`)."""

    def __init__(
        self,
        *,
        base_url: Optional[str] = None,
        cache_dir: Optional[Path] = None,
        ttl_seconds: float = DEFAULT_FIRESTONE_CACHE_TTL_SECONDS,
        fetcher: Optional[Callable[[str], bytes]] = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.base_url = str(base_url or os.environ.get("HPC_FIRESTONE_ARENA_URL") or DEFAULT_FIRESTONE_BASE_URL).rstrip("/")
        self.cache_dir = Path(cache_dir).resolve() if cache_dir is not None else (resolve_runtime_root() / "cache")
        self.ttl_seconds = max(60.0, float(ttl_seconds))
        self._fetcher = fetcher or _download_gzip_json_bytes
        self._clock = clock
        self._lock = threading.RLock()
        self._refresh_locks: dict[str, threading.Lock] = {
            "normal": threading.Lock(),
            "underground": threading.Lock(),
        }
        self._snapshots: dict[str, ArenaStatsSnapshot] = {}
        self._disk_sigs: dict[str, tuple[int, int]] = {}
        self._disk_snaps: dict[str, ArenaStatsSnapshot] = {}
        self.last_error: str = ""

    def _cache_path(self, arena_mode: str) -> Path:
        return self.cache_dir / f"firestone_{_mode_slug(arena_mode)}_stats.json"

    def is_fresh(self, snapshot: ArenaStatsSnapshot) -> bool:
        now = float(self._clock())
        ts = float(snapshot.fetched_at)
        if not math.isfinite(ts) or ts <= 0.0 or ts > MAX_VALID_EPOCH or ts > now + 300.0:
            return False
        return (now - ts) < self.ttl_seconds

    def _publish(self, mode: str, snap: ArenaStatsSnapshot, *, force: bool = False) -> ArenaStatsSnapshot:
        with self._lock:
            existing = self._snapshots.get(mode)
            if (
                not force
                and existing is not None
                and existing.has_usable_stats
                and math.isfinite(existing.fetched_at)
                and snap.fetched_at < existing.fetched_at
            ):
                return existing
            self._snapshots[mode] = snap
            return snap

    def load_from_payloads(
        self,
        *,
        arena_mode: str = "underground",
        period: str = "last-patch",
        classes_payload: Optional[dict[str, Any]] = None,
        cards_by_class: Optional[dict[str, dict[str, Any]]] = None,
        draft_by_class: Optional[dict[str, dict[str, Any]]] = None,
        source: str = "injected",
    ) -> ArenaStatsSnapshot:
        mode = _norm_arena_mode(arena_mode)
        snap = parse_firestone_arena_payload(
            arena_mode=mode,
            period=period,
            classes_payload=classes_payload,
            cards_by_class=cards_by_class,
            draft_by_class=draft_by_class,
            fetched_at=self._clock(),
            source=source,
        )
        if not snap.has_usable_stats:
            raise ValueError("Firestone Arena payload contained zero usable stats")
        with self._lock:
            self._snapshots[mode] = snap
            self.last_error = ""
        return snap

    def snapshot(
        self,
        *,
        arena_mode: str = "underground",
        allow_network: bool = True,
    ) -> Optional[ArenaStatsSnapshot]:
        mode = _norm_arena_mode(arena_mode)
        with self._lock:
            mem = self._snapshots.get(mode)
            if mem is not None and mem.has_usable_stats and self.is_fresh(mem):
                return mem

        cached = self._try_read_disk_cache(mode)
        if cached is not None and self.is_fresh(cached):
            return self._publish(mode, cached)

        if not allow_network:
            if cached is not None:
                return self._publish(mode, cached)
            with self._lock:
                return self._snapshots.get(mode)

        try:
            return self.refresh(arena_mode=mode, force=False, _check_disk=False)
        except Exception:
            if cached is not None:
                return self._publish(mode, cached)
            with self._lock:
                return self._snapshots.get(mode)

    def _fetch_json(self, url: str) -> dict[str, Any]:
        raw = self._fetcher(url)
        obj = json.loads(raw.decode("utf-8"))
        if not isinstance(obj, dict):
            raise ValueError(f"Expected JSON object from {url}")
        return obj

    def _select_period_and_classes(self, slug: str) -> tuple[str, Optional[dict[str, Any]]]:
        last_exc: Optional[Exception] = None
        fallback_choice: Optional[tuple[str, dict[str, Any]]] = None
        for period in FIRESTONE_PERIOD_FALLBACKS:
            url = f"{self.base_url}/classes/{slug}/{period}/overview.gz.json"
            try:
                payload = self._fetch_json(url)
                rows = payload.get("stats") if isinstance(payload.get("stats"), list) else []
                tot_games = sum(int(r.get("totalGames") or 0) for r in rows if isinstance(r, dict))
                if tot_games >= MIN_OVERVIEW_GAMES_FOR_LAST_PATCH or period != "last-patch":
                    return period, payload
                if fallback_choice is None and tot_games > 0:
                    fallback_choice = (period, payload)
            except Exception as exc:
                last_exc = exc
                continue
        if fallback_choice is not None:
            return fallback_choice
        if last_exc is not None:
            raise last_exc
        return "last-patch", None

    def refresh(
        self,
        *,
        arena_mode: str = "underground",
        force: bool = False,
        _check_disk: bool = True,
    ) -> ArenaStatsSnapshot:
        mode = _norm_arena_mode(arena_mode)
        slug = _mode_slug(mode)
        with self._refresh_locks[mode]:
            if not force:
                with self._lock:
                    mem = self._snapshots.get(mode)
                    if mem is not None and mem.has_usable_stats and self.is_fresh(mem):
                        return mem
                if _check_disk:
                    disk = self._try_read_disk_cache(mode)
                    if disk is not None and disk.has_usable_stats and self.is_fresh(disk):
                        return self._publish(mode, disk)

            try:
                period, classes_payload = self._select_period_and_classes(slug)
                cards_by_class: dict[str, dict[str, Any]] = {}
                draft_by_class: dict[str, dict[str, Any]] = {}

                def _fetch_one_class(cls_key: str) -> tuple[str, Optional[dict[str, Any]], Optional[dict[str, Any]]]:
                    c_lower = cls_key.lower()
                    c_url = f"{self.base_url}/cards/{slug}/{period}/{c_lower}.gz.json"
                    d_url = f"{self.base_url}/draft/{slug}/{period}/{c_lower}.gz.json"
                    c_obj: Optional[dict[str, Any]] = None
                    d_obj: Optional[dict[str, Any]] = None
                    try:
                        c_obj = self._fetch_json(c_url)
                    except Exception:
                        c_obj = None
                    try:
                        d_obj = self._fetch_json(d_url)
                    except Exception:
                        d_obj = None
                    return cls_key, c_obj, d_obj

                with ThreadPoolExecutor(max_workers=4) as pool:
                    for cls_key, c_obj, d_obj in pool.map(_fetch_one_class, ARENA_CLASSES):
                        if c_obj is not None:
                            cards_by_class[cls_key] = c_obj
                        if d_obj is not None:
                            draft_by_class[cls_key] = d_obj

                fetched_at = self._clock()
                snap = parse_firestone_arena_payload(
                    arena_mode=mode,
                    period=period,
                    classes_payload=classes_payload,
                    cards_by_class=cards_by_class,
                    draft_by_class=draft_by_class,
                    fetched_at=fetched_at,
                    source="network",
                )
                if not snap.has_usable_stats:
                    raise ValueError(f"Firestone {slug} returned zero usable card/class stats")
                self._write_disk_cache(
                    mode,
                    period=period,
                    classes_payload=classes_payload,
                    cards_by_class=cards_by_class,
                    draft_by_class=draft_by_class,
                    fetched_at=fetched_at,
                )
                with self._lock:
                    self._snapshots[mode] = snap
                    self.last_error = ""
                return snap
            except Exception as exc:
                with self._lock:
                    self.last_error = f"{type(exc).__name__}: {exc}"
                raise

    def _try_read_disk_cache(self, mode: str) -> Optional[ArenaStatsSnapshot]:
        cache_path = self._cache_path(mode)
        try:
            if not cache_path.is_file():
                return None
            st_info = cache_path.stat()
            if st_info.st_size > MAX_PAYLOAD_BYTES * 3:
                return None
            sig = (int(st_info.st_mtime_ns), int(st_info.st_size))
            with self._lock:
                if self._disk_sigs.get(mode) == sig and mode in self._disk_snaps:
                    return self._disk_snaps[mode]

            wrapper = json.loads(cache_path.read_text(encoding="utf-8"))
            if not isinstance(wrapper, dict):
                return None
            cached_base = str(wrapper.get("base_url") or "").strip().rstrip("/")
            if cached_base and cached_base != self.base_url:
                return None
            mtime_ts = float(st_info.st_mtime)
            now = float(self._clock())
            raw_ts = wrapper.get("fetched_at")
            try:
                ts = float(raw_ts) if raw_ts is not None else mtime_ts
            except (TypeError, ValueError):
                ts = mtime_ts
            if not math.isfinite(ts) or ts <= 0.0 or ts > MAX_VALID_EPOCH or ts > now + 300.0:
                ts = min(mtime_ts, max(1.0, now - self.ttl_seconds - 1.0))

            snap = parse_firestone_arena_payload(
                arena_mode=mode,
                period=str(wrapper.get("period") or "last-patch"),
                classes_payload=wrapper.get("classes_payload"),
                cards_by_class=wrapper.get("cards_by_class"),
                draft_by_class=wrapper.get("draft_by_class"),
                fetched_at=ts,
                source="cache",
            )
            if not snap.has_usable_stats:
                return None
            with self._lock:
                self._disk_sigs[mode] = sig
                self._disk_snaps[mode] = snap
            return snap
        except Exception:
            return None

    def _write_disk_cache(
        self,
        mode: str,
        *,
        period: str,
        classes_payload: Optional[dict[str, Any]],
        cards_by_class: dict[str, dict[str, Any]],
        draft_by_class: dict[str, dict[str, Any]],
        fetched_at: float,
    ) -> None:
        cache_path = self._cache_path(mode)
        tmp = cache_path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.{time.time_ns()}.tmp")
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            # Store compact stripped card/draft fields to keep disk cache lightweight (~1-2MB instead of ~20MB)
            compact_cards: dict[str, dict[str, Any]] = {}
            for cls_key, payload in cards_by_class.items():
                rows = payload.get("stats") if isinstance(payload, dict) else None
                if not isinstance(rows, list):
                    continue
                slim_rows = []
                for r in rows:
                    if not isinstance(r, dict) or not r.get("cardId"):
                        continue
                    s = r.get("stats") or {}
                    slim_rows.append(
                        {
                            "cardId": r["cardId"],
                            "stats": {
                                k: s[k]
                                for k in (
                                    "inStartingDeck",
                                    "decksWithCard",
                                    "decksWithCardThenWin",
                                    "decksWithCardOutsideBucket",
                                    "decksWithCardOutsideBucketThenWin",
                                    "drawn",
                                    "drawnThenWin",
                                    "played",
                                    "playedThenWin",
                                )
                                if k in s
                            },
                        }
                    )
                compact_cards[cls_key] = {"stats": slim_rows}

            compact_draft: dict[str, dict[str, Any]] = {}
            for cls_key, payload in draft_by_class.items():
                rows = payload.get("stats") if isinstance(payload, dict) else None
                if not isinstance(rows, list):
                    continue
                slim_rows = []
                for r in rows:
                    if not isinstance(r, dict) or not r.get("cardId"):
                        continue
                    sbw = r.get("statsByWins") or {}
                    slim_sbw = {k: sbw[k] for k in ("0", "2", "3", "4", "6") if k in sbw}
                    slim_rows.append({"cardId": r["cardId"], "statsByWins": slim_sbw})
                compact_draft[cls_key] = {"stats": slim_rows}

            envelope = {
                "fetched_at": fetched_at,
                "base_url": self.base_url,
                "arena_mode": mode,
                "period": period,
                "classes_payload": classes_payload,
                "cards_by_class": compact_cards,
                "draft_by_class": compact_draft,
            }
            tmp.write_text(json.dumps(envelope, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
            os.replace(tmp, cache_path)
            with self._lock:
                self._disk_sigs.pop(mode, None)
                self._disk_snaps.pop(mode, None)
        except OSError:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass

    def status_dict(self, *, arena_mode: str = "underground", allow_network: bool = False) -> dict[str, Any]:
        mode = _norm_arena_mode(arena_mode)
        snap = self.snapshot(arena_mode=mode, allow_network=allow_network)
        now = float(self._clock())
        if snap is None or not snap.has_usable_stats:
            return {
                "loaded": False,
                "source": "offline_fallback",
                "url": self.base_url,
                "card_count": 0,
                "package_count": 0,
                "meta_period_id": None,
                "selected_params": [],
                "data_arena_mode": mode,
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
            "url": self.base_url,
            "card_count": len(snap.pool_card_ids),
            "package_count": len(snap.legendary_packages),
            "meta_period_id": None,
            "selected_params": list(snap.selected_params),
            "data_arena_mode": snap.data_arena_mode,
            "data_window_label": snap.data_window_label,
            "data_source_label": snap.data_source_label,
            "updated_at": iso_time,
            "cache_age_hours": cache_age,
            "class_tiers": [t.to_dict() for t in tiers_sorted],
            "last_error": self.last_error,
        }


_DEFAULT_FIRESTONE_FEED: Optional[FirestoneArenaStatsFeed] = None
_DEFAULT_FIRESTONE_LOCK = threading.Lock()


def default_firestone_arena_feed() -> FirestoneArenaStatsFeed:
    global _DEFAULT_FIRESTONE_FEED
    with _DEFAULT_FIRESTONE_LOCK:
        if _DEFAULT_FIRESTONE_FEED is None:
            _DEFAULT_FIRESTONE_FEED = FirestoneArenaStatsFeed()
        return _DEFAULT_FIRESTONE_FEED
