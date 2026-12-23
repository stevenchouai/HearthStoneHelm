# hshelm-strategies

**简体中文** · [English](README_EN.md)

> **来源与用途说明**：本包仅供 Python 博弈算法学习与离线策略评测交流；其中的非规则外部信息源适配器代码系从开源上游 `hslegend-arriver` 迁移而来，仅作接口适配与工程架构参考。

HearthPilot-Client 非神经网络策略参考包，包含零依赖的纯 Python 启发式基准策略与历史迁移的外部适配器模块。

## 包含模块

- `hshelm_strategies.rules`：纯 Python 启发式基准策略集（`rule:tempo`、`rule:aggro`、`rule:control`、`rule:midrange`），内置斩杀搜索、随从交换估值、留牌与抉择评分（零 GPU / 零 `.NET` 依赖，适合作为离线模拟器对比实验的轻量级基准对手）。
- `hshelm_strategies.arena`：公开统计数据解析与竞技场选牌评分算法研究模块（含 Bayesian 胜率收缩、L2 岭回归拟合、曲线与协同启发式评估，以及可选的外部选牌数据适配）。
- `hshelm_strategies.hsbox`：迁移自上游 `hslegend-arriver` 的历史外部信息源适配代码封装（提供 `StrategyProvider` 接口映射示例，仅作代码结构研究参考）。

## 开源协议

本模块包含源自 GPL-3.0 上游基线（`HSLegendArriver`）的外部适配器代码，遵循 [GNU General Public License v3.0 (GPL-3.0)](LICENSE)。
