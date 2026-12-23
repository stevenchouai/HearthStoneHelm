# `patches/HearthPilot/`

本目录用于存放针对 `packages/hpc-sim-pilot/vendor/HearthPilot/` 上游 Git Submodule 的本地补丁队列（`0001-*.patch`、`0002-*.patch` …）。

> 当前补丁队列为空：`packages/hpc-sim-pilot/vendor/HearthPilot/` 保持 **100% 纯净上游代码**（原先针对旧款 NVIDIA 显卡的 `--no-bf16` 兼容逻辑已上浮至 `packages/hpc-sim-pilot/src/hpc_sim_pilot/planner.py`）。

## 常用工作流

1. **查看当前补丁状态**
   ```bash
   make apply-patches-status
   # 或：python3 scripts/apply_patches.py status
   ```

2. **需要临时给 `HearthPilot` 打补丁时**
   - 直接在 `packages/hpc-sim-pilot/vendor/HearthPilot/` 内修改并自测；
   - 运行导出命令，将 `git -C packages/hpc-sim-pilot/vendor/HearthPilot diff` 自动保存为带序号的补丁文件：
     ```bash
     make export-pilot-patch NAME=fix-something
     # 生成 patches/HearthPilot/0001-fix-something.patch
     ```
   - 切勿把脏改动直接留在 submodule 中；CI 与协作者会在拉取后自动执行 `python3 scripts/apply_patches.py apply` 幂等重放所有补丁。

3. **幂等应用 / 回滚补丁**
   ```bash
   make apply-patches        # CI / 本地拉取后自动重放全部补丁（已应用时自动跳过）
   python3 scripts/apply_patches.py reset   # 将 HearthPilot 还原为纯净上游 HEAD
   ```

4. **同步上游最新 `HearthPilot` 并自动重放补丁**
   ```bash
   make sync-pilot
   ```
