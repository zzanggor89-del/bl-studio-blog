from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import app
from job_store import JobStore
from pipeline_v2 import (
    audit_article_document,
    audit_claim_ledger,
    audit_images,
    build_article_document,
    build_claim_specs,
    build_evidence_catalog,
    build_image_contract,
    build_outline_plan,
    build_pipeline_bundle,
    classify_claim,
    compute_perceptual_hash,
    compile_claim_ledger,
    extract_evidence_items,
    image_fit_score,
    inspect_image_asset,
    invalidate_review_on_change,
    normalize_source_records,
    normalize_tags,
    numeric_tokens,
    parse_legacy_faq,
    quality_state,
    repair_article_document,
    render_platform_document,
    revision_hash,
    split_claim_candidates,
    strip_claim_markers,
    verify_render_manifest,
)


def source(excerpt: str, *, official: bool = True, jurisdiction: str = "KR", **extra):
    return {
        "url": extra.pop("url", "https://example.go.kr/page"),
        "title": extra.pop("title", "공식 안내"),
        "excerpt": excerpt,
        "official": official,
        "sourceType": "official" if official else "blog",
        "publishedAt": extra.pop("publishedAt", "2026-07-20T00:00:00+09:00"),
        "jurisdiction": jurisdiction,
        "accessStatus": "success",
        **extra,
    }


def ledger_for(text: str, sources: list[dict], keyword: str = "건강"):
    catalog = build_evidence_catalog(sources)
    specs = build_claim_specs(catalog)
    annotated = text
    for index, sentence in enumerate(split_claim_candidates(text)):
        matching = next(
            (
                spec for spec in specs
                if spec["canonicalStatement"] == sentence
                or spec["canonicalStatement"] in sentence
                or sentence in spec["canonicalStatement"]
            ),
            None,
        )
        claim_id = matching["claimId"] if matching else f"clm_deadbeef{index}"
        annotated = annotated.replace(sentence, f"{sentence} 〔C:{claim_id}〕", 1)
    ledger = compile_claim_ledger(annotated, catalog, specs, keyword=keyword)
    return ledger


def document_for(markdown: str, outline: list, *, faq_count: int = 0, keyword: str = "주제", ledger=None):
    plan = build_outline_plan(outline, keyword=keyword, faq_required=faq_count > 0, faq_count=faq_count)
    ledger = ledger or {"claims": [], "sources": [], "evidenceItems": []}
    return build_article_document(keyword=keyword, title=f"{keyword} 안내", markdown=markdown, outline_plan=plan, claim_ledger=ledger, platform="naver")


class AOutlineDocumentTests(unittest.TestCase):
    def test_strip_claim_markers_preserves_markdown_heading_boundaries(self) -> None:
        markdown = (
            "도입 문장입니다. 〔C:clm_deadbeef〕\n\n"
            "## 0.25mg와 0.5mg의 약리적 차이\n\n"
            "근거가 연결된 본문입니다. 〔C:clm_cafebabe〕"
        )

        cleaned = strip_claim_markers(markdown)

        self.assertEqual(
            cleaned,
            "도입 문장입니다.\n\n"
            "## 0.25mg와 0.5mg의 약리적 차이\n\n"
            "근거가 연결된 본문입니다.",
        )

    def test_strip_claim_markers_removes_raw_internal_claim_id_lists(self) -> None:
        cleaned = strip_claim_markers(
            "공개 문장입니다. [clm_faa16e712992f353, clm_9470b3c700bde7a5] 다음 문장입니다."
        )

        self.assertEqual(cleaned, "공개 문장입니다. 다음 문장입니다.")

    def test_01_section_id_is_preserved(self):
        plan = build_outline_plan([{"sectionId": "keep", "heading": "첫 항목"}], keyword="x")
        self.assertEqual(plan["sections"][0]["sectionId"], "keep")

    def test_02_more_than_eight_sections_are_not_silently_deleted(self):
        plan = build_outline_plan([f"소제목 {i}" for i in range(10)], keyword="x")
        self.assertEqual(len(plan["sections"]), 10)

    def test_03_faq_and_references_contract_remains_separate(self):
        plan = build_outline_plan(["본문"], faq_required=True, faq_count=3, references_required=True)
        self.assertTrue(plan["faqRequired"] and plan["referencesRequired"])

    def test_03b_public_references_keep_only_used_official_sources(self):
        plan = build_outline_plan(["본문"])
        evidence_ids = [f"e{i}" for i in range(5)]
        source_ids = [f"s{i}" for i in range(5)]
        ledger = {
            "claims": [{"claimId": "clm_ref1", "statement": "자전거 운동은 건강 관리에 도움이 됩니다.", "evidenceIds": evidence_ids, "sourceIds": source_ids}],
            "evidenceItems": [{"evidenceId": evidence_id, "sourceId": source_id} for evidence_id, source_id in zip(evidence_ids, source_ids)],
            "sources": [
                {"sourceId": source_id, "canonicalUrl": f"https://official{i}.go.kr/guide", "title": f"공식 자료 {i}", "official": True}
                for i, source_id in enumerate(source_ids[:4])
            ] + [{"sourceId": source_ids[4], "canonicalUrl": "https://example.com/blog", "title": "일반 블로그", "official": False}],
        }
        document = build_article_document(
            keyword="자전거", title="자전거 안내", markdown="## 본문\n\n자전거 운동은 건강 관리에 도움이 됩니다 〔C:clm_ref1〕.",
            outline_plan=plan, claim_ledger=ledger, platform="naver",
        )
        self.assertEqual(len(document["references"]), 3)
        self.assertTrue(all(item["official"] for item in document["references"]))
        self.assertNotIn("일반 블로그", [item["title"] for item in document["references"]])
        self.assertEqual(len(plan["sections"]), 1)

    def test_04_semantic_duplicate_headings_warn(self):
        plan = build_outline_plan(["혈압 확인 방법", "혈압 확인 방법은 무엇일까"], keyword="혈압")
        self.assertIn("semantic_duplicate_heading", [i["code"] for i in plan["issues"]])

    def test_05_topic_phrase_normalizer_does_not_damage_normal_sentence(self):
        text = "정보를 다루는 주제는 상황에 따라 달라집니다"
        self.assertEqual(app.normalize_generated_topic_phrase(text), text)

    def test_06_empty_outline_hard_blocks_generation(self):
        bundle = build_pipeline_bundle({"keyword": "일반", "title": "제목", "content": "설명입니다.", "outline": []})
        self.assertIn("empty_outline", [i["code"] for i in bundle["documentAudit"]["hardFailures"]])


