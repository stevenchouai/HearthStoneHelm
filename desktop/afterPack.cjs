const { execFileSync } = require('child_process');
const fs = require('fs');
const os = require('os');
const { bundledRuntime } = require('./bundled-runtime.cjs');
const path = require('path');

function findRceditWin() {
  const localAppData = process.env.LOCALAPPDATA || '';
  const cacheRoot = path.join(localAppData, 'electron-builder', 'Cache', 'winCodeSign');
  if (fs.existsSync(cacheRoot)) {
    for (const entry of fs.readdirSync(cacheRoot)) {
      const cand = path.join(cacheRoot, entry, 'rcedit-x64.exe');
      if (fs.existsSync(cand)) return cand;
    }
  }
  return null;
}

function patchWindowsExecutableManifest(context) {
  const exePath = path.join(context.appOutDir, `${context.packager.appInfo.productFilename}.exe`);
  if (!fs.existsSync(exePath)) return;
  const rcedit = findRceditWin();
  if (!rcedit) {
    console.warn('[afterPack] rcedit-x64.exe not found; skipping manifest/icon patch');
    return;
  }
  const iconPath = path.join(__dirname, 'build', 'icon.ico');
  const args = [exePath, '--set-requested-execution-level', 'asInvoker'];
  if (fs.existsSync(iconPath)) {
    args.push('--set-icon', iconPath);
  }
  console.log(`[afterPack] rcedit asInvoker (on-demand UAC) -> ${exePath}`);
  execFileSync(rcedit, args, { stdio: 'inherit' });
}

function detectDefaultLocalIdentity() {
  try {
    const out = execFileSync('security', ['find-identity', '-v', '-p', 'codesigning'], {
      encoding: 'utf8',
    });
    for (const line of out.split(/\r?\n/)) {
      const m = line.match(/"(Apple Development:[^"]+)"/);
      if (m && m[1]) return m[1];
    }
  } catch {
    // Fall back to ad-hoc signing on machines without a local Apple Development cert
  }
  return '-';
}

function verifyBundle(resources) {
  // Keep probes, user data and any caches out of the signed app.
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'hpc-smoke-'));
  try {
    const project = path.join(tmp, 'workspace');
    fs.cpSync(path.join(resources, 'backend'), project, { recursive: true });
    const { cmd, env } = bundledRuntime(resources, project, {
      ...process.env, HOME: tmp, USERPROFILE: tmp, OCR_FRAME_DIR: '0',
    });
    execFileSync(cmd, ['scripts/smoke_runtime.py'], {
      env, cwd: project, timeout: 240000, stdio: 'inherit',
    });
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
}

function isMachO(file) {
  const header = Buffer.alloc(4);
  const fd = fs.openSync(file, 'r');
  try {
    fs.readSync(fd, header, 0, 4, 0);
  } finally {
    fs.closeSync(fd);
  }
  return ['cffaedfe', 'cafebabe', 'cafebabf'].includes(header.toString('hex'));
}

function signRuntime(runtime, args) {
  for (const entry of fs.readdirSync(runtime, { recursive: true, withFileTypes: true })) {
    if (!entry.isFile()) continue;
    const file = path.join(entry.parentPath, entry.name);
    if (!/\.(so|dylib)$/.test(file) && !(fs.statSync(file).mode & 0o111)) continue;
    if (!isMachO(file)) continue;
    const options = path.basename(file) === 'dotnet'
      ? ['--entitlements', path.join(__dirname, 'runtime-entitlements.plist')] : [];
    execFileSync('codesign', [...args, ...options, file]);
  }
}

function signRuntimeExecutables(runtime, args) {
  const candidates = [
    path.join(runtime, 'python', 'bin', 'python3'),
    path.join(runtime, 'dotnet', 'dotnet'),
  ];
  const seen = new Set();
  for (const cand of candidates) {
    if (!fs.existsSync(cand)) continue;
    const real = fs.realpathSync(cand);
    if (seen.has(real) || !fs.statSync(real).isFile() || !isMachO(real)) continue;
    seen.add(real);
    execFileSync('codesign', [...args, real]);
  }
}

exports.default = async function afterPack(context) {
  const win = context.electronPlatformName === 'win32';
  if (context.electronPlatformName !== process.platform || process.arch !== (win ? 'x64' : 'arm64')) {
    throw new Error('Build desktop releases on their native OS and architecture');
  }
  const appName = context.packager.appInfo.productFilename;
  const appPath = path.join(context.appOutDir, `${appName}.app`);
  const resources = win ? path.join(context.appOutDir, 'resources') : path.join(appPath, 'Contents', 'Resources');
  execFileSync('uv', ['run', '--no-project', '--python', '3.12', 'scripts/build_runtime.py', resources], {
    cwd: path.resolve(__dirname, '..'), stdio: 'inherit',
  });
  if (win) {
    patchWindowsExecutableManifest(context);
    verifyBundle(resources);
    return;
  }

  const identity = (
    process.env.CODE_SIGN_IDENTITY ||
    process.env.HS_SIGN_IDENTITY ||
    detectDefaultLocalIdentity()
  ).trim();
  const keychain = (process.env.RELEASE_KEYCHAIN_PATH || '').trim();
  const useHardenedRuntime =
    process.env.CODE_SIGN_HARDENED_RUNTIME === '1' ||
    identity.startsWith('Developer ID Application:');

  const args = ['--force', '--sign', identity];
  if (keychain) {
    args.push('--keychain', keychain);
  }
  if (useHardenedRuntime) {
    args.push('--options', 'runtime', '--timestamp');
  }
  if (useHardenedRuntime) {
    signRuntime(path.join(resources, 'runtime'), args);
  } else if (identity && identity !== '-') {
    signRuntimeExecutables(path.join(resources, 'runtime'), args);
  }
  args.push('--deep', appPath);

  console.log(`[afterPack] codesign (${identity}) -> ${appPath}`);
  execFileSync('codesign', args, { stdio: 'inherit' });
  execFileSync('codesign', ['--verify', '--deep', '--strict', appPath], {
    stdio: 'inherit',
  });
  verifyBundle(resources);
};
