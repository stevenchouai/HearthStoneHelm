"""Public exports for `hpc-operator`."""

from .paths import (
    resolve_assets_dir,
    resolve_card_rules_path,
    resolve_cards_json_path,
    resolve_project_root,
    resolve_runtime_dir,
    resolve_ui_templates_dir,
)
from .perception.observation_adapter import (
    enumerate_legal_actions,
    game_action_to_proposed_action,
    observation_from_strategy_state,
)
from .runtime.bridge import ProtocolEngineBridge
from .runtime.live_env import HearthstoneLiveEnv, PowerLogLiveObserver
from .runtime.runners import (
    InProcessStrategyRunner,
    MountedPluginRecord,
    PluginRegistryManager,
    RemoteHttpStrategyRunner,
    StrategyRunnerError,
    SubprocessStrategyRunner,
)
from .safe_ports import (
    CHROMIUM_UNSAFE_PORTS,
    is_local_port_free,
    is_safe_browser_port,
    pick_safe_port,
)

__all__ = [
    "CHROMIUM_UNSAFE_PORTS",
    "HearthstoneLiveEnv",
    "InProcessStrategyRunner",
    "MountedPluginRecord",
    "PluginRegistryManager",
    "PowerLogLiveObserver",
    "ProtocolEngineBridge",
    "RemoteHttpStrategyRunner",
    "StrategyRunnerError",
    "SubprocessStrategyRunner",
    "enumerate_legal_actions",
    "game_action_to_proposed_action",
    "is_local_port_free",
    "is_safe_browser_port",
    "observation_from_strategy_state",
    "pick_safe_port",
    "resolve_assets_dir",
    "resolve_card_rules_path",
    "resolve_cards_json_path",
    "resolve_project_root",
    "resolve_runtime_dir",
    "resolve_ui_templates_dir",
]
