<div align="center">
  <img src="frontend/public/logo.png" alt="HearthPilot-Client Logo" width="112" height="112" />
  <h1>HearthPilot-Client</h1>
  <p><strong>An Unofficial Open-Source Desktop Client for <a href="https://github.com/AmazingAmbudance/HearthPilot">HearthPilot</a> — Built for Python, PyTorch Offline Card-Game AI, and Electron Architecture Study</strong></p>
  <p><sub>Formerly <code>HearthStoneHelm</code> (legacy links to <a href="https://github.com/xingbofeng/HearthStoneHelm">xingbofeng/HearthStoneHelm</a> redirect to <a href="https://github.com/xingbofeng/HearthPilot-Client">xingbofeng/HearthPilot-Client</a>)</sub></p>
  <p><a href="README.md">简体中文</a> · <strong>English</strong></p>
  <p>
    <a href="https://github.com/xingbofeng/HearthPilot-Client/releases/latest"><img src="https://img.shields.io/github/v/release/xingbofeng/HearthPilot-Client?display_name=tag&label=Latest%20Release&color=16a34a" alt="Latest Release" /></a>
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-AGPL--3.0%20%2F%20MIT%20SDK-blue.svg" alt="License: AGPL-3.0 / MIT SDK" /></a>
    <img src="https://img.shields.io/badge/Focus-Python%20%7C%20PyTorch%20%7C%20Game%20AI%20Research-16a34a" alt="Python | PyTorch | Game AI Research" />
    <img src="https://img.shields.io/badge/Platform-macOS%20arm64%20%26%20Windows%20x64-0f172a" alt="Platform: macOS arm64 & Windows x64" />
    <img src="https://img.shields.io/badge/Desktop-Electron%2034%20%2B%20Portless%20IPC-2563eb" alt="Electron 34 + Portless RPC" />
    <img src="https://img.shields.io/badge/Engine-HearthPilot%20%2B%20FasterStone%20%2B%20Open%20SDK-ea580c" alt="HearthPilot + FasterStone + Open SDK" />
  </p>
  <p>
    <a href="https://github.com/xingbofeng/HearthPilot-Client/releases/latest"><strong>⬇️ Download Stable (Latest Release)</strong></a>
    &nbsp;·&nbsp;
    <a href="https://github.com/xingbofeng/HearthPilot-Client/releases"><strong>🧪 Try Preview (Pre-release / Beta)</strong></a>
  </p>
</div>

---

> [!CAUTION]
> **Important Notice · Project Scope, Code Provenance & Legal Disclaimer (Please Read Carefully)**
>
> 1. **Strictly for Personal Technology Learning**: The author created this repository solely for personal learning and open-source study of **AI, Machine Learning (PyTorch deep learning / reinforcement learning & neural search), Python engineering, and cross-platform Electron desktop development**.
> 2. **Operation-Layer Provenance (Important Notice)**: The author's own study and engineering focus is strictly on the offline simulator wrapper (`hshelm-sim-pilot`), local training & mirrored paired-evaluation workbench, zero-source `.pt2` model export, MIT-licensed policy research protocol (`hshelm-protocol`), and portless Electron desktop shell. **All operation-layer and UI-interaction code in this repository (`packages/hshelm-operator/` and related external adapters) is ported and assembled from predecessor open-source projects ([`hslegend-arriver`](https://gitee.com/donaldyip/hslegend-arriver), `HSArriver-Moyu`, and `AutoHS`)—the author did NOT write or produce original game operation-layer code**, and keeps it solely for architectural study, read-only `Power.log` state-machine parsing, and offline replay verification (`scripts/replay_pilot.py`).
> 3. **Permanently Free · No Money, Paid Services, Sponsorships, or Donations Accepted (Important Notice)**: This project is 100% free and open source. **The author does NOT accept any form of money, paid customization, donations, tips, paid groups, sponsorships, or commercial engagements.** Any channel charging fees or selling services under this project's name is unauthorized and fraudulent.
> 4. **No Commercial or ToS-Violating Use**: This project does not modify, inject into, or reverse-engineer game client memory or network protocols. **Any commercial use, paid boosting/leveling service, mass deployment, or activity violating the *Hearthstone* / Blizzard / NetEase EULA or third-party software terms is strictly prohibited.** This project neither encourages nor supports online ranked rule violations.
> 5. **User Responsibility & Rights-Holder Contact**: Users bear sole responsibility for how they use the source code; the author and contributors accept no liability for any direct or indirect consequences. If any rights holder believes content in this repository is inappropriate, please open a GitHub Issue and we will promptly cooperate to modify or remove the relevant module. If you do not agree with these terms, please stop cloning, compiling, or studying this project and delete local copies.