class BFAQTests(unittest.TestCase):
    def test_07_legacy_q1_q10_qdot_h3_are_recognized(self):
        md = "## FAQ\nQ1. 첫 질문?\nA. 답\nQ10. 열째 질문?\n답\nQ. 일반 질문?\n답\n### 제목형 질문?\n답"
        self.assertEqual(len(parse_legacy_faq(md)), 4)

    def test_08_three_structured_faqs_count_as_three(self):
        md = "## FAQ\nQ1. 하나?\n답 하나\nQ2. 둘?\n답 둘\nQ3. 셋?\n답 셋"
        doc = document_for(md, ["본문"], faq_count=3)
        self.assertEqual(len(doc["faqGroup"]["items"]), 3)

    def test_09_question_without_answer_is_blocked(self):
        md = "## FAQ\nQ1. 답이 없나요?"
        doc = document_for(md, ["본문"], faq_count=1)
        audit = audit_article_document(doc, {"claims": []})
        self.assertIn("faq_answer_missing", [i["code"] for i in audit["hardFailures"]])

    def test_10_faq_count_mismatch_is_blocked(self):
        doc = document_for("## FAQ\nQ1. 하나?\n답", ["본문"], faq_count=3)
        audit = audit_article_document(doc, {"claims": []})
        self.assertIn("faq_count_mismatch", [i["code"] for i in audit["hardFailures"]])

    def test_11_high_risk_faq_without_evidence_is_blocked(self):
        claim = {"claimId": "clm_faq1", "statement": "약은 하루 10mg 복용합니다.", "riskLevel": "high", "status": "unsupported"}
        doc = document_for("## FAQ\nQ1. 얼마나 먹나요?\n약은 하루 10mg 복용합니다 〔C:clm_faq1〕.", ["복용"], faq_count=1, ledger={"claims": [claim], "sources": [], "evidenceItems": []})
        audit = audit_article_document(doc, {"claims": [claim]})
        self.assertIn("high_risk_faq_without_evidence", [i["code"] for i in audit["hardFailures"]])

    def test_12_duplicate_faq_semantics_warn(self):
        md = "## FAQ\nQ1. 혈압은 언제 재나요?\n아침입니다.\nQ2. 혈압을 재는 시간은 언제인가요?\n아침입니다."
        doc = document_for(md, ["본문"], faq_count=2)
        audit = audit_article_document(doc, {"claims": []})
        self.assertIn("duplicate_faq_semantics", [i["code"] for i in audit["warnings"]])

    def test_13_unexpected_faq_warns(self):
        doc = document_for("## FAQ\nQ1. 질문?\n답", ["본문"], faq_count=0)
        audit = audit_article_document(doc, {"claims": []})
        self.assertIn("unexpected_faq", [i["code"] for i in audit["warnings"]])

    def test_unwrapped_faq_headings_are_absorbed_into_one_structured_group(self):
        md = (
            "## 본문\n설명입니다.\n"
            "### Q1. 첫 질문인가요?\n첫 답변입니다.\n"
            "### Q2. 둘째 질문인가요?\n둘째 답변입니다.\n"
            "### Q3. 셋째 질문인가요?\n셋째 답변입니다."
        )
        doc = document_for(
            md,
            ["본문", "Q1. 첫 질문인가요?", "Q2. 둘째 질문인가요?", "Q3. 셋째 질문인가요?"],
            faq_count=3,
        )

        faq_groups = [block for block in doc["blocks"] if block.get("type") == "faq_group"]
        legacy_questions = [
            block for block in doc["blocks"]
            if block.get("type") == "heading" and str(block.get("text") or "").startswith("Q")
        ]
        self.assertEqual(len(faq_groups), 1)
        self.assertEqual(len(faq_groups[0]["items"]), 3)
        self.assertEqual(legacy_questions, [])
        self.assertFalse(any(str(section.get("heading") or "").startswith("Q") for section in doc["sections"]))

    def test_plain_q_lines_are_not_rendered_twice(self):
        doc = document_for(
            "## 본문\n설명입니다.\nQ1. 첫 질문?\n첫 답변\nQ2. 둘째 질문?\n둘째 답변\nQ3. 셋째 질문?\n셋째 답변",
            ["본문"],
            faq_count=3,
        )

        self.assertEqual(sum(block.get("type") == "faq_group" for block in doc["blocks"]), 1)
        self.assertFalse(any(block.get("sectionId") == "faq" and block.get("type") != "faq_group" for block in doc["blocks"]))

    def test_exact_duplicate_faq_question_is_hard_blocked(self):
        doc = document_for(
            "## FAQ\nQ1. 같은 질문인가요?\n첫 답변\nQ2. 같은 질문인가요?\n둘째 답변",
            ["본문"],
            faq_count=2,
        )
        audit = audit_article_document(doc, {"claims": []})

        self.assertIn("duplicate_faq_question", [item["code"] for item in audit["hardFailures"]])


