# hshelm-strategy-template

**简体中文** · [English](README_EN.md)

面向算法学习者与研究者的极简 HearthPilot-Client 开放策略模板仓（MIT 协议，零 PyTorch / 零 `.NET` 强耦合），用于离线卡牌博弈策略开发与基准评测。

## 快速实验闭环

1. **编写实验策略**：编辑 `strategy.py` 中的 `StrategyProvider.decide(obs) -> DecisionTrace`，在 `hshelm.toml` 中填写策略 ID、名称与入口。
2. **FasterStone 离线同种子配对评测**：
   ```bash
   uv run python eval_sim.py --deck1 打脸法 --deck2 艾雅贼 --seeds 10
   ```
3. **只读分析与插件调试**：
   - 命令行只读模式验证：`uv run hshelm play --strategy . --mode advise`
   - 桌面研究工作台挂载：在 HearthPilot-Client **「计划与系统 → 开放 SDK · 外部策略插件 → 管理外部策略」** 中选择本目录或上传 `.zip` 即可进行只读决策调试。
