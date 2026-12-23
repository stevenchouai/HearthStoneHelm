import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  Alert,
  App as AntdApp,
  Button,
  Col,
  Row,
  Select,
  Space,
  Tag,
  Typography,
} from 'antd';
import {
  ArrowsClockwise,
  CheckCircle,
  CloudArrowDown,
  GlobeHemisphereEast,
  RocketLaunch,
  Warning,
} from '@phosphor-icons/react';
import { api } from '../api';
import type { EnvStatusResponse } from '../types';

const { Text, Title } = Typography;

interface EnvironmentSetupCardProps {
  hideWhenReady?: boolean;
  inModal?: boolean;
  autoStartOnMissing?: boolean;
  onReadyChanged?: () => void;
  onCloseModal?: () => void;
}

const DEFAULT_MIRRORS = [
  {
    key: 'tuna',
    label: '清华大学开源软件镜像站 (TUNA · 国内推荐)',
    pypi_index: 'https://pypi.tuna.tsinghua.edu.cn/simple',
  },
  {
    key: 'ustc',
    label: '中国科学技术大学开源镜像站 (USTC)',
    pypi_index: 'https://pypi.mirrors.ustc.edu.cn/simple',
  },
  {
    key: 'official',
    label: '官方镜像源 (Official PyPI / NuGet / Microsoft / GitHub)',
    pypi_index: 'https://pypi.org/simple',
  },
];