class CClaimSpecTests(unittest.TestCase):
    def test_catalog_creates_atomic_claim_specs(self):
        catalog = build_evidence_catalog([
            source("용법·용량: 이 약은 하루 1회 복용합니다. 부작용: 발진이 나타나면 의료진과 상담합니다.")
        ])
        specs = build_claim_specs(catalog)
        self.assertGreaterEqual(len(specs), 2)
        self.assertTrue(all(item["evidenceIds"] for item in specs))

    def test_explicit_claim_id_compiles_without_text_similarity(self):
        catalog = build_evidence_catalog([source("이 약은 하루 10mg 복용합니다.")])
        spec = build_claim_specs(catalog)[0]
        ledger = compile_claim_ledger(
            f"의료진 지시에 따라 하루 10mg 복용합니다. 〔C:{spec['claimId']}〕",
            catalog,
            [spec],
        )
        self.assertEqual(ledger["claims"][0]["status"], "supported")

    def test_unknown_claim_id_is_rejected(self):
        catalog = build_evidence_catalog([source("이 약은 하루 10mg 복용합니다.")])
        ledger = compile_claim_ledger(
            "이 약은 하루 10mg 복용합니다. 〔C:clm_unknown〕",
            catalog,
            build_claim_specs(catalog),
        )
        self.assertEqual(ledger["claims"][0]["status"], "unsupported")
        self.assertIn("unknown_claim_id", ledger["claims"][0]["supportRejections"])

    def test_number_outside_claim_spec_is_rejected(self):
        catalog = build_evidence_catalog([source("이 약은 하루 10mg 복용합니다.")])
        spec = build_claim_specs(catalog)[0]
        ledger = compile_claim_ledger(
            f"이 약은 하루 15mg 복용합니다. 〔C:{spec['claimId']}〕",
            catalog,
            [spec],
        )
        self.assertEqual(ledger["claims"][0]["status"], "unsupported")
        self.assertIn("numeric_value_outside_claim_spec", ledger["claims"][0]["supportRejections"])

    def test_repeated_claim_id_is_merged_for_storage(self):
        catalog = build_evidence_catalog([source("이 약은 하루 10mg 복용합니다.")])
        spec = build_claim_specs(catalog)[0]
        annotated = (
            f"이 약은 하루 10mg 복용합니다. 〔C:{spec['claimId']}〕\n\n"
            f"핵심 복용량은 하루 10mg입니다. 〔C:{spec['claimId']}〕"
        )
        ledger = compile_claim_ledger(annotated, catalog, [spec])
        self.assertEqual(len(ledger["claims"]), 1)
        self.assertEqual(ledger["claims"][0]["occurrenceCount"], 2)
        self.assertEqual(ledger["claims"][0]["status"], "supported")

    def test_invalid_repeated_claim_marks_merged_claim_unsupported(self):
        catalog = build_evidence_catalog([source("이 약은 하루 10mg 복용합니다.")])
        spec = build_claim_specs(catalog)[0]
        annotated = (
            f"이 약은 하루 10mg 복용합니다. 〔C:{spec['claimId']}〕\n\n"
            f"이 약은 하루 15mg 복용합니다. 〔C:{spec['claimId']}〕"
        )
        ledger = compile_claim_ledger(annotated, catalog, [spec])
        self.assertEqual(len(ledger["claims"]), 1)
        self.assertEqual(ledger["claims"][0]["status"], "unsupported")
        self.assertIn("numeric_value_outside_claim_spec", ledger["claims"][0]["supportRejections"])

    def test_invalid_claim_block_is_regenerated_from_claim_spec(self):
        catalog = build_evidence_catalog([source("이 약은 하루 10mg 복용합니다.")])
        spec = build_claim_specs(catalog)[0]
        annotated = f"## 복용법\n이 약은 하루 15mg 복용합니다. 〔C:{spec['claimId']}〕"
        ledger = compile_claim_ledger(annotated, catalog, [spec])
        doc = document_for(annotated, ["복용법"], ledger=ledger)
        repaired, issues = repair_article_document(doc, ledger)
        paragraph = next(block for block in repaired["blocks"] if block["type"] == "paragraph")
        self.assertEqual(paragraph["text"], f"{spec['canonicalStatement']} 〔C:{spec['claimId']}〕")
        self.assertIn("claim_block_regenerated_from_spec", issues)


