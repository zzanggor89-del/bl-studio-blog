from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import app


def main() -> None:
    target = {
        "title": "LG 스마트 도어락 후기 지문으로 열고 LG ThinQ ON AI와 연결하니 우리 집 귀가 루틴이 달라졌어요",
        "keyword": "스마트 도어락",
        "url": "https://blog.naver.com/prism13/224337208584",
    }
    result = app.generate_neighbor_target_drafts(target)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    forbidden = set('"\'.,')
    comment = str(result.get("commentDraft") or "")
    if any(char in forbidden for char in comment):
        raise RuntimeError("댓글 초안에 금지 구두점이 남았습니다")
    if result.get("draftProvider") != "local-template" and not result.get("sourceCharsSent"):
        raise RuntimeError("원문을 읽지 않은 AI 댓글 초안입니다")


if __name__ == "__main__":
    main()
