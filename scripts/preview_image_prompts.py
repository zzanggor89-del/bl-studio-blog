"""Print the production image prompt contract without calling an image provider.

Use this before paying for a generation run. The prompt strings are produced by
the same local builder used by BL Studio, so the output can be copied to Codex
ImageGen for visual inspection without spending LaoZhang or Replicate credits.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

import app  # noqa: E402


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Print BL Studio image prompts without API calls")
    parser.add_argument("--keyword", required=True)
    parser.add_argument("--title", required=True)
    parser.add_argument("--content", default="")
    parser.add_argument("--outline", action="append", default=[])
    parser.add_argument("--image-count", type=int, default=3, choices=range(3, 6))
    args = parser.parse_args()

    prompts = app.build_deterministic_image_prompt_contract(
        keyword=args.keyword,
        outline=args.outline,
        title=args.title,
        content=args.content,
        image_count=args.image_count,
        sources=[],
    )
    print(json.dumps({
        "provider": "codex-imagegen-preview-only",
        "apiCalled": False,
        "promptCount": len(prompts),
        "prompts": prompts,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
