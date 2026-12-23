import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  Alert,
  App as AntdApp,
  Button,
  Checkbox,
  Input,
  Modal,
  Popconfirm,
  Progress,
  Segmented,
  Select,
  Space,
  Switch,
  Tag,
  Tooltip,
  Typography,
} from 'antd';
import {
  ArrowsClockwise,
  Brain,
  CheckCircle,
  Copy,
  Crosshair,
  Crown,
  Cube,
  Eye,
  FlagBanner,
  Flame,
  FolderOpen,
  GameController,
  GitBranch,
  MagnifyingGlass,
  Play,
  PlugsConnected,
  Question,
  Robot,
  ShieldWarning,
  Sparkle,
  Stop,
  Sword,
  TerminalWindow,
  Timer,
  Trophy,
  Warning,
} from '@phosphor-icons/react';
import { api, detectHostPlatform, forceStopAutomation } from '../api';
import { AccountLogSettings, battleTagInputId } from './AccountLogSettings';
import { ArenaCockpitPanel, prefetchArenaStatus } from './ArenaCockpitPanel';
import { HearthPilotEngineModal } from './HearthPilotEngineModal';
import { ExternalStrategyModal } from './ExternalStrategyModal';
import { parseLatestStrategy, type matchView } from '../matchView';
import {
  HS_CLASSES,
  inferDeckClass,
  type HearthPilotEndpointInfo,
  type LiveServiceItem,
  type LogEntry,
  type ManagedModelItem,
  type RegionsPreviewResponse,
  type StatusSnapshot,
} from '../types';

const { Text } = Typography;

interface RunCockpitProps {
  connected?: boolean;
  status: StatusSnapshot;
  logs: LogEntry[];
  view: ReturnType<typeof matchView>;
  pilotInfo: HearthPilotEndpointInfo | null;
  onRefreshStatus: () => Promise<void>;
  onRefreshPilot?: () => Promise<void>;
  onClearLocalLogs: () => void;
  onOpenInitPage?: () => void;
  onOpenModelManager?: () => void;
}

function formatDuration(sec: number): string {
  if (!sec || sec <= 0) return '00:00';
  const m = Math.floor(sec / 60);
  const s = Math.floor(sec % 60);
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
}

