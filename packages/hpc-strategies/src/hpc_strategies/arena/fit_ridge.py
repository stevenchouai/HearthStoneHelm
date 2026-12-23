"""Reproducible offline Ridge regression trainer for the Arena metadata backstop.

Shares `_extract_ridge_features` directly from `scorer.py` so training and runtime inference
can never drift. Uses only authentic non-fallback `drawn_win_rate` rows (`num_games >= 100`),
unique-card support gating (`>= 30` unique cards so tiny subclasses like 18 Locations or 6
Poisonous cards cannot dominate offline scores), normalized `sqrt(games)` weights, and
deterministic 5-fold GroupKFold (grouped by `card_id`) validation.

Usage:
    uv run python -m hpc_strategies.arena.fit_ridge --cache /path/to/hsreplay_arena_card_stats.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from collections import defaultdict
from pathlib import Path
from typing import Any, Optional

import numpy as np

from .hsreplay_feed import (
    ARENA_CLASSES,
    _load_default_cards_by_id,
    parse_hsreplay_arena_payload,
)
from .scorer import _extract_ridge_features

DEFAULT_MIN_GAMES = 100
DEFAULT_ALPHA = 300.0
DEFAULT_MIN_UNIQUE_CARDS = 40
# Core structural features always kept (never dropped even on small custom pools);
# rare card-type dummies (`is_loc` has only ~18 cards) and `kw_*`/`tx_*` require >= MIN_UNIQUE_CARDS.
CORE_STRUCTURAL_FEATURES: frozenset[str] = frozenset(
    {
        "cost",
        "attack",
        "health",
        "is_minion",
        "is_spell",
        "is_weapon",
        "is_neutral",
        "has_tribe",
        "statline",
        "stat_per_mana",
    }
)


def _rankdata(values: np.ndarray) -> np.ndarray:
    arr = np.asarray(values, dtype=float)
    order = np.argsort(arr, kind="mergesort")
    ranks = np.empty_like(arr)
    sorted_vals = arr[order]
    n = len(sorted_vals)
    i = 0
    while i < n:
        j = i
        while j + 1 < n and sorted_vals[j + 1] == sorted_vals[i]:
            j += 1
        avg_rank = 0.5 * (i + j) + 1.0
        ranks[order[i : j + 1]] = avg_rank
        i = j + 1
    return ranks


def _spearman(a: list[float] | np.ndarray, b: list[float] | np.ndarray) -> float:
    ra = _rankdata(np.asarray(a, dtype=float))
    rb = _rankdata(np.asarray(b, dtype=float))
    if len(ra) < 3 or np.std(ra) < 1e-12 or np.std(rb) < 1e-12:
        return float("nan")
    return float(np.corrcoef(ra, rb)[0, 1])


def _deterministic_group_kfold(card_ids: list[str], n_splits: int = 5) -> dict[str, int]:
    """Deterministic greedy GroupKFold matching scikit-learn's unshuffled algorithm."""
    counts: dict[str, int] = defaultdict(int)
    for cid in card_ids:
        counts[cid] += 1
    ordered_groups = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    fold_sizes = [0] * n_splits
    assignment: dict[str, int] = {}
    for cid, cnt in ordered_groups:
        target_fold = min(range(n_splits), key=lambda f: (fold_sizes[f], f))
        assignment[cid] = target_fold
        fold_sizes[target_fold] += cnt
    return assignment


def _fit_standardized_ridge(
    X: np.ndarray,
    y: np.ndarray,
    weights: np.ndarray,
    alpha: float,
) -> tuple[float, np.ndarray]:
    w = weights / np.mean(weights)
    x_mean = np.average(X, axis=0, weights=w)
    y_mean = float(np.average(y, weights=w))
    Xc = X - x_mean
    yc = y - y_mean
    x_std = np.sqrt(np.average(Xc * Xc, axis=0, weights=w))
    x_std = np.where(x_std > 1e-8, x_std, 1.0)
    Xs = Xc / x_std
    A = (Xs.T * w) @ Xs + float(alpha) * np.eye(X.shape[1])
    b = (Xs.T * w) @ yc
    beta = np.linalg.solve(A, b) / x_std
    intercept = float(y_mean - x_mean @ beta)
    return intercept, beta


