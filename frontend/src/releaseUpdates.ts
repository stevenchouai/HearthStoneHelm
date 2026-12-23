const GITHUB_RELEASES = 'https://github.com/xingbofeng/HearthPilot-Client/releases';
const LATEST_RELEASE_API = 'https://api.github.com/repos/xingbofeng/HearthPilot-Client/releases/latest';
const LEGACY_RELEASE_API = 'https://api.github.com/repos/xingbofeng/HearthStoneHelm/releases/latest';

const versionPattern = /^v?(\d+)\.(\d+)\.(\d+)(-[\w.-]+)?(?:\+[\w.-]+)?$/i;

export interface StableRelease {
  version: string;
  status: 'available' | 'current' | 'ahead';
  releaseUrl: string;
  installerUrl?: string;
}

export function compareStableRelease(
  currentVersion: string,
  release: { tag_name?: string; draft?: boolean; prerelease?: boolean; assets?: { name: string }[] },
  platform: 'win32' | 'darwin' | 'other',
): StableRelease {
  const current = versionPattern.exec(currentVersion);
  const tag = release.tag_name ?? '';
  const latest = versionPattern.exec(tag);
  if (!current || !latest || latest[4] || release.draft || release.prerelease) {
    throw new Error('无法识别稳定版版本号，请查看 GitHub 发布页。');
  }

  const version = latest.slice(1, 4).join('.');
  const difference =
    Number(latest[1]) - Number(current[1]) ||
    Number(latest[2]) - Number(current[2]) ||
    Number(latest[3]) - Number(current[3]);
  const status = difference > 0 || (!difference && current[4])
    ? 'available'
    : difference < 0 ? 'ahead' : 'current';
  const candidates = platform === 'win32'
    ? [
        `HearthPilot-Client-Setup-${version}-win-x64.exe`,
        `HearthStoneHelm-Setup-${version}-win-x64.exe`,
      ]
    : platform === 'darwin'
      ? [
          `HearthPilot-Client-${version}-arm64.dmg`,
          `HearthStoneHelm-${version}-arm64.dmg`,
        ]
      : [];
  const matchedInstaller = candidates.find((name) => release.assets?.some((asset) => asset.name === name));
  const releaseTag = encodeURIComponent(tag);
  return {
    version,
    status,
    releaseUrl: `${GITHUB_RELEASES}/tag/${releaseTag}`,
    installerUrl: matchedInstaller
      ? `${GITHUB_RELEASES}/download/${releaseTag}/${matchedInstaller}`
      : undefined,
  };
}

export const LATEST_RELEASE_PAGE = `${GITHUB_RELEASES}/latest`;

export async function getLatestStableRelease(
  currentVersion: string,
  platform: 'win32' | 'darwin' | 'other',
  signal: AbortSignal,
): Promise<StableRelease> {
  const desktop = typeof window !== 'undefined'
    ? (window as unknown as {
        hsDesktop?: {
          isElectron?: boolean;
          rpcInvoke?: (req: { method: string; path: string; timeoutMs?: number }) => Promise<{
            ok?: boolean;
            tag_name?: string;
            draft?: boolean;
            prerelease?: boolean;
            assets?: { name: string }[];
            error?: string;
          }>;
        };
      }).hsDesktop
    : undefined;
  if (desktop?.isElectron && typeof desktop.rpcInvoke === 'function') {
    const res = await desktop.rpcInvoke({
      method: 'GET',
      path: '/api/release/latest',
      timeoutMs: 12000,
    });
    if (signal.aborted) {
      throw new DOMException('Aborted', 'AbortError');
    }
    if (!res?.ok || !res.tag_name) {
      throw new Error(res?.error || '无法连接 GitHub，请稍后重试。');
    }
    return compareStableRelease(currentVersion, res, platform);
  }
  let response: Response | null = null;
  for (const apiUrl of [LATEST_RELEASE_API, LEGACY_RELEASE_API]) {
    try {
      const candidate = await fetch(apiUrl, {
        signal: AbortSignal.any([signal, AbortSignal.timeout(8000)]),
        headers: { Accept: 'application/vnd.github+json' },
      });
      response = candidate;
      if (candidate.ok || candidate.status !== 404) break;
    } catch {
      if (apiUrl === LEGACY_RELEASE_API) {
        throw new Error('无法连接 GitHub，请稍后重试。');
      }
    }
  }
  if (!response) throw new Error('无法连接 GitHub，请稍后重试。');
  if (response.status === 404) throw new Error('GitHub 暂无可用的稳定版。');
  if (!response.ok) throw new Error(`暂时无法查询 GitHub 稳定版（HTTP ${response.status}）。`);
  return compareStableRelease(currentVersion, await response.json(), platform);
}
