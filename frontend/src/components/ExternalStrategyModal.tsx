import React, { useEffect, useRef, useState } from 'react';
import {
  App as AntdApp,
  Button,
  Input,
  InputNumber,
  Modal,
  Popconfirm,
  Space,
  Tabs,
  Tag,
  Typography,
} from 'antd';
import {
  ArrowsClockwise,
  CheckCircle,
  CloudArrowUp,
  FolderOpen,
  Globe,
  PlugsConnected,
  Trash,
} from '@phosphor-icons/react';
import { api } from '../api';
import type {
  ExternalPluginItem,
  PluginsOverviewResponse,
} from '../types';

const { Text } = Typography;

interface ExternalStrategyModalProps {
  open: boolean;
  activeStrategyKey: string;
  disabled?: boolean;
  onClose: () => void;
  onSelectStrategy: (strategyKey: string) => Promise<void>;
  onRefreshStatus: () => Promise<void>;
}

export const ExternalStrategyModal: React.FC<ExternalStrategyModalProps> = ({
  open,
  activeStrategyKey,
  disabled = false,
  onClose,
  onSelectStrategy,
  onRefreshStatus,
}) => {
  const { message } = AntdApp.useApp();
  const [activeTab, setActiveTab] = useState<string>('mounted');
  const [loading, setLoading] = useState<boolean>(false);
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [overview, setOverview] = useState<PluginsOverviewResponse | null>(null);

  const [localDirPath, setLocalDirPath] = useState<string>('');
  const zipInputRef = useRef<HTMLInputElement | null>(null);

  const [httpId, setHttpId] = useState<string>('remote-agent');
  const [httpName, setHttpName] = useState<string>('远程推理策略');
  const [httpUrl, setHttpUrl] = useState<string>('');
  const [httpTimeoutMs, setHttpTimeoutMs] = useState<number>(4000);
  const [httpDeckName, setHttpDeckName] = useState<string>('');

  const fetchOverview = async () => {
    setLoading(true);
    try {
      const res = await api.getPlugins();
      if (res.ok) {
        setOverview(res);
      } else if (res.error) {
        message.error(res.error);
      }
    } catch (err) {
      message.error(err instanceof Error ? err.message : '加载开放策略中心失败');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (open) {
      void fetchOverview();
    }
  }, [open]);

  const plugins: ExternalPluginItem[] = overview?.plugins || [];

  const handleBrowseLocalDir = async () => {
    if (!window.hsDesktop?.pickDirectory) return;
    const picked = await window.hsDesktop.pickDirectory('选择包含 hshelm.toml 的本地策略目录');
    if (picked) setLocalDirPath(picked);
  };

  const handleMountLocalDir = async () => {
    const trimmed = localDirPath.trim();
    if (!trimmed) {
      message.warning('请输入包含 hshelm.toml 的本地策略目录绝对路径');
      return;
    }
    setBusyKey('mount_dir');
    try {
      const res = await api.mountLocalPluginDir(trimmed, true);
      if (!res.ok) {
        message.error(res.error || '挂载本地目录失败');
        return;
      }
      setOverview(res);
      message.success(res.message || '本地策略已挂载（独立子进程隔离运行）');
      await onRefreshStatus();
      setActiveTab('mounted');
    } catch (err) {
      message.error(err instanceof Error ? err.message : '挂载本地目录异常');
    } finally {
      setBusyKey(null);
    }
  };

  const handleZipPicked = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = '';
    if (!file) return;
    setBusyKey('import_zip');
    try {
      const res = await api.importPluginZip(file, true);
      if (!res.ok) {
        message.error(res.error || '导入压缩包失败');
        return;
      }
      setOverview(res);
      message.success(res.message || `已安全导入并挂载 ${file.name}`);
      await onRefreshStatus();
      setActiveTab('mounted');
    } catch (err) {
      message.error(err instanceof Error ? err.message : '导入策略包异常');
    } finally {
      setBusyKey(null);
    }
  };

  const handleMountHttp = async () => {
    if (!httpId.trim() || !httpUrl.trim()) {
      message.warning('请填写策略 ID 与远程 HTTP 地址');
      return;
    }
    setBusyKey('mount_http');
    try {
      const res = await api.mountRemoteHttpPlugin({
        id: httpId.trim(),
        name: httpName.trim() || httpId.trim(),
        url: httpUrl.trim(),
        timeout_ms: httpTimeoutMs,
        deck_name: httpDeckName.trim(),
        activate: true,
      });
      if (!res.ok) {
        message.error(res.error || '挂载远程策略失败');
        return;
      }
      setOverview(res);
      message.success(res.message || '远程 HTTP 策略已挂载');
      await onRefreshStatus();
      setActiveTab('mounted');
    } catch (err) {
      message.error(err instanceof Error ? err.message : '挂载远程策略异常');
    } finally {
      setBusyKey(null);
    }
  };

  const handleReload = async (key: string) => {
    setBusyKey(`reload:${key}`);
    try {
      const res = await api.reloadPlugin(key);
      if (!res.ok) {
        message.error(res.error || '热重载失败');
        return;
      }
      message.success(res.message || '已热重载外部策略子进程');
      await fetchOverview();
      await onRefreshStatus();
    } finally {
      setBusyKey(null);
    }
  };

  const handleRemove = async (key: string) => {
    setBusyKey(`remove:${key}`);
    try {
      const res = await api.removePlugin(key, true);
      if (!res.ok) {
        message.error(res.error || '卸载失败');
        return;
      }
      setOverview(res);
      message.success(res.message || '已卸载外部策略');
      await onRefreshStatus();
    } finally {
      setBusyKey(null);
    }
  };

  return (
    <Modal
      open={open}
      onCancel={onClose}
      footer={null}
      width={720}
      title={
        <Space size={8}>
          <PlugsConnected size={18} weight="bold" style={{ color: 'var(--hs-accent)' }} />
          <span>外部策略管理（本地插件 / 远程 HTTP）</span>
        </Space>
      }
    >
      <input
        ref={zipInputRef}
        type="file"
        accept=".zip"
        style={{ display: 'none' }}
        onChange={(e) => void handleZipPicked(e)}
      />

      <Tabs
        activeKey={activeTab}
        onChange={setActiveTab}
        items={[
          {
            key: 'mounted',
            label: `已挂载外部策略 (${plugins.length})`,
            children: (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
                <Text type="secondary" style={{ fontSize: 12.5 }}>
                  所有外部插件以独立子进程（UTF-8 JSON-Lines + 独立 stderr 回收）隔离运行，共享只读浮窗、交互适配层与崩溃守护。
                </Text>

                <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                  {plugins.length === 0 && (
                    <div
                      style={{
                        padding: '18px 16px',
                        borderRadius: 10,
                        border: '1px dashed var(--hs-shell-ring)',
                        textAlign: 'center',
                      }}
                    >
                      <Text type="secondary" style={{ fontSize: 12.5 }}>
                        尚未挂载任何外部策略插件。普通玩家与 HearthPilot 模型请直接在主界面使用「HearthPilot」模式；如需接入第三方自定义策略，可切换到上方「本地目录 / .zip」或「远程 HTTP」标签页挂载。
                      </Text>
                    </div>
                  )}
                  {plugins.map((p) => {
                    const isActive = activeStrategyKey === p.key;
                    return (
                      <div
                        key={p.key}
                        style={{
                          padding: '10px 12px',
                          borderRadius: 10,
                          border: `1px solid ${isActive ? 'var(--hs-accent)' : 'var(--hs-shell-ring)'}`,
                          display: 'flex',
                          alignItems: 'center',
                          justifyContent: 'space-between',
                          gap: 10,
                        }}
                      >
                        <div style={{ minWidth: 0 }}>
                          <Space size={6} wrap>
                            <Text strong>{p.name}</Text>
                            <Tag bordered={false} color={p.source_type === 'http' ? 'purple' : 'blue'}>
                              {p.source_type === 'http' ? 'HTTP' : `v${p.version}`}
                            </Tag>
                            {isActive && (
                              <Tag bordered={false} color="success" icon={<CheckCircle size={12} />}>
                                当前生效
                              </Tag>
                            )}
                          </Space>
                          <div>
                            <Text type="secondary" style={{ fontSize: 11.5 }} ellipsis>
                              {p.location}
                            </Text>
                          </div>
                        </div>
                        <Space size={6}>
                          <Button
                            size="small"
                            type={isActive ? 'default' : 'primary'}
                            disabled={disabled || isActive}
                            onClick={() => void onSelectStrategy(p.key)}
                          >
                            {isActive ? '已选用' : '启用'}
                          </Button>
                          {p.source_type !== 'http' && (
                            <Button
                              size="small"
                              icon={<ArrowsClockwise size={13} />}
                              loading={busyKey === `reload:${p.key}`}
                              onClick={() => void handleReload(p.key)}
                            >
                              热重载
                            </Button>
                          )}
                          <Popconfirm
                            title={`确认卸载 ${p.name}？`}
                            onConfirm={() => void handleRemove(p.key)}
                          >
                            <Button
                              size="small"
                              danger
                              icon={<Trash size={13} />}
                              loading={busyKey === `remove:${p.key}`}
                            />
                          </Popconfirm>
                        </Space>
                      </div>
                    );
                  })}
                </div>
              </div>
            ),
          },
          {
            key: 'local',
            label: '本地目录 / .zip',
            children: (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
                <div>
                  <Text strong>挂载包含 hshelm.toml 的本地策略目录</Text>
                  <div style={{ display: 'flex', gap: 8, marginTop: 8 }}>
                    <Input
                      value={localDirPath}
                      onChange={(e) => setLocalDirPath(e.target.value)}
                      placeholder="/path/to/my-hearthstone-policy"
                    />
                    {typeof window !== 'undefined' && window.hsDesktop?.pickDirectory && (
                      <Button onClick={() => void handleBrowseLocalDir()}>
                        浏览…
                      </Button>
                    )}
                    <Button
                      type="primary"
                      icon={<FolderOpen size={14} />}
                      loading={busyKey === 'mount_dir'}
                      onClick={() => void handleMountLocalDir()}
                    >
                      挂载并启用
                    </Button>
                  </div>
                  {overview?.template_dir && (
                    <Button
                      type="link"
                      size="small"
                      style={{
                        paddingLeft: 0,
                        marginTop: 4,
                        maxWidth: '100%',
                        overflow: 'hidden',
                        textOverflow: 'ellipsis',
                        whiteSpace: 'nowrap',
                        display: 'inline-block',
                        textAlign: 'left',
                      }}
                      title={overview.template_dir}
                      onClick={() => setLocalDirPath(overview.template_dir || '')}
                    >
                      填入内置模板目录：{overview.template_dir}
                    </Button>
                  )}
                </div>

                <div>
                  <Text strong>或导入第三方策略压缩包（.zip，含 Zip Slip 安全校验）</Text>
                  <div style={{ marginTop: 8 }}>
                    <Button
                      icon={<CloudArrowUp size={15} />}
                      loading={busyKey === 'import_zip'}
                      onClick={() => zipInputRef.current?.click()}
                    >
                      选择 .zip 策略包导入
                    </Button>
                  </div>
                </div>
              </div>
            ),
          },
          {
            key: 'http',
            label: '远程 HTTP',
            children: (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
                <Input
                  addonBefore="策略 ID"
                  value={httpId}
                  onChange={(e) => setHttpId(e.target.value)}
                  placeholder="remote-agent"
                />
                <Input
                  addonBefore="显示名称"
                  value={httpName}
                  onChange={(e) => setHttpName(e.target.value)}
                />
                <Input
                  addonBefore="决策接口"
                  value={httpUrl}
                  onChange={(e) => setHttpUrl(e.target.value)}
                  placeholder="http://192.168.1.100:9009/v1/decide"
                />
                <Space>
                  <Text type="secondary">超时 (ms)</Text>
                  <InputNumber
                    min={300}
                    max={30000}
                    step={500}
                    value={httpTimeoutMs}
                    onChange={(v) => setHttpTimeoutMs(Number(v || 4000))}
                  />
                  <Input
                    value={httpDeckName}
                    onChange={(e) => setHttpDeckName(e.target.value)}
                    placeholder="可选卡组名"
                    style={{ width: 200 }}
                  />
                </Space>
                <div>
                  <Button
                    type="primary"
                    icon={<Globe size={15} />}
                    loading={busyKey === 'mount_http'}
                    onClick={() => void handleMountHttp()}
                  >
                    挂载远程策略并启用
                  </Button>
                </div>
              </div>
            ),
          },
        ]}
      />
      {loading && (
        <Text type="secondary" style={{ fontSize: 12 }}>
          正在同步插件状态...
        </Text>
      )}
    </Modal>
  );
};