export const EnvironmentSetupCard: React.FC<EnvironmentSetupCardProps> = ({
  hideWhenReady = false,
  inModal = false,
  autoStartOnMissing = false,
  onReadyChanged,
  onCloseModal,
}) => {
  const { message } = AntdApp.useApp();
  const [envStatus, setEnvStatus] = useState<EnvStatusResponse | null>(null);
  const [mirror, setMirror] = useState<string>('tuna');
  const [loadingProbe, setLoadingProbe] = useState(false);
  const [startingInstall, setStartingInstall] = useState(false);
  const [ipcInstalling, setIpcInstalling] = useState(false);
  const [ipcLogs, setIpcLogs] = useState<string[]>([]);
  const [ipcError, setIpcError] = useState<string | null>(null);
  const [usingElectronIpc, setUsingElectronIpc] = useState(false);
  const [countdownSec, setCountdownSec] = useState<number | null>(null);

  const logBoxRef = useRef<HTMLDivElement | null>(null);
  const prevRunningRef = useRef<boolean>(false);
  const autoArmedRef = useRef<boolean>(false);

  const fetchEnv = useCallback(async () => {
    try {
      const res = await api.getEnvStatus();
      setUsingElectronIpc(false);
      setEnvStatus(res);
      const isNowRunning = Boolean(res.installer?.running);
      if (prevRunningRef.current && !isNowRunning) {
        if (res.installer?.last_error) {
          message.error(`环境配置出错：${res.installer.last_error}`);
        } else if (res.ready) {
          message.success('操作层与 HearthPilot 全套运行环境配置完成！');
          onReadyChanged?.();
        }
      }
      prevRunningRef.current = isNowRunning;
      return res;
    } catch {
      // Offline / First-Run inside Electron before :8765 Python backend exists -> fall back to Electron Node IPC!
      if (window.hsDesktop?.probeEnv) {
        const ipcRes = await window.hsDesktop.probeEnv();
        setUsingElectronIpc(true);
        setEnvStatus(ipcRes);
        return ipcRes;
      }
      return null;
    }
  }, [message, onReadyChanged]);

  useEffect(() => {
    void fetchEnv().then((st) => {
      if (
        autoStartOnMissing &&
        !autoArmedRef.current &&
        st &&
        !st.ready &&
        !st.installer?.running
      ) {
        autoArmedRef.current = true;
        setCountdownSec(8);
      }
    });
  }, [fetchEnv, autoStartOnMissing]);

  useEffect(() => {
    if (!window.hsDesktop?.onEnvLog) return;
    const unsub = window.hsDesktop.onEnvLog((line) => {
      setIpcLogs((prev) => {
        const next = [...prev, line];
        return next.length > 400 ? next.slice(-400) : next;
      });
    });
    return unsub;
  }, []);

  const isInstalling = Boolean(envStatus?.installer?.running || ipcInstalling);

  useEffect(() => {
    if (!isInstalling || usingElectronIpc) return;
    const timer = window.setInterval(() => {
      void fetchEnv();
    }, 1000);
    return () => window.clearInterval(timer);
  }, [isInstalling, usingElectronIpc, fetchEnv]);

  const handleInstall = useCallback(
    async (forceRebuild = false) => {
      setCountdownSec(null);
      if (usingElectronIpc && window.hsDesktop?.installEnv) {
        setIpcInstalling(true);
        setIpcError(null);
        setIpcLogs([`>>> 已选择镜像源 (${mirror})，开始下载配置 Python 运行时与 HearthPilot 环境…`]);
        try {
          const res = await window.hsDesktop.installEnv(mirror);
          await fetchEnv();
          if (res.ready) {
            message.success('运行环境全部配置完成，正在启动后台服务进入 AI 实测台…');
            onReadyChanged?.();
            if (window.hsDesktop.enterCockpit) {
              setTimeout(() => {
                void window.hsDesktop?.enterCockpit?.();
              }, 700);
            }
          } else if (res.error) {
            setIpcError(res.error);
            message.error(`环境配置未完全成功：${res.error}`);
          }
        } catch (err) {
          const msg = err instanceof Error ? err.message : String(err);
          setIpcError(msg);
          message.error(msg);
        } finally {
          setIpcInstalling(false);
        }
        return;
      }

      setStartingInstall(true);
      try {
        const res = await api.installEnv(mirror, forceRebuild);
        if (!res.ok) {
          message.error(res.error || '启动环境下载失败');
        } else {
          message.info(res.message || '已开始下载与配置运行环境');
          if (res.env) {
            setEnvStatus(res.env);
            prevRunningRef.current = Boolean(res.env.installer?.running);
          } else {
            await fetchEnv();
          }
        }
      } catch (err) {
        message.error(err instanceof Error ? err.message : '请求异常');
      } finally {
        setStartingInstall(false);
      }
    },
    [usingElectronIpc, mirror, fetchEnv, message, onReadyChanged]
  );

  // 8-second auto-download countdown on first run when dependencies are missing
  useEffect(() => {
    if (countdownSec === null) return;
    if (countdownSec <= 0) {
      setCountdownSec(null);
      void handleInstall(false);
      return;
    }
    const t = window.setTimeout(() => {
      setCountdownSec((prev) => (prev !== null ? prev - 1 : null));
    }, 1000);
    return () => window.clearTimeout(t);
  }, [countdownSec, handleInstall]);

  const logs = usingElectronIpc ? ipcLogs : envStatus?.installer?.logs || [];

  useEffect(() => {
    if (logBoxRef.current) {
      logBoxRef.current.scrollTop = logBoxRef.current.scrollHeight;
    }
  }, [logs.length]);

  const handleManualProbe = async () => {
    setCountdownSec(null);
    setLoadingProbe(true);
    try {
      await fetchEnv();
      message.success('已刷新运行环境与依赖状态');
    } finally {
      setLoadingProbe(false);
    }
  };

  const handleChangeMirror = (nextMirror: string) => {
    setCountdownSec(null);
    setMirror(nextMirror);
  };

  if (!envStatus) return null;
  if (hideWhenReady && envStatus.ready && !isInstalling && !envStatus.installer?.last_error && !ipcError) {
    return null;
  }

  const mirrorList = envStatus.mirrors?.length ? envStatus.mirrors : DEFAULT_MIRRORS;
  const lastError = ipcError || envStatus.installer?.last_error;

  const innerContent = (
    <div>
      <div
        style={{
          display: 'flex',
          flexWrap: 'wrap',
          justifyContent: 'space-between',
          alignItems: 'center',
          gap: 12,
        }}
      >
        <div>
          <div className="hs-eyebrow">
            <GlobeHemisphereEast size={14} weight="bold" />
            <span>初次使用 · 操作层 Python 与 HearthPilot 推理层全套依赖引导</span>
          </div>
          <Title level={5} style={{ margin: '4px 0 0' }}>
            {envStatus.summary}
          </Title>
        </div>

        <Space wrap size={8}>
          <Select
            value={mirror}
            onChange={handleChangeMirror}
            disabled={isInstalling}
            style={{ minWidth: 285 }}
            options={mirrorList.map((m) => ({
              value: m.key,
              label: m.label,
            }))}
          />
          <Button
            type="primary"
            icon={<CloudArrowDown size={16} weight="bold" />}
            loading={startingInstall || isInstalling}
            onClick={() => void handleInstall(false)}
          >
            {envStatus.ready ? '一键同步依赖 (Python + HearthPilot)' : '一键下载并配置全部环境'}
          </Button>
          {!hideWhenReady && !usingElectronIpc && (
            <Button
              disabled={isInstalling || startingInstall}
              onClick={() => void handleInstall(true)}
            >
              重编 FasterStone (.NET 10)
            </Button>
          )}
          <Button
            icon={<ArrowsClockwise size={15} />}
            disabled={isInstalling}
            loading={loadingProbe}
            onClick={handleManualProbe}
          >
            重新检测
          </Button>
          {inModal && envStatus.ready && (
            <Button
              type="primary"
              ghost
              icon={<RocketLaunch size={15} />}
              disabled={isInstalling}
              onClick={() => {
                if (usingElectronIpc && window.hsDesktop?.enterCockpit) {
                  void window.hsDesktop.enterCockpit();
                } else {
                  onCloseModal?.();
                }
              }}
            >
              进入 AI 实测台
            </Button>
          )}
        </Space>
      </div>

      {countdownSec !== null && (
        <Alert
          type="warning"
          showIcon
          style={{ marginTop: 12, borderRadius: 10 }}
          message={
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <span>
                检测到首次运行存在未安装组件，将在 <strong>{countdownSec} 秒</strong> 后使用所选镜像源开始下载（切换镜像源或点右侧可暂停倒计时）
              </span>
              <Button size="small" onClick={() => setCountdownSec(null)}>
                暂停倒计时
              </Button>
            </div>
          }
        />
      )}

      {lastError && (
        <Alert
          type="error"
          showIcon
          style={{ marginTop: 12, borderRadius: 10 }}
          message={`上次安装提示：${lastError}（可切换清华大学 TUNA / 中科大 USTC / 官方源后重试）`}
        />
      )}

      <Row gutter={[10, 10]} style={{ marginTop: 14 }}>
        {(envStatus.components || []).map((comp) => (
          <Col xs={24} sm={12} md={8} key={comp.key}>
            <div
              style={{
                padding: '10px 12px',
                borderRadius: 11,
                background: 'var(--hs-card-elevated)',
                border: '1px solid var(--hs-shell-ring)',
                height: '100%',
              }}
            >
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6 }}>
                <Space size={6}>
                  {comp.ready ? (
                    <CheckCircle size={15} weight="fill" style={{ color: '#10b981' }} />
                  ) : (
                    <Warning size={15} weight="fill" style={{ color: '#f59e0b' }} />
                  )}
                  <Text strong style={{ fontSize: 12.5 }}>
                    {comp.label}
                  </Text>
                </Space>
                <Tag bordered={false} color={comp.ready ? 'success' : 'warning'} style={{ margin: 0 }}>
                  {comp.ready ? '已就绪' : '待安装'}
                </Tag>
              </div>
              <div
                style={{
                  marginTop: 4,
                  fontSize: 11.5,
                  color: 'var(--hs-text-secondary)',
                  wordBreak: 'break-word',
                }}
              >
                {comp.detail}
              </div>
            </div>
          </Col>
        ))}
      </Row>

      {(isInstalling || logs.length > 0) && (
        <div
          ref={logBoxRef}
          style={{
            marginTop: 12,
            padding: '10px 12px',
            borderRadius: 10,
            background: '#0b101b',
            color: '#cbd5e1',
            fontFamily: 'var(--hs-font-mono)',
            fontSize: 12,
            maxHeight: inModal ? 220 : 170,
            overflowY: 'auto',
            whiteSpace: 'pre-wrap',
            wordBreak: 'break-word',
          }}
        >
          {logs.join('\n')}
        </div>
      )}
    </div>
  );

  if (inModal) {
    return innerContent;
  }

  return (
    <div className="hs-bezel" style={{ marginBottom: hideWhenReady ? 16 : 0 }}>
      <div className="hs-bezel-inner">{innerContent}</div>
    </div>
  );
};
