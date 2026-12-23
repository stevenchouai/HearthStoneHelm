# hshelm-operator

**简体中文** · [English](README_EN.md)

> **来源与用途说明**：本包核心日志解析与桌面交互适配代码**搬运并重构自开源社区项目 [`hslegend-arriver`](https://gitee.com/donaldyip/hslegend-arriver)、`HSArriver-Moyu` 与 `AutoHS`**，仅用于 Python 工程架构学习、离线 `Power.log` 状态机回放研究及只读决策分析，严禁用于任何商业用途或违反游戏用户协议的行为。

零 PyTorch 依赖、零 `.NET` 依赖的跨平台（macOS Apple Silicon & Windows x64）日志感知、状态机解析与外部策略运行桥接层。

## 模块结构

- `perception/`：`Power.log` / `Decks.log` / `Arena.log` 增量状态机解析（`LogState`）、卡牌元数据检索（`card_catalog`）、内置 SQLite 并发配置持久化（`config_store.py`），以及规范化 `GameObservation` 适配器。
- `viewport/`：macOS Quartz 与 Windows Win32 窗口几何映射参考（`16:9` / `16:10` 坐标换算与基础视觉工具）。
- `actuator/`：搬运自上游开源项目 `hslegend-arriver` / `AutoHS` 的有限状态机与统一适配层代码（保留用于结构学习与离线回放验证）。
- `guardian/`：进程存活监测、内存监控、诊断日志打包导出与运行环境自检（`selfcheck`）。
- `runtime/`：无死锁外部策略子进程运行器（`SubprocessStrategyRunner`）、远程 HTTP 策略客户端（`RemoteHttpStrategyRunner`）、插件注册管理（`PluginRegistryManager`）与协议桥接（`ProtocolEngineBridge`）。
- `telemetry/`：结构化对局日志流、分级过滤器与本地统计持久化。
- `assets/`：随包内置的 `cards.json` 与 `card_rules.json` 元数据。
- `cli.py`：`hshelm` 命令行工具（`inspect-plugin`、`replay-log`、`doctor` 等）。

## 开源协议

本模块派生自 GPL-3.0 上游基线（`HSLegendArriver`），遵循 [GNU General Public License v3.0 (GPL-3.0)](LICENSE)。