class DCholesterolRegressionTests(unittest.TestCase):
    def test_24_cholesterol_faq_is_structured(self):
        md = "## FAQ\nQ1. 콜레스테롤 수치는 어떻게 보나요?\n검사 결과를 의료진과 확인합니다."
        self.assertEqual(len(document_for(md, ["검사"], faq_count=1, keyword="콜레스테롤")["faqGroup"]["items"]), 1)

    def test_25_high_risk_claim_with_zero_official_evidence_hard_blocks(self):
        ledger = ledger_for(
            "이 약의 개선 효과는 15%입니다.",
            [source("이 약의 개선 효과는 15%입니다.", official=False)],
        )
        self.assertTrue(audit_claim_ledger(ledger, topic_risk="high")["hardFailures"])

    def test_26_tistory_variant_uses_same_evidence_gate(self):
        bundle = build_pipeline_bundle({"keyword": "콜레스테롤", "title": "제목", "content": "## 수치\n콜레스테롤이 15% 낮아집니다.", "outline": ["수치"]}, platform="tistory")
        self.assertEqual(bundle["qualityGateV2"]["state"], "hard_block")

    def test_27_image_fit_055_is_not_reused(self):
        asset = {"semanticIntent": "다른 주제", "actualDescription": "다른 사물", "actualAuditStatus": "inspected"}
        result = image_fit_score(asset, {"platformLayoutScore": 1}, {"heading": "콜레스테롤 검사", "semanticIntent": "혈액 검사", "requiredClaimIds": ["c"]})
        self.assertNotEqual(result["decision"], "reuse")

    def test_28_image_fit_085_is_reused(self):
        asset = {"semanticIntent": "혈액 검사 수치", "actualDescription": "혈액 검사 수치 확인", "subject": "혈액 검사", "scenePurpose": "혈액 검사", "claimIds": ["c"], "actualAuditStatus": "inspected"}
        result = image_fit_score(asset, {"platformLayoutScore": 1}, {"heading": "혈액 검사", "semanticIntent": "혈액 검사 수치 확인", "requiredClaimIds": ["c"]})
        self.assertEqual(result["decision"], "reuse")

    def test_29_short_content_is_not_padded_with_fake_faq(self):
        doc = document_for("## 핵심\n짧은 글입니다.", ["핵심"], faq_count=0)
        repaired, _ = repair_article_document(doc)
        self.assertIsNone(repaired["faqGroup"])

    def test_30_factual_failure_wins_over_length_repair(self):
        bundle = build_pipeline_bundle({"keyword": "콜레스테롤", "title": "제목", "content": "## 핵심\n수치가 15% 낮아집니다.", "outline": ["핵심"]})
        self.assertEqual(bundle["qualityGateV2"]["state"], "hard_block")


