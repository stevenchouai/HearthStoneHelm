import { useEffect, useState } from 'react';
import { App as AntdApp, Button, Input, Modal, Space, Tooltip, Typography } from 'antd';
import { FloppyDisk, FolderOpen, SlidersHorizontal, UserCircle } from '@phosphor-icons/react';
import { api } from '../api';
import type { StatusSnapshot } from '../types';

const { Text, Title } = Typography;

export const battleTagInputId = 'cockpit-battle-tag';

interface AccountLogSettingsProps {
  config: StatusSnapshot['config'];
  playerName: string;
  onPlayerNameChange: (value: string | null) => void;
  onRefreshStatus: () => Promise<void>;
  embedded?: boolean;
  onSaved?: () => void;
}

export function AccountLogSettings({
  config,
  playerName,
  onPlayerNameChange,
  onRefreshStatus,
  embedded = false,
  onSaved,
}: AccountLogSettingsProps) {
  const { message } = AntdApp.useApp();
  const [logRootDraft, setLogRootDraft] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [checking, setChecking] = useState(false);
  const logRoot = logRootDraft ?? config?.log_root ?? '';

  const checkLogDir = async () => {
    setChecking(true);
    try {
      const result = await api.checkLog(logRoot);
      const passed =
        result.ok ??
        Boolean(result.exists && (result.power_log_found || result.power_log || result.session));
      if (passed) {
        message.success(result.message || '炉石日志目录有效');
      } else {
        message.warning(result.error || result.message || '日志目录校验未通过');
      }
    } catch (error) {
      message.error(error instanceof Error ? error.message : '日志目录校验失败');
    } finally {
      setChecking(false);
    }
  };

  const saveConfig = async () => {
    setSaving(true);
    try {
      const result = await api.saveConfig(playerName.trim(), logRoot.trim());
      if (!result.ok) {
        message.error(result.error || '保存账号与日志配置失败');
        return;
      }
      if (Array.isArray(result.warnings) && result.warnings.length) {
        message.warning(result.warnings.join(' '));
      } else {
        message.success(result.message || '账号与日志配置已保存');
      }
      await onRefreshStatus();
      onPlayerNameChange(null);
      setLogRootDraft(null);
      onSaved?.();
    } catch (error) {
      message.error(error instanceof Error ? error.message : '保存账号与日志配置失败');
    } finally {
      setSaving(false);
    }
  };

  const fields = (
    <>
      <div className="hs-account-fields">
        <div>
          <label className="hs-field-label" htmlFor={battleTagInputId}>
            <Text type="secondary">战网昵称（含 #编号，支持日志识别）</Text>
          </label>
          <Input
            id={battleTagInputId}
            placeholder="例如 Player#51234"
            value={playerName}
            disabled={saving}
            onChange={(event) => onPlayerNameChange(event.target.value)}
            onPressEnter={() => void saveConfig()}
          />
        </div>
        <div>
          <label className="hs-field-label" htmlFor="cockpit-log-root">
            <Text type="secondary">炉石传说 Logs 目录</Text>
          </label>
          <Space.Compact block>
            <Input
              id="cockpit-log-root"
              value={logRoot}
              disabled={saving}
              onChange={(event) => setLogRootDraft(event.target.value)}
            />
            <Button
              loading={checking}
              icon={<FolderOpen size={14} />}
              onClick={() => void checkLogDir()}
            >
              校验
            </Button>
          </Space.Compact>
        </div>
      </div>
      <div className="hs-account-actions">
        <Button
          type="primary"
          ghost={!embedded}
          loading={saving}
          icon={<FloppyDisk size={14} />}
          onClick={() => void saveConfig()}
        >
          保存账号与日志配置
        </Button>
      </div>
    </>
  );

  if (embedded) {
    return <div style={{ paddingTop: 4 }}>{fields}</div>;
  }

  return (
    <section className="hs-bezel" aria-labelledby="cockpit-account-title">
      <div className="hs-bezel-inner">
        <Title id="cockpit-account-title" level={5} style={{ margin: '0 0 12px' }}>
          战网账号与日志目录
        </Title>
        {fields}
      </div>
    </section>
  );
}

interface AccountLogTriggerProps {
  savedPlayerName: string;
  playerName: string;
  logRoot?: string;
  onClick: () => void;
}

export function AccountLogTrigger({
  savedPlayerName,
  playerName,
  logRoot,
  onClick,
}: AccountLogTriggerProps) {
  const missing = !savedPlayerName.trim();
  const unsaved = Boolean(playerName.trim() && playerName.trim() !== savedPlayerName.trim());
  const needsAttention = missing || unsaved;
  const label = missing
    ? '未配置战网昵称'
    : unsaved
      ? `${playerName.trim()}（未保存）`
      : savedPlayerName;

  return (
    <Tooltip
      title={
        needsAttention
          ? '点击填写并保存战网昵称与炉石 Logs 目录'
          : `战网昵称：${savedPlayerName}${logRoot ? ` · 日志目录：${logRoot}` : ''}（点击修改）`
      }
    >
      <button
        type="button"
        className={`hs-deck-pill${needsAttention ? ' is-warning' : ''}`}
        onClick={onClick}
      >
        <span
          className="hs-deck-pill-dot"
          style={{
            backgroundColor: needsAttention ? '#f59e0b' : 'var(--hs-emerald)',
          }}
        />
        <UserCircle size={14} weight="duotone" style={{ flexShrink: 0 }} />
        <span className="hs-deck-pill-text">{label}</span>
        <SlidersHorizontal size={13} style={{ opacity: 0.65, flexShrink: 0 }} />
      </button>
    </Tooltip>
  );
}

interface AccountLogModalProps {
  open: boolean;
  focusBattleTagNonce?: number;
  config: StatusSnapshot['config'];
  playerName: string;
  onPlayerNameChange: (value: string | null) => void;
  onRefreshStatus: () => Promise<void>;
  onClose: () => void;
}

export function AccountLogModal({
  open,
  focusBattleTagNonce = 0,
  config,
  playerName,
  onPlayerNameChange,
  onRefreshStatus,
  onClose,
}: AccountLogModalProps) {
  useEffect(() => {
    if (!open) return;
    const timer = window.setTimeout(() => {
      document.getElementById(battleTagInputId)?.focus();
    }, 60);
    return () => window.clearTimeout(timer);
  }, [open, focusBattleTagNonce]);

  return (
    <Modal
      open={open}
      onCancel={onClose}
      title="战网账号与日志目录"
      width={480}
      footer={null}
      destroyOnClose={false}
    >
      <AccountLogSettings
        embedded
        config={config}
        playerName={playerName}
        onPlayerNameChange={onPlayerNameChange}
        onRefreshStatus={onRefreshStatus}
        onSaved={onClose}
      />
    </Modal>
  );
}
