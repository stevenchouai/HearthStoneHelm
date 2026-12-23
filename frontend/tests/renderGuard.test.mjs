import assert from 'node:assert/strict';
import path from 'node:path';
import test from 'node:test';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const require = createRequire(import.meta.url);
const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, '..', '..');
const {
  CRASH_WINDOW_MS,
  shouldDisableHardwareAcceleration,
  recordCrashAndDecideFallback,
  buildFallbackDiagnosticHtml,
} = require(path.join(REPO_ROOT, 'desktop', 'render-guard.cjs'));

test('shouldDisableHardwareAcceleration honors CLI flags, env var, and persisted prefs', () => {
  assert.equal(shouldDisableHardwareAcceleration({ argv: [], env: {}, prefs: {} }), false);
  assert.equal(shouldDisableHardwareAcceleration({ argv: ['--disable-gpu'], env: {}, prefs: {} }), true);
  assert.equal(shouldDisableHardwareAcceleration({ argv: ['--software-render'], env: {}, prefs: {} }), true);
  assert.equal(
    shouldDisableHardwareAcceleration({ argv: [], env: { HEARTHPILOT_CLIENT_DISABLE_GPU: '1' }, prefs: {} }),
    true
  );
  assert.equal(
    shouldDisableHardwareAcceleration({ argv: [], env: {}, prefs: { disableHardwareAcceleration: true } }),
    true
  );
});

test('recordCrashAndDecideFallback immediately falls back on GPU crash and on 2nd renderer crash in window', () => {
  const t0 = 1_700_000_000_000;

  // Immediate fallback on GPU crash
  const gpuRes = recordCrashAndDecideFallback({}, { type: 'GPU', reason: 'crashed' }, t0);
  assert.equal(gpuRes.shouldFallbackToSoftware, true);
  assert.equal(gpuRes.nextPrefs.disableHardwareAcceleration, true);

  // First renderer crash records timestamp without auto-disabling GPU yet
  const r1 = recordCrashAndDecideFallback({}, { type: 'Renderer', reason: 'crashed' }, t0);
  assert.equal(r1.shouldFallbackToSoftware, false);
  assert.equal(r1.crashCountInWindow, 1);

  // Second renderer crash within 5 minutes triggers automatic software fallback
  const r2 = recordCrashAndDecideFallback(r1.nextPrefs, { type: 'Renderer', reason: 'oom' }, t0 + 30_000);
  assert.equal(r2.shouldFallbackToSoftware, true);
  assert.equal(r2.crashCountInWindow, 2);
  assert.equal(r2.nextPrefs.disableHardwareAcceleration, true);

  // Crashes older than CRASH_WINDOW_MS expire cleanly
  const rOld = recordCrashAndDecideFallback(
    r1.nextPrefs,
    { type: 'Renderer', reason: 'crashed' },
    t0 + CRASH_WINDOW_MS + 1000
  );
  assert.equal(rOld.shouldFallbackToSoftware, false);
  assert.equal(rOld.crashCountInWindow, 1);
});

test('buildFallbackDiagnosticHtml escapes untrusted text and toggles GPU recovery button label', () => {
  const html = buildFallbackDiagnosticHtml({
    title: '加载失败 <script>alert(1)</script>',
    summary: '测试摘要',
    detail: 'ERR_FAILED & <tag>',
    isDark: true,
    softwareRenderActive: false,
  });
  assert.ok(html.includes('&lt;script&gt;alert(1)&lt;/script&gt;'));
  assert.ok(!html.includes('<script>alert(1)</script>'));
  assert.ok(html.includes('以兼容模式重启（禁用硬件加速）'));
  assert.ok(html.includes('relaunchSoftwareRender?.(true)'));

  const swHtml = buildFallbackDiagnosticHtml({
    softwareRenderActive: true,
  });
  assert.ok(swHtml.includes('恢复硬件加速并重启'));
  assert.ok(swHtml.includes('relaunchSoftwareRender?.(false)'));
});