class EGeneralTopicTests(unittest.TestCase):
    def test_31_travel_price_requires_current_official_evidence(self):
        ledger = ledger_for("입장료는 10,000원입니다.", [source("입장료는 10,000원입니다.", official=False)], keyword="여행지")
        self.assertIn("authoritative_evidence_required", [i["code"] for i in audit_claim_ledger(ledger)["hardFailures"]])

    def test_32_marked_experience_is_allowed_without_official_source(self):
        self.assertEqual(classify_claim("직접 다녀오니 길이 편했습니다."), "experience")

    def test_33_stock_current_value_and_forecast_are_distinct(self):
        self.assertEqual(classify_claim("현재 주가는 10,000원입니다."), "current_market_value")
        self.assertEqual(classify_claim("주가는 오를 것으로 전망합니다."), "return_forecast")

    def test_34_current_value_has_time_source_and_forecast_is_blocked(self):
        ledger = ledger_for("현재 주가는 10,000원입니다. 주가는 반드시 오를 것으로 전망합니다.", [source("2026년 7월 20일 현재 주가는 10,000원입니다.")], keyword="주식")
        codes = [i["code"] for i in audit_claim_ledger(ledger, domain_review_present=True)["hardFailures"]]
        self.assertIn("financial_return_prediction_present", codes)

    def test_35_policy_deadline_links_to_current_notice(self):
        ledger = ledger_for("지원금 신청 마감은 7월 31일입니다.", [source("지원금 신청 마감은 7월 31일입니다.", validUntil="2099-07-31")], keyword="지원금")
        self.assertEqual(ledger["claims"][0]["status"], "supported")

    def test_36_general_life_process_is_medium_risk(self):
        ledger = ledger_for("세탁 전 라벨을 확인하는 것이 필요합니다.", [source("세탁 전 라벨을 확인하는 것이 필요합니다.", official=False)], keyword="세탁")
        self.assertTrue(all(claim["riskLevel"] == "medium" for claim in ledger["claims"]))


