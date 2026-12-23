# hshelm-protocol

[简体中文](README.md) · **English**

MIT-licensed canonical protocol package shared by `hshelm-operator`, `hshelm-strategies`, `hshelm-sim-pilot`, `hshelm-strategy-template`, and the HearthPilot-Client desktop client.

## Core Contracts

- **Models (`models.py`)**: `GameObservation`, `PlayerSideView`, `CardEntityView`, `ChoiceOptionView`, `PublicEvent`, `EntityRef`, `GameAction`, `CandidateScore`, `DecisionTrace`, `TurnPlan`.
- **Interfaces (`interfaces.py`)**: `StrategyProvider`, `TrainerProvider`, `GameEnvPort`.
- **Manifest (`manifest.py`)**: `hshelm.toml` parser & validator (`StrategyManifest`, `load_manifest`).
- **Transport (`wire.py`, `worker.py`)**: Strict UTF-8, BOM-safe JSON-Lines framing and isolated subprocess strategy worker.
- **Trajectory (`recording.py`)**: Per-match `.jsonl.zst` (Zstandard independent frames) & `.jsonl` writer/reader with byte-offset random access.

## License

Licensed under the [MIT License](LICENSE).
