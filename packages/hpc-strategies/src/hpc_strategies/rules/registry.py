"""Built-in rule strategy registry."""

from __future__ import annotations

from hpc_protocol import StrategyProvider

from .rule_search import ARCHETYPE_PRESETS, RuleSearchStrategy

BUILTIN_RULE_LABELS: dict[str, str] = {
    key: preset.label for key, preset in ARCHETYPE_PRESETS.items()
}


def list_builtin_rule_strategies() -> dict[str, str]:
    return dict(BUILTIN_RULE_LABELS)


def create_builtin_strategy(strategy_key: str) -> StrategyProvider:
    key = str(strategy_key or "rule:tempo").strip()
    if key not in ARCHETYPE_PRESETS:
        raise KeyError(f"未知内置规则策略: {key!r}，可选: {sorted(ARCHETYPE_PRESETS)}")
    return RuleSearchStrategy(key)