export const RunCockpit: React.FC<RunCockpitProps> = ({
  connected = true,
  status,
  logs,
  view,
  pilotInfo,
  onRefreshStatus,
  onRefreshPilot,
  onClearLocalLogs,
  onOpenInitPage,
  onOpenModelManager,
}) => {
  const { message } = AntdApp.useApp();
  const [cockpitMode, setCockpitMode] = useState<'ladder' | 'arena'>(() => {
    if (status?.arena?.running || status?.arena?.starting) return 'arena';
    try {
      const saved = sessionStorage.getItem('hs_cockpit_mode_tab');
      if (saved === 'arena' || saved === 'ladder') return saved;
    } catch {
      // ignore
    }
    return 'ladder';
  });
  const handleSelectCockpitMode = (next: 'ladder' | 'arena') => {
    setCockpitMode(next);
    try {
      sessionStorage.setItem('hs_cockpit_mode_tab', next);
    } catch {
      // ignore
    }
  };

  useEffect(() => {
    if (connected) {
      void prefetchArenaStatus();
    }
  }, [connected]);
  const [classFilter, setClassFilter] = useState<string>('ALL');
  const serverKey = status?.strategy?.key || '';
  const pilotSelected = serverKey.startsWith('hearthpilot:');
  const [selectedDeck, setSelectedDeck] = useState(pilotSelected ? serverKey : '');
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const savedPlayerName = status.config?.name?.trim() || '';
  const [playerNameDraft, setPlayerNameDraft] = useState<string | null>(null);
  const playerName = playerNameDraft ?? savedPlayerName;
  const startNameHint = !playerName.trim()
    ? '请先填写并保存战网昵称'
    : playerName.trim() !== savedPlayerName
      ? '请先保存战网昵称'
      : '';
  const advising = Boolean(status?.advising);
  const [copiedDeckCode, setCopiedDeckCode] = useState<boolean>(false);

  const [logCategory, setLogCategory] = useState<'ALL' | 'STRATEGY' | 'EXEC' | 'WARN'>('ALL');
  const [logSearch, setLogSearch] = useState<string>('');
  const [autoScroll, setAutoScroll] = useState<boolean>(true);
  const terminalRef = useRef<HTMLDivElement | null>(null);

  const hostPlatform = useMemo(() => detectHostPlatform(), []);
  const isMac = hostPlatform === 'darwin';
  const isWin = hostPlatform === 'win32';
  const supportsWinAdminPref =
    isWin && typeof window !== 'undefined' && Boolean(window.hsDesktop?.setAlwaysRunAsAdmin);
  const [alwaysRunAsAdmin, setAlwaysRunAsAdmin] = useState<boolean>(() =>
    Boolean(typeof window !== 'undefined' && window.hsDesktop?.initialAlwaysRunAsAdmin)
  );
  const stopHotkeyTag = status?.hotkey_label || 'Ctrl+Q';
  const stopHotkeySpaced = stopHotkeyTag.replace('+', ' + ');
  const supportsBox = Boolean(
    !isMac && status?.strategy_options?.some((item) => item.key === 'hsbox')
  );
  const isExternalSdkKey = (k: string) => k.startsWith('ext:') || k.startsWith('http:');
  const sdkServerSelected = isExternalSdkKey(serverKey);
  const [decisionMode, setDecisionMode] = useState<'box_ocr' | 'box_dom' | 'hearthpilot' | 'sdk'>(
    sdkServerSelected
      ? 'sdk'
      : isMac || pilotSelected
      ? 'hearthpilot'
      : serverKey === 'hsbox' && status?.box_dom?.enabled === false
      ? 'box_ocr'
      : 'box_dom'
  );
  const [selectedSdkKey, setSelectedSdkKey] = useState<string>(
    sdkServerSelected ? serverKey : ''
  );
  const [extModalOpen, setExtModalOpen] = useState<boolean>(false);
  const [regionModalOpen, setRegionModalOpen] = useState(false);
  const [regionLoading, setRegionLoading] = useState(false);
  const [regionPreview, setRegionPreview] = useState<RegionsPreviewResponse | null>(null);
  const [modelModalOpen, setModelModalOpen] = useState(false);
  const [modelListLoading, setModelListLoading] = useState(false);
  const [availableModels, setAvailableModels] = useState<ManagedModelItem[]>([]);
  const [pickedModelId, setPickedModelId] = useState<string>('');
  const [switchingModelBusy, setSwitchingModelBusy] = useState<'apply' | 'revert' | null>(null);
  const [engineModalOpen, setEngineModalOpen] = useState(false);
  const boxSelected = supportsBox && (decisionMode === 'box_ocr' || decisionMode === 'box_dom');
  const boxOcrSelected = boxSelected && decisionMode === 'box_ocr';
  const boxWindowSize = isWin && boxSelected && connected ? status.hs_window_size : null;
  const boxWindowMismatch = boxWindowSize && (boxWindowSize.width !== 1920 || boxWindowSize.height !== 1080);
  const sdkSelected = decisionMode === 'sdk';
  const startStrategy = boxSelected ? 'hsbox' : sdkSelected ? selectedSdkKey : selectedDeck;

  useEffect(() => {
    if (!isMac && serverKey === 'hsbox') {
      setDecisionMode(status?.box_dom?.enabled === false ? 'box_ocr' : 'box_dom');
    } else if (isExternalSdkKey(serverKey)) {
      setSelectedSdkKey(serverKey);
      setDecisionMode('sdk');
    } else if (serverKey.startsWith('hearthpilot:')) {
      setSelectedDeck(serverKey);
      setDecisionMode('hearthpilot');
    } else if (isMac) {
      setDecisionMode('hearthpilot');
    }
  }, [isMac, serverKey, status?.box_dom?.enabled]);

  const strategyOptions = useMemo(() => {
    return (status?.strategy_options || []).filter((o) => o.key.startsWith('hearthpilot:'));
  }, [status?.strategy_options]);

  const sdkStrategyOptions = useMemo(() => {
    return (status?.strategy_options || []).filter((o) => isExternalSdkKey(o.key));
  }, [status?.strategy_options]);

  const currentSdkOption = useMemo(() => {
    return sdkStrategyOptions.find((o) => o.key === selectedSdkKey) || null;
  }, [sdkStrategyOptions, selectedSdkKey]);

  const filteredDecks = useMemo(() => {
    if (classFilter === 'ALL') return strategyOptions;
    return strategyOptions.filter((opt) => inferDeckClass(opt.key).code === classFilter);
  }, [strategyOptions, classFilter]);

  const currentDeckOption = useMemo(() => {
    return strategyOptions.find((o) => o.key === selectedDeck) || null;
  }, [strategyOptions, selectedDeck]);

  const currentDeckCleanName = useMemo(() => {
    if (sdkSelected) {
      return currentSdkOption?.label || selectedSdkKey || '开放 SDK 策略';
    }
    if (!currentDeckOption) return '未选择套牌';
    return currentDeckOption.label.replace(/^HearthPilot\s*·\s*/, '').trim();
  }, [sdkSelected, currentSdkOption, selectedSdkKey, currentDeckOption]);

  const handleSelectDeck = async (nextKey: string) => {
    if (advising) return;
    try {
      const res = await api.saveStrategy(nextKey);
      if (!res.ok) {
        message.error(res.error || '切换策略套牌失败');
      } else {
        if (nextKey === 'hsbox') {
          setDecisionMode(status?.box_dom?.enabled === false ? 'box_ocr' : 'box_dom');
        } else if (isExternalSdkKey(nextKey)) {
          setDecisionMode('sdk');
          setSelectedSdkKey(nextKey);
        } else {
          setDecisionMode('hearthpilot');
          setSelectedDeck(nextKey);
          setCopiedDeckCode(false);
        }
        await onRefreshStatus();
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '切换套牌异常');
    }
  };

  const handleSelectDecisionMode = async (nextMode: 'box_ocr' | 'box_dom' | 'hearthpilot' | 'sdk') => {
    if (isRunning || advising || busyAction) return;
    if (isMac && (nextMode === 'box_ocr' || nextMode === 'box_dom')) return;
    setBusyAction('switch_mode');
    try {
      if (nextMode === 'box_ocr' || nextMode === 'box_dom') {
        const domEnabled = nextMode === 'box_dom';
        const resDom = await api.setBoxDom(domEnabled);
        if (!resDom.ok) {
          message.error(resDom.error || '切换盒子读取模式失败');
          return;
        }
        const resStrat = await api.saveStrategy('hsbox');
        if (!resStrat.ok) {
          message.error(resStrat.error || '切换到盒子模式失败');
          return;
        }
        setDecisionMode(nextMode);
        message.success(
          domEnabled ? '已切换至「盒子 DOM」模式' : '已切换至「盒子 OCR」模式'
        );
        await onRefreshStatus();
      } else if (nextMode === 'sdk') {
        const targetSdk =
          (isExternalSdkKey(selectedSdkKey) &&
          sdkStrategyOptions.some((o) => o.key === selectedSdkKey)
            ? selectedSdkKey
            : '') ||
          sdkStrategyOptions[0]?.key ||
          '';
        if (!targetSdk) {
          setExtModalOpen(true);
          message.info('请先挂载外部策略插件（本地目录 / .zip / 远程 HTTP）');
          return;
        }
        const res = await api.saveStrategy(targetSdk);
        if (!res.ok) {
          message.error(res.error || '切换到外部策略模式失败');
          return;
        }
        setSelectedSdkKey(targetSdk);
        setDecisionMode('sdk');
        message.success('已切换至「外部策略」模式');
        await onRefreshStatus();
      } else {
        setDecisionMode('hearthpilot');
        const targetDeck = selectedDeck || strategyOptions[0]?.key || '';
        if (targetDeck) {
          const res = await api.saveStrategy(targetDeck);
          if (!res.ok) {
            message.error(res.error || '切换到 HearthPilot 模式失败');
            return;
          }
          setSelectedDeck(targetDeck);
          await onRefreshStatus();
        }
        message.success('已切换至「HearthPilot」模式');
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '切换模式异常');
    } finally {
      setBusyAction(null);
    }
  };

  const handleLaunchBox = async () => {
    setBusyAction('launch_box');
    const mode = decisionMode === 'box_dom' ? 'dom' : 'ocr';
    try {
      const res = await api.launchBox(mode, true);
      if (!res.ok) {
        if (res.need_elevation && window.hsDesktop?.relaunchAsAdmin) {
          Modal.confirm({
            title: '需要管理员权限启动炉石盒子',
            content:
              res.error ||
              '网易炉石盒子（HSAng.exe）需要管理员权限启动或重启。是否现在以管理员身份重启 HPC？',
            okText: '以管理员重启',
            cancelText: '暂不提权',
            onOk: () => handleRelaunchAsAdmin(),
          });
        } else {
          message.error(res.error || '启动炉石盒子失败');
        }
      } else {
        message.success(res.message || '炉石盒子已就绪');
      }
      await onRefreshStatus();
    } catch (err) {
      message.error(err instanceof Error ? err.message : '启动炉石盒子异常');
    } finally {
      setBusyAction(null);
    }
  };

  const handleQuitBox = async () => {
    setBusyAction('quit_box');
    try {
      const result = await api.quitBox();
      if (result.ok) message.success(result.message || '炉石盒子已退出');
      else message.error(result.error || '退出炉石盒子失败');
      await onRefreshStatus();
    } catch (error) {
      message.error(error instanceof Error ? error.message : '退出炉石盒子失败');
    } finally {
      setBusyAction(null);
    }
  };

  const handleAlignWindow = async () => {
    setBusyAction('align_window');
    try {
      const res = await api.alignHearthstoneWindow();
      if (!res.ok) {
        message.error(res.error || '调整炉石窗口尺寸失败');
      } else {
        message.success(res.message || '炉石窗口已调整为 1920×1080');
      }
      await onRefreshStatus();
    } catch (err) {
      message.error(err instanceof Error ? err.message : '调整炉石窗口请求异常');
    } finally {
      setBusyAction(null);
    }
  };

  useEffect(() => {
    if (!supportsWinAdminPref) return;
    let cancelled = false;
    void window.hsDesktop
      ?.getUiPreferences?.()
      .then((res) => {
        if (!cancelled && res?.ok && typeof res.alwaysRunAsAdmin === 'boolean') {
          setAlwaysRunAsAdmin(res.alwaysRunAsAdmin);
        }
      })
      .catch(() => {});
    const unsub = window.hsDesktop?.onUiPreferencesChanged?.((prefs) => {
      if (typeof prefs?.alwaysRunAsAdmin === 'boolean') {
        setAlwaysRunAsAdmin(prefs.alwaysRunAsAdmin);
      }
    });
    return () => {
      cancelled = true;
      unsub?.();
    };
  }, [supportsWinAdminPref]);

  const handleToggleAlwaysRunAsAdmin = async (checked: boolean) => {
    if (!window.hsDesktop?.setAlwaysRunAsAdmin) return;
    try {
      const res = await window.hsDesktop.setAlwaysRunAsAdmin(checked);
      if (res?.ok) {
        setAlwaysRunAsAdmin(res.alwaysRunAsAdmin);
        message.success(
          res.alwaysRunAsAdmin
            ? '已开启「始终以管理员身份启动」（可在计划与系统或托盘菜单随时关闭）'
            : '已关闭「始终以管理员身份启动」'
        );
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '保存启动权限设置失败');
    }
  };

  const handleRelaunchAsAdmin = async () => {
    if (!window.hsDesktop?.relaunchAsAdmin) {
      message.info('请右键应用图标，选择「以管理员身份运行」。');
      return;
    }
    const res = await window.hsDesktop.relaunchAsAdmin();
    if (!res.ok && res.error) {
      message.warning(res.error);
    }
  };

  const handleSelectClassFilter = (nextClassCode: string) => {
    if (advising) return;
    setClassFilter(nextClassCode);
    if (nextClassCode !== 'ALL') {
      const classDecks = strategyOptions.filter(
        (opt) => inferDeckClass(opt.key).code === nextClassCode
      );
      if (classDecks.length > 0 && !classDecks.some((opt) => opt.key === selectedDeck)) {
        void handleSelectDeck(classDecks[0].key);
      }
    }
  };

  const handleCopyDeckCode = async () => {
    const code = currentDeckOption?.deck_code?.trim();
    if (!code) {
      message.warning('当前套牌暂无卡组代码');
      return;
    }
    const formatted = `### ${currentDeckCleanName}\n${code}`;
    try {
      await navigator.clipboard.writeText(formatted);
      setCopiedDeckCode(true);
      message.success(`已复制《${currentDeckCleanName}》卡组代码，可直接在炉石「我的收藏 → 新建套牌」导入`);
      window.setTimeout(() => setCopiedDeckCode(false), 2000);
    } catch {
      message.error('复制失败，请手动选中代码复制');
    }
  };

  const executeStart = async () => {
    if (startNameHint) {
      message.warning(startNameHint);
      document.getElementById(battleTagInputId)?.focus();
      return;
    }
    if (!boxSelected && !sdkSelected && !selectedDeck.startsWith('hearthpilot:')) {
      message.warning('请先从列表中选择一套训练卡组');
      return;
    }
    if (sdkSelected && !selectedSdkKey) {
      message.warning('请先选择一套开放 SDK / 外部策略');
      return;
    }
    setBusyAction('start');
    try {
      const res = await api.start(startStrategy);
      if (!res.ok) {
        if (res.need_elevation && window.hsDesktop?.relaunchAsAdmin) {
          Modal.confirm({
            title: '需要按需申请管理员权限',
            content:
              res.error ||
              '检测到《炉石传说》正以管理员身份运行，需要以管理员权限重启 HPC 后才能执行交互适配。是否立即提权重启？',
            okText: '以管理员重启',
            cancelText: '取消',
            onOk: () => handleRelaunchAsAdmin(),
          });
        } else {
          message.error(res.error || '启动 AI 实测失败');
        }
      } else {
        message.success(res.message || `已启动 AI 实测：${currentDeckCleanName}`);
        await onRefreshStatus();
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '启动请求异常');
    } finally {
      setBusyAction(null);
    }
  };

  const handleCalibrateBox = async () => {
    try {
      const res = await api.calibrateBox();
      if (!res.ok) message.error(res.error || '无法打开校准窗口');
      else message.success(res.message || '校准窗口已启动，拖框对齐后按 S 保存');
    } catch (err) {
      message.error(err instanceof Error ? err.message : '无法打开校准窗口');
    }
  };

  const handleCheckRegions = async () => {
    setRegionModalOpen(true);
    setRegionLoading(true);
    try {
      const res = await api.fetchRegions();
      setRegionPreview(res);
      if (!res.ok && res.error) {
        message.error(res.error);
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : '区域校验截图失败';
      setRegionPreview({ ok: false, error: msg });
      message.error(msg);
    } finally {
      setRegionLoading(false);
    }
  };

  const openSwitchModelModal = async () => {
    setModelModalOpen(true);
    setModelListLoading(true);
    try {
      const res = await api.listModels();
      if (res.ok) {
        setAvailableModels(res.models || []);
        const activeId =
          res.active_inference_model?.id ||
          status?.active_inference_model?.id ||
          res.models?.[0]?.id ||
          '';
        setPickedModelId(activeId);
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '加载模型列表失败');
    } finally {
      setModelListLoading(false);
    }
  };

  const handleApplyPickedModel = async () => {
    if (!pickedModelId) return;
    setSwitchingModelBusy('apply');
    try {
      const res = await api.activateModel(pickedModelId);
      if (!res.ok) {
        message.error(res.error || '切换推理模型失败');
        return;
      }
      if (res.synced_strategy) {
        setSelectedDeck(res.synced_strategy);
        setClassFilter('ALL');
        setCopiedDeckCode(false);
      }
      const deckSuffix = res.synced_deck_name ? `，并同步联动套牌「${res.synced_deck_name}」` : '';
      message.success(`已切换当前推理模型为「${res.active_model?.display_name || ''}」${deckSuffix}`);
      setModelModalOpen(false);
      await onRefreshStatus();
      await onRefreshPilot?.();
    } catch (err) {
      message.error(err instanceof Error ? err.message : '切换模型异常');
    } finally {
      setSwitchingModelBusy(null);
    }
  };

  const customEngines = pilotInfo?.custom_engines || [];
  const activeCustomEngine = useMemo(
    () => customEngines.find((e) => e.is_active) || null,
    [customEngines]
  );
  const isCustomEngineActive = Boolean(pilotInfo?.environment?.is_custom_pilot_root);
  const activeEnginePath =
    activeCustomEngine?.root_path ||
    pilotInfo?.config?.pilot_root ||
    pilotInfo?.environment?.pilot_root ||
    '';
  const activeEngineDisplayName = useMemo(() => {
    if (activeCustomEngine?.name) return activeCustomEngine.name;
    if (isCustomEngineActive && activeEnginePath) {
      const normalized = activeEnginePath.replace(/[\\/]+$/, '');
      const parts = normalized.split(/[\\/]/);
      return parts[parts.length - 1] || '自定义实验引擎';
    }
    return '内置官方 HearthPilot';
  }, [activeCustomEngine, isCustomEngineActive, activeEnginePath]);

  const openSwitchEngineModal = () => {
    setEngineModalOpen(true);
    void onRefreshPilot?.();
  };

  const handleOpenPath = async (dirPath: string) => {
    if (!dirPath || !window.hsDesktop?.openPath) return;
    const res = await window.hsDesktop.openPath(dirPath);
    if (!res.ok) {
      message.error(res.error || '打开目录失败');
    }
  };

  const handleRevertOfficialFromModal = async () => {
    setSwitchingModelBusy('revert');
    try {
      const res = await api.revertToOfficialModel();
      if (!res.ok) {
        message.error(res.error || '切回官方权重失败');
        return;
      }
      message.success(`已切回官方推荐权重：${res.active_model?.display_name || ''}`);
      setModelModalOpen(false);
      await onRefreshStatus();
      await onRefreshPilot?.();
    } catch (err) {
      message.error(err instanceof Error ? err.message : '切回官方权重异常');
    } finally {
      setSwitchingModelBusy(null);
    }
  };

  const toggleAdvisor = async () => {
    const advisorStrategy = sdkSelected ? selectedSdkKey : selectedDeck;
    if (
      !advising &&
      (!advisorStrategy || (!sdkSelected && !advisorStrategy.startsWith('hearthpilot:')))
    ) {
      message.warning(
        sdkSelected ? '请先选择一套开放 SDK / 外部策略' : '请先从列表中选择一套训练卡组'
      );
      return;
    }
    setBusyAction('advisor');
    try {
      const result = await api.setAdvisor(!advising, advisorStrategy);
      if (!result.ok) {
        message.error(result.error || '只读推理参考切换失败');
        return;
      }
      message.success(
        result.message || (!advising ? '已开启只读推理参考浮窗，程序不触碰鼠标' : '已关闭只读推理参考')
      );
      await onRefreshStatus();
    } catch (err) {
      message.error(err instanceof Error ? err.message : '只读推理参考切换失败');
    } finally {
      setBusyAction(null);
    }
  };

  const handleStop = async (mode: 'now' | 'after_game' | 'cancel_after_game') => {
    setBusyAction(`stop_${mode}`);
    try {
      if (mode === 'after_game' || mode === 'cancel_after_game') {
        const res = await api.stop(mode);
        if (!res.ok) {
          message.error(res.error || (mode === 'cancel_after_game' ? '取消本局后停止失败' : '停止请求失败'));
        } else {
          message.info(
            res.message ||
              (mode === 'cancel_after_game' ? '已取消本局后停止，AI 实测将继续运行' : '已设置本局结束后停止')
          );
          await onRefreshStatus();
        }
        return;
      }
      const res = await forceStopAutomation({
        onEscalate: () => {
          message.warning('实测线程响应超时，正在强制终止并重启后端引擎…');
        },
      });
      if (!res.ok) {
        message.error(res.error || '停止请求失败');
      } else if (res.forced) {
        message.success(res.message);
        await onRefreshStatus();
      } else {
        message.info(res.message || '已停止 AI 实测');
        await onRefreshStatus();
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '停止请求异常');
    } finally {
      setBusyAction(null);
    }
  };

  const handleConcedeNow = async () => {
    setBusyAction('concede');
    try {
      const res = await api.concedeNow();
      if (!res.ok) {
        message.error(res.error || '结束当局执行失败');
      } else {
        message.success(res.message || '已发送结束当局指令');
        await onRefreshStatus();
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '结束当局指令异常');
    } finally {
      setBusyAction(null);
    }
  };

  const handleEnterBattle = async () => {
    setBusyAction('enter');
    try {
      const res = await api.enterBattle('standard');
      if (!res.ok) {
        message.error(res.error || '进入传统对战失败');
      } else {
        message.success(res.message || '正在引导进入传统对战界面');
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '操作异常');
    } finally {
      setBusyAction(null);
    }
  };

  const handleRestartHS = async () => {
    setBusyAction('restart_hs');
    try {
      const res = await api.restartHearthstone();
      if (!res.ok) {
        message.error(res.error || '重启炉石失败');
      } else {
        message.info(res.message || '已触发炉石客户端重启流程');
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '重启异常');
    } finally {
      setBusyAction(null);
    }
  };

  const plan = view?.plan ?? parseLatestStrategy([]);

  const filteredLogs = useMemo(() => {
    const q = logSearch.trim().toLowerCase();
    return logs.filter((item) => {
      const text = (item.clean || item.msg || item.text || '').trim();
      if (!text || text.startsWith('环境自检')) return false;
      const lvl = (item.eff_level || item.level || 'INFO').toUpperCase();
      if (logCategory === 'STRATEGY') {
        if (!text.includes('[策略推荐]') && !text.includes('[策略换牌]')) return false;
      } else if (logCategory === 'EXEC') {
        if (
          !text.includes('[执行]') &&
          !text.includes('[操作确认]') &&
          !text.includes('[操作失败]') &&
          !text.includes('执行结果：') &&
          !text.includes('[推荐]') &&
          !text.includes('推荐动作') &&
          !text.includes('执行成功') &&
          !text.includes('回合结束')
        ) {
          return false;
        }
      } else if (logCategory === 'WARN') {
        if (lvl !== 'WARN' && lvl !== 'ERROR') return false;
      }
      if (q && !text.toLowerCase().includes(q)) return false;
      return true;
    });
  }, [logs, logCategory, logSearch]);

  const lastFilteredLog = filteredLogs[filteredLogs.length - 1];
  useEffect(() => {
    if (autoScroll && terminalRef.current) {
      terminalRef.current.scrollTop = terminalRef.current.scrollHeight;
    }
  }, [lastFilteredLog, filteredLogs.length, autoScroll]);

  const handleCopyLogs = async () => {
    const content = filteredLogs
      .slice(-200)
      .map((l) => `[${l.t || l.time || '--:--:--'}] [${l.level}] ${l.clean || l.msg || l.text || ''}`)
      .join('\n');
    try {
      await navigator.clipboard.writeText(content);
      message.success('已复制最近 200 条日志到剪贴板');
    } catch {
      message.error('复制失败，请手动选中复制');
    }
  };

  const isRunning = Boolean(status?.running || status?.starting);
  const isActiveMatch = Boolean(view && !view.standby);
  const stageDisplayLabel = advising
    ? view?.phase || '等待对局'
    : isRunning
      ? status?.state_label || '运行中'
      : status?.phase === 'waiting'
        ? '定时待命'
        : '就绪待机';

  const liveWinProb = !isActiveMatch
    ? null
    : !advising && status?.concede_detect?.rate != null
      ? Number(status.concede_detect.rate)
      : plan.winProb != null
        ? plan.winProb
        : null;

  const hsProcessAlive = status?.liveness?.process
    ? status.liveness.process !== 'stopped'
    : Boolean(isRunning && status?.state && status.state !== 'Leave Hearth Stone');

  // Real-time game & service health check: ONLY collect services that are NOT started!
  const unstartedServices = useMemo<LiveServiceItem[]>(() => {
    if (!connected) {
      return [
        {
          key: 'backend',
          label: '本地控制后端',
          running: false,
          detail: '本地后台服务未启动或正在重连',
        },
      ];
    }
    const list: LiveServiceItem[] = [];
    if (Array.isArray(status.live_services)) {
      for (const svc of status.live_services) {
        if ((sdkSelected || boxSelected) && svc.key === 'hearthpilot') continue;
        if (!svc.running) {
          list.push(svc);
        }
      }
    } else {
      if (!hsProcessAlive) {
        list.push({
          key: 'hearthstone',
          label: '《炉石传说》客户端',
          running: false,
          detail: '《炉石传说》未启动',
        });
      }
      if (!sdkSelected && !boxSelected && pilotInfo && !pilotInfo.environment?.ready) {
        list.push({
          key: 'hearthpilot',
          label: 'HearthPilot 推理引擎',
          running: false,
          detail: '推理引擎未就绪',
        });
      }
    }
    if (hostPlatform === 'darwin' && status.permissions) {
      if (!status.permissions.accessibility) {
        list.push({
          key: 'perm_ax',
          label: 'macOS 辅助功能权限',
          running: false,
          detail: '未授权辅助功能',
        });
      }
      if (!status.permissions.screen) {
        list.push({
          key: 'perm_screen',
          label: 'macOS 屏幕录制权限',
          running: false,
          detail: '未授权屏幕录制',
        });
      }
    }
    return list;
  }, [connected, status, hsProcessAlive, pilotInfo, hostPlatform, sdkSelected, boxSelected]);

  const arenaRunning = Boolean(status?.arena?.running || status?.arena?.starting);

  return (
    <div>
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          gap: 8,
          padding: '7px 12px',
          marginBottom: 12,
          borderRadius: 10,
          background: 'var(--hs-card-elevated)',
          border: '1px solid var(--hs-shell-ring)',
          fontSize: 12,
          color: 'var(--hs-text-secondary)',
          lineHeight: 1.5,
        }}
      >
        <ShieldWarning size={15} weight="fill" style={{ color: '#f59e0b', flexShrink: 0 }} />
        <span>
          <Text strong style={{ fontSize: 12 }}>技术学习声明：</Text>
          作者出于学习 AI、机器学习与 Electron 桌面技术构建本项目；操作层完全基于前人开源项目（作者未自行生产操作层代码）；永久免费开源，
          <Text strong style={{ fontSize: 12 }}>绝不接受任何金钱、付费或赞赏</Text>。
        </span>
      </div>
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          flexWrap: 'wrap',
          gap: 10,
          marginBottom: 14,
        }}
      >
        <Segmented
          size="large"
          value={cockpitMode}
          onChange={(v) => handleSelectCockpitMode(v as 'ladder' | 'arena')}
          options={[
            {
              value: 'ladder',
              label: (
                <Space size={7} style={{ padding: '2px 6px' }}>
                  <Sword size={15} weight={cockpitMode === 'ladder' ? 'fill' : 'duotone'} />
                  <span style={{ fontWeight: 700 }}>天梯</span>
                  {(isRunning || advising) && (
                    <Tag bordered={false} color="success" style={{ margin: 0, fontSize: 11, lineHeight: '18px' }}>
                      {advising ? '只读中' : '运行中'}
                    </Tag>
                  )}
                </Space>
              ),
            },
            {
              value: 'arena',
              label: (
                <Space size={7} style={{ padding: '2px 6px' }}>
                  <Crown size={15} weight={cockpitMode === 'arena' ? 'fill' : 'duotone'} />
                  <span style={{ fontWeight: 700 }}>竞技场</span>
                  {arenaRunning && (
                    <Tag bordered={false} color="success" style={{ margin: 0, fontSize: 11, lineHeight: '18px' }}>
                      {status?.arena?.advising_only ? '选牌助手' : '运行中'}
                    </Tag>
                  )}
                </Space>
              ),
            },
          ]}
        />
        <Text type="secondary" style={{ fontSize: 12 }}>
          {cockpitMode === 'arena'
            ? isWin
              ? '普通竞技场选牌评估、只读选牌助手与 AI 实测（对局实测支持网易炉石盒子 DOM）'
              : '普通竞技场选牌评估与只读选牌助手（macOS 使用 HSReplay 公开数据）'
            : 'HearthPilot / 外部适配器 / 开放 SDK 实景 AI 评测与只读推理参考'}
        </Text>
      </div>

      {cockpitMode === 'arena' ? (
        <ArenaCockpitPanel
          connected={connected}
          status={status}
          logs={logs}
          onRefreshStatus={onRefreshStatus}
          onClearLocalLogs={onClearLocalLogs}
          onOpenInitPage={onOpenInitPage}
        />
      ) : (
        <>
      {isWin && status && status.is_admin === false && (status.hs_elevated === true || boxSelected) && (
        <Alert
          type="warning"
          showIcon
          style={{ marginBottom: 14, borderRadius: 12 }}
          message={
            status.hs_elevated === true
              ? '检测到《炉石传说》正以管理员身份运行'
              : '盒子模式建议按需提权以兼容炉石盒子管理员悬浮层'
          }
          description={
            status.hs_elevated === true
              ? '受 Windows UIPI 保护限制，标准权限无法向管理员权限游戏窗口传递鼠标交互，请按需提权后启动。'
              : '网易炉石盒子（HSAng.exe）以管理员权限运行，其悬浮层可能拦截标准权限交互事件；点击右侧按钮按需以管理员身份重启即可正常调试。'
          }
          action={
            <Space direction="vertical" size={6} align="end">
              <Button size="small" type="primary" onClick={() => void handleRelaunchAsAdmin()}>
                以管理员重启
              </Button>
              {supportsWinAdminPref && (
                <Checkbox
                  checked={alwaysRunAsAdmin}
                  onChange={(e) => void handleToggleAlwaysRunAsAdmin(e.target.checked)}
                  style={{ fontSize: 12 }}
                >
                  始终以管理员启动
                </Checkbox>
              )}
            </Space>
          }
        />
      )}

      {isWin && status && status.is_admin === false && status.hs_elevated !== true && !boxSelected && (
        <Alert
          type="info"
          showIcon
          closable
          style={{ marginBottom: 14, borderRadius: 12 }}
          message="当前以标准权限运行（启动免 UAC 弹窗）"
          description="常规训练、离线评测、只读参考及标准权限下的 HearthPilot AI 实测均可直接使用；使用管理员权限客户端或外部适配器时将按需提权。"
          action={
            <Space direction="vertical" size={6} align="end">
              <Button size="small" onClick={() => void handleRelaunchAsAdmin()}>
                切换管理员权限
              </Button>
              {supportsWinAdminPref && (
                <Checkbox
                  checked={alwaysRunAsAdmin}
                  onChange={(e) => void handleToggleAlwaysRunAsAdmin(e.target.checked)}
                  style={{ fontSize: 12 }}
                >
                  始终以管理员启动
                </Checkbox>
              )}
            </Space>
          }
        />
      )}

      <div className="hs-cockpit-overview">
        <div className="hs-telemetry-strip">
          <div className="hs-telemetry-grid">
            <div className="hs-telemetry-cell">
              <div
                className="hs-telemetry-badge"
                style={{
                  background: advising
                    ? 'var(--hs-emerald-soft)'
                    : isRunning
                      ? 'var(--hs-accent-soft)'
                      : 'var(--hs-card-elevated)',
                  color: advising
                    ? 'var(--hs-emerald)'
                    : isRunning
                      ? 'var(--hs-accent)'
                      : 'var(--hs-text-muted)',
                  border: '1px solid var(--hs-shell-ring)',
                }}
              >
                {advising ? <Eye size={20} weight="duotone" /> : <Crosshair size={20} weight="duotone" />}
              </div>
              <div style={{ minWidth: 0, flex: 1 }}>
                <div className="hs-eyebrow">当前阶段与用时</div>
                <div className="hs-metric-value" style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                  <span>{stageDisplayLabel}</span>
                  {isActiveMatch && (
                    <Tag color={advising ? 'success' : 'processing'} bordered={false} style={{ margin: 0, fontSize: 11.5 }}>
                      T{view?.turn ?? '-'}
                    </Tag>
                  )}
                </div>
                <div style={{ marginTop: 3, fontSize: 12, color: 'var(--hs-text-secondary)' }}>
                  用时 <Text code style={{ fontSize: 11.5 }}>{formatDuration(isActiveMatch ? (status?.game_elapsed_sec || 0) : 0)}</Text>
                  {advising ? ' · 只读推理参考' : status?.human_like?.enabled ? ' · 平滑节拍已启用' : ' · 标准直驱'}
                </div>
              </div>
            </div>

            <div className="hs-telemetry-cell">
              <div
                className="hs-telemetry-badge"
                style={{
                  background: 'rgba(245, 158, 11, 0.1)',
                  color: '#d97706',
                  border: '1px solid rgba(245, 158, 11, 0.2)',
                }}
              >
                <Trophy size={20} weight="duotone" />
              </div>
              <div style={{ minWidth: 0, flex: 1 }}>
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6 }}>
                  <div className="hs-eyebrow">实测统计与胜率</div>
                  {(status?.total_games ?? 0) > 0 && (
                    <Popconfirm
                      title="清零实测统计？"
                      description="将重置跨停机累计的胜场、总场数与胜率，不影响历史日志。"
                      okText="清零"
                      cancelText="取消"
                      onConfirm={async () => {
                        try {
                          const res = await api.resetCumulativeStats();
                          if (res.ok) {
                            message.success('实测统计已清零');
                            await onRefreshStatus();
                          } else {
                            message.error(res.error || '清零失败');
                          }
                        } catch (err) {
                          message.error(err instanceof Error ? err.message : '清零请求失败');
                        }
                      }}
                    >
                      <Button
                        type="text"
                        size="small"
                        style={{
                          padding: '0 4px',
                          height: 20,
                          fontSize: 11.5,
                          color: 'var(--hs-text-muted)',
                        }}
                      >
                        清零
                      </Button>
                    </Popconfirm>
                  )}
                </div>
                <div className="hs-metric-value">
                  {status?.total_wins ?? status?.wins ?? 0} 胜 / {status?.total_games ?? status?.games ?? 0} 场
                  <span
                    style={{
                      fontSize: 14,
                      fontWeight: 600,
                      marginLeft: 8,
                      color:
                        (status?.total_win_rate ?? status?.win_rate ?? 0) >= 50
                          ? 'var(--hs-emerald)'
                          : 'var(--hs-text-muted)',
                    }}
                  >
                    {(status?.total_games ?? status?.games ?? 0)
                      ? `${status?.total_games != null ? status.total_win_rate : status?.win_rate}%`
                      : '--'}
                  </span>
                </div>
                <div style={{ marginTop: 3, fontSize: 12, color: 'var(--hs-text-secondary)' }}>
                  本次：{status?.wins ?? 0} 胜 / {status?.games ?? 0} 场
                  {status?.games ? ` (${status.win_rate}%)` : ''}
                  {' · '}
                  早停结束 {status?.total_concede_count ?? status?.concede_count ?? 0} 场
                </div>
              </div>
            </div>

            <div className="hs-telemetry-cell">
              <div
                className="hs-telemetry-badge"
                style={{
                  background: 'var(--hs-accent-soft)',
                  color: 'var(--hs-accent)',
                  border: '1px solid var(--hs-shell-ring)',
                }}
              >
                <Brain size={20} weight="duotone" />
              </div>
              <div style={{ minWidth: 0, flex: 1 }}>
                <div className="hs-eyebrow">AI 实时局面胜率</div>
                <div className="hs-metric-value" style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                  <span>{liveWinProb != null ? `${liveWinProb.toFixed(1)}%` : '--'}</span>
                  {isActiveMatch && plan.lethal && (
                    <Tag color="error" bordered={false} style={{ margin: 0, fontWeight: 700, fontSize: 11.5 }}>
                      <Flame size={12} weight="fill" style={{ marginRight: 3 }} />
                      发现斩杀线
                    </Tag>
                  )}
                </div>
                <div style={{ marginTop: 3, fontSize: 12, color: 'var(--hs-text-secondary)' }}>
                  {status?.concede?.enabled
                    ? `低胜率早停 < ${status.concede.threshold}%（连低 ${status.concede_detect?.streak ?? 0}/${status.concede.rounds}）`
                    : 'AI 低胜率早停未开启'}
                </div>
              </div>
            </div>
          </div>
        </div>
        <div className="hs-action-dock">
          <div>
            <div
              style={{
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'space-between',
                marginBottom: 10,
              }}
            >
              <span className="hs-eyebrow">
                {advising ? (
                  <>
                    <Eye size={14} weight="fill" style={{ color: 'var(--hs-emerald)' }} />
                    <span style={{ color: 'var(--hs-emerald)' }}>只读推理参考模式运行中</span>
                  </>
                ) : isRunning ? (
                  <>
                    <Robot size={14} weight="fill" style={{ color: 'var(--hs-accent)' }} />
                    <span style={{ color: 'var(--hs-accent)' }}>AI 实测运行中</span>
                  </>
                ) : (
                  <span>选择评测模式（AI 实测 / 只读推理参考）</span>
                )}
              </span>
              {status?.schedule_start && (
                <Tag color="processing" bordered={false} style={{ margin: 0, borderRadius: 999, fontSize: 11 }}>
                  定时 {status.schedule_start.slice(11, 16)}
                </Tag>
              )}
            </div>

            {!isRunning ? (
              <div className="hs-mode-btn-row">
                <button
                  type="button"
                  className="hs-mode-cta is-auto"
                  disabled={Boolean(startNameHint) || !startStrategy || advising || arenaRunning || Boolean(busyAction) || !connected}
                  aria-describedby={startNameHint ? 'cockpit-start-name-hint' : undefined}
                  onClick={() => void executeStart()}
                >
                  <span className="hs-mode-icon">
                    <Play size={18} weight="fill" />
                  </span>
                  <span>
                    <span className="hs-mode-title">
                      {busyAction === 'start' ? '启动中…' : '开始 AI 实测'}
                    </span>
                    <span className="hs-mode-sub">
                      {arenaRunning ? '竞技场实测运行中' : '调用上游适配层进行实景验证'}
                    </span>
                  </span>
                </button>

                {!boxSelected && <button
                  type="button"
                  className={`hs-mode-cta is-hint ${advising ? 'is-active' : ''}`}
                  disabled={(!(sdkSelected ? selectedSdkKey : selectedDeck) && !advising) || arenaRunning || busyAction === 'start' || !connected}
                  onClick={() => void toggleAdvisor()}
                >
                  <span className="hs-mode-icon">
                    {advising ? <Stop size={18} weight="fill" /> : <Sparkle size={18} weight="fill" />}
                  </span>
                  <span>
                    <span className="hs-mode-title">
                      {busyAction === 'advisor'
                        ? '切换中…'
                        : advising
                          ? '关闭推理参考'
                          : '只读推理参考'}
                    </span>
                    <span className="hs-mode-sub">
                      {arenaRunning ? '竞技场实测运行中' : advising ? '浮窗运行中 · 点击关闭' : '仅展示模型建议 · 不交互'}
                    </span>
                  </span>
                </button>}
              </div>
            ) : (
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 10 }}>
                <Button
                  danger
                  type="primary"
                  size="large"
                  loading={busyAction === 'stop_now'}
                  icon={<Stop size={17} weight="fill" />}
                  onClick={() => handleStop('now')}
                  style={{ flex: 1, height: 48, fontWeight: 700, borderRadius: 11 }}
                >
                  停止 AI 实测
                </Button>
                <Button
                  size="large"
                  type={status?.stop_after_game ? 'primary' : 'default'}
                  ghost={status?.stop_after_game}
                  loading={busyAction === 'stop_after_game' || busyAction === 'stop_cancel_after_game'}
                  icon={<Timer size={17} weight="duotone" />}
                  onClick={() => handleStop(status?.stop_after_game ? 'cancel_after_game' : 'after_game')}
                  style={{ height: 48, borderRadius: 11, fontWeight: 600 }}
                >
                  {status?.stop_after_game ? '取消本局停止' : '本局后停止'}
                </Button>
              </div>
            )}
            {!isRunning && startNameHint && (
              <Button
                id="cockpit-start-name-hint"
                className="hs-start-name-hint"
                type="link"
                size="small"
                onClick={() => document.getElementById(battleTagInputId)?.focus()}
              >
                {startNameHint}
              </Button>
            )}
          </div>

          {advising ? (
            <div
              style={{
                padding: '9px 12px',
                borderRadius: 10,
                background: 'var(--hs-emerald-soft)',
                border: '1px solid var(--hs-emerald-border)',
                fontSize: 12,
                color: 'var(--hs-text-secondary)',
                display: 'flex',
                alignItems: 'center',
                gap: 8,
              }}
            >
              <Eye size={15} weight="duotone" style={{ color: 'var(--hs-emerald)', flexShrink: 0 }} />
              <span>只读推理参考已就绪：进入炉石对局后左上角将展示推理浮窗，程序不会触碰鼠标。</span>
            </div>
          ) : (
            <div className="hs-utility-strip">
              <Tooltip title="仅拉起炉石并进入「传统对战 → 选择套牌」后停住，不会启动 AI 实测">
                <Button
                  size="small"
                  loading={busyAction === 'enter' || Boolean(status?.enter_battle?.running)}
                  disabled={isRunning || arenaRunning || Boolean(status?.restart_hs?.running)}
                  icon={<GameController size={14} weight="duotone" />}
                  onClick={handleEnterBattle}
                  style={{ borderRadius: 8 }}
                >
                  {status?.enter_battle?.running ? '引导进传统对战中…' : '进入传统对战'}
                </Button>
              </Tooltip>
              <Popconfirm
                title="确认重启炉石传说客户端？"
                description="会关闭炉石并清空日志后重新拉起至主界面，重启后保持待机，不会启动 AI 实测。"
                okText="重启炉石"
                cancelText="取消"
                onConfirm={handleRestartHS}
              >
                <Tooltip title="重启炉石并回到主界面待机，不会启动 AI 实测">
                  <Button
                    size="small"
                    loading={busyAction === 'restart_hs' || Boolean(status?.restart_hs?.running)}
                    disabled={arenaRunning || Boolean(status?.enter_battle?.running)}
                    icon={<ArrowsClockwise size={14} />}
                    style={{ borderRadius: 8 }}
                  >
                    {status?.restart_hs?.running ? '重启炉石中…' : '重启炉石'}
                  </Button>
                </Tooltip>
              </Popconfirm>
              <Popconfirm
                title="确认提前结束当前对局？"
                okText="确认结束"
                okButtonProps={{ danger: true }}
                cancelText="取消"
                onConfirm={handleConcedeNow}
              >
                <Button
                  size="small"
                  loading={busyAction === 'concede'}
                  disabled={arenaRunning}
                  icon={<FlagBanner size={14} weight="duotone" />}
                  style={{ borderRadius: 8 }}
                >
                  结束当局
                </Button>
              </Popconfirm>
            </div>
          )}
          {!advising && !isRunning && (status?.enter_battle?.running || status?.restart_hs?.running) && (
            <Alert
              type="info"
              showIcon
              style={{ marginTop: 10, borderRadius: 10 }}
              message={
                status?.restart_hs?.running
                  ? '正在重启炉石客户端（到达主界面后停住，不会启动 AI 实测）'
                  : '正在引导进入传统对战（到达选择套牌页后停住，不会启动 AI 实测）'
              }
              action={
                <Button
                  size="small"
                  danger
                  onClick={async () => {
                    try {
                      const res = await api.cancelAll();
                      message.info(res.message || '已取消当前引导操作');
                      await onRefreshStatus();
                    } catch (err) {
                      message.error(err instanceof Error ? err.message : '取消失败');
                    }
                  }}
                >
                  取消
                </Button>
              }
            />
          )}
        </div>
      </div>

      <div className="hs-cockpit-settings">
        <div className="hs-bezel">
          <div className="hs-bezel-inner">
            <div
              style={{
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'space-between',
                gap: 10,
                marginBottom: 12,
                flexWrap: 'wrap',
              }}
            >
              <div className="hs-eyebrow" style={{ marginBottom: 0 }}>
                <Brain size={14} weight="bold" style={{ color: 'var(--hs-accent)' }} />
                <span>决策模式</span>
              </div>
              <Space size={8} wrap>
                <Select
                  aria-label="决策模式"
                  value={decisionMode}
                  disabled={isRunning || advising || Boolean(busyAction)}
                  style={{ minWidth: 210, maxWidth: 260 }}
                  options={[
                    { value: 'box_dom', label: '盒子 DOM', disabled: isMac },
                    { value: 'box_ocr', label: '盒子 OCR', disabled: isMac },
                    { value: 'hearthpilot', label: 'HearthPilot' },
                    ...(sdkStrategyOptions.length > 0 || decisionMode === 'sdk'
                      ? [{ value: 'sdk', label: '外部策略 (SDK)' }]
                      : []),
                  ]}
                  onChange={(value) =>
                    void handleSelectDecisionMode(
                      value as 'box_ocr' | 'box_dom' | 'hearthpilot' | 'sdk'
                    )
                  }
                />
              </Space>
            </div>

            {sdkSelected ? (
              <div
                  style={{
                    padding: '14px 16px',
                    borderRadius: 12,
                    background: 'var(--hs-card-elevated)',
                    border: '1px solid var(--hs-shell-ring)',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: 10,
                  }}
                >
                  <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
                    <Space size={8}>
                      <Text strong style={{ fontSize: 13 }}>当前外部策略</Text>
                      <Tag bordered={false} color="processing" style={{ margin: 0 }}>
                        子进程 / HTTP 隔离
                      </Tag>
                    </Space>
                    <Button
                      size="small"
                      icon={<PlugsConnected size={13} weight="bold" />}
                      onClick={() => setExtModalOpen(true)}
                    >
                      管理插件
                    </Button>
                  </div>
                  {sdkStrategyOptions.length > 0 ? (
                    <Select
                      style={{ width: '100%' }}
                      disabled={isRunning || advising}
                      value={selectedSdkKey || undefined}
                      placeholder="选择已挂载的外部策略"
                      options={sdkStrategyOptions.map((o) => ({ value: o.key, label: o.label }))}
                      onChange={(k) => void handleSelectDeck(k)}
                    />
                  ) : (
                    <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10 }}>
                      <Text type="secondary" style={{ fontSize: 12.5 }}>
                        当前未挂载任何外部策略插件，可点击右侧导入或切回 HearthPilot。
                      </Text>
                      <Button size="small" onClick={() => setExtModalOpen(true)}>
                        去挂载
                      </Button>
                    </div>
                  )}
                </div>
              ) : boxSelected ? (
                <div
                  style={{
                    padding: '14px 16px',
                    borderRadius: 12,
                    background: 'var(--hs-card-elevated)',
                    border: '1px solid var(--hs-shell-ring)',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: 12,
                  }}
                >
                  <div
                    style={{
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'space-between',
                      flexWrap: 'wrap',
                      gap: 8,
                    }}
                  >
                    <Space size={6} wrap>
                      <Tag
                        bordered={false}
                        color={status?.box_status?.running ? 'success' : 'warning'}
                        style={{ margin: 0 }}
                      >
                        {status?.box_status?.running ? '炉石盒子已运行' : '炉石盒子未启动'}
                      </Tag>
                      {decisionMode === 'box_dom' && (
                        <Tag
                          bordered={false}
                          color={status?.box_status?.cdp_ready ? 'success' : 'processing'}
                          style={{ margin: 0 }}
                        >
                          {status?.box_status?.cdp_ready
                            ? 'DOM 通道已就绪'
                            : 'DOM 通道未监听'}
                        </Tag>
                      )}
                    </Space>
                    <Text type="secondary" style={{ fontSize: 12 }}>
                      {boxOcrSelected
                        ? '纯 OCR 面板识别'
                        : status.box_dom?.ocr_fallback === false
                          ? 'DOM 直读'
                          : 'DOM 直读（支持 OCR 回退）'}
                    </Text>
                  </div>

                  <Space wrap size={8}>
                    <Button
                      type="primary"
                      icon={<Play size={14} weight="fill" />}
                      loading={busyAction === 'launch_box'}
                      disabled={!connected || isRunning || advising || Boolean(busyAction)}
                      onClick={() => void handleLaunchBox()}
                    >
                      启动盒子
                    </Button>
                    <Space size={4} align="center">
                      <Popconfirm
                        title="完全退出炉石盒子？"
                        description="会结束炉石盒子并清理属于该安装的残留进程。"
                        okText="退出盒子"
                        cancelText="取消"
                        okButtonProps={{ danger: true }}
                        onConfirm={handleQuitBox}
                      >
                        <Button
                          danger
                          icon={<Stop size={14} />}
                          loading={busyAction === 'quit_box'}
                          disabled={!connected || isRunning || advising || Boolean(busyAction)}
                        >
                          退出盒子
                        </Button>
                      </Popconfirm>
                      <Tooltip title="如果盒子一直卡死或启动不了，请先点击「退出盒子」清理残留进程，再重新启动。">
                        <span
                          role="img"
                          aria-label="退出盒子说明"
                          style={{
                            display: 'inline-flex',
                            alignItems: 'center',
                            color: 'var(--hs-text-muted)',
                            cursor: 'help',
                            padding: '0 2px',
                          }}
                        >
                          <Question size={15} />
                        </span>
                      </Tooltip>
                    </Space>
                    {boxOcrSelected && (
                      <>
                        <Button
                          disabled={isRunning || advising || Boolean(busyAction)}
                          onClick={() => void handleCalibrateBox()}
                        >
                          校准推荐区域
                        </Button>
                        <Button
                          icon={<Crosshair size={14} />}
                          loading={regionLoading}
                          disabled={Boolean(busyAction)}
                          onClick={() => void handleCheckRegions()}
                        >
                          校验区域
                        </Button>
                      </>
                    )}
                  </Space>

                  {boxWindowMismatch && (
                    <Alert
                      className="hs-box-window-warning"
                      showIcon
                      type="warning"
                      message={`炉石窗口当前为 ${boxWindowSize.width}×${boxWindowSize.height}，建议使用 1920×1080。`}
                      action={
                        <Button
                          size="small"
                          loading={busyAction === 'align_window'}
                          disabled={isRunning || advising || Boolean(busyAction)}
                          onClick={() => void handleAlignWindow()}
                        >
                          调整为 1920×1080
                        </Button>
                      }
                    />
                  )}

                  <Text type="secondary" style={{ fontSize: 12 }}>
                    {boxOcrSelected
                      ? '启动盒子后，校准推荐区域并校验识别范围；若盒子卡死或启动不了，可先点「退出盒子」再重启。'
                      : '启动盒子后，直接读取盒子的出牌推荐；若盒子卡死或启动不了，可先点「退出盒子」再重启。'}
                  </Text>
                </div>
              ) : (
              <fieldset disabled={advising} style={{ border: 0, margin: 0, padding: 0, minWidth: 0 }}>
                <div className="hs-inference-bar" style={{ marginBottom: 8 }}>
                  <Space size={8} wrap>
                    <GitBranch size={15} weight="duotone" style={{ color: 'var(--hs-accent)' }} />
                    <Text type="secondary" style={{ fontSize: 12 }}>
                      当前引擎源码
                    </Text>
                    <Text strong style={{ fontSize: 13 }}>
                      {activeEngineDisplayName}
                    </Text>
                    <Tag
                      bordered={false}
                      color={isCustomEngineActive ? 'purple' : 'blue'}
                      style={{ margin: 0, fontSize: 11 }}
                    >
                      {isCustomEngineActive ? '自定义实验引擎' : '内置官方引擎'}
                    </Tag>
                  </Space>
                  <Space size={6}>
                    {window.hsDesktop?.openPath && activeEnginePath && (
                      <Tooltip title={`打开目录：${activeEnginePath}`}>
                        <Button
                          size="small"
                          icon={<FolderOpen size={13} />}
                          onClick={() => void handleOpenPath(activeEnginePath)}
                          style={{ borderRadius: 8 }}
                        />
                      </Tooltip>
                    )}
                    <Button
                      size="small"
                      disabled={isRunning || Boolean(busyAction)}
                      onClick={openSwitchEngineModal}
                      style={{ borderRadius: 8, fontWeight: 600, fontSize: 12 }}
                    >
                      切换引擎
                    </Button>
                  </Space>
                </div>

                <div className="hs-inference-bar">
                  <Space size={8} wrap>
                    <Cube size={15} weight="duotone" style={{ color: 'var(--hs-accent)' }} />
                    <Text type="secondary" style={{ fontSize: 12 }}>
                      当前推理模型
                    </Text>
                    <Text strong style={{ fontSize: 13 }}>
                      {status?.active_inference_model?.display_name ||
                        pilotInfo?.config?.checkpoint ||
                        '官方 HearthPilot R12a'}
                    </Text>
                    <Tag
                      bordered={false}
                      color={
                        status?.active_inference_model?.source === 'official' ||
                        !status?.active_inference_model
                          ? 'processing'
                          : 'success'
                      }
                      style={{ margin: 0, fontSize: 11 }}
                    >
                      {status?.active_inference_model?.source_label || '官方模型'}
                    </Tag>
                  </Space>
                  <Button
                    size="small"
                    disabled={Boolean(busyAction)}
                    onClick={() => void openSwitchModelModal()}
                    style={{ borderRadius: 8, fontWeight: 600, fontSize: 12 }}
                  >
                    切换模型
                  </Button>
                </div>

                <div
                  style={{
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'space-between',
                    marginBottom: 10,
                    gap: 8,
                  }}
                >
                  <div className="hs-eyebrow">
                    <Sword size={14} weight="bold" style={{ color: 'var(--hs-accent)' }} />
                    <span>训练套牌选择</span>
                  </div>
                  <Text type="secondary" style={{ fontSize: 12 }}>
                    内置 {strategyOptions.length || 52} 套 HearthPilot 模型
                  </Text>
                </div>

                <div className="hs-class-chips">
                  <button
                    type="button"
                    disabled={advising}
                    className={`hs-class-chip ${classFilter === 'ALL' ? 'active' : ''}`}
                    onClick={() => handleSelectClassFilter('ALL')}
                  >
                    全部 ({strategyOptions.length})
                  </button>
                  {HS_CLASSES.map((cls) => {
                    const count = strategyOptions.filter(
                      (o) => inferDeckClass(o.key).code === cls.code
                    ).length;
                    if (count === 0) return null;
                    return (
                      <button
                        key={cls.code}
                        type="button"
                        disabled={advising}
                        className={`hs-class-chip ${classFilter === cls.code ? 'active' : ''}`}
                        onClick={() => handleSelectClassFilter(cls.code)}
                      >
                        <span className="hs-class-dot" style={{ backgroundColor: cls.color }} />
                        <span>{cls.name}</span>
                        <span style={{ opacity: 0.65, fontSize: 11 }}>{count}</span>
                      </button>
                    );
                  })}
                </div>

                {classFilter !== 'ALL' && filteredDecks.length > 0 && (
                  <div className="hs-class-chips" style={{ marginBottom: 10 }}>
                    {filteredDecks.map((opt) => {
                      const clean = opt.label.replace(/^HearthPilot\s*·\s*/, '').trim();
                      const isSel = selectedDeck === opt.key;
                      return (
                        <button
                          key={opt.key}
                          type="button"
                          disabled={advising}
                          className={`hs-class-chip ${isSel ? 'active' : ''}`}
                          onClick={() => handleSelectDeck(opt.key)}
                        >
                          {clean}
                        </button>
                      );
                    })}
                  </div>
                )}

                <Select
                  disabled={advising}
                  showSearch
                  size="large"
                  style={{ width: '100%' }}
                  placeholder="搜索或选择你在游戏内正在使用的训练卡组（例如：打脸法、随从克苏恩萨、傻龙战）"
                  value={selectedDeck || undefined}
                  onChange={handleSelectDeck}
                  optionFilterProp="label"
                  filterOption={(input, option) =>
                    String(option?.searchText || '')
                      .toLowerCase()
                      .includes(input.toLowerCase())
                  }
                  options={filteredDecks.map((opt) => {
                    const cls = inferDeckClass(opt.key);
                    const clean = opt.label.replace(/^HearthPilot\s*·\s*/, '').trim();
                    return {
                      value: opt.key,
                      searchText: `${clean} ${cls.name} ${opt.key}`,
                      label: (
                        <Space size={8}>
                          <Tag
                            bordered={false}
                            style={{
                              margin: 0,
                              backgroundColor: `${cls.color}1c`,
                              color: cls.color,
                              fontWeight: 600,
                              fontSize: 12,
                            }}
                          >
                            {cls.name}
                          </Tag>
                          <span style={{ fontWeight: 600 }}>{clean}</span>
                        </Space>
                      ),
                    };
                  })}
                />

                {currentDeckOption?.deck_code && (
                  <div className="hs-deck-code-bar">
                    <Tag
                      bordered={false}
                      color="processing"
                      style={{ margin: 0, fontWeight: 600, fontSize: 11, borderRadius: 6, flexShrink: 0 }}
                    >
                      卡组代码
                    </Tag>
                    <Text
                      style={{
                        flex: 1,
                        minWidth: 0,
                        fontFamily: 'var(--hs-font-mono)',
                        fontSize: 11.5,
                        color: 'var(--hs-text-secondary)',
                        userSelect: 'all',
                      }}
                      ellipsis={{ tooltip: currentDeckOption.deck_code }}
                    >
                      {currentDeckOption.deck_code}
                    </Text>
                    <Button
                      size="small"
                      type={copiedDeckCode ? 'primary' : 'default'}
                      ghost={copiedDeckCode}
                      icon={
                        copiedDeckCode ? (
                          <CheckCircle size={13} weight="fill" />
                        ) : (
                          <Copy size={13} />
                        )
                      }
                      onClick={() => void handleCopyDeckCode()}
                      style={{ flexShrink: 0, borderRadius: 7, fontWeight: 600, fontSize: 11.5 }}
                    >
                      {copiedDeckCode ? '已复制' : '复制'}
                    </Button>
                  </div>
                )}
              </fieldset>
              )}
          </div>
        </div>

        <AccountLogSettings
          config={status.config}
          playerName={playerName}
          onPlayerNameChange={setPlayerNameDraft}
          onRefreshStatus={onRefreshStatus}
        />
      </div>

      {status?.last_error && (
        <Alert
          type="error"
          showIcon
          closable
          style={{ marginBottom: 14, borderRadius: 12 }}
          message="最近一次运行提示"
          description={status.last_error}
        />
      )}

      {/* Inline Real-Time Alert Strip (ONLY visible when any service/permission is NOT started) */}
      {unstartedServices.length > 0 && (
        <div className="hs-service-alert">
          <Space size={8} wrap>
            <Warning size={16} weight="fill" style={{ color: '#f59e0b' }} />
            <Text strong style={{ fontSize: 12.5 }}>
              实时检测 · {unstartedServices.length} 项服务未启动：
            </Text>
            {unstartedServices.map((svc) => (
              <Tag
                key={svc.key}
                bordered={false}
                color="warning"
                style={{ margin: 0, borderRadius: 7, fontWeight: 600, fontSize: 12 }}
              >
                {svc.label}
              </Tag>
            ))}
          </Space>
          {unstartedServices.some((s) => s.key.startsWith('perm_')) && onOpenInitPage && (
            <Button size="small" type="primary" ghost onClick={onOpenInitPage} style={{ borderRadius: 8 }}>
              检查系统授权
            </Button>
          )}
        </div>
      )}

      {/* Split Workspace: Left AI Strategy Route | Right Live Execution Terminal */}
      <div className="hs-cockpit-split">
        {/* Left: AI Strategy Route Visualizer */}
        <div className="hs-bezel">
          <div className="hs-bezel-inner" style={{ display: 'flex', flexDirection: 'column' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
              <div className="hs-eyebrow">
                <Sparkle
                  size={15}
                  weight="fill"
                  style={{ color: advising ? 'var(--hs-emerald)' : 'var(--hs-accent)' }}
                />
                <span>
                  {boxSelected
                    ? '炉石盒子推荐'
                    : sdkSelected
                      ? '开放 SDK 实时策略决策'
                      : 'HearthPilot 实时策略决策链'}
                </span>
              </div>
              <Space size={6}>
                {advising && (
                  <Tag bordered={false} color="success" style={{ margin: 0, fontSize: 11, borderRadius: 6 }}>
                    只读浮窗
                  </Tag>
                )}
                {isActiveMatch && plan.timestamp && (
                  <Text type="secondary" style={{ fontSize: 11.5, fontFamily: 'var(--hs-font-mono)' }}>
                    {plan.timestamp}
                  </Text>
                )}
              </Space>
            </div>

            {isActiveMatch && liveWinProb != null && (
              <div style={{ marginTop: 14 }}>
                <div
                  style={{
                    display: 'flex',
                    justifyContent: 'space-between',
                    fontSize: 12,
                    marginBottom: 5,
                  }}
                >
                  <Text type="secondary">模型评估胜率 {plan.turn ? `· 第 ${plan.turn} 回合` : ''}</Text>
                  <Text strong style={{ fontVariantNumeric: 'tabular-nums' }}>
                    {liveWinProb.toFixed(1)}%
                  </Text>
                </div>
                <Progress
                  percent={Number(liveWinProb.toFixed(1))}
                  showInfo={false}
                  strokeColor={
                    plan.lethal
                      ? '#ef4444'
                      : advising
                        ? '#10b981'
                        : liveWinProb >= 50
                          ? '#2563eb'
                          : '#f59e0b'
                  }
                  size="small"
                />
              </div>
            )}

            {isActiveMatch && plan.mulliganSummary && (
              <div
                style={{
                  marginTop: 12,
                  padding: '9px 12px',
                  borderRadius: 10,
                  background: 'var(--hs-card-elevated)',
                  border: '1px solid var(--hs-shell-ring)',
                  fontSize: 12.5,
                }}
              >
                <Text type="secondary">起手换牌建议：</Text>
                <Text strong>{plan.mulliganSummary}</Text>
              </div>
            )}

            <div style={{ flex: 1 }}>
              {isActiveMatch && plan.steps.length > 0 ? (
                <div className="hs-route-chain">
                  {plan.steps.map((step, idx) => {
                    const isCurrent = idx === 0;
                    return (
                      <div
                        key={`${idx}-${step}`}
                        className={`hs-route-step ${isCurrent ? 'current' : ''} ${advising ? 'is-hint-mode' : ''}`}
                      >
                        <span className="hs-step-index">{idx + 1}</span>
                        <span style={{ flex: 1 }}>{step}</span>
                        {isCurrent && (
                          <Tag
                            color={advising ? 'success' : 'processing'}
                            bordered={false}
                            style={{ margin: 0, fontSize: 11, borderRadius: 6 }}
                          >
                            {advising ? '当前推荐' : '当前执行'}
                          </Tag>
                        )}
                      </div>
                    );
                  })}
                </div>
              ) : (
                <div className="hs-strategy-empty">
                  <div
                    className="hs-strategy-empty-icon"
                    style={
                      advising
                        ? {
                            background: 'var(--hs-emerald-soft)',
                            color: 'var(--hs-emerald)',
                          }
                        : undefined
                    }
                  >
                    {advising ? <Eye size={24} weight="duotone" /> : <Sparkle size={24} weight="duotone" />}
                  </div>
                  <Text strong style={{ fontSize: 14.5 }}>
                    {advising ? '已开启只读推理参考，等待进入对局' : '等待进入我方出牌回合'}
                  </Text>
                  <Text type="secondary" style={{ fontSize: 12.5, marginTop: 4, maxWidth: 340 }}>
                    {advising
                      ? '开局后将在炉石窗口左上角显示透明推荐浮窗，并同步在此处展示完整步骤链。'
                      : sdkSelected
                        ? '选好上方开放 SDK / 外部策略后，可按需选择 AI 实测或只读推理参考：'
                        : '选好上方训练卡组后，可按需选择 AI 实测或只读推理参考：'}
                  </Text>
                  {!advising && (
                    <div className="hs-strategy-empty-modes">
                      <div className="hs-strategy-empty-card">
                        <div style={{ display: 'flex', alignItems: 'center', gap: 6, fontWeight: 700, fontSize: 12.5 }}>
                          <Play size={13} weight="fill" style={{ color: 'var(--hs-accent)' }} />
                          <span>开始 AI 实测（上游适配层）</span>
                        </div>
                        <div style={{ fontSize: 11.5, color: 'var(--hs-text-muted)', marginTop: 4 }}>
                          调用迁移自前人开源项目的操作层进行实景策略验证，浮窗同步展示步骤日志。
                        </div>
                      </div>
                      <div className="hs-strategy-empty-card">
                        <div style={{ display: 'flex', alignItems: 'center', gap: 6, fontWeight: 700, fontSize: 12.5 }}>
                          <Sparkle size={13} weight="fill" style={{ color: 'var(--hs-emerald)' }} />
                          <span>只读推理参考（不交互）</span>
                        </div>
                        <div style={{ fontSize: 11.5, color: 'var(--hs-text-muted)', marginTop: 4 }}>
                          完全不触碰鼠标，仅在炉石左上角浮窗实时展示模型推理建议。
                        </div>
                      </div>
                    </div>
                  )}
                </div>
              )}
            </div>
          </div>
        </div>

        {/* Right: Live Execution Terminal */}
        <div className="hs-bezel">
          <div className="hs-bezel-inner">
            <div
              style={{
                display: 'flex',
                flexWrap: 'wrap',
                justifyContent: 'space-between',
                alignItems: 'center',
                gap: 8,
                marginBottom: 12,
              }}
            >
              <div className="hs-eyebrow">
                <TerminalWindow size={15} weight="bold" />
                <span>实时执行日志流 ({filteredLogs.length})</span>
              </div>

              <Space size={6} wrap>
                <Segmented
                  size="small"
                  value={logCategory}
                  onChange={(v) => setLogCategory(v as typeof logCategory)}
                  options={[
                    { label: '全部', value: 'ALL' },
                    { label: '策略', value: 'STRATEGY' },
                    { label: '执行', value: 'EXEC' },
                    { label: '告警', value: 'WARN' },
                  ]}
                />
                <Input
                  size="small"
                  allowClear
                  prefix={<MagnifyingGlass size={13} />}
                  placeholder="搜索…"
                  value={logSearch}
                  onChange={(e) => setLogSearch(e.target.value)}
                  style={{ width: 120, borderRadius: 7 }}
                />
                <Tooltip title="跟随滚动到底部">
                  <Switch
                    size="small"
                    checked={autoScroll}
                    onChange={setAutoScroll}
                    checkedChildren="跟随"
                    unCheckedChildren="暂停"
                  />
                </Tooltip>
                <Tooltip title="复制最近日志">
                  <Button size="small" icon={<Copy size={13} />} onClick={handleCopyLogs} />
                </Tooltip>
                <Button size="small" type="text" onClick={onClearLocalLogs}>
                  清屏
                </Button>
              </Space>
            </div>

            <div className="hs-terminal" ref={terminalRef}>
              {filteredLogs.length === 0 ? (
                <div
                  style={{
                    height: '100%',
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'center',
                    color: 'var(--hs-text-muted)',
                  }}
                >
                  暂无匹配的日志记录
                </div>
              ) : (
                filteredLogs.slice(-450).map((entry, idx) => {
                  const text = entry.clean || entry.msg || entry.text || '';
                  const ts = entry.t || entry.time || entry.ts || '--:--:--';
                  const lvl = (entry.eff_level || entry.level || 'INFO').toUpperCase();
                  const isStrategy = text.includes('[策略推荐]') || text.includes('[策略换牌]');
                  const isExec =
                    !isStrategy &&
                    (text.includes('[执行]') ||
                      text.includes('[操作确认]') ||
                      text.includes('[操作失败]') ||
                      text.includes('执行结果：') ||
                      text.includes('执行成功') ||
                      text.includes('推荐动作：'));
                  const rowCls = isStrategy
                    ? 'is-strategy'
                    : lvl === 'ERROR'
                      ? 'is-error'
                      : lvl === 'WARN'
                        ? 'is-warn'
                        : isExec
                          ? 'is-exec'
                          : '';

                  return (
                    <div key={entry.seq ?? `${idx}-${ts}`} className={`hs-log-row ${rowCls}`}>
                      <span style={{ color: 'var(--hs-text-muted)', flexShrink: 0 }}>{ts}</span>
                      <span
                        style={{
                          flexShrink: 0,
                          minWidth: 38,
                          fontWeight: 600,
                          color:
                            lvl === 'ERROR'
                              ? '#ef4444'
                              : lvl === 'WARN'
                                ? '#f59e0b'
                                : isStrategy
                                  ? 'var(--hs-accent)'
                                  : 'var(--hs-text-secondary)',
                        }}
                      >
                        {isStrategy ? 'AI' : lvl === 'INFO' ? 'EXEC' : lvl}
                      </span>
                      <span style={{ flex: 1 }}>{text}</span>
                    </div>
                  );
                })
              )}
            </div>
          </div>
        </div>
      </div>

      {/* Subtle Footer Hint */}
      <div
        style={{
          marginTop: 12,
          display: 'flex',
          justifyContent: 'space-between',
          flexWrap: 'wrap',
          gap: 8,
          fontSize: 11.5,
          color: 'var(--hs-text-muted)',
          paddingInline: 4,
        }}
      >
        <Space size={6}>
          <CheckCircle size={13.5} weight="fill" style={{ color: 'var(--hs-emerald)' }} />
          <span>
            {detectHostPlatform() === 'win32'
              ? '操作层搬运自前人开源项目 (hslegend-arriver / AutoHS，本人未自行生产) · 策略层 (HearthPilot .NET + PyTorch) 仅用于学习交流'
              : '操作层搬运自前人开源项目 (hslegend-arriver / AutoHS，本人未自行生产) · 策略层 (HearthPilot .NET + PyTorch MPS) 仅用于学习交流'}
          </span>
        </Space>
        <Space size={6}>
          <ShieldWarning size={13.5} />
          <span>随时按 {stopHotkeySpaced} 立即中止当前实测</span>
        </Space>
      </div>
      <Modal
        open={boxOcrSelected && regionModalOpen}
        onCancel={() => setRegionModalOpen(false)}
        title="盒子 OCR 框选区域校验检测"
        width={920}
        footer={[
          boxWindowMismatch && (
            <Button
              key="align"
              loading={busyAction === 'align_window'}
              disabled={isRunning || advising || Boolean(busyAction)}
              onClick={() => void handleAlignWindow()}
            >
              调整为 1920×1080
            </Button>
          ),
          <Button key="calib" disabled={isRunning || advising} onClick={() => void handleCalibrateBox()}>
            打开校准窗口
          </Button>,
          <Button key="refresh" type="primary" loading={regionLoading} onClick={() => void handleCheckRegions()}>
            重新截图校验
          </Button>,
        ]}
      >
        {regionLoading && !regionPreview ? (
          <div style={{ padding: 24, textAlign: 'center' }}>
            <Text type="secondary">正在截取当前炉石与盒子画面并执行框选区域校验……</Text>
          </div>
        ) : regionPreview?.error ? (
          <Alert type="error" showIcon message="区域校验失败" description={regionPreview.error} />
        ) : regionPreview ? (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
            <Alert
              type={regionPreview.ok ? 'success' : 'warning'}
              showIcon
              message={
                regionPreview.ok
                  ? '区域几何校验通过（请结合下方标注图确认绿框准确框住盒子推荐面板）'
                  : '区域校验发现待修复项，请查看下方说明，或打开校准窗口调整框选范围后按 S 保存。'
              }
            />
            {regionPreview.checks && regionPreview.checks.length > 0 && (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                {regionPreview.checks.map((item) => (
                  <div
                    key={item.key}
                    style={{
                      display: 'flex',
                      alignItems: 'flex-start',
                      justifyContent: 'space-between',
                      gap: 10,
                      padding: '6px 10px',
                      borderRadius: 8,
                      background: 'var(--hs-card-elevated)',
                      border: '1px solid var(--hs-shell-ring)',
                    }}
                  >
                    <div style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
                      <Text strong style={{ fontSize: 12.5 }}>{item.label}</Text>
                      <Text style={{ fontSize: 12 }}>{item.detail}</Text>
                      {item.hint && item.status !== 'ok' && (
                        <Text type="secondary" style={{ fontSize: 11.5 }}>{item.hint}</Text>
                      )}
                    </div>
                    <Tag
                      bordered={false}
                      color={item.status === 'ok' ? 'success' : item.status === 'fail' ? 'error' : 'warning'}
                      style={{ margin: 0, flexShrink: 0 }}
                    >
                      {item.status === 'ok' ? '通过' : item.status === 'fail' ? '异常' : '提示'}
                    </Tag>
                  </div>
                ))}
              </div>
            )}
            {regionPreview.image && (
              <div
                style={{
                  borderRadius: 10,
                  overflow: 'hidden',
                  border: '1px solid var(--hs-shell-ring)',
                  background: '#0b0e14',
                }}
              >
                <img
                  src={regionPreview.image}
                  alt="盒子 OCR 区域校验标注图"
                  style={{ width: '100%', display: 'block' }}
                />
              </div>
            )}
          </div>
        ) : null}
      </Modal>

      <Modal
        open={modelModalOpen}
        onCancel={() => setModelModalOpen(false)}
        title="切换 HearthPilot 推理模型"
        width={520}
        footer={[
          onOpenModelManager ? (
            <Button
              key="manage"
              type="link"
              style={{ float: 'left', paddingLeft: 0 }}
              onClick={() => {
                setModelModalOpen(false);
                onOpenModelManager();
              }}
            >
              前往模型管理 →
            </Button>
          ) : null,
          <Button
            key="official"
            loading={switchingModelBusy === 'revert'}
            disabled={switchingModelBusy === 'apply'}
            onClick={() => void handleRevertOfficialFromModal()}
          >
            切回官方权重
          </Button>,
          <Button
            key="apply"
            type="primary"
            loading={switchingModelBusy === 'apply'}
            disabled={!pickedModelId || switchingModelBusy === 'revert'}
            onClick={() => void handleApplyPickedModel()}
          >
            应用模型
          </Button>,
        ]}
      >
        <div style={{ display: 'flex', flexDirection: 'column', gap: 12, marginTop: 8 }}>
          <Text type="secondary" style={{ fontSize: 12.5 }}>
            选择用于策略推理与只读推理参考浮窗的模型权重（切换后立即生效并热重载推理引擎）：
          </Text>
          <Select
            size="large"
            loading={modelListLoading}
            style={{ width: '100%' }}
            value={pickedModelId || undefined}
            onChange={setPickedModelId}
            options={availableModels.map((m) => ({
              value: m.id,
              label: (
                <Space size={8}>
                  <span style={{ fontWeight: 600 }}>{m.display_name}</span>
                  <Tag
                    bordered={false}
                    color={m.source === 'official' ? 'processing' : 'success'}
                    style={{ margin: 0, fontSize: 11 }}
                  >
                    {m.source_label}
                  </Tag>
                  {m.is_active_inference && (
                    <Tag bordered={false} color="cyan" style={{ margin: 0, fontSize: 11 }}>
                      当前使用
                    </Tag>
                  )}
                </Space>
              ),
            }))}
          />
        </div>
      </Modal>

      <HearthPilotEngineModal
        open={engineModalOpen}
        pilotInfo={pilotInfo}
        activeEnginePath={activeEnginePath}
        externalPluginCount={sdkStrategyOptions.length}
        activeStrategyKey={serverKey || startStrategy}
        automationBusy={isRunning || advising}
        onClose={() => setEngineModalOpen(false)}
        onSelectExternalStrategy={handleSelectDeck}
        onRefreshStatus={onRefreshStatus}
        onEngineChange={async (syncedStrategy) => {
          if (syncedStrategy) {
            setSelectedDeck(syncedStrategy);
            setClassFilter('ALL');
            setCopiedDeckCode(false);
          }
          await Promise.all([onRefreshPilot?.(), onRefreshStatus()]);
        }}
      />

      <ExternalStrategyModal
        open={extModalOpen}
        activeStrategyKey={serverKey || startStrategy}
        disabled={isRunning || advising}
        onClose={() => setExtModalOpen(false)}
        onSelectStrategy={async (k) => {
          await handleSelectDeck(k);
        }}
        onRefreshStatus={onRefreshStatus}
      />
        </>
      )}
    </div>
  );
};