---

## Overview

**HearthPilot-Client** (formerly `HearthStoneHelm`) is an **unofficial, independent third-party desktop client and research workbench** built around the upstream open-source project **[`HearthPilot`](https://github.com/AmazingAmbudance/HearthPilot)** (not officially affiliated with or maintained by the upstream `HearthPilot` repository). Supporting **macOS Apple Silicon (`arm64`)** and **Windows 10 / 11 (`x64`)**, it wraps `HearthPilot` and `FasterStone` with a cross-platform Electron UI for **offline self-play training, statistically rigorous paired evaluation, portable model export, read-only log state reconstruction, and modern desktop engineering study**.

Key study and engineering topics covered in this workspace:

- **Offline Simulation & Local Model Training Center (PyTorch / ExIt / Gumbel)**: Built on top of the high-speed offline simulator `FasterStone` and upstream [`HearthPilot`](https://github.com/AmazingAmbudance/HearthPilot), offering a desktop UI for online self-play and offline rollout training, hardware backend detection (Apple Silicon `Metal MPS`, Windows NVIDIA `cu132`/`cu128`/`cu124`, or `CPU`), time-budgeted round planning, 30-card deckstring validation, round-level pause/resume, and `.zip` experiment archives.
- **Same-Seed Mirrored Paired Evaluation**: Eliminates draw-order variance by running baseline and candidate models across identical seeds with swapped first/second player turns (40–500 simulated games), reporting net win-rate delta (`pp`), McNemar significance `p`-values, going-first/second splits, and learning curves for both full-pool and single-deck ablations.
- **Model Engineering & Zero-Source Portable Graphs (`.pt2`)**: Includes a PyTorch 2 `torch.export` packaging and numerical parity verifier (`scripts/export_portable_model.py`) for exporting modified Python neural networks as standalone `.pt2` inference graphs, alongside isolated management for experimental community `HearthPilot` branches (`.zip` or Git) without overwriting the built-in baseline.
- **Arena Experiment Workbench (Statistical Draft Scoring & Read-Only Overlay)**: Inspired by [`HdtArenaHelper`](https://github.com/dokson/HdtArenaHelper), implements an Arena draft scoring engine backed by public HSReplay statistics with **Bayesian win-rate shrinkage, L2 ridge-regression calibration (`fit_ridge.py`), mana-curve adjustments, tribe/mechanic synergy bonuses, and legendary package (1+3) evaluation**; provides a pixel-aligned cross-platform read-only draft overlay with live `Arena.log` deck/curve synchronization, plus an optional Windows external-adapter (NetEase Box DOM) comparison mode with strict ticket/gold safety gates (Runestones strictly prohibited).
- **MIT Open Policy Research Protocol (`hshelm-protocol`)**: Enables ML and algorithm learners to test pure-Python heuristic search, MCTS, RL services, or LLM HTTP endpoints without PyTorch or `.NET` boilerplate via [`packages/hshelm-strategy-template`](packages/hshelm-strategy-template) and run offline head-to-head simulator benchmarks with `eval_sim.py`.
- **Cross-Platform Desktop Engineering & Portless IPC**: Demonstrates Electron 34 + React 18 + Ant Design 5 communicating with an embedded Python 3.12 / `.NET 10` backend purely over stdio NDJSON JSON-RPC (zero local network ports), paired with renderer crash diagnostics (`render-guard.cjs`) and atomic concurrent SQLite configuration storage.
- **Read-Only Log State Machine & Offline Replay (Ported from `hslegend-arriver`)**: Refactors community-originated `Power.log` / `Decks.log` incremental state tracking and read-only HUD visualization for offline replay verification (`scripts/replay_pilot.py`) and study of complex game-log events (Discover, Choose One, `RESET_GAME` timeline reconstruction).

---

## Platform Support

| Platform & Architecture | Status | Notes |
| :--- | :--- | :--- |
| **macOS · Apple Silicon (M1 / M2 / M3 / M4, `arm64`)** | **✅ Full Support** | macOS 14+ recommended; supports `PyTorch Metal MPS` training and offline evaluation. Supports launching directly into **Training-Only Mode** without granting OS accessibility permissions. |
| **macOS · Intel (`x86_64`)** | **⚠️ Not Targeted** | Lacks Apple Silicon `MPS` acceleration; Apple Silicon Mac or Windows x64 is recommended for experiments. |
| **Windows 10 / 11 (`x64`)** | **✅ Full Support** | Launches with standard user privileges (`asInvoker`); supports CPU simulation and opt-in isolated NVIDIA CUDA PyTorch installation (GTX 16 / RTX 20–50 series compatibility checks). |

---

## Quickstart (Prebuilt Releases & Source Study)

### 0. Download Prebuilt Desktop Releases (Stable / Pre-release)

Standalone packages bundle Python 3.12, PyTorch, `.NET 10` FasterStone offline simulator, and official baseline weights out of the box:

| Release Channel | Download Link | Notes |
| :--- | :--- | :--- |
| **Stable (Latest Release)** | 👉 **[Download Latest Stable](https://github.com/xingbofeng/HearthPilot-Client/releases/latest)** | Recommended for daily study and experiments (Windows Setup/Portable + macOS Apple Silicon DMG/ZIP). |
| **Preview (Pre-release / Beta)** | 👉 **[All Releases & Pre-releases](https://github.com/xingbofeng/HearthPilot-Client/releases)** | Early access to upcoming Arena and training improvements marked `Pre-release` on GitHub Releases. |

Platform packages:

- **Windows 10 / 11 (`x64`)**: `HearthPilot-Client-Setup-*-win-x64.exe` (standard installer) or `HearthPilot-Client-Portable-*-win-x64.exe` (portable edition, runs with standard `asInvoker` privileges).
- **macOS Apple Silicon (`arm64`)**: `HearthPilot-Client-*-arm64.dmg` (or `HearthPilot-Client-*-arm64-mac.zip`); drag `HearthPilot-Client.app` into `/Applications`. For ad-hoc signed builds, run `xattr -cr /Applications/HearthPilot-Client.app` once if Gatekeeper quarantines the app.

### 1. Development Environment Setup

Prerequisites: [uv](https://docs.astral.sh/uv/) (Python 3.12), `.NET 10 SDK (>= 10.0.402)`, Node.js 22+, and `pnpm 8+`.

```bash
# 1. Clone the repository and initialize the HearthPilot submodule
git clone --recursive https://github.com/xingbofeng/HearthPilot-Client.git
cd HearthPilot-Client
make submodule-init

# 2. Install Python dependencies, build the offline FasterStone simulator, and fetch baseline weights
uv run --no-project --python 3.12 scripts/env_bootstrap.py --mirror official

# 3. Install frontend & desktop dependencies, build the UI, and start the Electron workbench
pnpm --dir frontend install --frozen-lockfile
pnpm --dir desktop install --frozen-lockfile
pnpm --dir desktop run build:web
pnpm --dir desktop start
```

### 2. Offline Replay, Simulator Benchmarking & Test Suite

Run inference replay, offline simulator evaluation, and regression tests directly from the terminal without opening any game client:

```bash
# Verify offline Power.log state-machine parsing and neural-search inference on fixture logs
uv run python scripts/replay_pilot.py

# Benchmark the MIT strategy template inside the real offline FasterStone simulator
uv run python packages/hshelm-strategy-template/eval_sim.py --deck1 打脸法 --deck2 艾雅贼 --seeds 10

# Run full Python regression suite + frontend/Electron unit tests + UI build check
make test

# Run environment & dependency diagnostics
uv run python -m hshelm_operator.guardian.selfcheck
```

### 3. Local Training, Paired Evaluation & Experimental Model Branches

Open the **Model Training** view in the desktop workbench (on macOS, select **Training-Only Mode** on startup to skip desktop permissions):

- **Offline Self-Play & Rollout Training**: Run ExIt / Gumbel self-play or offline trajectory training with custom 30-card deckstrings, pause/resume, VRAM cleanup, and checkpoint archiving.
- **Mirrored Paired Evaluation**: Compare a baseline checkpoint (e.g. `R12a`) against a candidate model under identical seeds with swapped turn order across the 52-deck pool or a targeted single deck, producing win-rate delta (`pp`), McNemar `p`-value, and learning curves.
- **Custom Models & Isolated `HearthPilot` Forks**: Import fine-tuned `.pt` weights, zero-source `.pt2` portable packages, or isolated experimental `HearthPilot` forks under `data/custom_pilots/`. See the detailed technical guide:

👉 **[Custom Models & Experimental HearthPilot Engines Guide (Chinese)](docs/CUSTOM_MODELS.md)**

### 4. Arena Experiment Workbench (Statistical Draft Scorer & Read-Only Overlay)

Open **AI Evaluation Workbench → Arena** to explore Arena draft scoring models and cross-platform overlay geometry:

- **Public-Stats Draft Scorer (`hshelm_strategies.arena`)**: Fetches live HSReplay public Arena stats (with 24h local caching) and combines Bayesian win-rate shrinkage, L2 ridge-regression calibration (`fit_ridge.py`), mana-curve fit, synergy deltas, and legendary package (1+3) averages, falling back cleanly to local `cards.json` heuristics offline.
- **Cross-Platform Read-Only Draft Overlay**: Parses `Arena.log` incrementally to display live drafted cards and mana curves, rendering pixel-aligned candidate plaques across Hero Pick, Legendary Package Pick, and Card Pick screens without touching the mouse (macOS & Windows).
- **Windows External Adapter Experiment**: Optionally pairs with the Windows external adapter (NetEase Box DOM) for draft-to-match state-machine experiments, guarded by opt-in Tavern Ticket / Gold safety gates (never touches Runestones).

### 5. Implementing a Custom Research Policy (MIT Open SDK)

To benchmark your own Python heuristic, tree search, RL service, or LLM HTTP endpoint against `FasterStone`:

1. Copy [`packages/hshelm-strategy-template`](packages/hshelm-strategy-template) and implement `StrategyProvider.decide(obs: GameObservation) -> DecisionTrace` in `strategy.py`, updating `hshelm.toml`:
   ```toml
   [strategy]
   id = "my.research-policy"
   name = "My Research Policy"
   version = "0.1.0"
   entrypoint = "strategy:MyStrategy"
   transport = "subprocess"
   modes = ["advise"]
   timeout_ms = 4000
   ```
2. Run offline paired matches in `FasterStone`:
   ```bash
   uv run python packages/hshelm-strategy-template/eval_sim.py --deck1 打脸法 --deck2 艾雅贼 --seeds 10
   ```
3. Optionally mount the plugin directory, `.zip`, or remote HTTP service in **AI Evaluation Workbench → Switch Engine → Manage External Strategies** for read-only decision inspection.

---

## Architecture & Module Boundaries

![HearthPilot-Client System Architecture](assets/architecture.en.png)

The workspace is structured into four strictly separated layers with explicit license and provenance boundaries:

1. **Desktop Workbench & Cross-Language Runtime (`desktop/` + `frontend/`)**: Electron 34 + React 18 / Ant Design 5 UI connected to `desktop/engine/` over portless stdio JSON-RPC, featuring renderer crash diagnostics (`render-guard.cjs`) and SQLite transactional config persistence (see [CONTEXT.md](CONTEXT.md)).
2. **Offline Simulation & Neural Training Layer (`packages/hshelm-sim-pilot/`)**: Encapsulates the clean upstream `vendor/HearthPilot` submodule, `.NET 10` FasterStone simulation host (`HsHelmSimHost`), self-play training & paired evaluation orchestration, zero-source `.pt2` export, and isolated experimental branch management.
3. **Open Research Protocol & Non-Neural Strategy Examples (`packages/hshelm-protocol/` + `packages/hshelm-strategies/`)**:
   - `hshelm-protocol` (MIT): Model-agnostic `GameObservation` / `GameAction` / `DecisionTrace` / `StrategyProvider` contracts and `.jsonl.zst` trajectory recording;
   - `hshelm-strategies` (GPL-3.0): Pure-Python heuristic baseline policies (`rule:tempo`, `rule:aggro`, `rule:control`, `rule:midrange`), the Arena statistical draft scorer (`hshelm_strategies.arena` with Bayesian shrinkage & ridge calibration), plus legacy external-source adapter code migrated from upstream `hslegend-arriver` for structural reference.
4. **Log State Machine & Interaction Layer (`packages/hshelm-operator/`, ported from `hslegend-arriver` / `AutoHS`)**: Zero PyTorch / zero `.NET` dependencies; handles `Power.log` / `Decks.log` / `Arena.log` incremental state parsing, card catalog indexing, canonical `GameObservation` adaptation, isolated plugin subprocess transport, and platform viewport geometry—supporting offline log replay and read-only analysis.

---

## Directory Layout

```text
HearthPilot-Client/
├── README.md / README_EN.md           # Bilingual documentation & compliance notice
├── CONTEXT.md                         # Cross-platform runtime packaging notes
├── UPSTREAM.json                      # Upstream baseline commit pins & hslegend-arriver path map
├── .gitmodules                        # HearthPilot Git Submodule declaration
├── Makefile                           # Local test, build, and upstream sync commands
├── LICENSE                            # AGPL-3.0 repository license
├── pyproject.toml / uv.lock           # uv Workspace (Python 3.12) dependency lock
├── assets/                            # Logo & system architecture diagrams
├── docs/                              # Technical guides (CUSTOM_MODELS.md)
├── patches/HearthPilot/               # Ordered *.patch queue for the HearthPilot submodule
│
├── desktop/                           # Electron workbench & portless backend modules
│   ├── main.cjs / preload.cjs         #   Main process, IPC handlers, native file dialogs
│   ├── rpc-bridge.cjs                 #   Portless stdio NDJSON JSON-RPC client bridge
│   ├── bundled-runtime.cjs            #   Embedded Python / .NET 10 / simulator path resolution
│   ├── render-guard.cjs               #   Renderer crash diagnostics & software-rendering fallback
│   ├── match-overlay.cjs              #   Cross-platform read-only decision HUD
│   └── engine/                        #   Modular Python desktop service backend
│       ├── rpc_server.py              #     stdio NDJSON request dispatcher
│       ├── training.py                #     Training, paired evaluation & model registry RPCs
│       ├── arena.py                   #     Arena draft scoring, read-only overlay & experiment RPCs
│       ├── plugins.py                 #     Open SDK external policy lifecycle RPCs
│       ├── settings.py / state.py     #     Configuration, state snapshots & log streaming
│       └── ...                        #     Legacy session adapters migrated from hslegend-arriver
│
├── frontend/                          # React 18 + TypeScript + Ant Design 5 workbench UI
│   ├── src/components/                #   Training center, evaluation reports, read-only HUD & settings
│   └── tests/                         #   Frontend & Electron bridge unit tests
│
├── packages/                          # 5 decoupled uv workspace packages
│   ├── hshelm-protocol/               #   [MIT] Open policy contracts & trajectory recording format
│   ├── hshelm-strategy-template/      #   [MIT] Minimal research policy starter & offline eval script
│   ├── hshelm-sim-pilot/              #   [AGPL-3.0] HearthPilot bridge, .pt2 export, training & eval
│   │   ├── dotnet/                    #     HsHelmSimHost (.NET 10 offline simulation host)
│   │   └── vendor/HearthPilot/        #     [Git Submodule] Upstream AmazingAmbudance/HearthPilot
│   ├── hshelm-operator/               #   [GPL-3.0] Log parser & interaction layer ported from hslegend-arriver
│   └── hshelm-strategies/             #   [GPL-3.0] Heuristic baselines, Arena statistical scorer & migrated adapters
│
├── scripts/                           # Offline replay, export, build & upstream sync utilities
│   ├── replay_pilot.py                #   Offline Power.log replay & policy inference verifier
│   ├── export_portable_model.py       #   PyTorch 2 torch.export zero-source .pt2 packager
│   ├── cuda_runtime.py                #   Isolated Windows CUDA (cu132/cu128/cu124) installer
│   ├── build_runtime.py / smoke_runtime.py / env_bootstrap.py
│   └── apply_patches.py / sync_upstream.py / update_pilot.py / export_sdk_repos.py
│
└── tests/                             # Offline replay & regression test suite
    ├── fixtures/                      #   Offline Power.log state-machine fixtures
    ├── test_training_center.py        #   Training, paired eval, pause/resume & model registry tests
    ├── test_portable_model.py         #   .pt2 export/load & dynamic-shape guard tests
    ├── test_custom_pilot_manager.py   #   Experimental fork import, XML sync & isolation tests
    ├── test_arena_draft.py / test_arena_safety.py # Arena scorer, draft state-machine & safety gate tests
    ├── test_sdk_integration_and_packaging.py # Portless stdio RPC & plugin lifecycle tests
    └── test_macos_port_and_pilot.py / test_bundled_runtime.py / test_upstream_tooling.py ...
```

---

## Common Developer & Upstream Sync Commands

```bash
# Run full Python regression suite + frontend/desktop tests + UI build check
make test

# Check upstream commits for HearthPilot and hslegend-arriver
make upstream-check

# Sync HearthPilot submodule and reapply ordered patches
make sync-pilot

# Dry-run / apply three-way merge from upstream hslegend-arriver via UPSTREAM.json path_map
make sync-arriver-dry
make sync-arriver

# Inspect or switch local experimental checkpoints
uv run python scripts/update_pilot.py status
uv run python scripts/update_pilot.py use /path/to/checkpoint.pt
```

---

## Upstream Attribution & Acknowledgments

This workspace builds upon several open-source community projects. Provenance for each major layer is listed below:

| Upstream Project | Repository | Baseline | Role & Provenance in This Workspace |
| :--- | :--- | :--- | :--- |
| **HearthPilot** | [AmazingAmbudance/HearthPilot](https://github.com/AmazingAmbudance/HearthPilot) | Commit `f417243` · Release `V6` | Core offline neural-search & training foundation (`.NET 10` search service, `AutoStoneNet`, state encoding) |
| **HSLegendArriver (Arriver)** | [donaldyip/hslegend-arriver (Gitee)](https://gitee.com/donaldyip/hslegend-arriver) | Tag `v2026.12.14` · Commit `f55b499` | **Primary upstream source for the ported interaction & adapter layer** (log state machine, post-condition validation, historical adapter architecture) |
| **HSArriver-Moyu** | [tomoe1-1/HSArriver-Moyu](https://github.com/tomoe1-1/HSArriver-Moyu) | Tag `v2026.11.10` · Commit `4a8ced1` | Reference for complex card-event parsing (Old Gods, assembly, Discover, `RESET_GAME` timeline updates) |
| **AutoHS** | [learnerLj/AutoHS](https://github.com/learnerLj/AutoHS)<br/>[Yiyuan-Dong/AutoHS](https://github.com/Yiyuan-Dong/AutoHS) | Commit `3becbf3` | Early state-machine lineage and macOS low-level window/coordinate reference |
| **HdtArenaHelper** | [dokson/HdtArenaHelper](https://github.com/dokson/HdtArenaHelper) | GitHub Main | Reference for weighted Arena draft scoring (Bayesian win-rate shrinkage, mana-curve & synergy nudges, legendary package scoring) and overlay slot alignment |
| **FasterStone / SoloStone** | [KeyStarr/SoloStone](https://github.com/KeyStarr/SoloStone) | Commit `8f58654` | High-speed copy-on-write (CoW) offline rule simulator baseline |
| **SabberStone & HearthDb** | [HearthSim/SabberStone](https://github.com/HearthSim/SabberStone)<br/>[HearthSim/HearthDb](https://github.com/HearthSim/HearthDb) | Commit `1db6e27` | C# offline simulation entity/task models and card metadata foundation |

Many thanks to **AmazingAmbudance**, **Donald-Yip**, **tomoe1-1**, **Yiyuan-Dong**, **learnerLj**, **dokson**, **KeyStarr**, and the **HearthSim community**.

> **Trademarks & Affiliation**: *Hearthstone* and *Blizzard* names, icons, and trademarks belong to Blizzard Entertainment, Inc. or their respective owners. This project is independent and is neither endorsed by nor affiliated with Blizzard Entertainment or NetEase.

---

## License

This repository uses a layered open-source licensing model respecting all upstream copyleft obligations:

- **Open Research Protocol & Template (`packages/hshelm-protocol/`, `packages/hshelm-strategy-template/`)**: **MIT License**;
- **Ported Log-Parsing & Adapter Layers (`packages/hshelm-operator/`, `packages/hshelm-strategies/`)**: **GNU General Public License v3.0 (`GPL-3.0`)**;
- **Offline Simulation & Neural Training Layer (`packages/hshelm-sim-pilot/` / `HearthPilot` / `FasterStone`)**: **GNU Affero General Public License v3.0 (`AGPL-3.0`)**;
- Under Section 13 compatibility between `GPL-3.0` and `AGPL-3.0`, the combined repository is licensed under **[GNU Affero General Public License v3.0 (AGPL-3.0)](LICENSE)**, preserving all upstream copyright notices and license files.
