# hshelm-sim-pilot

**简体中文** · [English](README_EN.md)

基于 **AGPL-3.0** 协议的 HearthPilot 与 FasterStone 离线模拟、神经网络搜索推理与本地模型训练引擎包，用于机器学习与强化学习（ExIt / Gumbel）研究交流。

## 核心模块

- `planner.py` / `advisor.py` / `deck_utils.py`：封装 `.NET 10` `Experiment.dll` 离线模拟器与 PyTorch `AutoStoneNet` 神经网络推理、只读决策分析、异画英雄皮肤归一化与 30 张卡组码工具。
- `training_service.py` / `training_worker.py`：内置 ExIt 在线自博弈与离线轨迹训练编排、断点暂停/恢复、双学习曲线采样、同种子先后手镜像配对评测（支持全池抽样与单卡组定向评测）及模型仓库管理。
- `custom_pilot_manager.py` / `portable_model.py`：支持社区实验 HearthPilot 分支（`.zip` / Git 仓库）的隔离导入、按需编译与切换，以及零源码便携 `.pt2` 模型包导出与加载。
- `strategy.py` / `trainer.py`：标准 `StrategyProvider` 与 `TrainerProvider` 协议适配器。
- `hardware.py` / `dll_guard.py` / `upstream_sync.py`：CUDA / Metal MPS / CPU 硬件探测与张量预检、C# 源码 SHA-256 过期 DLL 校验重编及上游补丁管理。
- `dotnet/HsHelmSimHost.csproj` & `sim_env.py`：零侵入 `.NET 10` FasterStone 离线模拟宿主，向任意 Python 算法开放 `HearthstoneSimEnv`（`reset` / `step`）基准评测环境。
- `vendor/HearthPilot/`：纯净上游 [`AmazingAmbudance/HearthPilot`](https://github.com/AmazingAmbudance/HearthPilot) Git Submodule。
