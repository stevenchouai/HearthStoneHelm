#!/usr/bin/env python3
"""Export `packages/hshelm-*` into standalone local Git repositories for RFC M5 GitHub Org split.

Does NOT touch any GitHub remotes or push anything — strictly prepares clean
local Git repositories from the verified monorepo packages when ready to publish.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
PACKAGES = (
    "hshelm-protocol",
    "hshelm-operator",
    "hshelm-strategies",
    "hshelm-sim-pilot",
    "hshelm-strategy-template",
)
IGNORE = shutil.ignore_patterns(
    "__pycache__",
    "*.pyc",
    ".pytest_cache",
    ".venv",
    "bin",
    "obj",
    "*.egg-info",
    ".DS_Store",
)


def export_repos(target_dir: Path) -> None:
    target_dir = target_dir.expanduser().resolve()
    target_dir.mkdir(parents=True, exist_ok=True)
    for pkg in PACKAGES:
        src = REPO_ROOT / "packages" / pkg
        if not src.is_dir():
            raise FileNotFoundError(f"Missing package directory: {src}")
        dst = target_dir / pkg
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(src, dst, ignore=IGNORE)
        subprocess.run(["git", "init", "-b", "main"], cwd=str(dst), check=True, capture_output=True)
        subprocess.run(["git", "add", "."], cwd=str(dst), check=True, capture_output=True)
        subprocess.run(
            ["git", "commit", "-m", f"chore: initial export of {pkg} from HearthPilot-Client monorepo"],
            cwd=str(dst),
            check=True,
            capture_output=True,
        )
        print(f"Exported standalone repo: {dst}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Export SDK packages as standalone local git repos (no remotes)")
    parser.add_argument("--out", type=str, required=True, help="Target directory for exported standalone repos")
    args = parser.parse_args()
    export_repos(Path(args.out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