class GImageTests(unittest.TestCase):
    def test_numeric_contract_preserves_liquid_dose_and_frequency_units(self):
        tokens = numeric_tokens(
            "성인 1회 20 mL, 소아 1회 13mL로 1일 3~4회 복용합니다."
        )
        self.assertIn("20ml", tokens)
        self.assertIn("13ml", tokens)
        self.assertIn("1회", tokens)
        self.assertIn("1일", tokens)
        self.assertIn("3회", tokens)
        self.assertIn("4회", tokens)
        ledger = compile_claim_ledger(
            "성인 1회 20 mL, 소아 1회 13mL로 1일 3~4회 복용합니다. 〔C:clm_dose〕",
            {"evidenceItems": []},
            [{
                "claimId": "clm_dose",
                "canonicalStatement": "성인 1회 20 mL, 소아 1회 13mL로 1일 3~4회 복용합니다.",
                "allowedNumbers": ["1일"],
                "evidenceIds": [],
                "sourceIds": [],
                "status": "supported",
            }],
            keyword="시럽",
        )
        self.assertEqual(ledger["claims"][0]["status"], "supported")

    def test_43_section_reorder_keeps_section_id_mapping(self):
        sections = build_outline_plan([{"sectionId": "a", "heading": "첫째"}, {"sectionId": "b", "heading": "둘째"}])["sections"]
        draft = {"id": "d", "generatedImages": [{"id": "i", "sectionId": "b", "actualDescription": "둘째 설명", "ocrText": "", "approved": True}]}
        self.assertEqual(build_image_contract(draft, list(reversed(sections)), platform="naver")["placements"][0]["targetSectionId"], "b")

    def test_43b_failed_image_is_excluded_from_contract(self):
        sections = build_outline_plan([{"sectionId": "a", "heading": "첫째"}])["sections"]
        draft = {"id": "d", "generatedImages": [
            {"id": "good", "sectionId": "a", "file": "/media/good.png", "status": "generated"},
            {"id": "failed", "sectionId": "a", "status": "failed"},
        ]}
        result = build_image_contract(draft, sections, platform="naver")
        self.assertEqual([item["assetId"] for item in result["assets"]], ["good"])

    def test_43c_platform_rewrite_remaps_all_images_to_distinct_sections(self):
        sections = build_outline_plan([
            {"sectionId": "t1", "heading": "정의와 범위"},
            {"sectionId": "t2", "heading": "판단 기준"},
            {"sectionId": "t3", "heading": "사용 시점"},
            {"sectionId": "t4", "heading": "주의할 점"},
        ])["sections"]
        draft = {
            "id": "d",
            "generatedImages": [
                {"id": "i1", "sectionId": "old1", "section": "완전히 다른 원고 소제목", "file": "/media/1.png", "status": "generated"},
                {"id": "i2", "sectionId": "old2", "section": "또 다른 소제목", "file": "/media/2.png", "status": "generated"},
                {"id": "i3", "sectionId": "old3", "section": "마지막 원고 소제목", "file": "/media/3.png", "status": "generated"},
            ],
        }
        contract = build_image_contract(draft, sections, platform="tistory")
        targets = [item["targetSectionId"] for item in contract["placements"]]
        self.assertEqual(len(targets), 3)
        self.assertEqual(len(set(targets)), 3)
        self.assertTrue(all(target in {item["sectionId"] for item in sections} for target in targets))
        document = {
            "title": "제목",
            "sections": sections,
            "blocks": [
                {"blockId": f"b{index}", "type": "heading", "level": 2, "text": section["heading"], "sectionId": section["sectionId"], "order": index}
                for index, section in enumerate(sections, 1)
            ],
        }
        rendered = render_platform_document(
            document,
            platform="tistory",
            assets=contract["assets"],
            placements=contract["placements"],
        )
        self.assertEqual(rendered["manifest"]["imageCount"], 3)
        self.assertEqual(contract["representativeAssetId"], "")
        self.assertIn("representative_image_missing", [item["code"] for item in contract["audit"]["manualHolds"]])

    def test_43d_platform_rewrite_never_targets_related_post_footer(self):
        sections = build_outline_plan([
            {"sectionId": "content", "heading": "복용 시간과 간격"},
            {"sectionId": "related", "heading": "함께 보면 좋은 글"},
        ])["sections"]
        draft = {
            "id": "d",
            "generatedImages": [{
                "id": "timing",
                "sectionId": "deleted-section",
                "section": "복용 시간대",
                "file": "/media/timing.png",
                "status": "generated",
            }],
        }
        contract = build_image_contract(draft, sections, platform="tistory")
        self.assertEqual(contract["placements"][0]["targetSectionId"], "content")
        self.assertNotEqual(contract["placements"][0]["targetSectionId"], "related")

    def test_44_deleted_target_section_makes_image_orphan(self):
        doc = {"sections": [], "blocks": [{"type": "image", "sectionId": "gone", "blockId": "i", "order": 1}], "title": "x"}
        repaired, _ = repair_article_document(doc)
        self.assertFalse(repaired["blocks"][0]["render"])

    def test_45_image_implying_forbidden_claim_hard_conflicts(self):
        asset = {"semanticIntent": "건강", "actualDescription": "완치 효과를 보장", "mustNotImply": ["완치"], "actualAuditStatus": "inspected"}
        result = image_fit_score(asset, {}, {"heading": "건강", "semanticIntent": "건강", "requiredClaimIds": []})
        self.assertIn("forbidden_implication", result["hardConflicts"])

    def test_46_visible_old_date_excludes_image(self):
        asset = inspect_image_asset({"ocrText": "2024년 안내", "actualDescription": "안내 이미지"})
        result = image_fit_score(asset, {}, {"heading": "안내", "semanticIntent": "안내", "requiredClaimIds": []})
        self.assertIn("visible_stale_date", result["hardConflicts"])

    def test_47_adjacent_perceptual_duplicates_are_not_reused(self):
        assets = [{"assetId": "a", "perceptualHash": "0000000000000000", "actualAuditStatus": "inspected", "actualDescription": "같은 주제", "semanticIntent": "같은 주제"}, {"assetId": "b", "perceptualHash": "0000000000000000", "actualAuditStatus": "inspected", "actualDescription": "같은 주제", "semanticIntent": "같은 주제"}]
        sections = [{"sectionId": "s", "heading": "같은 주제", "semanticIntent": "같은 주제", "requiredClaimIds": []}]
        audit = audit_images(assets, [{"assetId": "a", "targetSectionId": "s"}, {"assetId": "b", "targetSectionId": "s"}], sections)
        self.assertTrue(any(item.get("assetId") == "b" for item in audit["manualHolds"]))

    def test_48_representative_must_be_approved(self):
        audit = audit_images([{"assetId": "a", "status": "generated", "actualAuditStatus": "inspected"}], [], [], representative_asset_id="a")
        self.assertIn("representative_image_requires_approval", [i["code"] for i in audit["manualHolds"]])

    def test_49_missing_required_representative_is_manual_hold(self):
        audit = audit_images([], [], [], require_representative=True)
        self.assertIn("representative_image_missing", [i["code"] for i in audit["manualHolds"]])

    def test_49b_direct_official_source_cannot_be_representative(self):
        audit = audit_images(
            [{
                "assetId": "official-source",
                "status": "approved",
                "actualAuditStatus": "inspected",
                "provider": "MFDS official source",
                "referenceUsage": "direct",
            }],
            [],
            [],
            representative_asset_id="official-source",
        )
        self.assertIn("representative_image_must_be_generated_cover", [i["code"] for i in audit["hardFailures"]])


