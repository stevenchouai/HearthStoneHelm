#!/usr/bin/env python3
"""Export any official or modded HearthPilot `.pt` checkpoint into a self-contained `.zip` bundle.

Example:
    uv run python scripts/export_portable_model.py \
        --pilot-dir "/path/to/custom-hearthpilot" \
        --ckpt "/path/to/custom-hearthpilot/checkpoints/model.pt" \
        --name "主厨德（魔改便携版）" \
        --deck-name "主厨德" \
        --deck-code "AAECAZICAt3YB6f3Bw71gQfXlwfIrgeqrwesrwfWwAffwAep2Af92QfK5wfl9gep+AeggQicgggAAA==" \
        --out "/path/to/model-portable.zip"
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
for cand in (
    REPO_ROOT / "packages" / "hshelm-protocol" / "src",
    REPO_ROOT / "packages" / "hshelm-operator" / "src",
    REPO_ROOT / "packages" / "hshelm-sim-pilot" / "src",
):
    s = str(cand)
    if cand.is_dir() and s not in sys.path:
        sys.path.insert(0, s)

from hshelm_sim_pilot.portable_model import export_portable_model


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pilot-dir", type=Path, required=True, help="包含 exp/train_autostone.py 的源码目录")
    parser.add_argument("--ckpt", type=Path, required=True, help="待导出的 .pt 权重路径")
    parser.add_argument("--out", type=Path, required=True, help="输出的便携模型 .zip 路径")
    parser.add_argument("--name", default="", help="在 HearthPilot-Client 模型管理中显示的名称")
    parser.add_argument("--deck-name", default="", help="推荐主练卡组名（例如：主厨德）")
    parser.add_argument("--deck-code", default="", help="推荐卡组套牌代码（选填）")
    parser.add_argument(
        "--include-source-pt",
        action="store_true",
        help="是否在 ZIP 内同时附带原始 .pt 文件（默认否，只保留自包含 .pt2 推理图以控制体积）",
    )
    args = parser.parse_args()

    result = export_portable_model(
        pilot_dir=args.pilot_dir,
        ckpt_path=args.ckpt,
        out_zip=args.out,
        display_name=args.name,
        deck_name=args.deck_name,
        deck_code=args.deck_code,
        include_source_pt=args.include_source_pt,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if result.get("warning"):
        print(f"\n⚠️  {result['warning']}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
