from __future__ import annotations

import copy
import re
import json
import os
import inspect
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import app
from keyword_harvester import refresh_signal_catalog
from keyword_intelligence import KeywordCatalog
from job_store import JobStore
from pipeline_v2 import (
    build_image_contract,
    build_claim_specs,
    build_evidence_catalog,
    build_pipeline_bundle,
    compile_claim_ledger,
    extract_evidence_items,
    image_fit_score,
    inspect_image_asset,
    numeric_tokens,
    normalize_source_records,
    seo_quality_advisories,
    seo_quality_metadata,
)


class LocalApplicationTests(unittest.TestCase):
    def test_server_browser_uses_full_tistory_fallbacks_and_one_clean_retry(self) -> None:
        source = (app.ROOT / "scripts" / "server-browser-worker.mjs").read_text(encoding="utf-8")
        content = source[source.index("async function setTistoryEditorContent"):source.index("async function verifyEditorPackageDom")]
        self.assertIn("tinymce_api", content)
        self.assertIn("dom_innerhtml", content)
        self.assertIn("exec_command_html", content)
        self.assertIn("expectedTextLength * 0.72", content)
        self.assertNotIn("slice(0, 500)", content)
        command = source[source.index("async function processCommand"):source.index("async function pollCommands")]
        self.assertIn("attempt <= 2", command)
        self.assertIn("resetEditorCycle", command)
        self.assertIn("captureEditorFailure", command)

    def test_server_browser_rejects_extra_rendered_faq_questions(self) -> None:
        source = (app.ROOT / "scripts" / "server-browser-worker.mjs").read_text(encoding="utf-8")
        verifier = source[source.index("async function verifyEditorPackageDom"):source.index("async function ensureTistoryCategory")]
        self.assertIn("observed.faqQuestionCount", verifier)
        self.assertIn("expected.faqQuestionCount", verifier)
        self.assertIn("faq_duplicate", verifier)

    def test_editor_faq_diagnostics_identifies_duplicate_question_identity(self) -> None:
        diagnostics = app.editor_faq_diagnostics([
            {"kind": "heading", "text": "Q1. 같은 질문인가요?"},
            {"kind": "heading", "text": "Q2. 다른 질문인가요?"},
            {"kind": "heading", "text": "Q3. 같은 질문인가요?"},
        ])

        self.assertEqual(diagnostics["questionCount"], 3)
        self.assertEqual(diagnostics["uniqueQuestionCount"], 2)
        self.assertEqual(diagnostics["duplicateQuestionCount"], 1)

    def test_server_engagement_command_launches_a_visible_platform_page(self) -> None:
        source = (app.ROOT / "scripts" / "server-browser-worker.mjs").read_text(encoding="utf-8")
        engagement = source[
            source.index("async function processEngagementSessionCommand"):
            source.index("async function processCommand")
        ]
        self.assertIn("await ensurePage(platform)", engagement)
        self.assertIn("definition.resetUrl || definition.url", engagement)
        self.assertIn("await page.bringToFront()", engagement)
        self.assertIn("state: 'session_ready'", engagement)
        loop = source[source.index("while (true)"):]
        self.assertIn("ROLE_KIND === 'engage'", loop)
        self.assertIn("await pollCommands()", loop)
        polling = source[source.index("async function pollEngagement"):source.index("async function reportProgress")]
        self.assertIn("keepSessionVisible", polling)
        self.assertIn("...current", polling)

    def test_platform_editor_reserves_popup_before_async_packaging_and_restores_button(self) -> None:
        source = (app.ROOT / "static" / "app.js").read_text(encoding="utf-8")
        open_editor = source[source.index("async function openEditor("):source.index("function previewHtml(")]
        self.assertLess(open_editor.index("window.open('about:blank'"), open_editor.index("await getDraft(id)"))
        self.assertIn("reservedEditorWindow", open_editor)
        self.assertIn("renderReservedEditorStatus", open_editor)
        self.assertNotIn("reservedEditorWindow.close()", open_editor)
        self.assertIn("} finally {", open_editor)
        self.assertIn("triggerButton.disabled = false", open_editor)

    def test_settings_session_reserves_server_editor_window_before_api_awaits(self) -> None:
        source = (app.STATIC / "app.js").read_text(encoding="utf-8")
        session = source[source.index("async function openPlatformSession("):source.index("async function savePlatforms(")]
        self.assertLess(session.index("window.open('about:blank'"), session.index("await api('/api/config')"))
        self.assertLess(session.index("window.open('about:blank'"), session.index("await api('/api/editor-transfer'"))
        self.assertIn("reservedEditorWindow.location.replace(browserUrl)", session)
        self.assertIn("새 창이 차단되었습니다", session)
        self.assertIn("renderReservedEditorStatus(reservedEditorWindow, kind, 'failed'", session)

    def test_category_mapping_does_not_treat_cosmetic_cream_as_medicine(self) -> None:
        self.assertNotIn("의약품", app.matched_categories("제로이드 선크림"))
        self.assertNotIn("의약품", app.matched_categories("핸드크림 사용법"))
        self.assertIn("의약품", app.matched_categories("타이레놀정 복용법"))

    def test_numeric_tokens_normalize_official_amount_fields_and_thousands(self) -> None:
        self.assertIn(
            "200mg",
            numeric_tokens("성분 분량 : 200.00 | 단위 : 밀리그램"),
        )
        dosage_tokens = numeric_tokens("1일 최대 1,200 mg까지 안내합니다.")
        self.assertIn("1200mg", dosage_tokens)
        self.assertNotIn("200mg", dosage_tokens)

    def test_claim_specs_include_structured_official_drug_amounts(self) -> None:
        catalog = build_evidence_catalog([{
            "title": "식약처 품목 정보",
            "url": "https://example.go.kr/drug",
            "summary": "주성분 : 이부프로펜 | 분량 : 200.00 | 단위 : 밀리그램",
            "official": True,
            "type": "official",
        }])
        specs = build_claim_specs(catalog)
        self.assertTrue(any("200mg" in (item.get("allowedNumbers") or []) for item in specs))

    def test_multiple_claim_ids_share_numeric_allowlist_within_sentence(self) -> None:
        catalog = build_evidence_catalog([{
            "title": "식약처 성분 정보",
            "url": "https://example.go.kr/drug-comparison",
            "summary": (
                "이지엔6 이브 주성분은 이부프로펜 200mg입니다. "
                "이지엔6 프로 주성분은 덱시부프로펜 300mg입니다."
            ),
            "official": True,
            "type": "official",
        }])
        specs = build_claim_specs(catalog)
        eve = next(item for item in specs if "200mg" in (item.get("allowedNumbers") or []))
        pro = next(item for item in specs if "300mg" in (item.get("allowedNumbers") or []))
        annotated = (
            "이지엔6 이브는 이부프로펜 200mg, 프로는 덱시부프로펜 300mg입니다. "
            f"〔C:{eve['claimId']}〕 〔C:{pro['claimId']}〕"
        )
        ledger = compile_claim_ledger(annotated, catalog, specs)
        self.assertEqual({item["status"] for item in ledger["claims"]}, {"supported"})

    def test_auto_engagement_is_resumed_after_server_restart(self) -> None:
        main_source = inspect.getsource(app.main)
        self.assertIn("resume_auto_engage_if_enabled", main_source)
        stop_source = inspect.getsource(app.AppHandler.do_POST)
        self.assertIn("persist_auto_engage_enabled(False)", stop_source)

    def test_internal_links_use_only_related_posts_from_selected_own_blog(self) -> None:
        settings = {
            "account": {"blogId": "fredby"},
            "tistory": {"blogUrl": "https://trendhouse.tistory.com/"},
        }
        feed_rows = [
            {
                "title": "수란트라크림 사용 조건과 주의사항",
                "url": "https://blog.naver.com/fredby/224359150476",
                "platform": "naver",
                "published": "2026-07-27",
                "summary": "이버멕틴 성분과 주사 피부염 사용 조건을 설명합니다.",
            },
            {
                "title": "제주도 여름 여행 준비",
                "url": "https://blog.naver.com/fredby/224300000001",
                "platform": "naver",
                "published": "2026-07-28",
                "summary": "여행 준비물 안내입니다.",
            },
            {
                "title": "수란트라크림 사용 조건과 주의사항",
                "url": "https://trendhouse.tistory.com/41",
                "platform": "tistory",
                "published": "2026-07-27",
                "summary": "다른 플랫폼의 같은 주제 글입니다.",
            },
        ]
        with (
            patch.object(app, "config_data", return_value=settings),
            patch.object(app, "read_json", return_value=[]),
            patch.object(app, "_own_blog_rss_posts", return_value=feed_rows),
        ):
            rows = app.published_internal_link_candidates(
                "수란트라크림",
                "이버멕틴 성분과 사용 시 주의사항을 확인합니다.",
                platform="naver",
                current_title="수란트라크림 효능과 사용법",
            )
        self.assertEqual([row["url"] for row in rows], ["https://blog.naver.com/fredby/224359150476"])

    def test_internal_links_exclude_current_title_and_append_at_article_bottom(self) -> None:
        settings = {
            "account": {"blogId": "fredby"},
            "tistory": {"blogUrl": "https://trendhouse.tistory.com/"},
        }
        feed_rows = [
            {
                "title": "피나스테리드와 두타스테리드 비교",
                "url": "https://trendhouse.tistory.com/42",
                "platform": "tistory",
                "published": "2026-07-27",
                "summary": "탈모약 선택 기준을 비교합니다.",
            },
            {
                "title": "탈모약 복용 전 확인할 기준",
                "url": "https://trendhouse.tistory.com/39",
                "platform": "tistory",
                "published": "2026-07-26",
                "summary": "피나스테리드 복용 전 확인 사항입니다.",
            },
        ]
        with (
            patch.object(app, "config_data", return_value=settings),
            patch.object(app, "read_json", return_value=[]),
            patch.object(app, "_own_blog_rss_posts", return_value=feed_rows),
        ):
            rows = app.published_internal_link_candidates(
                "피나스테리드",
                "탈모약 복용과 선택 기준을 살펴봅니다.",
                platform="tistory",
                current_title="피나스테리드와 두타스테리드 비교",
            )
        self.assertEqual([row["url"] for row in rows], ["https://trendhouse.tistory.com/39"])
        rendered = app.inject_internal_links("본문 마지막 문단입니다.", rows)
        self.assertTrue(rendered.endswith("[탈모약 복용 전 확인할 기준](https://trendhouse.tistory.com/39)"))
        self.assertEqual(rendered.count("## 함께 보면 좋은 글"), 1)
        self.assertEqual(app.inject_internal_links(rendered, rows), rendered)
        replaced = app.inject_internal_links(
            app.strip_internal_link_section(rendered),
            [{"title": "새 추천 글", "url": "https://trendhouse.tistory.com/50"}],
        )
        self.assertNotIn("trendhouse.tistory.com/39", replaced)
        self.assertIn("trendhouse.tistory.com/50", replaced)

    def test_tistory_internal_links_ignore_stale_published_queue_entries(self) -> None:
        settings = {
            "account": {"blogId": "fredby"},
            "tistory": {"blogUrl": "https://trendhouse.tistory.com/"},
        }
        queue_rows = [{
            "status": "published",
            "title": "삭제된 탈모약 글",
            "publishedUrl": "https://trendhouse.tistory.com/9",
            "platform": "tistory",
        }]
        feed_rows = [{
            "title": "현재 공개 중인 탈모약 글",
            "url": "https://trendhouse.tistory.com/42",
            "platform": "tistory",
            "published": "2026-07-27",
            "summary": "탈모약 선택 기준",
        }]
        with (
            patch.object(app, "config_data", return_value=settings),
            patch.object(app, "read_json", return_value=queue_rows),
            patch.object(app, "_own_blog_rss_posts", return_value=feed_rows),
        ):
            rows = app.published_internal_link_candidates(
                "탈모약",
                "탈모약 선택 기준을 확인합니다.",
                platform="tistory",
            )
        self.assertEqual([row["url"] for row in rows], ["https://trendhouse.tistory.com/42"])

    def test_internal_links_do_not_fall_back_to_broad_category_only(self) -> None:
        settings = {
            "account": {"blogId": "fredby"},
            "mappings": {
                "categories": [{
                    "id": "medicine",
                    "keywords": ["의약품", "약", "허가", "크림", "정제"],
                }],
            },
        }
        feed_rows = [{
            "title": "수란트라크림 사용 전 확인사항",
            "url": "https://blog.naver.com/fredby/123",
            "platform": "naver",
            "published": "2026-07-27",
            "summary": "처방 의약품 사용 안내",
        }]
        with (
            patch.object(app, "config_data", return_value=settings),
            patch.object(app, "read_json", return_value=[]),
            patch.object(app, "_own_blog_rss_posts", return_value=feed_rows),
        ):
            rows = app.published_internal_link_candidates(
                "인테놀정",
                "프로프라놀롤 허가정보를 확인합니다.",
                platform="naver",
                current_title="인테놀정 사용법",
            )
        self.assertEqual(rows, [])

    def test_internal_links_match_verified_topic_family(self) -> None:
        settings = {
            "account": {"blogId": "fredby"},
            "mappings": {"categories": [
                {"id": "current-product", "keywords": ["게보린"]},
                {"id": "published-product", "keywords": ["이지엔6"]},
            ]},
        }
        feed_rows = [{
            "title": "이지엔6 이브와 프로 선택 전 확인사항",
            "url": "https://blog.naver.com/fredby/224359150499",
            "platform": "naver",
            "published": "2026-08-01",
            "summary": "이부프로펜과 덱시부프로펜 계열 진통제의 차이를 설명합니다.",
        }]
        with (
            patch.object(app, "config_data", return_value=settings),
            patch.object(app, "read_json", return_value=[]),
            patch.object(app, "_own_blog_rss_posts", return_value=feed_rows),
        ):
            rows = app.published_internal_link_candidates(
                "게보린정",
                "아세트아미노펜이 포함된 진통제의 성분과 복용 전 확인사항을 살펴봅니다.",
                platform="naver",
                current_title="게보린정 성분과 복용 전 확인사항",
            )
        self.assertEqual([row["url"] for row in rows], ["https://blog.naver.com/fredby/224359150499"])

    def test_saved_draft_related_links_are_refreshed_before_editor_transfer(self) -> None:
        draft = {
            "keyword": "인테놀정",
            "title": "인테놀정 사용법",
            "content": "## 복용 전 확인\n\n공식 허가정보를 확인합니다.",
            "annotatedContent": "## 복용 전 확인\n\n공식 허가정보를 확인합니다.",
        }
        candidates = [{"title": "수란트라크림 사용 전 확인사항", "url": "https://blog.naver.com/fredby/123"}]
        with patch.object(app, "published_internal_link_candidates", return_value=candidates):
            refreshed = app.ensure_draft_internal_links(draft, "naver")
        self.assertIn("## 함께 보면 좋은 글", refreshed["content"])
        self.assertIn("https://blog.naver.com/fredby/123", refreshed["annotatedContent"])
        self.assertEqual(refreshed["relatedPosts"], candidates)
        self.assertEqual(refreshed["relatedPostsPlatform"], "naver")
        self.assertEqual(refreshed["relatedPostsStatus"], "attached")

    def test_related_posts_can_be_injected_into_canonical_document_at_render_time(self) -> None:
        document = {
            "title": "게보린정 확인사항",
            "sections": [{"sectionId": "main", "heading": "핵심 내용", "order": 1}],
            "blocks": [{
                "blockId": "main-heading",
                "sectionId": "main",
                "type": "heading",
                "level": 2,
                "text": "핵심 내용",
                "order": 1,
            }],
        }
        candidates = [{
            "title": "이지엔6 이브와 프로 선택 전 확인사항",
            "url": "https://blog.naver.com/fredby/224359150499",
        }]

        rendered = app.inject_related_posts_into_document(document, candidates)
        package = app.build_server_editor_package(rendered)

        self.assertFalse(any(section.get("heading") == "함께 보면 좋은 글" for section in document["sections"]))
        self.assertEqual(sum(section.get("heading") == "함께 보면 좋은 글" for section in rendered["sections"]), 1)
        related = [block for block in package["blocks"] if block.get("kind") == "related_links"]
        self.assertEqual(len(related), 1)
        self.assertEqual(related[0]["links"][0]["url"], candidates[0]["url"])

    def test_related_post_footer_is_not_a_thin_content_failure(self) -> None:
        content = (
            "첫 번째 도입 문단은 글의 상황과 확인 범위를 충분히 설명합니다.\n\n"
            "두 번째 도입 문단은 독자가 살펴볼 기준과 주의점을 구체적으로 안내합니다.\n\n"
            "## 핵심 확인\n\n"
            + ("검증된 본문 내용을 충분한 길이로 설명합니다. " * 12)
            + "\n\n## 함께 보면 좋은 글\n\n"
            "- [관련 글 제목](https://example.test/related)"
        )

        issues = app.draft_content_quality_issues(content)

        self.assertFalse(any("함께 보면 좋은 글" in issue for issue in issues), issues)

    def test_editor_package_preserves_related_links_as_cards(self) -> None:
        document = {
            "title": "탈모약 비교",
            "keyword": "피나스테리드",
            "sections": [{"sectionId": "related", "heading": "함께 보면 좋은 글"}],
            "blocks": [
                {
                    "blockId": "heading-related",
                    "sectionId": "related",
                    "type": "heading",
                    "level": 2,
                    "order": 1,
                    "text": "함께 보면 좋은 글",
                },
                {
                    "blockId": "links-related",
                    "sectionId": "related",
                    "type": "list",
                    "order": 2,
                    "items": [
                        {"text": "[탈모약 복용 전 확인할 기준](https://trendhouse.tistory.com/39)"},
                        {"text": "[두타스테리드 선택 기준](https://trendhouse.tistory.com/42)"},
                    ],
                },
            ],
        }
        package = app.build_server_editor_package(document)
        related = next(block for block in package["blocks"] if block["kind"] == "related_links")
        self.assertEqual(len(related["links"]), 2)
        self.assertIn("bl-studio-related-posts", package["html"])
        self.assertIn('href="https://trendhouse.tistory.com/39"', package["html"])

    def test_professional_topic_auto_routes_final_draft_to_pro_thinking(self) -> None:
        policy = app.resolve_deepseek_policy(
            "draft",
            {"modelRouting": "auto", "professionalThinking": True},
            "당뇨 약 복용과 부작용",
        )
        self.assertEqual(policy["model"], "deepseek-v4-pro")
        self.assertTrue(policy["thinking"])
        self.assertEqual(policy["risk"]["level"], "professional")

    def test_general_and_platform_stages_stay_on_flash(self) -> None:
        general = app.resolve_deepseek_policy("draft", {"modelRouting": "auto"}, "제주도 여행 준비")
        rewrite = app.resolve_deepseek_policy("platform_rewrite", {"modelRouting": "pro_only"}, "당뇨 약")
        self.assertEqual(general["model"], "deepseek-v4-flash")
        self.assertFalse(general["thinking"])
        self.assertEqual(rewrite["model"], "deepseek-v4-flash")
        self.assertFalse(rewrite["thinking"])

    def test_thinking_payload_and_official_cache_cost(self) -> None:
        payload = app.deepseek_completion_body(
            {"model": "deepseek-v4-pro", "temperature": 0.7, "messages": []},
            thinking=True,
            reasoning_effort="high",
        )
        self.assertEqual(payload["thinking"], {"type": "enabled"})
        self.assertEqual(payload["reasoning_effort"], "high")
        self.assertNotIn("temperature", payload)
        usage = {"cacheHitTokens": 1_000_000, "cacheMissTokens": 0, "outputTokens": 1_000_000}
        self.assertAlmostEqual(app.deepseek_cost_usd("deepseek-v4-pro", usage), 0.873625)

    def test_professional_draft_retry_preserves_pro_but_releases_output_budget(self) -> None:
        policy = app.resolve_deepseek_policy(
            "draft",
            {"modelRouting": "auto", "professionalThinking": True},
            "이소티논 복용과 부작용",
        )
        first = app.deepseek_draft_attempt_mode(policy, 0)
        retry = app.deepseek_draft_attempt_mode(policy, 1)
        self.assertEqual(policy["model"], "deepseek-v4-pro")
        self.assertTrue(first["thinking"])
        self.assertFalse(first["recovery"])
        self.assertFalse(retry["thinking"])
        self.assertTrue(retry["recovery"])

    def test_health_community_queries_expand_the_seed_without_losing_it(self) -> None:
        queries = app.community_search_queries("건강")
        self.assertEqual(queries[0], "건강")
        self.assertIn("건강 관리", queries)
        self.assertIn("건강 식단", queries)
        self.assertTrue(all("건강" in query for query in queries))

    def test_community_collection_fills_requested_new_unique_candidates(self) -> None:
        def fake_search(query: str, limit: int = 10) -> list[dict]:
            suffix = query.replace(" ", "-")
            return [
                {
                    "title": f"{query} 관련 글 {index}",
                    "url": f"https://m.blog.naver.com/{suffix}{index}/22{index:08d}",
                    "summary": f"{query} 공개 글 요약",
                    "platform": "네이버 블로그",
                }
                for index in range(1, 6)
            ]

        excluded = {"https://blog.naver.com/건강1/2200000001"}
        with patch.object(app, "parse_naver_blogs", side_effect=fake_search):
            rows = app.collect_naver_community_posts("건강", 20, excluded)
        self.assertEqual(len(rows), 20)
        self.assertEqual(len({row["url"] for row in rows}), 20)
        self.assertTrue(all(row["url"].startswith("https://blog.naver.com/") for row in rows))

    def test_public_article_extractor_prefers_main_content_over_metadata_and_navigation(self) -> None:
        page = """
        <html><head><meta name="description" content="짧은 검색 설명"></head>
        <body><nav><p>메뉴 바로가기</p></nav>
        <main id="maincontent"><article>
          <h2>식사 원칙</h2>
          <p>건강한 식사는 개인의 상황과 이용 가능한 식재료를 함께 고려합니다.</p>
          <ul><li>다양한 식품을 고르게 선택합니다.</li><li>가공이 적은 식품을 우선합니다.</li></ul>
        </article></main><footer><p>사이트맵</p></footer></body></html>
        """
        text = app.extract_public_article_text(page)
        self.assertIn("식사 원칙", text)
        self.assertIn("다양한 식품", text)
        self.assertNotIn("메뉴 바로가기", text)
        self.assertNotIn("사이트맵", text)

    def test_source_page_details_uses_article_body_before_meta_description(self) -> None:
        page = """
        <html><head><meta property="og:description" content="한 문장 설명"></head>
        <body><article class="sf-detail-body-wrapper">
          <h2>Key facts</h2><p>This is a sufficiently detailed public guidance paragraph about balanced meals and daily activity.</p>
          <p>A second paragraph explains context, limitations, and practical considerations for readers.</p>
        </article></body></html>
        """
        with patch.object(app, "fetch_text", return_value=page):
            details = app.source_page_details("https://example.org/guidance", limit=500)
        self.assertEqual(details["bodySource"], "article")
        self.assertIn("Key facts", details["excerpt"])
        self.assertNotEqual(details["excerpt"], "한 문장 설명")
        self.assertGreater(details["fullLength"], 120)

    def test_source_markers_become_exact_collected_links(self) -> None:
        sources = [
            {"title": "건강한 식사", "url": "https://www.who.int/healthy-diet"},
            {"title": "수면 안내", "url": "https://www.nhs.uk/sleep"},
        ]
        rendered = app.materialize_source_citations(
            "식사 원칙은 상황에 따라 적용합니다. [S1]\n\n두 자료를 함께 확인했습니다. [S1, S2]",
            sources,
        )
        self.assertIn("[WHO 원문](https://www.who.int/healthy-diet)", rendered)
        self.assertIn("[NHS 원문](https://www.nhs.uk/sleep)", rendered)
        self.assertNotIn("[S1]", rendered)

    def test_unknown_source_marker_is_not_published_as_broken_link(self) -> None:
        rendered = app.materialize_source_citations("확인 문장입니다. [S9]", [])
        self.assertNotIn("S9", rendered)

    def test_blog_source_marker_is_not_materialized_as_factual_citation(self) -> None:
        sources = [{
            "title": "개인 건강 후기",
            "url": "https://blog.naver.com/example/1",
            "type": "blog",
        }]
        rendered = app.materialize_source_citations("건강 효과가 확인됩니다. [S1]", sources)
        self.assertNotIn("blog.naver.com", rendered)
        self.assertNotIn("개인 건강 후기", rendered)

    def test_blog_source_is_not_attached_by_claim_ledger(self) -> None:
        url = "https://blog.naver.com/example/1"
        sources = [{
            "title": "개인 건강 후기",
            "url": url,
            "type": "blog",
            "summary": "식사 기록은 건강 관리에 도움이 됩니다.",
            "excerpt": "식사 기록은 건강 관리에 도움이 됩니다.",
        }]
        rendered = app.normalize_evidence_links("식사 기록은 건강 관리에 도움이 됩니다.", sources)
        self.assertNotIn(url, rendered)

    def test_blog_link_does_not_launder_unsupported_health_claim(self) -> None:
        url = "https://blog.naver.com/example/1"
        sources = [{
            "title": "개인 건강 후기",
            "url": url,
            "type": "blog",
            "summary": "개인의 생활 습관 후기입니다.",
            "excerpt": "개인의 생활 습관 후기입니다.",
        }]
        content = f"한 가지 식품만 먹으면 건강이 개선됩니다. [후기]({url})"
        cleaned = app.strip_non_evidence_source_links(content, sources)
        self.assertNotIn(url, cleaned)
        issues = app.generated_evidence_scope_issues(cleaned, sources, force_ymyl=True)
        self.assertTrue(any("근거" in item for item in issues))

    def test_source_marker_on_heading_is_removed_instead_of_becoming_a_link(self) -> None:
        rendered = app.materialize_source_citations(
            "## 식사 선택 기준 [S1]\n\n근거 문장입니다. [S1]",
            [{"title": "WHO 식사 원칙", "url": "https://www.who.int/example"}],
        )
        self.assertIn("## 식사 선택 기준\n", rendered)
        self.assertNotIn("## 식사 선택 기준 [", rendered)
        self.assertIn("[WHO 원문](https://www.who.int/example)", rendered)

    def test_health_heading_is_not_treated_as_an_unsupported_fact_claim(self) -> None:
        content = "## 건강을 위해 먼저 확인할 항목\n\n오늘의 식사와 활동을 한 줄씩 기록해 본다."
        issues = app.generated_evidence_scope_issues(content, [], force_ymyl=True)
        self.assertFalse(any(issue.startswith("근거 없는 사실 주장") for issue in issues))

    def test_compact_final_h2_is_allowed_after_substantial_article(self) -> None:
        content = (
            "## 비교할 조건\n" + ("현재 상황을 항목별로 나누어 적고 서로 다른 조건을 차분히 비교합니다. " * 5)
            + "\n\n## 지금 확인할 한 가지\n오늘 바로 확인할 항목 하나를 골라 메모해 두고, 다음 선택 전에 그 기록을 다시 살펴봅니다."
        )
        issues = app.draft_content_quality_issues(content)
        self.assertFalse(any("지금 확인할 한 가지" in issue for issue in issues))

    def test_article_plan_exposes_topic_specific_original_contribution(self) -> None:
        plan = app.build_article_plan("고혈압", "정보형", title="고혈압 기록을 시작하기 전에 확인할 기준", outline=["집에서 기록할 항목", "진료 전에 물어볼 질문"])
        self.assertTrue(plan.get("uniqueContribution"))
        self.assertIn("고혈압", plan["uniqueContribution"])

    def test_faq_contract_requires_three_or_four_topic_specific_items(self) -> None:
        ordinary = app.build_article_plan(
            "건강",
            "정보형",
            title="식사 운동 생활 습관을 기록하는 방법",
            outline=["식사 기록", "활동 기록", "수면 기록"],
        )
        question_led = app.build_article_plan(
            "건강",
            "정보형",
            title="건강 기록에서 자주 묻는 질문",
            outline=["기록을 시작하는 순서", "자주 묻는 질문"],
        )
        self.assertIn(ordinary["faqCount"], {3, 4})
        self.assertEqual(question_led["faqCount"], 3)

    def test_editor_package_places_related_posts_after_faq(self) -> None:
        document = {
            "title": "의약품 확인",
            "keyword": "의약품",
            "sections": [
                {"sectionId": "related", "heading": "함께 보면 좋은 글"},
            ],
            "blocks": [
                {
                    "blockId": "related-heading",
                    "sectionId": "related",
                    "type": "heading",
                    "level": 2,
                    "order": 1,
                    "text": "함께 보면 좋은 글",
                },
                {
                    "blockId": "related-links",
                    "sectionId": "related",
                    "type": "list",
                    "order": 2,
                    "items": [{"text": "[관련 글](https://example.com/post)"}],
                },
                {
                    "blockId": "faq",
                    "sectionId": "faq",
                    "type": "faq_group",
                    "order": 3,
                    "items": [
                        {
                            "question": "무엇을 확인하나요?",
                            "answerBlocks": [{"type": "paragraph", "text": "공식 허가정보를 확인합니다."}],
                        }
                    ],
                },
            ],
        }

        rendered = app.build_server_editor_package(document)["html"]

        self.assertLess(rendered.index("자주 묻는 질문"), rendered.index("함께 보면 좋은 글"))

    def test_layout_plan_is_topic_led_not_a_fixed_decoration_quota(self) -> None:
        comparison = app.build_article_plan(
            "실내 자전거",
            "정보형",
            title="헬스장 자전거와 가정용 자전거의 차이",
            outline=["비용과 공간 비교", "선택 기준"],
        )
        narrative = app.build_article_plan(
            "제주 여행",
            "후기·경험형",
            title="비 오는 제주에서 보낸 하루",
            outline=["아침 풍경", "천천히 걸은 길"],
        )
        self.assertTrue(comparison["layoutPlan"]["table"]["allowed"])
        self.assertFalse(narrative["layoutPlan"]["table"]["allowed"])
        self.assertTrue(narrative["layoutPlan"]["preferPlainParagraphs"])

    def test_compatibility_parser_preserves_table_checklist_and_callout(self) -> None:
        content = """## 비교
| 항목 | 설명 |
|---|---|
| 비용 | 확인 필요 |

- [ ] 비용 확인

> 중요한 주의점
"""
        blocks = app.parse_content_blocks(content)
        self.assertTrue(any(block["type"] == "table" for block in blocks))
        self.assertTrue(any(block["type"] == "list" and block.get("style") == "checklist" for block in blocks))
        self.assertTrue(any(block["type"] == "quote" for block in blocks))
        self.assertIn("> 중요한 주의점", app.normalize_draft_markdown(content))

    def test_markdown_normalizer_removes_malformed_citation_particles_only(self) -> None:
        content = (
            "제품이 허가되었습니다%이. %이 위약 대조 결과를 확인합니다%이.\n"
            "- [ ] 사용 전 알레르기 병력이 있는지 확인합니다%이\n"
            "농도는 1% 이상이며 제품명은 수란트라크림1%입니다."
        )
        normalized = app.normalize_draft_markdown(content)
        self.assertNotIn("%이", normalized)
        self.assertIn("1% 이상", normalized)
        self.assertIn("수란트라크림1%입니다", normalized)

    def test_inline_mfds_percent_product_citation_leaves_no_label_fragment(self) -> None:
        content = (
            "허가되었습니다. "
            "[식약처 의약품 허가정보 · 수란트라크림1%이]"
            "(https://NEDRUG.MFDS.GO.KR/PBP/CMN/PDFDOWNLOAD/201605345/II)"
        )
        cleaned = app.strip_inline_source_links(content, [])
        self.assertEqual(cleaned, "허가되었습니다.")
        self.assertNotIn("%이", cleaned)

    def test_non_evidence_cleanup_preserves_complete_public_mfds_link(self) -> None:
        url = "https://NEDRUG.MFDS.GO.KR/PBP/CMN/PDFDOWNLOAD/198501028/UD"
        source = {
            "title": "식약처 의약품 허가정보 · 미노씬캡슐50mg",
            "url": url,
            "type": "official",
            "official": True,
            "publicCitationAllowed": True,
        }
        content = f"허가정보를 확인합니다. [식약처 의약품 허가정보 · 미노씬캡슐50mg]({url})"
        cleaned = app.strip_non_evidence_source_links(content, [source])
        self.assertIn(f"[식약처 의약품 허가정보 · 미노씬캡슐50mg]({url})", cleaned)
        self.assertNotIn("[]()", cleaned)

    def test_public_citation_cleanup_removes_legacy_empty_links(self) -> None:
        cleaned = app.strip_inline_source_links("허가사항입니다[](). 다음 문장입니다.", [])
        self.assertEqual(cleaned, "허가사항입니다. 다음 문장입니다.")

    def test_structured_outline_is_safe_for_platform_prompt_rendering(self) -> None:
        rows = [
            {"sectionId": "a", "heading": "첫 번째 판단 기준"},
            {"sectionId": "b", "title": "두 번째 확인 항목"},
        ]
        self.assertEqual(app.outline_heading_texts(rows), ["첫 번째 판단 기준", "두 번째 확인 항목"])
        plan = app.build_article_plan("건강", "정보형", outline=rows, platform="tistory")
        self.assertEqual(plan["outline"], ["첫 번째 판단 기준", "두 번째 확인 항목"])

    def test_korean_keyword_particle_is_natural(self) -> None:
        self.assertEqual(app.korean_object_phrase("건강"), "건강을")
        self.assertEqual(app.korean_object_phrase("다이어트"), "다이어트를")
        outline = app.fallback_topic_outline("건강", "건강 생활 습관", "정보형")
        self.assertTrue(all("건강를" not in item for item in outline))

    def test_broad_keyword_does_not_admit_unrelated_official_source(self) -> None:
        sources = [
            {
                "title": "건강보험 자격득실 확인서 발급",
                "summary": "직장 가입 이력과 자격 변동을 확인하는 행정 안내이며 온라인 발급과 제출 방법을 설명하는 정부 민원 자료입니다",
                "excerpt": "자격득실 확인서를 온라인으로 발급하고 제출 기관에 전달하는 행정 절차를 단계별로 안내합니다",
                "url": "https://example.go.kr/insurance-certificate",
                "type": "official",
                "official": True,
                "freshness": "current",
            },
            {
                "title": "식사 운동 수면 생활 기록 안내",
                "summary": "식사 시간과 신체 활동 수면 변화를 함께 기록하고 생활 패턴을 점검하는 방법을 설명하는 공식 생활 습관 안내입니다",
                "excerpt": "식사 운동 수면 기록을 일정한 기간 남긴 뒤 변화 양상을 살피고 의료진 상담에 활용하는 방법을 안내합니다",
                "url": "https://example.go.kr/lifestyle-record",
                "type": "official",
                "official": True,
                "freshness": "current",
            },
        ]
        selected = app.sources_for_ai(
            sources,
            topic_context="건강 관리에 도움이 되는 식사 운동 생활 습관 식사 활동 수면 기록",
            primary_keyword="건강",
        )
        urls = {item.get("url") for item in selected}
        self.assertIn("https://example.go.kr/lifestyle-record", urls)
        self.assertNotIn("https://example.go.kr/insurance-certificate", urls)

    def test_descriptive_title_scope_is_not_replaced_by_generic_fallback(self) -> None:
        original = "건강 관리에 도움이 되는 식사 운동 생활 습관 정리"
        with patch.object(app, "request_ai_title_rewrite", return_value=""):
            title, audit = app.diversify_title(
                "건강",
                original,
                recent_titles=[original],
                sources=[],
            )
        self.assertEqual(title, original)
        self.assertEqual(audit.get("provider"), "original-scope-preserved")

    def test_focused_research_query_uses_selected_title_scope(self) -> None:
        query = app.focused_research_query(
            "건강",
            "건강 관리에 도움이 되는 식사 운동 생활 습관 정리",
            ["식사 활동 수면이 서로 영향을 주는 이유", "일주일 기록 방법"],
        )
        self.assertTrue(query.startswith("건강 "))
        self.assertIn("식사", query)
        self.assertIn("운동", query)
        self.assertNotIn("도움", query)

    def test_focused_research_queries_split_dense_scope_into_facets(self) -> None:
        queries = app.focused_research_queries(
            "건강",
            "건강 관리에 도움이 되는 식사 운동 생활 습관 정리",
            ["식사 활동 수면이 서로 영향을 주는 이유", "일주일 기록 방법"],
        )
        self.assertGreaterEqual(len(queries), 3)
        self.assertEqual(len(queries), len(set(queries)))
        self.assertTrue(all(query.startswith("건강 ") for query in queries))
        self.assertTrue(any("식사" in query for query in queries))
        self.assertTrue(any("수면" in query for query in queries))

    def test_generic_official_homepage_is_not_writer_evidence(self) -> None:
        sources = [
            {
                "title": "보건복지부 메인",
                "summary": "민원신청 챗봇상담 신고센터 관련서비스 사이트맵 통합검색",
                "excerpt": "메뉴 바로가기와 누리집 안내를 제공하는 메인 화면입니다",
                "url": "https://www.mohw.go.kr/",
                "type": "official",
                "official": True,
                "freshness": "current",
            },
            {
                "title": "건강한 식사와 신체 활동 안내",
                "summary": "식사와 신체 활동을 생활 습관에 맞게 점검하는 공식 안내입니다. 일상에서 식사 활동 수면 변화를 기록하고 지속 가능한 습관을 정하는 방법을 설명합니다.",
                "excerpt": "식사 활동 기록과 지속 가능한 생활 습관을 설명하고 개인의 여건에 맞춰 꾸준히 실천할 수 있는 점검 방법을 안내합니다.",
                "url": "https://example.go.kr/lifestyle",
                "type": "official",
                "official": True,
                "freshness": "current",
            },
        ]
        selected = app.sources_for_ai(
            sources,
            topic_context="건강 식사 운동 생활 습관",
            primary_keyword="건강",
        )
        urls = {item.get("url") for item in selected}
        self.assertNotIn("https://www.mohw.go.kr/", urls)
        self.assertIn("https://example.go.kr/lifestyle", urls)

    def test_scope_contamination_is_removed_unless_title_promises_it(self) -> None:
        content = """## 식사와 활동 기록

식사 시간과 활동 변화를 함께 기록합니다.

건강보험자격득실확인서는 건강보험공단에서 발급할 수 있습니다.

## 수면 변화 확인

평소 수면 리듬이 달라졌는지 살펴봅니다.
"""
        cleaned, removed = app.prune_scope_contamination(
            content,
            "건강 관리에 도움이 되는 식사 운동 생활 습관 정리",
            ["식사와 활동 기록", "수면 변화 확인"],
        )
        self.assertNotIn("건강보험자격득실확인서", cleaned)
        self.assertTrue(removed)

        preserved, removed_from_insurance_article = app.prune_scope_contamination(
            content,
            "건강보험자격득실확인서 발급 방법",
            ["온라인 발급 경로"],
        )
        self.assertIn("건강보험자격득실확인서", preserved)
        self.assertFalse(removed_from_insurance_article)

    def test_reviewed_outline_must_remain_in_generated_markdown(self) -> None:
        outline = ["식사의 균형을 먼저 보는 이유", "일상에 움직임을 더하는 방법"]
        valid = """## 식사의 균형을 먼저 보는 이유

식품군을 고르게 살펴봅니다.

## 일상에 움직임을 더하는 방법

오래 앉아 있는 시간을 나누어 봅니다.
"""
        changed = valid.replace("일상에 움직임을 더하는 방법", "운동을 시작하는 방법")
        self.assertFalse(app.generated_outline_issues(valid, outline))
        self.assertIn("검토 목차 누락", app.generated_outline_issues(changed, outline)[0])

    def test_reviewed_outline_preserves_decimal_dosage_prefix(self) -> None:
        self.assertEqual(
            app.clean_article_outline(["0.25mg와 0.5mg의 약리적 차이", "1. 복용 전 확인"]),
            ["0.25mg와 0.5mg의 약리적 차이", "복용 전 확인"],
        )

    def test_writer_heading_paraphrases_are_bound_to_reviewed_outline(self) -> None:
        outline = ["요양병원은 의료 처치가 필요한 환자 대상", "요양원은 일상생활 지원 중심"]
        generated = """## 목적 차이: 치료와 간호

의료 처치가 이어지는 공간입니다.

## 생활 지원 중심 시설

일상생활을 지원하는 공간입니다.

## FAQ

Q1. 무엇이 다른가요?

A1. 필요한 돌봄에 따라 다릅니다.
"""
        aligned = app.align_generated_h2_to_outline(generated, outline)
        self.assertIn("## 요양병원은 의료 처치가 필요한 환자 대상", aligned)
        self.assertIn("## 요양원은 일상생활 지원 중심", aligned)
        self.assertIn("## FAQ", aligned)
        self.assertIn("의료 처치가 이어지는 공간입니다.", aligned)

    def test_writer_h3_sections_are_normalized_to_reviewed_h2_outline(self) -> None:
        outline = ["0.25mg와 0.5mg의 약리적 차이", "처방 초기 용량 선택 기준"]
        generated = """### 용량별 작용 차이

첫 번째 본문입니다.

### 처음 처방할 때 보는 조건

두 번째 본문입니다.
"""
        aligned = app.align_generated_h2_to_outline(generated, outline)
        self.assertIn("## 0.25mg와 0.5mg의 약리적 차이", aligned)
        self.assertIn("## 처방 초기 용량 선택 기준", aligned)
        self.assertFalse(app.generated_outline_issues(aligned, outline))

    def test_writer_extra_headings_preserve_order_and_bind_reviewed_outline(self) -> None:
        outline = ["용량별 차이", "처방 기준", "부작용 차이"]
        generated = """## 들어가며

도입입니다.

### 용량에 따른 작용

첫 번째 본문입니다.

## 처음 처방할 때

두 번째 본문입니다.

### 부작용 발생

세 번째 본문입니다.

## 마무리

결론입니다.
"""
        aligned = app.align_generated_h2_to_outline(generated, outline)
        self.assertIn("## 들어가며", aligned)
        self.assertIn("## 용량별 차이", aligned)
        self.assertIn("## 처방 기준", aligned)
        self.assertIn("## 부작용 차이", aligned)
        self.assertIn("## 마무리", aligned)
        self.assertFalse(app.generated_outline_issues(aligned, outline))

    def test_invalid_numeric_claim_is_regenerated_from_claim_spec_before_validation(self) -> None:
        catalog = app.build_evidence_catalog([{
            "title": "공식 복용 정보",
            "url": "https://example.com/drug",
            "summary": "이 약은 하루 10mg 복용합니다.",
            "official": True,
            "type": "official",
        }])
        spec = app.build_claim_specs(catalog)[0]
        annotated = f"## 복용법\n\n이 약은 하루 15mg 복용합니다. 〔C:{spec['claimId']}〕"
        repaired, issues = app.repair_invalid_claims_from_specs(
            annotated,
            keyword="의약품",
            title="복용법",
            outline=["복용법"],
            faq_count=0,
            evidence_catalog=catalog,
            claim_specs=[spec],
        )
        self.assertIn(spec["canonicalStatement"], repaired)
        self.assertIn(f"〔C:{spec['claimId']}〕", repaired)
        self.assertNotIn("15mg", repaired)
        self.assertIn("claim_block_regenerated_from_spec", issues)
        self.assertFalse(app.deterministic_claim_contract_issues(
            repaired,
            keyword="의약품",
            title="복용법",
            outline=["복용법"],
            faq_count=0,
            evidence_catalog=catalog,
            claim_specs=[spec],
        ))

    def test_structured_mfds_composition_and_liquid_dosage_become_native_tables(self) -> None:
        catalog = {
            "sources": [
                {"sourceId": "src-a", "title": "식약처 의약품 허가정보 · 코푸시럽에스"},
                {"sourceId": "src-b", "title": "식약처 의약품 허가정보 · 뮤코코푸시럽"},
            ]
        }
        specs = [
            {"claimId": "clm_namea", "canonicalStatement": "제품명: 코푸시럽에스", "sourceIds": ["src-a"]},
            {"claimId": "clm_nameb", "canonicalStatement": "제품명: 뮤코코푸시럽", "sourceIds": ["src-b"]},
            {
                "claimId": "clm_compa",
                "canonicalStatement": "총량: 이 약 100ml 중|성분명: 염화암모늄|분량: 1,000|단위: 밀리그램|규격: BP|비고:",
                "sourceIds": ["src-a"],
            },
            {
                "claimId": "clm_compb",
                "canonicalStatement": "총량: 100밀리리터-스틱파우치|성분명: 아세틸시스테인|분량: 2000|단위: 밀리그램|규격: KP|비고:",
                "sourceIds": ["src-b"],
            },
            {
                "claimId": "clm_dosea",
                "canonicalStatement": "용법·용량: 성인: 1회 20 mL 소아: 1회 11세 이상 ~ 15세 미만 13 mL 8세 이상 ~ 11세 미만 10 mL",
                "sourceIds": ["src-a"],
            },
            {
                "claimId": "clm_timea",
                "canonicalStatement": "1일 3~4회 식후 및 취침 시에 복용한다.",
                "sourceIds": ["src-a"],
            },
            {
                "claimId": "clm_doseb",
                "canonicalStatement": "용법·용량: 소아(3~12세): 1회 5ml 통상 1일 3회 성인 및 12세 이상: 1회 10ml 통상 1일 3회",
                "sourceIds": ["src-b"],
            },
        ]
        annotated = """## 성분 비교

총량: 이 약 100ml 중|성분명: 염화암모늄|분량: 1,000|단위: 밀리그램|규격: BP|비고: 〔C:clm_compa〕

총량: 100밀리리터-스틱파우치|성분명: 아세틸시스테인|분량: 2000|단위: 밀리그램|규격: KP|비고: 〔C:clm_compb〕

## 용량 기준

용법·용량: 성인: 1회 20 mL 소아: 1회 11세 이상 ~ 15세 미만 13 mL 8세 이상 ~ 11세 미만 10 mL 〔C:clm_dosea〕

용법·용량: 성인: 1회 20 mL 소아: 1회 11세 이상 ~ 15세 미만 13 mL 8세 이상 ~ 11세 미만 10 mL 〔C:clm_dosea〕

용법·용량: 소아(3~12세): 1회 5ml 통상 1일 3회 성인 및 12세 이상: 1회 10ml 통상 1일 3회 〔C:clm_doseb〕
"""
        normalized, issues = app.normalize_structured_medicine_claim_tables(
            annotated,
            evidence_catalog=catalog,
            claim_specs=specs,
        )
        self.assertIn("| 제품 | 함량 기준 | 성분 | 함량 | 규격 |", normalized)
        self.assertIn("| 제품 | 대상 | 1회 용량 | 횟수·시점 |", normalized)
        self.assertIn("코푸시럽에스", normalized)
        self.assertIn("뮤코코푸시럽", normalized)
        self.assertEqual(normalized.count("용법·용량:"), 0)
        self.assertIn("structured_composition_table_created", issues)
        self.assertIn("structured_dosage_table_created", issues)

    def test_claim_repair_preserves_related_post_navigation(self) -> None:
        related_url = "https://blog.naver.com/fredby/123"
        annotated = (
            "## 복용 전 확인\n\n공식 안내를 확인합니다.\n\n"
            "## 함께 보면 좋은 글\n\n"
            f"- [코푸시럽 복용 전 확인할 글]({related_url})"
        )
        repaired, _issues = app.repair_invalid_claims_from_specs(
            annotated,
            keyword="코푸시럽",
            title="코푸시럽 복용법",
            outline=["복용 전 확인"],
            faq_count=0,
            evidence_catalog={"sources": [], "evidenceItems": []},
            claim_specs=[],
        )
        self.assertIn("## 함께 보면 좋은 글", repaired)
        self.assertIn(related_url, repaired)
        self.assertIn("[코푸시럽 복용 전 확인할 글]", repaired)

    def test_claim_repair_excludes_similar_product_outside_article_scope(self) -> None:
        catalog = {
            "sources": [
                {"sourceId": "src-kofu", "title": "식약처 의약품 허가정보 · 코푸시럽에스"},
                {"sourceId": "src-muco", "title": "식약처 의약품 허가정보 · 뮤코코푸시럽"},
                {"sourceId": "src-huro", "title": "식약처 의약품 허가정보 · 휴로코푸시럽(클로르페니라민)"},
            ],
            "evidenceItems": [],
        }
        specs = [
            {"claimId": "clm_kofuname", "canonicalStatement": "제품명: 코푸시럽에스", "sourceIds": ["src-kofu"]},
            {"claimId": "clm_muconame", "canonicalStatement": "제품명: 뮤코코푸시럽", "sourceIds": ["src-muco"]},
            {"claimId": "clm_huroname", "canonicalStatement": "제품명: 휴로코푸시럽(클로르페니라민)", "sourceIds": ["src-huro"]},
            {
                "claimId": "clm_hurowarn",
                "canonicalStatement": "10세 미만 어린이가 복용하는 경우에는 주의깊게 보십시오.",
                "sourceIds": ["src-huro"],
                "authoritativeEvidence": True,
            },
        ]
        annotated = (
            "## 제품 비교\n\n"
            "코푸시럽에스와 뮤코코푸시럽을 공식 허가자료로 비교합니다.\n\n"
            "10세 미만 어린이가 복용하는 경우에는 주의깊게 보십시오. 〔C:clm_hurowarn〕"
        )
        repaired, issues = app.repair_invalid_claims_from_specs(
            annotated,
            keyword="코푸시럽",
            title="코푸시럽에스와 뮤코코푸시럽 비교",
            outline=["제품 비교"],
            faq_count=0,
            evidence_catalog=catalog,
            claim_specs=specs,
        )

        self.assertIn("코푸시럽에스와 뮤코코푸시럽", repaired)
        self.assertNotIn("10세 미만", repaired)
        self.assertNotIn("clm_hurowarn", repaired)
        self.assertIn("out_of_scope_product_claim_removed", issues)
        scoped = app._apply_product_claim_scope_to_draft({
            "title": "코푸시럽에스와 뮤코코푸시럽 비교",
            "annotatedContent": annotated,
            "evidenceCatalog": catalog,
            "claimSpecs": specs,
        })
        self.assertNotIn(
            "clm_hurowarn",
            {item["claimId"] for item in scoped["claimSpecs"]},
        )
        self.assertEqual(
            scoped["productClaimScopeV2"]["status"],
            "scoped_to_explicit_products",
        )

    def test_unmarked_supported_numeric_block_is_bound_to_claim_spec(self) -> None:
        catalog = app.build_evidence_catalog([{
            "title": "공식 용량 정보",
            "url": "https://example.com/drug-dose",
            "summary": "공식 문서는 0.25mg와 0.5mg 용량을 안내합니다.",
            "official": True,
            "type": "official",
        }])
        spec = app.build_claim_specs(catalog)[0]
        annotated = "### 용량 설명\n\n이 제품은 0.25mg와 0.5mg 용량으로 안내됩니다."
        repaired, _issues = app.repair_invalid_claims_from_specs(
            annotated,
            keyword="의약품",
            title="용량 설명",
            outline=["용량 설명"],
            faq_count=0,
            evidence_catalog=catalog,
            claim_specs=[spec],
        )
        self.assertIn(spec["canonicalStatement"], repaired)
        self.assertIn(f"〔C:{spec['claimId']}〕", repaired)
        self.assertFalse(app.deterministic_claim_contract_issues(
            repaired,
            keyword="의약품",
            title="용량 설명",
            outline=["용량 설명"],
            faq_count=0,
            evidence_catalog=catalog,
            claim_specs=[spec],
        ))

    def test_unmarked_multi_numeric_block_is_regenerated_from_all_specs(self) -> None:
        catalog = app.build_evidence_catalog([{
            "title": "식약처 성분 정보",
            "url": "https://example.go.kr/drug-comparison",
            "summary": (
                "이지엔6 이브 주성분은 이부프로펜 200mg입니다. "
                "이지엔6 프로 주성분은 덱시부프로펜 300mg입니다."
            ),
            "official": True,
            "type": "official",
        }])
        specs = app.build_claim_specs(catalog)
        repaired, issues = app.repair_invalid_claims_from_specs(
            "## 성분 비교\n\n이브는 이부프로펜 200mg, 프로는 덱시부프로펜 300mg입니다.",
            keyword="이지엔6 비교",
            title="이지엔6 성분 비교",
            outline=["성분 비교"],
            faq_count=0,
            evidence_catalog=catalog,
            claim_specs=specs,
        )
        self.assertEqual(repaired.count("〔C:"), 2)
        self.assertIn("claim_block_regenerated_from_specs", issues)
        self.assertFalse(app.deterministic_claim_contract_issues(
            repaired,
            keyword="이지엔6 비교",
            title="이지엔6 성분 비교",
            outline=["성분 비교"],
            faq_count=0,
            evidence_catalog=catalog,
            claim_specs=specs,
        ))

    def test_numeric_table_cells_receive_exact_claim_ids(self) -> None:
        catalog = app.build_evidence_catalog([{
            "title": "식약처 성분 정보",
            "url": "https://example.go.kr/drug-table",
            "summary": (
                "이지엔6 이브 주성분은 이부프로펜 200mg입니다. "
                "이지엔6 프로 주성분은 덱시부프로펜 300mg입니다."
            ),
            "official": True,
            "type": "official",
        }])
        specs = app.build_claim_specs(catalog)
        annotated = (
            "## 성분 비교\n\n"
            "| 구분 | 이브 | 프로 |\n"
            "| --- | --- | --- |\n"
            "| 주성분 | 이부프로펜 200mg | 덱시부프로펜 300mg |"
        )
        repaired, issues = app.repair_invalid_claims_from_specs(
            annotated,
            keyword="이지엔6 비교",
            title="이지엔6 성분 비교",
            outline=["성분 비교"],
            faq_count=0,
            evidence_catalog=catalog,
            claim_specs=specs,
        )
        self.assertEqual(repaired.count("〔C:"), 2)
        self.assertIn("table_numeric_cells_bound_to_claim_specs", issues)
        self.assertFalse(app.deterministic_claim_contract_issues(
            repaired,
            keyword="이지엔6 비교",
            title="이지엔6 성분 비교",
            outline=["성분 비교"],
            faq_count=0,
            evidence_catalog=catalog,
            claim_specs=specs,
        ))

    def test_editorial_helpfulness_is_not_classified_as_medical_efficacy(self) -> None:
        self.assertEqual(
            app.classify_claim("복용 후 반응을 메모하면 다음 상담에 도움이 됩니다."),
            "general_fact",
        )

    def test_unmarked_efficacy_block_is_regenerated_from_authoritative_spec(self) -> None:
        catalog = app.build_evidence_catalog([{
            "title": "식약처 효능 정보",
            "url": "https://example.go.kr/drug-efficacy",
            "summary": "효능·효과: 이 약은 두통과 생리통의 진통에 사용합니다.",
            "official": True,
            "type": "official",
        }])
        specs = app.build_claim_specs(catalog)
        repaired, issues = app.repair_invalid_claims_from_specs(
            "## 효능\n\n이 약은 두통과 생리통을 완화하는 효과가 있습니다.",
            keyword="진통제",
            title="진통제 효능",
            outline=["효능"],
            faq_count=0,
            evidence_catalog=catalog,
            claim_specs=specs,
        )
        self.assertIn(specs[0]["canonicalStatement"], repaired)
        self.assertIn(f"〔C:{specs[0]['claimId']}〕", repaired)
        self.assertIn("claim_block_regenerated_from_spec", issues)

    def test_unmarked_unknown_numeric_block_is_regenerated_to_safe_evidence_template(self) -> None:
        catalog = app.build_evidence_catalog([{
            "title": "공식 용량 정보",
            "url": "https://example.com/drug-dose",
            "summary": "공식 문서는 0.25mg와 0.5mg 용량을 안내합니다.",
            "official": True,
            "type": "official",
        }])
        spec = app.build_claim_specs(catalog)[0]
        annotated = "## 용량 설명\n\n이 제품은 1.5mg 용량으로 안내됩니다."
        repaired, _issues = app.repair_invalid_claims_from_specs(
            annotated,
            keyword="의약품",
            title="용량 설명",
            outline=["용량 설명"],
            faq_count=0,
            evidence_catalog=catalog,
            claim_specs=[spec],
        )
        self.assertNotIn("1.5mg", repaired)
        self.assertIn("공식 허가자료", repaired)
        self.assertNotIn(f"〔C:{spec['claimId']}〕", repaired)
        self.assertFalse(app.deterministic_claim_contract_issues(
            repaired,
            keyword="의약품",
            title="용량 설명",
            outline=["용량 설명"],
            faq_count=0,
            evidence_catalog=catalog,
            claim_specs=[spec],
        ))

    def test_writer_heading_alignment_refuses_section_count_mismatch(self) -> None:
        generated = "## 임의 소제목\n\n본문입니다."
        self.assertEqual(
            app.align_generated_h2_to_outline(generated, ["첫째", "둘째"]),
            app.normalize_draft_markdown(generated),
        )

    def test_tistory_exact_bold_outline_labels_become_h2_headings(self) -> None:
        outline = ["어디서부터 확인하면 될까?", "준비할 정보와 조건", "결과를 판단하는 기준"]
        generated = (
            "도입 문장입니다. **어디서부터 확인해야 할까** 첫 번째 본문입니다.\n\n"
            "**준비할 정보와 조건** 두 번째 본문입니다.\n\n"
            "다음 문장입니다. **결과를 판단하는 기준** 두 번째 본문입니다."
        )
        promoted = app.promote_exact_outline_labels_to_h2(generated, outline)
        self.assertIn("## 어디서부터 확인하면 될까?", promoted)
        self.assertIn("## 준비할 정보와 조건", promoted)
        self.assertIn("## 결과를 판단하는 기준", promoted)
        self.assertNotIn("**준비할 정보와 조건**", promoted)
        self.assertFalse(app.generated_outline_issues(promoted, outline))

    def test_keyword_pipeline_prefers_user_reviewed_outline(self) -> None:
        reviewed = ["요양병원은 의료 처치가 필요한 환자 대상", "요양원은 생활 지원 중심"]
        selected = {"outline": ["AI가 다시 만든 다른 목차"]}
        self.assertEqual(app.resolve_reviewed_outline({"outline": reviewed}, selected), reviewed)
        self.assertEqual(app.resolve_reviewed_outline({}, selected), selected["outline"])

    def test_tistory_queue_payload_keeps_sources_outline_and_content(self) -> None:
        variant = {
            "id": "parent:tistory",
            "parentId": "parent",
            "title": "티스토리 제목",
            "content": "## 확인 기준\n\n본문",
            "outline": ["확인 기준"],
            "sources": [{"url": "https://example.com", "official": True}],
            "qualityGateV2": {"state": "manual_hold"},
        }
        payload = app.platform_variant_queue_payload("parent", variant)
        self.assertEqual(payload["draftId"], "parent")
        self.assertEqual(payload["outline"], ["확인 기준"])
        self.assertEqual(payload["sources"], variant["sources"])
        self.assertEqual(payload["content"], variant["content"])

    def test_evidence_warnings_hold_publish_but_do_not_discard_complete_draft(self) -> None:
        outline = ["첫 번째 기준", "두 번째 기준", "세 번째 기준"]
        body = "\n\n".join(
            [
                "도입 문단입니다. 독자가 상황을 구분할 수 있도록 차이를 먼저 정리합니다.",
                "검토할 내용을 순서대로 기록하면 선택 기준을 비교하기 쉬워집니다.",
                *[f"## {heading}\n\n" + ("구체적인 설명 문장입니다. " * 45) for heading in outline],
            ]
        )
        draft = {
            "title": "검토용 글",
            "content": body,
            "outline": outline,
            "lengthProfile": {"minimum": 1000},
            "ai": {"provider": "deepseek-v4-flash"},
            "contentQualityIssues": ["근거 없는 사실 주장: general_fact"],
        }
        self.assertEqual(app.draft_generation_blockers(draft), [])

    def test_official_source_cannot_be_extended_to_an_uncovered_topic(self) -> None:
        sources = [{
            "title": "WHO Healthy diet",
            "summary": "채소 통곡물 등 여러 식품군을 고르게 선택하고 균형 잡힌 식사와 영양 구성을 살펴보는 원칙을 구체적으로 설명하는 안내입니다.",
            "excerpt": "건강한 식사의 다양성과 균형 그리고 식품 선택에 관한 공식 안내를 정리한 본문입니다.",
            "url": "https://www.who.int/news-room/fact-sheets/detail/healthy-diet",
            "type": "official",
            "official": True,
        }]
        issues = app.generated_evidence_scope_issues(
            "WHO의 건강 생활 습관 자료에 따르면 규칙적인 수면이 중요합니다.",
            sources,
        )
        self.assertTrue(any("공식 자료 범위 밖 인용" in item and "수면" in item for item in issues))

    def test_official_source_allows_a_claim_inside_its_topic_scope(self) -> None:
        sources = [{
            "title": "WHO Healthy diet",
            "summary": "채소 통곡물 등 여러 식품군을 고르게 선택하고 균형 잡힌 식사와 영양 구성을 살펴보는 원칙을 구체적으로 설명하는 안내입니다.",
            "excerpt": "건강한 식사의 다양성과 균형 그리고 식품 선택에 관한 공식 안내를 정리한 본문입니다.",
            "url": "https://www.who.int/news-room/fact-sheets/detail/healthy-diet",
            "type": "official",
            "official": True,
        }]
        issues = app.generated_evidence_scope_issues(
            "WHO의 건강한 식사 원칙은 균형과 다양성을 함께 살펴봅니다 [WHO Healthy diet](https://www.who.int/news-room/fact-sheets/detail/healthy-diet).",
            sources,
        )
        self.assertEqual(issues, [])

    def test_official_institution_claim_requires_an_inline_source_link(self) -> None:
        sources = [{
            "title": "WHO Healthy diet",
            "summary": "채소 통곡물 등 여러 식품군을 고르게 선택하고 균형 잡힌 식사와 영양 구성을 살펴보는 원칙을 구체적으로 설명하는 안내입니다.",
            "excerpt": "건강한 식사의 다양성과 균형 그리고 식품 선택에 관한 공식 안내를 정리한 본문입니다.",
            "url": "https://www.who.int/news-room/fact-sheets/detail/healthy-diet",
            "type": "official",
            "official": True,
        }]
        issues = app.generated_evidence_scope_issues(
            "WHO의 건강한 식사 원칙은 균형과 다양성을 함께 살펴봅니다.",
            sources,
        )
        self.assertIn("공식 근거 링크 누락: WHO", issues)

    def test_single_topic_observation_section_does_not_require_a_source_link(self) -> None:
        sources = [{
            "title": "NHS How to get to sleep",
            "summary": "숙면과 피로에 영향을 줄 수 있는 일반적인 수면 생활 요인과 규칙적인 생활 흐름을 구체적으로 살펴보는 공식 기관 안내입니다.",
            "excerpt": "수면 환경과 생활 습관을 점검할 때 확인할 내용을 여러 상황과 함께 설명한 충분한 길이의 공식 본문입니다.",
            "url": "https://www.nhs.uk/live-well/sleep-and-tiredness/how-to-get-to-sleep/",
            "type": "official",
            "official": True,
        }]
        issues = app.generated_evidence_scope_issues(
            "## 규칙적인 수면 리듬 살펴보기\n\n잠드는 시각과 깨는 시각을 기록해 패턴을 살펴봅니다.",
            sources,
        )
        self.assertEqual(issues, [])

    def test_official_attribution_linker_chooses_the_matching_topic_page(self) -> None:
        sources = [
            {
                "title": "WHO Healthy diet",
                "summary": "균형 잡힌 식사와 영양 구성을 안내합니다",
                "url": "https://www.who.int/news-room/fact-sheets/detail/healthy-diet",
                "type": "official",
                "official": True,
            },
            {
                "title": "WHO Physical activity",
                "summary": "신체 활동과 오래 앉아 있는 시간을 안내합니다",
                "url": "https://www.who.int/news-room/fact-sheets/detail/physical-activity",
                "type": "official",
                "official": True,
            },
        ]
        linked = app.link_official_attributions(
            "WHO의 신체 활동 안내는 오래 앉아 있는 생활도 함께 살펴봅니다.",
            sources,
        )
        self.assertIn("[WHO](https://www.who.int/news-room/fact-sheets/detail/physical-activity)", linked)
        self.assertEqual(app.generated_evidence_scope_issues(linked, sources), [])

    def test_short_verified_official_summary_counts_as_body_evidence(self) -> None:
        self.assertTrue(app.source_has_body_summary({
            "title": "CDC About Sleep",
            "summary": "수면 건강과 규칙적인 생활 리듬의 기본 원칙을 안내합니다",
            "url": "https://www.cdc.gov/sleep/about/index.html",
            "type": "official",
            "official": True,
        }))

    def test_live_official_fetch_rejects_short_moved_page(self) -> None:
        self.assertFalse(app.source_has_body_summary({
            "title": "옮겨진 공식 수면 페이지",
            "summary": "수면 습관을 설명하는 공식 안내입니다",
            "excerpt": "수면과 피로 메뉴 안내만 남은 짧은 페이지입니다",
            "url": "https://www.nhs.uk/old-sleep-page/",
            "type": "official",
            "official": True,
            "sourceFetchAttempted": True,
            "sourceFetchSucceeded": True,
            "sourceBodyType": "article",
            "sourceBodyLength": 166,
        }))

    def test_live_official_fetch_accepts_substantial_article_body(self) -> None:
        self.assertTrue(app.source_has_body_summary({
            "title": "공식 수면 안내",
            "summary": "수면 습관을 설명하는 공식 안내입니다",
            "excerpt": "규칙적인 수면 습관과 수면 환경을 구체적으로 설명하는 공식 본문입니다 " * 5,
            "url": "https://www.nhs.uk/current-sleep-page/",
            "type": "official",
            "official": True,
            "sourceFetchAttempted": True,
            "sourceFetchSucceeded": True,
            "sourceBodyType": "article",
            "sourceBodyLength": 1200,
        }))

    def test_unsupported_effect_comparison_is_rejected(self) -> None:
        sources = [{
            "title": "NHS How to get to sleep",
            "summary": "숙면과 피로에 영향을 줄 수 있는 일반적인 수면 생활 요인과 규칙적인 생활 흐름을 구체적으로 살펴보는 공식 기관 안내입니다.",
            "excerpt": "수면 환경과 생활 습관을 점검할 때 확인할 내용을 여러 상황과 함께 설명한 충분한 길이의 공식 본문입니다.",
            "url": "https://www.nhs.uk/live-well/sleep-and-tiredness/how-to-get-to-sleep/",
            "type": "official",
            "official": True,
        }]
        issues = app.generated_evidence_scope_issues(
            "규칙적인 생활 리듬이 수면 시간보다 더 중요하다고 볼 수 있습니다.",
            sources,
        )
        self.assertTrue(any("근거 범위 밖 비교·효능 표현" in item for item in issues))

    def test_unsupported_medical_action_is_rejected(self) -> None:
        sources = [{
            "title": "일상 건강 기록 안내",
            "summary": "식사 활동 수면을 일상에서 기록하고 생활 습관을 한 번에 하나씩 관찰하는 방법을 구체적으로 설명하는 일반 안내입니다.",
            "excerpt": "생활 습관을 기록하고 작은 변화부터 확인하는 순서를 설명한 충분한 길이의 본문입니다.",
            "url": "https://example.org/health-record",
            "type": "official",
            "official": True,
        }]
        issues = app.generated_evidence_scope_issues(
            "불편함이 이어지면 혈액 검사와 영상 검사를 받아야 합니다.",
            sources,
        )
        self.assertIn("근거 범위 밖 의료 표현: 혈액 검사", issues)
        self.assertIn("근거 범위 밖 의료 표현: 영상 검사", issues)

    def test_repeated_editorial_role_labels_are_rejected(self) -> None:
        content = """## 식사

**적용 조건**은 현재 식사를 먼저 보는 것입니다.

**기록할 항목**은 식사 시간입니다.

## 활동

**적용 조건**은 오래 앉아 있는 날입니다.

**기록할 항목**은 움직인 때입니다.
"""
        self.assertIn("기계적 섹션 라벨 반복", app.draft_content_quality_issues(content))

    def test_natural_section_roles_do_not_trigger_template_repetition(self) -> None:
        content = """## 식사 흐름을 살펴보는 법

아침 식사를 거른 날과 점심 식사량이 달랐는지 먼저 떠올려 봅니다.

## 오래 앉아 있던 시간을 나누는 법

운동 계획보다 자리에서 일어난 장면을 생활 속에서 하나 더 만드는 편이 시작하기 쉽습니다.
"""
        self.assertNotIn("기계적 섹션 라벨 반복", app.draft_content_quality_issues(content))

    def test_repeated_plain_scaffold_openings_are_rejected(self) -> None:
        content = """## 식사 기록

기록할 항목으로는 아침 메뉴와 식사 시각이 있습니다.

## 수면 기록

기록할 항목으로는 잠든 시각과 일어난 시각이 있습니다.
"""
        self.assertIn("기계적 문단 시작 반복", app.draft_content_quality_issues(content))

    def test_repeated_transition_openings_are_rejected(self) -> None:
        content = """## 첫 부분

이는 첫 번째 설명입니다.

## 둘째 부분

이는 두 번째 설명입니다.

## 셋째 부분

이는 세 번째 설명입니다.
"""
        self.assertIn("같은 연결어 문단 시작 반복", app.draft_content_quality_issues(content))

    def test_truncated_final_sentence_is_rejected(self) -> None:
        content = """## 마무리

오늘 기록에서 자신에게 맞는 방식을 찾은
"""
        self.assertIn("본문 끝 문장 미완성", app.draft_content_quality_issues(content))
        repaired = app.drop_truncated_final_line(content)
        self.assertNotIn("자신에게 맞는 방식을 찾은", repaired)

    def test_complete_final_sentence_is_allowed(self) -> None:
        content = """## 마무리

오늘 기록에서 자신에게 맞는 방식을 찾아봅니다.
"""
        self.assertNotIn("본문 끝 문장 미완성", app.draft_content_quality_issues(content))
        self.assertIn("찾아봅니다.", app.drop_truncated_final_line(content))

    def test_incomplete_checklist_item_is_rejected_and_removed(self) -> None:
        content = """## 복용 전 확인

이미 확인한 알레르기 정보는 의료진에게 알립니다.

- [ ] 콩이나 대두, 땅콩에

## 함께 보면 좋은 글
"""
        self.assertTrue(
            any(
                issue.startswith("미완성 체크리스트 항목:")
                for issue in app.draft_content_quality_issues(content)
            )
        )
        repaired = app.repair_draft_structure_locally(content, "의약품")
        self.assertNotIn("콩이나 대두, 땅콩에", repaired)
        self.assertIn("이미 확인한 알레르기 정보는 의료진에게 알립니다.", repaired)

    def test_orphaned_checklist_introduction_is_removed_with_cut_off_list(self) -> None:
        content = """## 복용 전 확인

아래 조건은 복용 전에 자신의 상황에 대입해 직접 점검해 볼 수 있는 항목입니다.

- [ ] 콩이나 대두, 땅콩에

## 함께 보면 좋은 글
"""
        repaired = app.repair_draft_structure_locally(content, "의약품")
        self.assertNotIn("직접 점검해 볼 수 있는 항목입니다", repaired)
        self.assertNotIn("콩이나 대두, 땅콩에", repaired)
        self.assertNotIn("내용 없는 체크리스트 도입문", app.draft_content_quality_issues(repaired))

    def test_previously_orphaned_checklist_introduction_is_removed(self) -> None:
        content = """## 복용 전 확인

아래 조건은 복용 초기에 자신의 상황에 대입해 직접 점검해 볼 수 있는 항목입니다.

## 함께 보면 좋은 글

- 관련 글
"""
        repaired = app.repair_draft_structure_locally(content, "의약품")
        self.assertNotIn("직접 점검해 볼 수 있는 항목입니다", repaired)
        self.assertIn("## 함께 보면 좋은 글", repaired)

    def test_missing_korean_sentence_boundary_is_repaired(self) -> None:
        content = "검사를 받아야 합니다 이미 증상이 좋아지고 있더라도 의료진에게 알립니다."
        repaired = app.repair_draft_structure_locally(content, "의약품")
        self.assertIn("검사를 받아야 합니다. 이미 증상이", repaired)
        self.assertNotIn("문장 종결부 누락", app.draft_content_quality_issues(repaired))

    def test_missing_sentence_boundary_before_number_is_repaired(self) -> None:
        content = "복용을 즉시 중지해야 합니다 5~6회 복용해도 좋아지지 않으면 상담합니다."
        repaired = app.normalize_generated_prose_artifacts(content)
        self.assertIn("중지해야 합니다. 5~6회", repaired)
        self.assertNotIn("문장 종결부 누락", app.draft_content_quality_issues(repaired))

    def test_empty_official_link_parentheses_are_removed(self) -> None:
        content = (
            "의약품 통합 정보 시스템()에서 제품명을 검색하거나 "
            "허가정보 PDF 파일()을 확인합니다."
        )
        repaired = app.repair_draft_structure_locally(content, "의약품")
        self.assertNotIn("()", repaired)
        self.assertIn("의약품 통합 정보 시스템에서", repaired)
        self.assertIn("허가정보 PDF 파일을", repaired)

    def test_complete_three_item_checklist_is_preserved(self) -> None:
        content = """## 복용 전 확인

- [ ] 현재 복용 중인 약이 있는지 확인합니다.
- [ ] 과거 알레르기 반응이 있었는지 확인합니다.
- [ ] 임신 또는 수유 중인지 확인합니다.
"""
        repaired = app.repair_draft_structure_locally(content, "의약품")
        self.assertEqual(repaired.count("- [ ]"), 3)
        self.assertFalse(app.checklist_contract_issues(repaired))

    def test_short_complete_checklist_becomes_plain_bullets(self) -> None:
        content = """## 준비 항목

- [ ] 비용 확인
- [ ] 예약 여부 확인
"""
        repaired = app.repair_draft_structure_locally(content, "준비")
        self.assertNotIn("- [ ]", repaired)
        self.assertIn("- 비용 확인", repaired)
        self.assertIn("- 예약 여부 확인", repaired)

    def test_ai_production_report_opening_is_rejected(self) -> None:
        content = "이 글은 건강을 챙기고 싶은 분들을 위해 준비했습니다.\n\n## 식사\n\n현재 식사를 기록해 봅니다."
        self.assertIn("AI 제작형 도입 문구", app.draft_content_quality_issues(content))

    def test_ai_production_preview_opening_is_rejected(self) -> None:
        content = "식사와 활동을 중심으로 무엇부터 바꿀지 살펴보겠습니다. 순서대로 정리했습니다.\n\n## 식사\n\n현재 식사를 기록해 봅니다."
        self.assertIn("AI 제작형 도입 문구", app.draft_content_quality_issues(content))

    def test_ai_production_intro_is_removed_without_rewriting_neighboring_fact(self) -> None:
        content = (
            "복용 전에 제품명과 성분을 확인합니다. 이어서 주의사항을 살펴보겠습니다.\n\n"
            "현재 함께 사용하는 제품을 한곳에 적습니다.\n\n"
            "## 복용 전 확인\n\n포장에 적힌 성분과 사용법을 확인합니다."
        )
        cleaned = app.sanitize_generated_draft(content, "복용 전 확인")
        self.assertNotIn("살펴보겠습니다", cleaned)
        self.assertIn("복용 전에 제품명과 성분을 확인합니다.", cleaned)
        self.assertIn("현재 함께 사용하는 제품을 한곳에 적습니다.", cleaned)
        self.assertNotIn("AI 제작형 도입 문구", app.draft_content_quality_issues(cleaned))

    def test_post_finalize_repairs_ai_intro_and_keeps_style_repetition_as_warning(self) -> None:
        content = (
            "제품명보다 성분을 먼저 확인합니다. 어떤 차이가 있는지 알아보겠습니다. 〔C:claim-1〕\n\n"
            "현재 상태와 공식 안내를 비교합니다.\n\n"
            "## 첫 기준\n\n따라서 첫 항목을 확인합니다.\n\n"
            "## 둘째 기준\n\n따라서 둘째 항목을 확인합니다.\n\n"
            "## 셋째 기준\n\n따라서 셋째 항목을 확인합니다."
        )
        repaired, changed = app.apply_final_platform_structure_repairs({
            "title": "성분 비교", "keyword": "성분", "annotatedContent": content,
            "articlePlan": {"faqCount": 0},
        })
        self.assertTrue(changed)
        self.assertNotIn("알아보겠습니다", repaired["annotatedContent"])
        self.assertIn("〔C:claim-1〕", repaired["annotatedContent"])
        self.assertIn("같은 연결어 문단 시작 반복", app.draft_content_quality_issues(repaired["content"]))
        self.assertNotIn("같은 연결어 문단 시작 반복", app.draft_content_quality_blockers(repaired["content"]))

    def test_long_draft_gets_visual_break_without_changing_prose(self) -> None:
        paragraphs = [
            f"확인 문단 {number}에서는 제품 표시와 현재 상태를 차례로 비교합니다. 확인한 내용은 한곳에 적어 둡니다."
            for number in range(1, 32)
        ]
        content = "\n\n".join([
            "제품을 사용하기 전에는 현재 상태를 먼저 확인합니다.",
            "한 번에 한 조건씩 나누면 확인한 내용을 구분하기 쉽습니다.",
            "## 사용 전 확인",
            *paragraphs[:16],
            "## 사용 중 확인",
            *paragraphs[16:],
        ])
        repaired = app.repair_draft_structure_locally(content, "제품 사용")
        self.assertGreater(app.markdown_visual_break_report(repaired)["callouts"], 0)
        self.assertNotIn("장문 시각 구분 부족: 목록·표·주의 상자 중 하나 필요", app.draft_content_quality_issues(repaired))
        for paragraph in paragraphs:
            self.assertIn(paragraph, repaired)

    def test_long_form_rejects_underdeveloped_h2(self) -> None:
        intro = "도입 문장입니다. " * 80
        content = f"{intro}\n\n## 식사\n\n짧은 설명입니다.\n\n## 활동\n\n" + ("생활 속 활동 장면을 구체적으로 관찰하고 기록합니다. " * 12)
        self.assertTrue(any("내용이 빈약한 소제목: 식사" in item for item in app.draft_content_quality_issues(content)))

    def test_unsourced_health_outcome_language_is_rejected(self) -> None:
        sources = [{"title": "식사 원칙", "url": "https://www.who.int/example", "summary": "다양한 식품 섭취 원칙", "official": True}]
        issues = app.generated_evidence_scope_issues(
            "간식을 바꾸면 영양 밀도가 달라집니다. 주말 기상 시간을 맞추면 자연스럽게 졸음이 옵니다.",
            sources,
        )
        self.assertTrue(any("비교·효능 표현" in item for item in issues))

    def test_neutral_health_journaling_guidance_does_not_require_external_evidence(self) -> None:
        issues = app.generated_evidence_scope_issues(
            "일상 기록은 식사, 움직임, 수면으로 나누어 정리할 수 있습니다.",
            [],
            force_ymyl=True,
        )
        self.assertNotIn("근거 없는 사실 주장: general_fact", issues)

    def test_unsaturated_fat_is_not_allowed_as_a_translation_of_harmful_fat(self) -> None:
        issues = app.generated_evidence_scope_issues(
            "가공식품에 많은 불포화 지방은 건강에 해로울 수 있어 줄여야 합니다 "
            "[WHO 원문](https://www.who.int/healthy-diet)",
            [{
                "title": "WHO Healthy diet",
                "url": "https://www.who.int/healthy-diet",
                "summary": "Foods low in unhealthy fats form part of a healthy diet.",
                "excerpt": "Foods low in unhealthy fats, free sugars and sodium.",
                "type": "official",
                "official": True,
            }],
            force_ymyl=True,
        )
        self.assertIn("근거 의미 충돌: 불포화 지방을 유해 지방으로 표현", issues)

    def test_materialized_source_marker_moves_after_claim(self) -> None:
        sources = [{
            "title": "WHO 건강한 식사",
            "url": "https://www.who.int/healthy-diet",
            "summary": "균형과 다양성을 설명합니다.",
            "official": True,
        }]
        rendered = app.materialize_source_citations("[S1] 첫째, 균형을 확인합니다.", sources)
        self.assertTrue(rendered.startswith("첫째, 균형을 확인합니다."))
        self.assertTrue(rendered.endswith("[WHO 원문](https://www.who.int/healthy-diet)"))

    def test_long_form_requires_two_intro_paragraphs_before_first_h2(self) -> None:
        body = "생활 속에서 확인할 장면을 구체적으로 적어봅니다. " * 35
        content = f"## 첫 소제목\n\n{body}\n\n## 둘째 소제목\n\n{body}"
        self.assertIn("도입 문단 부족: 0/2", app.draft_content_quality_issues(content))

    def test_repetitive_suggestions_and_institution_openings_are_rejected(self) -> None:
        source = "https://www.who.int/example"
        intro = "오늘의 생활 장면을 떠올립니다.\n\n현재 선택 기준부터 차분히 구분합니다."
        paragraphs = []
        for index in range(10):
            paragraphs.append(
                f"WHO는 확인 기준 {index}을 설명합니다[WHO 원문]({source}). 오늘 한 가지를 확인해보세요."
            )
        content = intro + "\n\n## 생활 기준\n\n" + "\n\n".join(paragraphs) + "\n\n## 다음 선택\n\n" + ("현재 상황에 맞는 선택을 기록합니다. " * 30)
        issues = app.draft_content_quality_issues(content)
        self.assertTrue(any(item.startswith("권유형 종결 과다:") for item in issues))
        self.assertTrue(any(item.startswith("기관명 문장 시작 반복:") for item in issues))

    def test_joined_intro_is_split_without_rewriting_sentences(self) -> None:
        content = "첫 문장은 상황을 설명합니다. 둘째 문장은 선택을 좁힙니다.\n\n## 기준\n\n본문입니다."
        repaired = app.ensure_two_intro_paragraphs(content)
        self.assertIn("첫 문장은 상황을 설명합니다.\n\n둘째 문장은 선택을 좁힙니다.", repaired)

    def test_missing_intro_is_restored_without_new_factual_claims(self) -> None:
        content = "## 식사 선택\n\n확인한 메뉴를 적어봅니다.\n\n## 움직임\n\n오늘의 장면을 돌아봅니다."
        repaired = app.ensure_required_intro_paragraphs(
            content,
            "건강 관리에 도움이 되는 생활 습관",
            ["식사 선택", "움직임"],
        )
        first_h2 = repaired.index("## 식사 선택")
        intro = repaired[:first_h2].strip().split("\n\n")
        self.assertEqual(len(intro), 2)
        self.assertIn("?", intro[0])
        self.assertFalse(app.generated_evidence_scope_issues("\n\n".join(intro), [], force_ymyl=True))

    def test_repeated_institution_openings_keep_claims_and_links(self) -> None:
        source = "https://www.who.int/example"
        content = (
            f"WHO는 첫 사실을 설명합니다[WHO 원문]({source}).\n\n"
            f"WHO 자료에 따르면 둘째 사실도 확인됩니다[WHO 원문]({source}).\n\n"
            f"WHO는 셋째 사실을 설명합니다[WHO 원문]({source})."
        )
        repaired = app.reduce_repeated_institution_openings(content, keep=2)
        self.assertEqual(repaired.count("WHO는") + repaired.count("WHO 자료에 따르면"), 2)
        self.assertIn("셋째 사실을 설명합니다", repaired)
        self.assertEqual(repaired.count(source), 3)

    def test_excess_suggestion_endings_are_varied_without_dropping_actions(self) -> None:
        content = "\n\n".join([
            "오늘 먹은 메뉴를 적어보세요.",
            "오래 앉아 있던 시간을 확인해보세요.",
            "잠든 시각을 기록해보세요.",
            "달라진 장면을 살펴보세요.",
            "비슷한 날을 나누어보세요.",
            "다음 선택을 생각해보세요.",
        ])
        repaired = app.reduce_repeated_suggestion_endings(content, keep=4)
        self.assertEqual(len(re.findall(r"보세요[.!?。！？]*$", repaired, flags=re.MULTILINE)), 4)
        self.assertIn("나누어 봅니다", repaired)
        self.assertIn("생각해봅니다", repaired)
        self.assertNotIn("권유형 종결 과다", app.draft_content_quality_issues(repaired))

    def test_institution_possessive_is_never_cut_into_broken_particle(self) -> None:
        source = "https://www.who.int/example"
        content = (
            f"WHO는 첫 사실을 설명합니다[WHO 원문]({source}).\n\n"
            f"WHO는 둘째 사실을 설명합니다[WHO 원문]({source}).\n\n"
            f"WHO의 건강 식사 원칙은 적용 조건을 함께 설명합니다[WHO 원문]({source})."
        )
        repaired = app.reduce_repeated_institution_openings(content, keep=2)
        self.assertIn("WHO의 건강 식사 원칙", repaired)
        self.assertNotIn("\n\n의 건강 식사 원칙", repaired)

    def test_section_addition_is_inserted_before_the_next_h2(self) -> None:
        content = "## 첫째\n\n기존 첫 문단입니다.\n\n## 둘째\n\n기존 둘째 문단입니다."
        merged = app.append_section_additions(content, {"첫째": "새로 보강한 문단입니다."})
        self.assertLess(merged.index("새로 보강한 문단"), merged.index("## 둘째"))
        self.assertIn("기존 첫 문단입니다.", merged)
        self.assertIn("기존 둘째 문단입니다.", merged)

    def test_missing_reviewed_h2_is_restored_at_its_original_position(self) -> None:
        outline = ["첫째", "빠진 둘째", "셋째"]
        content = "## 첫째\n\n기존 첫 문단입니다.\n\n## 셋째\n\n기존 셋째 문단입니다."
        merged = app.append_section_additions(
            content,
            {"빠진 둘째": "누락된 소제목에 들어갈 검증된 보강 문단입니다."},
            outline,
        )
        self.assertLess(merged.index("## 첫째"), merged.index("## 빠진 둘째"))
        self.assertLess(merged.index("## 빠진 둘째"), merged.index("## 셋째"))
        self.assertFalse(app.generated_outline_issues(merged, outline))

    def test_missing_reviewed_h2_is_inserted_before_faq(self) -> None:
        outline = ["첫째", "마지막 본문"]
        content = (
            "## 첫째\n\n기존 첫 문단입니다.\n\n"
            "## FAQ\n\n### Q1. 무엇을 확인하나요?\n\n기록을 확인합니다."
        )
        merged = app.append_section_additions(
            content,
            {"마지막 본문": "마지막 본문에 필요한 보강 문단입니다."},
            outline,
        )
        self.assertLess(merged.index("## 마지막 본문"), merged.index("## FAQ"))

    def test_short_candidate_with_missing_h2_is_section_repairable(self) -> None:
        self.assertTrue(app.section_contract_is_repairable(
            [],
            [],
            ["검토 목차 누락: 사용 중 확인할 점"],
            [],
        ))
        self.assertTrue(app.section_contract_is_repairable(
            ["내용이 빈약한 소제목: 사용 중 확인할 점"],
            [],
            ["검토 목차 누락: 사용 중 확인할 점"],
            [],
        ))
        self.assertFalse(app.section_contract_is_repairable(
            [],
            ["제목 범위 밖 주제 포함: 보험"],
            ["검토 목차 누락: 사용 중 확인할 점"],
            [],
        ))

    def test_section_additions_can_spread_small_final_gap_across_two_headings(self) -> None:
        first_body = (
            "첫 번째 항목은 공식 자료에서 확인한 범위만 비교하고, "
            "복용 중 느낀 변화는 날짜와 함께 기록해 의료진에게 전달합니다. "
            "임의로 용량을 바꾸지 않고 처방 내용을 다시 확인합니다."
        )
        second_body = (
            "두 번째 항목은 연령과 현재 복용 약을 함께 적어 두고, "
            "진료 시 기존 질환과 불편했던 증상을 빠짐없이 전달합니다. "
            "결정은 처방 의료진과 상의한 뒤 진행합니다."
        )
        provider_results = [
            {
                "choices": [{"finish_reason": "stop", "message": {"content": first_body}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 20},
            },
            {
                "choices": [{"finish_reason": "stop", "message": {"content": second_body}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 8},
            },
        ]
        with patch.object(
            app,
            "_json_request_with_transient_retries",
            side_effect=provider_results,
        ) as provider:
            result = app.request_ai_section_additions(
                api_key="test",
                base_url="https://example.test",
                model="test-model",
                keyword="테스트약",
                title="테스트약 선택 기준",
                content="도입 문단입니다.",
                outline=["첫 번째 기준", "두 번째 기준"],
                source_text="공식 근거 자료",
                sources=[],
                claim_spec_contract="허용된 ClaimSpec 없음",
                missing_chars=100,
                timeout=5,
                minimum_section_count=2,
            )

        self.assertIsNotNone(result)
        self.assertEqual(result["sectionCount"], 2)
        self.assertIn("## 첫 번째 기준", result["content"])
        self.assertIn("## 두 번째 기준", result["content"])
        self.assertEqual(result["inputTokens"], 15)
        self.assertEqual(result["outputTokens"], 28)
        self.assertEqual(provider.call_count, 2)

    def test_outline_alignment_never_overwrites_an_exact_reviewed_heading(self) -> None:
        outline = ["첫 번째 기준", "두 번째 기준"]
        markdown = "\n\n".join([
            "## 별도 도입",
            "도입 설명입니다.",
            "## 첫 번째 기준",
            "첫 번째 본문입니다.",
            "## 다른 표현의 둘째 항목",
            "두 번째 본문입니다.",
        ])

        aligned = app.align_generated_h2_to_outline(markdown, outline)

        self.assertEqual(aligned.count("## 첫 번째 기준"), 1)
        self.assertEqual(aligned.count("## 두 번째 기준"), 1)
        self.assertIn("## 별도 도입", aligned)

    def test_markdown_sentence_splitter_preserves_urls(self) -> None:
        text = "WHO 자료를 확인했습니다. [원문](https://www.who.int/news-room/fact-sheets/detail/healthy-diet) 다음 문장입니다."
        chunks = app.markdown_sentence_chunks(text)
        self.assertEqual(len(chunks), 2)
        self.assertIn("https://www.who.int/news-room", chunks[1])

    def test_generation_prompt_keeps_valid_short_candidate_for_expansion(self) -> None:
        source = Path(app.__file__).read_text(encoding="utf-8")
        self.assertIn("section_contract_is_repairable", source)
        self.assertIn("보강할 직전 원고", source)

    def test_evidence_warning_does_not_trigger_full_draft_regeneration(self) -> None:
        outline = ["복용 전 성분 확인", "함께 먹는 약 확인", "복용 뒤 기록"]
        content = "\n\n".join([
            "약을 고르기 전에는 제품명보다 성분표를 먼저 확인합니다.",
            "같은 성분이 여러 제품에 겹치지 않는지 차례로 살펴봅니다.",
            *[
                f"## {heading}\n\n"
                + (
                    "포장과 설명서에 적힌 성분을 확인하고 현재 사용하는 제품과 나란히 적습니다. "
                    "확인한 내용은 임의로 해석하지 않고 의료진에게 보여 줄 수 있게 보관합니다. "
                ) * 3
                for heading in outline
            ],
        ])
        provider_result = {
            "choices": [{
                "finish_reason": "stop",
                "message": {"content": content},
            }],
            "usage": {"prompt_tokens": 10, "completion_tokens": 20},
        }
        warning = "근거 링크 없는 건강 주장: dosage"

        with (
            patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test"}),
            patch.object(app, "_json_request_with_transient_retries", return_value=provider_result) as provider,
            patch.object(app, "draft_content_quality_issues", return_value=[]),
            patch.object(app, "generated_scope_issues", return_value=[]),
            patch.object(app, "generated_outline_issues", return_value=[]),
            patch.object(app, "generated_faq_contract_issues", return_value=[]),
            patch.object(app, "deterministic_claim_contract_issues", return_value=[]),
            patch.object(app, "generated_evidence_scope_issues", return_value=[warning]),
        ):
            result = app.request_ai_draft(
                "아세트아미노펜 복용 전 확인사항",
                "아세트아미노펜 복용 전 확인사항",
                "정보형",
                outline,
                [],
                {"modelRouting": "flash_only"},
                article_plan={"outline": outline, "faqCount": 0},
                length_profile={"minimum": 200, "targetMin": 300, "targetMax": 1200},
            )

        self.assertIsNotNone(result)
        self.assertEqual(provider.call_count, 1)
        self.assertEqual(result["validationWarnings"], [warning])

    def test_claim_warning_saves_reviewable_draft_without_regeneration(self) -> None:
        outline = ["복용 전 성분 확인", "함께 먹는 약 확인", "복용 뒤 기록"]
        content = "\n\n".join([
            "약을 고르기 전에는 제품명보다 성분표를 먼저 확인합니다.",
            "같은 성분이 여러 제품에 겹치지 않는지 차례로 살펴봅니다.",
            *[
                f"## {heading}\n\n"
                + ("확인한 내용은 임의로 해석하지 않고 의료진에게 보여 줄 수 있게 보관합니다. " * 4)
                for heading in outline
            ],
        ])
        provider_result = {
            "choices": [{"finish_reason": "stop", "message": {"content": content}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 20},
        }
        warning = "high_risk_block_without_claim_id"

        with (
            patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test"}),
            patch.object(app, "_json_request_with_transient_retries", return_value=provider_result) as provider,
            patch.object(app, "draft_content_quality_issues", return_value=[]),
            patch.object(app, "generated_scope_issues", return_value=[]),
            patch.object(app, "generated_outline_issues", return_value=[]),
            patch.object(app, "generated_faq_contract_issues", return_value=[]),
            patch.object(app, "deterministic_claim_contract_issues", return_value=[warning]),
            patch.object(app, "generated_evidence_scope_issues", return_value=[]),
        ):
            result = app.request_ai_draft(
                "복용 전 확인사항",
                "복용 전 확인사항",
                "정보형",
                outline,
                [],
                {"modelRouting": "flash_only"},
                article_plan={"outline": outline, "faqCount": 0},
                length_profile={"minimum": 200, "targetMin": 300, "targetMax": 1200},
            )

        self.assertIsNotNone(result)
        self.assertEqual(provider.call_count, 1)
        self.assertEqual(result["validationWarnings"], [warning])

    def test_clean_draft_just_below_editorial_target_is_preserved(self) -> None:
        outline = ["복용 전 확인", "복용 중 기록", "의료진과 상의할 점"]
        content = "\n\n".join([
            "복용 전에는 처방전과 제품 정보를 나란히 확인합니다.",
            "현재 복용 중인 약을 적어 두면 상담할 내용을 빠뜨리지 않을 수 있습니다.",
            *[
                f"## {heading}\n\n" + ("확인한 내용을 임의로 바꾸지 않고 기록해 의료진에게 보여 줍니다. " * 16)
                for heading in outline
            ],
        ])
        self.assertGreaterEqual(app.markdown_visible_char_count(content, exclude_whitespace=False), 1800)
        self.assertLess(app.markdown_visible_char_count(content, exclude_whitespace=False), 2000)
        provider_result = {
            "choices": [{"finish_reason": "stop", "message": {"content": content}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 20},
        }
        with (
            patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test"}),
            patch.object(app, "_json_request_with_transient_retries", return_value=provider_result) as provider,
            patch.object(app, "request_ai_section_additions", return_value=None),
            patch.object(app, "draft_content_quality_issues", return_value=[]),
            patch.object(app, "generated_scope_issues", return_value=[]),
            patch.object(app, "generated_outline_issues", return_value=[]),
            patch.object(app, "generated_faq_contract_issues", return_value=[]),
            patch.object(app, "deterministic_claim_contract_issues", return_value=[]),
            patch.object(app, "generated_evidence_scope_issues", return_value=[]),
        ):
            result = app.request_ai_draft(
                "복용 전 확인사항",
                "복용 전 확인사항",
                "정보형",
                outline,
                [],
                {"modelRouting": "flash_only"},
                article_plan={"outline": outline, "faqCount": 0},
                length_profile={"minimum": 2000, "targetMin": 2200, "targetMax": 3200},
            )

        self.assertIsNotNone(result)
        self.assertEqual(result["provider"], "deepseek-v4-flash")
        self.assertEqual(provider.call_count, 1)

    def test_long_draft_with_missing_reviewed_h2_uses_section_repair_once(self) -> None:
        outline = ["0.25mg와 0.5mg의 차이", "복용 전 확인", "상담할 점"]
        generated = "도입 문장입니다.\n\n" + ("근거 범위 안에서 확인할 내용을 설명합니다. " * 90)
        repaired = "\n\n".join(
            f"## {heading}\n\n확인할 내용을 근거 범위 안에서 설명합니다."
            for heading in outline
        ) + "\n\n" + ("추가 설명입니다. " * 220)
        provider_result = {
            "choices": [{"finish_reason": "stop", "message": {"content": generated}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 20},
        }
        expansion_result = {
            "content": repaired,
            "inputTokens": 5,
            "outputTokens": 10,
            "sectionCount": 3,
        }
        with (
            patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test"}),
            patch.object(app, "_json_request_with_transient_retries", return_value=provider_result) as provider,
            patch.object(app, "request_ai_section_additions", return_value=expansion_result) as expansion,
            patch.object(app, "draft_content_quality_issues", return_value=[]),
            patch.object(app, "generated_scope_issues", return_value=[]),
            patch.object(
                app,
                "generated_outline_issues",
                side_effect=[
                    [f"검토 목차 누락: {heading}" for heading in outline],
                    [],
                ],
            ),
            patch.object(app, "generated_faq_contract_issues", return_value=[]),
            patch.object(
                app,
                "deterministic_claim_contract_issues",
                side_effect=[
                    ["block_numeric_value_outside_claim_spec"],
                    [],
                ],
            ),
            patch.object(app, "generated_evidence_scope_issues", return_value=[]),
        ):
            result = app.request_ai_draft(
                "리보트릴정",
                "리보트릴정 용량별 확인 기준",
                "정보형",
                outline,
                [],
                {"modelRouting": "flash_only"},
                article_plan={"outline": outline, "faqCount": 0},
                length_profile={"minimum": 2000, "targetMin": 2200, "targetMax": 3200},
            )

        self.assertIsNotNone(result)
        self.assertEqual(provider.call_count, 1)
        self.assertEqual(expansion.call_count, 1)
        self.assertIn("## 0.25mg와 0.5mg의 차이", result["content"])

    def test_draft_candidate_rank_prefers_complete_reviewable_article(self) -> None:
        complete_with_evidence_warnings = app.draft_candidate_rank(
            visible=2400,
            minimum=2000,
            structural=[],
            scope=[],
            outline=[],
            faq=[],
            claims=[],
            evidence=["근거 경고"] * 5,
        )
        structurally_incomplete = app.draft_candidate_rank(
            visible=3000,
            minimum=2000,
            structural=["장문 시각 구분 부족"],
            scope=[],
            outline=[],
            faq=[],
            claims=[],
            evidence=[],
        )
        self.assertLess(complete_with_evidence_warnings, structurally_incomplete)

    def test_deterministic_claim_contract_accepts_exact_claim_id(self) -> None:
        sources = [{
            "title": "공식 복용 안내",
            "url": "https://example.go.kr/drug",
            "summary": "이 약은 하루 10mg 복용합니다.",
            "official": True,
            "type": "official",
        }]
        catalog = app.build_evidence_catalog(sources)
        specs = app.build_claim_specs(catalog)
        claim_id = specs[0]["claimId"]
        issues = app.deterministic_claim_contract_issues(
            f"## 복용법\n\n이 약은 하루 10mg 복용합니다. 〔C:{claim_id}〕",
            keyword="의약품",
            title="의약품 복용 안내",
            outline=["복용법"],
            faq_count=0,
            evidence_catalog=catalog,
            claim_specs=specs,
        )
        self.assertEqual(issues, [])

    def test_deterministic_claim_contract_rejects_unmarked_high_risk_claim(self) -> None:
        catalog = app.build_evidence_catalog([])
        issues = app.deterministic_claim_contract_issues(
            "## 복용법\n\n이 약은 하루 15mg 복용합니다.",
            keyword="의약품",
            title="의약품 복용 안내",
            outline=["복용법"],
            faq_count=0,
            evidence_catalog=catalog,
            claim_specs=[],
        )
        self.assertIn("high_risk_block_without_claim_id", issues)

    def test_claim_repair_regenerates_unsupported_numeric_block_from_safe_template(self) -> None:
        sources = [{
            "title": "공식 복용 안내",
            "url": "https://example.go.kr/drug",
            "summary": "이 약은 하루 10mg 복용합니다.",
            "official": True,
            "type": "official",
        }]
        catalog = app.build_evidence_catalog(sources)
        specs = app.build_claim_specs(catalog)
        repaired, issues = app.repair_invalid_claims_from_specs(
            "## 복용법\n\n이 약은 하루 15mg 복용합니다.",
            keyword="의약품", title="의약품 복용 안내", outline=["복용법"], faq_count=0,
            evidence_catalog=catalog, claim_specs=specs,
        )
        self.assertNotIn("15mg", repaired)
        self.assertIn("공식 허가자료", repaired)
        self.assertIn("unsupported_numeric_block_regenerated_from_evidence_template", issues)

    def test_claim_repair_checks_paragraph_attached_directly_to_heading(self) -> None:
        content = (
            "## 상처 부위와 상태에 따른 선택 기준\n"
            "헤르페스 연고를 고를 때 가장 먼저 살펴볼 것은 현재 수포의 진행 단계입니다. "
            "전구증상 단계라면 아시클로버 연고를 바로 바르는 것이 도움이 될 수 있습니다. "
            "이 시기에는 항바이러스제의 억제 효과를 가장 잘 활용할 수 있습니다."
        )

        repaired, issues = app.repair_invalid_claims_from_specs(
            content,
            keyword="아시클로버 연고",
            title="아시클로버 연고 선택 기준",
            outline=["상처 부위와 상태에 따른 선택 기준"],
            faq_count=0,
            evidence_catalog=app.build_evidence_catalog([]),
            claim_specs=[],
        )

        self.assertIn("## 상처 부위와 상태에 따른 선택 기준", repaired)
        self.assertNotIn("바로 바르는 것이 도움이", repaired)
        self.assertIn("공식 허가자료", repaired)
        self.assertIn(
            "unsupported_high_risk_block_regenerated_from_evidence_template",
            issues,
        )

    def test_final_platform_contract_repairs_block_level_evidence_failures(self) -> None:
        sources = [{
            "title": "공식 복용 안내",
            "url": "https://example.go.kr/drug",
            "summary": "이 약은 하루 10mg 복용합니다.",
            "official": True,
            "type": "official",
        }]
        draft = {
            "id": "final-repair",
            "keyword": "의약품",
            "title": "의약품 복용 안내",
            "outline": ["복용법"],
            "articlePlan": {"faqCount": 0},
            "sources": sources,
            "content": "도입 문단입니다.\n\n## 복용법\n\n이 약은 하루 15mg 복용합니다.",
            "annotatedContent": "도입 문단입니다.\n\n## 복용법\n\n이 약은 하루 15mg 복용합니다.",
        }
        repaired, bundle = app.finalize_platform_evidence_contract(draft, "naver", article_id="final-repair")
        evidence_codes = {
            str(item.get("code") or "")
            for item in (bundle.get("qualityGateV2") or {}).get("hardFailures", [])
            if isinstance(item, dict)
        } & app.EVIDENCE_CONTRACT_FAILURE_CODES
        self.assertEqual(evidence_codes, set())
        self.assertNotIn("15mg", repaired["content"])
        self.assertTrue(repaired["finalEvidenceValidationV2"]["attempted"])
        self.assertEqual(repaired["finalEvidenceValidationV2"]["status"], "passed")

    def test_saved_draft_evidence_repair_uses_final_contract_and_returns_audit(self) -> None:
        sources = [{
            "title": "공식 복용 안내",
            "url": "https://example.go.kr/drug",
            "summary": "이 약은 하루 10mg 복용합니다.",
            "official": True,
            "type": "official",
        }]
        catalog = app.build_evidence_catalog(sources)
        specs = app.build_claim_specs(catalog)
        draft = {
            "id": "saved-final-repair",
            "keyword": "의약품",
            "title": "의약품 복용 안내",
            "outline": ["복용법"],
            "articlePlan": {"faqCount": 0},
            "sources": sources,
            "evidenceCatalog": catalog,
            "claimSpecs": specs,
            "content": "도입 문단입니다.\n\n## 복용법\n이 약은 하루 15mg 복용합니다.",
            "annotatedContent": "도입 문단입니다.\n\n## 복용법\n이 약은 하루 15mg 복용합니다.",
            "platformVariants": {},
            "imageManifest": {
                "state": "ready",
                "slots": [{
                    "slotId": "body-1",
                    "layoutRole": "body",
                    "selectedBinding": {"assetId": "missing-image"},
                }],
            },
        }

        with tempfile.TemporaryDirectory() as temp_dir:
            posts_file = Path(temp_dir) / "posts.json"
            queue_file = Path(temp_dir) / "queue.json"
            app.write_json(posts_file, [draft])
            app.write_json(queue_file, [])
            with (
                patch.object(app, "POSTS_FILE", posts_file),
                patch.object(app, "QUEUE_FILE", queue_file),
                patch.object(app, "enrich_draft", side_effect=lambda item: dict(item)),
                patch.object(app, "run_checks", return_value={"ok": True}),
                patch.object(app, "_persist_v3_revision"),
                patch.object(app, "publishable_content_minimum", return_value=0),
                patch.object(app.JOB_STORE, "latest_human_review", return_value={}),
                patch.object(app.JOB_STORE, "list_jobs", return_value=[]),
                patch.object(app.JOB_STORE, "active_image_revision", return_value={}),
                patch.object(app.JOB_STORE, "persist_image_revision"),
                patch.object(app.JOB_STORE, "update_image_projection"),
            ):
                result = app.repair_saved_draft_evidence({"ids": [draft["id"]]})

            stored = app.read_json(posts_file, [])[0]

        self.assertTrue(result["ok"])
        self.assertEqual(result["results"][0]["status"], "passed")
        self.assertNotIn("15mg", stored["content"])
        self.assertEqual(stored["finalEvidenceValidationV2"]["status"], "passed")
        self.assertEqual(
            stored["imageManifestReconciliationV2"]["status"],
            "pending_without_active_manifest",
        )

    def test_final_document_manifest_rebases_validated_assets_to_new_revision(self) -> None:
        prompts = [
            {"role": "representative", "slotId": "hero", "prompt": "대표"},
            {"role": "context", "slotId": "context", "sectionId": "a", "prompt": "맥락"},
            {"role": "action", "slotId": "usage", "sectionId": "b", "prompt": "사용"},
            {"role": "decision", "slotId": "warning", "sectionId": "c", "prompt": "주의"},
        ]
        assets = [
            {
                "id": f"asset-{item['slotId']}", "slotId": item["slotId"],
                "role": item["role"], "sectionId": item.get("sectionId", ""),
                "status": "approved",
            }
            for item in prompts
        ]
        draft = {
            "id": "rebase-final-images",
            "keyword": "생활정보",
            "title": "생활정보 확인",
            "sources": [],
            "imagePrompts": prompts,
            "generatedImages": assets,
        }
        identity, manifest, readiness = app.build_final_document_image_manifest(
            draft,
            {"revisionHash": "document-new"},
            article_id=draft["id"],
            previous_manifest={"manifestRevisionId": "manifest-old", "lifecycle": "active"},
        )

        self.assertEqual(identity["schemaVersion"], 1)
        self.assertEqual(manifest["documentRevisionId"], "document-new")
        self.assertEqual(manifest["previousManifestRevisionId"], "manifest-old")
        self.assertTrue(readiness["ready"])
        self.assertEqual(readiness["boundCount"], 4)

    def test_generate_draft_does_not_reprocess_validated_ai_candidate(self) -> None:
        headings = [
            "식사 전후에 달라지는 장면 기록",
            "반복되는 생활 흐름을 비교하는 순서",
            "상담 전에 메모를 정리하는 방법",
        ]
        marker = "검증을 통과한 이 문단은 저장 단계에서 삭제되거나 다른 문장으로 교체되면 안 됩니다."
        paragraph = " ".join([
            marker,
            "아침과 저녁의 식사 시간과 몸 상태를 같은 형식으로 적으면 서로 다른 날의 흐름을 비교하기 쉽습니다.",
            "한 번에 결론을 내리기보다 반복해서 나타나는 장면과 달라진 조건을 나누어 기록합니다.",
        ] * 12)
        validated = "\n\n".join([
            "첫 기록은 평소와 달랐던 식사 장면에서 시작합니다.",
            "판단을 서두르지 않고 생활 흐름을 나누어 보는 것이 이 글의 출발점입니다.",
            *[f"## {heading}\n\n{paragraph}" for heading in headings],
        ])
        ai_payload = {
            "content": validated,
            "provider": "deepseek-v4-flash",
            "inputTokens": 10,
            "outputTokens": 20,
            "cost": 0,
        }
        image_prompts = [
            {"prompt": f"scene {index}", "alt": f"장면 {index}", "section": headings[index % len(headings)]}
            for index in range(3)
        ]
        with (
            patch.object(app, "request_ai_draft", return_value=ai_payload),
            patch.object(app, "request_ai_image_prompts", return_value=(image_prompts, "test")),
            patch.object(app, "published_internal_link_candidates", return_value=[]),
            patch.object(app, "draft_content_quality_issues", return_value=[]),
            patch.object(app, "generated_scope_issues", return_value=[]),
            patch.object(app, "generated_outline_issues", return_value=[]),
            patch.object(app, "generated_faq_contract_issues", return_value=[]),
            patch.object(app, "generated_evidence_scope_issues", return_value=[]),
            patch.object(app, "diversify_intro") as destructive_intro_rewrite,
            patch.object(app, "enrich_draft", side_effect=lambda value: value),
        ):
            draft = app.generate_draft({
                "keyword": "생활 기록",
                "title": "생활 기록에서 반복되는 흐름을 비교하는 법",
                "preserveTitle": True,
                "outline": headings,
                "sources": [{"isFallback": True, "title": "자료 없음", "url": ""}],
                "imageCount": 3,
                "length": "long",
            })

        self.assertEqual(draft["content"], validated)
        self.assertIn(marker, draft["content"])
        self.assertEqual(draft["introAudit"]["provider"], "validated-ai-draft")
        destructive_intro_rewrite.assert_not_called()

    def test_invalid_empty_or_editorial_link_marker_is_rejected_and_removed(self) -> None:
        content = "## 활동\n\n본문입니다.\n\n링크: [WHO](https://www.who.int/example) 안내([WHO]())."
        self.assertIn("잘못된 링크 표기", app.draft_content_quality_issues(content))
        cleaned = app.sanitize_generated_draft(content, "건강")
        self.assertNotIn("링크:", cleaned)
        self.assertNotIn("]()", cleaned)

    def test_parenthesized_source_only_line_is_removed(self) -> None:
        content = "## 식사\n\n본문입니다.\n\n(출처: [WHO](https://www.who.int/example) Healthy diet)."
        cleaned = app.sanitize_generated_draft(content, "건강")
        self.assertNotIn("출처:", cleaned)

    def test_requested_faq_requires_a_real_question_and_answer(self) -> None:
        malformed = "## 생활 기록\n\n기록을 이어갑니다.\n\n**FAQ**\n\n한 가지씩 바꾸는 편이 좋습니다."
        self.assertIn("FAQ 개수 불일치: 0/1", app.generated_faq_contract_issues(malformed, 1))
        complete = "## FAQ\n\n### Q1. 무엇부터 기록하면 좋을까요?\n\n식사와 활동 중 한 항목부터 기록해 흐름을 살펴봅니다."
        self.assertEqual(app.generated_faq_contract_issues(complete, 1), [])

    def test_plain_question_inside_faq_is_normalized_to_numbered_heading(self) -> None:
        content = "## FAQ\n\n무엇부터 기록하면 좋을까요?\n\n식사와 활동 중 한 항목부터 기록해 흐름을 살펴봅니다."
        repaired = app.repair_draft_structure_locally(content, "건강")
        self.assertIn("### Q1. 무엇부터 기록하면 좋을까요?", repaired)
        self.assertEqual(app.generated_faq_contract_issues(repaired, 1), [])

    def test_lifestyle_health_fallback_outline_is_not_generic(self) -> None:
        outline = app.fallback_topic_outline(
            "건강",
            "건강 관리에 도움이 되는 식사 운동 생활 습관 정리",
            "정보형",
            [],
        )
        self.assertTrue(any("식사" in item for item in outline))
        self.assertTrue(any("수면" in item for item in outline))
        self.assertNotIn("건강에서 먼저 구분해야 할 개념과 차이", outline)

    def test_curated_official_source_is_not_dropped_by_literal_keyword_filter(self) -> None:
        sources = [{
            "title": "WHO Physical activity 신체 활동 원칙",
            "url": "https://www.who.int/news-room/fact-sheets/detail/physical-activity",
            "summary": "신체 활동과 좌식 생활에 관한 기본 원칙입니다.",
            "type": "official",
            "collectionProvider": "curated evergreen official source",
        }]
        with patch.object(app, "source_page_details", return_value={"excerpt": "공식 신체 활동 안내 본문", "published": ""}):
            ranked = app.enrich_and_rank_sources("건강 식사 운동 수면 습관", sources)
        self.assertEqual(len(ranked), 1)
        self.assertTrue(ranked[0]["official"])

    def test_blog_body_is_reader_context_not_factual_evidence(self) -> None:
        sources = [{
            "title": "수란트라크림 사용 경험을 정리한 블로그",
            "url": "https://blog.naver.com/example/1",
            "summary": "수란트라크림 사용 시기와 체감 변화를 개인 경험으로 자세히 정리한 블로그 본문입니다.",
            "type": "blog",
            "platform": "네이버 블로그",
        }]
        with patch.object(app, "source_page_details", return_value={
            "excerpt": "수란트라크림 개인 사용 경험과 독자가 자주 묻는 질문을 충분한 길이로 정리한 블로그 본문입니다. " * 8,
            "published": "",
            "sourceBodyType": "article",
            "sourceBodyLength": 800,
            "sourceFetchSucceeded": True,
        }):
            ranked = app.enrich_and_rank_sources("수란트라크림", sources)
        self.assertEqual(len(ranked), 1)
        self.assertFalse(ranked[0]["usableAsEvidence"])
        self.assertTrue(ranked[0]["backgroundOnly"])

    def test_generation_blockers_reject_fallback_or_missing_platform_contract(self) -> None:
        draft = {
            "title": "건강 생활 습관",
            "content": "## 식사 균형\n\n짧은 본문",
            "outline": ["식사 균형", "활동 기록"],
            "lengthProfile": {"minimum": 2000},
            "contentQualityIssues": [],
            "ai": {"provider": "template-fallback"},
        }
        blockers = app.draft_generation_blockers(draft)
        self.assertIn("DeepSeek 장문 원고 생성 실패", blockers)
        self.assertTrue(any("검토 목차 누락" in item for item in blockers))
        self.assertTrue(any("본문 분량 부족" in item for item in blockers))

    def test_generation_blockers_accept_reviewed_complete_article(self) -> None:
        paragraph = "식사와 활동 기록을 한꺼번에 바꾸기보다 현재 생활 흐름을 적고 조정할 항목을 하나씩 고릅니다 " * 25
        draft = {
            "title": "건강 생활 습관",
            "content": f"## 식사 균형\n\n{paragraph}\n\n## 활동 기록\n\n{paragraph}",
            "outline": ["식사 균형", "활동 기록"],
            "lengthProfile": {"minimum": 2000},
            "contentQualityIssues": [],
            "ai": {"provider": "deepseek-v4-flash"},
        }
        self.assertEqual(app.draft_generation_blockers(draft), [])

    def test_generation_blockers_accept_clean_article_above_publishable_floor(self) -> None:
        paragraph = "확인한 내용을 임의로 바꾸지 않고 기록해 의료진에게 보여 줍니다. " * 25
        content = f"## 복용 전 확인\n\n{paragraph}\n\n## 복용 중 기록\n\n{paragraph}"
        self.assertGreaterEqual(app.markdown_visible_char_count(content, exclude_whitespace=False), 1800)
        self.assertLess(app.markdown_visible_char_count(content, exclude_whitespace=False), 2000)
        draft = {
            "title": "복용 전 확인사항",
            "content": content,
            "outline": ["복용 전 확인", "복용 중 기록"],
            "lengthProfile": {"minimum": 2000},
            "contentQualityIssues": [],
            "ai": {"provider": "deepseek-v4-flash"},
        }
        self.assertEqual(app.draft_generation_blockers(draft), [])

    def test_multiline_bold_faq_question_is_normalized(self) -> None:
        content = """## FAQ

**Q. 검진 결과가 정상인데도 불편하면

어떻게 확인해야 하나요?**

A. 증상과 생활 기록을 정리해 의료진과 상담합니다.
"""
        repaired = app.repair_draft_structure_locally(content, "건강")
        self.assertIn("### Q1.", repaired)
        self.assertNotIn("FAQ 질문 누락", app.draft_content_quality_issues(repaired))

    def test_plain_h3_questions_inside_faq_receive_numbers(self) -> None:
        content = """## FAQ

### 검진 결과가 정상인데도 증상이 있으면 어떻게 하나요?

생활 기록을 지참해 의료진과 상담합니다.

### 언제 다시 검사하나요?

재검 시점은 담당 의료진과 정합니다.
"""
        repaired = app.repair_draft_structure_locally(content, "건강")
        self.assertIn("### Q1. 검진 결과", repaired)
        self.assertIn("### Q2. 언제 다시", repaired)
        self.assertNotIn("FAQ 질문 누락", app.draft_content_quality_issues(repaired))

    def test_ymyl_quality_gate_keeps_scheduled_draft_for_human_review(self) -> None:
        draft = {
            "id": "health-gate",
            "keyword": "고혈압",
            "intent": "정보형",
            "title": "고혈압 기록 전에 확인할 기준",
            "content": "## 집에서 기록할 항목\n\n혈압 기록은 같은 조건에서 남긴 뒤 의료진과 함께 해석합니다.\n\n## 진료 전 질문\n\n궁금한 점을 적어 상담합니다.",
            "articlePlan": {"uniqueContribution": "고혈압을 검색한 독자가 자신의 조건을 대입해 볼 수 있는 상황별 점검표"},
            "sources": [{"title": "공식 건강 안내", "url": "https://example.gov/health", "summary": "고혈압 기록과 진료 전 확인 방법을 안내하는 공식 자료입니다. 측정 조건과 상담이 필요한 경우를 설명합니다.", "excerpt": "측정 조건과 상담이 필요한 경우", "official": True, "type": "official", "freshness": "current"}],
            "ai": {"provider": "deepseek-v4-flash"},
            "lengthProfile": {"minimum": 1, "targetMin": 1},
        }
        with patch.object(app, "read_json", return_value=[]), patch.object(app, "config_data", return_value={
            "editorial": {"requireHumanReviewForYMYL": True},
            "schedule": {"enabled": True, "autoPublish": True},
            "publishing": {"autoPublish": True},
            "guards": {"flagNumericClaims": True},
        }), patch.object(app.JOB_STORE, "create_job", return_value={}), patch.object(app.JOB_STORE, "update_job", return_value={}):
            checks = app.run_checks(draft)
            draft["checks"] = checks
            item = app.enqueue_draft(draft, "2026-07-20T09:00+09:00", "naver")
        self.assertEqual(checks["qualityGate"]["status"], "hard_block")
        self.assertEqual(item["status"], "source_review_required")
        self.assertFalse(item["autoPublish"])

    def test_generated_draft_sanitizer_removes_meta_title_and_excluded_faq(self) -> None:
        content = """아래는 구조 누락만 보수한 최종 버전입니다.

**제목**: 피부 염증 원인 확인법

이 글에서는 생활 접촉물을 먼저 돌아봅니다.

## 원인 기록

새로 쓴 제품과 증상 시작 시점을 적습니다.

## FAQ

### Q1. 언제 진료하나요?

증상이 계속되면 진료를 받습니다.
"""
        cleaned = app.sanitize_generated_draft(content, "피부 염증 원인 확인법", exclude_faq=True)
        self.assertNotIn("아래는", cleaned)
        self.assertNotIn("**제목**", cleaned)
        self.assertNotIn("FAQ", cleaned)
        self.assertNotIn("이 글에서는", cleaned)
        self.assertIn("## 원인 기록", cleaned)
        self.assertIn("생활 접촉물을", cleaned)

    def test_generated_prose_is_reflowed_for_mobile_readability(self) -> None:
        content = (
            "첫 번째 문장은 선택 기준을 설명합니다. 두 번째 문장은 관리 조건을 설명합니다. "
            "세 번째 문장은 사용 공간을 설명합니다. 네 번째 문장은 안전 조건을 설명합니다.\n\n"
            "## 비교 항목\n\n"
            "- 소음 확인\n- 소비전력 확인\n- 세척 방법 확인"
        )
        reflowed = app.reflow_markdown_paragraphs(content)
        paragraphs = [item for item in app.parse_content_blocks(reflowed) if item.get("type") == "paragraph"]
        self.assertEqual(len(paragraphs), 2)
        self.assertTrue(all(2 <= len(re.findall(r"[.!?](?:\s|$)", str(item.get("text") or ""))) <= 3 for item in paragraphs))
        self.assertTrue(all(len(str(item.get("text") or "")) <= 170 for item in paragraphs))
        self.assertIn("- 소음 확인\n- 소비전력 확인\n- 세척 방법 확인", reflowed)
        self.assertEqual(app.paragraph_readability_report(reflowed)["denseCount"], 0)

    def test_default_mobile_reflow_groups_related_sentences(self) -> None:
        content = "첫 문장은 독자의 상황을 설명합니다. 두 번째 문장은 판단 기준을 설명합니다. 세 번째 문장은 다음 행동을 설명합니다."
        reflowed = app.reflow_markdown_paragraphs(content)
        paragraphs = [item for item in app.parse_content_blocks(reflowed) if item.get("type") == "paragraph"]
        self.assertEqual(len(paragraphs), 1)
        self.assertEqual(len(re.findall(r"[.!?](?:\s|$)", paragraphs[0]["text"])), 3)

    def test_mobile_reflow_preserves_explicit_paragraph_boundaries(self) -> None:
        content = (
            "정품 여부는 공식 허가정보에서 확인합니다.\n\n"
            "복용량은 제품 설명서와 전문가 안내를 따릅니다."
        )
        reflowed = app.reflow_markdown_paragraphs(content)
        paragraphs = [item for item in app.parse_content_blocks(reflowed) if item.get("type") == "paragraph"]

        self.assertEqual(len(paragraphs), 2)
        self.assertIn("확인합니다.\n\n복용량은", reflowed)

    def test_mobile_reflow_preserves_markdown_citation_urls(self) -> None:
        url = "https://nedrug.mfds.go.kr/pbp/cmn/pdfDownload/198501028/UD"
        content = (
            f"허가된 용법은 공식 자료에서 확인할 수 있습니다. "
            f"[식약처 의약품 허가정보]({url}) "
            "복용 전에는 처방 내용을 확인합니다."
        )
        reflowed = app.reflow_markdown_paragraphs(content, max_chars=80, max_sentences=2)
        self.assertIn(f"[식약처 의약품 허가정보]({url})", reflowed)
        self.assertNotIn("https://nedrug.\n", reflowed)
        self.assertEqual(reflowed.count(url), 1)

    def test_naver_editor_table_remains_a_native_table_block(self) -> None:
        document = {
            "title": "용량 비교",
            "blocks": [{
                "blockId": "table-1",
                "type": "table",
                "order": 1,
                "columns": [{"label": "구분"}, {"label": "375mg"}, {"label": "625mg"}],
                "rows": [
                    [{"text": "아목시실린"}, {"text": "250mg"}, {"text": "500mg"}],
                    [{"text": "클라불란산"}, {"text": "125mg"}, {"text": "125mg"}],
                ],
            }],
        }
        package = app.build_server_editor_package(document)
        tables = [item for item in package["blocks"] if item.get("kind") == "table"]
        self.assertEqual(len(tables), 1)
        self.assertEqual(tables[0]["columns"], ["구분", "375mg", "625mg"])
        self.assertEqual(tables[0]["rows"][0], ["아목시실린", "250mg", "500mg"])
        self.assertEqual(len([item for item in package["blocks"] if item.get("kind") == "paragraph"]), 0)
        self.assertIn("<table ", package["html"])
        desktop_helper = (app.ROOT / "scripts" / "cdp_insert_naver_body.mjs").read_text(encoding="utf-8")
        server_worker = (app.ROOT / "scripts" / "server-browser-worker.mjs").read_text(encoding="utf-8")
        self.assertIn("insertNativeTable", desktop_helper)
        self.assertIn("insertNaverNativeTable", server_worker)
        self.assertIn("block.kind === 'table'", server_worker)
        self.assertIn("native_tables_missing", server_worker)

    def test_legacy_flattened_composition_table_is_recovered_once(self) -> None:
        flattened = (
            "| 제품 | 함량 기준 | 성분 | 함량 | 규격 | "
            "| --- | --- | --- | --- | --- | "
            "| 게보린정 | 1정589.3밀리그램 | 이소프로필안티피린 | 150 mg | KP | "
            "| 게보린정 | 1정589.3밀리그램 | 카페인무수물 | 50 mg | KP | "
            "| 게보린정 | 1정589.3밀리그램 | 아세트아미노펜 | 300 mg | USP |"
        )
        document = {
            "title": "성분 확인",
            "blocks": [
                {"blockId": "legacy", "type": "paragraph", "order": 1, "text": flattened},
                {
                    "blockId": "duplicate",
                    "type": "table",
                    "order": 2,
                    "columns": [{"label": "제품"}, {"label": "함량 기준"}, {"label": "성분"}, {"label": "함량"}, {"label": "규격"}],
                    "rows": [[
                        {"text": "게보린정"}, {"text": "1정589.3밀리그램"},
                        {"text": "카페인무수물"}, {"text": "50 mg"}, {"text": "KP"},
                    ]],
                },
                {"blockId": "p1", "type": "paragraph", "sectionId": "s1", "order": 3, "text": "같은 안전 안내 문장입니다."},
                {"blockId": "p2", "type": "paragraph", "sectionId": "s1", "order": 4, "text": "같은 안전 안내 문장입니다."},
            ],
        }

        package = app.build_server_editor_package(document)
        tables = [item for item in package["blocks"] if item.get("kind") == "table"]

        self.assertEqual(len(tables), 1)
        self.assertEqual(len(tables[0]["rows"]), 3)
        self.assertEqual(tables[0]["rows"][0][2], "이소프로필안티피린")
        self.assertNotIn("| --- |", package["html"])
        self.assertEqual(package["html"].count("같은 안전 안내 문장입니다."), 1)

    def test_editorial_note_omits_author_and_review_date(self) -> None:
        disclaimer = "건강·의약품 정보는 개인 진료를 대신하지 않으며, 복용·치료 결정 전 공식 안내와 의료진 상담을 확인하세요."
        document = {
            "title": "의약품 안내",
            "editorialMetadata": {
                "author": "잡학사전 편집팀",
                "reviewedAt": "2026-07-26",
                "healthDisclaimer": disclaimer,
            },
            "blocks": [],
        }
        package = app.build_server_editor_package(document)
        self.assertNotIn("작성자:", package["html"])
        self.assertNotIn("최종 검토일:", package["html"])
        self.assertIn(disclaimer, package["html"])
        notes = [item for item in package["blocks"] if item.get("kind") == "editorial_note"]
        self.assertEqual([item["text"].strip() for item in notes], [disclaimer])
        self.assertIn(
            'class="bl-studio-editorial-note" style="max-width:620px;margin:42px auto 0;padding-top:20px;'
            'border-top:1px solid #e5e7eb;text-align:left;font-size:13px;color:#666;',
            package["html"],
        )

    def test_comfortable_reading_layout_uses_one_consistent_text_width(self) -> None:
        document = {
            "title": "모바일 읽기 폭 확인",
            "blocks": [
                {
                    "blockId": "image-cover",
                    "type": "image",
                    "order": 0,
                    "localPath": "C:/tmp/cover.png",
                    "isRepresentative": True,
                    "alt": "대표 이미지",
                },
                {"blockId": "heading-1", "type": "heading", "level": 2, "order": 1, "text": "확인할 한 가지"},
                {"blockId": "paragraph-1", "type": "paragraph", "order": 2, "text": "짧은 문단이 두 줄로 나뉘어도 양쪽 길이가 지나치게 어긋나지 않아야 합니다."},
                {"blockId": "list-1", "type": "list", "order": 3, "items": ["첫 번째 항목", "두 번째 항목"]},
                {"blockId": "quote-1", "type": "quote", "order": 4, "text": "중요한 안내입니다."},
                {
                    "blockId": "table-1",
                    "type": "table",
                    "order": 5,
                    "columns": [{"label": "구분"}, {"label": "내용"}],
                    "rows": [[{"text": "기준"}, {"text": "확인"}]],
                },
            ],
        }
        package = app.build_server_editor_package(document)
        rendered = package["html"]
        self.assertIn("max-width:620px", rendered)
        self.assertNotIn("max-width:640px", rendered)
        self.assertNotIn("max-width:680px", rendered)
        self.assertIn('data-mobile-layout="comfortable-reading"', rendered)
        self.assertIn("text-align:left;font-size:16px", rendered)
        self.assertIn("overflow-wrap:anywhere", rendered)
        self.assertIn('data-placement="top"', rendered)
        self.assertIn('data-representative="true"', rendered)
        self.assertIn("&#8203;</span>", rendered)
        self.assertIn("text-wrap:balance", rendered)
        self.assertIn("text-wrap:pretty", rendered)

    def test_tistory_cleanup_normalizes_article_and_image_spacing(self) -> None:
        desktop_source = (app.ROOT / "desktop_shell.py").read_text(encoding="utf-8")
        server_source = (app.ROOT / "scripts" / "server-browser-worker.mjs").read_text(encoding="utf-8")
        for source in (desktop_source, server_source):
            self.assertIn("figure.style.margin = '38px auto 42px'", source)
            self.assertIn("paragraph.style.textAlign = 'left'", source)
            self.assertIn("paragraph.classList.contains('bl-studio-editorial-note')", source)
            self.assertIn("paragraphText.startsWith('건강·의약품 정보는 개인 진료를 대신하지 않으며')", source)
            self.assertIn("const isClosingGuidance = paragraphText.includes('공식 원문')", source)
            self.assertIn("paragraph.style.borderTop = '1px solid #e5e7eb'", source)
            self.assertIn("data-blogflow-upload-known", source)
            self.assertIn("insertAdjacentElement('beforebegin', newNode)", source)
            self.assertNotIn("const inlineMarkers = imageMarkers.filter", source)
            self.assertIn("textContent = '\\u200B'", source)
            self.assertIn("data-blogflow-known-sources", source)
            self.assertIn("marker", source)
            self.assertIn("const anchor = caret || marker", source)
            self.assertIn("paragraph.style.setProperty('margin', '0 auto 28px', 'important')", source)
            self.assertIn("paragraph.style.setProperty('padding-bottom', '4px', 'important')", source)
        self.assertIn("newNode.setAttribute('data-blogflow-file', fileName)", server_source)
        self.assertIn("placements.forEach((placement, index)", server_source)
        self.assertIn("paragraph.insertAdjacentElement('afterend', imageNode)", server_source)
        self.assertIn("paragraphsSincePreviousImage", server_source)
        self.assertIn("티스토리 본문 이미지 사이에 문단이 없어 배치를 중단했습니다.", server_source)
        self.assertIn("layoutAudit: result.layoutAudit || null", server_source)
        self.assertIn("paragraphSpacingViolations", server_source)
        self.assertIn("paragraph.style.setProperty('margin', '38px auto 30px', 'important')", server_source)
        self.assertIn("paragraph.style.setProperty('margin', '42px auto 30px', 'important')", server_source)
        self.assertIn("table.compareDocumentPosition(item)", server_source)
        self.assertIn("const tableDimensions = () => page.evaluate", server_source)
        self.assertIn("await growTable('columns', wantedColumns)", server_source)
        self.assertIn("[...new Set(document.querySelectorAll(", server_source)
        self.assertIn("async function clearNaverEditorBody", server_source)
        self.assertIn("const candidateIndex = await paragraphs.evaluateAll", server_source)
        self.assertIn("for (let attempt = 0; attempt < 120; attempt += 1)", server_source)
        self.assertIn("item.closest('.se-placeholder, .__se_placeholder, [class*=\"placeholder\"], [data-placeholder]')", server_source)
        self.assertIn("const isComposerHint = (item)", server_source)
        self.assertIn("const resumeExistingDocument = Boolean(", server_source)
        self.assertIn("for (const block of resumeExistingDocument ? [] : blocks)", server_source)
        self.assertIn("const titleCandidates = [...document.querySelectorAll(", server_source)
        self.assertIn("for (const attribute of ['href', 'data-link', 'data-url', 'data-oglink', 'data-og-url'])", server_source)
        self.assertIn(
            "let body = page.locator(\n    '.se-section-text [contenteditable=\"true\"]:not([aria-hidden=\"true\"])',",
            server_source,
        )
        self.assertIn("await page.keyboard.press('Control+A')", server_source)
        self.assertGreaterEqual(app.PUBLISH_PACKAGE_RENDERER_VERSION, 5)

    def test_service_login_is_disabled(self) -> None:
        self.assertEqual(app.APP_NAME, "BL Studio")
        self.assertEqual(app.SERVICE_AUTH_MODE, "disabled")
        self.assertFalse(app.DEFAULT_CONFIG["serviceAuth"]["enabled"])

    def test_service_auth_token_is_signed_and_expires(self) -> None:
        with (
            patch.object(app, "SERVICE_AUTH_PASSWORD", "test-password"),
            patch.object(app, "SERVICE_AUTH_SESSION_SECRET", "test-session-secret"),
        ):
            token = app.service_auth_issue_token(now=1_000)
            self.assertTrue(app.service_auth_verify_token(token, now=1_001))
            self.assertFalse(app.service_auth_verify_token(token + "x", now=1_001))
            self.assertFalse(
                app.service_auth_verify_token(
                    token,
                    now=1_000 + app.SERVICE_AUTH_SESSION_TTL_SECONDS + 1,
                )
            )

    def test_service_auth_repeated_failures_are_temporarily_blocked(self) -> None:
        client_ip = "203.0.113.10"
        with app.SERVICE_AUTH_LOCK:
            app.SERVICE_AUTH_FAILURES.clear()
            app.SERVICE_AUTH_BLOCKED_UNTIL.clear()
        for offset in range(app.SERVICE_AUTH_MAX_FAILURES):
            app.service_auth_record_failure(client_ip, now=2_000 + offset)
        self.assertGreater(app.service_auth_block_remaining(client_ip, now=2_010), 0)
        app.service_auth_clear_failures(client_ip)
        self.assertEqual(app.service_auth_block_remaining(client_ip, now=2_010), 0)

    def test_natural_title_is_not_given_a_generic_suffix(self) -> None:
        title = "화담숲 예약, 온라인 예약과 전화 예약의 차이"
        optimized, audit = app.optimize_seo_title("화담숲 예약", title, ["화담숲 예약 방법"])
        self.assertEqual(optimized, title)
        self.assertNotIn("핵심 기준", optimized)
        self.assertFalse(audit["changed"])

    def test_title_gets_primary_keyword_without_mechanical_tail(self) -> None:
        optimized, audit = app.optimize_seo_title("화담숲 예약", "방문 전에 확인할 점", ["화담숲 예약 방법"])
        self.assertTrue(optimized.startswith("화담숲 예약"))
        self.assertNotIn("핵심 기준", optimized)
        self.assertTrue(audit["changed"])

    def test_title_opportunity_score_penalizes_repeated_template(self) -> None:
        recent = ["혈당 관리, 검색 전에 먼저 구분해야 할 기준"]
        generic = app.title_opportunity_report(
            "마그네슘, 검색 전에 먼저 구분해야 할 기준", "마그네슘", [], recent
        )
        specific = app.title_opportunity_report(
            "마그네슘을 아침과 저녁 중 언제 먹어야 할까?", "마그네슘", ["마그네슘 섭취 시간"], recent
        )
        self.assertGreater(specific["score"], generic["score"])
        self.assertIn("notice", specific)

    def test_title_topics_are_scored_and_recommended(self) -> None:
        rows = app.decorate_title_topics("시력검사표", [
            {"title": "시력검사표 핵심 정리", "reason": "일반 정리"},
            {"title": "시력검사표를 A4로 출력할 때 배율이 달라지는 이유", "reason": "출력 오차"},
        ], ["시력검사표 PDF", "시력검사 거리"])
        self.assertTrue(rows[0]["recommended"])
        self.assertGreaterEqual(rows[0]["opportunity"]["score"], rows[1]["opportunity"]["score"])
        self.assertTrue(rows[0]["expectedQuestions"])

    def test_fallback_titles_use_reader_moment_instead_of_seo_boilerplate(self) -> None:
        rows = app.topic_options("마그네슘", "정보형", ["마그네슘 섭취 시간"])
        titles = [row["title"] for row in rows]
        self.assertTrue(any("헷갈리는" in title or "상황별" in title or "잘못" in title for title in titles))
        self.assertFalse(any("실전 가이드" in title or "검색 전에 먼저 구분" in title for title in titles))
        self.assertTrue(all(row.get("style") for row in rows))

    def test_naver_metrics_follow_main_frame_and_measure_actual_body(self) -> None:
        wrapper = '<iframe id="mainFrame" src="/PostView.naver?blogId=tester&amp;logNo=1"></iframe>'
        article = (
            '<div class="se-main-container">'
            '<div class="se-component se-text"><p>공개 본문 문장입니다. 두 번째 문장입니다.</p></div>'
            '<div class="se-component se-image"><img src="a.jpg"></div>'
            '<div class="se-component se-image"><img src="b.jpg"></div>'
            '<div class="se-component se-quote"><p>구분 제목</p></div>'
            '</div><div class="post_footer"></div>'
        )
        with patch.object(app, "fetch_text", side_effect=[wrapper, article]):
            metrics = app.public_naver_post_metrics("https://blog.naver.com/tester/1")
        self.assertTrue(metrics["available"])
        self.assertGreater(metrics["charCountNoWhitespace"], 10)
        self.assertEqual(metrics["imageCount"], 2)
        self.assertEqual(metrics["headingComponents"], 1)

    def test_product_containing_health_word_is_not_forced_into_disease_template(self) -> None:
        self.assertEqual(app.topic_domain("건강팔찌"), "product")
        self.assertEqual(app.topic_domain("건강"), "health")
        self.assertEqual(app.topic_domain("고혈압 관리"), "health")

    def test_research_grounded_topic_beats_generic_first_candidate(self) -> None:
        topics = [
            {"title": "당근효능, 검색 전에 먼저 구분해야 할 기준", "angle": "일반적인 확인 기준"},
            {"title": "당근을 익혀 먹을 때와 생으로 먹을 때 무엇이 달라질까?", "angle": "조리 방식에 따른 섭취 관점"},
        ]
        sources = [{
            "type": "official",
            "title": "당근 조리와 영양 성분의 변화",
            "summary": "당근을 익히는 조리 방식과 생으로 섭취할 때의 차이를 설명합니다.",
            "freshness": "current",
        }]
        selected = app.select_topic_option("당근효능", topics, ["당근 생으로", "당근 익혀서"], sources)
        self.assertEqual(selected["title"], topics[1]["title"])
        self.assertEqual(selected["selectionMode"], "research-grounded-ranking")

    def test_existing_reader_facing_intro_is_not_replaced_by_fixed_seo_copy(self) -> None:
        content = "아침마다 혈압 수치가 달라 당황했다면 측정 조건부터 맞춰볼 필요가 있습니다.\n\n## 측정 전 준비\n본문"
        self.assertEqual(app.ensure_seo_intro(content, "혈압", "혈압 측정 조건"), content)
        audit = app.intro_diversity_audit("이 글에서는 혈압 관리 방법을 한눈에 정리합니다.\n\n## 본문\n내용", [])
        self.assertTrue(audit["needsRewrite"])

    def test_object_prompt_is_idempotent_and_never_gets_human_guard(self) -> None:
        source = "A pair of plain sneakers on a wooden table, top-down flat lay, no people"
        first = app.visual_only_prompt(source)
        second = app.visual_only_prompt(first)
        self.assertEqual(first, second)
        self.assertEqual(second, source)
        self.assertNotIn("full-body wide shot from head to toe", second.lower())
        self.assertNotIn("a people-free object-centered composition", second.lower())

    def test_human_prompt_gets_one_anatomy_guard(self) -> None:
        source = "A lone visitor walking on a quiet forest path, full-body wide shot"
        first = app.visual_only_prompt(source)
        second = app.visual_only_prompt(first)
        self.assertEqual(first, second)
        self.assertEqual(second, source)
        self.assertEqual(second.lower().count("full-body wide shot"), 1)
        self.assertNotIn("a people-free object-centered composition", second.lower())

    def test_seated_people_use_natural_full_scene_not_forced_head_to_toe(self) -> None:
        prompt = app.visual_only_prompt("Two older adults seated at a dining table during a calm meal")
        self.assertEqual(prompt, "Two older adults seated at a dining table during a calm meal")
        self.assertNotIn("full-body wide shot from head to toe", prompt.lower())

    def test_five_image_plan_has_distinct_roles_and_prompts(self) -> None:
        content = """## 식사 구성
채소와 잡곡, 생선을 균형 있게 고릅니다.
## 식재료 준비
채소를 씻고 두부를 한 끼 분량으로 준비합니다.
## 식사 순서
채소와 단백질을 먼저 먹습니다.
## 식후 활동
식후에는 가볍게 걷습니다.
## 주의사항
개인 상태에 맞춰 식사량을 조절합니다.
"""
        prompts = app.build_content_image_prompts("노인 당뇨 식단", [], "노인 당뇨 식단 관리", content, 5)
        self.assertEqual(len(prompts), 5)
        self.assertEqual(len({item.get("role") for item in prompts}), 5)
        for index, item in enumerate(prompts):
            for previous in prompts[:index]:
                self.assertLess(app._image_prompt_similarity(item["prompt"], previous["prompt"]), 0.76)

    def test_ai_image_plan_requires_section_evidence_and_dominant_subject(self) -> None:
        item = {
            "role": "context",
            "section": "식사 구성",
            "section_evidence": "채소와 잡곡을 균형 있게 구성",
            "dominant_subject": "균형 잡힌 채소 식사",
            "dominant_subject_en": "balanced vegetable meal",
            "visual_subjects": ["균형 잡힌 채소 식사", "잡곡", "생선"],
            "scene": "채소와 잡곡, 생선을 한 끼에 균형 있게 담은 장면",
            "prompt": "A balanced vegetable meal with mixed grains and grilled fish in a Korean apartment dining room, warm morning window light from the left, editorial food photography, eye-level medium-wide shot with a 50mm lens, the ceramic meal fills the foreground, fresh vegetables create a clear midground, and a softly separated residential background adds depth of field, restrained green cream and warm wood palette, calm practical mood, diabetes-friendly meal choices shown without packaging or readable text.",
            "alt": "채소와 잡곡, 생선을 균형 있게 구성한 식사",
        }
        raw = __import__("json").dumps({"images": [item]}, ensure_ascii=False)
        accepted = app.parse_ai_image_prompts(raw, ["식사 구성"], ("당뇨 식단", "당뇨 식사", ""), 3, {"식사 구성": "채소와 잡곡을 균형 있게 구성하고 생선을 곁들입니다."})
        self.assertEqual(len(accepted), 1)
        item["section_evidence"] = "본문에 없는 병원 주사 장면"
        rejected = app.parse_ai_image_prompts(__import__("json").dumps({"images": [item]}, ensure_ascii=False), ["식사 구성"], ("당뇨 식단", "당뇨 식사", ""), 3, {"식사 구성": "채소와 잡곡을 균형 있게 구성합니다."})
        self.assertEqual(rejected, [])

    def test_health_fallback_keeps_allergy_topic_visible(self) -> None:
        prompts = app.build_content_image_prompts(
            "\uC9C0\uB974\uD14D",
            ["\uD575\uC2EC \uC694\uC57D", "\uBCF5\uC6A9\uBC95", "\uC8FC\uC758\uC0AC\uD56D"],
            "\uC9C0\uB974\uD14D, \uC54C\uB808\uB974\uAE30 \uC99D\uC0C1\uC744 \uAD00\uB9AC\uD560 \uB54C \uD655\uC778\uD560 \uC810",
            "## \uD575\uC2EC \uC694\uC57D\n\uC54C\uB808\uB974\uAE30 \uBE44\uC5FC\uACFC \uC7AC\uCC44\uAE30 \uC99D\uC0C1\n## \uBCF5\uC6A9\uBC95\n\uBB3C\uACFC \uD568\uAED8 \uBCF5\uC6A9\n## \uC8FC\uC758\uC0AC\uD56D\n\uAC1C\uC778\uBCC4 \uBC18\uC751 \uD655\uC778",
        )
        self.assertEqual(len(prompts), 3)
        for item in prompts:
            self.assertIn("지르텍", item["prompt"])
            self.assertIn(item["section"], item["prompt"])

    def test_content_image_fallback_uses_topic_scenes_and_distinct_roles(self) -> None:
        prompts = app.build_content_image_prompts(
            "당뇨",
            ["식사 관리", "혈당 기록", "생활 습관"],
            "당뇨 관리, 식사와 생활 습관부터 점검하는 법",
            "## 식사 관리\n채소와 통곡물, 단백질을 균형 있게 구성합니다.\n## 혈당 기록\n식사 후 몸의 변화를 기록합니다.\n## 생활 습관\n식후 가볍게 걷는 습관을 만듭니다.",
        )
        self.assertEqual(len(prompts), 3)
        self.assertEqual([item.get("role") for item in prompts], ["context", "action", "detail"])
        self.assertTrue(all("clearly topic-specific editorial scene" not in item["prompt"] for item in prompts))
        self.assertIn("당뇨", prompts[0]["prompt"])
        self.assertIn("채소와 통곡물", prompts[0]["prompt"])
        self.assertNotEqual(prompts[0]["prompt"], prompts[1]["prompt"])
        self.assertNotEqual(prompts[1]["prompt"], prompts[2]["prompt"])

    def test_collected_product_reference_is_not_redrawn_in_body_slots(self) -> None:
        sources = [{
            "collectionProvider": "Naver Mobile VIEW",
            "title": "제로이드MD 인텐시브 리치 크림 사용 후기",
            "productReferenceImageUrl": "https://example.test/zeroid-md-cream.jpg",
        }]
        prompts = app.build_content_image_prompts(
            "제로이드MD 크림 로션",
            ["사용 환경", "바르는 방법", "피부 상태 확인"],
            "제로이드MD 크림과 로션, 어떤 피부에 맞는 선택일까?",
            "## 사용 환경\n건조함이 느껴지는 부위에 사용 전 상태를 확인합니다.\n"
            "## 바르는 방법\n적정량을 덜어 피부에 부드럽게 펴 바릅니다.\n"
            "## 피부 상태 확인\n사용 뒤 피부 상태 변화를 관찰합니다.",
            sources=sources,
        )

        self.assertEqual(prompts[0]["referenceImageUrls"], [])
        self.assertEqual(prompts[1]["referenceImageUrls"], [])
        self.assertEqual(prompts[0]["referenceMode"], "context_without_recreated_product")
        self.assertEqual(prompts[0]["productName"], "")
        self.assertEqual(prompts[2]["referenceImageUrls"], [])
        self.assertTrue(all(item["productIdentityMode"] == "context_without_recreated_product" for item in prompts))
        self.assertTrue(all("정확한 제품 원본이 확보되지 않은 장면" in item["prompt"] for item in prompts))

    def test_body_image_without_product_reference_forbids_placeholder_packages(self) -> None:
        prompts = app.build_content_image_prompts(
            "건조 피부 관리",
            ["상태 확인", "생활 관리", "주의사항"],
            "건조 피부 관리에서 확인할 점",
            "## 상태 확인\n피부 상태를 살펴봅니다.\n## 생활 관리\n자극을 줄입니다.\n## 주의사항\n불편하면 상담합니다.",
        )
        self.assertIn("정확한 제품 원본이 확보되지 않은 장면", prompts[0]["prompt"])
        self.assertEqual(prompts[0]["productIdentityMode"], "context_without_recreated_product")

    def test_verified_official_product_source_is_used_as_direct_identity_cut(self) -> None:
        sources = [{
            "collectionProvider": "Brand official",
            "official": True,
            "itemName": "가상 보습크림",
            "officialProductImageUrl": "https://example.test/official-cream.png",
        }]
        prompts = app.build_content_image_prompts(
            "가상 보습크림",
            ["제품 확인", "사용 전 준비", "주의사항"],
            "가상 보습크림 사용 전 확인할 점",
            "## 제품 확인\n제품 정보를 먼저 확인합니다.\n## 사용 전 준비\n손을 씻고 준비합니다.\n## 주의사항\n이상 반응이 있으면 상담합니다.",
            sources=sources,
        )

        self.assertTrue(prompts[0]["sourceAssetRequired"])
        self.assertEqual(prompts[0]["sourceAssetMode"], "direct_verified_product_asset")
        self.assertEqual(prompts[0]["referenceImageUrls"], ["https://example.test/official-cream.png"])
        self.assertEqual(prompts[0]["productIdentityMode"], "direct_source_asset")
        self.assertTrue(all(not item["referenceImageUrls"] for item in prompts[1:]))
        self.assertTrue(all(item["productIdentityMode"] == "context_without_recreated_product" for item in prompts[1:]))

    def test_naver_tag_autofill_path_is_present_without_global_input_control(self) -> None:
        source = (Path(app.ROOT) / "desktop_shell.py").read_text(encoding="utf-8")
        self.assertIn("arm_naver_tag_autofill", source)
        self.assertIn("__blogflowNaverTagObserver", source)
        self.assertNotIn("pyautogui", source.lower())

    def test_structure_repair_removes_only_truly_empty_headings(self) -> None:
        source = """## 준비 방법

### 첫 단계
본문입니다.

### 비어 있는 중간 제목
### 다음 단계
다음 본문입니다.

## 함께 보면 좋은 글

## 자주 묻는 질문(FAQ)
### Q1. 첫 질문인가요?
답변입니다.
### Q2. 둘째 질문인가요?
답변입니다.
### Q3. 셋째 질문인가요?
답변입니다.

## 태그
#테스트 #구조 #블로그
"""
        repaired = app.repair_draft_structure_locally(source, "테스트")
        self.assertIn("## 준비 방법", repaired)
        self.assertIn("### 첫 단계", repaired)
        self.assertIn("### 다음 단계", repaired)
        self.assertNotIn("비어 있는 중간 제목", repaired)
        self.assertNotIn("## 함께 보면 좋은 글", repaired)
        self.assertFalse(app.draft_content_quality_issues(repaired))

    def test_reservation_ui_counts_articles_separately_from_platform_tasks(self) -> None:
        root = Path(app.ROOT)
        html = (root / "static" / "index.html").read_text(encoding="utf-8")
        script = (root / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn("생성할 글 수", html)
        self.assertIn("글 하나당 플랫폼별 원고와 발행 작업", html)
        self.assertIn("글 ${articleJobs.length} · 플랫폼 작업 ${platformTaskCount}", script)
        self.assertIn("platformStatusMarkup", script)

    def test_publish_success_closes_editor_transfer_ledger(self) -> None:
        desktop = (Path(app.ROOT) / "desktop_shell.py").read_text(encoding="utf-8")
        server = (Path(app.ROOT) / "app.py").read_text(encoding="utf-8")
        self.assertIn('self.report_job_progress(\n                "editor_complete"', desktop)
        self.assertIn('completed = stage == "editor_complete"', server)
        self.assertIn("def reconcile_published_editor_jobs", server)

    def test_desktop_uses_webview2_with_an_isolated_editor_host(self) -> None:
        root = Path(app.ROOT)
        launcher = (root / "start-desktop.ps1").read_text(encoding="utf-8")
        workspace = (root / "desktop_webview.py").read_text(encoding="utf-8")
        editor = (root / "desktop_shell.py").read_text(encoding="utf-8")
        frontend = (root / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn("desktop_webview.py", launcher)
        self.assertIn('gui="edgechromium"', workspace)
        self.assertIn('"--editor-host"', workspace)
        self.assertIn("editor_host_mode", editor)
        self.assertIn("open_platform_editor", frontend)
        self.assertNotIn("pyautogui", workspace.lower())

    def test_review_workspace_exposes_contract_evidence_and_actual_image_audit(self) -> None:
        root = Path(app.ROOT)
        frontend = (root / "static" / "app.js").read_text(encoding="utf-8")
        styles = (root / "static" / "local.css").read_text(encoding="utf-8")
        for marker in (
            "evidenceReviewMarkup",
            "usedAsEvidence",
            "validUntil",
            "jurisdiction",
            "supportScope",
            "actualAuditStatus",
            "fitScore",
            "conceptId",
            "platformIndependenceAudit",
            "exclusiveValueUnits",
        ):
            self.assertIn(marker, frontend)
        self.assertIn(".evidence-metrics", styles)
        self.assertIn(".evidence-detail", styles)
        self.assertIn("font-variant-numeric: tabular-nums", styles)

    def test_keyword_catalog_has_no_postdot_runtime_dependency(self) -> None:
        source = (Path(app.ROOT) / "keyword_intelligence.py").read_text(encoding="utf-8")
        self.assertNotIn("AppData\\Local\\Programs\\PostDot", source)
        self.assertTrue((Path(app.DATA) / "keyword_gui_data.csv").is_file())

    def test_api_free_keyword_signal_is_stored_without_fake_search_volume(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            data = Path(folder)
            path = data / "keyword_gui_data.csv"
            result = refresh_signal_catalog(
                path,
                ["건강"],
                lambda keyword: [f"{keyword} 관리", f"{keyword} 습관"],
                lambda _keyword: 120,
                candidate_limit=3,
            )
            row = KeywordCatalog(data).lookup("건강")["metrics"]
        self.assertEqual(result["mode"], "signal")
        self.assertGreater(result["observedCount"], 0)
        self.assertEqual(row["measurement_mode"], "signal")
        self.assertEqual(row["total_search"], 0)
        self.assertGreater(row["demand_signal"], 0)
        self.assertGreater(row["opportunity_score"], 0)

    def test_keyword_lookup_never_substitutes_a_partial_match(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            data = Path(folder)
            refresh_signal_catalog(
                data / "keyword_gui_data.csv",
                ["여름"],
                lambda _keyword: ["여름 건강"],
                lambda _keyword: 120,
                candidate_limit=2,
            )
            result = KeywordCatalog(data).lookup("여름철 건강관리")
        self.assertFalse(result["found"])
        self.assertFalse(result["exact"])
        self.assertNotIn("metrics", result)
        self.assertTrue(any(item["keyword"] == "여름" for item in result["candidates"]))

    def test_keyword_authority_profile_filters_unrelated_trends(self) -> None:
        settings = {"mappings": {"categories": [{"id": "health", "name": "건강", "keywords": ["건강", "수면", "혈압"]}]}}
        posts = [{"category": "건강", "keyword": "여름철 건강관리", "title": "더위에 건강을 지키는 법"}]
        with patch.object(app, "config_data", return_value=settings), patch.object(app, "read_json", return_value=posts):
            profile = app.content_authority_profile()
            self.assertEqual(app.keyword_authority_matches("여름철 건강관리", profile), ["건강"])
            self.assertEqual(app.keyword_authority_matches("자동차 보험료", profile), [])

    def test_keyword_overlap_reuses_a_preloaded_content_snapshot(self) -> None:
        content = [{"keyword": "여름철 건강관리", "title": "여름 건강 안내", "status": "saved"}]
        with patch.object(app, "read_json", side_effect=AssertionError("content snapshot should be reused")):
            overlap = app.keyword_content_overlap("여름철 건강관리", content)
        self.assertEqual(overlap["level"], "high")
        self.assertEqual(overlap["count"], 1)

    def test_keyword_search_ui_writes_the_requested_keyword_not_a_catalog_candidate(self) -> None:
        source = (Path(app.ROOT) / "static" / "app.js").read_text(encoding="utf-8")
        section = source[source.index("async function searchSingleKeyword"):source.index("async function refreshBlogCheck")]
        self.assertIn("data.requestedKeyword || keyword", section)
        self.assertIn("정확히 일치하는 측정값이 없습니다", section)

    def test_seo_audit_records_internal_links_and_numeric_conflicts_as_advisories(self) -> None:
        document = {"blocks": [
            {"type": "heading", "text": "복용법 확인"},
            {"type": "paragraph", "text": "성인은 1일 3회 20mL를 복용합니다. [관련 건강 글](https://blog.example/health)"},
            {"type": "paragraph", "text": "성인은 1일 4회 20mL를 복용합니다."},
        ]}
        seo = seo_quality_metadata(
            keyword="시럽 복용법",
            title="시럽 복용법 확인",
            document=document,
            ledger={"claims": [], "sources": []},
            primary_intent="시럽 복용법",
        )
        advisories = seo_quality_advisories(seo)
        self.assertEqual(seo["internalLinkCount"], 1)
        self.assertTrue(seo["numericConsistencyIssues"])
        self.assertIn("seo_numeric_consistency_review", [item["code"] for item in advisories])

    def test_blocked_draft_cannot_auto_publish(self) -> None:
        checks = {"checks": [{"label": "근거 자료", "status": "차단", "detail": "공식 근거가 없습니다."}]}
        with patch.object(app, "read_json", return_value=[]), patch.object(app, "write_json"), patch.object(
            app, "config_data", return_value={"schedule": {"enabled": True, "autoPublish": True}, "publishing": {"autoPublish": True}}
        ), patch.object(app.JOB_STORE, "create_job", return_value={}), patch.object(app.JOB_STORE, "update_job", return_value={}):
            item = app.enqueue_draft({"id": "blocked", "title": "검토 글", "keyword": "건강", "checks": checks}, platform="naver")
        self.assertEqual(item["status"], "source_review_required")
        self.assertFalse(item["autoPublish"])
        self.assertTrue(item["manualApprovalRequired"])
        self.assertIn("공식 근거", item["blockReason"])

    def test_health_reservation_expands_to_distinct_child_topics(self) -> None:
        with patch.object(app, "keyword_suggestions", return_value=(["건강 관리"], ["테스트"])), patch.object(
            app, "request_ai_keyword_curation", return_value=([], "local-ranking")
        ):
            selected, origins = app.discover_direct_batch_keywords(["건강"], 5)
        self.assertEqual(len(selected), 5)
        normalized = {re.sub(r"\s+", "", item).lower() for item in selected}
        self.assertEqual(len(normalized), 5)
        self.assertNotIn("건강", normalized)
        self.assertTrue(all(origins[item] == "건강" for item in selected))

    def test_draft_quality_flags_missing_sections_and_editor_placeholders(self) -> None:
        content = """## 핵심 요약
첫째, 평소 변화를 기록합니다.
셋째, 전문가와 상담합니다.
출처 입력
## FAQ
### Q1. 질문입니다.
답변입니다.
### Q3. 빠진 질문입니다.
"""
        normalized = app.normalize_draft_markdown(content)
        issues = app.draft_content_quality_issues(normalized)
        self.assertNotIn("출처 입력", normalized)
        self.assertIn("FAQ 번호 순서 누락", issues)
        self.assertIn("요약 항목 순서 누락", issues)

    def test_draft_quality_does_not_merge_ordinals_across_sections(self) -> None:
        content = """## 첫 번째 판단
첫째, 이 조건부터 확인합니다.
본문 설명입니다.

## 다른 판단
셋째, 이 표현은 별도 문단의 일반적인 순서 표현입니다.
본문 설명입니다.
"""
        issues = app.draft_content_quality_issues(content)
        self.assertNotIn("요약 항목 순서 누락", issues)

    def test_structure_repair_only_rewrites_gapped_ordinal_list(self) -> None:
        content = """## 핵심 요약
첫째, 첫 조건입니다.
셋째, 세 번째 조건입니다.

## 본문
첫째, 정상적인 별도 설명입니다.
"""
        repaired = app.repair_draft_structure_locally(content, "테스트")
        self.assertIn("먼저, 첫 조건입니다.", repaired)
        self.assertIn("또한, 세 번째 조건입니다.", repaired)
        self.assertIn("첫째, 정상적인 별도 설명입니다.", repaired)

    def test_draft_quality_blocks_public_production_instructions(self) -> None:
        content = (
            "## 본문\n\n"
            "같은 취재 자료를 사용하되 네이버 글과는 전혀 다른 구조로 작성합니다.\n\n"
            "[이미지: 제품 비교 장면]"
        )
        self.assertIn("제작 메모·플랫폼 지시문 노출", app.draft_content_quality_issues(content))

    def test_faq_quality_parser_accepts_markdown_questions_up_to_q10(self) -> None:
        questions = "\n\n".join(
            f"### Q{number}. 질문 {number}입니다.\n답변 {number}입니다."
            for number in range(1, 11)
        )
        issues = app.draft_content_quality_issues(f"## 자주 묻는 질문(FAQ)\n{questions}")
        self.assertNotIn("FAQ 질문 누락", issues)
        self.assertNotIn("FAQ 번호 순서 누락", issues)
        self.assertNotIn("FAQ Q10 답변 누락", issues)

    def test_ymyl_without_current_official_evidence_is_hard_blocked(self) -> None:
        draft = {
            "id": "ymyl-no-official",
            "keyword": "고혈압",
            "title": "고혈압을 확인하기 전에 알아둘 점",
            "content": "## 확인할 항목\n생활 기록을 정리하고 이상이 있으면 의료진과 상담합니다.\n\n## 다음 행동\n측정 조건과 개인 상태를 함께 확인합니다.\n\n## 주의사항\n약은 임의로 바꾸지 않습니다.",
            "articlePlan": {"uniqueContribution": "조건별 확인표"},
            "sources": [{
                "title": "관련 설명 글",
                "url": "https://example.com/health",
                "summary": "고혈압을 확인할 때 살펴볼 생활 기록과 상담 필요성을 설명하는 참고 글입니다.",
                "freshness": "current",
                "type": "news",
            }],
            "ai": {"provider": "deepseek-v4-flash"},
            "lengthProfile": {"minimum": 1, "targetMin": 1},
        }
        with patch.object(app, "read_json", return_value=[]), patch.object(app, "config_data", return_value={
            "editorial": {"requireHumanReviewForYMYL": True},
            "guards": {"flagNumericClaims": True},
        }):
            checks = app.run_checks(draft)
        official = next(item for item in checks["checks"] if item["key"] == "ymyl_official_evidence")
        self.assertEqual(official["status"], "차단")
        self.assertEqual(checks["qualityGate"]["status"], "hard_block")

    def test_enqueue_draft_is_idempotent_for_same_revision(self) -> None:
        draft = {
            "id": "same-revision",
            "title": "같은 원고",
            "keyword": "건강",
            "content": "본문입니다.",
            "checks": {"checks": [], "qualityGate": {"status": "pass", "autoPublishEligible": True, "reasons": []}},
        }
        written: list[list[dict]] = []
        with patch.object(app, "read_json", side_effect=[[], []]), patch.object(app, "write_json", side_effect=lambda _path, value: written.append(value)), patch.object(
            app, "config_data", return_value={"schedule": {"enabled": False}, "publishing": {"autoPublish": False}}
        ), patch.object(app.JOB_STORE, "create_job", return_value={}), patch.object(app.JOB_STORE, "update_job", return_value={}):
            first = app.enqueue_draft(draft, platform="naver")
            # Feed the first durable queue state to the second call.
            app.read_json = lambda _path, _fallback=None: written[-1]
            second = app.enqueue_draft(draft, platform="naver")
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(len(written), 1)

    def test_draft_quality_flags_short_numbered_list(self) -> None:
        content = """## 초기 신호 5가지
- 첫 번째 신호
- 두 번째 신호
- 세 번째 신호
- 네 번째 신호
"""
        self.assertTrue(any("항목 누락: 4/5" in issue for issue in app.draft_content_quality_issues(content)))

    def test_draft_quality_flags_short_korean_numbered_list(self) -> None:
        content = """## 공식 자료를 판단하는 네 가지 기준
- 작성 기관
- 자료 기준일
- 적용 대상
"""
        self.assertTrue(any("항목 누락: 3/4" in issue for issue in app.draft_content_quality_issues(content)))

    def test_local_structure_repair_does_not_invent_generic_faq(self) -> None:
        content = """## 핵심 내용
일상에서 확인할 기준을 정리합니다.

## 자주 묻는 질문(FAQ)
### Q1. 무엇을 먼저 확인하나요?
현재 상태를 먼저 확인합니다.

## 태그
#건강 #생활 #정보
        """
        repaired = app.repair_draft_structure_locally(content, "건강")
        self.assertIn("### Q1.", repaired)
        self.assertNotIn("### Q2.", repaired)
        self.assertNotIn("### Q3.", repaired)
        self.assertEqual(app.draft_content_quality_issues(repaired), [])

    def test_article_plan_rotates_structure_and_faq_count(self) -> None:
        plans = [app.build_article_plan(f"건강 정보 {index}", "정보형", title=f"확인 {index}") for index in range(20)]
        self.assertGreaterEqual(len({plan["format"] for plan in plans}), 2)
        self.assertGreaterEqual(len({tuple(plan["outline"]) for plan in plans}), 2)
        self.assertEqual({plan["faqCount"] for plan in plans}, {3, 4})

    def test_generic_outline_is_detected_and_topic_fallback_is_specific(self) -> None:
        generic = ["많이 헷갈리는 설명", "확인 가능한 사실", "자료만으로 단정하기 어려운 부분", "정보를 다시 확인하는 방법"]
        self.assertTrue(app.outline_is_generic(generic))
        outline = app.fallback_topic_outline(
            "공복혈당 식후혈당",
            "공복혈당과 식후혈당의 차이와 생활 관리",
            "정보형",
            ["공복혈당과 식후혈당은 언제 측정하나요?"],
        )
        self.assertGreaterEqual(len(outline), 4)
        self.assertFalse(app.outline_is_generic(outline))
        self.assertTrue(any("공복혈당" in heading or "식후혈당" in heading for heading in outline))

    def test_decorated_topic_gets_title_specific_outline(self) -> None:
        topics = app.decorate_title_topics(
            "공복혈당 식후혈당",
            [{"title": "공복혈당과 식후혈당의 차이", "expectedQuestions": ["언제 측정하나요?"]}],
            [],
        )
        self.assertGreaterEqual(len(topics[0]["outline"]), 4)
        self.assertFalse(app.outline_is_generic(topics[0]["outline"]))

    def test_reason_sentence_does_not_become_outline_heading(self) -> None:
        topics = app.decorate_title_topics(
            "혈당스파이크",
            [{
                "title": "혈당스파이크 환자가 진료 전 기록해두면 좋은 질문과 수치",
                "reason": "진료 준비와 기록 방법처럼 실제 행동으로 이어지는 정보를 다루는 주제",
                "angle": "진료 준비와 기록 방법처럼 실제 행동으로 이어지는 정보를 다루는 주제",
                "expectedQuestions": [],
                "outline": [
                    "혈당스파이크에서 가장 먼저 확인할 조건은 무엇인가요?",
                    "진료 준비와 기록 방법처럼 실제 행동으로 이어지는 정보를 다루는 주제은 상황에 따라 어떻게 달라지나요?",
                    "혈당스파이크에서 먼저 구분해야 할 개념과 차이",
                ],
            }],
            [],
        )
        topic = topics[0]
        self.assertTrue(all("정보를 다루는 주제" not in item for item in topic["outline"]))
        self.assertTrue(all("주제은" not in item for item in topic["outline"]))
        self.assertTrue(all(len(item) <= 78 for item in topic["outline"]))
        self.assertGreaterEqual(len(topic["outline"]), 4)
        self.assertTrue(all("정보를 다루는 주제" not in item for item in topic["expectedQuestions"]))

    def test_template_pattern_blocks_reused_structure_and_copy(self) -> None:
        content = """이 글에서는 건강 정보를 확인하는 방법을 알아봅니다.

## 핵심 요약
현재 상황과 목표를 먼저 적습니다.

## 단계별 방법
공식 문서나 원문 자료에서 조건을 확인합니다.

## 주의사항
나에게 맞는 선택인지 비용·시간·주의사항을 비교합니다.
"""
        report = app.content_pattern_report(content, [{"title": "기존 글", "content": content}])
        self.assertEqual(report["status"], "차단")
        self.assertGreaterEqual(report["headingSimilarity"], 99)
        self.assertGreaterEqual(len(report["repeatedSentences"]), 3)

    def test_template_pattern_ignores_intentionally_shared_canonical_claim_sentence(self) -> None:
        canonical = "공식 허가자료에 기재된 사용 범위를 먼저 확인합니다."
        current = f"독자 상황을 먼저 나눠 봅니다.\n\n## 적용 순서\n{canonical}"
        other = f"확인할 조건부터 정리합니다.\n\n## 공식 범위\n{canonical}"
        report = app.content_pattern_report(
            current,
            [{"title": "네이버 원고", "content": other}],
            allowed_shared_sentences=[canonical],
        )

        self.assertEqual(report["repeatedSentences"], [])
        self.assertNotEqual(report["status"], "차단")

    def test_numeric_review_notice_alone_does_not_block_auto_publish(self) -> None:
        draft = {
            "id": "review-only",
            "title": "일반 정보 글",
            "keyword": "건강",
            "checks": {"checks": [{"key": "claims", "label": "검증 필요 주장", "status": "확인 필요", "detail": "수치 표현 1건"}]},
        }
        with patch.object(app, "read_json", return_value=[]), patch.object(app, "write_json"), patch.object(
            app, "config_data", return_value={"schedule": {"enabled": True, "autoPublish": True}, "publishing": {"autoPublish": True}}
        ), patch.object(app.JOB_STORE, "create_job", return_value={}), patch.object(app.JOB_STORE, "update_job", return_value={}):
            item = app.enqueue_draft(draft, "2026-07-18T09:00+09:00", "naver")
        self.assertEqual(item["status"], "source_review_required")
        self.assertFalse(item["autoPublish"])

    def test_parent_heading_with_child_sections_is_not_empty(self) -> None:
        content = """## 단계별 방법
### 1단계: 식재료 고르기
채소와 단백질 식품을 고릅니다.
### 2단계: 식사 순서 정하기
채소부터 천천히 먹습니다.
## 주의사항
개인 상태는 전문가와 확인합니다.
"""
        issues = app.draft_content_quality_issues(content)
        self.assertNotIn("빈 소제목: 단계별 방법", issues)

    def test_senior_diabetes_meal_overrides_generic_senior_images(self) -> None:
        content = """## 혈당을 고려한 식사 구성
채소와 통곡물, 생선과 두부를 균형 있게 담습니다.
## 식재료 선택
잎채소와 버섯, 달걀을 한 끼 분량으로 준비합니다.
## 식사 순서
채소를 먼저 먹고 단백질과 밥을 차례로 먹습니다.
## 간식 선택
당이 적은 과일을 소량 고릅니다.
## 조리 방법
부드럽게 익히고 소금은 줄입니다.
"""
        prompts = app.build_content_image_prompts("노인 식단", [], "노인 당뇨 식단에서 고를 식품", content, 5)
        self.assertEqual(len(prompts), 5)
        corpus = " ".join(str(item.get("prompt") or "") for item in prompts).lower()
        self.assertNotIn("senior community room", corpus)
        self.assertNotIn("exercise mats", corpus)
        self.assertIn("노인 식단", corpus)
        self.assertIn("채소와 통곡물", corpus)

    def test_ui_sends_selectable_image_count_and_requires_manifest_anchors(self) -> None:
        root = Path(app.ROOT)
        html = (root / "static" / "index.html").read_text(encoding="utf-8")
        script = (root / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn('id="gen-image-count"', html)
        self.assertIn('id="bulk-image-count"', html)
        self.assertIn("imageCount:", script)
        self.assertNotIn("semanticImageAnchors", script)
        self.assertIn("이미지 manifest sectionId가 현재 문서에 없습니다", script)

    def test_empty_job_history_is_rendered_before_signature_short_circuit(self) -> None:
        script = (Path(app.ROOT) / "static" / "app.js").read_text(encoding="utf-8")
        empty_render = script.index("if (!jobs.length)")
        signature_short_circuit = script.index("if (signature === state.queueSignature)", empty_render)
        self.assertLess(empty_render, signature_short_circuit)

    def test_reservation_ui_shows_schedule_countdown_and_block_reason(self) -> None:
        script = (Path(app.ROOT) / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn("scheduleStatusMarkup", script)
        self.assertIn("updateScheduleCountdowns", script)
        self.assertIn("자동발행 중지", script)
        self.assertIn("setInterval(updateScheduleCountdowns, 1000)", script)

    def test_scheduled_publish_job_is_restored_after_restart(self) -> None:
        item = {
            "id": "scheduled-review-id",
            "status": "scheduled",
            "scheduleAt": "2026-07-18T09:00+09:00",
            "autoPublish": True,
            "manualApprovalRequired": False,
        }
        interrupted = {"id": item["id"], "kind": "publish_review", "status": "interrupted"}
        with patch.object(app, "read_json", return_value=[item]), patch.object(
            app.JOB_STORE, "get_job", return_value=interrupted
        ), patch.object(app.JOB_STORE, "update_job", return_value={}) as update, patch.object(
            app, "write_json"
        ) as write:
            restored = app.reconcile_persisted_publish_jobs()
        self.assertEqual(restored, 1)
        self.assertEqual(update.call_args.kwargs["status"], "queued")
        self.assertEqual(update.call_args.kwargs["stageLabel"], "예약 발행 대기")
        self.assertFalse(update.call_args.kwargs["recoverable"])
        write.assert_not_called()

    def test_next_schedule_ignores_blocked_review_items(self) -> None:
        blocked = {
            "status": "source_review_required",
            "autoPublish": False,
            "scheduleAt": "2099-01-01T09:00+09:00",
        }
        with patch.object(app, "config_data", return_value={"schedule": {"enabled": True, "autoPublish": True, "minIntervalMinutes": 60, "maxIntervalMinutes": 60}}), patch.object(
            app, "read_json", return_value=[blocked]
        ), patch.object(app.random, "randint", return_value=60):
            value = app.next_schedule_slot()
        due = app.parsed_source_datetime(value)
        self.assertIsNotNone(due)
        self.assertLess((due - app.datetime.now().astimezone()).total_seconds(), 3700)

    def test_scheduler_never_claims_two_platform_editors_at_once(self) -> None:
        queue = [
            {"id": "active", "draftId": "a", "status": "editor_opening", "autoPublish": True, "scheduleAt": "2000-01-01T09:00+09:00"},
            {"id": "next", "draftId": "a", "status": "scheduled", "autoPublish": True, "scheduleAt": "2000-01-01T09:00+09:00"},
        ]
        settings = {"schedule": {"enabled": True, "autoPublish": True}, "publishing": {"autoPublish": True}}
        with patch.object(app, "config_data", return_value=settings), patch.object(app, "read_json", return_value=queue), patch.object(app, "write_json") as write:
            claimed = app.claim_next_scheduled_item()
        self.assertIsNone(claimed)
        write.assert_not_called()

    def test_restart_returns_orphaned_editor_lease_to_schedule(self) -> None:
        item = {
            "id": "orphaned-editor",
            "status": "editor_opening",
            "claimedAt": "2026-07-17T22:55:00+09:00",
            "scheduleAt": "2026-07-17T22:50:00+09:00",
            "autoPublish": True,
        }
        job = {"id": item["id"], "kind": "publish_review", "status": "waiting_editor"}
        with patch.object(app, "read_json", return_value=[item]), patch.object(
            app.JOB_STORE, "get_job", return_value=job
        ), patch.object(app.JOB_STORE, "update_job", return_value={}) as update, patch.object(
            app, "write_json"
        ) as write:
            restored = app.reconcile_persisted_publish_jobs()
        self.assertEqual(restored, 1)
        self.assertEqual(item["status"], "scheduled")
        self.assertNotIn("claimedAt", item)
        self.assertEqual(update.call_args.kwargs["status"], "queued")
        write.assert_called_once()

    def test_failed_desktop_dispatch_releases_editor_lease(self) -> None:
        item = {"id": "lease", "status": "editor_opening", "claimedAt": "now", "autoPublish": True}
        with patch.object(app, "read_json", return_value=[item]), patch.object(
            app, "write_json"
        ) as write, patch.object(app.JOB_STORE, "get_job", return_value={"id": "lease"}), patch.object(
            app.JOB_STORE, "update_job", return_value={}
        ) as update:
            released = app.release_scheduled_claim("lease", "not ready")
        self.assertEqual(released["status"], "scheduled")
        self.assertNotIn("claimedAt", item)
        write.assert_called_once()
        self.assertEqual(update.call_args.kwargs["stageLabel"], "에디터 연결 재시도 대기")

    def test_editor_host_restart_releases_all_orphaned_claims(self) -> None:
        queue = [
            {"id": "one", "status": "editor_opening", "claimedAt": "old"},
            {"id": "two", "status": "scheduled"},
        ]
        with patch.object(app, "read_json", return_value=queue), patch.object(
            app, "write_json"
        ) as write, patch.object(app.JOB_STORE, "get_job", return_value={"id": "one"}), patch.object(
            app.JOB_STORE, "update_job", return_value={}
        ) as update:
            released = app.release_orphaned_scheduled_claims("restart")
        self.assertEqual(len(released), 1)
        self.assertEqual(queue[0]["status"], "scheduled")
        self.assertNotIn("claimedAt", queue[0])
        write.assert_called_once()
        self.assertEqual(update.call_args.kwargs["stageLabel"], "에디터 재시작 · 자동 재시도 대기")

    def test_platform_tags_are_deduplicated_by_visible_meaning(self) -> None:
        from desktop_shell import BlogFlowDesktop

        tags = BlogFlowDesktop.normalized_transfer_tags(
            {"tags": ["#노인 건강", "노인건강", " 건강검진 ", "건강-검진", "", "#혈압"]}
        )
        self.assertEqual(tags, ["노인 건강", "건강검진", "혈압"])

    def test_successful_auto_publish_closes_isolated_platform_view(self) -> None:
        source = (app.ROOT / "desktop_shell.py").read_text(encoding="utf-8")
        self.assertIn('verification=proof', source)
        self.assertIn("def close_published_platform_view", source)
        self.assertIn("self.hide()", source)

    def test_naver_final_publish_click_is_retried_when_layer_remains(self) -> None:
        source = (app.ROOT / "desktop_shell.py").read_text(encoding="utf-8")
        self.assertIn('result.get("finalConfirmVisible")', source)
        self.assertIn("네이버 최종 발행 버튼 재시도", source)
        self.assertIn("self.auto_publish_confirm_retries = 0", source)

    def test_tistory_blog_check_accepts_only_tistory_hosts(self) -> None:
        self.assertEqual(app.normalize_tistory_blog_url("trendhouse"), "https://trendhouse.tistory.com")
        self.assertEqual(app.normalize_tistory_blog_url("https://trendhouse.tistory.com/entry/test"), "https://trendhouse.tistory.com")
        self.assertIsNone(app.normalize_tistory_blog_url("https://example.com"))

    def test_tistory_blog_check_uses_google_site_search_signal(self) -> None:
        class FakeResponse:
            def __init__(self, body: str) -> None:
                self.body = body.encode("utf-8")

            def __enter__(self):
                return self

            def __exit__(self, *_args) -> None:
                return None

            def read(self) -> bytes:
                return self.body

        def fake_urlopen(request, timeout=12):
            url = request.full_url
            if url.endswith("/rss"):
                return FakeResponse(
                    "<rss><channel><item><title>테스트 글</title>"
                    "<link>https://trendhouse.tistory.com/entry/test</link>"
                    "<pubDate>2026-07-19</pubDate></item></channel></rss>"
                )
            if url.endswith("/sitemap.xml"):
                return FakeResponse(
                    "<urlset xmlns='http://www.sitemaps.org/schemas/sitemap/0.9'>"
                    "<url><loc>https://trendhouse.tistory.com/entry/test</loc></url></urlset>"
                )
            if "google.com/search" in url:
                return FakeResponse(
                    '<html><a href="https://trendhouse.tistory.com/entry/test">테스트 글</a></html>'
                )
            return FakeResponse("<html></html>")

        with patch.object(app, "urlopen", side_effect=fake_urlopen):
            result = app.check_tistory_blog_index("trendhouse")

        self.assertEqual(result["indexLabel"], "구글 검색 확인")
        self.assertEqual(result["searchProvider"], "Google Search")
        self.assertEqual(result["indexedCount"], 1)
        self.assertTrue(result["recent"][0]["indexed"])
        self.assertNotIn("네이버", result["note"])

    def test_tistory_blog_check_does_not_turn_google_access_limit_into_zero(self) -> None:
        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *_args) -> None:
                return None

            def read(self) -> bytes:
                return b"<html><div>emsg=SG_REL</div></html>"

        def fake_urlopen(request, timeout=12):
            url = request.full_url
            if url.endswith("/rss"):
                return FakeResponse()
            if url.endswith("/sitemap.xml"):
                return FakeResponse(b"<urlset xmlns='http://www.sitemaps.org/schemas/sitemap/0.9'/>")
            return FakeResponse()

        with patch.object(app, "urlopen", side_effect=fake_urlopen):
            result = app.check_tistory_blog_index("trendhouse")

        self.assertFalse(result["searchAvailable"])
        self.assertIsNone(result["indexedCount"])
        self.assertIn("Google", result["searchError"])

    def test_editor_host_is_kept_alive_for_later_reservations(self) -> None:
        shell_source = (app.ROOT / "desktop_shell.py").read_text(encoding="utf-8")
        runtime_source = (app.ROOT / "desktop_webview.py").read_text(encoding="utf-8")
        self.assertIn("app.setQuitOnLastWindowClosed(False)", shell_source)
        self.assertIn("def watch_editor_host", runtime_source)
        self.assertIn("self.ensure_editor_host()\n        self.start_editor_watchdog()", runtime_source)
        runtime_start = runtime_source.split("def start(self)", 1)[1].split("def start_editor_watchdog", 1)[0]
        self.assertNotIn("self.ensure_editor_host()", runtime_start)
        self.assertNotIn("self.start_editor_watchdog()", runtime_start)

    def test_frozen_editor_host_restarts_server_in_server_mode(self) -> None:
        shell_source = (app.ROOT / "desktop_shell.py").read_text(encoding="utf-8")
        self.assertIn('[sys.executable, "--server"] if getattr(sys, "frozen", False)', shell_source)

    def test_representative_image_is_first_body_image_and_platform_cover(self) -> None:
        frontend = (app.ROOT / "static" / "app.js").read_text(encoding="utf-8")
        desktop = (app.ROOT / "desktop_shell.py").read_text(encoding="utf-8")
        self.assertIn("data-blogflow-tistory-anchor=\"top\"", frontend)
        self.assertIn("targetText:'__BLOGFLOW_TOP__'", frontend)
        self.assertIn("본문 첫 이미지 + 플랫폼 대표 이미지로 사용", frontend)
        self.assertIn("const manifestSlots = Array.isArray(draft.imageManifest?.slots)", frontend)
        self.assertIn("return manifestAssets.map", frontend)
        self.assertNotIn("...(draft.generatedImages || []), ...(draft.imageAssetsV2 || [])", frontend)
        self.assertIn("topPlacement = expected === '__BLOGFLOW_TOP__'", desktop)
        self.assertIn('"isRepresentative": anchor.get("isRepresentative") is True', desktop)
        self.assertIn("const canvas = document.querySelector('.se-components-wrap, .se-canvas');", desktop)
        self.assertIn("def ensure_naver_representative", desktop)
        helper = (app.ROOT / "scripts" / "cdp_place_naver_caret.mjs").read_text(encoding="utf-8")
        self.assertIn("const topPlacement = expected === '__BLOGFLOW_TOP__'", helper)
        self.assertIn("? {x: rect.left + 2, y: rect.top + rect.height / 2, key: 'Home'}", helper)
        formatter = (app.ROOT / "scripts" / "style_naver_document.mjs").read_text(encoding="utf-8")
        self.assertIn("se-text-paragraph-align-left", formatter)
        self.assertIn('data-value="left"', formatter)
        self.assertNotIn("se-text-paragraph-align-center", formatter)
        self.assertIn('data-value="sectionTitle"', formatter)
        self.assertIn("sentenceSplitResults", formatter)
        self.assertIn("imageResizeResults", formatter)
        self.assertNotIn("NodeFilter.SHOW_TEXT", formatter)
        body_helper = (app.ROOT / "scripts" / "cdp_insert_naver_body.mjs").read_text(encoding="utf-8")
        self.assertIn("const pressSoftBreak", body_helper)
        self.assertIn("const balancedLines = (value, maxChars = 48)", body_helper)
        server_browser = (app.ROOT / "scripts" / "server-browser-worker.mjs").read_text(encoding="utf-8")
        self.assertIn("function balancedNaverLines(value, maxChars = 48)", server_browser)
        self.assertIn("'Shift+Enter'", server_browser)
        desktop = (app.ROOT / "desktop_shell.py").read_text(encoding="utf-8")
        self.assertIn("attempt < 45", desktop)
        self.assertIn("네이버 가독성 서식 검증에 실패해 자동 발행을 중단했습니다.", desktop)
        frontend = (app.ROOT / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn("미지원 주장 ${number(unresolvedCount)}건을 먼저 표시합니다.", frontend)
        self.assertIn("공식 근거 추가 또는 표현 삭제", frontend)
        index = (app.ROOT / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn("/static/app.js?v=", index)
        self.assertIn('"Cache-Control", "no-store, no-cache, must-revalidate, max-age=0"', (app.ROOT / "app.py").read_text(encoding="utf-8"))
        pipeline = (app.ROOT / "pipeline_v2.py").read_text(encoding="utf-8")
        self.assertIn('placement="top"', pipeline)
        self.assertIn('"targetText": "__BLOGFLOW_TOP__" if is_representative', (app.ROOT / "app.py").read_text(encoding="utf-8"))

        document = {
            "title": "테스트 제목",
            "keyword": "테스트",
            "sections": [{"sectionId": "intro", "heading": "첫 소제목"}],
            "blocks": [
                {"blockId": "h1", "type": "heading", "level": 2, "sectionId": "intro", "text": "첫 소제목", "order": 1},
                {"blockId": "p1", "type": "paragraph", "sectionId": "intro", "text": "본문입니다.", "order": 2},
            ],
        }
        assets = [
            {"assetId": "cover", "localPath": "cover.png", "role": "representative", "alt": "대표 카드"},
            {"assetId": "body", "localPath": "body.png", "alt": "본문 사진"},
        ]
        rendered = app.render_platform_document(
            document,
            platform="naver",
            assets=assets,
            placements=[
                {"assetId": "cover", "targetSectionId": "intro", "decision": "reuse"},
                {"assetId": "body", "targetSectionId": "intro", "decision": "reuse"},
            ],
            desired_settings={"representativeAssetId": "cover"},
        )
        package = app.build_server_editor_package(rendered["document"])
        self.assertEqual([item["assetId"] for item in package["images"]], ["cover", "body"])
        self.assertEqual(rendered["manifest"]["imageAssetIds"].count("cover"), 1)
        self.assertEqual(package["imageAnchors"][0]["targetText"], "__BLOGFLOW_TOP__")
        self.assertLess(package["html"].index('data-blogflow-asset-id="cover"'), package["html"].index("<h1"))

    def test_platform_renderer_never_repeats_an_asset_for_duplicate_section_headings(self) -> None:
        document = {
            "title": "중복 방지",
            "keyword": "중복 방지",
            "sections": [{"sectionId": "same-section", "heading": "확인 기준"}],
            "blocks": [
                {"blockId": "h1", "type": "heading", "level": 2, "sectionId": "same-section", "text": "확인 기준", "order": 1},
                {"blockId": "p1", "type": "paragraph", "sectionId": "same-section", "text": "첫 설명", "order": 2},
                {"blockId": "h2", "type": "heading", "level": 3, "sectionId": "same-section", "text": "세부 기준", "order": 3},
                {"blockId": "p2", "type": "paragraph", "sectionId": "same-section", "text": "둘째 설명", "order": 4},
            ],
        }
        rendered = app.render_platform_document(
            document,
            platform="tistory",
            assets=[{"assetId": "body", "localPath": "body.png"}],
            placements=[{"assetId": "body", "targetSectionId": "same-section", "decision": "include"}],
        )

        image_blocks = [item for item in rendered["document"]["blocks"] if item.get("type") == "image"]
        self.assertEqual([item.get("assetId") for item in image_blocks], ["body"])
        self.assertEqual(rendered["manifest"]["imageAssetIds"], ["body"])

    def test_cached_tistory_variant_uses_parent_current_representative(self) -> None:
        parent = {
            "keyword": "로섹스겔",
            "representativeAssetId": "new-cover",
            "imageAssetSetId": "shared-images",
            "generatedImages": [
                {
                    "id": "new-cover",
                    "role": "representative",
                    "assetRole": "representative",
                    "localPath": "new-cover.png",
                    "alt": "새 대표 이미지",
                },
                {
                    "id": "body-1",
                    "role": "context",
                    "localPath": "body-1.png",
                    "section": "사용 기준",
                    "alt": "본문 이미지",
                },
            ],
            "imagePrompts": [],
            "imageManifest": {
                "manifestRevisionId": "new-manifest",
                "slots": [{"slotId": "hero", "layoutRole": "hero", "selectedBinding": {"assetId": "new-cover"}}],
            },
        }
        variant = {
            "keyword": "로섹스겔",
            "content": "## 사용 기준\n\n본문입니다.",
            "representativeAssetId": "old-cover",
            "generatedImages": [
                {
                    "id": "old-cover",
                    "role": "representative",
                    "assetRole": "representative",
                    "localPath": "old-cover.png",
                }
            ],
            "imageManifest": {"manifestRevisionId": "old-manifest", "slots": []},
        }

        synced = app.sync_platform_variant_images(parent, variant)

        self.assertEqual(synced["representativeAssetId"], "new-cover")
        self.assertEqual([item["id"] for item in synced["generatedImages"]], ["new-cover", "body-1"])
        self.assertTrue(synced["generatedImages"][0]["isRepresentative"])
        self.assertEqual(synced["generatedImages"][0]["placementStatus"], "representative")
        self.assertEqual(synced["imageManifest"]["manifestRevisionId"], "new-manifest")

    def test_draft_save_refreshes_platform_variants_after_manifest_activation(self) -> None:
        source = inspect.getsource(app.save_draft_record)
        activation = source.index("activate_ready_manifest_from_lineage")
        variant_sync = source.index("finalize_tistory_variant")
        variant_persist = source.index("shared_ledger=False")
        self.assertLess(activation, variant_sync)
        self.assertLess(variant_sync, variant_persist)

    def test_medicine_comparison_cover_uses_both_subjects_and_rich_editorial_direction(self) -> None:
        prompt = app.build_representative_image_prompt(
            "피나스테리드",
            "피나스테리드와 두타스테리드, 어떤 차이가 내 선택을 바꿀까",
            [],
        )

        self.assertEqual(prompt["intendedText"][0], "피나스테리드 vs 두타스테리드")
        self.assertEqual(prompt["intendedText"][1], "차이 · 효과 · 선택 기준")
        self.assertIn("전체 면적의 약 35~50%", prompt["prompt"])
        self.assertIn("한국 성인의 현실적인 장면", prompt["prompt"])
        self.assertEqual(prompt["thumbnailSafeArea"]["canvasAspectRatio"], "1:1")
        self.assertEqual(prompt["thumbnailSafeArea"]["safeWidthPct"], 88)
        self.assertEqual(prompt["thumbnailSafeArea"]["safeHeightPct"], 88)
        self.assertEqual(prompt["thumbnailSafeArea"]["cropTargets"], ["1:1"])
        self.assertEqual(prompt["aspect_ratio"], "1:1")
        self.assertEqual((prompt["width"], prompt["height"]), (1024, 1024))
        self.assertIn("원본 자체가 1:1 정사각형", prompt["prompt"])
        self.assertIn("풀블리드", prompt["prompt"])
        self.assertIn("넓은 빈 여백을 만들지 않는다", prompt["prompt"])
        self.assertEqual(prompt["renderer"], app.REFERENCE_EDITORIAL_COVER_RENDERER)
        self.assertEqual(prompt["coverStyleProfile"], app.REFERENCE_EDITORIAL_STYLE_PROFILE)
        self.assertFalse(prompt["textFree"])
        self.assertTrue(prompt["allowText"])
        self.assertEqual(prompt["coverText"]["fontFamily"], "extra-bold condensed Korean display sans")
        self.assertIn("한글 철자와 띄어쓰기를 그대로 정확히", prompt["prompt"])
        self.assertEqual(prompt["visibleTextBudget"]["maxTextGroups"], 2)
        self.assertFalse(prompt["visibleTextBudget"]["iconLabelsAllowed"])
        self.assertFalse(prompt["visibleTextBudget"]["smallCaptionsAllowed"])
        self.assertFalse(prompt["visibleTextBudget"]["unverifiedIconsAllowed"])

    def test_representative_cover_keeps_paid_full_editorial_pixels_unchanged(self) -> None:
        from PIL import Image

        with tempfile.TemporaryDirectory() as temp_dir:
            media_dir = Path(temp_dir) / "media"
            media_dir.mkdir()
            raw_path = media_dir / "raw.png"
            Image.new("RGB", (1024, 1024), (190, 225, 250)).save(raw_path)
            payload = app.build_representative_image_prompt(
                "세비타비겔",
                "세비타비겔 사용법, 아침 저녁 중 언제 바르는 게 좋을까?",
                [],
            )
            asset = {
                "id": "cover-test",
                "status": "generated",
                "role": app.REPRESENTATIVE_IMAGE_ROLE,
                "file": "/media/raw.png",
            }
            with patch.object(app, "MEDIA_DIR", media_dir), patch.object(
                app, "ASSETS_FILE", Path(temp_dir) / "assets.json",
            ):
                composed = app.compose_representative_cover(asset, payload)

            output = Path(composed["localPath"])
            self.assertTrue(output.is_file())
            with Image.open(output) as rendered:
                self.assertEqual(rendered.size, (1024, 1024))
            self.assertFalse(composed["deterministicTextOverlay"])
            self.assertTrue(composed["fullAiEditorialCover"])
            self.assertEqual(composed["intendedText"][0], "세비타비겔")
            self.assertEqual(composed["typographyRenderer"]["version"], app.REFERENCE_EDITORIAL_COVER_RENDERER)
            self.assertEqual(composed["backgroundAssetFile"], "")
            self.assertEqual(Path(composed["localPath"]), raw_path.resolve())
            self.assertFalse(composed["textFree"])

    def test_reference_guided_cover_uses_full_paid_editorial_without_local_card(self) -> None:
        from PIL import Image, ImageDraw

        with tempfile.TemporaryDirectory() as temp_dir:
            media_dir = Path(temp_dir) / "media"
            media_dir.mkdir()
            raw_path = media_dir / "generated-scene.jpg"
            scene = Image.new("RGB", (1024, 1024), (238, 246, 252))
            scene_draw = ImageDraw.Draw(scene)
            scene_draw.rounded_rectangle((650, 120, 970, 910), radius=42, fill=(220, 38, 48))
            scene.save(raw_path, format="JPEG", quality=92)
            payload = app.build_representative_image_prompt("코푸 시럽", "코푸 시럽 효능과 사용법", [])
            payload.update({
                "sourceAssetMode": "reference_asset",
                "sourceAssetVerified": True,
                "referenceMode": app.VERIFIED_REFERENCE_SCENE_MODE,
                "productionMode": app.REFERENCE_GUIDED_PRODUCTION_MODE,
            })
            asset = {
                "id": "reference-cover-test",
                "status": "generated",
                "role": app.REPRESENTATIVE_IMAGE_ROLE,
                "file": "/media/generated-scene.jpg",
                "sourceAssetMode": "reference_asset",
                "sourceAssetVerified": True,
                "productionMode": app.REFERENCE_GUIDED_PRODUCTION_MODE,
            }
            with patch.object(app, "MEDIA_DIR", media_dir), patch.object(
                app, "ASSETS_FILE", Path(temp_dir) / "assets.json",
            ):
                composed = app.compose_representative_cover(asset, payload)

            self.assertEqual(composed["typographyRenderer"]["version"], app.REFERENCE_EDITORIAL_COVER_RENDERER)
            self.assertEqual(composed["pixelComposition"]["layout"], "full_bleed_integrated_editorial")
            self.assertEqual(composed["pixelComposition"]["iconPolicy"], "up_to_three_crisp_unlabelled_semantic_icons")
            self.assertTrue(composed["pixelComposition"]["verifiedReferenceScene"])
            self.assertFalse(composed["pixelComposition"]["verifiedProductComposite"])
            with Image.open(composed["localPath"]).convert("RGB") as rendered:
                right_panel = rendered.crop((650, 100, 1000, 930))
                red_pixels = sum(
                    1 for red, green, blue in right_panel.getdata()
                    if red > 160 and green < 100 and blue < 110
                )
                self.assertGreater(red_pixels, 40000)

    def test_image_contract_requires_full_editorial_cover_with_exact_text(self) -> None:
        cover = app.build_representative_image_prompt("제로이드 선크림", "제로이드 선크림 사용법", [])
        body = [
            {"role": role, "prompt": f"{role} 장면을 구체적으로 보여준다."}
            for role in ("context", "action", "decision")
        ]
        valid = app._image_prompt_contract_issues([cover, *body])
        invalid_cover = {**cover, "textFree": True, "allowText": False}
        invalid = app._image_prompt_contract_issues([invalid_cover, *body])

        self.assertEqual(valid, [])
        self.assertIn("대표 이미지 API 입력은 정확한 두 문구를 포함하는 완성형 커버여야 합니다.", invalid)

    def test_image_contract_rejects_legacy_ai_product_recreation_mode(self) -> None:
        issues = app._image_prompt_contract_issues([{
            "role": "context",
            "prompt": "제품 포장을 참조해 다시 그린다.",
            "referenceMode": "ai_product_recreation",
            "referenceImageUrls": ["https://blogthumb.pstatic.net/unverified.png"],
        }])

        self.assertIn("AI가 제품 원본을 재현하는 구형 reference 모드는 사용할 수 없습니다.", issues)

    def test_legacy_direct_product_cover_is_migrated_to_verified_reference_scene(self) -> None:
        from PIL import Image

        with tempfile.TemporaryDirectory() as temp_dir:
            media_dir = Path(temp_dir) / "media"
            media_dir.mkdir()
            product_path = media_dir / "verified-product.png"
            generated_path = media_dir / "generated-scene.png"
            Image.new("RGB", (720, 360), (245, 250, 255)).save(product_path)
            Image.new("RGB", (1024, 1024), (190, 225, 250)).save(generated_path)
            payload = {
                **app.build_representative_image_prompt("공식 제품", "공식 제품 사용법", []),
                "sourceAssetRequired": True,
                "sourceAssetMode": "direct_verified_product_asset",
                "sourceAsset": "/media/verified-product.png",
                "sourceAssetFile": "/media/verified-product.png",
                "sourceAssetVerified": True,
                "productionMode": "deterministic_composite",
                "referenceProvenance": "operator_uploaded_product_asset",
            }

            def inspected(asset):
                return {
                    **asset,
                    "actualAuditStatus": "inspected",
                    "topicFitScore": 0.95,
                    "visualDefects": [],
                    "actualDescription": "verified product on an editorial cover",
                    "visibleText": "공식 제품 핵심 내용 선택 기준",
                    "coverTextAuditStatus": "inspected",
                    "coverTextMatch": True,
                    "coverTextMissing": [],
                    "coverUnexpectedProminentText": [],
                    "coverHeadlineReadabilityScore": 0.94,
                    "coverThumbnailHierarchyScore": 0.91,
                    "coverCheapTemplateVisible": False,
                    "coverBrokenIconVisible": False,
                    "coverTinyProductVisible": False,
                    "referenceApplied": True,
                    "productReferenceAuditStatus": "inspected",
                    "productReferenceMatchScore": 0.92,
                    "productReferenceShapeMatch": True,
                    "productReferenceColorMatch": True,
                    "productReferenceIdentityMismatch": False,
                    "productReferencePastedCardVisible": False,
                }

            with patch.object(app, "MEDIA_DIR", media_dir), patch.object(
                app, "ASSETS_FILE", Path(temp_dir) / "assets.json",
            ), patch.object(
                app, "_vision_analyze_generated_image", side_effect=inspected,
            ), patch.object(
                app,
                "_generate_image_with_provider_retries",
                return_value={
                    "id": "generated-reference-cover",
                    "status": "generated",
                    "provider": "LaoZhang",
                    "role": app.REPRESENTATIVE_IMAGE_ROLE,
                    "file": "/media/generated-scene.png",
                    "sourceAssetMode": "reference_asset",
                    "sourceAssetVerified": True,
                    "referenceMode": app.VERIFIED_REFERENCE_SCENE_MODE,
                    "referenceApplied": True,
                    "productionMode": app.REFERENCE_GUIDED_PRODUCTION_MODE,
                },
            ) as provider, patch.object(app, "configured_image_provider", return_value="laozhang"):
                result = app._generate_image_asset_impl(payload)

            provider.assert_called_once()
            self.assertEqual(result["status"], "generated")
            self.assertEqual(result["provider"], "LaoZhang")
            self.assertEqual(result["sourceAssetMode"], "reference_asset")
            self.assertEqual(result["productionMode"], app.REFERENCE_GUIDED_PRODUCTION_MODE)
            self.assertFalse(result["deterministicTextOverlay"])
            self.assertTrue(result["fullAiEditorialCover"])
            self.assertTrue(result["approved"])
            self.assertTrue(Path(result["localPath"]).is_file())

    def test_asset_registry_upsert_is_atomic_across_parallel_image_workers(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir, patch.object(
            app, "ASSETS_FILE", Path(temp_dir) / "assets.json",
        ):
            with ThreadPoolExecutor(max_workers=8) as executor:
                list(executor.map(
                    lambda index: app.upsert_asset_record({"id": f"asset-{index}", "status": "generated"}),
                    range(24),
                ))
            assets = app.read_json(app.ASSETS_FILE, [])
        self.assertEqual(len(assets), 24)
        self.assertEqual(len({item["id"] for item in assets}), 24)

    def test_mfds_product_records_with_shared_catalogue_url_are_not_deduplicated(self) -> None:
        sources = [
            {
                "title": f"식약처 허가정보 · {name}",
                "url": "https://www.data.go.kr/shared-catalogue",
                "type": "official",
                "official": True,
                "preverifiedBody": True,
                "sourceFetchAttempted": True,
                "sourceFetchSucceeded": True,
                "sourceBodyType": "official_api_record",
                "sourceBodyLength": 120,
                "excerpt": "허가된 효능과 사용법, 주의사항을 확인할 수 있는 공식 제품 정보입니다.",
                "summary": "이지엔6 공식 제품 정보",
                "collectionProvider": "MFDS DrugPrdtPrmsnInfoService07",
                "itemName": name,
                "evidenceScope": "product_authorization",
            }
            for name in ("이지엔6이브연질캡슐", "이지엔6프로연질캡슐")
        ]

        ranked = app.enrich_and_rank_sources("이지엔6", sources, limit=10)

        self.assertEqual(
            {item["itemName"] for item in ranked},
            {"이지엔6이브연질캡슐", "이지엔6프로연질캡슐"},
        )

    def test_missing_ezn6_official_sources_are_rehydrated_before_image_planning(self) -> None:
        collected = [
            {
                "title": f"식약처 허가정보 · {name}",
                "url": f"https://example.test/{index}",
                "type": "official",
                "official": True,
                "collectionProvider": "MFDS DrugPrdtPrmsnInfoService07",
                "itemName": name,
                "evidenceScope": "product_authorization",
                "excerpt": "허가된 제품 정보입니다.",
            }
            for index, name in enumerate(("이지엔6이브연질캡슐", "이지엔6프로연질캡슐"), 1)
        ]
        existing = [{
            "title": "이지엔6 비교 후기",
            "url": "https://example.test/blog",
            "type": "blog",
            "summary": "두 제품을 비교한 블로그 글입니다.",
        }]

        with patch.object(app, "collect_mfds_drug_sources", return_value=(collected, {"eligible": True, "resultCount": 2})):
            hydrated = app.ensure_official_drug_sources(
                "이지엔 식스",
                "이지엔6 이브 vs 이지엔6 프로, 어떤 차이로 선택할까?",
                existing,
            )

        self.assertEqual(len([item for item in hydrated if app.is_mfds_drug_source(item)]), 2)
        self.assertEqual(app.canonical_drug_generation_keyword("이지엔 식스"), "이지엔6")

    def test_official_drug_comparison_uses_three_evidence_bound_slots(self) -> None:
        sources = [
            {
                "collectionProvider": "MFDS DrugPrdtPrmsnInfoService07",
                "itemSeq": "A-100",
                "itemName": "이지엔6이브연질캡슐",
                "dosageForm": "연질캡슐",
                "appearance": "무색 투명한 내용물을 담은 타원형 연질캡슐",
                "referenceImageUrl": "https://example.test/eve.png",
            },
            {
                "collectionProvider": "MFDS DrugPrdtPrmsnInfoService07",
                "itemSeq": "B-200",
                "itemName": "이지엔6프로연질캡슐",
                "dosageForm": "연질캡슐",
                "appearance": "연한 노란색 내용물을 담은 타원형 연질캡슐",
                "referenceImageUrl": "https://example.test/pro.png",
            },
        ]
        content = (
            "## 성분과 함량 차이\n두 제품은 성분과 함량 구성이 달라 확인이 필요하다.\n\n"
            "## 선택 전에 확인할 기준\n현재 증상과 다른 복용약을 기준으로 선택 조건을 확인한다.\n\n"
            "## 공통 제형과 제품 모양\n두 제품 모두 연질캡슐이며 공식 성상으로 외형을 확인한다.\n\n"
            "## 개봉일과 보관 방법\n개봉일을 달력에 적고 서랍에 보관한다."
        )

        prompts = app.build_official_drug_comparison_image_prompts(
            "이지엔6",
            "이지엔6 이브 vs 이지엔6 프로, 어떤 차이로 선택할까?",
            content,
            sources,
        )

        self.assertEqual(
            [item["scenePurpose"] for item in prompts],
            ["paired_identity", "primary_difference", "decision_support"],
        )
        self.assertTrue(all(item["visualIntent"] == "comparison" for item in prompts))
        self.assertTrue(all(len(set(item["productIds"])) == 2 for item in prompts))
        self.assertTrue(all(item["evidenceBinding"]["claimId"] for item in prompts))
        self.assertTrue(all(item["requiredObjects"] for item in prompts))
        self.assertTrue(all(item["dosageKind"] == "soft_capsule" for item in prompts))
        paired = prompts[0]
        self.assertEqual(paired["sourceAssetMode"], "direct_verified_product_asset")
        self.assertTrue(paired["sourceAssetVerified"])
        self.assertEqual(paired["productionMode"], "deterministic_composite")
        self.assertEqual(paired["referenceMode"], "direct_source_asset")
        self.assertEqual(
            paired["referenceImageUrls"],
            ["https://example.test/eve.png", "https://example.test/pro.png"],
        )
        self.assertTrue(all(not item["referenceImageUrls"] for item in prompts[1:]))
        self.assertEqual([item["planOrder"] for item in prompts], [0, 1, 2])
        self.assertEqual(len({item["sectionId"] for item in prompts}), 3)
        mapped_images, mapped_prompts = app._map_shared_images_to_content(
            [
                {**item, "id": f"comparison-{index}", "status": "generated"}
                for index, item in enumerate(prompts)
            ],
            content,
            prompts,
            "이지엔6",
        )
        self.assertEqual(
            [item["sectionId"] for item in mapped_images],
            [item["sectionId"] for item in prompts],
        )
        self.assertTrue(all(item["mappingSource"] == "sectionId" for item in mapped_images))
        self.assertEqual(
            [item["sectionId"] for item in mapped_prompts],
            [item["sectionId"] for item in prompts],
        )
        positive_corpus = " ".join(item["prompt"] for item in prompts)
        self.assertNotRegex(positive_corpus, r"달력|스마트폰|서랍|수납장|고민하는 사람|거울 앞")
        self.assertNotIn("https://", positive_corpus)
        self.assertNotIn("식약처 의약품 허가정보", positive_corpus)
        self.assertTrue(all(item["allowedVisibleText"] == [] for item in prompts))
        self.assertEqual(
            app.official_drug_prompt_contract_issues(
                prompts,
                app.official_drug_visual_identity(sources),
            ),
            [],
        )

    def test_comparison_reference_download_combines_both_official_images(self) -> None:
        first = (b"first-image", "image/jpeg", "jpg")
        second = (b"second-image", "image/png", "png")
        combined = (b"combined-board", "image/png", "png")

        with patch.object(
            app,
            "_download_reference_image",
            side_effect=[first, second],
        ) as download, patch.object(
            app,
            "_compose_reference_images",
            return_value=combined,
        ) as compose:
            result = app._download_generation_reference(
                ["https://example.test/eve.jpg", "https://example.test/pro.png"],
                combine_pair=True,
            )

        self.assertEqual(result, combined)
        self.assertEqual(download.call_count, 2)
        compose.assert_called_once_with([first, second])

    def test_comparison_product_imprints_are_allowed_but_other_text_is_rejected(self) -> None:
        base = {
            "actualAuditStatus": "inspected",
            "topicFitScore": 0.95,
            "visualDefects": [],
            "textFree": True,
            "visualIntent": "comparison",
            "scenePurpose": "primary_difference",
            "comparisonGroupsSeen": 2,
            "requiredObjectsMissing": [],
            "forbiddenObjectsSeen": [],
            "allowedVisibleText": ["EVE", "PRO"],
        }

        self.assertNotIn(
            "visible_text",
            app._generated_image_retry_reasons({**base, "visibleText": "EVE PRO"}),
        )
        self.assertIn(
            "visible_text",
            app._generated_image_retry_reasons({**base, "visibleText": "EVE PRO 200mg"}),
        )

    def test_image_contract_preserves_allowed_product_imprints(self) -> None:
        metadata = app._image_contract_metadata({
            "visualIntent": "comparison",
            "allowedVisibleText": ["EVE", "PRO"],
            "articleId": "article-1",
            "manifestRevisionId": "manifest-1",
            "manifestSlotId": "slot-1",
            "sourceAssetMode": "context_only",
            "productionMode": "generated_scene",
        })

        self.assertEqual(metadata["allowedVisibleText"], ["EVE", "PRO"])
        self.assertEqual(metadata["articleId"], "article-1")
        self.assertEqual(metadata["manifestRevisionId"], "manifest-1")
        self.assertEqual(metadata["manifestSlotId"], "slot-1")
        self.assertEqual(metadata["sourceAssetMode"], "context_only")
        self.assertEqual(metadata["productionMode"], "generated_scene")

    def test_pipeline_image_audit_allows_only_contract_product_imprints(self) -> None:
        asset = inspect_image_asset({
            "assetId": "comparison-detail",
            "actualDescription": "EVE와 PRO 캡슐이 분리된 트레이에 놓여 있다.",
            "ocrText": "EVE PRO",
            "actualAuditStatus": "inspected",
            "topicFitScore": 0.95,
            "textFree": True,
            "allowedVisibleText": ["EVE", "PRO"],
        })
        section = {"sectionId": "difference", "heading": "제품 차이", "semanticIntent": "EVE PRO 비교"}

        allowed = image_fit_score(asset, {"platformLayoutScore": 1.0}, section)
        rejected = image_fit_score({**asset, "ocrText": "EVE PRO 200mg"}, {"platformLayoutScore": 1.0}, section)

        self.assertNotIn("visible_text_in_text_free_asset", allowed["manualHolds"])
        self.assertIn("visible_text_in_text_free_asset", rejected["manualHolds"])

    def test_verified_mfds_direct_copy_does_not_require_a_second_vision_description(self) -> None:
        intent = "세비타비겔 공식 제품 원본 확인"
        decision = image_fit_score({
            "assetId": "mfds-product",
            "sourceAssetMode": "direct_verified_product_asset",
            "sourceAssetVerified": True,
            "referenceUsage": "direct",
            "productionMode": "direct_copy",
            "referenceProvenance": "mfds",
            "referenceImageUrls": ["https://nedrug.mfds.go.kr/product.jpg"],
            "actualAuditStatus": "inspection_unavailable",
            "semanticIntent": intent,
            "subject": intent,
            "scenePurpose": intent,
        }, {
            "assetId": "mfds-product",
            "targetSectionId": "product-section",
            "platformLayoutScore": 1.0,
        }, {
            "sectionId": "product-section",
            "heading": intent,
            "semanticIntent": intent,
            "requiredClaimIds": [],
        })

        self.assertNotIn("actual_image_not_inspected", decision["manualHolds"])
        self.assertEqual(decision["decision"], "reuse")

    def test_ready_manifest_binding_wins_over_weaker_renderer_heading_score(self) -> None:
        decision = image_fit_score({
            "assetId": "approved-context",
            "manifestSlotId": "body-slot-1",
            "manifestRevisionId": "manifest-ready",
            "placementStatus": "ready",
            "assetDecision": "reuse",
            "requiresRegeneration": False,
            "actualAuditStatus": "inspected",
            "actualDescription": "손을 닦는 욕실 생활 장면",
            "topicFitScore": 0.9,
            "semanticIntent": "사용 전 준비",
        }, {
            "assetId": "approved-context",
            "targetSectionId": "section-1",
        }, {
            "sectionId": "section-1",
            "heading": "저녁 루틴에서 확인할 조건",
            "semanticIntent": "저녁 사용 조건",
            "requiredClaimIds": [],
        })

        self.assertGreaterEqual(decision["fitScore"], 0.8)
        self.assertEqual(decision["decision"], "reuse")

    def test_comparison_audit_reconciles_confirmed_pair_structure(self) -> None:
        result = app._reconcile_comparison_required_objects({
            "visualIntent": "comparison",
            "scenePurpose": "paired_identity",
            "comparisonGroupsSeen": 2,
            "requiredObjectsSeen": ["왼쪽 그룹", "오른쪽 그룹"],
            "requiredObjectsMissing": ["분리된 좌우 두 제품군"],
            "actualDescription": "A white tray divided into two sections.",
        })

        self.assertEqual(result["requiredObjectsMissing"], [])

    def test_comparison_audit_reconciles_three_visible_decision_tiles(self) -> None:
        result = app._reconcile_comparison_required_objects({
            "visualIntent": "comparison",
            "scenePurpose": "decision_support",
            "comparisonGroupsSeen": 1,
            "requiredObjectsSeen": ["왼쪽 캡슐", "오른쪽 캡슐"],
            "requiredObjectsMissing": ["빈 체크 타일 세 개"],
            "actualDescription": "Two blue capsules with three empty square tiles between them.",
            "detectedSubjects": ["empty square tile", "empty square tile", "empty square tile"],
        })

        self.assertEqual(result["requiredObjectsMissing"], [])

    def test_official_drug_comparison_claim_selection_is_section_order_stable(self) -> None:
        sources = [
            {"collectionProvider": "MFDS DrugPrdtPrmsnInfoService07", "itemSeq": "A", "itemName": "A연질캡슐", "dosageForm": "연질캡슐"},
            {"collectionProvider": "MFDS DrugPrdtPrmsnInfoService07", "itemSeq": "B", "itemName": "B연질캡슐", "dosageForm": "연질캡슐"},
        ]
        sections = [
            "## 핵심 성분 차이\n두 제품의 성분과 함량 차이를 비교한다.",
            "## 선택 조건\n현재 증상과 복용 조건을 확인해 선택한다.",
            "## 보관 방법\n서랍과 달력으로 개봉일을 관리한다.",
        ]

        first = app.build_official_drug_comparison_image_prompts(
            "A와 B", "A연질캡슐 vs B연질캡슐 비교", "\n\n".join(sections), sources,
        )
        second = app.build_official_drug_comparison_image_prompts(
            "A와 B", "A연질캡슐 vs B연질캡슐 비교", "\n\n".join(reversed(sections)), sources,
        )

        self.assertEqual([item["claimId"] for item in first], [item["claimId"] for item in second])
        self.assertEqual([item["scenePurpose"] for item in first], [item["scenePurpose"] for item in second])

    def test_comparison_image_planning_does_not_depend_on_deepseek_configuration(self) -> None:
        sources = [
            {"collectionProvider": "MFDS DrugPrdtPrmsnInfoService07", "itemSeq": "A", "itemName": "A정", "dosageForm": "정제"},
            {"collectionProvider": "MFDS DrugPrdtPrmsnInfoService07", "itemSeq": "B", "itemName": "B정", "dosageForm": "정제"},
        ]
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "", "BLOGFLOW_DEEPSEEK_API_KEY": ""}, clear=False):
            prompts, provider = app.request_ai_image_prompts(
                "A와 B",
                "A정 vs B정, 성분 차이와 선택 기준",
                "## 성분 차이\n두 제품의 성분이 다르다.\n\n## 선택 기준\n복용 조건을 확인한다.",
                ["성분 차이", "선택 기준"],
                {},
                3,
                sources,
            )

        self.assertEqual(provider, "evidence-contract-v1")
        self.assertEqual(len(prompts), 3)

    def test_comparison_pixel_audit_rejects_missing_pair_and_forbidden_props(self) -> None:
        asset = {
            "actualAuditStatus": "inspected",
            "topicFitScore": 0.9,
            "visualDefects": [],
            "visibleText": "",
            "visualIntent": "comparison",
            "scenePurpose": "paired_identity",
            "dosageKind": "soft_capsule",
            "dosageFormSeen": "soft capsule",
            "comparisonGroupsSeen": 1,
            "requiredObjectsMissing": ["오른쪽 제품 연질캡슐"],
            "forbiddenObjectsSeen": ["스마트폰"],
            "actualDescription": "One soft capsule beside a smartphone.",
        }

        reasons = app._generated_image_retry_reasons(asset)

        self.assertIn("comparison_pair_missing", reasons)
        self.assertIn("comparison_required_object_missing", reasons)
        self.assertIn("comparison_forbidden_object", reasons)
        self.assertEqual(set(app._hard_image_rejection_reasons(reasons)), {
            "comparison_pair_missing",
            "comparison_required_object_missing",
            "comparison_forbidden_object",
        })

    def test_medicine_cover_does_not_treat_ordinary_korean_conjunction_as_comparison(self) -> None:
        prompt = app.build_representative_image_prompt(
            "베아로반 연고",
            "베아로반 연고 여드름, 발라도 되는 상태와 피해야 할 상처?",
            [],
        )

        self.assertIsNone(app.extract_explicit_comparison_subjects(prompt["sectionEvidence"]))
        self.assertEqual(prompt["intendedText"][0], "베아로반 연고")
        self.assertNotIn("상태 vs", prompt["prompt"])
        self.assertNotIn("비교하는 두 개", prompt["prompt"])

    def test_zeroid_cover_does_not_invent_medicine_pills_from_cosmetic_terms(self) -> None:
        result = app.build_representative_image_prompt(
            "제로이드MD",
            "제로이드MD 크림과 로션, 어떤 피부에 맞는 선택일까?",
            [{
                "title": "제로이드MD 크림 사용 후기",
                "type": "blog",
                "productReferenceImageUrl": "https://blogthumb.pstatic.net/unverified-zeroid.png",
            }],
        )

        self.assertEqual(result["intendedText"][0], "제로이드MD 크림 vs 로션")
        self.assertEqual(result["scenePurpose"], "personal_care_product_illustration_cover")
        self.assertEqual(result["referenceImageUrls"], [])
        self.assertEqual(result["referenceMode"], "context_without_product")
        self.assertNotIn("중성 의약품 제형", result["prompt"])
        self.assertIn("알약·캡슐·정제·약병·약 포장·의약품 표식", result["prompt"])
        self.assertIn("비브랜드 카테고리 용기", result["prompt"])
        self.assertIn("크림을 짜 놓은 스와치", result["prompt"])

        cleaned = app.sanitize_unverified_representative_references({
            "keyword": "제로이드MD",
            "title": "제로이드MD 크림과 로션, 어떤 피부에 맞는 선택일까?",
            "sources": [{"title": "제로이드MD 크림 사용 후기", "type": "blog"}],
            "imagePrompts": [{
                "role": "representative",
                "referenceImageUrls": ["https://blogthumb.pstatic.net/old.png"],
                "referenceMode": "ai_product_recreation",
            }],
        })
        self.assertEqual(cleaned["imagePrompts"][0]["referenceImageUrls"], [])
        self.assertEqual(cleaned["imagePrompts"][0]["referenceMode"], "context_without_product")

        official_url = "https://official.zeroid.test/easywash.jpg"
        verified = app.sanitize_unverified_representative_references({
            "sources": [{
                "official": True,
                "isOfficialSource": True,
                "publicationRights": "allowed",
                "officialProductImageUrl": official_url,
            }],
            "imagePrompts": [{
                "role": "representative",
                "sourceAssetMode": "direct_verified_product_asset",
                "sourceAsset": official_url,
                "sourceAssetVerified": True,
                "referenceImageUrls": [official_url],
            }],
        })
        self.assertEqual(
            verified["imagePrompts"][0]["sourceAssetMode"],
            "reference_asset",
        )
        self.assertEqual(verified["imagePrompts"][0]["referenceMode"], app.VERIFIED_REFERENCE_SCENE_MODE)
        self.assertEqual(verified["imagePrompts"][0]["referenceImageUrls"], [official_url])

    def test_final_contract_preserves_registry_verified_product_reference(self) -> None:
        from PIL import Image

        with tempfile.TemporaryDirectory() as temp_dir:
            media_dir = Path(temp_dir) / "media"
            media_dir.mkdir()
            source_path = media_dir / "verified-source.jpg"
            hero_path = media_dir / "hero.png"
            Image.new("RGB", (32, 32), (220, 30, 30)).save(source_path)
            Image.new("RGB", (32, 32), (15, 50, 105)).save(hero_path)
            assets_path = Path(temp_dir) / "assets.json"
            assets_path.write_text(json.dumps([{
                "id": "verified-source",
                "file": "/media/verified-source.jpg",
                "status": "generated",
                "sourceAssetVerified": True,
                "referenceProvenance": "mfds",
            }], ensure_ascii=False), encoding="utf-8")
            hero = {
                "id": "verified-hero",
                "file": "/media/hero.png",
                "role": app.REPRESENTATIVE_IMAGE_ROLE,
                "status": "generated",
                "approved": True,
                "sourceAssetMode": "reference_asset",
                "sourceAssetVerified": True,
                "sourceAssetFile": "/media/verified-source.jpg",
                "referenceMode": app.VERIFIED_REFERENCE_SCENE_MODE,
                "referenceUsage": "reference",
                "referenceProvenance": "operator_verified_product_asset",
                "referenceApplied": True,
                "productionMode": app.REFERENCE_GUIDED_PRODUCTION_MODE,
                "productReferenceAuditStatus": "inspected",
                "productReferenceMatchScore": 0.95,
                "productReferenceIdentityMismatch": False,
                "productReferencePastedCardVisible": False,
                "actualAuditStatus": "inspected",
                "actualDescription": "검증된 붉은 시럽 제품을 활용한 정보형 대표 커버",
            }
            with patch.object(app, "MEDIA_DIR", media_dir), patch.object(
                app, "ASSETS_FILE", assets_path,
            ):
                finalized, bundle = app._attach_v3_contract({
                    "id": "registry-cover-article",
                    "keyword": "코푸시럽",
                    "title": "코푸시럽 핵심 확인",
                    "content": "## 제품 확인\n공식 원본과 사용 전 확인사항을 살펴봅니다.",
                    "sources": [],
                    "generatedImages": [hero],
                    "representativeAssetId": "verified-hero",
                }, "naver")

        saved_hero = next(
            item for item in finalized["generatedImages"]
            if item["id"] == "verified-hero"
        )
        self.assertEqual(saved_hero["sourceAssetMode"], "reference_asset")
        self.assertTrue(saved_hero["sourceAssetVerified"])
        self.assertNotIn(
            "representative_image_must_be_generated_cover",
            {item["code"] for item in bundle["imageAudit"]["hardFailures"]},
        )

    def test_registry_reference_requires_matching_file_and_trusted_provenance(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            media_dir = Path(temp_dir) / "media"
            media_dir.mkdir()
            source_path = media_dir / "untrusted.jpg"
            source_path.write_bytes(b"not-an-image")
            assets_path = Path(temp_dir) / "assets.json"
            assets_path.write_text(json.dumps([{
                "id": "untrusted",
                "file": "/media/untrusted.jpg",
                "status": "generated",
                "sourceAssetVerified": True,
                "referenceProvenance": "random_blog",
            }]), encoding="utf-8")
            with patch.object(app, "MEDIA_DIR", media_dir), patch.object(
                app, "ASSETS_FILE", assets_path,
            ):
                cleaned = app.sanitize_unverified_representative_references({
                    "sources": [],
                    "generatedImages": [{
                        "id": "forged-cover",
                        "role": app.REPRESENTATIVE_IMAGE_ROLE,
                        "sourceAssetMode": "reference_asset",
                        "sourceAssetVerified": True,
                        "sourceAssetFile": "/media/untrusted.jpg",
                        "referenceMode": app.VERIFIED_REFERENCE_SCENE_MODE,
                        "productionMode": app.REFERENCE_GUIDED_PRODUCTION_MODE,
                    }],
                })

        self.assertEqual(cleaned["generatedImages"][0]["sourceAssetMode"], "context_only")
        self.assertFalse(cleaned["generatedImages"][0]["sourceAssetVerified"])

    def test_official_drug_cover_uses_verified_reference_for_natural_scene(self) -> None:
        sources = [{
            "collectionProvider": "MFDS DrugPrdtPrmsnInfoService07",
            "itemName": "수란트라크림1%",
            "ingredients": ["이버멕틴"],
            "manufacturer": "갈더마코리아",
            "referenceImageUrl": "https://example.test/soolantra.png",
        }]
        with patch.object(
            app,
            "official_product_reference_visual_context",
            return_value="가로형 흰색 튜브, 왼쪽 원통형 캡, 오른쪽 봉합 끝",
        ):
            result = app.build_representative_image_prompt(
                "수란트라크림1%",
                "수란트라크림1%, 허가정보로 확인하는 효능·사용법·주의사항",
                sources,
            )

        prompt = result["prompt"]
        self.assertEqual(result["referenceImageUrls"], ["https://example.test/soolantra.png"])
        self.assertEqual(result["referenceMode"], app.VERIFIED_REFERENCE_SCENE_MODE)
        self.assertEqual(result["sourceAssetMode"], "reference_asset")
        self.assertTrue(result["sourceAssetVerified"])
        self.assertFalse(result["sourceAssetRequired"])
        self.assertEqual(result["productionMode"], app.REFERENCE_GUIDED_PRODUCTION_MODE)
        self.assertEqual(result["scenePurpose"], "verified_product_editorial_cover")
        self.assertNotIn("제품 외형의 절대 기준", prompt)
        self.assertNotIn("캡이 달린 쪽과 봉합된 쪽", prompt)
        self.assertIn("제품 원본은 오른쪽 제품 장면의 외형 기준", prompt)
        self.assertIn("작은 흰 카드", prompt)
        self.assertIn("1:1 정사각형 완성형 대표 썸네일", prompt)
        self.assertIn("큰 제목 ‘수란트라크림1%’", prompt)
        self.assertIn("완성된 한 장", prompt)
        self.assertIn("정사각형 캔버스의 오른쪽 42%", prompt)

    def test_official_source_cover_is_still_generated_editorial_cover(self) -> None:
        sources = [{
            "collectionProvider": "MFDS DrugPrdtPrmsnInfoService07",
            "itemName": "베아로반연고",
            "referenceImageUrl": "https://example.test/bactroban.png",
            "referenceProvenance": "mfds",
        }]
        with patch.object(app, "official_product_reference_visual_context", return_value="흰색 튜브와 파란색 상자"):
            result = app.build_representative_image_prompt(
                "베아로반연고",
                "베아로반연고, 허가정보로 확인하는 효능·사용법·주의사항",
                sources,
            )

        self.assertEqual(result["referenceMode"], app.VERIFIED_REFERENCE_SCENE_MODE)
        self.assertFalse(result["sourceAssetRequired"])
        self.assertEqual(result["sourceAssetMode"], "reference_asset")
        self.assertEqual(result["productionMode"], app.REFERENCE_GUIDED_PRODUCTION_MODE)
        self.assertEqual(result["referenceImageUrls"], ["https://example.test/bactroban.png"])

    def test_official_drug_cover_without_reference_does_not_invent_packaging(self) -> None:
        result = app.build_representative_image_prompt(
            "수란트라크림1%",
            "수란트라크림1%, 허가정보로 확인하는 효능·사용법·주의사항",
            [{
                "collectionProvider": "MFDS DrugPrdtPrmsnInfoService07",
                "itemName": "수란트라크림1%",
                "dosageForm": "크림",
            }],
        )

        self.assertEqual(result["referenceImageUrls"], [])
        self.assertEqual(result["referenceMode"], "context_without_product")
        self.assertIn("브랜드 포장과 라벨을 상상해 만들지 않는다", result["prompt"])

    def test_oral_soft_capsule_identity_is_not_treated_as_generic_medicine(self) -> None:
        identity = app.official_drug_visual_identity([{
            "collectionProvider": "MFDS DrugPrdtPrmsnInfoService07",
            "itemName": "이소티논연질캡슐10밀리그램",
            "dosageForm": "연질캡슐",
            "appearance": "진한 노란색 유상 내용물을 담은 빨간 갈색의 달걀형 연질캡슐",
            "referenceImageUrl": "https://example.test/isotretinoin.png",
        }])

        self.assertEqual(identity["dosageKind"], "soft_capsule")
        self.assertEqual(identity["dosageLabel"], "연질캡슐")
        self.assertEqual(identity["routeKind"], "oral")
        self.assertTrue(identity["referenceAvailable"])
        self.assertEqual(identity["productIdentityMode"], "dosage_form_only")

    def test_dry_syrup_identity_is_oral_liquid_in_a_medicine_bottle(self) -> None:
        identity = app.official_drug_visual_identity([{
            "collectionProvider": "MFDS DrugPrdtPrmsnInfoService07",
            "itemName": "포리부틴드라이시럽",
            "dosageForm": "드라이시럽",
            "appearance": "흰색 내지 미황색의 분말을 현탁하여 복용하는 시럽제",
            "referenceImageUrl": "https://example.test/polybutine-dry-syrup.png",
        }])

        self.assertEqual(identity["dosageKind"], "dry_syrup")
        self.assertEqual(identity["dosageLabel"], "드라이시럽")
        self.assertEqual(identity["routeKind"], "oral")
        self.assertEqual(identity["containerType"], "bottle")

    def test_exact_blog_product_source_is_not_a_publishable_visual_reference(self) -> None:
        identity = app.official_drug_visual_identity([
            {
                "collectionProvider": "MFDS DrugPrdtPrmsnInfoService07",
                "itemName": "포리부틴드라이시럽(트리메부틴)",
                "dosageForm": "시럽",
            },
            {
                "collectionProvider": "Naver Mobile VIEW",
                "title": "포리부틴드라이시럽, 아이 복용 전 확인할 점",
                "url": "https://m.blog.naver.com/example/123",
                "productReferenceImageUrl": "https://example.test/polybutine-product.jpg",
            },
        ])

        self.assertEqual(identity["referenceImageUrls"], [])
        self.assertEqual(identity["directSourceImageUrls"], [])
        self.assertEqual(identity["referenceProvenance"], "")

    def test_mfds_detail_page_is_allowed_as_a_direct_product_source(self) -> None:
        source = {
            "collectionProvider": "MFDS DrugPrdtPrmsnInfoService07",
            "itemName": "포리부틴드라이시럽(트리메부틴)",
            "dosageForm": "시럽",
            "itemSeq": "198000169",
        }
        expected = "https://nedrug.mfds.go.kr/pbp/CCBBB01/getItemDetail?itemSeq=198000169"

        identity = app.official_drug_visual_identity([source])
        verified = app.verified_product_source_profile([source], "포리부틴드라이시럽")

        self.assertEqual(identity["referenceImageUrls"], [expected])
        self.assertEqual(identity["directSourceImageUrls"], [expected])
        self.assertEqual(identity["referenceProvenance"], "mfds")
        self.assertEqual(verified["referenceImageUrls"], [expected])
        self.assertEqual(verified["referenceMode"], "direct_source_asset")

        with patch.object(app, "official_product_reference_visual_context", return_value=""):
            prompts = app.build_official_drug_image_prompts(
                "포리부틴드라이시럽",
                "포리부틴드라이시럽 복용 전 확인",
                "## 제품 확인\n공식 제품 원본을 확인합니다.\n\n## 복용 방법\n전용 도구를 사용합니다.\n\n## 보관\n안전하게 보관합니다.",
                3,
                [source],
            )
        product = next(item for item in prompts if item["scenePurpose"] == "dosage_form_identity")
        self.assertEqual(product["sourceAssetMode"], "direct_verified_product_asset")
        self.assertTrue(product["sourceAssetVerified"])
        self.assertEqual(product["requiredObjects"], ["검증된 공식 제품 원본", "제품 외형 식별"])
        self.assertIn("AI로 편집하거나 재생성하지 않고", product["prompt"])

    def test_unverified_body_reference_is_rejected_during_draft_sanitization(self) -> None:
        cleaned = app.sanitize_unverified_representative_references({
            "sources": [{
                "collectionProvider": "MFDS DrugPrdtPrmsnInfoService07",
                "itemName": "세비타비겔",
            }],
            "generatedImages": [{
                "id": "old-blog-derived-image",
                "status": "generated",
                "role": "detail",
                "scenePurpose": "dosage_form_identity",
                "referenceImageUrls": ["https://blogthumb.pstatic.net/unverified.png"],
                "referenceMode": "ai_product_recreation",
                "referenceProvenance": "collected_exact_product_source",
            }],
        })

        image = cleaned["generatedImages"][0]
        self.assertEqual(image["referenceImageUrls"], [])
        self.assertEqual(image["sourceAssetMode"], "context_only")
        self.assertEqual(image["productIdentityMode"], "dosage_form_only")
        self.assertEqual(image["status"], "rejected_unverified_source_asset")
        self.assertTrue(image["requiresRegeneration"])

    def test_related_but_different_product_cannot_supply_visual_reference(self) -> None:
        identity = app.official_drug_visual_identity([
            {
                "collectionProvider": "MFDS DrugPrdtPrmsnInfoService07",
                "itemName": "포리부틴드라이시럽(트리메부틴)",
                "dosageForm": "시럽",
            },
            {
                "collectionProvider": "Naver Mobile VIEW",
                "title": "하미돈현탁액 복용법",
                "url": "https://m.blog.naver.com/example/456",
                "productReferenceImageUrl": "https://example.test/wrong-product.jpg",
            },
        ])

        self.assertEqual(identity["referenceImageUrls"], [])

    def test_dry_syrup_administration_uses_official_product_and_dosing_device(self) -> None:
        sources = [{
            "collectionProvider": "MFDS DrugPrdtPrmsnInfoService07",
            "itemName": "포리부틴드라이시럽",
            "dosageForm": "드라이시럽",
            "appearance": "흰색 내지 미황색의 분말을 현탁하여 복용하는 시럽제",
            "referenceImageUrl": "https://example.test/polybutine-dry-syrup.png",
            "itemSeq": "12345",
        }]
        content = (
            "## 아이 체중에 따른 용량 확인\n복용량은 체중과 처방에 따라 달라지므로 전용 도구로 계량한다.\n\n"
            "## 복용 전 확인\n약사에게 처방 용량과 사용법을 확인한다.\n\n"
            "## 보관 방법\n어린이 손이 닿지 않는 곳에 보관한다."
        )
        with patch.object(
            app,
            "official_product_reference_visual_context",
            return_value="흰색 플라스틱 약병과 파란색 캡, 제품 상자",
        ):
            prompts = app.build_official_drug_image_prompts(
                "포리부틴 드라이시럽",
                "포리부틴 드라이시럽 용량, 아이 체중에 따라 어떻게 달라질까?",
                content,
                3,
                sources,
            )

        action = next(item for item in prompts if item["scenePurpose"] == "administration_context")
        self.assertEqual(action["productIdentityMode"], "context_with_separate_product_asset")
        self.assertEqual(action["referenceImageUrls"], [])
        self.assertEqual(action["referenceMode"], "context_with_separate_product_asset")
        self.assertIn("별도의 식별 컷", action["prompt"])
        self.assertIn("의약품용 투약컵", action["prompt"])
        self.assertIn("주방용 계량컵", action["prompt"])

    def test_dry_syrup_prompt_contract_rejects_generic_measurement_scene(self) -> None:
        identity = {
            "dosageKind": "dry_syrup",
            "routeKind": "oral",
            "referenceAvailable": True,
        }
        issues = app.official_drug_image_plan_issues([{
            "scenePurpose": "administration_context",
            "prompt": "아이가 식탁에서 일반 유리 계량컵을 들고 있는 모습을 자연광 아래 보여준다. 음료병이 뒤에 있다.",
        }], identity)

        self.assertIn("oral_liquid_dosing_device_missing", issues)
        self.assertIn("oral_liquid_product_reference_missing", issues)

    def test_official_product_source_guides_generated_cover_without_card_composite(self) -> None:
        sources = [{
            "collectionProvider": "MFDS DrugPrdtPrmsnInfoService07",
            "itemName": "이소티논연질캡슐10밀리그램",
            "dosageForm": "연질캡슐",
            "appearance": "진한 노란색 유상 내용물을 담은 빨간 갈색의 달걀형 연질캡슐",
            "referenceImageUrl": "https://example.test/isotretinoin.png",
        }]
        with patch.object(
            app,
            "official_product_reference_visual_context",
            return_value="- 공식 제품 참조 이미지 분석 불가",
        ):
            result = app.build_representative_image_prompt(
                "이소티논",
                "이소티논연질캡슐10밀리그램, 허가정보로 확인하는 효능·사용법·주의사항",
                sources,
            )

        self.assertEqual(result["dosageKind"], "soft_capsule")
        self.assertEqual(result["routeKind"], "oral")
        self.assertEqual(result["productIdentityMode"], "verified_reference_scene")
        self.assertEqual(result["referenceAnalysisStatus"], "verified")
        self.assertEqual(result["referenceImageUrls"], ["https://example.test/isotretinoin.png"])
        self.assertEqual(result["referenceMode"], app.VERIFIED_REFERENCE_SCENE_MODE)
        self.assertEqual(result["sourceAssetMode"], "reference_asset")
        self.assertEqual(result["productionMode"], app.REFERENCE_GUIDED_PRODUCTION_MODE)
        self.assertEqual(result["scenePurpose"], "verified_product_editorial_cover")
        self.assertIn("작은 흰 카드", result["prompt"])
        self.assertNotIn("제품 외형의 절대 기준", result["prompt"])

    def test_oral_soft_capsule_plan_rejects_topical_and_ambiguous_scenes(self) -> None:
        identity = {
            "dosageKind": "soft_capsule",
            "routeKind": "oral",
        }
        issues = app.official_drug_image_plan_issues([
            {
                "scenePurpose": "dosage_form_identity",
                "prompt": "흰색 튜브에서 로션을 손등에 바르는 장면이다.",
            },
            {
                "scenePurpose": "contraindication_consultation",
                "prompt": "여성이 결과가 보이는 임신 테스트기 옆의 작은 알약을 살펴본다.",
            },
            {
                "scenePurpose": "side_effect_observation",
                "prompt": "거울 앞에서 입술에 립밤을 바르는 장면이다.",
            },
        ], identity)

        self.assertIn("oral_dosage_rendered_as_topical", issues)
        self.assertIn("soft_capsule_rendered_as_unspecified_pill", issues)
        self.assertIn("ambiguous_pregnancy_test_scene", issues)
        self.assertIn("unsupported_side_effect_treatment", issues)

    def test_oral_soft_capsule_fallback_uses_route_specific_scenes(self) -> None:
        sources = [{
            "collectionProvider": "MFDS DrugPrdtPrmsnInfoService07",
            "itemName": "이소티논연질캡슐10밀리그램",
            "dosageForm": "연질캡슐",
            "appearance": "진한 노란색 유상 내용물을 담은 빨간 갈색의 달걀형 연질캡슐",
        }]
        prompts = app.build_official_drug_image_prompts(
            "이소티논",
            "이소티논연질캡슐10밀리그램 허가정보",
            "## 성상과 제형\n빨간 갈색 연질캡슐이다.\n## 임신 관련 주의\n임신 중 복용해서는 안 된다.\n## 이상반응\n입술 건조가 나타날 수 있다.",
            3,
            sources,
        )
        corpus = " ".join(str(item.get("prompt") or "") for item in prompts)

        self.assertEqual(len(prompts), 3)
        self.assertEqual(
            [item["scenePurpose"] for item in prompts],
            ["dosage_form_identity", "administration_context", "contraindication_consultation"],
        )
        self.assertTrue(all(item["dosageKind"] == "soft_capsule" for item in prompts))
        self.assertIn("온전한 연질캡슐", prompts[0]["prompt"])
        self.assertIn("손만 보이게", prompts[1]["prompt"])
        self.assertIn("임신테스트기 결과", prompts[2]["prompt"])
        self.assertNotIn("욕실 거울", corpus)
        self.assertNotRegex(corpus, r"립밤을 바르|튜브에서|기름방울이 떨어")
        self.assertEqual(app.official_drug_prompt_contract_issues(prompts, app.official_drug_visual_identity(sources)), [])

    def test_oral_timing_article_uses_information_scene_not_generic_people(self) -> None:
        sources = [{
            "collectionProvider": "MFDS DrugPrdtPrmsnInfoService07",
            "itemName": "알프람정0.25밀리그램",
            "dosageForm": "정제",
            "appearance": "흰색의 타원형 정제",
        }]
        prompts = app.build_official_drug_image_prompts(
            "알프람정",
            "알프람정 효과, 언제부터 나타나고 얼마나 지속될까?",
            "## 성상과 제형\n흰색 정제이다.\n## 복용 방법\n처방에 따라 물과 함께 복용한다.\n## 효과 시간\n효과 발현과 지속시간에는 개인차가 있다.",
            3,
            sources,
        )
        corpus = " ".join(str(item.get("prompt") or "") for item in prompts)

        self.assertEqual(
            [item["scenePurpose"] for item in prompts],
            ["dosage_form_identity", "administration_context", "timing_overview"],
        )
        self.assertNotRegex(corpus, r"욕실 거울|책상에서 .*고민|식탁에서 .*잠시 확인")
        self.assertTrue(all(not app._official_drug_scene_archetype(item) for item in prompts))
        self.assertIn("아침빛에서 중앙의 맑은 낮빛", prompts[2]["prompt"])
        self.assertIn("빈 원·차트·게이지", prompts[2]["prompt"])
        self.assertNotIn("세 개의 빈 원형 구간", prompts[2]["prompt"])
        self.assertEqual(app.official_drug_prompt_contract_issues(prompts, app.official_drug_visual_identity(sources)), [])

    def test_mfds_short_tablet_form_and_family_sources_keep_exact_product_identity(self) -> None:
        sources = [
            {
                "collectionProvider": "MFDS DrbEasyDrugInfoService",
                "itemName": "타이레놀정500밀리그람(아세트아미노펜)",
                "dosageForm": "정",
                "referenceImageUrl": "https://example.test/tylenol-500.png",
                "referenceImagePageUrl": "https://example.test/tylenol-500",
            },
            {
                "collectionProvider": "MFDS DrugPrdtPrmsnInfoService07",
                "itemName": "타이레놀정500밀리그람(아세트아미노펜)",
                "dosageForm": "정",
                "appearance": "흰색의 장방형 필름코팅정제",
                "referenceImageUrl": "https://example.test/tylenol-500.png",
                "referenceImagePageUrl": "https://example.test/tylenol-500",
            },
            {
                "collectionProvider": "MFDS DrbEasyDrugInfoService",
                "itemName": "어린이타이레놀현탁액(아세트아미노펜)",
                "dosageForm": "현탁액",
                "referenceImageUrl": "https://example.test/child-suspension.png",
                "referenceImagePageUrl": "https://example.test/child-suspension",
            },
        ]

        identity = app.official_drug_visual_identity(sources, "타이레놀")
        prompts = app.build_official_drug_image_prompts(
            "타이레놀",
            "타이레놀 복용량 확인",
            "## 제형과 함량\n정제 성상을 확인합니다.\n"
            "## 복용 전 확인\n공식 복용법을 확인합니다.\n"
            "## 중복 복용 주의\n다른 약과 중복되지 않는지 확인합니다.",
            3,
            sources,
        )

        self.assertEqual(identity["dosageKind"], "tablet")
        self.assertEqual(identity["routeKind"], "oral")
        self.assertEqual(identity["appearance"], "흰색의 장방형 필름코팅정제")
        self.assertEqual(identity["referenceImageUrls"], ["https://example.test/tylenol-500.png"])
        self.assertNotIn("https://example.test/child-suspension.png", identity["referenceImageUrls"])
        self.assertEqual(
            [item["scenePurpose"] for item in prompts],
            ["dosage_form_identity", "administration_context", "warning_checklist"],
        )
        self.assertTrue(all(item["dosageKind"] == "tablet" for item in prompts))

    def test_topical_timing_article_uses_morning_evening_scene_instead_of_generic_warning_props(self) -> None:
        sources = [{
            "collectionProvider": "MFDS DrugPrdtPrmsnInfoService07",
            "itemName": "세비타비겔(니코틴산아미드)",
            "dosageForm": "겔",
            "appearance": "무색 투명한 겔",
        }]
        prompts = app.build_official_drug_image_prompts(
            "세비타비겔",
            "세비타비겔 사용법, 아침 저녁 중 언제 바르는 게 좋을까?",
            "## 제형\n무색 투명한 겔입니다.\n## 사용 전 준비\n손을 씻습니다.\n## 사용 시점\n설명서와 생활 루틴을 확인합니다.",
            3,
            sources,
        )

        self.assertEqual([item["scenePurpose"] for item in prompts], [
            "dosage_form_identity", "preparation_before_use", "timing_overview",
        ])
        self.assertIn("아침 햇빛", prompts[2]["prompt"])
        self.assertIn("저녁 조명", prompts[2]["prompt"])
        self.assertNotIn("보호 안경", prompts[2]["prompt"])
        self.assertNotIn("공식 자료에서 확인한 제품 단서", prompts[2]["prompt"])
        self.assertEqual(prompts[2]["requiredObjects"][0], "아침 창가 빛")

    def test_topical_image_intents_bind_to_matching_unique_headings_before_positional_fallback(self) -> None:
        sources = [{
            "collectionProvider": "MFDS DrugPrdtPrmsnInfoService07",
            "itemName": "세비타비겔(니코틴산아미드)",
            "dosageForm": "겔",
            "appearance": "무색 투명한 겔",
        }]
        prompts = app.build_official_drug_image_prompts(
            "세비타비겔",
            "세비타비겔 사용법, 아침 저녁 중 언제 바르는 게 좋을까?",
            (
                "## 아침 사용, 기초 화장품 순서 어디에 끼나\n아침 순서를 확인합니다.\n"
                "## 저녁 사용, 회복을 돕는 방법\n저녁 세안 후 준비합니다.\n"
                "## 세비타비겔과 함께 쓰면 좋은 제품 조합\n제품 조합 전 허가 제형을 확인합니다.\n"
                "## 사용 전후 주의할 점\n점막 접촉을 피합니다."
            ),
            3,
            sources,
        )

        by_purpose = {item["scenePurpose"]: item["section"] for item in prompts}
        self.assertEqual(by_purpose["timing_overview"], "아침 사용, 기초 화장품 순서 어디에 끼나")
        self.assertEqual(by_purpose["preparation_before_use"], "저녁 사용, 회복을 돕는 방법")
        self.assertEqual(by_purpose["dosage_form_identity"], "세비타비겔과 함께 쓰면 좋은 제품 조합")
        self.assertEqual(len(set(by_purpose.values())), 3)

    def test_image_manifest_matrix_covers_every_supported_product_form_with_four_slots(self) -> None:
        drug_cases = [
            ("정제 제품", "정제", "흰색 원형 정제", "tablet"),
            ("캡슐 제품", "경질캡슐", "청색 경질캡슐", "hard_capsule"),
            ("크림 제품", "크림", "흰색 크림", "cream"),
            ("연고 제품", "연고", "백색 연고", "ointment"),
            ("액상 제품", "시럽", "무색 시럽", "syrup"),
        ]
        for keyword, dosage_form, appearance, expected_type in drug_cases:
            with self.subTest(product_type=expected_type):
                sources = [{
                    "collectionProvider": "MFDS DrugPrdtPrmsnInfoService07",
                    "itemName": keyword,
                    "dosageForm": dosage_form,
                    "appearance": appearance,
                }]
                prompts = app.build_deterministic_image_prompt_contract(
                    keyword,
                    ["제형", "사용법", "주의사항"],
                    f"{keyword} 사용 전 확인",
                    "## 제형\n공식 제형을 확인합니다.\n## 사용법\n설명서를 확인합니다.\n## 주의사항\n전문가에게 확인합니다.",
                    3,
                    sources,
                )
                manifest = app.build_image_manifest_revision(
                    article_id=f"matrix-{expected_type}",
                    document_revision_id="doc",
                    identity_set=app.build_product_identity_set(keyword, f"{keyword} 사용 전 확인", sources),
                    prompts=prompts,
                    assets=[],
                    required_body_count=3,
                )
                self.assertEqual(len(prompts), 4)
                self.assertEqual(prompts[0]["role"], app.REPRESENTATIVE_IMAGE_ROLE)
                self.assertFalse(prompts[0].get("textFree"))
                self.assertTrue(prompts[0].get("allowText"))
                self.assertTrue(all(item.get("textFree") is True for item in prompts[1:]))
                self.assertTrue(all(item.get("dosageKind") == expected_type for item in prompts[1:]))
                self.assertEqual(len(manifest["slots"]), 4)
                self.assertEqual(manifest["coveragePolicy"]["requiredBodyCount"], 3)

        cosmetic_prompts = app.build_deterministic_image_prompt_contract(
            "제로이드 선크림",
            ["제품 특징", "사용법", "세정"],
            "제로이드 선크림 세정과 사용법",
            "## 제품 특징\n선크림 유형을 확인합니다.\n## 사용법\n사용 순서를 확인합니다.\n## 세정\n세정 방법을 확인합니다.",
            3,
            [],
        )
        self.assertEqual(len(cosmetic_prompts), 4)
        self.assertEqual(cosmetic_prompts[0]["scenePurpose"], "personal_care_product_illustration_cover")
        self.assertFalse(cosmetic_prompts[0].get("textFree"))
        self.assertTrue(all(item.get("textFree") is True for item in cosmetic_prompts[1:]))

    def test_official_drug_plan_rejects_generic_people_pattern(self) -> None:
        identity = {"dosageKind": "tablet", "routeKind": "oral"}
        issues = app.official_drug_image_plan_issues([
            {
                "scenePurpose": "dosage_form_identity",
                "prompt": "밝은 약국 트레이 위에 흰색 타원형 정제를 보여주는 제형 확인 장면이다.",
            },
            {
                "scenePurpose": "professional_review",
                "prompt": "성인이 약사와 상담 테이블에서 약 복용에 대해 확인하는 장면이다.",
            },
            {
                "scenePurpose": "side_effect_observation",
                "prompt": "성인이 욕실 거울 앞에서 상태를 확인한 뒤 책상에서 복용 여부를 고민하는 장면이다.",
            },
        ], identity)

        self.assertIn("generic_desk_contemplation", issues)
        self.assertIn("too_many_full_person_scenes", issues)
        self.assertIn("insufficient_information_scenes", issues)

    def test_topical_solution_cover_is_dosage_form_guide_not_fake_cosmetic_product(self) -> None:
        result = app.build_representative_image_prompt(
            "크레오신티외용액1%",
            "크레오신티외용액1%, 허가정보로 확인하는 효능·사용법·주의사항",
            [{
                "collectionProvider": "MFDS DrugPrdtPrmsnInfoService07",
                "itemName": "크레오신티외용액1%",
                "dosageForm": "액",
                "appearance": "반투명 처리된 유리병에 담은 무색의 외용액",
            }],
        )

        self.assertEqual(result["productIdentityMode"], "dosage_form_only")
        self.assertEqual(result["dosageKind"], "topical_solution")
        self.assertEqual(result["scenePurpose"], "dosage_form_guide_cover")
        self.assertIn("실제 제품 사진이 아니라", result["prompt"])
        self.assertIn("화장품 광고처럼 인물이 제품을 얼굴에 바르", result["prompt"])
        self.assertIn("인물·얼굴·팔·손·주사기·주삿바늘", result["prompt"])
        self.assertNotIn("소량의 크림", result["prompt"])

    def test_official_topical_solution_fallback_never_uses_cream_or_tube_scenes(self) -> None:
        sources = [{
            "collectionProvider": "MFDS DrugPrdtPrmsnInfoService07",
            "itemName": "크레오신티외용액1%",
            "dosageForm": "액",
            "appearance": "반투명 처리된 유리병에 담은 알코올 냄새가 나는 무색의 외용액",
        }]
        prompts = app.build_official_drug_image_prompts(
            "크레오신티외용액1%",
            "크레오신티외용액1% 허가정보",
            "## 성상과 제형\n무색의 외용액이다.\n## 사용법\n환부를 깨끗이 한다.\n## 주의사항\n눈과 점막에 닿지 않게 한다.",
            3,
            sources,
        )
        corpus = " ".join(str(item.get("prompt") or "") for item in prompts)

        self.assertEqual(len(prompts), 3)
        self.assertTrue(all(item["dosageKind"] == "topical_solution" for item in prompts))
        self.assertEqual(len({item["scenePurpose"] for item in prompts}), 3)
        self.assertNotRegex(corpus, r"소량의 크림|외용 크림 용기|24시간|자외선 차단")
        self.assertIn("공식 자료에서 확인한 제품 단서", prompts[0]["prompt"])
        self.assertNotIn("공식 자료에서 확인한 제품 단서", prompts[1]["prompt"])
        self.assertNotIn("공식 자료에서 확인한 제품 단서", prompts[2]["prompt"])
        self.assertIn("종이·안내문·책·휴대전화·화면", prompts[1]["prompt"])
        self.assertIn("제품 용기·약·튜브·펌프병", prompts[1]["prompt"])
        self.assertIn("제품 용기·약 포장", prompts[2]["prompt"])
        self.assertEqual(app.official_drug_image_plan_issues(prompts, app.official_drug_visual_identity(sources)), [])

    def test_topical_preparation_scene_never_redraws_a_product_package(self) -> None:
        item = {
            "scenePurpose": "preparation_before_use",
            "prompt": "깨끗한 손으로 사용 전 준비를 확인한다.",
        }
        identity = {
            "productName": "제로이드MD 크림",
            "dosageKind": "cream",
            "dosageLabel": "크림",
            "routeKind": "topical",
            "containerType": "tube",
            "referenceImageUrls": ["https://example.test/zeroid-md.jpg"],
            "referenceImagePageUrls": ["https://example.test/zeroid-md"],
        }

        app.attach_official_drug_scene_reference(item, identity)

        self.assertEqual(item["referenceMode"], "context_without_product")
        self.assertEqual(item["productIdentityMode"], "context_without_product")
        self.assertEqual(item["referenceImageUrls"], [])
        self.assertIn("AI가 제품 포장·라벨·로고를 새로 그리지 않으며", item["prompt"])

    def test_official_drug_image_plan_rejects_dosage_mismatch_and_repeated_product_hero(self) -> None:
        identity = {
            "dosageKind": "topical_solution",
            "containerType": "glass_bottle",
        }
        issues = app.official_drug_image_plan_issues([
            {"scenePurpose": "dosage_form_identity", "prompt": "튜브에서 크림을 덜어낸 제품 단독 목업"},
            {"scenePurpose": "dosage_form_identity", "prompt": "유리병 정물 용기 클로즈업"},
        ], identity)

        self.assertIn("topical_solution_rendered_as_semisolid", issues)
        self.assertIn("duplicate_scene_purpose", issues)
        self.assertIn("repeated_product_hero", issues)

    def test_medical_draft_uses_evidence_repair_without_mfds_source(self) -> None:
        self.assertTrue(app.should_repair_draft_evidence(
            "두통 치료 전 확인사항",
            "정보형",
            "두통 치료 효과와 복용 시 주의사항을 정리합니다.",
            [{"type": "official", "official": True, "collectionProvider": "KDCA"}],
        ))

    def test_medical_research_without_usable_evidence_stops_before_generation(self) -> None:
        blockers = app.research_generation_blockers(
            "아세트아미노펜 복용 전 확인사항",
            "정보형",
            app.fallback_sources("아세트아미노펜 복용 전 확인사항"),
        )
        self.assertIn("의약품 공식 근거를 확보하지 못했습니다", blockers)
        self.assertIn(
            "의약품 공식 근거를 확보하지 못했습니다",
            app.research_generation_blockers("타이레놀정", "정보형", []),
        )

    def test_ymyl_draft_without_claim_contract_stops_before_image_generation(self) -> None:
        draft = {
            "keyword": "타이레놀",
            "intent": "정보형",
            "title": "타이레놀 복용량 확인",
            "content": "## 복용량\n복용량과 주의사항을 확인합니다.",
            "annotatedContent": "## 복용량\n복용량과 주의사항을 확인합니다.",
            "claimSpecs": [],
            "sources": [{
                "type": "official", "official": True,
                "collectionProvider": "MFDS DrbEasyDrugInfoService",
                "title": "식약처 e약은요", "url": "https://example.test/tylenol",
                "summary": "복용법과 주의사항", "excerpt": "복용법과 주의사항",
            }],
        }

        blockers = app.draft_evidence_generation_blockers(draft)

        self.assertIn("고위험 원고의 ClaimSpec 근거 계약이 생성되지 않았습니다", blockers)

    def test_general_summer_health_keeps_source_review_without_claim_contract(self) -> None:
        draft = {
            "keyword": "여름철 건강",
            "intent": "정보형",
            "title": "여름철 건강수칙, 에어컨과 선풍기 중 더 나은 선택은?",
            "content": (
                "## 냉방 원리 차이\n"
                "에어컨은 실내 온도를 조절하고 선풍기는 공기 흐름을 만드는 데 활용됩니다.\n\n"
                "## 사용 시 확인\n"
                "건조함과 환기 상태를 확인하고 자신의 수면 환경에 맞춰 선택하세요."
            ),
            "annotatedContent": (
                "## 냉방 원리 차이\n"
                "에어컨은 실내 온도를 조절하고 선풍기는 공기 흐름을 만드는 데 활용됩니다.\n\n"
                "## 사용 시 확인\n"
                "건조함과 환기 상태를 확인하고 자신의 수면 환경에 맞춰 선택하세요."
            ),
            "claimSpecs": [],
            "sources": [{
                "type": "official", "official": True,
                "collectionProvider": "KDCA",
                "title": "질병관리청 건강정보",
                "url": "https://health.kdca.go.kr/",
                "summary": "여름철 건강수칙과 실내 환경 관리 정보를 안내합니다.",
                "excerpt": "여름철 건강수칙과 실내 환경 관리 정보를 안내합니다.",
            }],
        }

        self.assertTrue(app.is_ymyl_topic(
            draft["keyword"], draft["intent"], draft["content"],
        ))
        self.assertFalse(app.requires_explicit_claim_contract(draft))
        self.assertEqual(app.research_generation_blockers(
            draft["keyword"], draft["intent"], draft["sources"],
        ), [])
        self.assertEqual(app.ymyl_claim_contract_blockers(draft), [])
        self.assertEqual(app.draft_evidence_generation_blockers(draft), [])

    def test_ymyl_claim_contract_guard_allows_linked_specs(self) -> None:
        draft = {
            "keyword": "타이레놀",
            "intent": "정보형",
            "content": "복용법을 공식 자료에서 확인합니다.",
            "annotatedContent": "복용법을 공식 자료에서 확인합니다. 〔C:clm_tylenol〕",
            "claimSpecs": [{"claimId": "clm_tylenol"}],
            "sources": [{
                "type": "official", "official": True,
                "collectionProvider": "MFDS DrbEasyDrugInfoService",
                "summary": "공식 복용법", "excerpt": "공식 복용법",
            }],
        }

        self.assertEqual(app.ymyl_claim_contract_blockers(draft), [])

    def test_image_regeneration_preflights_claim_contract_before_paid_call(self) -> None:
        source = inspect.getsource(app.regenerate_draft_images)

        self.assertLess(
            source.index("ymyl_claim_contract_blockers(draft)"),
            source.index("generate_image_assets"),
        )

    def test_tistory_missing_claim_markers_are_restored_from_claim_specs(self) -> None:
        content = (
            "도입 문단입니다.\n\n또 다른 도입 문단입니다.\n\n"
            "## 복용 전 살펴볼 점\n\n공복을 피하고 정해진 간격을 확인하는 것이 중요합니다.\n\n"
            "## 함께 보면 좋은 글\n\n관련 글을 확인합니다."
        )
        repaired, reasons = app.restore_missing_claim_markers_from_specs(
            content,
            ["clm_meal", "clm_interval"],
            [
                {"claimId": "clm_meal", "canonicalStatement": "공복을 피해 복용합니다."},
                {"claimId": "clm_interval", "canonicalStatement": "복용 간격은 4시간 이상으로 합니다."},
            ],
        )
        self.assertIn("〔C:clm_meal〕", repaired)
        self.assertIn("〔C:clm_interval〕", repaired)
        self.assertIn("missing_claim_marker_rebound_to_existing_paragraph", reasons)
        self.assertIn("missing_claim_block_regenerated_from_spec", reasons)
        self.assertLess(repaired.index("공식 자료에서 다시 확인할 점"), repaired.index("함께 보면 좋은 글"))

    def test_long_mfds_safety_claim_keeps_canonical_evidence_but_uses_public_summary(self) -> None:
        canonical = (
            "1) 중증 간장애 또는 신장장애 환자 2) 소화성궤양 또는 출혈 소인이 있는 환자 "
            "3) 기관지천식 또는 알레르기 병력이 있는 사람 4) 임부 또는 수유부와 고령자 "
            "5) 와르파린이나 항우울제를 복용 중이거나 알코올을 복용한 사람 "
            "6) 복용 후 호흡곤란, 얼굴부기, 입술부종, 두드러기, 위장출혈, 황달, "
            "스티븐스-존슨 증후군과 수포가 나타나는 경우 즉시 복용을 중단한다. "
        ) * 3
        spec = {
            "claimId": "clm_longwarn",
            "claimType": "side_effect",
            "canonicalStatement": canonical,
        }

        summary = app.public_claim_statement(spec)

        self.assertEqual(spec["canonicalStatement"], canonical)
        self.assertLess(len(summary), 500)
        self.assertNotIn("1)", summary)
        self.assertEqual(summary.count("."), 1)
        self.assertIn("간·신장·심장", summary)
        self.assertIn("의사·약사", summary)
        self.assertIn("식약처 공식 제품 설명서", summary)

    def test_raw_mfds_label_dump_is_compacted_without_dropping_claim_marker(self) -> None:
        canonical = (
            "1) 간장애 또는 신장장애 환자 2) 소화성궤양이나 출혈이 있는 환자 "
            "3) 알레르기나 기관지천식 병력이 있는 사람 4) 임부, 수유부 또는 고령자 "
            "5) 복용 후 호흡곤란, 얼굴부기, 입술부종, 두드러기 또는 황달이 나타난 경우 "
        ) * 5
        spec = {
            "claimId": "clm_rawlabel",
            "claimType": "side_effect",
            "canonicalStatement": canonical,
        }
        annotated = f"## 복용 전 확인\n\n{canonical} 〔C:clm_rawlabel〕\n\n## 함께 보면 좋은 글\n\n관련 글"

        compacted, reasons = app.compact_long_public_claim_blocks(annotated, [spec])

        self.assertIn("raw_official_claim_compacted_for_publication", reasons)
        self.assertIn("〔C:clm_rawlabel〕", compacted)
        self.assertNotIn(canonical[:100], compacted)
        self.assertLess(len(app.strip_claim_markers(compacted)), 600)
        self.assertIn("## 함께 보면 좋은 글", compacted)

    def test_missing_long_claim_restore_uses_public_summary_not_raw_label(self) -> None:
        canonical = (
            "1) 간장애 환자 2) 신장장애 환자 3) 소화성궤양 환자 4) 출혈 소인이 있는 환자 "
            "5) 임부 또는 수유부 6) 와르파린을 복용 중인 사람 7) 호흡곤란이나 얼굴부기가 나타난 경우 "
        ) * 4
        repaired, reasons = app.restore_missing_claim_markers_from_specs(
            "도입 문단입니다.\n\n## 확인할 점\n\n현재 상태를 먼저 확인합니다.",
            ["clm_longrestore"],
            [{
                "claimId": "clm_longrestore",
                "claimType": "side_effect",
                "canonicalStatement": canonical,
            }],
        )

        self.assertIn("missing_claim_block_regenerated_from_spec", reasons)
        self.assertIn("〔C:clm_longrestore〕", repaired)
        self.assertNotIn(canonical[:100], repaired)
        self.assertIn("식약처 공식 제품 설명서", repaired)

    def test_tistory_rewrite_uses_deterministic_claim_restore_before_failure(self) -> None:
        source = inspect.getsource(app.request_tistory_platform_rewrite)
        restore = source.index("restore_missing_claim_markers_from_specs")
        failure = source.index("tistory_independent_rewrite_missing_claim_ids", restore)
        self.assertLess(restore, failure)

    def test_short_tistory_is_expanded_only_from_claim_specs_before_auxiliary_sections(self) -> None:
        content = "도입 문단입니다.\n\n## 핵심 확인\n\n짧은 본문입니다.\n\n## 함께 보면 좋은 글\n\n관련 글입니다."
        specs = [
            {"claimId": f"clm_{index}", "canonicalStatement": f"공식 허가자료에서 확인되는 안전 확인 문장 {index}입니다."}
            for index in range(1, 8)
        ]
        expanded, reasons = app.expand_short_tistory_from_claim_specs(content, specs, 260)
        self.assertGreaterEqual(app.markdown_visible_char_count(app.strip_claim_markers(expanded)), 260)
        self.assertIn("short_tistory_regenerated_from_claim_specs", reasons)
        self.assertIn("〔C:clm_1〕", expanded)
        self.assertLess(expanded.index("공식 자료를 기준으로 확인하는 순서"), expanded.index("함께 보면 좋은 글"))

    def test_image_regeneration_rebases_ready_manifest_after_document_finalize(self) -> None:
        source = inspect.getsource(app.regenerate_draft_images)

        carry_candidate = source.index('draft["imageManifest"] = candidate_manifest')
        finalize_document = source.index("draft, parent_bundle = finalize_naver_draft", carry_candidate)
        rebase_manifest = source.index("build_final_document_image_manifest", finalize_document)
        persist_document = source.index('_persist_v3_revision(draft_id, draft, parent_bundle, "naver"', rebase_manifest)
        activate_manifest = source.index("activate_ready_manifest_from_lineage", persist_document)
        self.assertLess(carry_candidate, finalize_document)
        self.assertLess(finalize_document, rebase_manifest)
        self.assertLess(rebase_manifest, persist_document)
        self.assertLess(persist_document, activate_manifest)
        recompile_parent = source.index("# Recompile the parent after activation", activate_manifest)
        self.assertLess(activate_manifest, recompile_parent)

    def test_content_image_sections_ignore_faq_child_questions(self) -> None:
        content = (
            "## 제형과 함량\n정제 제형을 확인합니다.\n\n"
            "## 복용 전 확인\n복용 간격을 확인합니다.\n\n"
            "## 과량 복용 대처\n즉시 전문가에게 확인합니다.\n\n"
            "## FAQ\n### Q1. 언제 먹나요?\n공식 사용법을 확인합니다.\n"
            "### Q2. 통증이 계속되면요?\n진료가 필요할 수 있습니다."
        )

        sections = app._content_image_sections("타이레놀", "복용량 확인", [], content)

        self.assertEqual(
            [item["heading"] for item in sections],
            ["제형과 함량", "복용 전 확인", "과량 복용 대처"],
        )

    def test_zeroid_sunscreen_does_not_require_medicine_evidence(self) -> None:
        keyword = "제로이드 선크림"
        title = "제로이드 선크림 이지워시, 클렌징 없이 지워도 될까?"
        with patch.object(app, "collect_mfds_drug_sources") as collect:
            sources = app.ensure_official_drug_sources(keyword, title, [])

        self.assertEqual(sources, [])
        collect.assert_not_called()
        self.assertNotIn(
            "의약품 공식 근거를 확보하지 못했습니다",
            app.research_generation_blockers(keyword, "정보형", []),
        )

        cover = app.build_representative_image_prompt(keyword, title, [])
        self.assertEqual(cover["scenePurpose"], "personal_care_product_illustration_cover")
        self.assertIn("선크림용 튜브 또는 용기", cover["prompt"])
        self.assertIn("크림을 짜 놓은 스와치", cover["prompt"])
        self.assertNotIn("비브랜드 제형 텍스처 스와치", cover["prompt"])
        self.assertIn("cream smear as dominant subject", cover["negativePrompt"])
        self.assertNotIn("blank generic tube", cover["negativePrompt"])
        self.assertIn("오른쪽 35~45%", cover["prompt"])
        self.assertIn("선크림 튜브 1개", cover["requiredObjects"][0])
        self.assertIn("shield as dominant subject", cover["negativePrompt"])
        self.assertEqual(cover["dominantSubjectEn"], "large unbranded sunscreen tube illustration")

    def test_ambiguous_topical_form_requires_mfds_match_before_drug_block(self) -> None:
        keyword = "애크논 크림"
        with patch.object(app, "collect_mfds_drug_sources", return_value=([], {})) as collect:
            self.assertEqual(app.ensure_official_drug_sources(keyword, "사용 전 확인", []), [])
        collect.assert_called_once()
        self.assertNotIn(
            "의약품 공식 근거를 확보하지 못했습니다",
            app.research_generation_blockers(keyword, "정보형", []),
        )

        mfds_source = {
            "collectionProvider": "MFDS DrugPrdtPrmsnInfoService07",
            "type": "official",
            "official": True,
        }
        self.assertIn(
            "의약품 공식 근거를 확보하지 못했습니다",
            app.research_generation_blockers(keyword, "정보형", [mfds_source]),
        )

    def test_platform_final_validation_precedes_image_generation_in_pipeline(self) -> None:
        source = inspect.getsource(app.run_keyword_pipeline)

        self.assertLess(
            source.index('generate_platform_variant(draft, "tistory", regenerate=True)'),
            source.index("generate_image_assets"),
        )
        self.assertLess(
            source.index("finalize_naver_draft("),
            source.index("generate_image_assets"),
        )
        self.assertLess(
            source.index("tistory_preparation_error and ("),
            source.index("generate_image_assets"),
        )

    def test_manifest_placement_failure_is_not_a_complete_platform_package(self) -> None:
        source = inspect.getsource(app.run_keyword_pipeline)

        self.assertIn('readiness_state in {"ready", "human_hold"}', source)
        self.assertIn('manifest_readiness.get("placementFailureSlotIds")', source)

    def test_claim_contract_failures_are_review_holds_not_persistence_failures(self) -> None:
        bundle = {
            "qualityGateV2": {
                "hardFailures": [
                    {"code": "block_numeric_value_outside_claim_spec"},
                    {"code": "high_risk_block_without_claim_id"},
                    {"code": "table_numeric_cell_without_evidence"},
                ],
            },
        }

        self.assertEqual(
            app.final_contract_blockers(bundle),
            [
                "block_numeric_value_outside_claim_spec",
                "high_risk_block_without_claim_id",
                "table_numeric_cell_without_evidence",
            ],
        )
        self.assertEqual(app.fatal_final_contract_blockers(bundle), [])

    def test_draft_save_rebuilds_manifest_against_final_document_before_persistence(self) -> None:
        source = inspect.getsource(app.save_draft_record)
        rebuild = source.index("build_final_document_image_manifest(")
        article_persist = source.index('_persist_v3_revision(str(saved["id"])')
        self.assertLess(rebuild, article_persist)
        helper_source = inspect.getsource(app.build_final_document_image_manifest)
        self.assertIn('document_revision_id=str(bundle.get("revisionHash")', helper_source)
        self.assertIn('JOB_STORE.persist_image_revision(str(saved["id"])', source)

    def test_draft_save_never_discards_parent_for_platform_repair_after_images(self) -> None:
        source = inspect.getsource(app.save_draft_record)
        self.assertIn("allow_focused_expansion=False", source)
        self.assertIn('saved.setdefault("platformPreparationErrors", {})', source)
        self.assertIn("Never\n            # discard the approved parent draft or its paid image assets", source)

    def test_structural_final_contract_failure_still_blocks_persistence(self) -> None:
        bundle = {
            "qualityGateV2": {
                "hardFailures": [
                    {"code": "faq_answer_missing"},
                    {"code": "high_risk_block_without_claim_id"},
                ],
            },
        }

        self.assertEqual(app.fatal_final_contract_blockers(bundle), ["faq_answer_missing"])

    def test_source_review_warning_is_localized_and_deduplicated(self) -> None:
        draft = {}
        blockers = ["block_numeric_value_outside_claim_spec"]

        app.append_source_review_warning(draft, "naver", blockers)
        app.append_source_review_warning(draft, "naver", blockers)

        self.assertEqual(
            draft["sourceReviewWarning"],
            "네이버 근거 검토 필요: block_numeric_value_outside_claim_spec",
        )

    def test_tistory_failure_is_checkpointed_without_discarding_valid_naver(self) -> None:
        source = inspect.getsource(app.run_keyword_pipeline)

        self.assertLess(
            source.index('"naver_final_evidence"'),
            source.index('generate_platform_variant(draft, "tistory", regenerate=True)'),
        )
        self.assertIn('"tistory_failed"', source)
        self.assertIn("네이버 원고와 이미지는 계속 준비합니다", source)
        self.assertNotIn(
            "티스토리 최종 원고를 검증하지 못해 이미지 생성과 저장을 중단했습니다",
            source,
        )

    def test_platform_warning_is_resolved_by_editorial_approval(self) -> None:
        review = {
            "decision": "approved",
            "approvedRevisionHash": "revision-1",
            "reviewTypes": ["editorial"],
        }
        bundle = {
            "revisionHash": "revision-1",
            "qualityGateV2": {
                "state": "manual_hold",
                "hardFailures": [],
                "manualHolds": [],
                "review": review,
                "revisionHash": "revision-1",
            },
        }
        merged = app._merge_platform_audit_gate(
            {"platformIndependenceAudit": {"failures": [], "warnings": ["platform_body_similarity_high"]}},
            bundle,
            review,
        )

        self.assertEqual(merged["qualityGateV2"]["state"], "publish_ready")
        self.assertEqual(merged["qualityGateV2"]["manualHolds"], [])

    def test_mobile_layout_reclaims_sidebar_width_and_keeps_navigation_reachable(self) -> None:
        css = (app.ROOT / "static" / "local.css").read_text(encoding="utf-8")

        self.assertIn(".dashboard-stats { display: grid;", css)
        self.assertIn("inset: auto 0 0;", css)
        self.assertIn("height: calc(68px + env(safe-area-inset-bottom));", css)
        self.assertIn("height: calc(100dvh - 68px - env(safe-area-inset-bottom));", css)
        self.assertIn(".data-table { min-width: 620px; table-layout: auto; }", css)
        self.assertIn("text-align: left;", css)

    def test_server_naver_worker_requires_ai_disclosure_and_representative_selection(self) -> None:
        worker = (app.ROOT / "scripts" / "server-browser-worker.mjs").read_text(encoding="utf-8")

        self.assertIn("ensureNaverAiDisclosure(page, imageId)", worker)
        self.assertIn("ensureNaverRepresentative(page, imageId)", worker)
        self.assertIn("removeNaverRelatedLinkUrls(page, relatedUrls, initialCardCount)", worker)
        self.assertIn("await focusNaverDocumentEnd(page)", worker)
        self.assertIn("await verifyNaverRelatedLinkLayout(", worker)
        self.assertIn("block.kind === 'editorial_note'", worker)
        self.assertIn(".replace(/[\\u200B-\\u200D\\uFEFF]/g, '')", worker)
        self.assertIn("'.se-component.se-oglink'", worker)
        self.assertIn("document.querySelectorAll('.se-text-paragraph')", worker)
        self.assertIn("selects the complete linked URL on a double click", worker)
        self.assertIn("page.mouse.dblclick(clickPoint.x, clickPoint.y", worker)
        self.assertIn("backspaceCount < 3", worker)
        self.assertIn("the next Backspace only reaches the adjacent preview card", worker)
        self.assertNotIn("throw new Error(`네이버 관련 글 URL 삭제 중 카드 보존에 실패했습니다.", worker)
        self.assertNotIn("const roots = [...fallbackEditables, ...paragraphs]", worker)
        self.assertIn("range.selectNodeContents(paragraph)", worker)
        self.assertIn("!element.closest('.se-component.se-oglink')", worker)
        self.assertIn("canonicalTargets.some((target) => text.includes(target))", worker)
        self.assertIn("네이버 관련 글 원문 URL 정리에 실패했습니다.", worker)
        self.assertIn("네이버 건강 안내문 독립 문단 확인에 실패했습니다.", worker)
        self.assertIn("네이버 건강 안내문이 관련 글 카드 아래에 배치되지 않았습니다.", worker)
        self.assertIn("네이버 AI 활용 설정을 확인하지 못했습니다", worker)
        self.assertIn("네이버 대표 이미지 지정을 확인하지 못했습니다", worker)
        self.assertIn("AI 활용 ${result.aiDisclosures || 0}/${result.expectedAiDisclosures || 0}", worker)
        self.assertIn("대표사진 ${result.representativeSelected ? '확인' : '없음'}", worker)

    def test_server_tistory_worker_selects_and_verifies_representative_image(self) -> None:
        worker = (app.ROOT / "scripts" / "server-browser-worker.mjs").read_text(encoding="utf-8")

        self.assertIn("await ensureTistoryRepresentative(page)", worker)
        self.assertIn(".mce-represent-image-btn", worker)
        self.assertIn("_getkRepresentationImageUrl", worker)
        self.assertIn("티스토리 대표 이미지 지정을 확인하지 못했습니다.", worker)
        self.assertIn("대표사진 ${result.representativeSelected ? '확인' : '없음'}", worker)

    def test_representative_regeneration_refreshes_prompt_and_representative_id(self) -> None:
        draft = {
            "id": "draft-cover",
            "keyword": "피나스테리드",
            "title": "피나스테리드와 두타스테리드, 어떤 차이가 내 선택을 바꿀까",
            "content": "## 선택 기준\n\n본문입니다.",
            "generatedImages": [{
                "id": "old-cover",
                "role": "representative",
                "assetRole": "representative",
                "section": "대표 이미지",
                "sectionId": "",
                "order": 0,
                "prompt": "오래된 단순 카드",
            }],
            "imagePrompts": [{
                "role": "representative",
                "assetRole": "representative",
                "section": "대표 이미지",
                "sectionId": "",
                "prompt": "오래된 단순 카드",
            }],
            "representativeAssetId": "old-cover",
        }
        generated = {
            "id": "new-cover",
            "status": "generated",
            "role": "representative",
            "assetRole": "representative",
            "section": "대표 이미지",
            "sectionId": "",
        }
        with patch.object(app, "read_json", return_value=[draft]), patch.object(
            app, "generate_image_asset", return_value=generated
        ), patch.object(app, "save_draft_record", side_effect=lambda item: item):
            with patch.object(app.JOB_STORE, "active_image_revision", return_value={"manifestRevisionId": "active", "pointerVersion": 1, "slots": []}), patch.object(
                app.JOB_STORE, "persist_image_revision", return_value="repair"
            ), patch.object(app.JOB_STORE, "article_bundle", return_value={"revisionHash": "doc"}):
                result = app.update_draft_image({
                    "draftId": "draft-cover",
                    "imageId": "old-cover",
                    "action": "regenerate",
                })

        self.assertEqual(result["post"]["representativeAssetId"], "new-cover")
        self.assertEqual(result["post"]["generatedImages"][0]["id"], "new-cover")
        self.assertEqual(
            result["post"]["imagePrompts"][0]["coverText"]["headline"],
            "피나스테리드 vs 두타스테리드",
        )
        self.assertIn("큰 제목 ‘피나스테리드 vs 두타스테리드’", result["post"]["imagePrompts"][0]["prompt"])
        self.assertEqual(
            result["post"]["imagePrompts"][0]["renderer"],
            app.REFERENCE_EDITORIAL_COVER_RENDERER,
        )

    def test_body_image_regeneration_keeps_prompt_payload_after_reference_attachment(self) -> None:
        draft = {
            "id": "draft-body",
            "keyword": "포리부틴 드라이시럽",
            "title": "포리부틴 드라이시럽 복용 전 확인",
            "content": "## 용량 확인\n\n전용 투약도구로 계량합니다.",
            "sources": [{
                "collectionProvider": "MFDS DrugPrdtPrmsnInfoService07",
                "itemName": "포리부틴드라이시럽",
                "dosageForm": "드라이시럽",
                "referenceImageUrl": "https://example.test/polybutine.png",
            }],
            "generatedImages": [{
                "id": "old-body",
                "role": "action",
                "assetRole": "action",
                "scenePurpose": "administration_context",
                "section": "용량 확인",
                "sectionId": "dose",
                "order": 1,
                "prompt": "전용 투약도구로 계량하는 장면",
            }],
            "imagePrompts": [{
                "role": "action",
                "assetRole": "action",
                "scenePurpose": "administration_context",
                "section": "용량 확인",
                "sectionId": "dose",
                "prompt": "전용 투약도구로 계량하는 장면",
            }],
            "documentV3": {"sections": [{"sectionId": "dose", "heading": "용량 확인"}]},
        }
        generated = {
            "id": "new-body",
            "status": "generated",
            "role": "action",
            "assetRole": "action",
            "scenePurpose": "administration_context",
            "section": "용량 확인",
            "sectionId": "dose",
        }
        with patch.object(app, "read_json", return_value=[draft]), patch.object(
            app, "official_product_reference_visual_context", return_value="흰색 플라스틱 약병"
        ), patch.object(app, "generate_image_asset", return_value=generated) as generate, patch.object(
            app, "save_draft_record", side_effect=lambda item: item
        ):
            with patch.object(app.JOB_STORE, "active_image_revision", return_value={"manifestRevisionId": "active", "pointerVersion": 1, "slots": []}), patch.object(
                app.JOB_STORE, "persist_image_revision", return_value="repair"
            ), patch.object(app.JOB_STORE, "article_bundle", return_value={"revisionHash": "doc"}):
                result = app.update_draft_image({
                    "draftId": "draft-body",
                    "imageId": "old-body",
                    "action": "regenerate",
                })

        self.assertEqual(result["post"]["generatedImages"][0]["id"], "new-body")
        payload = generate.call_args.args[0]
        self.assertIsInstance(payload, dict)
        self.assertEqual(payload["referenceImageUrls"], [])
        self.assertEqual(payload["referenceMode"], "context_with_separate_product_asset")
        self.assertEqual(payload["productIdentityMode"], "context_without_recreated_product")
        self.assertEqual(payload["sourceAssetMode"], "context_only")
        self.assertEqual(payload["dosageKind"], "dry_syrup")
        self.assertEqual(payload["routeKind"], "oral")
        self.assertEqual(payload["containerType"], "")
        self.assertIn("의약품용 투약컵", payload["prompt"])

    def test_tistory_checklist_does_not_create_blank_paragraphs(self) -> None:
        blocks = app.parse_content_blocks(
            "> **사용 중 확인할 사항**\n"
            "> - 바르는 부위를 확인한다\n"
            "> - 사용량을 확인한다"
        )
        self.assertEqual([item["type"] for item in blocks], ["quote", "list"])
        self.assertEqual(blocks[1]["style"], "checklist")

        document = {
            "title": "테스트",
            "keyword": "테스트",
            "sections": [{"sectionId": "intro", "heading": "사용 전 확인"}],
            "blocks": [
                {
                    "blockId": "quote",
                    "type": "quote",
                    "sectionId": "intro",
                    "text": "사용 중 확인할 사항",
                    "order": 1,
                },
                {
                    "blockId": "item-1",
                    "type": "quote",
                    "sectionId": "intro",
                    "text": "- 바르는 부위를 확인한다",
                    "order": 2,
                },
                {
                    "blockId": "item-2",
                    "type": "quote",
                    "sectionId": "intro",
                    "text": "- 사용량을 확인한다",
                    "order": 3,
                },
            ],
        }
        package = app.build_server_editor_package(document)
        self.assertNotIn("<p><br></p>", package["html"])
        self.assertEqual(package["html"].count("<blockquote"), 1)
        self.assertEqual(package["html"].count("<li>"), 2)

    def test_restart_keeps_first_overdue_article_and_reflows_the_rest(self) -> None:
        queue = [
            {"id": "a-n", "draftId": "a", "platform": "naver", "status": "scheduled", "autoPublish": True, "scheduleAt": "2000-01-01T09:00+09:00"},
            {"id": "a-t", "draftId": "a", "platform": "tistory", "status": "scheduled", "autoPublish": True, "scheduleAt": "2000-01-01T09:00+09:00"},
            {"id": "b-n", "draftId": "b", "platform": "naver", "status": "scheduled", "autoPublish": True, "scheduleAt": "2000-01-01T10:00+09:00"},
            {"id": "b-t", "draftId": "b", "platform": "tistory", "status": "scheduled", "autoPublish": True, "scheduleAt": "2000-01-01T10:00+09:00"},
            {"id": "c-n", "draftId": "c", "platform": "naver", "status": "scheduled", "autoPublish": True, "scheduleAt": "2000-01-01T11:00+09:00"},
        ]
        writes = []
        with patch.object(app, "config_data", return_value={"schedule": {"enabled": True, "autoPublish": True, "minIntervalMinutes": 60, "maxIntervalMinutes": 120}}), patch.object(
            app, "read_json", return_value=queue
        ), patch.object(app, "write_json", side_effect=lambda _path, value: writes.append(value)), patch.object(
            app.random, "randint", side_effect=[60, 120]
        ), patch.object(app.JOB_STORE, "update_job", return_value={}):
            result = app.reflow_reservations_after_downtime()
        self.assertEqual(result["firstDraftId"], "a")
        self.assertEqual(result["reflowed"], 3)
        self.assertEqual(queue[0]["scheduleAt"], "2000-01-01T09:00+09:00")
        self.assertEqual(queue[1]["scheduleAt"], "2000-01-01T09:00+09:00")
        self.assertEqual(queue[2]["scheduleAt"], queue[3]["scheduleAt"])
        self.assertGreater(app.parsed_source_datetime(queue[4]["scheduleAt"]), app.parsed_source_datetime(queue[2]["scheduleAt"]))
        self.assertTrue(writes)

    def test_restart_restores_global_scheduler_from_durable_auto_rows(self) -> None:
        config = {
            "schedule": {"enabled": False, "autoPublish": False, "minIntervalMinutes": 60, "maxIntervalMinutes": 120},
            "publishing": {"mode": "manual_approval", "autoPublish": False, "requireUserClick": True},
            "safety": {"manualPublishOnly": True},
        }
        queue = [{"id": "due", "status": "scheduled", "autoPublish": True}]
        with patch.object(app, "config_data", return_value=config), patch.object(
            app, "read_json", return_value=queue
        ), patch.object(app, "write_json") as write:
            result = app.resume_auto_schedule_if_pending()
        self.assertTrue(result["resumed"])
        self.assertTrue(config["schedule"]["enabled"])
        self.assertTrue(config["schedule"]["autoPublish"])
        self.assertTrue(config["publishing"]["autoPublish"])
        self.assertFalse(config["publishing"]["requireUserClick"])
        write.assert_called_once()

    def test_explicit_user_pause_is_not_overridden_on_restart(self) -> None:
        config = {
            "schedule": {"enabled": False, "autoPublish": False, "pausedByUser": True},
            "publishing": {"autoPublish": False},
        }
        with patch.object(app, "config_data", return_value=config), patch.object(
            app, "read_json", return_value=[{"status": "scheduled", "autoPublish": True}]
        ), patch.object(app, "write_json") as write:
            result = app.resume_auto_schedule_if_pending()
        self.assertEqual(result["reason"], "paused_by_user")
        write.assert_not_called()

    def test_orphaned_legacy_reservation_is_cancelled(self) -> None:
        orphan = {"id": "missing-job", "status": "scheduled", "autoPublish": True, "draftId": "old"}
        writes = []
        with patch.object(app.JOB_STORE, "migration_done", return_value=False), patch.object(
            app.JOB_STORE, "get_job", return_value={}
        ), patch.object(app.JOB_STORE, "mark_migration"), patch.object(
            app, "read_json", return_value=[orphan]
        ), patch.object(app, "write_json", side_effect=lambda _path, value: writes.append(value)), patch.object(
            app, "config_data", return_value={"schedule": {"enabled": True, "autoPublish": True, "minIntervalMinutes": 60, "maxIntervalMinutes": 120}}
        ):
            result = app.migrate_orphan_queue_spacing_v1()
        self.assertEqual(result["cancelled"], 1)
        self.assertEqual(orphan["status"], "cancelled")
        self.assertFalse(orphan["autoPublish"])
        self.assertTrue(writes)

    def test_tistory_queue_points_to_parent_draft(self) -> None:
        writes: list[tuple[Path, object]] = []
        with patch.object(app, "read_json", return_value=[]), patch.object(
            app, "write_json", side_effect=lambda path, value: writes.append((path, value))
        ), patch.object(app.JOB_STORE, "create_job", return_value={}), patch.object(
            app.JOB_STORE, "update_job", return_value={}
        ):
            item = app.enqueue_draft(
                {
                    "id": "parent-id:tistory",
                    "draftId": "parent-id",
                    "title": "티스토리 제목",
                    "keyword": "키워드",
                    "checks": {"checks": []},
                },
                "2026-07-18T09:00:00+09:00",
                "tistory",
            )
        self.assertEqual(item["draftId"], "parent-id")
        self.assertEqual(item["platform"], "tistory")
        self.assertTrue(writes)

    def test_flux_2_pro_uses_native_replicate_schema(self) -> None:
        model = "black-forest-labs/flux-2-pro"
        payload = app.replicate_image_input(model, "a detailed editorial photograph", {})
        self.assertEqual(payload["resolution"], "1 MP")
        self.assertEqual(payload["aspect_ratio"], "4:3")
        self.assertEqual(payload["output_format"], "jpg")
        self.assertEqual(payload["output_quality"], 90)
        self.assertEqual(payload["safety_tolerance"], 2)
        self.assertFalse(payload["prompt_upsampling"])
        self.assertNotIn("guidance_scale", payload)
        self.assertNotIn("negative_prompt", payload)

    def test_current_health_topics_get_concrete_noninterchangeable_images(self) -> None:
        cases = ("톳 효능", "감식초 효능", "마이녹실 사용법", "표준체중 계산", "귀 뒤 멍울")
        for keyword in cases:
            with self.subTest(keyword=keyword):
                prompts = app.build_content_image_prompts(
                    keyword,
                    ["핵심 요약", "실천 방법", "주의사항"],
                    f"{keyword}, 알아둘 점",
                    "## 핵심 요약\n주제의 핵심을 살펴봅니다.\n## 실천 방법\n일상에서 적용합니다.\n## 주의사항\n필요하면 전문가와 상담합니다.",
                    3,
                )
                self.assertEqual(len(prompts), 3)
                joined = " ".join(str(item.get("prompt") or "") for item in prompts).lower()
                self.assertIn(keyword.lower(), joined)
                self.assertNotIn("photorealistic editorial photograph", joined)
                self.assertNotIn("full-body wide shot from head to toe", joined)

    def test_related_article_words_cannot_hijack_image_topic(self) -> None:
        cases = ("쑥뜸", "혈당검사지", "사마귀제거", "음성증폭기", "시력검사표", "건강팔찌", "수지침")
        body = "## 핵심 내용\n본문과 무관한 관련 글 링크에는 톳 효능과 알레르기라는 문구가 들어갈 수 있습니다.\n## 실천 방법\n실제 핵심 주제를 설명합니다.\n## 주의사항\n안전하게 확인합니다."
        for keyword in cases:
            with self.subTest(keyword=keyword):
                prompts = app.build_content_image_prompts(keyword, ["핵심 내용", "실천 방법", "주의사항"], f"{keyword} 확인 방법", body, 4)
                joined = " ".join(str(item.get("prompt") or "") for item in prompts).lower()
                self.assertEqual(len(prompts), 4)
                self.assertIn(keyword.lower(), joined)
                self.assertNotIn("톳 효능", joined)
                self.assertNotIn("알레르기", joined)

    def test_images_are_never_anchored_to_related_article_navigation(self) -> None:
        content = "## 핵심 요약\n요약입니다.\n## 실천 방법\n방법입니다.\n## 주의사항\n주의합니다.\n## 함께 보면 좋은 글\n다른 글 링크입니다."
        rows = app._spread_images_across_content([{"id": str(index)} for index in range(4)], content)
        self.assertEqual(len(rows), 4)
        self.assertTrue(all("함께 보면" not in str(item.get("section") or "") for item in rows))

    def test_valid_section_id_wins_over_semantic_image_remapping(self) -> None:
        content = "## 식사 구성\n채소와 통곡물을 함께 준비합니다.\n\n## 가벼운 활동\n식사 뒤 가볍게 걷습니다."
        pinned_id = app.stable_id("sec", "건강 관리", "가벼운 활동", 0)
        mapped, _ = app._map_shared_images_to_content(
            [{"id": "image-1", "sectionId": pinned_id, "alt": "식사 구성처럼 보이는 설명"}],
            content,
            [{"id": "prompt-1", "sectionId": pinned_id, "prompt": "balanced meal"}],
            "건강 관리",
        )
        self.assertEqual(mapped[0]["section"], "가벼운 활동")
        self.assertEqual(mapped[0]["sectionId"], pinned_id)
        self.assertEqual(mapped[0]["mappingSource"], "sectionId")

    def test_image_plans_carry_keyword_scoped_section_ids_before_generation(self) -> None:
        keyword = "코푸시럽"
        content = (
            "## 성분과 제형 확인\n공식 허가자료에서 시럽 제형을 확인합니다.\n\n"
            "## 복용 전 용량 확인\n전용 투약도구로 용량을 확인합니다.\n\n"
            "## 복용 시 주의사항\n다른 약과 함께 쓸 때 약사에게 확인합니다."
        )
        expected_ids = {
            app.stable_id("sec", keyword, heading, 0)
            for heading in ("성분과 제형 확인", "복용 전 용량 확인", "복용 시 주의사항")
        }
        general = app.build_content_image_prompts(
            keyword,
            ["성분과 제형 확인", "복용 전 용량 확인", "복용 시 주의사항"],
            "코푸시럽 확인 방법",
            content,
            3,
            sources=[],
        )
        official = app.build_official_drug_image_prompts(
            keyword,
            "코푸시럽 효능과 복용법",
            content,
            3,
            sources=[{
                "collectionProvider": "MFDS 의약품안전나라",
                "official": True,
                "itemName": "코푸시럽에스",
                "dosageForm": "시럽",
                "itemSeq": "196900058",
            }],
        )

        self.assertTrue(all(item.get("sectionId") in expected_ids for item in general))
        self.assertTrue(all(item.get("sectionId") in expected_ids for item in official))
        self.assertEqual(len({item["sectionId"] for item in official}), 3)

    def test_exact_cover_ocr_reconciles_generic_missing_headline_only(self) -> None:
        result = app._reconcile_editorial_cover_required_objects({
            "role": app.REPRESENTATIVE_IMAGE_ROLE,
            "renderer": app.REFERENCE_EDITORIAL_COVER_RENDERER,
            "coverTextMatch": True,
            "intendedText": ["코푸 시럽", "효능 · 사용법 · 주의사항"],
            "requiredObjectsSeen": ["빨간 제품 포장"],
            "requiredObjectsMissing": ["큰 코푸 시럽 제목", "검증된 빨간 제품 포장"],
        })

        self.assertEqual(result["requiredObjectsMissing"], ["검증된 빨간 제품 포장"])
        self.assertIn("큰 코푸 시럽 제목", result["requiredObjectsSeen"])

    def test_legacy_document_and_canonical_ir_share_keyword_scoped_section_ids(self) -> None:
        content = "## 첫 문단\n첫 문단의 충분한 설명입니다. 같은 이미지가 정확한 문단에 유지되는지 확인합니다.\n\n## 둘째 문단\n둘째 문단의 충분한 설명입니다. 플랫폼 렌더링에서도 같은 계약을 사용합니다."
        draft = app.enrich_draft({
            "id": "article-canonical-section",
            "keyword": "제로이드 선크림",
            "title": "제로이드 선크림 확인",
            "content": content,
            "outline": ["첫 문단", "둘째 문단"],
            "sources": [],
            "imagePrompts": [
                {"role": "context", "section": "첫 문단", "sectionId": "legacy-first"},
                {"role": "action", "section": "둘째 문단", "sectionId": "legacy-second"},
            ],
            "generatedImages": [
                {"id": "image-first", "role": "context", "section": "첫 문단", "sectionId": "legacy-first", "status": "generated"},
                {"id": "image-second", "role": "action", "section": "둘째 문단", "sectionId": "legacy-second", "status": "generated"},
            ],
        })
        canonical_ids = {section["sectionId"] for section in draft["documentV3"]["sections"]}
        legacy_ids = {section["id"] for section in draft["document"]["sections"]}
        image_ids = {item["sectionId"] for item in draft["generatedImages"]}
        prompt_ids = {item["sectionId"] for item in draft["imagePrompts"]}
        manifest_ids = {
            item["sectionId"] for item in draft["imageManifest"]["slots"]
            if item.get("layoutRole") == "body"
        }
        self.assertEqual(legacy_ids, canonical_ids)
        self.assertEqual(image_ids, canonical_ids)
        self.assertEqual(prompt_ids, canonical_ids)
        self.assertEqual(manifest_ids, canonical_ids)

    def test_long_content_profile_uses_real_visible_character_floor(self) -> None:
        profile = app.content_length_profile("long")
        self.assertEqual(profile["minimum"], 1800)
        dual_platform_profile = app.content_length_profile("long", ["naver", "tistory"])
        self.assertEqual(dual_platform_profile["minimum"], 2600)
        self.assertEqual(dual_platform_profile["targetMax"], 3800)
        self.assertEqual(app.markdown_visible_char_count("## 제목\n공백 포함 문장입니다."), 12)
        self.assertLess(app.markdown_visible_char_count("짧은 본문"), profile["minimum"])

    def test_persisted_platform_profiles_do_not_leak_across_renderers(self) -> None:
        shared_generation = app.content_length_profile("long", ["naver", "tistory"])
        naver = app.platform_length_profile(shared_generation, "naver")
        tistory = app.platform_length_profile(naver, "tistory")
        self.assertEqual((naver["platform"], naver["minimum"]), ("naver", 1800))
        self.assertEqual((tistory["platform"], tistory["minimum"]), ("tistory", 2600))

    def test_tistory_category_mapping_wins_over_default_category(self) -> None:
        settings = {
            "tistory": {
                "defaultCategory": "생활정보",
                "categoryMap": {"의약품": "의약품·건강"},
            }
        }
        self.assertEqual(
            app.resolve_platform_category("tistory", "의약품", settings),
            "의약품·건강",
        )

    def test_auto_tone_fallback_adapts_to_topic_domain(self) -> None:
        health = app.fallback_writing_style("공복혈당", "공복혈당과 식후혈당 차이", "정보형")
        finance = app.fallback_writing_style("미국주식", "배당주를 고를 때 확인할 지표", "비교·상업형")
        self.assertIn("건강", health["name"])
        self.assertIn("비교", finance["name"])
        self.assertNotEqual(health["name"], finance["name"])

    def test_manual_tone_remains_an_explicit_override(self) -> None:
        style = app.resolve_writing_style(
            "여행지",
            "부모님과 걷기 편한 여행지",
            "탐색형",
            ["이동 동선", "휴식 공간"],
            "따뜻한 가족 여행 에세이",
        )
        self.assertEqual(style["mode"], "manual")
        self.assertEqual(style["name"], "따뜻한 가족 여행 에세이")
        self.assertEqual(style["provider"], "manual")

    def test_active_ui_defaults_to_ai_topic_adaptive_tone(self) -> None:
        html = (Path(app.ROOT) / "static" / "index.html").read_text(encoding="utf-8")
        self.assertGreaterEqual(html.count('value="auto" selected>AI가 주제에 맞게 결정'), 2)

    def test_research_tool_stays_free_collector_when_deepseek_requests_search(self) -> None:
        class FakeResponse:
            def __init__(self, payload):
                self.payload = payload

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self):
                return json.dumps(self.payload, ensure_ascii=False).encode("utf-8")

        initial = [{
            "title": "오래된 제목",
            "url": "https://example.com/old",
            "type": "blog",
            "freshness": "stale",
            "summary": "짧음",
        }]
        tool_response = {
            "choices": [{"message": {
                "role": "assistant",
                "content": None,
                "tool_calls": [{
                    "id": "call-1",
                    "type": "function",
                    "function": {
                        "name": "search_latest_sources",
                        "arguments": json.dumps({
                            "query": "공복혈당 최신 검사 기준",
                            "source_type": "official",
                            "reason": "최신 공식 근거가 부족함",
                        }, ensure_ascii=False),
                    },
                }],
            }}],
        }
        final_response = {"choices": [{"message": {"role": "assistant", "content": '{"enough":true,"assessment":"공식자료 보강"}'}}]}
        added = [{
            "title": "공복혈당 공식 안내",
            "url": "https://www.kdca.go.kr/example",
            "type": "official",
            "official": True,
            "freshness": "current",
            "publishedAt": "2026-07-20T00:00:00+09:00",
            "excerpt": "공복혈당 검사 조건과 결과 해석은 개인 상태에 따라 의료진과 확인해야 한다는 공식 안내입니다. 충분한 본문 요약입니다.",
            "exposureScore": 95,
            "rank": 1,
        }]
        config = {"collection": {"toolCallingEnabled": True, "toolCallingMaxSearches": 2}, "ai": {"writingModel": "deepseek-v4-flash"}}
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test-key"}, clear=False), patch.object(
            app, "config_data", return_value=config
        ), patch.object(
            app, "research_sources", return_value=(added, True)
        ) as search, patch.object(
            app, "urlopen", side_effect=[FakeResponse(tool_response), FakeResponse(final_response)]
        ):
            merged, audit = app.research_sources_with_tools("공복혈당", initial)
        self.assertTrue(audit["requested"])
        self.assertEqual(audit["provider"], "DeepSeek-tool")
        self.assertEqual(audit["addedSources"], 1)
        self.assertTrue(any(item.get("url") == added[0]["url"] for item in merged))
        search.assert_called_once()

    def test_research_tool_does_not_require_paid_api_when_deepseek_is_unavailable(self) -> None:
        initial = [{"title": "자료", "url": "https://example.com", "type": "blog", "freshness": "stale"}]
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "", "BLOGFLOW_DEEPSEEK_API_KEY": ""}, clear=False), patch.object(
            app, "config_data", return_value={"collection": {"toolCallingEnabled": True}}
        ):
            kept, audit = app.research_sources_with_tools("최신 정책", initial)
        self.assertEqual(kept, initial)
        self.assertEqual(audit["provider"], "unavailable")
        self.assertFalse(audit["requested"])

    def test_active_ui_contains_no_service_login_copy(self) -> None:
        root = Path(app.ROOT)
        text = "\n".join(
            path.read_text(encoding="utf-8", errors="ignore")
            for path in [root / "static" / "index.html", root / "static" / "app.js", root / "desktop_shell.py"]
        ).lower()
        for marker in ("cloud login", "postdot 계정", "supabase", "autologin", "회원가입"):
            self.assertNotIn(marker, text)

    def test_search_console_reports_not_connected_without_oauth(self) -> None:
        with patch.dict(os.environ, {
            "GOOGLE_SEARCH_CONSOLE_ACCESS_TOKEN": "",
            "GOOGLE_SEARCH_CONSOLE_CLIENT_ID": "",
            "GOOGLE_SEARCH_CONSOLE_CLIENT_SECRET": "",
            "GOOGLE_SEARCH_CONSOLE_REFRESH_TOKEN": "",
        }, clear=False):
            result = app.inspect_search_console_url("https://example.tistory.com/entry/post", "https://example.tistory.com/")
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "not_connected")

    def test_search_console_parses_official_url_inspection_response(self) -> None:
        class FakeResponse:
            def __enter__(self): return self
            def __exit__(self, *_): return False
            def read(self):
                return json.dumps({"inspectionResult": {"inspectionResultLink": "https://search.google.com/test", "indexStatusResult": {
                    "verdict": "PASS", "coverageState": "Submitted and indexed", "indexingState": "INDEXING_ALLOWED",
                    "robotsTxtState": "ALLOWED", "pageFetchState": "SUCCESSFUL", "lastCrawlTime": "2026-07-20T00:00:00Z",
                    "googleCanonical": "https://example.tistory.com/entry/post", "userCanonical": "https://example.tistory.com/entry/post",
                    "sitemap": ["https://example.tistory.com/sitemap.xml"],
                }}}).encode("utf-8")
        captured = {}
        def fake_urlopen(request, timeout=25):
            captured["url"] = request.full_url
            captured["authorization"] = request.headers.get("Authorization")
            return FakeResponse()
        with patch.dict(os.environ, {"GOOGLE_SEARCH_CONSOLE_ACCESS_TOKEN": "unit-token"}, clear=False), patch.object(app, "urlopen", side_effect=fake_urlopen):
            result = app.inspect_search_console_url("https://example.tistory.com/entry/post", "https://example.tistory.com/")
        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "indexed")
        self.assertEqual(result["verdict"], "PASS")
        self.assertEqual(captured["url"], "https://searchconsole.googleapis.com/v1/urlInspection/index:inspect")
        self.assertEqual(captured["authorization"], "Bearer unit-token")

    def test_remote_public_verification_rejects_private_or_deleted_page(self) -> None:
        class FakeHeaders:
            @staticmethod
            def get_content_charset(): return "utf-8"
        class FakeResponse:
            status = 200
            headers = FakeHeaders()
            def __enter__(self): return self
            def __exit__(self, *_): return False
            @staticmethod
            def geturl(): return "https://blog.naver.com/fredby/123456789"
            @staticmethod
            def read(_limit): return ("<html><body>비공개 게시물입니다. 접근 권한이 없습니다. " + "안내 " * 60 + "</body></html>").encode("utf-8")
        with patch.object(app, "urlopen", return_value=FakeResponse()):
            result = app.verify_remote_public_post("https://blog.naver.com/fredby/123456789", "검증할 글")
        self.assertFalse(result["confirmed"])
        self.assertEqual(result["reason"], "unavailable_page")
        self.assertTrue(result["unavailableMarkerDetected"])

    def test_remote_public_verification_requires_platform_post_identity(self) -> None:
        class FakeHeaders:
            @staticmethod
            def get_content_charset(): return "utf-8"
        class FakeResponse:
            status = 200
            headers = FakeHeaders()
            def __enter__(self): return self
            def __exit__(self, *_): return False
            @staticmethod
            def geturl(): return "https://blog.naver.com/fredby"
            @staticmethod
            def read(_limit): return ("<html><body>검증할 글 " + "공개 본문 " * 60 + "</body></html>").encode("utf-8")
        with patch.object(app, "urlopen", return_value=FakeResponse()):
            result = app.verify_remote_public_post("https://blog.naver.com/fredby", "검증할 글")
        self.assertFalse(result["confirmed"])
        self.assertEqual(result["reason"], "missing_remote_identity")

    def test_context_only_vision_contract_does_not_require_a_product_or_dosing_device(self) -> None:
        captured: dict[str, object] = {}

        class FakeResponse:
            def __enter__(self): return self
            def __exit__(self, *_): return False
            def read(self):
                analysis = {
                    "description": "Split morning and evening bathroom counter with towels, cotton swabs, and an empty tray.",
                    "subjects": ["towels", "cotton swabs", "empty tray"],
                    "visibleText": "",
                    "visualDefects": [],
                    "semanticKeywords": ["towels", "cotton swabs", "tray"],
                    "anatomyProblem": False,
                    "topicFitScore": 0.95,
                    "unrelatedToIntendedScene": False,
                    "dosageFormSeen": "none",
                    "containerTypeSeen": "none",
                    "topicalApplicationSeen": False,
                    "medicineProductVisible": False,
                    "dosingDeviceSeen": "none",
                    "dosingActionVisible": False,
                    "beverageContainerVisible": False,
                    "pregnancyTestResultVisible": False,
                    "cosmeticTreatmentSeen": False,
                    "requiredObjectsSeen": ["아침 창가 빛", "저녁 조명", "깨끗한 면봉과 빈 트레이"],
                    "requiredObjectsMissing": [],
                    "forbiddenObjectsSeen": [],
                    "comparisonGroupsSeen": 0,
                }
                return json.dumps({"choices": [{"message": {"content": json.dumps(analysis, ensure_ascii=False)}}]}).encode("utf-8")

        def fake_urlopen(request, timeout=90):
            captured["request"] = json.loads(request.data.decode("utf-8"))
            return FakeResponse()

        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "context.png"
            path.write_bytes(b"pixel-placeholder")
            asset = {
                "file": "/media/context.png",
                "scene": "아침과 저녁 사용 시점을 보여주는 세면대 장면",
                "alt": "아침과 저녁 생활 환경을 구분한 장면",
                "section": "제품 조합",
                "sectionEvidence": "다른 제품과 조합을 확인합니다.",
                "scenePurpose": "timing_overview",
                "sourceAssetMode": "context_only",
                "productIdentityMode": "context_without_recreated_product",
                "productName": "세비타비겔",
                "dosageKind": "gel",
                "requiredObjects": ["아침 창가 빛", "저녁 조명", "깨끗한 면봉과 빈 트레이"],
            }
            with patch.dict(os.environ, {"LAOZHANG_API_KEY": "unit-key"}, clear=False), patch.object(
                app, "_image_local_path", return_value=path
            ), patch.object(app, "compute_perceptual_hash", return_value="sha:test"), patch.object(
                app, "config_data", return_value={"image": {"visionAuditEnabled": True}}
            ), patch.object(app, "urlopen", side_effect=fake_urlopen):
                result = app._vision_analyze_generated_image(asset)

        instruction = captured["request"]["messages"][0]["content"][0]["text"]
        self.assertIn("intentional context-only editorial scene", instruction)
        self.assertIn("아침 창가 빛", instruction)
        self.assertIn("Expected medicine route and dosage form for mismatch checking only: not supplied", instruction)
        self.assertEqual(result["requiredObjectsMissing"], [])
        self.assertEqual(result["topicFitScore"], 0.95)

    def test_reference_guided_vision_audit_compares_generated_and_official_pixels(self) -> None:
        captured: dict[str, object] = {}

        class FakeResponse:
            def __enter__(self): return self
            def __exit__(self, *_): return False
            def read(self):
                analysis = {
                    "description": "Red single-dose syrup pouch and matching red box in a pharmacy scene.",
                    "subjects": ["red syrup pouch", "red retail box", "dosing cup"],
                    "visibleText": "코푸 시럽 효능 사용법 주의사항",
                    "visualDefects": [],
                    "semanticKeywords": ["syrup", "pouch", "box", "dosing cup"],
                    "anatomyProblem": False,
                    "topicFitScore": 0.96,
                    "unrelatedToIntendedScene": False,
                    "dosageFormSeen": "liquid",
                    "containerTypeSeen": "single-dose pouch",
                    "topicalApplicationSeen": False,
                    "medicineProductVisible": True,
                    "dosingDeviceSeen": "medicine dosing cup",
                    "dosingActionVisible": True,
                    "beverageContainerVisible": False,
                    "pregnancyTestResultVisible": False,
                    "cosmeticTreatmentSeen": False,
                    "requiredObjectsSeen": ["검증 제품과 같은 빨간 파우치", "약국 장면"],
                    "requiredObjectsMissing": [],
                    "forbiddenObjectsSeen": [],
                    "comparisonGroupsSeen": 0,
                    "productReferenceMatchScore": 0.91,
                    "productReferenceShapeMatch": True,
                    "productReferenceColorMatch": True,
                    "productReferenceIdentityMismatch": False,
                    "productReferenceDifferences": ["contextual lighting"],
                    "productReferencePastedCardVisible": False,
                    "coverTextMatch": True,
                    "missingCoverText": [],
                    "unexpectedProminentText": [],
                    "headlineReadabilityScore": 0.96,
                    "thumbnailHierarchyScore": 0.93,
                    "cheapTemplateVisible": False,
                    "brokenIconVisible": False,
                    "tinyProductVisible": False,
                }
                return json.dumps({"choices": [{"message": {"content": json.dumps(analysis)}}]}).encode("utf-8")

        def fake_urlopen(request, timeout=90):
            captured["request"] = json.loads(request.data.decode("utf-8"))
            return FakeResponse()

        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "cover.png"
            path.write_bytes(b"generated-cover")
            with patch.dict(os.environ, {"LAOZHANG_API_KEY": "unit-key"}, clear=False), patch.object(
                app, "_image_local_path", return_value=path,
            ), patch.object(app, "compute_perceptual_hash", return_value="sha:cover"), patch.object(
                app, "config_data", return_value={"image": {"visionAuditEnabled": True}},
            ), patch.object(
                app, "_download_generation_reference", return_value=(b"official-reference", "image/jpeg", "jpg"),
            ), patch.object(app, "urlopen", side_effect=fake_urlopen):
                result = app._vision_analyze_generated_image({
                    "file": "/media/cover.png",
                    "role": app.REPRESENTATIVE_IMAGE_ROLE,
                    "renderer": app.REFERENCE_EDITORIAL_COVER_RENDERER,
                    "fullAiEditorialCover": True,
                    "intendedText": ["코푸 시럽", "효능 · 사용법 · 주의사항"],
                    "scene": "코푸 시럽 제품을 투약컵에 따르는 약국 장면",
                    "sourceAssetMode": "reference_asset",
                    "sourceAssetVerified": True,
                    "referenceMode": app.VERIFIED_REFERENCE_SCENE_MODE,
                    "referenceApplied": True,
                    "referenceImageUrls": ["https://official.example/kofu.jpg"],
                    "productionMode": app.REFERENCE_GUIDED_PRODUCTION_MODE,
                })

        content = captured["request"]["messages"][0]["content"]
        self.assertEqual(len(content), 3)
        self.assertIn("Image 1 is the generated final cover", content[0]["text"])
        self.assertEqual(result["productReferenceAuditStatus"], "inspected")
        self.assertEqual(result["productReferenceMatchScore"], 0.91)
        self.assertFalse(result["productReferencePastedCardVisible"])
        self.assertEqual(result["coverTextAuditStatus"], "inspected")
        self.assertTrue(result["coverTextMatch"])
        self.assertEqual(result["coverThumbnailHierarchyScore"], 0.93)

    def test_unavailable_revalidation_clears_stale_pixel_audit_fields(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "context.png"
            path.write_bytes(b"pixel-placeholder")
            stale = {
                "file": "/media/context.png",
                "actualDescription": "old unrelated scene",
                "topicFitScore": 0.1,
                "visualDefects": ["unrelated_scene"],
                "requiredObjectsMissing": ["medicine product"],
                "actualAuditStatus": "inspected",
                "visionAuditError": "old error",
            }
            with patch.dict(
                os.environ,
                {"LAOZHANG_API_KEY": "", "BLOGFLOW_LAOZHANG_API_KEY": ""},
                clear=False,
            ), patch.object(app, "_image_local_path", return_value=path), patch.object(
                app, "compute_perceptual_hash", return_value="sha:test"
            ), patch.object(app, "config_data", return_value={"image": {"visionAuditEnabled": True}}):
                result = app._vision_analyze_generated_image(stale)

        self.assertEqual(result["actualAuditStatus"], "inspection_unavailable")
        self.assertEqual(result["visionAuditError"], "not_configured")
        self.assertNotIn("actualDescription", result)
        self.assertNotIn("topicFitScore", result)
        self.assertNotIn("visualDefects", result)
        self.assertNotIn("requiredObjectsMissing", result)

    def test_generated_image_pixel_failure_gets_exactly_one_retry(self) -> None:
        first = {"id": "first", "status": "generated", "textFree": True}
        second = {"id": "second", "status": "generated", "textFree": True}
        audited_first = {**first, "actualAuditStatus": "inspected", "topicFitScore": 0.2, "visualDefects": ["unrelated_scene"], "visibleText": ""}
        audited_second = {**second, "actualAuditStatus": "inspected", "topicFitScore": 0.95, "visualDefects": [], "visibleText": ""}
        with patch.object(app, "configured_image_provider", return_value="laozhang"), patch.object(
            app, "laozhang_image_asset", side_effect=[first, second]
        ) as generate, patch.object(
            app, "_vision_analyze_generated_image", side_effect=[audited_first, audited_second]
        ), patch.object(app, "config_data", return_value={"image": {"imageAutoRegenerateAttempts": 1}}), patch.object(
            app, "_mark_image_superseded"
        ) as superseded:
            result = app.generate_image_asset({"prompt": "문단 장면", "section": "검사 준비"})
        self.assertEqual(generate.call_count, 2)
        self.assertEqual(result["id"], "second")
        self.assertEqual(result["generationAttempt"], 2)
        self.assertIn("topic_mismatch", result["regeneratedFor"])
        superseded.assert_called_once()

    def test_validated_image_execution_replays_registered_asset_without_provider_call(self) -> None:
        payload = {
            "articleId": "article-retry",
            "manifestRevisionId": "manifest-retry",
            "manifestSlotId": "product-identity",
            "role": "detail",
            "prompt": "검증된 공식 제품 원본을 그대로 사용한다.",
            "sourceAssetMode": "direct_verified_product_asset",
        }
        registered = {
            "id": "asset-complete",
            "status": "generated",
            "role": "detail",
            "sourceAssetMode": "direct_verified_product_asset",
            "sourceAssetVerified": True,
            "productionMode": "direct_copy",
        }
        with patch.object(
            app.JOB_STORE,
            "begin_image_execution",
            return_value={"created": False, "state": "validated", "asset_id": "asset-complete"},
        ), patch.object(
            app,
            "asset_record_by_id",
            return_value=registered,
        ), patch.object(app, "_generate_image_asset_impl") as provider:
            result = app.generate_image_asset(payload)

        provider.assert_not_called()
        self.assertEqual(result["id"], "asset-complete")
        self.assertEqual(result["imageExecutionState"], "validated")
        self.assertTrue(result["idempotentReplay"])

    def test_generated_image_is_rejected_when_semantic_mismatch_remains_after_retry(self) -> None:
        first = {"id": "first", "status": "generated", "textFree": True}
        second = {"id": "second", "status": "generated", "textFree": True}
        audited_first = {
            **first,
            "actualAuditStatus": "inspected",
            "topicFitScore": 0.2,
            "visualDefects": ["unrelated_scene"],
            "visibleText": "",
        }
        audited_second = {
            **second,
            "actualAuditStatus": "inspected",
            "topicFitScore": 0.4,
            "visualDefects": ["unrelated_scene"],
            "visibleText": "",
        }
        with patch.object(app, "configured_image_provider", return_value="laozhang"), patch.object(
            app, "laozhang_image_asset", side_effect=[first, second]
        ), patch.object(
            app, "_vision_analyze_generated_image", side_effect=[audited_first, audited_second]
        ), patch.object(app, "config_data", return_value={"image": {"imageAutoRegenerateAttempts": 1}}), patch.object(
            app, "_mark_image_superseded"
        ):
            result = app.generate_image_asset({"prompt": "문단 장면", "section": "검사 준비"})

        self.assertEqual(result["status"], "rejected_after_pixel_audit")
        self.assertNotIn("manualImageReviewRequired", result)
        self.assertIn("topic_mismatch", result["rejectionReasons"])

    def test_generated_image_is_rejected_when_hard_visual_error_remains(self) -> None:
        first = {"id": "first", "status": "generated", "textFree": True}
        second = {"id": "second", "status": "generated", "textFree": True}
        audited_first = {
            **first,
            "actualAuditStatus": "inspected",
            "topicFitScore": 0.9,
            "visualDefects": [],
            "visibleText": "잘못 생성된 제품명",
        }
        audited_second = {
            **second,
            "actualAuditStatus": "inspected",
            "topicFitScore": 0.9,
            "visualDefects": [],
            "visibleText": "잘못 생성된 제품명",
        }
        with patch.object(app, "configured_image_provider", return_value="laozhang"), patch.object(
            app, "laozhang_image_asset", side_effect=[first, second]
        ), patch.object(
            app, "_vision_analyze_generated_image", side_effect=[audited_first, audited_second]
        ), patch.object(app, "config_data", return_value={"image": {"imageAutoRegenerateAttempts": 1}}), patch.object(
            app, "_mark_image_superseded"
        ):
            result = app.generate_image_asset({"prompt": "문단 장면", "section": "검사 준비"})

        self.assertEqual(result["status"], "rejected_after_pixel_audit")
        self.assertIn("visible_text", result["rejectionReasons"])

    def test_unverified_official_drug_cover_rejects_injection_scene(self) -> None:
        asset = {
            "actualAuditStatus": "inspected",
            "topicFitScore": 0.9,
            "visualDefects": [],
            "visibleText": "",
            "role": app.REPRESENTATIVE_IMAGE_ROLE,
            "productIdentityMode": "dosage_form_only",
            "dosageKind": "topical_solution",
            "actualDescription": "A clear glass bottle beside a person's arm receiving an injection.",
        }

        self.assertIn("unverified_medical_procedure", app._generated_image_retry_reasons(asset))

    def test_oral_soft_capsule_cover_rejects_generated_topical_tube(self) -> None:
        asset = {
            "actualAuditStatus": "inspected",
            "topicFitScore": 0.9,
            "visualDefects": [],
            "visibleText": "",
            "role": app.REPRESENTATIVE_IMAGE_ROLE,
            "productIdentityMode": "dosage_form_only",
            "dosageKind": "soft_capsule",
            "scenePurpose": "dosage_form_guide_cover",
            "dosageFormSeen": "tube",
            "containerTypeSeen": "cream tube",
            "actualDescription": "A woman beside a white tube of medication applied like lotion.",
            "topicalApplicationSeen": True,
        }

        reasons = app._generated_image_retry_reasons(asset)

        self.assertIn("oral_dosage_rendered_as_topical", reasons)
        self.assertIn("oral_dosage_form_missing", reasons)
        self.assertIn("unverified_cover_person", reasons)

    def test_official_drug_non_identity_scene_rejects_repeated_product_container(self) -> None:
        asset = {
            "actualAuditStatus": "inspected",
            "topicFitScore": 0.9,
            "visualDefects": [],
            "visibleText": "",
            "role": "action",
            "productIdentityMode": "dosage_form_only",
            "dosageKind": "topical_solution",
            "scenePurpose": "preparation_before_use",
            "actualDescription": "A person drying hands beside a clear medication bottle.",
        }

        self.assertIn("scene_role_violation", app._generated_image_retry_reasons(asset))

    def test_official_product_cover_allows_verified_product_container(self) -> None:
        asset = {
            "actualAuditStatus": "inspected",
            "topicFitScore": 0.9,
            "visualDefects": [],
            "visibleText": "",
            "role": app.REPRESENTATIVE_IMAGE_ROLE,
            "productIdentityMode": "verified_reference",
            "dosageKind": "other",
            "scenePurpose": "official_product_cover",
            "actualDescription": "A verified medicine bottle on an editorial cover.",
        }

        self.assertNotIn("scene_role_violation", app._generated_image_retry_reasons(asset))

    def test_personal_care_illustration_cover_allows_unbranded_category_tube(self) -> None:
        asset = {
            "actualAuditStatus": "inspected",
            "topicFitScore": 0.95,
            "visualDefects": [],
            "visibleText": "제로이드 선크림 / 핵심 내용과 확인할 점",
            "intendedText": ["제로이드 선크림", "핵심 내용과 확인할 점"],
            "role": app.REPRESENTATIVE_IMAGE_ROLE,
            "productIdentityMode": "context_without_recreated_product",
            "scenePurpose": "personal_care_product_illustration_cover",
            "actualDescription": "An editorial cover with one large unbranded sunscreen tube illustration and no product label.",
        }

        self.assertNotIn("scene_role_violation", app._generated_image_retry_reasons(asset))

    def test_administration_context_allows_required_medicine_container(self) -> None:
        asset = {
            "actualAuditStatus": "inspected",
            "topicFitScore": 0.9,
            "visualDefects": [],
            "visibleText": "",
            "role": "action",
            "productIdentityMode": "dosage_form_only",
            "dosageKind": "other",
            "scenePurpose": "administration_context",
            "actualDescription": "A measuring cup beside a medicine bottle and water.",
        }

        self.assertNotIn("scene_role_violation", app._generated_image_retry_reasons(asset))

    def test_oral_liquid_administration_rejects_beverage_bottle_and_kitchen_jug(self) -> None:
        asset = {
            "actualAuditStatus": "inspected",
            "topicFitScore": 0.9,
            "visualDefects": [],
            "visibleText": "",
            "role": "action",
            "productIdentityMode": "verified_reference",
            "dosageKind": "dry_syrup",
            "scenePurpose": "administration_context",
            "medicineProductVisible": False,
            "dosingDeviceSeen": "kitchen measuring jug",
            "dosingActionVisible": False,
            "beverageContainerVisible": True,
            "actualDescription": "A child holds a large glass measuring jug of yellow liquid beside a generic glass beverage bottle.",
        }

        reasons = app._generated_image_retry_reasons(asset)

        self.assertIn("administration_product_missing", reasons)
        self.assertIn("administration_dosing_device_mismatch", reasons)
        self.assertIn("administration_action_missing", reasons)
        self.assertIn("administration_beverage_prop", reasons)
        self.assertEqual(
            app._hard_image_rejection_reasons(reasons),
            [
                "administration_product_missing",
                "administration_dosing_device_mismatch",
                "administration_action_missing",
                "administration_beverage_prop",
            ],
        )

    def test_oral_liquid_administration_accepts_product_and_medicine_cup(self) -> None:
        asset = {
            "actualAuditStatus": "inspected",
            "topicFitScore": 0.9,
            "visualDefects": [],
            "visibleText": "",
            "role": "action",
            "productIdentityMode": "verified_reference",
            "dosageKind": "dry_syrup",
            "scenePurpose": "administration_context",
            "medicineProductVisible": True,
            "dosingDeviceSeen": "medicine dosing cup",
            "dosingActionVisible": True,
            "beverageContainerVisible": False,
            "actualDescription": "A caregiver measures medicine from a recognizable medicine bottle into a small dosing cup.",
        }

        reasons = app._generated_image_retry_reasons(asset)

        self.assertNotIn("administration_product_missing", reasons)
        self.assertNotIn("administration_dosing_device_mismatch", reasons)
        self.assertNotIn("administration_action_missing", reasons)
        self.assertNotIn("administration_beverage_prop", reasons)

    def test_oral_liquid_administration_allows_separate_verified_product_cut(self) -> None:
        asset = {
            "actualAuditStatus": "inspected",
            "topicFitScore": 0.9,
            "visualDefects": [],
            "visibleText": "",
            "role": "action",
            "sourceAssetMode": "context_only",
            "productIdentityMode": "context_with_separate_product_asset",
            "separateProductIdentitySlotId": "verified-product-slot",
            "dosageKind": "dry_syrup",
            "scenePurpose": "administration_context",
            "medicineProductVisible": False,
            "dosingDeviceSeen": "oral syringe",
            "dosingActionVisible": True,
            "beverageContainerVisible": False,
            "actualDescription": "A caregiver draws liquid medicine into an oral syringe without a product package in frame.",
        }

        reasons = app._generated_image_retry_reasons(asset)

        self.assertNotIn("administration_product_missing", reasons)
        self.assertNotIn("administration_dosing_device_mismatch", reasons)
        self.assertNotIn("administration_action_missing", reasons)

    def test_oral_liquid_administration_requires_explicit_separate_product_slot_link(self) -> None:
        asset = {
            "actualAuditStatus": "inspected",
            "topicFitScore": 0.9,
            "visualDefects": [],
            "visibleText": "",
            "role": "action",
            "sourceAssetMode": "context_only",
            "productIdentityMode": "context_with_separate_product_asset",
            "dosageKind": "dry_syrup",
            "scenePurpose": "administration_context",
            "medicineProductVisible": False,
            "dosingDeviceSeen": "oral syringe",
            "dosingActionVisible": True,
            "beverageContainerVisible": False,
            "actualDescription": "A caregiver draws liquid medicine into an oral syringe without a package in frame.",
        }

        reasons = app._generated_image_retry_reasons(asset)
        self.assertIn("separate_product_identity_link_missing", reasons)
        self.assertIn("administration_product_missing", reasons)

    def test_oral_liquid_context_without_verified_product_does_not_demand_fake_bottle(self) -> None:
        asset = {
            "actualAuditStatus": "inspected", "topicFitScore": 0.9, "visualDefects": [],
            "visibleText": "", "role": "action", "sourceAssetMode": "context_only",
            "productIdentityMode": "context_without_recreated_product", "dosageKind": "dry_syrup",
            "scenePurpose": "administration_context", "medicineProductVisible": False,
            "dosingDeviceSeen": "oral syringe", "dosingActionVisible": True,
            "beverageContainerVisible": False,
            "actualDescription": "An adult hand withdraws amber liquid from a small dosing cup with an oral syringe.",
        }

        reasons = app._generated_image_retry_reasons(asset)

        self.assertNotIn("administration_product_missing", reasons)
        self.assertNotIn("context_product_prop_visible", reasons)

    def test_oral_liquid_context_rejects_generic_brown_bottle_prop(self) -> None:
        asset = {
            "actualAuditStatus": "inspected", "topicFitScore": 0.9, "visualDefects": [],
            "visibleText": "", "role": "action", "sourceAssetMode": "context_only",
            "productIdentityMode": "context_without_recreated_product", "dosageKind": "dry_syrup",
            "scenePurpose": "administration_context", "medicineProductVisible": False,
            "dosingDeviceSeen": "medicine dosing cup", "dosingActionVisible": True,
            "beverageContainerVisible": False,
            "actualDescription": "An adult pours syrup from an unlabeled brown bottle into a dosing cup.",
        }

        self.assertIn("context_product_prop_visible", app._generated_image_retry_reasons(asset))

    def test_body_image_rejects_empty_infographic_placeholders(self) -> None:
        asset = {
            "actualAuditStatus": "inspected", "topicFitScore": 0.9, "visualDefects": [],
            "visibleText": "", "role": "environment", "scenePurpose": "timing_overview",
            "emptyPlaceholderShapesVisible": True,
            "actualDescription": "A clock above three empty chart rings.",
        }

        reasons = app._generated_image_retry_reasons(asset)

        self.assertIn("empty_body_template", reasons)
        self.assertIn("empty_body_template", app._hard_image_rejection_reasons(reasons))

    def test_body_scene_does_not_regenerate_for_translated_required_object_false_negative(self) -> None:
        asset = {
            "actualAuditStatus": "inspected", "topicFitScore": 0.9, "visualDefects": [],
            "visibleText": "", "role": "environment", "scenePurpose": "timing_overview",
            "emptyPlaceholderShapesVisible": False,
            "requiredObjectsSeen": ["아날로그 시계"],
            "requiredObjectsMissing": ["아침에서 저녁으로 이어지는 자연광", "창가의 빛과 그림자"],
            "actualDescription": "An analog clock in front of windows showing morning, daylight, and sunset.",
        }

        self.assertEqual(app._generated_image_retry_reasons(asset), [])

    def test_oral_liquid_administration_rejects_static_product_arrangement(self) -> None:
        asset = {
            "actualAuditStatus": "inspected",
            "topicFitScore": 0.9,
            "visualDefects": [],
            "visibleText": "",
            "role": "action",
            "productIdentityMode": "verified_reference",
            "dosageKind": "dry_syrup",
            "scenePurpose": "administration_context",
            "medicineProductVisible": True,
            "dosingDeviceSeen": "oral syringe",
            "dosingActionVisible": False,
            "beverageContainerVisible": False,
            "actualDescription": "A medicine bottle, dosing cup, and oral syringe are arranged on a table.",
        }

        reasons = app._generated_image_retry_reasons(asset)

        self.assertEqual(reasons, ["administration_action_missing"])
        self.assertEqual(app._hard_image_rejection_reasons(reasons), ["administration_action_missing"])

    def test_image_package_contract_requires_cover_and_every_body_role(self) -> None:
        prompts = [
            {"role": app.REPRESENTATIVE_IMAGE_ROLE},
            {"role": "context"},
            {"role": "action"},
            {"role": "detail"},
        ]
        incomplete = app.image_package_contract(
            prompts,
            [
                {"id": "context", "status": "generated", "role": "context"},
                {"id": "detail", "status": "generated", "role": "detail"},
            ],
            requested_body_count=3,
        )
        complete = app.image_package_contract(
            prompts,
            [
                {"id": "cover", "status": "generated", "role": app.REPRESENTATIVE_IMAGE_ROLE},
                {"id": "context", "status": "generated", "role": "context"},
                {"id": "action", "status": "generated", "role": "action"},
                {"id": "detail", "status": "generated", "role": "detail"},
            ],
            requested_body_count=3,
        )

        self.assertFalse(incomplete["complete"])
        self.assertEqual(incomplete["missingRoles"], [app.REPRESENTATIVE_IMAGE_ROLE, "action"])
        self.assertTrue(complete["complete"])
        self.assertEqual(complete["representativeAssetId"], "cover")

    def test_image_package_contract_rejects_duplicate_or_unexpected_roles(self) -> None:
        prompts = [
            {"role": app.REPRESENTATIVE_IMAGE_ROLE},
            {"role": "context"},
            {"role": "action"},
            {"role": "detail"},
        ]
        result = app.image_package_contract(
            prompts,
            [
                {"id": "cover-a", "status": "generated", "role": app.REPRESENTATIVE_IMAGE_ROLE},
                {"id": "cover-b", "status": "generated", "role": app.REPRESENTATIVE_IMAGE_ROLE},
                {"id": "context", "status": "generated", "role": "context"},
                {"id": "action", "status": "generated", "role": "action"},
                {"id": "extra", "status": "generated", "role": "unexpected"},
            ],
            requested_body_count=3,
        )

        self.assertFalse(result["complete"])
        self.assertEqual(result["missingRoles"], ["detail"])
        self.assertEqual(result["duplicateRoles"], [app.REPRESENTATIVE_IMAGE_ROLE])
        self.assertEqual(result["unexpectedRoles"], ["unexpected"])

    def test_official_drug_explanatory_scene_uses_role_specific_topic_threshold(self) -> None:
        asset = {
            "actualAuditStatus": "inspected",
            "topicFitScore": 0.6,
            "visualDefects": [],
            "visibleText": "",
            "role": "action",
            "productIdentityMode": "dosage_form_only",
            "dosageKind": "topical_solution",
            "scenePurpose": "preparation_before_use",
            "actualDescription": "An adult hanging a clean white towel in a tidy bathroom.",
        }

        self.assertNotIn("topic_mismatch", app._generated_image_retry_reasons(asset))

    def test_second_pixel_topic_mismatch_rejects_slot_instead_of_marking_generation_success(self) -> None:
        generated = {"id": "first", "status": "generated", "role": "decision"}
        regenerated = {"id": "second", "status": "generated", "role": "decision"}

        def inspect(asset):
            return {
                **asset,
                "actualAuditStatus": "inspected",
                "topicFitScore": 0.2,
                "visualDefects": ["unrelated_scene"],
                "actualDescription": "an unrelated decorative desk",
            }

        with patch.object(app, "configured_image_provider", return_value="laozhang"), patch.object(
            app, "_generate_image_with_provider_retries", side_effect=[generated, regenerated],
        ), patch.object(
            app, "_vision_analyze_generated_image", side_effect=inspect,
        ), patch.object(
            app, "config_data", return_value={"image": {"imageAutoRegenerateAttempts": 1}},
        ), patch.object(app, "upsert_asset_record"):
            result = app._generate_image_asset_impl({
                "prompt": "문단에 맞는 안전 확인 장면",
                "role": "decision",
                "scenePurpose": "warning_checklist",
            })

        self.assertEqual(result["status"], "rejected_after_pixel_audit")
        self.assertIn("topic_mismatch", result["rejectionReasons"])
        self.assertNotIn("manualImageReviewRequired", result)

    def test_transient_image_http_500_is_retried_by_one_policy(self) -> None:
        failed = {
            "status": "failed",
            "message": 'LaoZhang 이미지 생성 요청 실패: HTTP 500 · {"type":"shell_api_error"}',
        }
        generated = {"id": "image-ok", "status": "generated", "textFree": True}
        with patch.object(app, "configured_image_provider", return_value="laozhang"), patch.object(
            app, "laozhang_image_asset", side_effect=[failed, generated]
        ) as provider, patch.object(
            app, "_vision_analyze_generated_image", side_effect=lambda value: value
        ), patch.object(app, "config_data", return_value={"image": {"imageAutoRegenerateAttempts": 0}}):
            result = app.generate_image_asset({"prompt": "성인 약사의 복약 상담", "section": "복용법"})
        self.assertEqual(provider.call_count, 2)
        self.assertEqual(result["id"], "image-ok")
        self.assertEqual(result["providerAttempts"], 2)
        self.assertEqual(result["transientRetry"], "temporary-provider-error")

    def test_transient_partial_image_batch_keeps_successful_assets(self) -> None:
        prompts = [
            {"prompt": "첫 장면", "section": "첫째"},
            {"prompt": "둘째 장면", "section": "둘째"},
        ]

        def generate(payload):
            if payload["section"] == "첫째":
                return {"status": "failed", "message": "HTTP 500 shell_api_error", "section": "첫째"}
            return {"status": "generated", "id": "image-2", "section": "둘째"}

        with patch.object(app, "generate_image_asset", side_effect=generate):
            result = app.generate_image_assets({"prompts": prompts})
        self.assertEqual(result["status"], "partial")
        self.assertEqual([item["id"] for item in result["assets"]], ["image-2"])
        self.assertEqual(len(result["failed"]), 1)

    def test_rejected_visual_slot_is_replanned_once_before_batch_is_partial(self) -> None:
        prompts = [{
            "prompt": "주의사항을 보여주는 도형 안내 이미지",
            "section": "복용 중 이상 증상",
            "sectionId": "warning-section",
            "role": "decision",
            "scenePurpose": "warning_checklist",
            "sourceAssetMode": "context_only",
            "manifestSlotId": "warning-slot",
        }]

        def generate(payload):
            if payload.get("batchRepairPass"):
                return {"status": "generated", "id": "recovered-warning", "prompt": payload["prompt"]}
            return {
                "status": "rejected_after_pixel_audit",
                "message": "재생성 후에도 품질 검사 실패",
                "rejectionReasons": ["visual_defect", "empty_body_template", "topic_mismatch"],
                "generationAttempt": 2,
            }

        with patch.object(app, "configured_image_provider", return_value="replicate"), patch.object(
            app, "generate_image_asset", side_effect=generate,
        ) as generator:
            result = app.generate_image_assets({"prompts": prompts})

        self.assertEqual(result["status"], "generated")
        self.assertEqual(result["assets"][0]["id"], "recovered-warning")
        self.assertTrue(result["assets"][0]["recoveredMissingSlot"])
        self.assertEqual(result["assets"][0]["batchRepairPass"], "missing_slot_context_fallback_v1")
        self.assertIn("제품 패키지", generator.call_args_list[1].args[0]["prompt"])
        self.assertEqual(generator.call_count, 2)

    def test_rejected_execution_replay_is_exposed_for_slot_replanning_without_paid_call(self) -> None:
        execution = {
            "created": False,
            "state": "rejected",
            "asset_id": "rejected-asset",
            "error_json": '{"message":"이전 품질 검사 실패"}',
        }
        payload = {
            "articleId": "article-1",
            "manifestRevisionId": "manifest-1",
            "manifestSlotId": "slot-1",
            "prompt": "주의사항 장면",
            "sourceAssetMode": "context_only",
        }
        with patch.object(app.JOB_STORE, "begin_image_execution", return_value=execution), patch.object(
            app, "_generate_image_asset_impl",
        ) as paid_provider:
            result = app.generate_image_asset(payload)

        self.assertEqual(result["status"], "rejected")
        self.assertEqual(result["executionState"], "rejected")
        self.assertTrue(result["idempotentRejectedReplay"])
        self.assertIn("이전 품질 검사 실패", result["message"])
        paid_provider.assert_not_called()

    def test_missing_slot_recovery_never_retries_verified_or_ambiguous_assets(self) -> None:
        verified = {"sourceAssetMode": "direct_verified_product_asset", "sourceAssetRequired": True}
        rejected = {"status": "rejected_after_pixel_audit", "rejectionReasons": ["visual_defect"]}
        self.assertIsNone(app._missing_image_slot_recovery_payload(verified, rejected))
        ambiguous = {**rejected, "executionState": "ambiguous_outcome"}
        self.assertIsNone(app._missing_image_slot_recovery_payload({"sourceAssetMode": "context_only"}, ambiguous))

    def test_stomach_warning_recovery_uses_meal_context_without_pharmacy_products(self) -> None:
        recovery = app._missing_image_slot_recovery_payload({
            "section": "위장 보호를 위한 복용 방법(식후 복용, 충분한 물)",
            "role": "decision",
            "scenePurpose": "warning_checklist",
            "sourceAssetMode": "context_only",
        }, {
            "status": "rejected_after_pixel_audit",
            "rejectionReasons": ["scene_role_violation"],
        })
        self.assertIsNotNone(recovery)
        self.assertIn("식사를 마친", recovery["prompt"])
        self.assertIn("물컵", recovery["prompt"])
        self.assertNotIn("약국 상담", recovery["prompt"])
        self.assertIn("medicine shelves", recovery["negativePrompt"])

    def test_product_free_stomach_context_uses_visible_anchors_not_low_vision_score(self) -> None:
        asset = {
            "actualAuditStatus": "inspected",
            "sourceAssetMode": "context_only",
            "section": "위장 보호를 위한 복용 방법(식후 복용, 충분한 물)",
            "scenePurpose": "warning_checklist",
            "actualDescription": "A woman sits after a meal with a glass of water and holds her stomach.",
            "detectedSubjects": ["adult", "water glass", "empty plate"],
            "visualDefects": ["unrelated_scene"],
            "topicFitScore": 0.1,
        }
        reasons = app._generated_image_retry_reasons(asset)
        self.assertNotIn("visual_defect", reasons)
        self.assertNotIn("topic_mismatch", reasons)

        unrelated = {
            **asset,
            "actualDescription": "A decorative lamp on an empty desk",
            "detectedSubjects": [],
            "visualDefects": ["unrelated_scene"],
            "topicFitScore": 0.1,
            "contextAnchorValidated": False,
        }
        unrelated_reasons = app._generated_image_retry_reasons(unrelated)
        self.assertIn("visual_defect", unrelated_reasons)
        self.assertIn("topic_mismatch", unrelated_reasons)

    def test_context_anchor_validation_clears_stale_renderer_manual_hold(self) -> None:
        from pipeline_v2 import image_fit_score

        asset = {
            "id": "context-image", "actualAuditStatus": "inspected",
            "sourceAssetMode": "context_only", "section": "식후 위장 보호와 충분한 물",
            "scenePurpose": "warning_checklist", "semanticIntent": "warning",
            "actualDescription": "An adult holds her stomach after a meal beside a glass of water.",
            "visualDefects": ["unrelated_scene"], "topicFitScore": 0.1,
            "claimIds": [], "textFree": True,
        }
        normalized = app._apply_context_scene_anchor_validation(asset)
        decision = image_fit_score(
            normalized,
            {"platformLayoutScore": 0.8},
            {"heading": "식후 위장 상태 확인", "semanticIntent": "warning", "requiredClaimIds": []},
        )
        self.assertEqual(normalized["originalVisionTopicFitScore"], 0.1)
        self.assertEqual(normalized["topicFitScore"], 0.75)
        self.assertEqual(normalized["visualDefects"], [])
        self.assertNotIn("visual_defect_detected", decision["manualHolds"])
        self.assertNotIn("actual_topic_fit_below_threshold", decision["manualHolds"])

    def test_parallel_image_batch_preserves_planned_order_and_contract(self) -> None:
        prompts = [
            {
                "prompt": "첫 비교 장면",
                "section": "같은 섹션",
                "sectionId": "section-a",
                "role": "detail",
                "slotId": "paired_identity",
                "visualIntent": "comparison",
            },
            {
                "prompt": "둘째 비교 장면",
                "section": "같은 섹션",
                "sectionId": "section-a",
                "role": "context",
                "slotId": "primary_difference",
                "visualIntent": "comparison",
            },
            {
                "prompt": "셋째 비교 장면",
                "section": "다른 섹션",
                "sectionId": "section-b",
                "role": "decision",
                "slotId": "decision_support",
                "visualIntent": "comparison",
            },
        ]

        def generate(payload):
            if payload["slotId"] == "paired_identity":
                app.time.sleep(0.03)
            return {"status": "generated", "id": payload["slotId"]}

        with patch.object(app, "configured_image_provider", return_value="replicate"), patch.object(
            app, "generate_image_asset", side_effect=generate,
        ):
            result = app.generate_image_assets({"prompts": prompts})

        self.assertEqual(
            [item["id"] for item in result["assets"]],
            ["paired_identity", "primary_difference", "decision_support"],
        )
        self.assertEqual([item["planOrder"] for item in result["assets"]], [0, 1, 2])
        self.assertEqual(
            [item["slotId"] for item in result["assets"]],
            ["paired_identity", "primary_difference", "decision_support"],
        )

    def test_transient_json_request_retries_after_read_timeout(self) -> None:
        class FakeResponse:
            def __enter__(self): return self
            def __exit__(self, *_args): return False
            @staticmethod
            def read(): return b'{"ok": true}'

        request = app.Request("https://example.com/api")
        with patch.object(
            app,
            "urlopen",
            side_effect=[TimeoutError("The read operation timed out"), FakeResponse()],
        ) as open_request, patch.object(app.time, "sleep"):
            result = app._json_request_with_transient_retries(
                request,
                timeout=180,
                attempts=3,
            )
        self.assertTrue(result["ok"])
        self.assertEqual(open_request.call_count, 2)

    def test_tistory_final_failure_isolated_before_image_generation(self) -> None:
        source = Path(app.__file__).read_text(encoding="utf-8")
        self.assertIn('"tistory_failed"', source)
        self.assertIn("네이버 원고와 이미지는 계속 준비합니다", source)
        self.assertLess(
            source.index('"tistory_failed"'),
            source.index('notify("images"'),
        )

    def test_image_batch_fails_loudly_instead_of_saving_empty_draft(self) -> None:
        prompts = [
            {"prompt": "첫 장면", "section": "첫째"},
            {"prompt": "둘째 장면", "section": "둘째"},
        ]
        with patch.object(
            app,
            "generate_image_asset",
            side_effect=[
                {"status": "failed", "message": "HTTP 403 · error code: 1010", "section": "첫째"},
                {"status": "generated", "id": "image-2", "section": "둘째"},
            ],
        ):
            with self.assertRaisesRegex(RuntimeError, "2장 중 1장 생성 실패"):
                app.generate_image_assets({"prompts": prompts})

    def test_vision_outage_never_spends_on_blind_regeneration(self) -> None:
        reasons = app._generated_image_retry_reasons({
            "actualAuditStatus": "inspection_unavailable", "topicFitScore": 0,
            "visualDefects": ["unrelated_scene"],
        })
        self.assertEqual(reasons, [])

    def test_low_pixel_topic_fit_is_manual_hold_even_without_model_defect_flag(self) -> None:
        decision = image_fit_score({
            "assetId": "image-low-fit",
            "actualAuditStatus": "inspected",
            "topicFitScore": 0.2,
            "actualDescription": "a decorative lamp on an empty desk",
            "semanticIntent": "blood pressure measurement preparation",
            "subject": "home health measurement",
            "scenePurpose": "show preparation",
            "visualDefects": [],
        }, {
            "assetId": "image-low-fit",
            "targetSectionId": "section-1",
            "platformLayoutScore": 1.0,
        }, {
            "sectionId": "section-1",
            "heading": "혈압 측정 전 준비",
            "semanticIntent": "blood pressure measurement preparation",
            "requiredClaimIds": [],
        })
        self.assertEqual(decision["decision"], "manual_review")
        self.assertIn("actual_topic_fit_below_threshold", decision["manualHolds"])

    def test_revision_hash_ignores_image_audit_timestamp_only_changes(self) -> None:
        base = {
            "id": "stable-revision",
            "keyword": "가습기 관리",
            "title": "가습기 관리에서 먼저 확인할 점",
            "content": "## 물통 관리\n\n물통을 비우고 건조하는 순서를 설명합니다.",
            "outline": ["물통 관리"],
            "generatedImages": [{
                "assetId": "image-1",
                "conceptId": "water-tank",
                "semanticIntent": "가습기 물통을 비우고 건조하는 장면",
                "actualDescription": "깨끗한 가습기 물통이 건조대에 놓여 있다",
                "actualAuditStatus": "inspected",
                "topicFitScore": 0.95,
                "status": "approved",
                "actualAuditedAt": "2026-07-21T01:00:00+00:00",
            }],
        }
        first = build_pipeline_bundle(base, platform="naver")
        changed = json.loads(json.dumps(base, ensure_ascii=False))
        changed["generatedImages"][0]["actualAuditedAt"] = "2026-07-21T02:00:00+00:00"
        second = build_pipeline_bundle(changed, platform="naver")
        self.assertEqual(first["revisionHash"], second["revisionHash"])

    def test_cross_article_semantic_scene_duplicates_are_detected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            store = JobStore(Path(temporary) / "jobs.sqlite3")
            store.save_article_bundle("article-a", {"id": "article-a", "title": "A"}, {
                "revisionHash": "revision-a", "document": {"schemaVersion": 3, "title": "A", "blocks": []},
                "qualityGateV2": {"state": "pass_unapproved"}, "sourceRecords": [], "evidenceItems": [],
                "claimLedger": {"claims": []},
            })
            store.save_image_assets("article-a", [{
                "assetId": "image-a", "actualDescription": "sunlit Korean kitchen with tofu vegetables and ceramic bowls",
            }], [], platform="naver")
            matches = store.find_semantic_duplicate_images(
                "sunlit Korean kitchen with tofu vegetables and ceramic bowls", exclude_article_id="article-b",
            )
        self.assertEqual(matches[0]["assetId"], "image-a")
        self.assertGreaterEqual(matches[0]["score"], 0.82)

    def test_server_browser_command_is_platform_scoped_and_durable(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            command_file = Path(temporary) / "commands.json"
            with patch.object(app, "SERVER_BROWSER_COMMANDS_FILE", command_file):
                command = app.enqueue_server_browser_command("tistory", "open", mode="session")
                engage_command = app.enqueue_server_browser_command(
                    "tistory", "open", mode="session", role="tistory-engage",
                )
                commands = app.read_json(command_file, [])
        self.assertEqual(command["platform"], "tistory")
        self.assertEqual(command["mode"], "session")
        self.assertEqual(engage_command["role"], "tistory-engage")
        self.assertEqual(commands[0]["id"], command["id"])
        self.assertNotIn("password", json.dumps(commands))

    def test_server_browser_status_marks_fresh_heartbeat_online(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            state_file = Path(temporary) / "state.json"
            app.write_json(state_file, {
                "heartbeatAt": datetime.now(timezone.utc).isoformat(),
                "activePlatform": "naver",
                "platforms": {"naver": {"state": "ready", "loggedIn": True}},
            })
            with patch.object(app, "SERVER_BROWSER_STATE_FILE", state_file):
                status = app.server_browser_status()
        self.assertTrue(status["online"])
        self.assertEqual(status["activePlatform"], "naver")
        self.assertTrue(status["platforms"]["naver"]["loggedIn"])

    def test_delete_draft_records_removes_persisted_article_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            data_dir = Path(temporary)
            posts_file = data_dir / "posts.json"
            queue_file = data_dir / "queue.json"
            engagement_file = data_dir / "engagement.json"
            assets_file = data_dir / "assets.json"
            store = JobStore(data_dir / "blogflow.db")
            app.write_json(posts_file, [{"id": "draft-delete", "generatedImages": []}])
            app.write_json(queue_file, [{"id": "queue-delete", "draftId": "draft-delete"}])
            app.write_json(engagement_file, [{"id": "engage-delete", "postId": "draft-delete"}])
            app.write_json(assets_file, [])
            store.save_article_bundle("draft-delete", {"id": "draft-delete", "title": "삭제 대상"}, {
                "revisionHash": "revision-delete",
                "document": {"schemaVersion": 3, "title": "삭제 대상", "blocks": []},
                "qualityGateV2": {"state": "manual_hold"},
                "sourceRecords": [],
                "evidenceItems": [],
                "claimLedger": {"claims": []},
            })
            with patch.object(app, "POSTS_FILE", posts_file), patch.object(
                app, "QUEUE_FILE", queue_file
            ), patch.object(app, "ENGAGEMENT_FILE", engagement_file), patch.object(
                app, "ASSETS_FILE", assets_file
            ), patch.object(app, "JOB_STORE", store), patch.object(
                app, "stats", return_value={}
            ):
                result = app.delete_draft_records(["draft-delete"])
            self.assertEqual(result["deletedPosts"], 1)
            self.assertEqual(result["deletedQueueItems"], 1)
            self.assertEqual(result["deletedEngagementItems"], 1)
            self.assertEqual(result["deletedArticleBundles"], 1)
            self.assertEqual(store.article_bundle("draft-delete"), {})


class ImageManifestRevisionTests(unittest.TestCase):
    def test_same_slot_exact_heading_migrates_canonical_section_without_regeneration(self) -> None:
        prompts = [{
            "role": "context",
            "slotId": "evidence_detail",
            "section": "Q4. 냉방병과 열사병은 서로 이어질 수 있나요?",
            "sectionId": "legacy-section",
            "prompt": "두 상황 비교",
        }]
        assets = [{
            "id": "existing-paid-asset",
            "role": "context",
            "slotId": "evidence_detail",
            "section": "Q4. 냉방병과 열사병은 서로 이어질 수 있나요?",
            "sectionId": "canonical-section",
            "status": "generated",
            "actualAuditStatus": "inspected",
        }]

        manifest = app.build_image_manifest_revision(
            article_id="section-migration",
            document_revision_id="document-revision",
            identity_set=app.build_product_identity_set("여름 건강", "여름 건강", []),
            prompts=prompts,
            assets=assets,
            required_body_count=3,
        )

        slot = manifest["slots"][0]
        self.assertEqual(slot["sectionId"], "canonical-section")
        self.assertEqual(slot["validation"]["placement"], "passed")
        self.assertEqual(slot["validation"]["placementMigration"], "exact_heading_same_slot")

    def test_editor_manifest_not_ready_payload_reports_counts_and_next_action(self) -> None:
        manifest = {
            "coveragePolicy": {"requiredHeroCount": 1, "requiredBodyCount": 3},
            "slots": [{
                "slotId": "hero",
                "layoutRole": "hero",
                "executionState": "validated",
                "selectedBinding": {"assetId": "hero-asset"},
                "validation": {"visual": "passed", "placement": "passed"},
            }],
        }

        payload = app.editor_manifest_not_ready_payload(manifest)

        self.assertEqual(payload["code"], "image_manifest_not_ready")
        self.assertEqual(payload["readiness"]["heroCount"], 1)
        self.assertEqual(payload["readiness"]["bodyCount"], 0)
        self.assertIn("본문 이미지 3장", payload["error"])
        self.assertTrue(payload["nextAction"])

    def test_ready_manifest_is_the_single_legacy_placement_approval_source(self) -> None:
        identity = app.build_product_identity_set("생활정보", "생활정보 확인", [])
        prompts = [
            {"role": "representative", "slotId": "hero", "prompt": "대표"},
            {"role": "context", "slotId": "body-a", "sectionId": "section-a", "prompt": "본문 A"},
            {"role": "action", "slotId": "body-b", "sectionId": "section-b", "prompt": "본문 B"},
            {"role": "decision", "slotId": "body-c", "sectionId": "section-c", "prompt": "본문 C"},
        ]
        assets = [
            {"id": "hero-asset", "slotId": "hero", "role": "representative", "status": "approved"},
            {"id": "body-asset", "slotId": "body-a", "role": "context", "sectionId": "section-a", "status": "approved"},
            {"id": "body-b-asset", "slotId": "body-b", "role": "action", "sectionId": "section-b", "status": "approved"},
            {"id": "body-c-asset", "slotId": "body-c", "role": "decision", "sectionId": "section-c", "status": "approved"},
        ]
        manifest = app.build_image_manifest_revision(
            article_id="projection", document_revision_id="doc", identity_set=identity,
            prompts=prompts, assets=assets, required_body_count=1,
        )

        projected = app.project_validated_manifest_bindings([
            *assets,
            {"id": "unbound", "role": "context", "status": "approved"},
        ], manifest)
        by_id = {item["id"]: item for item in projected}

        self.assertTrue(manifest["readiness"]["ready"])
        self.assertEqual(by_id["body-asset"]["placementStatus"], "bound")
        self.assertEqual(by_id["body-asset"]["assetDecision"], "reuse")
        self.assertEqual(by_id["body-asset"]["manifestSlotId"], "body-a")
        self.assertFalse(by_id["body-asset"]["requiresRegeneration"])
        self.assertNotIn("manifestBindingValidated", by_id["unbound"])

    def _source(self, name: str, dosage_form: str, image: str = "https://example.test/product.png") -> dict:
        return {
            "collectionProvider": "MFDS DrugPrdtPrmsnInfoService07",
            "itemSeq": name,
            "itemName": name,
            "dosageForm": dosage_form,
            "appearance": f"공식 {dosage_form} 성상",
            "referenceImageUrl": image,
        }

    def test_product_identity_normalizes_domain_form_route_and_container_axes(self) -> None:
        cases = [
            ("정제제품정", "정제", "tablet", "oral"),
            ("경질제품캡슐", "경질캡슐", "capsule", "oral"),
            ("연질제품캡슐", "연질캡슐", "softgel", "oral"),
            ("크림제품", "크림", "cream", "topical"),
            ("연고제품", "연고", "ointment", "topical"),
            ("액상제품", "경구용액", "liquid", "oral"),
        ]
        for name, dosage_form, physical_form, route in cases:
            with self.subTest(dosage_form=dosage_form):
                identity = app.build_product_identity_set(name, f"{name} 사용법", [self._source(name, dosage_form)])
                subject = identity["subjects"][0]
                self.assertEqual(subject["domain"], "medicinal_product")
                self.assertEqual(subject["physicalForm"], physical_form)
                self.assertEqual(subject["route"], route)
                self.assertEqual(subject["publicationRights"]["status"], "allowed")
                self.assertEqual(subject["publicationRights"]["basis"], "mfds_official_public_asset")

    def test_product_identity_uses_only_exact_products_named_in_final_article(self) -> None:
        sources = [
            self._source("코푸시럽에스", "시럽"),
            self._source("뮤코코푸시럽", "시럽"),
            self._source("휴로코푸시럽(아이비엽건조엑스)", "시럽"),
        ]
        identity = app.build_product_identity_set(
            "코푸시럽",
            "코푸시럽 성분과 복용법 비교",
            sources,
            "코푸시럽에스와 뮤코코푸시럽의 공식 허가자료를 비교합니다.",
        )

        self.assertEqual(
            {item["canonicalName"] for item in identity["subjects"]},
            {"코푸시럽에스", "뮤코코푸시럽"},
        )

    def test_manifest_splits_layout_semantics_and_uses_only_canonical_source_modes(self) -> None:
        identity = app.build_product_identity_set(
            "베아로반연고",
            "베아로반연고 사용 전 확인",
            [{**self._source("베아로반연고", "연고"), "publicationRights": "allowed"}],
        )
        prompts = [
            {"role": "representative", "slotId": "representative_cover", "prompt": "정보형 대표 커버"},
            {"role": "detail", "slotId": "dosage", "scenePurpose": "dosage_form_identity", "sectionId": "sec-a", "prompt": "공식 제형 확인"},
            {"role": "action", "slotId": "usage", "scenePurpose": "preparation_before_use", "sectionId": "sec-b", "prompt": "손 씻기"},
            {"role": "decision", "slotId": "warning", "scenePurpose": "warning_checklist", "sectionId": "sec-c", "prompt": "주의 확인"},
        ]
        manifest = app.build_image_manifest_revision(
            article_id="article-a",
            document_revision_id="doc-a",
            identity_set=identity,
            prompts=prompts,
            assets=[],
            required_body_count=3,
        )
        hero, product, usage, warning = manifest["slots"]
        self.assertEqual((hero["layoutRole"], hero["sourceAssetMode"]), ("hero", "context_only"))
        self.assertEqual((product["layoutRole"], product["semanticIntent"]), ("body", "product_identity"))
        self.assertEqual(product["sourceAssetMode"], "direct_verified_product_asset")
        self.assertEqual(product["productionMode"], "direct_copy")
        self.assertEqual(usage["sourceAssetMode"], "context_only")
        self.assertEqual(warning["sourceAssetMode"], "context_only")
        for slot in manifest["slots"]:
            self.assertIn(slot["sourceAssetMode"], {"direct_verified_product_asset", "reference_asset", "context_only"})
            self.assertTrue(slot["negativePrompt"])
            self.assertEqual(slot["requiredCount"], 1)
            self.assertIn("validation", slot)

    def test_verified_product_hero_migrates_to_reference_guided_scene(self) -> None:
        manifest = app.build_image_manifest_revision(
            article_id="article-cosmetic",
            document_revision_id="doc-cosmetic",
            identity_set=app.build_product_identity_set("제로이드 선크림", "제품 확인", []),
            prompts=[{
                "role": "representative",
                "slotId": "representative_cover",
                "prompt": "공식 제품 원본을 보존한 정보형 커버",
                "sourceAssetMode": "direct_verified_product_asset",
                "sourceAsset": "https://official.example/product.jpg",
                "sourceAssetVerified": True,
            }],
            assets=[],
            required_body_count=3,
        )
        hero = manifest["slots"][0]
        self.assertEqual(hero["sourceAssetMode"], "reference_asset")
        self.assertEqual(hero["sourceAsset"], "https://official.example/product.jpg")
        self.assertEqual(hero["productionMode"], "reference_guided_scene")

    def test_image_audit_allows_only_fully_verified_deterministic_product_cover(self) -> None:
        verified = {
            "assetId": "official-cover",
            "role": "representative",
            "isRepresentative": True,
            "status": "approved",
            "approved": True,
            "actualAuditStatus": "inspected",
            "sourceAssetMode": "direct_verified_product_asset",
            "sourceAssetVerified": True,
            "sourceAsset": "https://official.example/product.jpg",
            "sourceAssetRequired": True,
            "referenceUsage": "direct",
            "referenceProvenance": "official manufacturer product page",
            "productionMode": "deterministic_composite",
        }
        allowed = app.audit_images(
            [verified], [], [],
            representative_asset_id="official-cover",
            require_representative=True,
        )
        self.assertNotIn(
            "representative_image_must_be_generated_cover",
            {item["code"] for item in allowed["hardFailures"]},
        )

        unverified = {**verified, "sourceAssetVerified": False}
        rejected = app.audit_images(
            [unverified], [], [],
            representative_asset_id="official-cover",
            require_representative=True,
        )
        self.assertIn(
            "representative_image_must_be_generated_cover",
            {item["code"] for item in rejected["hardFailures"]},
        )

    def test_image_audit_allows_only_inspected_verified_reference_scene(self) -> None:
        cover = {
            "assetId": "reference-cover",
            "role": "representative",
            "status": "approved",
            "approved": True,
            "actualAuditStatus": "inspected",
            "sourceAssetMode": "reference_asset",
            "sourceAssetVerified": True,
            "referenceMode": "verified_reference_scene",
            "referenceUsage": "reference",
            "referenceImageUrls": ["https://official.example/product.jpg"],
            "referenceProvenance": "mfds",
            "referenceApplied": True,
            "productionMode": "reference_guided_scene",
            "productReferenceAuditStatus": "inspected",
            "productReferenceMatchScore": 0.91,
            "productReferenceIdentityMismatch": False,
            "productReferencePastedCardVisible": False,
        }
        allowed = app.audit_images(
            [cover], [], [], representative_asset_id="reference-cover", require_representative=True,
        )
        rejected = app.audit_images(
            [{**cover, "productReferencePastedCardVisible": True}], [], [],
            representative_asset_id="reference-cover", require_representative=True,
        )

        self.assertNotIn(
            "representative_image_must_be_generated_cover",
            {item["code"] for item in allowed["hardFailures"]},
        )
        self.assertIn(
            "representative_image_must_be_generated_cover",
            {item["code"] for item in rejected["hardFailures"]},
        )

    def test_tablet_comparison_never_uses_softgel_or_eve_pro_template(self) -> None:
        sources = [
            self._source("리보트릴정0.5mg", "정제", "https://example.test/05.png"),
            self._source("리보트릴정0.25mg", "정제", "https://example.test/025.png"),
        ]
        content = (
            "## 제품 모양과 제형\n두 제품은 정제로 공식 성상을 확인한다.\n\n"
            "## 함량 차이\n두 함량은 처방 조건이 다르다.\n\n"
            "## 선택 전 확인\n의료진에게 병용약을 확인한다."
        )
        prompts = app.build_official_drug_comparison_image_prompts(
            "리보트릴정",
            "리보트릴정 0.5mg vs 0.25mg 비교",
            content,
            sources,
        )
        corpus = " ".join(item["prompt"] for item in prompts)
        self.assertIn("정제", corpus)
        self.assertNotRegex(corpus, r"청색 타원형 연질캡슐|EVE|PRO")
        self.assertEqual(prompts[0]["requiredObjects"][0], "검증된 공식 제품 원본 2개")
        self.assertEqual(prompts[0]["sourceAssetMode"], "direct_verified_product_asset")
        self.assertEqual(prompts[0]["allowedVisibleText"], [])

    def test_consultation_detail_is_not_misclassified_as_product_identity(self) -> None:
        identity = app.build_product_identity_set("제로이드MD", "피부 상태 확인", [])
        manifest = app.build_image_manifest_revision(
            article_id="article-consult",
            document_revision_id="doc-consult",
            identity_set=identity,
            prompts=[{
                "role": "detail",
                "slotId": "consultation",
                "scenePurpose": "topic_detail",
                "scene": "피부 불편감에 대해 의료진과 상담하는 장면",
                "sectionId": "sec-consult",
                "prompt": "차분한 진료 상담 장면",
            }],
            assets=[],
        )

        self.assertEqual(manifest["slots"][0]["semanticIntent"], "warning")
        self.assertEqual(manifest["slots"][0]["sourceAssetMode"], "context_only")

    def test_partial_and_complete_manifest_readiness_are_distinct(self) -> None:
        identity = app.build_product_identity_set("생활정보", "생활정보 확인", [])
        prompts = [
            {"role": "representative", "slotId": "hero", "prompt": "대표"},
            {"role": "context", "slotId": "context", "sectionId": "a", "prompt": "맥락"},
            {"role": "action", "slotId": "usage", "sectionId": "b", "prompt": "사용"},
            {"role": "decision", "slotId": "warning", "sectionId": "c", "prompt": "주의"},
        ]
        partial = app.build_image_manifest_revision(
            article_id="article-b", document_revision_id="doc-b", identity_set=identity,
            prompts=prompts, assets=[{
                "id": "hero-asset", "slotId": "hero", "role": "representative",
                "status": "generated", "actualAuditStatus": "inspected",
            }],
            required_body_count=3,
        )
        self.assertEqual(partial["readiness"]["state"], "partial")
        complete_assets = [
            {
                "id": f"asset-{item['slotId']}", "slotId": item["slotId"],
                "role": item["role"], "sectionId": item.get("sectionId", ""),
                "status": "generated", "actualAuditStatus": "inspected",
            }
            for item in prompts
        ]
        complete = app.build_image_manifest_revision(
            article_id="article-b", document_revision_id="doc-b", identity_set=identity,
            prompts=prompts, assets=complete_assets, required_body_count=3,
        )
        self.assertEqual(complete["readiness"]["state"], "ready")
        self.assertTrue(complete["readiness"]["ready"])
        self.assertTrue(complete["readiness"]["coverageComplete"])

    def test_rejected_or_running_assets_never_satisfy_manifest_coverage(self) -> None:
        identity = app.build_product_identity_set("생활정보", "생활정보 확인", [])
        prompts = [
            {"role": "representative", "slotId": "hero", "prompt": "대표"},
            {"role": "context", "slotId": "a", "sectionId": "a", "prompt": "맥락"},
            {"role": "action", "slotId": "b", "sectionId": "b", "prompt": "사용"},
            {"role": "decision", "slotId": "c", "sectionId": "c", "prompt": "주의"},
        ]
        base_assets = [
            {
                "id": f"asset-{item['slotId']}", "slotId": item["slotId"],
                "role": item["role"], "sectionId": item.get("sectionId", ""),
                "status": "approved",
            }
            for item in prompts
        ]
        rejected_assets = [dict(item) for item in base_assets]
        rejected_assets[2]["status"] = "rejected_unverified_source_asset"
        rejected = app.build_image_manifest_revision(
            article_id="rejected-coverage", document_revision_id="doc",
            identity_set=identity, prompts=prompts, assets=rejected_assets,
            required_body_count=3,
        )
        rejected_slot = next(slot for slot in rejected["slots"] if slot["slotId"] == "b")
        self.assertEqual(rejected["readiness"]["state"], "failed")
        self.assertFalse(rejected["readiness"]["coverageComplete"])
        self.assertEqual(rejected["readiness"]["boundCount"], 3)
        self.assertIsNone(rejected_slot["selectedBinding"])
        self.assertEqual(rejected_slot["executionState"], "rejected")

        running_assets = [dict(item) for item in base_assets]
        running_assets[2]["status"] = "running"
        running = app.build_image_manifest_revision(
            article_id="running-coverage", document_revision_id="doc",
            identity_set=identity, prompts=prompts, assets=running_assets,
            required_body_count=3,
        )
        running_slot = next(slot for slot in running["slots"] if slot["slotId"] == "b")
        self.assertEqual(running["readiness"]["state"], "partial")
        self.assertFalse(running["readiness"]["coverageComplete"])
        self.assertIsNone(running_slot["selectedBinding"])
        self.assertEqual(running_slot["executionState"], "running")

    def test_recorded_human_approval_normalizes_legacy_rejection_flags(self) -> None:
        identity = app.build_product_identity_set("생활정보", "상담 장면", [])
        manifest = app.build_image_manifest_revision(
            article_id="legacy-approval", document_revision_id="doc",
            identity_set=identity,
            prompts=[{
                "role": "context", "slotId": "consultation",
                "sectionId": "section", "prompt": "상담 장면",
            }],
            assets=[{
                "id": "approved-context", "slotId": "consultation",
                "role": "context", "sectionId": "section",
                "status": "rejected_unverified_source_asset",
                "requiresRegeneration": True,
                "decision": "approved_by_human_review",
                "manualImageReviewRequired": False,
            }],
            required_body_count=3,
        )

        slot = manifest["slots"][0]
        self.assertEqual(slot["executionState"], "validated")
        self.assertEqual(slot["selectedBinding"]["assetId"], "approved-context")
        self.assertEqual(slot["validation"]["visual"], "passed")

    def test_context_asset_cannot_fill_verified_product_source_slot(self) -> None:
        identity = app.build_product_identity_set(
            "코푸시럽에스", "코푸시럽에스 확인",
            [{
                "collectionProvider": "MFDS DrugPrdtPrmsnInfoService07",
                "itemName": "코푸시럽에스",
                "dosageForm": "시럽",
                "referenceImageUrl": "https://example.test/official.png",
            }],
        )
        manifest = app.build_image_manifest_revision(
            article_id="source-policy", document_revision_id="doc",
            identity_set=identity,
            prompts=[{
                "role": "representative", "slotId": "hero", "prompt": "공식 제품 대표",
                "sourceAssetMode": "direct_verified_product_asset",
                "sourceAssetVerified": True,
                "sourceAsset": "https://example.test/official.png",
            }],
            assets=[{
                "id": "generic-cover", "slotId": "hero", "role": "representative",
                "status": "approved", "sourceAssetMode": "context_only",
                "productionMode": "generated_scene",
            }],
            required_body_count=3,
        )

        slot = manifest["slots"][0]
        self.assertEqual(slot["executionState"], "rejected")
        self.assertIsNone(slot["selectedBinding"])
        self.assertEqual(slot["validation"]["source"], "failed")
        self.assertIn("source_asset_policy_mismatch", slot["validation"]["issues"])

    def test_generated_asset_without_pixel_audit_keeps_manifest_on_human_hold(self) -> None:
        identity = app.build_product_identity_set("생활정보", "생활정보 확인", [])
        prompts = [
            {"role": "representative", "slotId": "hero", "prompt": "대표"},
            {"role": "context", "slotId": "a", "sectionId": "a", "prompt": "맥락"},
            {"role": "action", "slotId": "b", "sectionId": "b", "prompt": "사용"},
            {"role": "decision", "slotId": "c", "sectionId": "c", "prompt": "주의"},
        ]
        assets = [
            {
                "id": f"asset-{item['slotId']}", "slotId": item["slotId"],
                "role": item["role"], "sectionId": item.get("sectionId", ""),
                "status": "generated",
                **({"actualAuditStatus": "inspected"} if item["slotId"] != "b" else {}),
            }
            for item in prompts
        ]

        manifest = app.build_image_manifest_revision(
            article_id="audit-hold", document_revision_id="doc", identity_set=identity,
            prompts=prompts, assets=assets, required_body_count=3,
        )

        self.assertEqual(manifest["readiness"]["state"], "human_hold")
        held = next(slot for slot in manifest["slots"] if slot["slotId"] == "b")
        self.assertEqual(held["executionState"], "human_hold")
        self.assertIn("image_actual_audit_missing", held["validation"]["issues"])

    def test_verified_direct_copy_does_not_require_ai_pixel_audit(self) -> None:
        identity = {
            "schemaVersion": 1,
            "revisionId": "identity-direct",
            "subjects": [{
                "subjectId": "product-1", "physicalForm": "cream",
                "officialAssets": [{
                    "asset": "https://official.example/product.jpg",
                    "publicationRights": {"status": "allowed"},
                    "exactSubject": True, "exactVariant": True,
                }],
            }],
        }
        manifest = app.build_image_manifest_revision(
            article_id="direct-copy", document_revision_id="doc", identity_set=identity,
            prompts=[{
                "role": "detail", "slotId": "identity", "sectionId": "a",
                "scenePurpose": "dosage_form_identity", "prompt": "공식 제품 원본",
            }],
            assets=[{
                "id": "official-asset", "slotId": "identity", "role": "detail",
                "sectionId": "a", "status": "generated",
                "sourceAssetMode": "direct_verified_product_asset",
                "sourceAssetVerified": True,
                "productionMode": "direct_copy",
            }],
            required_body_count=3,
        )

        slot = manifest["slots"][0]
        self.assertEqual(slot["sourceAssetMode"], "direct_verified_product_asset")
        self.assertEqual(slot["productionMode"], "direct_copy")
        self.assertEqual(slot["validation"]["visual"], "passed")

    def test_human_approved_asset_is_a_validated_manifest_binding(self) -> None:
        identity = app.build_product_identity_set("생활정보", "생활정보 확인", [])
        prompts = [
            {"role": "representative", "slotId": "hero", "prompt": "대표"},
            {"role": "context", "slotId": "a", "sectionId": "a", "prompt": "상담"},
            {"role": "action", "slotId": "b", "sectionId": "b", "prompt": "준비"},
            {"role": "decision", "slotId": "c", "sectionId": "c", "prompt": "확인"},
        ]
        assets = [
            {"id": f"asset-{item['slotId']}", "slotId": item["slotId"], "role": item["role"],
             "sectionId": item.get("sectionId", ""), "status": "approved"}
            for item in prompts
        ]
        manifest = app.build_image_manifest_revision(
            article_id="approved", document_revision_id="doc", identity_set=identity,
            prompts=prompts, assets=assets, required_body_count=3,
        )
        self.assertTrue(manifest["readiness"]["ready"])
        self.assertTrue(all(slot["executionState"] == "validated" for slot in manifest["slots"]))

    def test_keyword_job_marks_blocked_platforms_blocked_not_completed(self) -> None:
        source = inspect.getsource(app._run_keyword_pipeline_job)
        self.assertIn("blocked_platforms", source)
        self.assertIn('status="blocked"', source)
        self.assertLess(source.index("elif blocked_platforms"), source.rindex('status="completed"'))

    def test_keyword_job_marks_complete_image_review_as_waiting_review(self) -> None:
        source = inspect.getsource(app._run_keyword_pipeline_job)
        self.assertIn("review_platforms", source)
        self.assertIn('status="waiting_review"', source)
        self.assertIn("이미지 생성 완료 · 시각 검토 대기", source)

    def test_slot_repair_can_start_from_held_draft_manifest(self) -> None:
        source = inspect.getsource(app.update_draft_image)
        self.assertIn('draft.get("imageManifest")', source)
        self.assertIn("activation still happens only after", source)
        self.assertIn('prompt_payload["sectionId"] = current.get("sectionId")', source)
        self.assertIn("operator-supplied replacement prompt", source)

    def test_human_image_approval_clears_manifest_hold_flags(self) -> None:
        source = inspect.getsource(app.update_draft_image)
        self.assertIn('current["manualImageReviewRequired"] = False', source)
        self.assertIn('current["decision"] = "approved_by_human_review"', source)

    def test_tistory_rewrite_retries_with_a_distinct_editorial_blueprint(self) -> None:
        source = inspect.getsource(app.request_tistory_platform_rewrite)
        self.assertIn("def request_projection", source)
        self.assertIn("선택 결론을 먼저 제시하고", source)
        self.assertIn("for attempt_index in range(3)", source)
        self.assertIn("intro_paragraphs_missing", source)
        self.assertIn("missing_checklist", source)
        self.assertIn('sum(int(attempt.get("providerAttempts") or 1) for attempt in attempts)', source)
        self.assertIn("request_focused_length_expansion", source)

    def test_frontend_prefers_manifest_bindings_and_disables_first_image_fallback(self) -> None:
        source = (app.ROOT / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn("draft.imageManifest?.slots", source)
        self.assertIn("selectedBinding?.assetId", source)
        self.assertIn("!draft.imageManifest ?", source)
        self.assertNotIn("function semanticImageAnchors", source)
        self.assertIn("활성 이미지 manifest가 없어 에디터 패키지를 만들 수 없습니다", source)
        self.assertIn("이미지 manifest sectionId가 현재 문서에 없습니다", source)

    def test_editor_transfer_reads_frozen_package_without_refinalizing_or_reactivating(self) -> None:
        source = (app.ROOT / "app.py").read_text(encoding="utf-8")
        segment = source.split('if parsed.path == "/api/editor-transfer":', 1)[1]
        segment = segment.split('if parsed.path == "/api/server-browser/open":', 1)[0]
        inject = segment.index('current_post["imageManifest"] = active_manifest')
        freeze = segment.index("build_frozen_publish_package(")
        self.assertLess(inject, freeze)
        self.assertNotIn("finalize_tistory_variant(", segment)
        self.assertNotIn("finalize_naver_draft(", segment)
        self.assertNotIn("build_final_document_image_manifest(", segment)
        self.assertNotIn("activate_ready_manifest_from_lineage(", segment)
        self.assertIn('JOB_STORE.article_bundle(draft_id, platform=platform)', segment)
        self.assertIn('"code": "publish_package_freeze_failed"', segment)

    def test_frozen_publish_package_integrity_detects_mutation_and_missing_coverage(self) -> None:
        package = {
            "schemaVersion": 1,
            "articleId": "article-1",
            "platform": "naver",
            "revisionHash": "doc-1",
            "manifestRevisionId": "manifest-1",
            "settingsHash": "settings-1",
            "title": "확정 제목",
            "html": "<article><p>본문</p></article>",
            "images": [
                {"assetId": "hero"}, {"assetId": "body-1"},
                {"assetId": "body-2"}, {"assetId": "body-3"},
            ],
            "expected": {
                "totalImageCount": 4,
                "bodyImageCount": 3,
                "representativeAssetId": "hero",
            },
        }
        package["packageHash"] = app.publish_package_hash(package)
        self.assertEqual(app.verify_frozen_publish_package(
            package,
            article_id="article-1",
            platform="naver",
            revision_hash="doc-1",
            manifest_revision_id="manifest-1",
            settings_hash="settings-1",
        ), [])
        duplicate = copy.deepcopy(package)
        duplicate["images"][-1] = {"assetId": "body-1"}
        duplicate["packageHash"] = app.publish_package_hash(duplicate)
        duplicate_issues = app.verify_frozen_publish_package(
            duplicate,
            article_id="article-1",
            platform="naver",
            revision_hash="doc-1",
            manifest_revision_id="manifest-1",
            settings_hash="settings-1",
        )
        self.assertIn("publish_package_duplicate_images", duplicate_issues)
        self.assertIn("publish_package_body_images_missing", duplicate_issues)
        package["title"] = "변조된 제목"
        self.assertIn("publish_package_hash_mismatch", app.verify_frozen_publish_package(
            package,
            article_id="article-1",
            platform="naver",
            revision_hash="doc-1",
            manifest_revision_id="manifest-1",
            settings_hash="settings-1",
        ))

    def test_frozen_publish_package_treats_ready_manifest_binding_as_authoritative(self) -> None:
        source = inspect.getsource(app.build_frozen_publish_package)
        self.assertIn('"sourceDecision": str(placement.get("decision") or "")', source)
        self.assertIn('"decision": "include"', source)
        self.assertIn("A READY active manifest is the authoritative image selection", source)

    def test_publish_settings_hash_is_stable_across_input_key_order(self) -> None:
        left = {"visibility": "public", "categoryId": "7", "commentsAllowed": True}
        right = {"commentsAllowed": True, "categoryId": "7", "visibility": "public"}
        self.assertEqual(app.publish_settings_hash(left), app.publish_settings_hash(right))

    def test_provider_prompt_applies_manifest_negative_constraints(self) -> None:
        source = inspect.getsource(app.laozhang_image_asset)
        self.assertIn("[필수 금지 요소]", source)
        self.assertIn('payload.get("negativePrompt")', source)

    def test_verified_reference_cover_uses_image_edit_endpoint(self) -> None:
        captured: dict[str, object] = {}

        class FakeResponse:
            def __enter__(self): return self
            def __exit__(self, *_): return False
            def read(self):
                encoded = app.base64.b64encode(b"generated-image-bytes").decode("ascii")
                return json.dumps({"data": [{"b64_json": encoded}]}).encode("utf-8")

        def fake_urlopen(request, timeout=300):
            captured["url"] = request.full_url
            captured["contentType"] = request.headers.get("Content-type")
            captured["body"] = request.data
            return FakeResponse()

        with tempfile.TemporaryDirectory() as temporary, patch.dict(
            os.environ,
            {"LAOZHANG_API_KEY": "unit-key", "BLOGFLOW_IMAGE_MODEL": "gpt-image-2"},
            clear=False,
        ), patch.object(app, "MEDIA_DIR", Path(temporary)), patch.object(
            app, "ASSETS_FILE", Path(temporary) / "assets.json",
        ), patch.object(
            app, "config_data", return_value={"image": {"source": "laozhang", "model": "gpt-image-2"}},
        ), patch.object(
            app, "_download_generation_reference", return_value=(b"official-product", "image/jpeg", "jpg"),
        ), patch.object(app, "urlopen", side_effect=fake_urlopen):
            result = app.laozhang_image_asset({
                "prompt": "코푸 시럽 완성형 건강 정보 대표이미지를 만든다.",
                "role": app.REPRESENTATIVE_IMAGE_ROLE,
                "renderer": app.REFERENCE_EDITORIAL_COVER_RENDERER,
                "coverStyleProfile": app.REFERENCE_EDITORIAL_STYLE_PROFILE,
                "coverText": {"headline": "코푸 시럽", "sublabel": "효능 · 사용법 · 주의사항"},
                "intendedText": ["코푸 시럽", "효능 · 사용법 · 주의사항"],
                "textFree": False,
                "allowText": True,
                "referenceImageUrls": ["https://official.example/product.jpg"],
                "referenceMode": app.VERIFIED_REFERENCE_SCENE_MODE,
                "referenceUsage": "reference",
                "sourceAssetMode": "reference_asset",
                "sourceAssetVerified": True,
                "productionMode": app.REFERENCE_GUIDED_PRODUCTION_MODE,
            })

        self.assertTrue(str(captured["url"]).endswith("/images/edits"))
        self.assertIn("multipart/form-data", str(captured["contentType"]))
        self.assertIn(b"official-product-reference.jpg", captured["body"])
        self.assertIn("코푸 시럽".encode("utf-8"), captured["body"])
        self.assertIn("효능 · 사용법 · 주의사항".encode("utf-8"), captured["body"])
        self.assertEqual(result["status"], "generated")
        self.assertTrue(result["referenceApplied"])

    def test_reference_audit_rejects_mismatch_and_pasted_card(self) -> None:
        reasons = app._generated_image_retry_reasons({
            "actualAuditStatus": "inspected",
            "topicFitScore": 0.95,
            "visualDefects": [],
            "visibleText": "",
            "sourceAssetMode": "reference_asset",
            "referenceMode": app.VERIFIED_REFERENCE_SCENE_MODE,
            "referenceApplied": True,
            "productReferenceAuditStatus": "inspected",
            "productReferenceMatchScore": 0.41,
            "productReferenceShapeMatch": False,
            "productReferenceColorMatch": True,
            "productReferenceIdentityMismatch": True,
            "productReferencePastedCardVisible": True,
        })

        self.assertIn("verified_product_reference_mismatch", reasons)
        self.assertIn("pasted_product_card_layout", reasons)

    def test_full_editorial_cover_rejects_bad_korean_hierarchy_and_broken_icons(self) -> None:
        asset = {
            "role": app.REPRESENTATIVE_IMAGE_ROLE,
            "renderer": app.REFERENCE_EDITORIAL_COVER_RENDERER,
            "fullAiEditorialCover": True,
            "scenePurpose": "verified_product_editorial_cover",
            "productIdentityMode": "verified_reference_scene",
            "actualDescription": "a red medicine pouch and matching retail package",
            "actualAuditStatus": "inspected",
            "topicFitScore": 0.95,
            "topicFitScore": 0.95,
            "visualDefects": [],
            "coverTextAuditStatus": "inspected",
            "coverTextMatch": False,
            "coverTextMissing": ["효능 · 사용법 · 주의사항"],
            "coverUnexpectedProminentText": ["효눙 사용법"],
            "coverHeadlineReadabilityScore": 0.51,
            "coverThumbnailHierarchyScore": 0.48,
            "coverCheapTemplateVisible": True,
            "coverBrokenIconVisible": True,
            "coverTinyProductVisible": True,
        }

        reasons = app._generated_image_retry_reasons(asset)

        self.assertIn("cover_text_mismatch", reasons)
        self.assertIn("cover_thumbnail_hierarchy_mismatch", reasons)
        self.assertIn("cheap_cover_template", reasons)
        self.assertIn("broken_cover_icon", reasons)
        self.assertFalse(app._representative_cover_passed_pixel_contract(asset))

    def test_full_editorial_cover_accepts_exact_two_text_groups(self) -> None:
        asset = {
            "role": app.REPRESENTATIVE_IMAGE_ROLE,
            "renderer": app.REFERENCE_EDITORIAL_COVER_RENDERER,
            "fullAiEditorialCover": True,
            "actualAuditStatus": "inspected",
            "coverTextAuditStatus": "inspected",
            "coverTextMatch": True,
            "coverTextMissing": [],
            "coverUnexpectedProminentText": [],
            "coverHeadlineReadabilityScore": 0.95,
            "coverThumbnailHierarchyScore": 0.92,
            "coverCheapTemplateVisible": False,
            "coverBrokenIconVisible": False,
            "coverTinyProductVisible": False,
        }

        self.assertTrue(app._representative_cover_passed_pixel_contract(asset))
        self.assertNotIn("scene_role_violation", app._generated_image_retry_reasons(asset))
        self.assertEqual(
            app._missing_cover_text(
                ["코푸 시럽", "효능 · 사용법 · 주의사항"],
                "코푸시럽 / 효능 사용법 주의사항",
            ),
            [],
        )

    def test_ambiguous_provider_timeout_is_not_automatically_retried(self) -> None:
        failed = {"status": "failed", "message": "read operation timed out"}
        with patch.object(app, "_request_image_from_provider", return_value=failed) as provider:
            result = app._generate_image_with_provider_retries("laozhang", {"prompt": "안전한 보관 장면"})
        self.assertEqual(provider.call_count, 1)
        self.assertTrue(result["automaticRetrySuppressed"])
        self.assertEqual(result["executionState"], "ambiguous_outcome")

    def test_local_verified_product_asset_satisfies_paid_api_contract(self) -> None:
        issues = app._image_prompt_contract_issues([{
            "role": "detail",
            "prompt": "운영자가 검증한 제품 원본을 그대로 사용한다.",
            "sourceAssetRequired": True,
            "sourceAssetMode": "direct_verified_product_asset",
            "sourceAssetFile": "uploads/verified-product.png",
        }])

        self.assertEqual(issues, [])

    def test_old_post_is_shadow_enriched_when_manifest_is_missing(self) -> None:
        source = (app.ROOT / "app.py").read_text(encoding="utf-8")
        self.assertIn('not post.get("document") or not post.get("imageManifest")', source)

    def test_sqlite_article_metadata_persists_manifest_revision(self) -> None:
        source = (app.ROOT / "job_store.py").read_text(encoding="utf-8")
        self.assertIn('"imageManifest": draft.get("imageManifest") or {}', source)
        self.assertIn('"productIdentitySet": draft.get("productIdentitySet") or {}', source)


class ImageRevisionStoreTests(unittest.TestCase):
    def _store(self, db_path: Path) -> JobStore:
        store = JobStore(db_path)
        store.save_article_bundle("article", {"id": "article", "title": "제목"}, {
            "revisionHash": "doc-1",
            "document": {"schemaVersion": 3, "revisionHash": "doc-1", "blocks": []},
            "qualityGateV2": {"state": "manual_hold"},
            "sourceRecords": [], "evidenceItems": [], "claimLedger": {"claims": []},
        })
        return store

    def _identity(self) -> dict:
        return {"schemaVersion": 1, "revisionId": "identity-1", "subjects": []}

    def _manifest(self, revision: str) -> dict:
        slots = []
        for index, (slot_id, layout) in enumerate((("hero", "hero"), ("usage", "body"), ("warning", "body"), ("storage", "body"))):
            slots.append({
                "slotId": slot_id, "layoutRole": layout,
                "semanticIntent": "context" if layout == "hero" else slot_id,
                "sectionId": "" if layout == "hero" else f"sec-{slot_id}",
                "sourcePolicy": "context_only", "sourceAssetMode": "context_only",
                "productionMode": "generated_scene", "executionState": "validated",
                "selectedBinding": {"assetId": f"asset-{revision}-{slot_id}", "immutableAsset": True},
                "validation": {"visual": "passed", "placement": "passed"},
            })
        return {
            "schemaVersion": 1, "manifestRevisionId": revision,
            "documentRevisionId": "doc-1", "identityRevisionId": "identity-1",
            "previousManifestRevisionId": "", "lifecycle": "draft",
            "coveragePolicy": {"requiredHeroCount": 1, "requiredBodyCount": 3},
            "readiness": {"state": "ready", "ready": True}, "slots": slots,
        }

    def test_latest_incomplete_image_revision_returns_durable_candidate(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            store = self._store(Path(temporary) / "store.db")
            manifest = self._manifest("manifest-partial")
            manifest["readiness"] = {"state": "partial", "ready": False}
            store.persist_image_revision("article", self._identity(), manifest)

            latest = store.latest_incomplete_image_revision("article")

        self.assertEqual(latest["manifestRevisionId"], "manifest-partial")
        self.assertEqual(latest["persistedReadiness"], "partial")

    def test_publish_package_is_immutable_for_document_manifest_and_settings(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            store = self._store(Path(temporary) / "store.db")
            manifest = self._manifest("manifest-ready")
            store.persist_image_revision("article", self._identity(), manifest)
            package = {
                "articleId": "article",
                "platform": "naver",
                "revisionHash": "doc-1",
                "manifestRevisionId": "manifest-ready",
                "settingsHash": "settings-1",
                "packageHash": "package-1",
                "title": "확정 제목",
            }
            self.assertEqual(store.save_publish_package(package)["title"], "확정 제목")
            self.assertEqual(store.save_publish_package(dict(package))["packageHash"], "package-1")
            with self.assertRaisesRegex(ValueError, "immutable publish package conflict"):
                store.save_publish_package({**package, "title": "뒤에서 덮어쓴 제목"})
            loaded = store.publish_package(
                "article", "naver", "doc-1", "manifest-ready", "settings-1",
            )
        self.assertEqual(loaded["title"], "확정 제목")

    def test_incomplete_package_resume_reuses_only_contract_identical_validated_slots(self) -> None:
        slot_base = {
            "layoutRole": "body", "semanticIntent": "usage", "requestedSemanticIntent": "usage",
            "productType": "liquid", "sourceAssetMode": "context_only", "sourceAsset": None,
            "productionMode": "generated_scene", "productIdentityMode": "context_without_recreated_product",
            "negativePrompt": "fake package",
        }
        planning = {
            "articleId": "article", "manifestRevisionId": "planning-manifest",
            "documentRevisionId": "doc", "identityRevisionId": "identity",
            "slots": [
                {**slot_base, "slotId": "good", "sectionId": "good-sec", "prompt": "good scene"},
                {**slot_base, "slotId": "failed", "sectionId": "failed-sec", "prompt": "failed scene"},
            ],
        }
        previous = copy.deepcopy(planning)
        previous["manifestRevisionId"] = "previous-manifest"
        previous["slots"][0].update({
            "executionState": "validated", "selectedBinding": {"assetId": "asset-good"},
            "legacyPrompt": {"generationRevision": 0},
        })
        previous["slots"][1].update({
            "executionState": "rejected", "selectedBinding": None,
            "legacyPrompt": {"generationRevision": 2},
        })
        prompts = [
            {"role": "context", "sectionId": "good-sec", "prompt": "good scene"},
            {"role": "action", "sectionId": "failed-sec", "prompt": "failed scene"},
        ]
        with patch.object(app, "asset_record_by_id", return_value={
            "id": "asset-good", "status": "generated", "manifestSlotId": "good",
        }), patch.object(app.JOB_STORE, "latest_image_execution", return_value={
            "state": "rejected", "attempt_count": 1,
            "error": {"message": "empty_body_template"},
        }):
            revised, reusable = app.resume_incomplete_image_package(prompts, planning, previous)

        self.assertEqual([item["id"] for item in reusable], ["asset-good"])
        self.assertNotIn("generationRevision", revised[0])
        self.assertEqual(revised[1]["generationRevision"], 3)
        self.assertEqual(revised[1]["batchRepairPass"], "missing_slot_context_fallback_v1")
        self.assertNotEqual(revised[1]["prompt"], "failed scene")

    def test_incomplete_package_revalidates_matching_product_free_context_asset(self) -> None:
        slot_base = {
            "layoutRole": "body", "semanticIntent": "warning", "requestedSemanticIntent": "warning",
            "productType": "tablet", "sourceAssetMode": "context_only", "sourceAsset": None,
            "productionMode": "generated_scene", "productIdentityMode": "context_without_recreated_product",
            "negativePrompt": "fake package",
        }
        planning = {
            "articleId": "article", "manifestRevisionId": "planning-manifest",
            "documentRevisionId": "doc", "identityRevisionId": "identity",
            "slots": [{**slot_base, "slotId": "warning", "sectionId": "warning-sec", "prompt": "meal scene"}],
        }
        previous = copy.deepcopy(planning)
        previous["manifestRevisionId"] = "previous-manifest"
        previous["slots"][0].update({
            "executionState": "rejected", "selectedBinding": None,
            "legacyPrompt": {"generationRevision": 1},
        })
        prompt = {
            "role": "decision", "sectionId": "warning-sec", "prompt": "meal scene",
            "section": "위장 보호를 위한 복용 방법(식후 복용, 충분한 물)",
            "scenePurpose": "warning_checklist", "sourceAssetMode": "context_only",
        }
        rejected_asset = {
            **prompt, "id": "rejected-context", "status": "rejected_after_pixel_audit",
            "actualAuditStatus": "inspected", "topicFitScore": 0.1,
            "visualDefects": ["unrelated_scene"],
            "actualDescription": "An adult holds her stomach after a meal beside a glass of water.",
        }
        with patch.object(app.JOB_STORE, "latest_image_execution", return_value={
            "state": "rejected", "asset_id": "rejected-context", "error": {"message": "topic_mismatch"},
        }), patch.object(app, "asset_record_by_id", return_value=rejected_asset), patch.object(
            app, "upsert_asset_record",
        ) as upsert:
            revised, reusable = app.resume_incomplete_image_package([prompt], planning, previous)

        self.assertEqual([item["id"] for item in reusable], ["rejected-context"])
        self.assertEqual(reusable[0]["status"], "generated")
        self.assertTrue(reusable[0]["revalidatedFromRejected"])
        self.assertNotIn("generationRevision", revised[0])
        upsert.assert_called_once()

    def test_incomplete_package_rebinds_identical_slot_across_document_revisions(self) -> None:
        slot_contract = {
            "layoutRole": "body", "semanticIntent": "usage", "requestedSemanticIntent": "usage",
            "sectionId": "usage-sec", "productType": "tablet", "sourceAssetMode": "context_only",
            "sourceAsset": None, "productionMode": "generated_scene",
            "productIdentityMode": "context_without_recreated_product",
            "separateProductIdentitySlotId": "", "prompt": "water glass scene", "negativePrompt": "package",
        }
        planning = {
            "articleId": "article", "manifestRevisionId": "new-manifest",
            "documentRevisionId": "new-doc", "identityRevisionId": "identity",
            "slots": [{**slot_contract, "slotId": "new-slot"}],
        }
        previous = {
            "articleId": "article", "manifestRevisionId": "old-manifest",
            "documentRevisionId": "old-doc", "identityRevisionId": "identity",
            "slots": [{
                **slot_contract, "slotId": "old-slot", "executionState": "validated",
                "selectedBinding": {"assetId": "usage-asset"}, "legacyPrompt": {},
            }],
        }
        prompts = [{
            "role": "action", "sectionId": "usage-sec", "prompt": "water glass scene",
            "sourceAssetMode": "context_only",
        }]
        with patch.object(app, "asset_record_by_id", return_value={
            "id": "usage-asset", "status": "generated", "manifestSlotId": "old-slot",
        }):
            revised, reusable = app.resume_incomplete_image_package(prompts, planning, previous)

        self.assertEqual(revised, prompts)
        self.assertEqual([item["id"] for item in reusable], ["usage-asset"])
        self.assertEqual(reusable[0]["manifestSlotId"], "new-slot")
        self.assertEqual(reusable[0]["reboundFromManifestSlotId"], "old-slot")

    def test_store_accepts_reference_guided_cover_production_mode(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            store = self._store(Path(temporary) / "store.db")
            manifest = self._manifest("manifest-reference-cover")
            hero = manifest["slots"][0]
            hero.update({
                "sourcePolicy": "reference_asset",
                "sourceAssetMode": "reference_asset",
                "productionMode": "reference_guided_scene",
            })

            stored = store.persist_image_revision("article", self._identity(), manifest)
            with store._session() as connection:
                mode = connection.execute(
                    "SELECT production_mode FROM manifest_slot_bindings "
                    "WHERE article_id=? AND manifest_revision_hash=? AND slot_id=?",
                    ("article", "manifest-reference-cover", "hero"),
                ).fetchone()[0]

            self.assertEqual(stored, "manifest-reference-cover")
            self.assertEqual(mode, "reference_guided_scene")

    def test_store_migrates_legacy_manifest_slot_production_mode_check(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            db_path = Path(temporary) / "legacy-store.db"
            store = self._store(db_path)
            with store._session() as connection:
                connection.execute("PRAGMA foreign_keys = OFF")
                connection.executescript(
                    """
                    DROP INDEX IF EXISTS uq_manifest_one_hero;
                    DROP TABLE manifest_slot_bindings;
                    CREATE TABLE manifest_slot_bindings (
                        article_id TEXT NOT NULL,
                        manifest_revision_hash TEXT NOT NULL,
                        slot_id TEXT NOT NULL,
                        slot_order INTEGER NOT NULL CHECK(slot_order >= 0),
                        layout_role TEXT NOT NULL CHECK(layout_role IN ('hero','body')),
                        semantic_intent TEXT NOT NULL,
                        target_section_id TEXT NOT NULL DEFAULT '',
                        source_policy TEXT NOT NULL CHECK(source_policy IN ('direct_verified_product_asset','reference_asset','context_only')),
                        production_mode TEXT NOT NULL CHECK(production_mode IN ('direct_copy','deterministic_composite','generated_scene')),
                        binding_state TEXT NOT NULL CHECK(binding_state IN ('unbound','validated','rejected','human_hold')),
                        selected_asset_id TEXT NOT NULL DEFAULT '',
                        payload_json TEXT NOT NULL CHECK(json_valid(payload_json)),
                        PRIMARY KEY(article_id, manifest_revision_hash, slot_id)
                    );
                    CREATE UNIQUE INDEX uq_manifest_one_hero
                        ON manifest_slot_bindings(article_id, manifest_revision_hash)
                        WHERE layout_role='hero';
                    """
                )
                connection.execute(
                    "INSERT INTO job_events(job_id, stage, status, message, progress, created_at) "
                    "VALUES('legacy-missing-job', 'legacy', 'failed', '', 0, '2026-08-09T00:00:00+09:00')"
                )
                connection.execute("PRAGMA foreign_keys = ON")

            migrated = JobStore(db_path)
            with migrated._session() as connection:
                table_sql = connection.execute(
                    "SELECT sql FROM sqlite_master WHERE type='table' AND name='manifest_slot_bindings'"
                ).fetchone()[0]
                migration = connection.execute(
                    "SELECT 1 FROM migrations WHERE name='manifest-slot-reference-guided-scene-v1'"
                ).fetchone()

            self.assertIn("reference_guided_scene", table_sql)
            self.assertIsNotNone(migration)

    def test_ready_activation_is_atomic_and_enqueues_same_revision_for_both_platforms(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            store = self._store(Path(temporary) / "store.db")
            manifest = self._manifest("manifest-a")
            store.persist_image_revision("article", self._identity(), manifest)
            active = store.activate_image_revision("article", "manifest-a", expected_pointer_version=0)
            self.assertEqual(active["manifestRevisionId"], "manifest-a")
            with store._session() as connection:
                renders = connection.execute(
                    "SELECT platform, manifest_revision_hash FROM platform_render_executions ORDER BY platform"
                ).fetchall()
                outbox_count = connection.execute("SELECT COUNT(*) FROM outbox_events").fetchone()[0]
            self.assertEqual([(row["platform"], row["manifest_revision_hash"]) for row in renders], [("naver", "manifest-a"), ("tistory", "manifest-a")])
            self.assertEqual(outbox_count, 2)
            store.activate_image_revision("article", "manifest-a")
            store.persist_image_revision("article", self._identity(), active)
            with store._session() as connection:
                self.assertEqual(connection.execute("SELECT COUNT(*) FROM outbox_events").fetchone()[0], 2)

    def test_activation_retry_of_same_revision_is_idempotent_with_stale_cas(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            store = self._store(Path(temporary) / "store.db")
            store.persist_image_revision("article", self._identity(), self._manifest("manifest-a"))
            first = store.activate_image_revision("article", "manifest-a", expected_pointer_version=0)
            retried = store.activate_image_revision(
                "article", "manifest-a",
                expected_pointer_version=0,
                expected_previous_manifest_hash="",
            )
            self.assertEqual(first["manifestRevisionId"], retried["manifestRevisionId"])
            self.assertEqual(retried["pointerVersion"], 1)

    def test_definitively_failed_image_execution_can_resume_after_configuration_fix(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            store = self._store(Path(temporary) / "store.db")
            store.persist_image_revision("article", self._identity(), self._manifest("manifest"))
            first = store.begin_image_execution(
                "article", "manifest", "hero",
                operation="generate_and_validate",
                idempotency_key="same-request",
                request_hash="request-hash",
            )
            self.assertTrue(first["created"])
            store.finish_image_execution("same-request", "failed", error={"message": "configuration"})
            resumed = store.begin_image_execution(
                "article", "manifest", "hero",
                operation="generate_and_validate",
                idempotency_key="same-request",
                request_hash="request-hash",
            )
            self.assertTrue(resumed["created"])
            self.assertEqual(resumed["state"], "running")
            self.assertEqual(resumed["attempt_count"], 2)

    def test_inactive_planning_parent_is_not_used_as_active_pointer_cas(self) -> None:
        manifest = {
            "manifestRevisionId": "ready-manifest",
            "previousManifestRevisionId": "inactive-planning-manifest",
        }
        with (
            patch.object(app.JOB_STORE, "active_image_revision", return_value={}),
            patch.object(
                app.JOB_STORE, "activate_image_revision",
                return_value={"manifestRevisionId": "ready-manifest", "pointerVersion": 1},
            ) as activate,
        ):
            result = app.activate_ready_manifest_from_lineage("article", manifest)
        self.assertEqual(result["manifestRevisionId"], "ready-manifest")
        activate.assert_called_once_with(
            "article", "ready-manifest",
            expected_pointer_version=0,
            expected_previous_manifest_hash="",
            platforms=("naver", "tistory"),
        )

    def test_lineage_helper_accepts_active_grandparent_behind_planning_revision(self) -> None:
        manifest = {
            "manifestRevisionId": "ready-manifest",
            "previousManifestRevisionId": "inactive-planning-manifest",
        }
        with (
            patch.object(
                app.JOB_STORE,
                "active_image_revision",
                return_value={"manifestRevisionId": "active-manifest", "pointerVersion": 3},
            ),
            patch.object(app.JOB_STORE, "image_revision_has_ancestor", return_value=True) as lineage,
            patch.object(
                app.JOB_STORE,
                "activate_image_revision",
                return_value={"manifestRevisionId": "ready-manifest", "pointerVersion": 4},
            ) as activate,
        ):
            result = app.activate_ready_manifest_from_lineage("article", manifest)
        self.assertEqual(result["manifestRevisionId"], "ready-manifest")
        lineage.assert_called_once_with("article", "ready-manifest", "active-manifest")
        activate.assert_called_once_with(
            "article", "ready-manifest",
            expected_pointer_version=3,
            expected_previous_manifest_hash="active-manifest",
            platforms=("naver", "tistory"),
        )

    def test_lineage_helper_rejects_a_real_concurrent_active_revision(self) -> None:
        manifest = {
            "manifestRevisionId": "ready-manifest",
            "previousManifestRevisionId": "expected-active",
        }
        with (
            patch.object(
                app.JOB_STORE, "active_image_revision",
                return_value={"manifestRevisionId": "other-active", "pointerVersion": 4},
            ),
            patch.object(app.JOB_STORE, "activate_image_revision") as activate,
            patch.object(app.JOB_STORE, "image_revision_has_ancestor", return_value=False),
        ):
            with self.assertRaisesRegex(RuntimeError, "concurrent image manifest activation"):
                app.activate_ready_manifest_from_lineage("article", manifest)
        activate.assert_not_called()

    def test_concurrent_repairs_only_one_can_replace_expected_empty_pointer(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            db_path = Path(temporary) / "store.db"
            first = self._store(db_path)
            second = JobStore(db_path)
            for revision in ("manifest-a", "manifest-b"):
                first.persist_image_revision("article", self._identity(), self._manifest(revision))
            def activate(revision: str) -> str:
                try:
                    second.activate_image_revision(
                        "article", revision, expected_pointer_version=0,
                        expected_previous_manifest_hash="",
                    )
                    return "ok"
                except RuntimeError:
                    return "conflict"
            with ThreadPoolExecutor(max_workers=2) as pool:
                outcomes = list(pool.map(activate, ("manifest-a", "manifest-b")))
            self.assertEqual(sorted(outcomes), ["conflict", "ok"])

    def test_outbox_failure_rolls_back_active_pointer_and_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            store = self._store(Path(temporary) / "store.db")
            store.persist_image_revision("article", self._identity(), self._manifest("manifest-a"))
            with store._session() as connection:
                connection.execute(
                    """CREATE TRIGGER fail_render_outbox BEFORE INSERT ON outbox_events
                    WHEN NEW.event_type='platform_render_requested' BEGIN SELECT RAISE(ABORT, 'injected'); END"""
                )
            with self.assertRaises(Exception):
                store.activate_image_revision("article", "manifest-a", expected_pointer_version=0)
            self.assertEqual(store.active_image_revision("article"), {})
            with store._session() as connection:
                lifecycle = connection.execute(
                    "SELECT lifecycle FROM image_manifest_revisions WHERE manifest_revision_hash='manifest-a'"
                ).fetchone()[0]
                self.assertEqual(lifecycle, "draft")

    def test_image_execution_idempotency_blocks_duplicate_paid_request(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            store = self._store(Path(temporary) / "store.db")
            store.persist_image_revision("article", self._identity(), self._manifest("manifest-a"))
            first = store.begin_image_execution(
                "article", "manifest-a", "hero", operation="generate_and_validate",
                idempotency_key="image-key", request_hash="request-hash",
            )
            second = store.begin_image_execution(
                "article", "manifest-a", "hero", operation="generate_and_validate",
                idempotency_key="image-key", request_hash="request-hash",
            )
            self.assertTrue(first["created"])
            self.assertFalse(second["created"])
            self.assertTrue(store.finish_image_execution("image-key", "ambiguous_outcome", error={"message": "timeout"}))
            latest = store.latest_image_execution("article", "manifest-a", "hero")
            self.assertEqual(latest["state"], "ambiguous_outcome")
            self.assertEqual(latest["error"]["message"], "timeout")

    def test_outbox_key_lease_prevents_duplicate_renderer_and_supports_dead_letter(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            store = self._store(Path(temporary) / "store.db")
            store.persist_image_revision("article", self._identity(), self._manifest("manifest-a"))
            store.activate_image_revision("article", "manifest-a", expected_pointer_version=0)
            event_key = "render:article:manifest-a:naver"
            first = store.claim_outbox_event_by_key(event_key, "worker-1")
            second = store.claim_outbox_event_by_key(event_key, "worker-2")
            self.assertEqual(first["state"], "processing")
            self.assertEqual(second["locked_by"], "worker-1")
            self.assertTrue(store.finish_outbox_event(first["event_id"], success=False, error="invalid section", retryable=False))
            self.assertEqual(store.claim_outbox_event_by_key(event_key, "worker-3")["state"], "dead_letter")

    def test_explicit_retry_requeues_dead_letter_without_erasing_attempt_history(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            store = self._store(Path(temporary) / "store.db")
            store.persist_image_revision("article", self._identity(), self._manifest("manifest-a"))
            store.activate_image_revision("article", "manifest-a", expected_pointer_version=0)
            event_key = "render:article:manifest-a:naver"
            first = store.claim_outbox_event_by_key(event_key, "worker-1")
            self.assertTrue(store.finish_outbox_event(
                first["event_id"], success=False, error="old renderer rejected asset", retryable=False,
            ))

            self.assertTrue(store.requeue_dead_letter_event(
                event_key, reason="manual_editor_transfer:naver",
            ))
            retried = store.claim_outbox_event_by_key(event_key, "worker-2")
            self.assertEqual(retried["state"], "processing")
            self.assertEqual(retried["attempts"], 2)
            self.assertIn("manual_editor_transfer:naver", retried["last_error"])
            self.assertIn("old renderer rejected asset", retried["last_error"])
            self.assertFalse(store.requeue_dead_letter_event(event_key))

    def test_expired_outbox_lease_is_reclaimed_but_live_lease_is_not(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            store = self._store(Path(temporary) / "store.db")
            store.persist_image_revision("article", self._identity(), self._manifest("manifest-a"))
            store.activate_image_revision("article", "manifest-a", expected_pointer_version=0)
            event_key = "render:article:manifest-a:naver"
            first = store.claim_outbox_event_by_key(event_key, "worker-1")
            live = store.claim_outbox_event_by_key(event_key, "worker-2")
            self.assertEqual(live["locked_by"], "worker-1")
            with store._session() as connection:
                connection.execute(
                    "UPDATE outbox_events SET locked_at='2000-01-01T00:00:00+00:00' WHERE event_key=?",
                    (event_key,),
                )
            reclaimed = store.claim_outbox_event_by_key(event_key, "worker-2")
            self.assertEqual(reclaimed["state"], "processing")
            self.assertEqual(reclaimed["locked_by"], "worker-2")
            self.assertEqual(reclaimed["attempts"], int(first["attempts"]) + 1)

    def test_successful_session_handoff_closes_processing_outbox_event(self) -> None:
        event = {"event_id": 17, "state": "processing"}
        with (
            patch.object(app.JOB_STORE, "transition_platform_render", return_value=True) as transition,
            patch.object(app.JOB_STORE, "finish_outbox_event", return_value=True) as finish,
            patch.object(app.JOB_STORE, "complete_outbox_event") as complete,
        ):
            self.assertTrue(app.complete_platform_render_handoff(
                "article", "manifest-a", "tistory", event,
            ))
        transition.assert_called_once_with("article", "manifest-a", "tistory", "verified")
        finish.assert_called_once_with(17, success=True)
        complete.assert_not_called()

    def test_mfds_product_asset_stays_direct_product_identity(self) -> None:
        identity = app.build_product_identity_set(
            "베아로반연고", "베아로반연고 식별",
            [{"collectionProvider": "MFDS DrugPrdtPrmsnInfoService07", "itemName": "베아로반연고", "dosageForm": "연고", "referenceImageUrl": "https://example.test/mfds.png"}],
        )
        prompts = [{"role": "detail", "scenePurpose": "dosage_form_identity", "sectionId": "sec", "prompt": "제품 식별"}]
        manifest = app.build_image_manifest_revision(
            article_id="article", document_revision_id="doc", identity_set=identity,
            prompts=prompts,
            assets=[], required_body_count=3,
        )
        slot = manifest["slots"][0]
        self.assertTrue(manifest["productVisualEssential"])
        self.assertEqual(slot["requestedSemanticIntent"], "product_identity")
        self.assertEqual(slot["semanticIntent"], "product_identity")
        self.assertEqual(slot["sourceAssetMode"], "direct_verified_product_asset")
        self.assertEqual(slot["sourceAsset"], "https://example.test/mfds.png")
        self.assertEqual(slot["fallbackReason"], "")
        self.assertEqual(slot["validation"]["source"], "verified")
        generated_prompt = app.image_manifest_generation_prompts(manifest)[0]
        self.assertEqual(generated_prompt["scenePurpose"], "dosage_form_identity")
        self.assertEqual(generated_prompt["sourceAssetMode"], "direct_verified_product_asset")
        self.assertEqual(generated_prompt["referenceImageUrls"], ["https://example.test/mfds.png"])

    def test_manifest_links_product_free_administration_to_verified_identity_slot(self) -> None:
        identity = app.build_product_identity_set(
            "코푸시럽", "코푸시럽 복용 전 확인",
            [{
                "collectionProvider": "MFDS DrugPrdtPrmsnInfoService07",
                "itemName": "코푸시럽",
                "dosageForm": "시럽",
                "referenceImageUrl": "https://example.test/kofu.png",
            }],
        )
        prompts = [
            {
                "role": "detail", "scenePurpose": "dosage_form_identity",
                "sectionId": "identity", "prompt": "공식 제품 식별",
            },
            {
                "role": "action", "scenePurpose": "administration_context",
                "sectionId": "administration", "prompt": "전용 투약도구로 계량",
                "productIdentityMode": "context_with_separate_product_asset",
                "referenceMode": "context_with_separate_product_asset",
            },
        ]
        manifest = app.build_image_manifest_revision(
            article_id="article", document_revision_id="doc", identity_set=identity,
            prompts=prompts, assets=[], required_body_count=2,
        )
        identity_slot = next(slot for slot in manifest["slots"] if slot["semanticIntent"] == "product_identity")
        action_slot = next(slot for slot in manifest["slots"] if slot["legacyRole"] == "action")

        self.assertEqual(action_slot["sourceAssetMode"], "context_only")
        self.assertEqual(action_slot["productIdentityMode"], "context_with_separate_product_asset")
        self.assertEqual(action_slot["separateProductIdentitySlotId"], identity_slot["slotId"])
        generated_prompt = next(
            item for item in app.image_manifest_generation_prompts(manifest)
            if item["manifestSlotId"] == action_slot["slotId"]
        )
        self.assertEqual(generated_prompt["productIdentityMode"], "context_with_separate_product_asset")
        self.assertEqual(generated_prompt["separateProductIdentitySlotId"], identity_slot["slotId"])


class CanonicalPlatformRendererTests(unittest.TestCase):
    def test_image_contract_preserves_platform_section_remap_metadata(self) -> None:
        contract = build_image_contract(
            {
                "id": "platform-remap",
                "generatedImages": [{
                    "assetId": "body-image",
                    "file": "body-image.png",
                    "sectionId": "target-section",
                    "sourceSectionId": "source-section",
                    "platformRewriteRemapped": True,
                    "status": "approved",
                }],
            },
            [{"sectionId": "target-section", "heading": "새 플랫폼 소제목"}],
            platform="tistory",
        )
        placement = contract["placements"][0]
        self.assertEqual(placement["sourceSectionId"], "source-section")
        self.assertEqual(placement["targetSectionId"], "target-section")
        self.assertTrue(placement["platformRewriteRemapped"])

    def test_independent_platform_sections_remap_shared_image_placements(self) -> None:
        source_ids = [f"source-{index}" for index in range(5)]
        target_ids = [f"target-{index}" for index in range(5)]
        asset_ids = ["asset-a", "asset-b", "asset-c"]
        parent = {
            "documentV3": {"blocks": [
                {"type": "heading", "level": 2, "sectionId": section_id}
                for section_id in source_ids
            ]},
            "generatedImages": [{"assetId": asset_id, "file": f"{asset_id}.png"} for asset_id in asset_ids],
            "imageManifest": {"slots": [
                {"layoutRole": "body", "sectionId": source_ids[index * 2], "selectedBinding": {"assetId": asset_id}}
                for index, asset_id in enumerate(asset_ids)
            ]},
        }
        variant = {
            "documentV3": {"blocks": [
                {"type": "heading", "level": 2, "sectionId": section_id}
                for section_id in target_ids
            ]},
            "imagePlacementsV2": [
                {"assetId": asset_id, "targetSectionId": source_ids[index * 2]}
                for index, asset_id in enumerate(asset_ids)
            ],
        }
        synced = app.sync_platform_variant_images(parent, variant)
        placements = {item["assetId"]: item for item in synced["imagePlacementsV2"]}
        self.assertEqual([placements[asset_id]["targetSectionId"] for asset_id in asset_ids], [target_ids[0], target_ids[2], target_ids[4]])
        self.assertTrue(all(placements[asset_id]["platformRewriteRemapped"] for asset_id in asset_ids))
        images = {item["assetId"]: item for item in synced["generatedImages"]}
        self.assertEqual([images[asset_id]["sectionId"] for asset_id in asset_ids], [target_ids[0], target_ids[2], target_ids[4]])

    def _draft(self) -> dict:
        sources = [{
            "title": "공식 안내",
            "url": "https://example.go.kr/guide",
            "excerpt": "사용 전 제품의 공식 안내를 확인합니다.",
            "official": True,
            "accessStatus": "success",
        }]
        catalog = build_evidence_catalog(sources)
        spec = build_claim_specs(catalog)[0]
        annotated = f"## 확인\n사용 전 제품의 공식 안내를 확인합니다. 〔C:{spec['claimId']}〕"
        draft = {
            "id": "canonical-parent",
            "keyword": "제품 안내",
            "title": "제품 사용 전 확인",
            "content": "## 확인\n사용 전 제품의 공식 안내를 확인합니다.",
            "annotatedContent": annotated,
            "outline": ["확인"],
            "sources": sources,
            "evidenceCatalog": catalog,
            "claimSpecs": [spec],
        }
        bundle = build_pipeline_bundle(draft, platform="naver")
        draft["documentV3"] = bundle["document"]
        draft["claimLedgerV3"] = bundle["claimLedger"]
        return draft

    def _rewrite(self, draft: dict) -> dict:
        claim_id = draft["claimSpecs"][0]["claimId"]
        return {
            "title": "제품 안내를 읽기 전에 확인할 기준",
            "content": f"## 먼저 살펴볼 기준\n공식 안내에서 사용 전 확인 항목을 찾아봅니다. 〔C:{claim_id}〕",
            "annotatedContent": f"## 먼저 살펴볼 기준\n공식 안내에서 사용 전 확인 항목을 찾아봅니다. 〔C:{claim_id}〕",
            "similarity": 0.42,
            "model": "deepseek-v4-flash",
            "usage": {"inputTokens": 100, "outputTokens": 80},
            "cost": 0.0001,
        }

    def test_tistory_uses_shared_claims_with_independent_prose(self) -> None:
        draft = self._draft()
        draft["articlePlan"] = app.build_article_plan(
            draft["keyword"], "정보형", title=draft["title"], outline=draft["outline"], platform="naver",
        )
        draft["lengthProfile"] = app.platform_length_profile("long", "naver")
        with patch.object(app, "request_tistory_platform_rewrite", return_value=self._rewrite(draft)):
            variant = app.generate_platform_variant(draft, "tistory", regenerate=True)
        self.assertEqual(variant["platformVariantPolicy"], "canonical_claims_independent_projection")
        self.assertEqual(variant["generationMode"], "canonical-claims-platform-rewrite")
        self.assertEqual(variant["ai"]["inputTokens"], 100)
        self.assertNotEqual(variant["title"], draft["title"])
        self.assertLess(variant["similarityToNaver"], app.PLATFORM_BODY_SIMILARITY_LIMIT * 100)
        self.assertEqual(
            variant["canonicalDocumentId"],
            draft["documentV3"]["documentId"],
        )
        self.assertEqual(variant["outline"], ["먼저 살펴볼 기준"])
        self.assertNotEqual(variant["outline"], draft["outline"])
        self.assertEqual(draft["articlePlan"]["platform"], "naver")
        self.assertEqual(draft["lengthProfile"]["platform"], "naver")
        self.assertEqual(variant["articlePlan"]["platform"], "tistory")
        self.assertEqual(variant["lengthProfile"]["platform"], "tistory")
        self.assertEqual(variant["articlePlan"]["faqCount"], draft["articlePlan"]["faqCount"])
        self.assertNotIn("platformVariants", draft)

    def test_post_finalize_short_naver_projection_uses_same_bounded_expander(self) -> None:
        draft = self._draft()
        claim_id = draft["claimSpecs"][0]["claimId"]
        draft.update({
            "articlePlan": {"faqCount": 0},
            "lengthProfile": app.platform_length_profile("long", "naver"),
            "content": "도입 첫 문단입니다.\n\n도입 두 번째 문단입니다.\n\n## 확인\n\n짧은 본문입니다.",
            "annotatedContent": f"도입 첫 문단입니다.\n\n도입 두 번째 문단입니다.\n\n## 확인\n\n짧은 본문입니다. 〔C:{claim_id}〕",
        })
        expanded = (
            "도입 첫 문단입니다.\n\n도입 두 번째 문단입니다.\n\n## 확인\n\n"
            "첫째, 공식 안내의 첫 조건을 확인합니다.\n\n"
            "셋째, 확인한 범위를 벗어나 단정하지 않습니다.\n\n"
            + ("공식 안내 범위 안에서 적용 조건을 차례로 확인합니다. " * 120)
            + f"〔C:{claim_id}〕"
        )
        expansion = {
            "annotatedContent": expanded,
            "content": app.strip_claim_markers(expanded),
            "usage": {"inputTokens": 20, "outputTokens": 30},
            "cost": 0.0002,
            "providerAttempts": 1,
            "sectionCount": 1,
            "acceptedVisibleChars": 1800,
            "acceptedHeadings": ["확인"],
            "claimRepairReasons": [],
        }

        def unchanged(target, _platform, *, article_id=""):
            return dict(target), {"imagePlacements": [], "qualityGateV2": {"hardFailures": []}}

        with (
            patch.object(app, "finalize_platform_evidence_contract", side_effect=unchanged),
            patch.object(app, "request_platform_post_finalize_expansion", return_value=expansion) as focused,
            patch.object(app, "_attach_v3_contract", side_effect=unchanged),
        ):
            finalized, _bundle = app.finalize_naver_draft(draft, article_id=draft["id"])

        focused.assert_called_once()
        self.assertEqual(finalized["lengthProfile"]["platform"], "naver")
        self.assertGreaterEqual(finalized["postFinalizeValidationV2"]["visibleChars"], 1620)
        self.assertIn("focused_section_expansion", finalized["postFinalizeValidationV2"]["repairs"])
        self.assertIn("deterministic_structure_repair", finalized["postFinalizeValidationV2"]["repairs"])
        self.assertIn("먼저, 공식 안내의 첫 조건", finalized["content"])
        self.assertNotIn("셋째, 확인한 범위", finalized["content"])

    def test_naver_revalidates_claims_introduced_by_final_structure_pass(self) -> None:
        draft = self._draft()
        draft["articlePlan"] = {"faqCount": 0}
        draft["lengthProfile"] = app.platform_length_profile("long", "naver")
        unsafe = (
            "약국에서 구입할 수 있는 헤르페스 외용제는 크게 항바이러스 연고와 "
            "상처 감염 예방 연고로 나뉩니다. 항바이러스 연고의 대표 성분은 "
            "아시클로버로, 특정 제품이 여기에 해당합니다."
        )

        def introduce_after_structure(target):
            changed = dict(target)
            changed["annotatedContent"] = (
                str(target.get("annotatedContent") or "")
                + "\n\n## 추가 선택 기준\n\n"
                + unsafe
            )
            changed["content"] = app.strip_claim_markers(changed["annotatedContent"])
            changed["contentBlocks"] = app.parse_content_blocks(changed["content"])
            return changed, True

        with (
            patch.object(app, "apply_final_platform_structure_repairs", side_effect=introduce_after_structure),
            patch.object(app, "publishable_content_minimum", return_value=0),
        ):
            finalized, bundle = app.finalize_naver_draft(
                draft,
                article_id=draft["id"],
                allow_focused_expansion=False,
                validate_images=False,
            )

        evidence_codes = {
            str(item.get("code") or "")
            for item in (bundle.get("qualityGateV2") or {}).get("hardFailures", [])
            if isinstance(item, dict)
        } & app.EVIDENCE_CONTRACT_FAILURE_CODES
        self.assertEqual(evidence_codes, set())
        self.assertNotIn("특정 제품이 여기에 해당합니다", finalized["content"])
        self.assertIn("공식 허가자료", finalized["content"])
        self.assertIn("deterministic_claim_repair", finalized["postFinalizeValidationV2"]["repairs"])
        self.assertEqual(finalized["finalEvidenceValidationV2"]["status"], "passed")

    def test_post_finalize_short_tistory_projection_uses_focused_expansion(self) -> None:
        parent = self._draft()
        claim_id = parent["claimSpecs"][0]["claimId"]
        variant = {
            "id": "canonical-parent:tistory",
            "parentId": "canonical-parent",
            "platform": "tistory",
            "keyword": parent["keyword"],
            "title": "독립 제목",
            "content": "도입 문단입니다.\n\n## 독립 목차\n\n짧은 본문입니다.",
            "annotatedContent": f"도입 문단입니다.\n\n## 독립 목차\n\n짧은 본문입니다. 〔C:{claim_id}〕",
            "outline": ["독립 목차"],
            "articlePlan": {"faqCount": 0},
            "lengthProfile": app.platform_policy("tistory").length_profile(),
            "platformVariantPolicy": "canonical_claims_independent_projection",
            "ai": {"provider": "DeepSeek", "providerAttempts": 1, "cost": 0.0001},
        }
        expanded_content = (
            "도입 첫 문단입니다.\n\n도입 두 번째 문단입니다.\n\n## 독립 목차\n\n"
            "첫째, 공식 안내의 첫 조건을 살핍니다.\n\n"
            "셋째, 확인되지 않은 범위는 단정하지 않습니다.\n\n"
            + ("보완 문장입니다. " * 310)
            + f"〔C:{claim_id}〕"
        )
        expansion = {
            "annotatedContent": expanded_content,
            "content": app.strip_claim_markers(expanded_content),
            "usage": {"inputTokens": 20, "outputTokens": 30},
            "cost": 0.0002,
            "providerAttempts": 1,
            "sectionCount": 1,
            "claimRepairReasons": [],
        }

        def unchanged(target, _platform, *, article_id=""):
            value = dict(target)
            value["documentV3"] = {"blocks": [], "sections": []}
            return value, {"imagePlacements": [], "qualityGateV2": {"hardFailures": []}}

        with (
            patch.object(app, "finalize_platform_evidence_contract", side_effect=unchanged),
            patch.object(app, "request_platform_post_finalize_expansion", return_value=expansion) as focused,
            patch.object(app, "_attach_v3_contract", side_effect=unchanged),
        ):
            finalized, _bundle = app.finalize_tistory_variant(parent, variant, article_id=parent["id"])

        self.assertEqual(focused.call_count, 1)
        self.assertGreaterEqual(finalized["postFinalizeValidationV2"]["visibleChars"], 2400)
        self.assertEqual(finalized["outline"], ["독립 목차"])
        self.assertIn("focused_section_expansion", finalized["postFinalizeValidationV2"]["repairs"])
        self.assertIn("deterministic_structure_repair", finalized["postFinalizeValidationV2"]["repairs"])
        self.assertIn("먼저, 공식 안내의 첫 조건", finalized["content"])
        self.assertNotIn("셋째, 확인되지 않은 범위", finalized["content"])
        self.assertEqual(finalized["ai"]["providerAttempts"], 2)

    def test_post_finalize_short_tistory_projection_is_never_saved_as_success(self) -> None:
        parent = self._draft()
        variant = {
            "platform": "tistory",
            "keyword": parent["keyword"],
            "title": "독립 제목",
            "content": "## 독립 목차\n\n짧은 본문",
            "annotatedContent": "## 독립 목차\n\n짧은 본문",
            "outline": ["독립 목차"],
            "articlePlan": {"faqCount": 0},
            "lengthProfile": app.platform_policy("tistory").length_profile(),
        }

        def unchanged(target, _platform, *, article_id=""):
            return dict(target), {"imagePlacements": [], "qualityGateV2": {"hardFailures": []}}

        with (
            patch.object(app, "finalize_platform_evidence_contract", side_effect=unchanged),
            patch.object(app, "request_platform_post_finalize_expansion", return_value=None),
        ):
            with self.assertRaisesRegex(ValueError, "tistory_post_finalize_content_too_short"):
                app.finalize_tistory_variant(parent, variant, article_id=parent["id"])

    def test_post_finalize_rebuilds_all_three_tistory_body_image_placements(self) -> None:
        parent = self._draft()
        claim_id = parent["claimSpecs"][0]["claimId"]
        source_section_id = parent["documentV3"]["sections"][0]["sectionId"]
        parent["generatedImages"] = [{
            "assetId": "cover",
            "id": "cover",
            "role": "representative",
            "assetRole": "representative",
            "approved": True,
            "status": "approved",
            "actualDescription": "정보형 대표 카드",
            "topicFitScore": 0.9,
        }] + [{
            "assetId": f"body-{index}",
            "id": f"body-{index}",
            "role": "context",
            "assetRole": "common-topic-image",
            "sectionId": source_section_id,
            "approved": True,
            "status": "approved",
            "actualDescription": f"공식 안내 확인 장면 {index}",
            "topicFitScore": 0.9,
        } for index in range(3)]
        parent["representativeAssetId"] = "cover"
        parent["imageManifest"] = {
            "manifestRevisionId": "manifest-ready",
            "state": "ready",
            "slots": [{
                "slotId": "hero",
                "layoutRole": "hero",
                "selectedBinding": {"assetId": "cover"},
            }] + [{
                "slotId": f"body-slot-{index}",
                "layoutRole": "body",
                "sectionId": source_section_id,
                "selectedBinding": {"assetId": f"body-{index}"},
            } for index in range(3)],
        }
        variant = {
            "id": "canonical-parent:tistory",
            "parentId": parent["id"],
            "platform": "tistory",
            "keyword": parent["keyword"],
            "title": "공식 안내를 새 흐름으로 읽는 기준",
            "content": "도입 첫 문단입니다.\n\n도입 두 번째 문단입니다.\n\n## 먼저 읽을 항목\n\n공식 안내 범위를 확인합니다.",
            "annotatedContent": f"도입 첫 문단입니다.\n\n도입 두 번째 문단입니다.\n\n## 먼저 읽을 항목\n\n공식 안내 범위를 확인합니다. 〔C:{claim_id}〕",
            "outline": ["먼저 읽을 항목"],
            "sources": parent["sources"],
            "evidenceCatalog": parent["evidenceCatalog"],
            "claimSpecs": parent["claimSpecs"],
            "articlePlan": {"faqCount": 0},
            "lengthProfile": app.platform_policy("tistory").length_profile(),
        }
        with patch.object(app, "publishable_content_minimum", return_value=0):
            finalized, bundle = app.finalize_tistory_variant(parent, variant, article_id=parent["id"])

        placements = {item["assetId"]: item for item in bundle["imagePlacements"]}
        self.assertEqual(set(placements), {"body-0", "body-1", "body-2"})
        self.assertTrue(all(item.get("platformRewriteRemapped") for item in placements.values()))
        self.assertEqual(finalized["representativeAssetId"], "cover")
        self.assertEqual(finalized["postFinalizeValidationV2"]["bodyImagePlacementCount"], 3)
        orphan_holds = [
            item for item in (bundle["qualityGateV2"].get("manualHolds") or [])
            if item.get("code") == "orphan_image_placement"
        ]
        self.assertEqual(orphan_holds, [])

    def test_run_checks_prefers_v3_claim_ledger_over_stale_legacy_numeric_claims(self) -> None:
        draft = self._draft()
        draft["content"] = "## 확인\n" + ("공식 안내를 확인합니다. " * 170)
        draft["lengthProfile"] = app.platform_policy("tistory").length_profile()
        draft["document"] = {
            "claims": [{"claimType": "numeric_fact", "status": "unlinked", "sourceIds": []}],
            "blocks": [],
            "sections": [],
        }
        draft["claimLedgerV2"] = {
            "claims": [{
                "claimId": "clm-supported",
                "claimType": "numeric_fact",
                "status": "supported",
                "sourceIds": ["src-official"],
                "evidenceIds": ["ev-official"],
            }],
            "evidenceItems": [],
        }
        report = app.run_checks(draft)
        numeric = next(item for item in report["checks"] if item.get("key") == "numeric_ledger")
        self.assertEqual(numeric["status"], "통과")
        self.assertNotIn("근거가 연결되지 않은 수치 주장", numeric["detail"])

    def test_explicit_claim_ids_are_preserved_for_platform_validation(self) -> None:
        draft = self._draft()
        with patch.object(app, "request_tistory_platform_rewrite", return_value=self._rewrite(draft)):
            variant = app.generate_platform_variant(draft, "tistory", regenerate=True)
        ledger = compile_claim_ledger(
            variant["annotatedContent"],
            draft["evidenceCatalog"],
            draft["claimSpecs"],
        )
        self.assertEqual(ledger["claims"][0]["status"], "supported")

    def test_platform_plain_text_similarity_ignores_markup_not_prose(self) -> None:
        left = "## 확인\n[공식 안내](https://example.test)를 확인합니다. 〔C:claim-1〕"
        same = "<h2>확인</h2><p>공식 안내를 확인합니다.</p>"
        different = "## 사용 전 기준\n먼저 필요한 항목을 목록으로 살펴봅니다."
        self.assertGreater(app.platform_body_similarity(left, same), 0.9)
        self.assertLess(app.platform_body_similarity(left, different), 0.7)

    def test_legacy_tistory_copy_of_naver_headings_is_rephrased_without_touching_claims(self) -> None:
        parent = {
            "content": (
                "## 아침 사용, 기초 화장품 순서 어디에 끼나\n본문\n\n"
                "## 사용 전후 주의할 점\n본문"
            ),
        }
        claim_id = "clm-safe"
        annotated = (
            "## 아침 사용, 기초 화장품 순서 어디에 끼나\n"
            f"승인 문장입니다. 〔C:{claim_id}〕\n\n"
            "## 사용 전후 주의할 점\n본문"
        )
        repaired = app.ensure_tistory_heading_independence(parent, {
            "content": app.strip_claim_markers(annotated),
            "annotatedContent": annotated,
            "outline": ["아침 사용, 기초 화장품 순서 어디에 끼나", "사용 전후 주의할 점"],
        })

        self.assertIn(f"〔C:{claim_id}〕", repaired["annotatedContent"])
        self.assertNotIn("## 아침 사용, 기초 화장품 순서 어디에 끼나", repaired["content"])
        self.assertLess(app.platform_heading_similarity(parent["content"], repaired["content"]), 0.78)
        self.assertEqual(repaired["headingIndependenceRepairV2"]["status"], "rephrased")

    def test_ymyl_rewrite_requires_annotated_claim_contract(self) -> None:
        draft = self._draft()
        draft["keyword"] = "의약품 복용"
        draft["annotatedContent"] = draft["content"]
        with self.assertRaisesRegex(ValueError, "claim_contract_unavailable"):
            app.request_tistory_platform_rewrite(draft, draft["documentV3"])

    def test_general_summer_health_rewrite_reaches_provider_without_claim_contract(self) -> None:
        draft = self._draft()
        draft.update({
            "keyword": "여름철 건강",
            "intent": "정보형",
            "title": "여름철 건강수칙, 에어컨과 선풍기 중 더 나은 선택은?",
            "content": "## 냉방 선택\n실내 환경과 환기 상태를 확인해 선택합니다.",
            "annotatedContent": "## 냉방 선택\n실내 환경과 환기 상태를 확인해 선택합니다.",
            "claimSpecs": [],
        })
        with patch.dict(os.environ, {
            "DEEPSEEK_API_KEY": "",
            "BLOGFLOW_DEEPSEEK_API_KEY": "",
        }, clear=False):
            with self.assertRaisesRegex(ValueError, "provider_unavailable"):
                app.request_tistory_platform_rewrite(draft, draft["documentV3"])

    def test_claimless_tistory_rewrite_uses_evidence_brief_not_naver_body(self) -> None:
        draft = self._draft()
        naver_only_sentence = "NAVER_ONLY_BODY_SENTINEL 문장은 티스토리 입력으로 전달하면 안 됩니다."
        draft.update({
            "keyword": "여름철 건강",
            "intent": "정보형",
            "title": "여름철 건강수칙, 에어컨과 선풍기 중 더 나은 선택은?",
            "content": f"## 네이버에서만 쓴 소제목\n{naver_only_sentence}",
            "annotatedContent": f"## 네이버에서만 쓴 소제목\n{naver_only_sentence}",
            "claimSpecs": [],
            "articlePlan": {"faqCount": 0},
            "sources": [{
                "title": "질병관리청 여름철 건강 안내",
                "url": "https://example.go.kr/summer-health",
                "summary": "여름철 에어컨과 선풍기 사용 시 실내 환경과 환기 상태를 확인하는 생활 수칙입니다.",
                "excerpt": "여름철 에어컨과 선풍기 사용 시 실내 환경과 환기 상태를 확인하는 생활 수칙입니다.",
                "type": "official",
                "official": True,
                "accessStatus": "success",
                "freshness": "current",
            }],
        })
        draft["documentV3"] = {
            "title": draft["title"],
            "blocks": [{
                "type": "heading", "level": 2,
                "text": "네이버에서만 쓴 소제목",
            }],
        }
        fabricated_experience = "제가 직접 선풍기를 써 보니 누구에게나 더 편했습니다."
        independent_content = (
            fabricated_experience
            + "\n"
            + ("더운 밤에는 냉방 기기 하나만 고르기보다 방의 상태를 먼저 살펴볼 필요가 있습니다. " * 18)
            + "\n\n"
            + ("온도와 습도, 공기 흐름을 나누어 보면 자신에게 맞는 선택 기준이 또렷해집니다. " * 18)
            + "\n\n## 실내 조건부터 나누어 보기\n"
            + ("공식 안내에서 확인한 환기와 실내 환경 기준을 생활 조건에 맞춰 차례로 점검합니다. " * 50)
        )
        response = {
            "choices": [{"message": {"content": json.dumps({
                "title": "더운 밤의 냉방 도구를 고르는 실내 환경 기준",
                "content": independent_content,
            }, ensure_ascii=False)}}],
            "usage": {"prompt_tokens": 30, "completion_tokens": 40},
        }
        with (
            patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test-key"}, clear=False),
            patch.object(app, "_json_request_with_transient_retries", return_value=response) as request,
        ):
            rewrite = app.request_tistory_platform_rewrite(draft, draft["documentV3"])

        request_body = json.loads(request.call_args.args[0].data.decode("utf-8"))
        prompt = request_body["messages"][1]["content"]
        self.assertEqual(request.call_count, 1)
        self.assertIn("공유 근거 자료", prompt)
        self.assertIn("질병관리청 여름철 건강 안내", prompt)
        self.assertNotIn(naver_only_sentence, prompt)
        self.assertNotIn("네이버 승인 원고:", prompt)
        self.assertNotIn(fabricated_experience, rewrite["content"])
        self.assertEqual(rewrite["validation"]["removedExperienceLineCount"], 1)
        self.assertTrue(rewrite["validation"]["passed"])
        self.assertLess(rewrite["similarity"], app.PLATFORM_BODY_SIMILARITY_LIMIT)

    def test_tistory_similarity_retry_discards_previous_projection(self) -> None:
        parent_sentence = "네이버 원고 전용 문장을 그대로 반복하는 첫 번째 실패 결과입니다."
        parent_content = (
            (parent_sentence + " " * 2) * 25
            + "\n\n"
            + ("두 번째 도입도 네이버 문장 구조를 유지합니다. " * 25)
            + "\n\n## 네이버 냉방 선택 기준\n"
            + ("온도와 공기 흐름을 같은 순서로 설명합니다. " * 45)
        )
        independent_content = (
            ("잠들기 전에는 현재 방의 열기와 습도를 따로 기록해 보는 것이 출발점입니다. " * 22)
            + "\n\n"
            + ("기기의 이름보다 사용 시간과 환기 계획을 먼저 세우면 선택 기준이 달라집니다. " * 22)
            + "\n\n## 밤의 환경을 먼저 기록하기\n"
            + ("공식 생활 수칙에서 확인한 항목을 침실 조건에 맞춰 새로운 순서로 점검합니다. " * 40)
        )
        draft = self._draft()
        draft.update({
            "keyword": "여름철 건강",
            "intent": "정보형",
            "title": "여름철 건강수칙, 에어컨과 선풍기 중 더 나은 선택은?",
            "content": parent_content,
            "annotatedContent": parent_content,
            "claimSpecs": [],
            "articlePlan": {"faqCount": 0},
            "sources": [{
                "title": "여름철 냉방과 환기 공식 안내",
                "url": "https://example.go.kr/summer-air",
                "summary": "에어컨과 선풍기 사용 시 실내 온도와 환기 상태를 함께 확인합니다.",
                "excerpt": "에어컨과 선풍기 사용 시 실내 온도와 환기 상태를 함께 확인합니다.",
                "type": "official", "official": True,
                "freshness": "current", "accessStatus": "success",
            }],
        })
        draft["documentV3"] = {
            "title": draft["title"],
            "blocks": [{"type": "heading", "level": 2, "text": "네이버 냉방 선택 기준"}],
        }
        responses = [
            {
                "choices": [{"message": {"content": json.dumps({
                    "title": "네이버와 같은 첫 결과",
                    "content": parent_content,
                }, ensure_ascii=False)}}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 20},
            },
            {
                "choices": [{"message": {"content": json.dumps({
                    "title": "더운 밤의 실내 환경 기록 순서",
                    "content": independent_content,
                }, ensure_ascii=False)}}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 20},
            },
        ]
        with (
            patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test-key"}, clear=False),
            patch.object(app, "_json_request_with_transient_retries", side_effect=responses) as request,
        ):
            rewrite = app.request_tistory_platform_rewrite(draft, draft["documentV3"])

        second_body = json.loads(request.call_args_list[1].args[0].data.decode("utf-8"))
        second_prompt = second_body["messages"][1]["content"]
        self.assertEqual(request.call_count, 2)
        self.assertIn("직전 생성 결과는 폐기", second_prompt)
        self.assertNotIn(parent_sentence, second_prompt)
        self.assertTrue(rewrite["validation"]["passed"])
        self.assertLess(rewrite["similarity"], app.PLATFORM_BODY_SIMILARITY_LIMIT)

    def test_tistory_rewrite_repairs_incomplete_first_projection_and_sums_usage(self) -> None:
        draft = self._draft()
        claim_id = draft["claimSpecs"][0]["claimId"]
        content_without_claim_marker = (
            "무엇을 먼저 확인할지 짧게 정리해 보겠습니다.\n\n"
            "공식 안내의 범위 안에서 실제 확인 순서를 나눠 보겠습니다.\n\n"
            "## 사용 전에 볼 기준\n"
            + ("공식 안내에 적힌 확인 항목을 차례대로 살펴봅니다. " * 180)
        )
        valid_content = content_without_claim_marker + "[[C01]]"
        responses = [
            {
                "choices": [{"message": {"content": json.dumps({
                    "title": "짧은 결과",
                    "content": "도입 하나만 있습니다.\n\n## 확인\n내용이 짧습니다.",
                }, ensure_ascii=False)}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            },
            {
                "choices": [{"message": {"content": json.dumps({
                    "title": "공식 안내를 읽는 순서와 확인 기준",
                    "content": content_without_claim_marker,
                }, ensure_ascii=False)}}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 15},
            },
            {
                "choices": [{"message": {"content": json.dumps({
                    "title": "공식 안내를 읽는 순서와 확인 기준",
                    "content": valid_content,
                }, ensure_ascii=False)}}],
                "usage": {"prompt_tokens": 30, "completion_tokens": 25},
            },
        ]
        with (
            patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test-key"}, clear=False),
            patch.object(app, "_json_request_with_transient_retries", side_effect=responses) as request,
        ):
            rewrite = app.request_tistory_platform_rewrite(draft, draft["documentV3"])

        self.assertEqual(request.call_count, 3)
        self.assertEqual(rewrite["providerAttempts"], 3)
        self.assertIn("content_too_short", rewrite["repairReasons"])
        self.assertIn("intro_paragraphs_missing", rewrite["repairReasons"])
        self.assertIn("missing_claim_ids", rewrite["repairReasons"])
        self.assertEqual(rewrite["usage"]["inputTokens"], 60)
        self.assertEqual(rewrite["usage"]["outputTokens"], 45)
        first_request = json.loads(request.call_args_list[0].args[0].data.decode("utf-8"))
        first_prompt = first_request["messages"][1]["content"]
        self.assertIn("[[C01]]", first_prompt)
        self.assertIn("정확히 0개", first_prompt)
        self.assertNotIn(claim_id, first_prompt)
        second_request = json.loads(request.call_args_list[1].args[0].data.decode("utf-8"))
        second_prompt = second_request["messages"][1]["content"]
        self.assertIn("직전 본문은", second_prompt)
        self.assertIn("도입 문단을 반드시 2개 이상", second_prompt)
        self.assertIn("짧은 결과", second_prompt)
        third_request = json.loads(request.call_args_list[2].args[0].data.decode("utf-8"))
        third_prompt = third_request["messages"][1]["content"]
        self.assertIn("사용 전 제품의 공식 안내를 확인합니다.", third_prompt)
        self.assertIn("공식 안내를 읽는 순서와 확인 기준", third_prompt)
        self.assertIn("[[C01]]", third_prompt)
        self.assertNotIn(f"〔C:{claim_id}〕", third_prompt)
        self.assertIn(f"〔C:{claim_id}〕", rewrite["content"])
        self.assertNotIn("[[C01]]", rewrite["content"])

    def test_tistory_rewrite_uses_shared_publishable_floor_and_keeps_target_as_warning(self) -> None:
        draft = self._draft()
        claim_id = draft["claimSpecs"][0]["claimId"]
        content = (
            "확인할 내용을 먼저 정리합니다.\n\n"
            "공식 안내와 비교할 순서를 이어서 살펴봅니다.\n\n"
            "## 확인 기준\n"
            + ("가" * 2420)
            + "[[C01]]"
        )
        response = {
            "choices": [{"message": {"content": json.dumps({
                "title": "공식 안내를 기준으로 살펴볼 순서",
                "content": content,
            }, ensure_ascii=False)}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 10},
        }
        with (
            patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test-key"}, clear=False),
            patch.object(app, "_json_request_with_transient_retries", return_value=response) as request,
        ):
            rewrite = app.request_tistory_platform_rewrite(draft, draft["documentV3"])

        self.assertEqual(request.call_count, 1)
        self.assertEqual(rewrite["providerAttempts"], 1)
        self.assertEqual(rewrite["repairReasons"], [])
        self.assertGreaterEqual(
            rewrite["validation"]["visibleChars"],
            rewrite["validation"]["publishableMinimumChars"],
        )
        self.assertLess(rewrite["validation"]["visibleChars"], rewrite["validation"]["minimumChars"])
        self.assertIn(f"〔C:{claim_id}〕", rewrite["content"])

    def test_run_checks_warns_inside_shared_length_tolerance_instead_of_blocking(self) -> None:
        draft = self._draft()
        draft["content"] = "## 확인\n" + ("가" * 2450)
        draft["lengthProfile"] = app.platform_policy("tistory").length_profile()
        report = app.run_checks(draft)
        length_check = next(item for item in report["checks"] if item.get("key") == "content_length")
        self.assertEqual(length_check["status"], "주의")
        self.assertIn("발행 하한 2400자", length_check["detail"])

    def test_tistory_short_projection_uses_focused_section_expansion_not_full_rewrite(self) -> None:
        draft = self._draft()
        claim_id = draft["claimSpecs"][0]["claimId"]
        short_content = (
            "먼저 확인할 항목을 정리합니다.\n\n"
            "공식 안내를 읽을 순서를 이어서 살펴봅니다.\n\n"
            "## 확인 기준\n"
            + ("나" * 2050)
            + "[[C01]]"
        )
        expanded_content = short_content + ("다" * 420)
        response = {
            "choices": [{"message": {"content": json.dumps({
                "title": "공식 안내를 살펴보는 독립적인 순서",
                "content": short_content,
            }, ensure_ascii=False)}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 10},
        }
        expansion = {
            "content": expanded_content,
            "inputTokens": 20,
            "outputTokens": 15,
            "sectionCount": 1,
            "providerAttempts": 1,
        }
        with (
            patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test-key"}, clear=False),
            patch.object(app, "_json_request_with_transient_retries", return_value=response) as request,
            patch.object(app, "request_ai_section_additions", return_value=expansion) as focused,
        ):
            rewrite = app.request_tistory_platform_rewrite(draft, draft["documentV3"])

        self.assertEqual(request.call_count, 1)
        self.assertEqual(focused.call_count, 1)
        self.assertEqual(focused.call_args.kwargs["claim_marker_format"], "alias")
        self.assertEqual(rewrite["providerAttempts"], 2)
        self.assertIn("focused_section_expansion", rewrite["repairReasons"])
        self.assertEqual(rewrite["usage"]["inputTokens"], 30)
        self.assertEqual(rewrite["usage"]["outputTokens"], 25)
        self.assertGreaterEqual(rewrite["validation"]["visibleChars"], 2400)
        self.assertIn(f"〔C:{claim_id}〕", rewrite["content"])
        self.assertNotIn("[[C01]]", rewrite["content"])


if __name__ == "__main__":
    unittest.main()
