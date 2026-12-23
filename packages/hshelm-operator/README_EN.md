# hshelm-operator

[简体中文](README.md) · **English**

> **Provenance & Scope Notice**: The log-parsing and interaction layer in this package is **ported and refactored from existing open-source community repositories ([`hslegend-arriver`](https://gitee.com/donaldyip/hslegend-arriver), `HSArriver-Moyu`, and `AutoHS`)** solely for Python software architecture study, offline `Power.log` state-machine replay, and read-only decision analysis. Commercial or EULA-violating use is strictly prohibited.

Cross-platform (macOS Apple Silicon & Windows x64) log-perception, state-machine parsing, and isolated external-policy transport layer (zero PyTorch, zero `.NET`, zero hardcoded strategy logic).

## Module Structure

- `perception/`: Incremental `Power.log` / `Decks.log` / `Arena.log` parser (`LogState`), `card_catalog`, built-in SQLite concurrent config persistence (`config_store.py`), and canonical `GameObservation` adapter.
- `viewport/`: Cross-platform macOS Quartz & Windows Win32 window geometry reference (`16:9` / `16:10` coordinate mapping and vision utilities).
- `actuator/`: Finite-state-machine and interaction adapter code ported from upstream `hslegend-arriver` / `AutoHS` (preserved for architectural study and offline replay validation).
- `guardian/`: Process liveness diagnostics, memory watcher, diagnostic bundle export, and environment self-check (`selfcheck`).
- `runtime/`: Deadlock-free `SubprocessStrategyRunner`, `RemoteHttpStrategyRunner`, `PluginRegistryManager`, and `ProtocolEngineBridge`.
- `telemetry/`: Structured log streams, log classification, and local statistics persistence.
- `assets/`: Packaged `cards.json` and `card_rules.json` card metadata.
- `cli.py`: `hshelm` CLI (`inspect-plugin`, `replay-log`, `doctor`).

## License

Derived from the GPL-3.0 upstream baseline (`HSLegendArriver`), this package is licensed under the [GNU General Public License v3.0 (GPL-3.0)](LICENSE).
