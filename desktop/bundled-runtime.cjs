const path = require('node:path');

// Use this same launch environment for the packaged RPC host and the release smoke test.
function bundledRuntime(resources, projectRoot, inherited, platform = process.platform) {
  const win = platform === 'win32';
  const p = win ? path.win32 : path.posix;
  const runtime = p.join(resources, 'runtime');
  const dotnet = p.join(runtime, 'dotnet');
  const cmd = p.join(runtime, win ? 'python/python.exe' : 'python/bin/python3.12');
  const env = { ...inherited };
  const pathKey = Object.keys(env).find((key) => key.toLowerCase() === 'path') || 'PATH';
  for (const key of Object.keys(env)) {
    if (/^(PYTHON(HOME|PATH|USERBASE)|VIRTUAL_ENV|__PYVENV_LAUNCHER__)$/i.test(key)) delete env[key];
  }
  const packages = ['protocol', 'operator', 'strategies', 'sim-pilot'];
  Object.assign(env, {
    [pathKey]: [dotnet, p.dirname(cmd), env[pathKey]].filter(Boolean).join(p.delimiter),
    DOTNET_ROOT: dotnet,
    DOTNET_CLI_TELEMETRY_OPTOUT: '1',
    HPC_RUNTIME: runtime,
    HPC_HOME: projectRoot,
    HPC_PROJECT_ROOT: projectRoot,
    PYTHONNOUSERSITE: '1',
    PYTHONDONTWRITEBYTECODE: '1',
    PYTHONUTF8: '1',
    PYTHONPATH: [
      p.join(projectRoot, 'desktop'),
      ...packages.map((name) => p.join(projectRoot, 'packages', 'hpc-' + name, 'src')),
      p.join(projectRoot, 'scripts'),
    ].join(p.delimiter),
  });
  if (win) {
    env.HS_OCR_MODEL_ROOT = p.join(runtime, 'ocr');
    env.NO_ALBUMENTATIONS_UPDATE = '1';
  }
  return { cmd, env };
}

function startupView(platform, permissions) {
  return platform === 'darwin' && (!permissions.accessibility || !permissions.screen)
    ? 'permissions=1' : '';
}

module.exports = { bundledRuntime, startupView };
