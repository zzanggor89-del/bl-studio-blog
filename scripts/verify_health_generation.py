from __future__ import annotations

import json
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import app


INPUT = ROOT / "data" / "health-regeneration-input.json"
OUTPUT = ROOT / "data" / "health-regenerated-candidate-final.json"
STATUS = ROOT / "data" / "health-regenerated-candidate-final.status.json"


def write_status(**values: object) -> None:
    STATUS.write_text(json.dumps(values, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> None:
    source_data = json.loads(INPUT.read_text(encoding="utf-8"))
    source_query = "건강 식사 운동 수면 습관"
    evergreen = app.evergreen_official_candidates(source_query)
    evergreen_urls = {str(item.get("url") or "") for item in evergreen}
    legacy_sources = [
        item for item in (source_data.get("sources") or [])
        if str(item.get("url") or "") not in evergreen_urls
    ]
    sources = app.enrich_and_rank_sources(
        source_query,
        evergreen + legacy_sources,
        limit=20,
    )
    payload = {
        "keyword": "건강",
        "title": "건강 관리에 도움이 되는 식사·운동·생활 습관 정리",
        "category": "건강",
        "intent": "정보형",
        "length": "long",
        "imageCount": 3,
        "preserveTitle": True,
        "outline": [
            "식사를 제한하기보다 균형과 다양성을 먼저 보는 이유",
            "오래 앉아 있는 시간을 줄이고 움직임을 더하는 방법",
            "수면 시간보다 먼저 살펴볼 규칙적인 생활 리듬",
            "한꺼번에 바꾸지 않고 식사·활동·수면을 기록하는 순서",
            "일상 조정만으로 불편함이 나아지지 않을 때 확인할 곳",
        ],
        "sources": sources,
        "relatedKeywords": ["균형 잡힌 식사", "신체 활동", "수면 습관", "생활 기록"],
    }
    write_status(state="running")
    draft = app.generate_draft(payload)
    OUTPUT.write_text(json.dumps(draft, ensure_ascii=False, indent=2), encoding="utf-8")
    blockers = app.draft_generation_blockers(draft)
    if blockers:
        write_status(
            state="failed",
            provider=(draft.get("ai") or {}).get("provider"),
            title=draft.get("title"),
            chars=(draft.get("contentMetrics") or {}).get("charCountNoWhitespace"),
            blockers=blockers,
            issues=draft.get("contentQualityIssues") or [],
            outline=draft.get("outline") or [],
        )
        raise RuntimeError("생성 결과가 저장 계약을 통과하지 못했습니다: " + ", ".join(blockers[:6]))
    write_status(
        state="complete",
        provider=(draft.get("ai") or {}).get("provider"),
        title=draft.get("title"),
        chars=(draft.get("contentMetrics") or {}).get("charCountNoWhitespace"),
        issues=draft.get("contentQualityIssues") or [],
        outline=draft.get("outline") or [],
    )


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        write_status(state="failed", error=str(exc), traceback=traceback.format_exc())
        raise
