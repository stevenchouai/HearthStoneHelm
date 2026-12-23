import React, { useEffect, useState } from 'react';
import { App, Button, Space, Typography } from 'antd';
import { ArrowSquareOut, CheckCircle, CursorClick, MonitorPlay, ShieldCheck } from '@phosphor-icons/react';
import type { MacPermissionsState } from '../types';

interface PermissionRow {
  key: 'accessibility' | 'screen';
  title: string;
  description: string;
  Icon: typeof CursorClick;
}

// macOS 27 起「辅助功能」拆出「系统与应用保护覆盖（System & App Protection Override）」，
// 旧的「辅助功能」页面不再允许手动添加 App，向导文案需按系统版本切换。
function permissionRows(macOS27: boolean): PermissionRow[] {
  if (macOS27) {
    return [
      {
        key: 'accessibility',
        title: '辅助功能（系统与应用保护覆盖，可选）',
        description:
          '仅调试上游适配层时需要（纯离线训练与评测可跳过）。macOS 27 起在「系统设置 → 隐私与安全性 → 系统与应用保护覆盖」中授权：点 + 添加 HearthPilot-Client → Override System Protections → 逐条确认 → Allow。',
        Icon: CursorClick,
      },
      {
        key: 'screen',
        title: '屏幕录制（可选）',
        description:
          '用于本地窗口坐标与画面识别学习研究（纯离线训练可跳过）。在「系统设置 → 隐私与安全性 → 屏幕与系统音频录制」中开启 HearthPilot-Client；若开关已开仍未生效，先点 − 删除旧条目再用 + 重新添加。',
        Icon: MonitorPlay,
      },
    ];
  }
  return [
    { key: 'accessibility', title: '辅助功能（可选）', description: '仅在调试迁移自前人开源项目的交互适配层时需要；纯离线模型训练与评测无需此权限。', Icon: CursorClick },
    { key: 'screen', title: '屏幕录制（可选）', description: '用于本地窗口坐标定位与画面识别学习研究；纯离线模型训练与评测无需此权限。', Icon: MonitorPlay },
  ];
}

export function InitializationPage({ onComplete }: { onComplete: (trainingOnly: boolean) => void }) {
  const { message } = App.useApp();
  const [state, setState] = useState<MacPermissionsState | null>(null);
  const [pending, setPending] = useState('');
  const ready = state?.accessibility && state.screen;
  const macOS27 = parseInt(String(state?.macosVersion || '').split('.')[0], 10) >= 27;
  const permissions = permissionRows(macOS27);

  useEffect(() => {
    let active = true;
    const refresh = async () => {
      const next = await window.hsDesktop?.checkMacPermissions?.().catch(() => null);
      if (active && next) setState(next);
    };
    void refresh();
    window.addEventListener('focus', refresh);
    const timer = window.setInterval(refresh, 2000);
    return () => {
      active = false;
      window.removeEventListener('focus', refresh);
      window.clearInterval(timer);
    };
  }, []);

  async function request(key: 'accessibility' | 'screen') {
    setPending(key);
    try {
      const result = await window.hsDesktop?.requestMacPermission?.(key);
      if (result?.ok) setState(result);
      else message.warning('请在系统设置的「隐私与安全性」中手动开启权限。');
    } catch {
      message.error('无法打开系统设置，请手动开启权限。');
    } finally {
      setPending('');
    }
  }

  return (
    <section className="hs-permissions" aria-labelledby="permission-title">
      <ShieldCheck size={42} weight="duotone" color="var(--hs-accent)" />
      <Typography.Title level={2} id="permission-title">
        {ready ? '系统授权已完成' : 'macOS 系统权限配置（可选）'}
      </Typography.Title>
      <Typography.Text type="secondary">
        {ready
          ? '授权已就绪，可以进入 AI 实测台。'
          : 'HearthPilot-Client（简称 HPC）是围绕 HearthPilot 构建的第三方非官方桌面学习客户端，仅限 AI / 机器学习 / Electron 技术学习交流（永久免费，不接受任何付费或赞赏）。仅开展离线训练与评测可直接点击「仅使用模型训练」跳过授权。'}
      </Typography.Text>
      <div className="hs-permission-list">
        {permissions.map(({ key, title, description, Icon }) => (
          <div key={key} className="hs-permission-row">
            <Icon size={26} weight="duotone" color="var(--hs-accent)" />
            <div>
              <Typography.Text strong>{title}</Typography.Text>
              <div style={{ color: 'var(--hs-text-secondary)', marginTop: 4 }}>{description}</div>
            </div>
            {state?.[key] ? (
              <Space size={6} style={{ color: 'var(--hs-emerald)' }}>
                <CheckCircle weight="fill" size={18} />已授权
              </Space>
            ) : (
              <Button loading={pending === key} onClick={() => void request(key)} icon={<ArrowSquareOut />}>
                打开设置
              </Button>
            )}
          </div>
        ))}
      </div>
      {!ready && (
        <Typography.Paragraph type="secondary">
          {macOS27
            ? '授权后无需手动重启：向导每 2 秒自动刷新。若多次刷新仍显示未授权，请先「−」删除旧条目再用「+」重新添加。'
            : '如果授权后状态没有变化，请按系统提示退出并重新打开应用。'}
        </Typography.Paragraph>
      )}
      <Space wrap size={12}>
        <Button onClick={() => onComplete(true)}>仅使用模型训练</Button>
        {ready ? (
          <Button type="primary" onClick={() => onComplete(false)}>进入 AI 实测台</Button>
        ) : (
          <Button type="primary" onClick={() => void window.hsDesktop?.relaunchApp?.()}>重新启动应用</Button>
        )}
      </Space>
    </section>
  );
}