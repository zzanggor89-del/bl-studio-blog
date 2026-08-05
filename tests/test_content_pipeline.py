from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from content_pipeline import build_document_model, enrich_draft, numeric_fact_tokens, parse_faq_items, remove_unverified_experience
from job_store import JobStore


class ContentPipelineTests(unittest.TestCase):
    def test_document_model_preserves_adaptive_tables_and_list_styles(self) -> None:
        content = """## 선택 기준
| 구분 | 적합한 상황 |
|---|---|
| A | 빠른 확인 |
| B | 자세한 비교 |

## 준비 순서
1. 현재 상태를 적습니다.
2. 선택지를 비교합니다.

## 확인 목록
- [ ] 비용을 확인합니다.
- [ ] 예외 조건을 확인합니다.
"""
        model = build_document_model(keyword="선택", title="선택 기준", markdown=content)
        tables = [block for block in model["blocks"] if block["type"] == "table"]
        lists = [block for block in model["blocks"] if block["type"] == "list"]
        self.assertEqual(tables[0]["columns"][0]["label"], "구분")
        self.assertEqual([block["style"] for block in lists], ["numbered", "checklist"])

    def test_section_id_binds_heading_prompt_and_generated_image(self) -> None:
        content = """도입 문장입니다.

## 식사 구성
채소와 통곡물, 단백질을 한 끼에 균형 있게 구성합니다. 매일의 식사 기록과 몸의 반응을 함께 살펴봅니다.

## 가벼운 활동
식사 뒤 무리하지 않는 범위에서 걷고, 컨디션에 맞게 활동량을 조절합니다. 불편하면 중단하고 상담합니다.
"""
        model = build_document_model(
            keyword="혈당 관리",
            title="혈당 관리와 생활 습관",
            markdown=content,
            outline=["식사 구성", "가벼운 활동"],
            image_prompts=[
                {"section": "식사 구성", "prompt": "balanced vegetables and whole grains meal", "alt": "균형 잡힌 식사"},
                {"section": "가벼운 활동", "prompt": "adult taking a gentle walk after a meal", "alt": "식후 걷기"},
            ],
            generated_images=[
                {"id": "one", "section": "식사 구성", "prompt": "balanced vegetables and whole grains meal", "alt": "균형 잡힌 식사", "file": "one.jpg"},
                {"id": "two", "section": "가벼운 활동", "prompt": "adult taking a gentle walk after a meal", "alt": "식후 걷기", "file": "two.jpg"},
            ],
        )
        sections = {item["heading"]: item for item in model["sections"]}
        self.assertEqual(model["imagePlan"][0]["sectionId"], sections["식사 구성"]["id"])
        self.assertEqual(model["images"][0]["sectionId"], sections["식사 구성"]["id"])
        self.assertEqual(model["images"][1]["sectionId"], sections["가벼운 활동"]["id"])

    def test_unverified_first_person_experience_is_removed(self) -> None:
        content = "제가 직접 먹어 보니 바로 좋아졌습니다.\n\n일반적인 확인 기준을 설명합니다."
        cleaned, removed = remove_unverified_experience(content)
        self.assertNotIn("직접", cleaned)
        self.assertIn("확인 기준", cleaned)
        self.assertEqual(len(removed), 1)

    def test_enriched_draft_exposes_section_quality_and_evidence(self) -> None:
        draft = enrich_draft({
            "keyword": "건강검진",
            "title": "건강검진 결과 확인",
            "content": "## 결과 항목\n검사 결과는 항목별 추세와 현재 상태를 함께 확인합니다. 이상 소견은 의료진과 상의해 해석합니다.\n\n## FAQ\n### Q1. 무엇을 보나요?\n결과지를 확인합니다.",
            "outline": ["결과 항목", "FAQ"],
            "sources": [{"title": "공식 안내", "url": "https://example.org/guide", "published": "2026-07-18", "freshness": "current", "official": True, "summary": "검진 결과 확인 안내"}],
            "imagePrompts": [],
            "generatedImages": [],
            "profile": {"tone": "친절한 정보형"},
        })
        self.assertTrue(draft["document"]["sections"])
        self.assertEqual(draft["document"]["schemaVersion"], 2)
        self.assertTrue(draft["document"]["evidence"][0]["usable"])
        self.assertIn("imageMissing", draft["document"]["quality"])

    def test_atomic_claims_keep_source_and_section_references(self) -> None:
        draft = enrich_draft({
            "id": "claim-test",
            "keyword": "혈압",
            "title": "혈압 기록 기준",
            "content": "## 집에서 기록할 항목\n혈압 기록은 같은 조건에서 남기고 이상이 있으면 의료진과 상담합니다.\n\n## 수치를 해석하는 범위\n측정 결과는 개인 상태와 측정 조건에 따라 달라질 수 있습니다.",
            "outline": ["집에서 기록할 항목", "수치를 해석하는 범위"],
            "sources": [{
                "title": "혈압 공식 안내",
                "url": "https://example.org/blood-pressure",
                "published": "2026-07-20",
                "freshness": "current",
                "official": True,
                "type": "official",
                "summary": "혈압 기록 조건과 상담이 필요한 경우를 안내하는 공식 자료입니다. 개인의 상태와 측정 환경에 따라 해석이 달라질 수 있습니다.",
            }],
            "imagePrompts": [{"section": "집에서 기록할 항목", "prompt": "blood pressure log", "alt": "혈압 기록"}],
            "generatedImages": [],
        })
        self.assertTrue(draft["document"]["claims"])
        self.assertEqual(draft["evidenceLedger"]["schemaVersion"], "1.1.0")
        self.assertIn("claimIds", draft["document"]["sections"][0])
        self.assertIn("claims", draft["evidenceLedger"])
        self.assertTrue(any(item.get("evidenceIds") for item in draft["document"]["claims"]))

    def test_image_contract_marks_low_fit_assets_for_review(self) -> None:
        draft = enrich_draft({
            "keyword": "혈압",
            "title": "혈압 기록 기준",
            "content": "## 기록 조건\n같은 조건에서 측정한 기록을 비교합니다.\n\n## 상담 준비\n기록을 가지고 의료진과 상의합니다.",
            "sources": [],
            "imagePrompts": [{"section": "기록 조건", "prompt": "a blood pressure log", "alt": "기록"}],
            "generatedImages": [{"id": "asset-1", "file": "asset.jpg", "section": "엉뚱한 장소", "prompt": "a random beach", "alt": "해변"}],
        })
        self.assertEqual(draft["document"]["images"][0]["textFree"], True)
        self.assertIn("requiresRegeneration", draft["document"]["images"][0])

    def test_document_block_ids_and_faq_items_are_stable_and_structured(self) -> None:
        content = "## 확인할 항목\n본문 설명입니다.\n\n## FAQ\n### Q1. 무엇을 보나요?\n결과를 확인합니다."
        first = build_document_model(keyword="검진", title="검진 확인", markdown=content)
        second = build_document_model(keyword="검진", title="검진 확인", markdown=content)
        self.assertEqual([item["id"] for item in first["blocks"]], [item["id"] for item in second["blocks"]])
        self.assertEqual(first["faqCount"], 1)
        self.assertTrue(parse_faq_items(content)[0]["complete"])

    def test_unusable_evidence_cannot_support_atomic_claim(self) -> None:
        draft = enrich_draft({
            "keyword": "혈압",
            "title": "혈압 확인",
            "content": "## 확인 기준\n혈압 수치는 조건에 따라 달라질 수 있습니다.",
            "sources": [{
                "title": "날짜 미확인 자료",
                "url": "https://example.org/old",
                "freshness": "undated",
                "summary": "혈압 수치와 측정 조건을 설명하는 자료입니다. 개인 상태를 함께 살펴야 합니다.",
            }],
        })
        self.assertTrue(draft["document"]["claims"])
        self.assertFalse(draft["document"]["claims"][0]["sourceIds"])

    def test_numeric_claim_requires_the_exact_number_in_evidence(self) -> None:
        supported = enrich_draft({
            "keyword": "혈당",
            "title": "혈당 기준 확인",
            "content": "## 확인 기준\n공식 안내에는 120 mg/dL 기준이 제시되어 있습니다.",
            "sources": [{
                "title": "공식 혈당 안내",
                "url": "https://example.org/glucose",
                "published": "2026-07-20",
                "freshness": "current",
                "official": True,
                "type": "official",
                "excerpt": "공식 안내의 기준은 120 mg/dL입니다.",
            }],
        })
        unsupported = enrich_draft({
            "keyword": "혈당",
            "title": "혈당 기준 확인",
            "content": "## 확인 기준\n공식 안내에는 140 mg/dL 기준이 제시되어 있습니다.",
            "sources": [{
                "title": "공식 혈당 안내",
                "url": "https://example.org/glucose",
                "published": "2026-07-20",
                "freshness": "current",
                "official": True,
                "type": "official",
                "excerpt": "공식 안내의 기준은 120 mg/dL입니다.",
            }],
        })
        self.assertEqual(numeric_fact_tokens("120 mg/dL 기준"), ["120mg/dl"])
        self.assertTrue(any(item.get("allowedNumbers") for item in supported["document"]["claims"]))
        self.assertTrue(any(not item.get("sourceIds") for item in unsupported["document"]["claims"] if item.get("claimType") == "numeric_fact"))

    def test_job_store_keeps_stage_checkpoints(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            store = JobStore(Path(folder) / "jobs.db")
            store.save_checkpoint("pipeline-1", "research", {"sources": 4})
            store.save_checkpoint("pipeline-1", "draft", {"draftId": "draft-1"})
            checkpoints = store.checkpoints("pipeline-1")
        self.assertEqual(checkpoints["research"]["payload"]["sources"], 4)
        self.assertEqual(checkpoints["draft"]["payload"]["draftId"], "draft-1")


if __name__ == "__main__":
    unittest.main()
