import test from 'node:test';
import assert from 'node:assert/strict';
import path from 'node:path';
import { createRequire } from 'node:module';
import { compareStableRelease } from '../src/releaseUpdates.ts';

const require = createRequire(import.meta.url);
for (const platform of ['darwin', 'win32']) {
  test(platform + ' uses the packaged interpreter and isolates subprocesses from external Python', () => {
    const { bundledRuntime } = require('../../desktop/bundled-runtime.cjs');
    const win = platform === 'win32';
    const p = win ? path.win32 : path.posix;
    const dir = win ? 'D:\\App 中文\\resources' : '/App 目录/Resources';
    const runtime = p.join(dir, 'runtime');
    const project = p.join(dir, 'backend');
    const { cmd, env } = bundledRuntime(dir, project, {
      Path: 'old', PYTHONHOME: '/old', VIRTUAL_ENV: '/old', PYTHONPATH: 'bad',
    }, platform);
    assert.equal(cmd, p.join(runtime, win ? 'python/python.exe' : 'python/bin/python3.12'));
    assert.equal(env.DOTNET_ROOT, p.join(runtime, 'dotnet'));
    assert.equal(env.Path.split(p.delimiter)[0], env.DOTNET_ROOT);
    assert.equal(env.PYTHONNOUSERSITE, '1');
    assert.ok(!env.PYTHONHOME && !env.VIRTUAL_ENV);
    assert.ok(!env.PYTHONPATH.includes('bad'));
    assert.ok(env.PYTHONPATH.includes(p.join(project, 'packages/hshelm-operator/src')));
    if (win) {      assert.equal(env.HS_OCR_MODEL_ROOT, p.join(runtime, 'ocr'));      assert.equal(env.NO_ALBUMENTATIONS_UPDATE, '1');    }
  });
}

test('packaged launches only ask for missing macOS permissions', () => {
  const { startupView } = require('../../desktop/bundled-runtime.cjs');
  assert.equal(startupView('win32', {}), '');
  assert.equal(startupView('darwin', { accessibility: true, screen: true }), '');
  assert.equal(startupView('darwin', { accessibility: true, screen: false }), 'permissions=1');
});

const stable = {
  tag_name: 'v1.10.0',
  assets: [
    { name: 'HearthPilot-Client-Setup-1.10.0-win-x64.exe' },
    { name: 'HearthPilot-Client-1.10.0-arm64.dmg' },
  ],
};

test('compares stable versions numerically and selects the platform installer', () => {
  const windows = compareStableRelease('1.9.2', stable, 'win32');
  assert.equal(windows.status, 'available');
  assert.match(windows.installerUrl, /HearthPilot-Client-Setup-1\.10\.0-win-x64\.exe$/);
  const mac = compareStableRelease('1.10.0-rc.1', stable, 'darwin');
  assert.equal(mac.status, 'available');
  assert.match(mac.installerUrl, /HearthPilot-Client-1\.10\.0-arm64\.dmg$/);
  assert.equal(compareStableRelease('1.9.2', stable, 'other').installerUrl, undefined);
});

test('does not offer a downgrade or treat a pre-release as stable', () => {
  assert.equal(compareStableRelease('1.10.0+local', stable, 'win32').status, 'current');
  assert.equal(compareStableRelease('1.11.0', stable, 'win32').status, 'ahead');
  assert.throws(() => compareStableRelease('1.9.0', { ...stable, prerelease: true }, 'win32'));
});
