# hshelm-protocol

**简体中文** · [English](README_EN.md)

MIT 协议的开放策略协议与数据契约包，被 `hshelm-operator`、`hshelm-strategies`、`hshelm-sim-pilot`、`hshelm-strategy-template` 及 HearthPilot-Client 桌面端共同依赖。

## 核心契约

- **数据模型 (`models.py`)**：`GameObservation`、`PlayerSideView`、`CardEntityView`、`ChoiceOptionView`、`PublicEvent`、`EntityRef`、`GameAction`、`CandidateScore`、`DecisionTrace`、`TurnPlan`。
- **核心接口 (`interfaces.py`)**：`StrategyProvider`、`TrainerProvider`、`GameEnvPort`。
- **插件清单 (`manifest.py`)**：`hshelm.toml` 解析与校验（`StrategyManifest`、`load_manifest`）。
- **通信与子进程传输 (`wire.py`, `worker.py`)**：严格 UTF-8、兼容 BOM 的 JSON-Lines 帧协议，以及独立的子进程策略工作器。
- **对局轨迹格式 (`recording.py`)**：单局 `.jsonl.zst`（Zstandard 独立帧）与 `.jsonl` 读写器，支持按字节偏移量随机访问。

## 开源协议

本项目遵循 [MIT License](LICENSE)。
