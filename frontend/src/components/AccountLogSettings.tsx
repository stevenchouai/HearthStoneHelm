import { useState } from 'react';
import { App as AntdApp, Button, Input, Space, Typography } from 'antd';
import { FloppyDisk, FolderOpen } from '@phosphor-icons/react';
import { api } from '../api';
import type { StatusSnapshot } from '../types';

const { Text, Title } = Typography;

export const battleTagInputId = 'cockpit-battle-tag';

interface AccountLogSettingsProps {
  config: StatusSnapshot['config'];
  playerName: string;
  onPlayerNameChange: (value: string | null) => void;
  onRefreshStatus: () => Promise<void>;
}

export function AccountLogSettings({
  config,
  playerName,
  onPlayerNameChange,
  onRefreshStatus,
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
      const passed = result.ok ?? Boolean(result.exists && (result.power_log_found || result.power_log || result.session));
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
    } catch (error) {
      message.error(error instanceof Error ? error.message : '保存账号与日志配置失败');
    } finally {
      setSaving(false);
    }
  };

  return (
    <section className="hs-bezel" aria-labelledby="cockpit-account-title">
      <div className="hs-bezel-inner">
        <Title id="cockpit-account-title" level={5} style={{ margin: '0 0 12px' }}>
          战网账号与日志目录
        </Title>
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
              <Button loading={checking} icon={<FolderOpen size={14} />} onClick={() => void checkLogDir()}>
                校验
              </Button>
            </Space.Compact>
          </div>
        </div>
        <div className="hs-account-actions">
          <Button type="primary" ghost loading={saving} icon={<FloppyDisk size={14} />} onClick={() => void saveConfig()}>
            保存账号与日志配置
          </Button>
        </div>
      </div>
    </section>
  );
}
