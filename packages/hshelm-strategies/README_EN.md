# hshelm-strategies

[简体中文](README.md) · **English**

> **Provenance & Scope Notice**: Provided strictly for Python game-AI study and offline policy benchmarking. Legacy external-source adapter modules in this package are migrated from upstream `hslegend-arriver` purely for architectural and protocol-mapping reference.

Non-neural reference policy package for HearthPilot-Client containing zero-dependency pure-Python heuristic baselines and migrated adapter examples.

## Included Modules

- `hshelm_strategies.rules`: Pure-Python heuristic baseline policies (`rule:tempo`, `rule:aggro`, `rule:control`, `rule:midrange`) featuring lethal search, board-trade evaluation, mulligan, and choice scoring (zero GPU / zero `.NET` required; useful as lightweight baselines in offline simulator benchmarks).
- `hshelm_strategies.arena`: Public statistical data parsing and Arena draft-scoring research modules (Bayesian shrinkage, ridge-regression calibration, mana-curve & synergy heuristics, and optional external draft adapters).
- `hshelm_strategies.hsbox`: Legacy external-source adapter wrappers migrated from upstream `hslegend-arriver` (retained as `StrategyProvider` mapping references for structural study).

## License

Including external adapter modules derived from the GPL-3.0 upstream baseline (`HSLegendArriver`), this package is licensed under the [GNU General Public License v3.0 (GPL-3.0)](LICENSE).