class HQualityApprovalTests(unittest.TestCase):
    def test_49b_duplicate_quality_reasons_are_collapsed(self):
        state = quality_state(
            hard_failures=[{"code": "price_claim_without_evidence"}, {"code": "price_claim_without_evidence"}],
            manual_holds=[], review={}, revision_hash_value="r",
        )
        self.assertEqual(len(state["hardFailures"]), 1)
        self.assertEqual(state["hardFailures"][0]["count"], 2)

    def test_50_manual_hold_is_not_auto_publishable(self):
        state = quality_state(hard_failures=[], manual_holds=["review"], review={}, revision_hash_value="r")
        self.assertEqual(state["state"], "manual_hold")

    def test_51_pass_without_human_approval_is_not_publishable(self):
        state = quality_state(hard_failures=[], manual_holds=[], review={}, revision_hash_value="r")
        self.assertEqual(state["state"], "pass_unapproved")

    def test_52_title_change_invalidates_approval(self):
        old = revision_hash({"title": "A", "blocks": []}); new = revision_hash({"title": "B", "blocks": []})
        self.assertEqual(invalidate_review_on_change({"decision": "approved", "approvedRevisionHash": old}, new)["decision"], "invalidated")

    def test_53_image_change_invalidates_approval(self):
        old = revision_hash({"title": "A", "blocks": [], "images": ["1"]}); new = revision_hash({"title": "A", "blocks": [], "images": ["2"]})
        self.assertEqual(invalidate_review_on_change({"decision": "approved", "approvedRevisionHash": old}, new)["decision"], "invalidated")

    def test_54_ymyl_without_domain_reviewer_requires_approvable_review(self):
        audit = audit_claim_ledger({"claims": []}, topic_risk="high", domain_review_present=False)
        self.assertEqual(audit["hardFailures"], [])
        self.assertIn("high_risk_content_review_required", [i["code"] for i in audit["warnings"]])

    def test_54b_unmarked_editorial_transition_creates_no_claim(self):
        catalog = build_evidence_catalog([])
        ledger = compile_claim_ledger(
            "지금부터 허가정보를 기준으로 핵심 내용을 정리해보겠습니다.",
            catalog,
            [],
            keyword="의약품",
        )
        self.assertEqual(ledger["claims"], [])

    def test_55_general_topic_can_be_publish_ready_after_editor_approval(self):
        state = quality_state(hard_failures=[], manual_holds=[], review={"decision": "approved", "approvedRevisionHash": "r"}, revision_hash_value="r")
        self.assertEqual(state["state"], "publish_ready")


class IPublishStateMachineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = JobStore(Path(self.temp.name) / "jobs.db")

    def tearDown(self):
        self.temp.cleanup()

    def ready(self, article="a", platform="naver", revision="r", representative=""):
        draft = {"id": article, "keyword": "일반", "title": "제목", "createdAt": "2026-07-20T00:00:00+09:00"}
        bundle = {"revisionHash": revision, "qualityGateV2": {"state": "pass_unapproved"}, "document": {"schemaVersion": 3, "title": "제목", "blocks": []}, "sourceRecords": [], "evidenceItems": [], "claimLedger": {"claims": []}}
        self.store.save_article_bundle(article, draft, bundle, platform=platform)
        self.store.save_human_review(article_id=article, platform=platform, reviewer_id="editor", decision="approved", revision_hash=revision, review_types=["editorial"])
        self.store.set_document_quality_state(article, platform, revision, "publish_ready")
        return self.store.create_publish_job(article_id=article, platform=platform, revision_hash=revision, desired_settings={"visibility": "public", "representativeAssetId": representative})

    def test_55b_image_contract_replaces_platform_placements(self):
        self.store.save_article_bundle(
            "article",
            {"id": "article", "keyword": "일반", "title": "제목", "createdAt": "2026-07-20T00:00:00+09:00"},
            {"revisionHash": "r", "qualityGateV2": {"state": "pass_unapproved"}, "document": {"schemaVersion": 3, "title": "제목", "blocks": []}, "sourceRecords": [], "evidenceItems": [], "claimLedger": {"claims": []}},
            platform="naver",
        )
        self.store.save_image_assets("article", [{"assetId": "old"}], [{"assetId": "old", "targetSectionId": "a"}], platform="naver")
        self.store.save_image_assets("article", [{"assetId": "new"}], [{"assetId": "new", "targetSectionId": "b"}], platform="naver")
        contract = self.store.image_contract("article", platform="naver")
        self.assertEqual([item["assetId"] for item in contract["assets"]], ["new"])
        self.assertEqual([item["assetId"] for item in contract["placements"]], ["new"])

    def to_submitting(self, job):
        claimed = self.store.claim_due_publish_job("worker", now_utc="2020-01-01T00:00:00+00:00")
        jid = claimed["publishJobId"]
        for state in ("SESSION_CHECKING", "EDITOR_READY", "CONTENT_FILLED", "MEDIA_FILLED", "METADATA_FILLED", "PREVIEW_VERIFIED", "SUBMITTING"):
            self.store.transition_publish_job(jid, state)
        return self.store.get_publish_job(jid)

    def test_56_duplicate_schedule_is_idempotent(self):
        first = self.ready(); second = self.store.create_publish_job(article_id="a", platform="naver", revision_hash="r", desired_settings={"visibility": "public"})
        self.assertEqual(first["publishJobId"], second["publishJobId"])

    def test_57_crash_after_submit_recovers_unconfirmed(self):
        job = self.to_submitting(self.ready())
        result = self.store.recover_expired_publish_leases(now_utc="2026-07-21T00:00:00+00:00")
        self.assertEqual(result["unconfirmed"], 1)
        self.assertEqual(self.store.get_publish_job(job["publishJobId"])["state"], "SUBMITTED_UNCONFIRMED")

    def test_58_existing_remote_post_is_not_republished(self):
        job = self.to_submitting(self.ready())
        self.store.transition_publish_job(job["publishJobId"], "SUBMITTED_UNCONFIRMED")
        published = self.store.reconcile_publish_job(job["publishJobId"], remote_post_url="https://blog.example/post", verification={"contentConfirmed": True, "visibilityConfirmed": True, "remotePublicCheck": {"confirmed": True}})
        self.assertEqual(published["state"], "PUBLISHED")
        self.assertFalse(self.store.claim_due_publish_job("worker"))

    def test_59_expired_lease_is_requeued(self):
        job = self.ready(); self.store.claim_due_publish_job("worker", now_utc="2020-01-01T00:00:00+00:00")
        result = self.store.recover_expired_publish_leases(now_utc="2026-07-21T00:00:00+00:00")
        self.assertEqual(result["requeued"], 1)

    def test_60_login_expiry_does_not_retry_forever(self):
        job = self.ready()
        for _ in range(3):
            claimed = self.store.claim_due_publish_job("worker", now_utc="2026-07-21T00:00:00+00:00")
            self.store.transition_publish_job(claimed["publishJobId"], "FAILED_RETRYABLE")
            self.store.transition_publish_job(claimed["publishJobId"], "QUEUED")
        self.assertFalse(self.store.claim_due_publish_job("worker", now_utc="2026-07-21T00:00:00+00:00"))

    def test_61_captcha_becomes_failed_manual(self):
        job = self.ready(); claimed = self.store.claim_due_publish_job("worker", now_utc="2026-07-21T00:00:00+00:00")
        failed = self.store.transition_publish_job(claimed["publishJobId"], "FAILED_MANUAL", error_code="CAPTCHA")
        self.assertEqual(failed["state"], "FAILED_MANUAL")

    def test_62_tags_are_unicode_normalized_and_deduplicated(self):
        self.assertEqual(normalize_tags(["#건강", "건강", "＃건강", " 혈압 "]), ["건강", "혈압"])

    def test_63_unverified_visibility_cannot_be_published(self):
        job = self.to_submitting(self.ready())
        with self.assertRaises(ValueError):
            self.store.transition_publish_job(job["publishJobId"], "PUBLISHED", remote_post_url="https://x", verification={"contentConfirmed": True})

    def test_64_representative_failure_cannot_be_overwritten_by_publish_success(self):
        job = self.to_submitting(self.ready(representative="img"))
        with self.assertRaises(ValueError):
            self.store.transition_publish_job(job["publishJobId"], "PUBLISHED", remote_post_url="https://x", verification={"contentConfirmed": True, "visibilityConfirmed": True})

    def test_65_platform_states_are_independent(self):
        naver = self.ready(article="a", platform="naver", revision="n")
        tistory = self.ready(article="a", platform="tistory", revision="t")
        claimed = self.store.claim_due_publish_job("worker", now_utc="2026-07-21T00:00:00+00:00")
        self.store.transition_publish_job(claimed["publishJobId"], "FAILED_MANUAL")
        states = {item["platform"]: item["state"] for item in self.store.list_publish_jobs()}
        self.assertEqual(states[claimed["platform"]], "FAILED_MANUAL")
        self.assertEqual(states["tistory" if claimed["platform"] == "naver" else "naver"], "QUEUED")

    def test_66_render_manifest_allows_supplemental_blocks(self):
        manifest = {
            "title": "제목",
            "visibility": "public",
            "blockCount": 2,
            "blockIds": ["intro", "body"],
            "blockTypeCounts": {"paragraph": 2},
        }
        observed = {
            "title": "제목",
            "visibility": "public",
            "blockCount": 4,
            "blockIds": ["intro", "body", "references:heading", "references:items"],
            "blockTypeCounts": {"paragraph": 2, "heading": 1, "references": 1},
        }
        self.assertTrue(verify_render_manifest(manifest, observed)["passed"])

    def test_67_render_manifest_still_rejects_missing_approved_block(self):
        manifest = {
            "title": "제목",
            "visibility": "public",
            "blockCount": 2,
            "blockIds": ["intro", "body"],
            "blockTypeCounts": {"paragraph": 2},
        }
        observed = {
            "title": "제목",
            "visibility": "public",
            "blockCount": 2,
            "blockIds": ["intro", "references:heading"],
            "blockTypeCounts": {"paragraph": 1, "heading": 1},
        }
        audit = verify_render_manifest(manifest, observed)
        self.assertFalse(audit["passed"])
        self.assertIn("content_block_identity_mismatch", audit["failures"])
        self.assertIn("content_block_types_mismatch", audit["failures"])


if __name__ == "__main__":
    unittest.main()