def fit_arena_ridge_model(
    payload: dict[str, Any],
    cards_by_id: dict[str, dict[str, Any]],
    *,
    min_games: int = DEFAULT_MIN_GAMES,
    alpha: float = DEFAULT_ALPHA,
    min_unique_cards: int = DEFAULT_MIN_UNIQUE_CARDS,
) -> dict[str, Any]:
    """Fit the standardized Ridge backstop and return weights, anchors, and GroupKFold metrics."""
    snap = parse_hsreplay_arena_payload(payload, cards_by_id=cards_by_id, source="training")

    # Collect authentic non-fallback class-card rows (excluding HERO)
    raw_rows: list[tuple[str, str, float, int, dict[str, float]]] = []
    for cls in ARENA_CLASSES:
        bucket = snap.per_class.get(cls) or {}
        seen_canon: set[str] = set()
        cls_items: list[tuple[str, float, int, dict[str, float]]] = []
        for cid, st in sorted(bucket.items()):
            rep_id = st.card_id
            if rep_id in seen_canon:
                continue
            seen_canon.add(rep_id)
            if st.num_games < min_games or st.drawn_win_rate_is_fallback:
                continue
            card = cards_by_id.get(rep_id) or cards_by_id.get(cid)
            if not card or str(card.get("type") or "").upper() == "HERO" or rep_id.startswith("HERO_"):
                continue
            cls_items.append((rep_id, float(st.drawn_win_rate), int(st.num_games), _extract_ridge_features(card)))
        if not cls_items:
            continue
        for rep_id, dwr, games, feats in cls_items:
            raw_rows.append((rep_id, cls, dwr, games, feats))

    if not raw_rows:
        raise ValueError("No eligible rows available for ridge fitting")

    # Filter features by unique-card support (eliminates high-variance rare tags & tiny subclasses like Locations)
    all_fnames = sorted({k for _, _, _, _, f in raw_rows for k in f})
    card_support: dict[str, int] = {}
    for fn in all_fnames:
        card_support[fn] = len({cid for cid, _, _, _, f in raw_rows if f.get(fn, 0.0) != 0.0})
    kept_features = [
        fn
        for fn in all_fnames
        if fn in CORE_STRUCTURAL_FEATURES or card_support.get(fn, 0) >= min_unique_cards
    ]

    X = np.array([[f.get(fn, 0.0) for fn in kept_features] for _, _, _, _, f in raw_rows], dtype=float)
    w_raw = np.array([math.sqrt(r[3]) for r in raw_rows], dtype=float)
    cids = [r[0] for r in raw_rows]
    classes = [r[1] for r in raw_rows]
    dwr_arr = np.array([r[2] for r in raw_rows], dtype=float)

    # Full-fit class-centered targets
    full_cls_means: dict[str, float] = {}
    for cls in set(classes):
        vals = [r[2] for r in raw_rows if r[1] == cls]
        full_cls_means[cls] = sum(vals) / float(len(vals))
    y_full = np.array([r[2] - full_cls_means[r[1]] for r in raw_rows], dtype=float)

    # 5-fold GroupKFold CV (class-centering strictly inside each training fold!)
    folds = _deterministic_group_kfold(cids, n_splits=5)
    oof_preds = np.zeros(len(raw_rows), dtype=float)
    oof_targets = np.zeros(len(raw_rows), dtype=float)
    for fold in range(5):
        tr_mask = np.array([folds[c] != fold for c in cids])
        te_mask = ~tr_mask
        tr_cls_vals: dict[str, list[float]] = defaultdict(list)
        for idx, is_tr in enumerate(tr_mask):
            if is_tr:
                tr_cls_vals[classes[idx]].append(float(dwr_arr[idx]))
        tr_cls_means = {c: sum(v) / float(len(v)) for c, v in tr_cls_vals.items()}
        tr_global = float(np.mean(dwr_arr[tr_mask]))
        y_tr = np.array([dwr_arr[i] - tr_cls_means.get(classes[i], tr_global) for i in range(len(raw_rows)) if tr_mask[i]], dtype=float)
        ic_f, beta_f = _fit_standardized_ridge(X[tr_mask], y_tr, w_raw[tr_mask], alpha)
        oof_preds[te_mask] = ic_f + X[te_mask] @ beta_f
        for i in np.where(te_mask)[0]:
            oof_targets[i] = dwr_arr[i] - tr_cls_means.get(classes[i], tr_global)

    by_cls_oof: dict[str, tuple[list[float], list[float]]] = defaultdict(lambda: ([], []))
    for i, cls in enumerate(classes):
        by_cls_oof[cls][0].append(float(oof_targets[i]))
        by_cls_oof[cls][1].append(float(oof_preds[i]))
    cls_rhos = {cls: _spearman(yt, yp) for cls, (yt, yp) in sorted(by_cls_oof.items())}
    valid_rhos = [r for r in cls_rhos.values() if not math.isnan(r)]
    oof_within_class_rho = float(np.mean(valid_rhos)) if valid_rhos else float("nan")
    oof_pooled_rho = _spearman(oof_targets, oof_preds)

    # Full fit + round negligible weights (< 0.01) identically to runtime constants
    intercept_raw, beta_raw = _fit_standardized_ridge(X, y_full, w_raw, alpha)
    weights = {
        fn: round(float(val), 4)
        for fn, val in zip(kept_features, beta_raw)
        if abs(float(val)) >= 0.01
    }
    intercept = round(float(intercept_raw), 4)

    # Measure display anchors strictly on the rounded runtime weights over unique non-HERO pool cards
    pool_raw_scores: list[float] = []
    seen_pool: set[str] = set()
    for cid, st in sorted(snap.all_cards.items()):
        rep_id = st.card_id
        if rep_id in seen_pool:
            continue
        seen_pool.add(rep_id)
        card = cards_by_id.get(rep_id) or cards_by_id.get(cid)
        if not card or str(card.get("type") or "").upper() == "HERO" or rep_id.startswith("HERO_"):
            continue
        feats = _extract_ridge_features(card)
        pool_raw_scores.append(intercept + sum(weights.get(k, 0.0) * v for k, v in feats.items()))

    arr_pool = np.asarray(pool_raw_scores, dtype=float)
    anchor_median = round(float(np.median(arr_pool)), 4)
    anchor_sigma = round(max(1e-4, float(1.4826 * np.median(np.abs(arr_pool - float(np.median(arr_pool)))))), 4)

    return {
        "alpha": float(alpha),
        "min_games": int(min_games),
        "min_unique_cards": int(min_unique_cards),
        "fit_rows": len(raw_rows),
        "fit_unique_cards": len(set(cids)),
        "pool_anchor_cards": len(pool_raw_scores),
        "oof_within_class_spearman": round(oof_within_class_rho, 5),
        "oof_pooled_spearman": round(oof_pooled_rho, 5),
        "per_class_oof_spearman": {k: round(v, 4) for k, v in cls_rhos.items()},
        "intercept": intercept,
        "anchor_median_raw": anchor_median,
        "anchor_sigma_raw": anchor_sigma,
        "weights": dict(sorted(weights.items())),
        "card_support": {fn: card_support[fn] for fn in sorted(weights)},
    }


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Refit HearthPilot-Client Arena offline Ridge backstop.")
    parser.add_argument("--cache", type=Path, required=True, help="Path to hsreplay_arena_card_stats.json")
    parser.add_argument("--alpha", type=float, default=DEFAULT_ALPHA)
    parser.add_argument("--min-games", type=int, default=DEFAULT_MIN_GAMES)
    parser.add_argument("--min-unique-cards", type=int, default=DEFAULT_MIN_UNIQUE_CARDS)
    args = parser.parse_args(argv)

    raw_bytes = args.cache.read_bytes()
    wrapper = json.loads(raw_bytes.decode("utf-8"))
    payload = wrapper.get("payload") if isinstance(wrapper, dict) and isinstance(wrapper.get("payload"), dict) else wrapper
    cards_by_id = _load_default_cards_by_id()
    result = fit_arena_ridge_model(
        payload,
        cards_by_id,
        min_games=args.min_games,
        alpha=args.alpha,
        min_unique_cards=args.min_unique_cards,
    )
    result["cache_sha256"] = hashlib.sha256(raw_bytes).hexdigest()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
