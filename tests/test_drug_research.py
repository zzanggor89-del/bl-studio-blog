from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import app
import drug_research


class DrugResearchTests(unittest.TestCase):
    @staticmethod
    def _magmil_sources() -> list[dict]:
        return [
            {
                "title": "식약처 e약은요 · 마그밀정(수산화마그네슘)",
                "itemName": "마그밀정(수산화마그네슘)",
                "collectionProvider": "MFDS DrbEasyDrugInfoService",
                "type": "official",
                "official": True,
                "excerpt": (
                    "효능·효과: 이 약은 위·십이지장궤양, 위염, 위산과다의 제산작용 및 증상의 개선, 변비증에 사용합니다. "
                    "사용법: 위산과다에는 산화마그네슘으로서 분할 복용합니다. "
                    "주의사항: 신장애, 설사 환자는 이 약을 복용하지 마십시오. "
                    "상호작용: 테트라사이클린계 항생물질을 함께 복용하지 마십시오. "
                    "부작용: 마그네슘 중독증상, 때때로 설사 등이 나타날 수 있습니다. "
                    "보관법: 습기와 빛을 피해 실온에서 보관하십시오."
                ),
                "summary": "마그밀정 공식 사용정보",
            },
            {
                "title": "식약처 의약품 허가정보 · 마그밀정(수산화마그네슘)",
                "itemName": "마그밀정(수산화마그네슘)",
                "collectionProvider": "MFDS DrugPrdtPrmsnInfoService07",
                "type": "official",
                "official": True,
                "ingredients": ["수산화마그네슘", "Magnesium Hydroxide"],
                "excerpt": "제품명: 마그밀정(수산화마그네슘) 주성분: 수산화마그네슘 500mg 성상: 흰색의 원형정제",
                "summary": "마그밀정 허가 주성분 정보",
            },
        ]

    def test_oral_drug_identity_rejects_topical_fallback_contamination(self) -> None:
        issues = app.official_drug_identity_issues(
            "마그밀정 사용법",
            "피부에 소량을 바르고 햇빛 노출을 피하며 수포가 생기는지 확인합니다.",
            self._magmil_sources(),
            "마그밀정",
        )
        self.assertTrue(any("외용제 문장 혼입" in issue for issue in issues))

    @staticmethod
    def _rosex_gel_sources() -> list[dict]:
        return [{
            "title": "식약처 의약품 허가정보 · 로섹스겔0.75%(메트로니다졸)",
            "itemName": "로섹스겔0.75%(메트로니다졸)",
            "collectionProvider": "MFDS DrugPrdtPrmsnInfoService07",
            "type": "official",
            "official": True,
            "ingredients": [
                "[M040170]메트로니다졸",
                "[M007131]정제수",
                "[M040733]프로필렌글리콜",
            ],
            "excerpt": (
                "제품명: 로섹스겔0.75%(메트로니다졸) "
                "주성분: 메트로니다졸 0.75그램, 첨가제: 정제수 "
                "성상: 무색 또는 담황색의 투명한 겔"
            ),
            "summary": "로섹스겔 허가 주성분 및 성상 정보",
        }]

    def test_topical_gel_with_purified_water_is_not_misclassified_as_tablet(self) -> None:
        profile = app.official_drug_identity_profile(self._rosex_gel_sources(), "로섹스 겔")
        self.assertEqual(profile["route"], "topical")
        self.assertIn("겔", profile["routeEvidence"]["topicalForms"])
        self.assertEqual(profile["routeEvidence"]["oralForms"], [])

    def test_topical_gel_allows_normal_skin_reaction_wording(self) -> None:
        issues = app.official_drug_identity_issues(
            "로섹스 겔 사용 후 확인할 점",
            "사용 후 붉어짐 같은 피부 반응이 심해지면 의료진과 상담합니다.",
            self._rosex_gel_sources(),
            "로섹스 겔",
        )
        self.assertFalse(issues)

    def test_oral_drug_allows_skin_adverse_reaction_wording(self) -> None:
        issues = app.official_drug_identity_issues(
            "마그밀정 부작용",
            "복용 후 피부 반응이나 수포가 나타나면 의료진과 상담합니다.",
            self._magmil_sources(),
            "마그밀정",
        )
        self.assertFalse(any("외용제 문장 혼입" in issue for issue in issues))

    def test_oral_drug_allows_eye_drop_support_and_negative_eye_warning(self) -> None:
        issues = app.official_drug_identity_issues(
            "마그밀정 복용 중 건조감 대처",
            (
                "눈이 건조하면 보존제가 없는 인공눈물을 눈에 넣을 수 있습니다. "
                "이 약 자체는 눈에 넣지 말고 정해진 방법대로 복용합니다."
            ),
            self._magmil_sources(),
            "마그밀정",
        )
        self.assertFalse(any("외용제 문장 혼입" in issue for issue in issues))

    def test_oral_drug_still_rejects_actual_eye_administration_instruction(self) -> None:
        issues = app.official_drug_identity_issues(
            "마그밀정 사용법",
            "이 약을 눈에 넣어 점안합니다.",
            self._magmil_sources(),
            "마그밀정",
        )
        self.assertTrue(any("외용제 문장 혼입" in issue for issue in issues))

    def test_topical_drug_rejects_actual_oral_administration_instruction(self) -> None:
        issues = app.official_drug_identity_issues(
            "로섹스 겔 복용법",
            "물과 함께 복용하고 씹지 않고 삼킵니다.",
            self._rosex_gel_sources(),
            "로섹스 겔",
        )
        self.assertTrue(any("경구제 문장 혼입" in issue for issue in issues))

    def test_conflicting_official_route_evidence_stays_unknown(self) -> None:
        sources = self._rosex_gel_sources() + [{
            "title": "식약처 의약품 허가정보 · 예시정",
            "itemName": "예시정",
            "collectionProvider": "MFDS DrugPrdtPrmsnInfoService07",
            "excerpt": "성상: 흰색의 원형 정제",
            "summary": "",
        }]
        profile = app.official_drug_identity_profile(sources, "예시 제품")
        self.assertEqual(profile["route"], "unknown")

    def test_magmil_identity_rejects_magnesium_oxide_supplement_comparison(self) -> None:
        issues = app.official_drug_identity_issues(
            "마그밀정 성분 비교",
            "주성분은 산화마그네슘이며 마그네슘 종류에 따라 흡수와 효과가 다릅니다.",
            self._magmil_sources(),
            "마그밀정",
        )
        self.assertTrue(any("수산화마그네슘" in issue for issue in issues))
        self.assertTrue(any("보충제 종류 비교" in issue for issue in issues))

    def test_official_drug_fallback_is_product_scoped_and_readable(self) -> None:
        result = app.build_official_drug_tistory_fallback(
            {"keyword": "마그밀정", "title": "마그밀정 사용 전 확인"},
            self._magmil_sources(),
            1800,
            app.build_article_plan("마그밀정", "정보형", platform="tistory"),
        )
        self.assertIsNotNone(result)
        content = str(result["content"])
        self.assertIn("위·십이지장궤양", content)
        self.assertIn("테트라사이클린계", content)
        self.assertNotIn("색소 침착", content)
        self.assertNotIn("피부에 소량", content)
        self.assertFalse(app.official_drug_identity_issues(result["title"], content, self._magmil_sources(), "마그밀정"))
        breaks = app.markdown_visual_break_report(content)
        self.assertGreater(breaks["lists"] + breaks["callouts"], 0)

    def test_drug_discovery_prefilter_rejects_common_false_positives(self) -> None:
        for keyword in ("연말정산", "부동산", "고윤정", "행정"):
            self.assertFalse(app.drug_keyword_prefilter(keyword), keyword)
        for keyword in ("에스로반 연고", "소론도정", "아젤리아크림"):
            self.assertTrue(app.drug_keyword_prefilter(keyword), keyword)

    def test_drug_opportunities_require_official_verification_and_keep_demand_order(self) -> None:
        catalog = [
            {"keyword": "아젤리아크림", "total_search": 73460, "pc_search": 1200, "mobile_search": 72260, "monthly_blog_issue": 310, "opportunity_score": 91, "_tier_name": "Gold"},
            {"keyword": "소론도정", "total_search": 29670, "pc_search": 900, "mobile_search": 28770, "monthly_blog_issue": 220, "opportunity_score": 84, "_tier_name": "Silver"},
            {"keyword": "부동산", "total_search": 9999999, "monthly_blog_issue": 1, "opportunity_score": 100},
            {"keyword": "가짜제품크림", "total_search": 90000, "monthly_blog_issue": 10, "opportunity_score": 99},
        ]

        def verified(keyword: str) -> dict:
            if keyword == "가짜제품크림":
                return {"checkedAt": "2026-07-23T12:00:00+09:00", "verified": False, "products": []}
            return {
                "checkedAt": "2026-07-23T12:00:00+09:00",
                "verified": True,
                "products": [{
                    "name": keyword,
                    "manufacturer": "테스트제약",
                    "dosageForm": "크림" if keyword.endswith("크림") else "정",
                    "ingredients": ["테스트성분"],
                }],
            }

        with (
            patch.object(app.KEYWORD_CATALOG, "load", return_value=catalog),
            patch.object(app, "_cached_drug_verification", return_value=None),
            patch.object(app, "_verify_drug_keyword", side_effect=verified),
            patch.object(app, "_store_drug_verifications"),
            patch.dict(os.environ, {"DATA_GO_KR_SERVICE_KEY": "test"}),
        ):
            result = app.drug_keyword_opportunities(limit=10)
        self.assertEqual([row["productName"] for row in result["keywords"]], ["아젤리아크림", "소론도정"])
        self.assertTrue(all(row["officialVerified"] for row in result["keywords"]))
        self.assertTrue(all(len(row["topics"]) == 5 for row in result["keywords"]))
        self.assertTrue(all(topic.get("style") for row in result["keywords"] for topic in row["topics"]))
        self.assertNotIn("부동산", {row["keyword"] for row in result["keywords"]})

    def test_official_export_aliases_never_become_generation_keyword(self) -> None:
        official_name = "도미나크림(히드로퀴논)(수출명:폴리퀸포르테4%크림,DarkfreeCream4%,태극도미나크림)"
        catalog = [{
            "keyword": "도미나크림", "total_search": 82390, "monthly_blog_issue": 552,
            "opportunity_score": 85, "_tier_name": "Gold",
        }]
        verified = {
            "checkedAt": "2026-07-24T01:00:00+09:00",
            "verified": True,
            "products": [{
                "name": official_name, "manufacturer": "태극제약",
                "dosageForm": "크림", "ingredients": ["히드로퀴논"],
            }],
        }
        with (
            patch.object(app.KEYWORD_CATALOG, "load", return_value=catalog),
            patch.object(app, "_cached_drug_verification", return_value=verified),
            patch.dict(os.environ, {"DATA_GO_KR_SERVICE_KEY": "test"}),
        ):
            result = app.drug_keyword_opportunities(limit=1)
        row = result["keywords"][0]
        self.assertEqual(row["keyword"], "도미나크림")
        self.assertEqual(row["productName"], "도미나크림")
        self.assertEqual(row["officialProductName"], official_name)
        self.assertTrue(all(topic["title"].startswith("도미나크림") for topic in row["topics"]))
        self.assertEqual(app.canonical_drug_generation_keyword(official_name), "도미나크림")

    def test_one_keyword_shows_only_one_official_representative(self) -> None:
        catalog = [{
            "keyword": "도미나크림", "total_search": 82390,
            "monthly_blog_issue": 552, "opportunity_score": 85,
        }]
        verified = {
            "checkedAt": "2026-07-24T01:00:00+09:00",
            "verified": True,
            "products": [
                {"name": "도미나크림(히드로퀴논)", "dosageForm": "크림"},
                {"name": "도미나크림2%(히드로퀴논)(수출용)", "dosageForm": "크림"},
            ],
        }
        with (
            patch.object(app.KEYWORD_CATALOG, "load", return_value=catalog),
            patch.object(app, "_cached_drug_verification", return_value=verified),
            patch.dict(os.environ, {"DATA_GO_KR_SERVICE_KEY": "test"}),
        ):
            result = app.drug_keyword_opportunities(limit=12)
        self.assertEqual(len(result["keywords"]), 1)
        self.assertEqual(result["keywords"][0]["keyword"], "도미나크림")

    def test_direct_drug_search_does_not_require_local_catalog_match(self) -> None:
        verified = {
            "checkedAt": "2026-07-30T12:00:00+09:00",
            "verified": True,
            "products": [{
                "name": "타이레놀정500밀리그람(아세트아미노펜)",
                "manufacturer": "한국얀센",
                "dosageForm": "정제",
                "ingredients": ["아세트아미노펜"],
            }],
        }
        with (
            patch.object(app.KEYWORD_CATALOG, "load", return_value=[]),
            patch.object(app, "_verify_drug_keyword", return_value=verified),
            patch.dict(os.environ, {"DATA_GO_KR_SERVICE_KEY": "test"}),
        ):
            result = app.drug_keyword_opportunities("타이레놀정", limit=12)
        self.assertEqual(result["mode"], "direct-search")
        self.assertEqual(result["keywords"][0]["productName"], "타이레놀정")
        self.assertFalse(result["keywords"][0]["demandAvailable"])

    def test_partial_substring_official_match_is_rejected(self) -> None:
        verified = {
            "checkedAt": "2026-07-30T12:00:00+09:00",
            "verified": True,
            "products": [{"name": "바이심바정10/10", "dosageForm": "정"}],
        }
        with (
            patch.object(app.KEYWORD_CATALOG, "load", return_value=[]),
            patch.object(app, "_verify_drug_keyword", return_value=verified),
            patch.dict(os.environ, {"DATA_GO_KR_SERVICE_KEY": "test"}),
        ):
            result = app.drug_keyword_opportunities("이심 사용법", limit=12)
        self.assertEqual(result["keywords"], [])

    def test_default_drug_candidates_exclude_written_and_mix_forms(self) -> None:
        catalog = [
            {"keyword": "이미쓴크림", "total_search": 100000},
            {"keyword": "새로운크림", "total_search": 90000},
            {"keyword": "새로운연고", "total_search": 80000},
            {"keyword": "새로운캡슐", "total_search": 70000},
            {"keyword": "새로운정", "total_search": 60000},
        ]

        def cached(keyword: str, *_args: object, **_kwargs: object) -> dict:
            return {
                "checkedAt": "2026-07-30T12:00:00+09:00",
                "verified": True,
                "products": [{"name": keyword, "dosageForm": app._drug_discovery_form_bucket(keyword)}],
            }

        with (
            patch.object(app.KEYWORD_CATALOG, "load", return_value=catalog),
            patch.object(app, "_drug_discovery_existing_keys", return_value={app._drug_discovery_key("이미쓴크림")}),
            patch.object(app, "_cached_drug_verification", side_effect=cached),
            patch.dict(os.environ, {"DATA_GO_KR_SERVICE_KEY": "test"}),
        ):
            result = app.drug_keyword_opportunities(limit=4)
        names = [row["keyword"] for row in result["keywords"]]
        self.assertNotIn("이미쓴크림", names)
        self.assertGreaterEqual(len({row["dosageForm"] for row in result["keywords"]}), 3)
        self.assertEqual(result["mode"], "daily-diverse")

    def test_dosage_form_topic_is_detected(self) -> None:
        self.assertFalse(drug_research.looks_like_drug_topic("애크논 크림"))
        self.assertTrue(drug_research.may_be_drug_topic("애크논 크림"))
        self.assertTrue(drug_research.looks_like_drug_topic("독시사이클린 정 복용법"))
        self.assertTrue(drug_research.looks_like_drug_topic("아세트아미노펜 복용 전 확인사항"))
        self.assertTrue(drug_research.looks_like_drug_topic("이지엔 식스 비교"))
        self.assertFalse(drug_research.looks_like_drug_topic("실내 자전거 운동"))

    def test_sunscreen_cosmetic_context_overrides_cream_substring(self) -> None:
        self.assertFalse(drug_research.looks_like_drug_topic("제로이드 선크림"))
        self.assertFalse(
            drug_research.looks_like_drug_topic(
                "제로이드 선크림 이지워시, 클렌징 없이 지워도 될까?"
            )
        )
        self.assertFalse(drug_research.looks_like_drug_topic("SPF50+ 자외선 차단제 부작용"))
        self.assertTrue(drug_research.looks_like_drug_topic("의약품 선크림 허가사항"))

    def test_general_topics_and_cosmetics_are_not_confirmed_as_medicine(self) -> None:
        for topic in (
            "제주도 여행 일정 정하는 법",
            "핸드크림 추천",
            "바디로션 비교",
            "액상 세탁세제 고르는 법",
            "젤 네일 제거 방법",
            "헤어 스프레이 사용법",
        ):
            with self.subTest(topic=topic):
                self.assertFalse(drug_research.looks_like_drug_topic(topic))

        for topic in ("타이레놀정", "독시사이클린 정 복용법", "인공눈물 점안액"):
            with self.subTest(topic=topic):
                self.assertTrue(drug_research.looks_like_drug_topic(topic))

    def test_ezn6_alias_expands_to_both_exact_comparison_products(self) -> None:
        candidates = drug_research._query_candidates("이지엔 식스 이브와 프로 비교")
        self.assertEqual(
            candidates[:2],
            [drug_research.EZN6_EVE_PRODUCT, drug_research.EZN6_PRO_PRODUCT],
        )

    def test_tylenol_alias_uses_exact_mfds_product_queries(self) -> None:
        self.assertTrue(drug_research.looks_like_drug_topic("타이레놀"))
        self.assertEqual(
            drug_research._query_candidates("타이레놀 복용량")[:1],
            [drug_research.TYLENOL_TABLET_PRODUCT],
        )
        self.assertEqual(
            drug_research._query_candidates("어린이 타이레놀 160mg 복용량")[:1],
            [drug_research.TYLENOL_CHILD_SUSPENSION_PRODUCT],
        )
        self.assertEqual(
            drug_research._query_candidates("타이레놀 제형별 함량 500mg, 160mg")[:3],
            [
                drug_research.TYLENOL_TABLET_PRODUCT,
                drug_research.TYLENOL_CHILD_SUSPENSION_PRODUCT,
                drug_research.TYLENOL_ER_PRODUCT,
            ],
        )

    def test_ezn6_comparison_collects_both_alias_queries(self) -> None:
        queried: list[str] = []

        def fake_easy(query: str) -> tuple[list[dict], list[dict]]:
            queried.append(query)
            return ([{
                "collectionProvider": "MFDS test",
                "itemName": query,
                "evidenceScope": "approved_consumer_label",
                "url": drug_research.EASY_DRUG_DATASET_URL,
            }], [])

        with (
            patch.dict(os.environ, {"DATA_GO_KR_SERVICE_KEY": "test"}),
            patch.object(drug_research, "_easy_sources", side_effect=fake_easy),
            patch.object(drug_research, "_permit_sources", return_value=[]),
        ):
            sources, audit = drug_research.collect_mfds_drug_sources("이지엔6 이브 vs 이지엔6 프로")
        self.assertEqual(queried[:2], [drug_research.EZN6_EVE_PRODUCT, drug_research.EZN6_PRO_PRODUCT])
        self.assertEqual({row["itemName"] for row in sources}, set(queried[:2]))
        self.assertEqual(audit["resultCount"], 2)

    def test_drug_query_removes_usage_context_before_official_api_search(self) -> None:
        candidates = drug_research._query_candidates("아세트아미노펜 복용 전 확인사항")
        self.assertEqual(candidates[0], "아세트아미노펜")
        self.assertNotIn("아세트아미노펜복용전확인사항", candidates)

    def test_drug_query_removes_compound_dosage_context(self) -> None:
        candidates = drug_research._query_candidates("아세트아미노펜 복용량 확인")
        self.assertEqual(candidates[0], "아세트아미노펜")
        self.assertNotIn("아세트아미노펜복용량확인", candidates)

    def test_mfds_records_become_two_preverified_official_sources(self) -> None:
        easy = {
            "header": {"resultCode": "00"},
            "body": {"items": [{
                "itemName": "애크논크림", "itemSeq": "123", "entpName": "테스트제약",
                "efcyQesitm": "허가된 효능 설명입니다.", "useMethodQesitm": "허가된 사용법 설명입니다.",
                "atpnQesitm": "사용 전 확인할 주의사항입니다.", "seQesitm": "이상반응 설명입니다.",
                "itemImage": "https://example.test/official-product.png",
            }]},
        }
        permit = {
            "header": {"resultCode": "00"},
            "body": {"items": [{
                "item_name": "애크논크림", "item_seq": "123", "entp_name": "테스트제약",
                "main_item_ingr": "이부프로펜피코놀", "storage_method": "실온 보관",
                "chart": "흰색 크림제", "pack_unit": "15그램 튜브",
            }]},
        }

        def fake_get(endpoint: str, _params: dict, timeout: int = 14) -> dict:
            if "DrbEasyDrug" in endpoint:
                return easy
            return permit

        with patch.dict(os.environ, {"DATA_GO_KR_SERVICE_KEY": "test"}), patch.object(drug_research, "_get_json", side_effect=fake_get):
            sources, audit = drug_research.collect_mfds_drug_sources("애크논 크림")
        self.assertEqual(audit["resultCount"], 2)
        self.assertEqual({row["evidenceScope"] for row in sources}, {"approved_consumer_label", "product_authorization"})
        self.assertTrue(all(row["official"] and row["preverifiedBody"] for row in sources))
        self.assertTrue(all(row["publicCitationAllowed"] is False for row in sources))
        self.assertTrue(all(app.source_has_body_summary(row) for row in sources))
        self.assertEqual(sources[0]["referenceImageUrl"], "https://example.test/official-product.png")
        permit_source = next(row for row in sources if row["evidenceScope"] == "product_authorization")
        self.assertEqual(permit_source["appearance"], "흰색 크림제")
        self.assertEqual(permit_source["packageUnit"], "15그램 튜브")

    def test_mfds_catalogue_url_stays_internal_and_is_not_published(self) -> None:
        url = drug_research.EASY_DRUG_DATASET_URL
        source = {
            "title": "식약처 e약은요 · 애크논크림",
            "url": url,
            "type": "official",
            "official": True,
            "publicCitationAllowed": False,
            "excerpt": "효능 효과와 사용법 및 주의사항을 제공하는 공식 API 레코드입니다.",
            "sourceBodyType": "official_api_record",
            "sourceBodyLength": 80,
            "sourceFetchAttempted": True,
            "sourceFetchSucceeded": True,
            "freshness": "current",
            "published": "2026-07-23",
            "usableAsEvidence": True,
        }
        linked = f"사용 전 주의사항을 확인합니다. [식약처 e약은요 · 애크논크림]({url})"
        self.assertEqual(app.materialize_source_citations("사용 전 주의사항을 확인합니다. [S1]", [source]), "사용 전 주의사항을 확인합니다.")
        self.assertEqual(app.strip_non_evidence_source_links(linked, [source]), "사용 전 주의사항을 확인합니다.")
        cleaned = app.sanitize_nonpublic_citations_in_draft({
            "content": linked,
            "sources": [source],
            "document": {
                "references": [{"url": url, "title": source["title"]}],
                "blocks": [{"type": "references", "entries": [{"url": url, "title": source["title"]}]}],
            },
        })
        self.assertNotIn("data.go.kr", cleaned["content"])
        self.assertEqual(cleaned["document"]["references"], [])
        self.assertEqual(cleaned["document"]["blocks"], [])

    def test_permit_detail_keeps_approved_label_and_reader_pdf(self) -> None:
        product = {
            "item_seq": "199907229",
            "item_name": "로섹스겔0.75%(메트로니다졸)",
            "main_item_ingr": "메트로니다졸",
            "chart": "무색 또는 담황색의 투명한 겔",
        }
        detail = {
            **product,
            "ee_doc_data": '<DOC><PARAGRAPH><![CDATA[효능은 주사입니다.]]></PARAGRAPH></DOC>',
            "ud_doc_data": '<DOC><PARAGRAPH><![CDATA[환부를 세정한 후 얇게 바릅니다.]]></PARAGRAPH></DOC>',
            "nb_doc_data": '<DOC><PARAGRAPH><![CDATA[눈과 점막에 닿지 않도록 주의합니다.]]></PARAGRAPH></DOC>',
            "insert_file": "HTTPS://NEDRUG.MFDS.GO.KR/PBP/CMN/PDFDOWNLOAD/199907229/II",
        }

        def fake_get(endpoint: str, _params: dict, timeout: int = 14) -> dict:
            if endpoint.endswith("getDrugPrdtPrmsnInq07"):
                row = product
            elif endpoint.endswith("getDrugPrdtPrmsnDtlInq06"):
                row = detail
            else:
                row = {"ingr_name": "메트로니다졸"}
            return {"body": {"items": [row]}}

        with (
            patch.dict(os.environ, {"DATA_GO_KR_SERVICE_KEY": "test"}),
            patch.object(drug_research, "_get_json", side_effect=fake_get),
        ):
            sources = drug_research._permit_sources("로섹스겔", [])

        self.assertEqual(len(sources), 1)
        source = sources[0]
        self.assertEqual(source["dosageForm"], "겔")
        self.assertIn("효능·효과: 효능은 주사입니다.", source["excerpt"])
        self.assertIn("용법·용량: 환부를 세정한 후 얇게 바릅니다.", source["excerpt"])
        self.assertIn("사용상의 주의사항: 눈과 점막에 닿지 않도록 주의합니다.", source["excerpt"])
        self.assertTrue(source["publicCitationAllowed"])
        self.assertTrue(source["url"].startswith("https://NEDRUG.MFDS.GO.KR/"))
        self.assertEqual(source["catalogueUrl"], drug_research.PERMIT_DATASET_URL)

    def test_every_reader_field_and_editor_package_omit_private_mfds_labels(self) -> None:
        url = drug_research.EASY_DRUG_DATASET_URL
        source = {
            "title": "식약처 e약은요 · 노스카나겔",
            "url": url,
            "type": "official",
            "publicCitationAllowed": False,
            "sourceBodyType": "official_api_record",
            "collectionProvider": "MFDS DrbEasyDrugInfoService",
        }
        dirty = f"사용 전 주의사항입니다. 식약처 e약은요 · 노스카나겔 {url} 다음 문장입니다."
        draft = {
            "content": dirty,
            "contentBlocks": [{"type": "paragraph", "text": dirty}],
            "imagePrompts": [{"sectionEvidence": dirty}],
            "sources": [source],
            "platformVariants": {
                "tistory": {
                    "content": dirty,
                    "contentBlocks": [{"type": "paragraph", "text": dirty}],
                    "sources": [source],
                },
            },
            "documentV3": {
                "title": "노스카나겔 사용 전 확인",
                "sections": [{"sectionId": "s1", "heading": "사용 전 확인"}],
                "references": [{"url": url, "title": source["title"]}],
                "blocks": [
                    {"blockId": "h1", "type": "heading", "sectionId": "s1", "text": "사용 전 확인", "order": 1},
                    {"blockId": "p1", "type": "paragraph", "sectionId": "s1", "text": dirty, "order": 2},
                    {"blockId": "i1", "type": "image", "sectionId": "s1", "file": "/media/example.png", "order": 3},
                    {"blockId": "r1", "type": "references", "entries": [{"url": url, "title": source["title"]}], "order": 4},
                ],
            },
        }
        cleaned = app.sanitize_nonpublic_citations_in_draft(draft)
        public_values = [
            cleaned["content"],
            cleaned["contentBlocks"][0]["text"],
            cleaned["imagePrompts"][0]["sectionEvidence"],
            cleaned["platformVariants"]["tistory"]["content"],
            cleaned["platformVariants"]["tistory"]["contentBlocks"][0]["text"],
            cleaned["documentV3"]["blocks"][1]["text"],
        ]
        self.assertTrue(all("data.go.kr" not in value and "e약은요" not in value for value in public_values))
        package = app.build_server_editor_package(cleaned["documentV3"], sources=[source])
        self.assertNotIn("data.go.kr", package["html"])
        self.assertNotIn("e약은요", package["html"])
        self.assertEqual(len(package["images"]), 1)
        self.assertEqual(package["images"][0]["sectionId"], "s1")

    def test_product_visual_context_uses_verified_form_and_reference_availability(self) -> None:
        context = app.product_visual_context([{
            "collectionProvider": "MFDS DrugPrdtPrmsnInfoService07",
            "itemName": "노스카나겔",
            "manufacturer": "동아제약",
            "dosageForm": "겔",
            "appearance": "흰색의 불투명 겔",
            "packageUnit": "튜브",
            "referenceImageUrl": "https://example.test/product.png",
        }])
        self.assertIn("제품명=노스카나겔", context)
        self.assertIn("제형=겔", context)
        self.assertIn("공식 성상=흰색의 불투명 겔", context)
        self.assertIn("공식 제품 이미지=원본 URL 확보됨", context)

    def test_verified_product_asset_is_direct_and_context_scenes_keep_product_cues_out(self) -> None:
        prompts = app.build_image_prompts(
            "노스카나겔",
            ["상처가 아문 뒤 확인할 점", "사용 중 주의할 변화", "보관 방법"],
            "노스카나겔 사용 전 확인할 기준",
            "## 상처가 아문 뒤 확인할 점\n상처가 완전히 아문 뒤 피부 상태를 살펴봅니다.\n\n## 사용 중 주의할 변화\n붉어짐이나 가려움이 지속되면 사용을 멈춥니다.\n\n## 보관 방법\n직사광선을 피해 보관합니다.",
            3,
            sources=[{
                "collectionProvider": "MFDS DrugPrdtPrmsnInfoService07",
                "itemName": "노스카나겔",
                "dosageForm": "겔",
                "appearance": "흰색의 불투명 겔",
                "packageUnit": "10그램 튜브",
                "referenceImageUrl": "https://example.test/product.png",
            }],
        )
        self.assertEqual(len(prompts), 3)
        self.assertEqual(prompts[0]["sourceAssetMode"], "direct_verified_product_asset")
        self.assertEqual(prompts[0]["referenceImageUrls"], ["https://example.test/product.png"])
        self.assertIn("AI로 편집하거나 재생성하지 않고", prompts[0]["prompt"])
        self.assertTrue(all("제형=겔" not in item["prompt"] for item in prompts[1:]))
        self.assertTrue(all("흰색의 불투명 겔" not in item["prompt"] for item in prompts[1:]))

    def test_promotional_drug_title_is_neutralized(self) -> None:
        sources = [{"collectionProvider": "MFDS DrbEasyDrugInfoService", "itemName": "애크논크림"}]
        title, reason = drug_research.neutralize_unsupported_drug_title(
            "애크논 크림, 바르는 순서만 바꿔도 효과가 달라진다", "애크논 크림", sources
        )
        self.assertEqual(title, "애크논크림, 바르는 순서와 함께 확인할 사용 전 주의점")
        self.assertTrue(reason)

    def test_drug_contract_detects_blog_claims_missing_from_official_label(self) -> None:
        sources = [{
            "collectionProvider": "MFDS DrbEasyDrugInfoService",
            "itemName": "수란트라크림1%(이버멕틴)",
            "type": "official",
            "excerpt": (
                "효능·효과: 성인의 주사로 인한 염증성 병변의 국소 치료. "
                "사용법: 1일 1회 얼굴의 병변 부위에 바릅니다. "
                "주의사항: 이상 반응이 나타나면 의료진과 상의합니다."
            ),
        }]
        gaps = drug_research.drug_contract_evidence_gaps(
            "수란트라크림, 모낭염에 언제까지 발라야 효과를 볼까",
            ["1주일 사용 후 가려움이 줄어드는 시점", "증상이 사라져도 바로 중단하면 안 되는 이유"],
            "수란트라크림",
            sources,
        )
        self.assertTrue(any("모낭염" in item for item in gaps))
        self.assertTrue(any("1주일" in item for item in gaps))
        self.assertTrue(any("중단" in item for item in gaps))

    def test_drug_contract_is_rewritten_to_approved_scope_after_search_gap(self) -> None:
        sources = [{
            "collectionProvider": "MFDS DrbEasyDrugInfoService",
            "itemName": "수란트라크림1%(이버멕틴)",
            "type": "official",
            "excerpt": "효능·효과: 주사로 인한 염증성 병변. 사용법: 1일 1회 사용. 주의사항과 보관법을 확인합니다.",
        }]
        title, outline, report = drug_research.align_drug_article_contract(
            "수란트라크림, 모낭염에 언제까지 발라야 효과를 볼까",
            ["2주 사용 후 완전히 소실된 경우", "중단해도 되는 확실한 신호 3가지"],
            "수란트라크림",
            sources,
        )
        self.assertTrue(report["changed"])
        self.assertIn("허가정보", title)
        self.assertEqual(len(outline), 5)
        self.assertFalse(any("2주" in item or "3가지" in item for item in outline))

    def test_drug_contract_preserves_supported_label_outline(self) -> None:
        sources = [{
            "collectionProvider": "MFDS DrbEasyDrugInfoService",
            "itemName": "수란트라크림1%(이버멕틴)",
            "type": "official",
            "excerpt": "효능·효과와 사용법, 사용 전 주의사항, 상호작용, 부작용, 보관법을 안내합니다.",
        }]
        original_outline = ["허가된 효능·효과", "공식 사용법", "사용 전 주의사항", "보관법"]
        title, outline, report = drug_research.align_drug_article_contract(
            "수란트라크림 허가정보와 사용 전 주의사항",
            original_outline,
            "수란트라크림",
            sources,
        )
        self.assertFalse(report["changed"])
        self.assertEqual(title, "수란트라크림 허가정보와 사용 전 주의사항")
        self.assertEqual(outline, original_outline)


if __name__ == "__main__":
    unittest.main()
