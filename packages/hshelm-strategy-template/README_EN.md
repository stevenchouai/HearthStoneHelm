# hshelm-strategy-template

[简体中文](README.md) · **English**

Minimal MIT-licensed Open SDK starter template for developing and benchmarking custom card-game AI policies against HearthPilot-Client's offline simulator (no PyTorch or `.NET` coupling required).

## Quickstart Research Loop

1. **Implement your policy**: Edit `StrategyProvider.decide(obs) -> DecisionTrace` in `strategy.py` and configure metadata & entrypoint in `hshelm.toml`.
2. **Offline benchmark against FasterStone**:
   ```bash
   uv run python eval_sim.py --deck1 打脸法 --deck2 艾雅贼 --seeds 10
   ```
3. **Read-only inspection & plugin debugging**:
   - CLI read-only check: `uv run hshelm play --strategy . --mode advise`
   - Desktop workbench mount: Open **Schedule & System → Open SDK · External Strategy Plugins → Manage External Strategies** in HearthPilot-Client and load this directory or `.zip` for read-only decision inspection.
