/**
 * Anti-white-screen & GPU software-rendering fallback helpers for Electron.
 *
 * Pure Node.js module so both `desktop/main.cjs` and unit tests share the exact
 * same fallback decision logic and self-contained diagnostic HTML renderer.
 */

const CRASH_WINDOW_MS = 5 * 60 * 1000;

function escapeHtml(value) {
  return String(value ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function shouldDisableHardwareAcceleration({ argv = [], env = {}, prefs = null } = {}) {
  const args = Array.isArray(argv) ? argv : [];
  if (args.includes('--disable-gpu') || args.includes('--software-render')) {
    return true;
  }
  if (String(env.HEARTHPILOT_CLIENT_DISABLE_GPU || '').trim() === '1') {
    return true;
  }
  return Boolean(prefs && prefs.disableHardwareAcceleration === true);
}

function recordCrashAndDecideFallback(prefs, { type = 'Renderer', reason = 'crashed' } = {}, nowMs = Date.now()) {
  const base = prefs && typeof prefs === 'object' ? { ...prefs } : {};
  const prevList = Array.isArray(base.recentRenderCrashes) ? base.recentRenderCrashes : [];
  const recent = prevList
    .map((t) => Number(t))
    .filter((t) => Number.isFinite(t) && nowMs - t >= 0 && nowMs - t <= CRASH_WINDOW_MS);
  recent.push(nowMs);

  const isGpuCrash = String(type || '').toUpperCase() === 'GPU';
  const shouldFallbackToSoftware = isGpuCrash || recent.length >= 2;

  const nextPrefs = {
    ...base,
    recentRenderCrashes: recent.slice(-6),
    lastCrashType: String(type || 'Renderer'),
    lastCrashReason: String(reason || 'crashed'),
    lastCrashAt: nowMs,
    ...(shouldFallbackToSoftware ? { disableHardwareAcceleration: true } : {}),
  };

  return {
    shouldFallbackToSoftware,
    crashCountInWindow: recent.length,
    nextPrefs,
  };
}

function buildFallbackDiagnosticHtml({
  title = '界面加载异常',
  summary = '主窗口渲染中断或未能加载界面资源，可使用下方按钮立即恢复。',
  detail = '',
  isDark = true,
  softwareRenderActive = false,
} = {}) {
  const bg = isDark ? '#090c12' : '#f4f6fa';
  const cardBg = isDark ? '#121826' : '#ffffff';
  const border = isDark ? 'rgba(148,163,184,0.22)' : 'rgba(15,23,42,0.12)';
  const text = isDark ? '#f1f5f9' : '#0f172a';
  const muted = isDark ? '#94a3b8' : '#475569';
  const codeBg = isDark ? '#0b101b' : '#f1f5f9';
  const primaryBtn = '#2563eb';
  const secondaryBg = isDark ? '#1e293b' : '#e2e8f0';
  const secondaryText = isDark ? '#e2e8f0' : '#0f172a';

  const nextSoftwareFlag = softwareRenderActive ? 'false' : 'true';
  const gpuBtnLabel = softwareRenderActive
    ? '恢复硬件加速并重启'
    : '以兼容模式重启（禁用硬件加速）';

  const safeTitle = escapeHtml(title);
  const safeSummary = escapeHtml(summary);
  const safeDetail = escapeHtml(detail || '无附加错误堆栈');
  const modeBadge = softwareRenderActive ? '当前：兼容软件渲染模式' : '当前：默认硬件加速模式';

  return `<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <title>HearthPilot-Client · 界面恢复诊断</title>
  <style>
    * { box-sizing: border-box; }
    body {
      margin: 0;
      min-height: 100vh;
      display: flex;
      align-items: center;
      justify-content: center;
      padding: 32px;
      background: ${bg};
      color: ${text};
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
    }
    .card {
      width: 100%;
      max-width: 640px;
      background: ${cardBg};
      border: 1px solid ${border};
      border-radius: 16px;
      padding: 28px 30px;
      box-shadow: 0 20px 50px rgba(0, 0, 0, 0.25);
    }
    .badge {
      display: inline-block;
      font-size: 12px;
      padding: 4px 10px;
      border-radius: 999px;
      background: ${secondaryBg};
      color: ${muted};
      margin-bottom: 12px;
    }
    h1 { margin: 0 0 10px; font-size: 20px; font-weight: 700; }
    p { margin: 0 0 18px; font-size: 14px; line-height: 1.65; color: ${muted}; }
    pre {
      margin: 0 0 20px;
      padding: 12px 14px;
      background: ${codeBg};
      border: 1px solid ${border};
      border-radius: 10px;
      font-size: 12px;
      line-height: 1.5;
      color: ${muted};
      white-space: pre-wrap;
      word-break: break-all;
      max-height: 180px;
      overflow: auto;
    }
    .actions { display: flex; flex-wrap: wrap; gap: 10px; }
    button {
      border: none;
      border-radius: 10px;
      padding: 10px 16px;
      font-size: 13px;
      font-weight: 600;
      cursor: pointer;
      transition: opacity 0.15s ease;
    }
    button:hover { opacity: 0.9; }
    .primary { background: ${primaryBtn}; color: #ffffff; }
    .secondary { background: ${secondaryBg}; color: ${secondaryText}; }
    .hint { margin-top: 16px; font-size: 12px; color: ${muted}; }
  </style>
</head>
<body>
  <div class="card">
    <div class="badge">${escapeHtml(modeBadge)}</div>
    <h1>${safeTitle}</h1>
    <p>${safeSummary}</p>
    <pre>${safeDetail}</pre>
    <div class="actions">
      <button class="primary" onclick="window.hsDesktop?.retryLoadUi ? window.hsDesktop.retryLoadUi() : location.reload()">重试加载界面</button>
      <button class="secondary" onclick="window.hsDesktop?.relaunchSoftwareRender?.(${nextSoftwareFlag})">${escapeHtml(gpuBtnLabel)}</button>
      <button class="secondary" onclick="window.hsDesktop?.openLogsDir?.()">打开日志目录</button>
    </div>
    <div class="hint">若在 Windows 上反复出现白屏或 GPU 崩溃，建议切换「兼容模式（禁用硬件加速）」，并确认安全中心未隔离运行目录。</div>
  </div>
</body>
</html>`;
}

module.exports = {
  CRASH_WINDOW_MS,
  escapeHtml,
  shouldDisableHardwareAcceleration,
  recordCrashAndDecideFallback,
  buildFallbackDiagnosticHtml,
};
