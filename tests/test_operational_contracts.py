from __future__ import annotations

import tempfile
import unittest
import base64
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from job_store import JobStore
from operational_contracts import (
    build_preflight_contract,
    checkpoint_summary,
    classify_failure,
)


class OperationalContractTests(unittest.TestCase):
    def test_preflight_keeps_generation_and_editor_readiness_independent(self) -> None:
        report = build_preflight_contract(
            {
                "keyword": "여름철 건강관리",
                "generateImages": True,
                "imageCount": 3,
                "platforms": ["naver", "tistory"],
            },
            {
                "account": {"blogId": "example"},
                "tistory": {"blogUrl": "https://example.tistory.com"},
                "image": {"visionAuditEnabled": True},
            },
            {
                "aiConfigured": True,
                "aiProvider": "DeepSeek",
                "imageConfigured": True,
                "imageProvider": "LaoZhang",
                "imageModel": "gpt-image-2",
            },
            {
                "naver": {"serverBrowserOnline": True, "loggedIn": False},
                "tistory": {"serverBrowserOnline": True, "loggedIn": True},
            },
        )
        self.assertTrue(report["generationReady"])
        self.assertFalse(report["editorReady"]["naver"])
        self.assertTrue(report["editorReady"]["tistory"])
        self.assertFalse(report["paidProviderContacted"])
        self.assertEqual(report["estimate"]["expectedPaidCalls"]["imageGeneration"], 4)

    def test_preflight_blocks_missing_provider_before_paid_work(self) -> None:
        report = build_preflight_contract(
            {"keyword": "제로이드 선크림", "generateImages": True, "platforms": ["naver"]},
            {"account": {"blogId": "example"}, "image": {}},
            {"aiConfigured": True, "imageConfigured": False},
            {"naver": {"serverBrowserOnline": True, "loggedIn": True}},
        )
        self.assertFalse(report["generationReady"])
        self.assertIn(
            "IMAGE_PROVIDER_READY",
            {item["code"] for item in report["generationChecks"] if item["status"] == "block"},
        )

    def test_failure_and_checkpoint_contracts_are_actionable(self) -> None:
        failure = classify_failure("대표 이미지 1장과 본문 이미지 3장을 모두 준비해야 합니다.", "images")
        self.assertEqual(failure["code"], "IMAGE_PACKAGE_INCOMPLETE")
        self.assertTrue(failure["retryable"])
        summary = checkpoint_summary({
            "research": {}, "draft": {}, "images": {}, "unknown": {},
        })
        self.assertEqual(summary["lastStage"], "images")
        self.assertEqual(summary["preservedPaidStages"], ["draft", "images"])


class UsageLedgerTests(unittest.TestCase):
    def test_usage_key_upsert_prevents_retry_double_counting(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = JobStore(Path(temp_dir) / "jobs.sqlite3")
            for _ in range(2):
                store.record_usage(
                    usage_key="same-call",
                    job_id="job-1",
                    article_id="article-1",
                    stage="images",
                    purpose="image_generation",
                    provider="LaoZhang",
                    model="gpt-image-2",
                    estimated_cost_usd=0.01,
                )
            summary = store.usage_summary(job_id="job-1")
            self.assertEqual(summary["events"], 1)
            self.assertEqual(summary["requests"], 1)
            self.assertAlmostEqual(summary["estimatedCostUsd"], 0.01)


class CheckpointResumeTests(unittest.TestCase):
    def test_resume_reuses_draft_checkpoint_and_only_repairs_images(self) -> None:
        import app

        with tempfile.TemporaryDirectory() as temp_dir:
            store = JobStore(Path(temp_dir) / "jobs.sqlite3")
            store.create_job(
                job_id="job-resume",
                kind="keyword_pipeline",
                keyword="테스트",
                status="failed",
                metadata={"request": {"keyword": "테스트"}},
            )
            checkpoint_draft = {"id": "draft-1", "keyword": "테스트", "title": "테스트 글"}
            store.save_checkpoint("job-resume", "draft", {"draft": checkpoint_draft})
            saved_without_images = {**checkpoint_draft, "sources": [], "generatedImages": [], "imagePrompts": []}
            saved_with_images = {
                **saved_without_images,
                "generatedImages": [{"id": "hero"}, {"id": "body-1"}, {"id": "body-2"}, {"id": "body-3"}],
            }
            package_incomplete = {"complete": False, "reviewRequired": False}
            package_ready = {
                "complete": True, "reviewRequired": False, "representativeCount": 1,
                "bodyImageCount": 3, "reviewSlotIds": [],
            }
            posts_reads = iter([[], [saved_with_images]])

            def fake_read_json(path, fallback):
                if path == app.POSTS_FILE:
                    return next(posts_reads)
                return fallback

            with (
                patch.object(app, "JOB_STORE", store),
                patch.object(app, "read_json", side_effect=fake_read_json),
                patch.object(app, "save_draft_record", return_value=saved_without_images) as save_draft,
                patch.object(app, "_saved_image_package", side_effect=[package_incomplete, package_ready]),
                patch.object(app, "regenerate_draft_images", return_value={"ok": True}) as repair_images,
                patch.object(app, "run_checks", return_value={"checks": []}),
                patch.object(app, "enqueue_draft", return_value={"id": "queue-1"}),
                patch.object(app, "run_keyword_pipeline") as restart_pipeline,
                patch.object(app, "next_schedule_slot", return_value="2026-08-11T12:00:00+09:00"),
            ):
                result = app.resume_keyword_pipeline_from_checkpoints(
                    "job-resume",
                    {
                        "keyword": "테스트", "generateImages": True,
                        "imageCount": 3, "platforms": ["naver"],
                    },
                )

            save_draft.assert_called_once()
            repair_images.assert_called_once()
            restart_pipeline.assert_not_called()
            self.assertTrue(result["resume"]["used"])
            self.assertEqual(result["platforms"]["naver"]["status"], "queued")


class ProductAssetVaultTests(unittest.TestCase):
    def test_operator_asset_is_verified_by_exact_product_and_archived_recoverably(self) -> None:
        import app
        from PIL import Image

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            media = root / "media"
            media.mkdir()
            buffer = BytesIO()
            Image.new("RGB", (320, 280), "white").save(buffer, format="PNG")
            payload = {
                "productName": "제로이드 이지워시 마일드 선크림",
                "fileName": "zeroid.png",
                "dataBase64": base64.b64encode(buffer.getvalue()).decode("ascii"),
                "sourceUrl": "https://official.example/zeroid",
            }
            with (
                patch.object(app, "MEDIA_DIR", media),
                patch.object(app, "ASSETS_FILE", root / "assets.json"),
            ):
                asset = app.save_operator_product_asset(payload)
                self.assertTrue(asset["sourceAssetVerified"])
                self.assertEqual(asset["referenceProvenance"], "operator_verified_product_asset")
                profile = app.verified_product_source_profile([], payload["productName"])
                self.assertEqual(profile["sourceAssetFile"], asset["file"])
                local_file = app.local_media_path(asset["file"])
                self.assertIsNotNone(local_file)
                self.assertTrue(local_file.exists())

                second = app.save_operator_product_asset({**payload, "fileName": "zeroid-new.png"})
                active = app.operator_product_asset_records()
                self.assertEqual([item["id"] for item in active], [second["id"]])
                archived_old = next(item for item in app.operator_product_asset_records(include_archived=True) if item["id"] == asset["id"])
                self.assertEqual(archived_old["replacedBy"], second["id"])
                self.assertTrue(local_file.exists(), "replacement must preserve the previous original")

                archived = app.archive_operator_product_asset(second["id"])
                self.assertEqual(archived["status"], "archived")
                self.assertEqual(app.verified_product_source_profile([], payload["productName"])["productName"], "")
                second_file = app.local_media_path(second["file"])
                self.assertIsNotNone(second_file)
                self.assertTrue(second_file.exists(), "archive must remain recoverable and keep the original file")


class PublishPackageAuditTests(unittest.TestCase):
    def package(self) -> dict:
        image_ids = ["hero", "body-1", "body-2", "body-3"]
        blocks = [
            {"kind": "paragraph", "sourceBlockId": "p1", "sourceType": "paragraph"},
            {"kind": "table", "sourceBlockId": "t1", "sourceType": "table"},
            {"kind": "heading", "sourceBlockId": "faq1", "sourceType": "faq_group", "text": "Q1. 질문 하나"},
            {"kind": "heading", "sourceBlockId": "faq1", "sourceType": "faq_group", "text": "Q2. 질문 둘"},
            {"kind": "heading", "sourceBlockId": "faq1", "sourceType": "faq_group", "text": "Q3. 질문 셋"},
            {"kind": "related_links", "sourceBlockId": "related1", "sourceType": "list", "links": [{"title": "관련 글", "url": "https://example.test/post"}]},
        ]
        return {
            "platform": "naver",
            "title": "검증할 제목",
            "text": "읽기 쉬운 본문과 표입니다.",
            "html": '<p style="margin:0 auto 28px !important">본문</p><table></table>',
            "blocks": blocks,
            "images": [{"assetId": identifier} for identifier in image_ids],
            "imageAnchors": [{"assetId": identifier} for identifier in image_ids],
            "sourceBlockTypeCounts": {"paragraph": 1, "table": 1, "faq_group": 1},
            "expected": {"representativeAssetId": "hero"},
        }

    def test_complete_publish_package_passes_one_audit_contract(self) -> None:
        import app

        audit = app.publish_package_preflight_audit(self.package(), related_posts_available=True)
        self.assertTrue(audit["passed"], audit)
        self.assertEqual(audit["blockingIssues"], [])
        self.assertEqual(audit["advisories"], [])

    def test_broken_table_and_duplicate_related_section_are_reported_by_scope(self) -> None:
        import app

        package = self.package()
        package["text"] += "\n| 항목 | 값 |\n| --- | --- |"
        package["blocks"].append({
            "kind": "related_links", "sourceBlockId": "related2", "sourceType": "list",
            "links": [{"title": "다른 글", "url": "https://example.test/other"}],
        })
        audit = app.publish_package_preflight_audit(package, related_posts_available=True)
        self.assertFalse(audit["passed"])
        self.assertIn("raw_markdown_table_absent", audit["blockingIssues"])
        self.assertIn("related_posts_single_group", audit["advisories"])
        self.assertEqual(audit["repairScope"], "renderer")


class PostPublicationAuditTests(unittest.TestCase):
    def test_tistory_public_markup_is_compared_with_frozen_package(self) -> None:
        import app

        html = """<article class="entry-content">
        <p style="margin:0 auto 28px !important">본문입니다.</p>
        <figure data-ke-type="image"><img src="1.jpg"></figure>
        <figure data-ke-type="image"><img src="2.jpg"></figure>
        <figure data-ke-type="image"><img src="3.jpg"></figure>
        <figure data-ke-type="image"><img src="4.jpg"></figure>
        <table><tr><td>값</td></tr></table>
        <h2>자주 묻는 질문</h2><h3>Q1. 하나</h3><h3>Q2. 둘</h3><h3>Q3. 셋</h3>
        <h2>함께 보면 좋은 글</h2><a href="https://example.test/related">관련 글</a>
        </article>"""
        audit = app.audit_public_post_markup(html, "tistory", {
            "totalImageCount": 4, "nativeTableCount": 1,
            "faqQuestionCount": 3, "faqGroupCount": 1,
            "relatedSectionCount": 1, "relatedLinkCount": 1,
            "paragraphCount": 1,
        })
        self.assertTrue(audit["passed"], audit)
        self.assertEqual(audit["metrics"]["imageCount"], 4)

    def test_due_publication_audit_updates_state_without_republishing(self) -> None:
        import app
        from job_store import JobStore

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            queue_file = root / "queue.json"
            row = {
                "id": "publish-1", "draftId": "draft-1", "platform": "naver",
                "title": "공개 글", "status": "published",
                "publishedUrl": "https://blog.naver.com/example/123",
                "postPublishAuditDueAt": "2020-01-01T00:00:00+00:00",
            }
            app.write_json(queue_file, [row])
            store = JobStore(root / "jobs.sqlite3")
            with (
                patch.object(app, "QUEUE_FILE", queue_file),
                patch.object(app, "JOB_STORE", store),
                patch.object(app, "audit_public_post_url", return_value={
                    "passed": True, "state": "passed", "blockingIssues": [],
                    "indexCheck": {"status": "platform_managed"},
                }),
            ):
                result = app.run_due_post_publish_audits()
                saved = app.read_json(queue_file, [])[0]
            self.assertEqual(result["checked"], 1)
            self.assertEqual(saved["status"], "published")
            self.assertEqual(saved["postPublishAuditState"], "completed")
            self.assertNotIn("postPublishAuditDueAt", saved)


class SchedulePauseResumeTests(unittest.TestCase):
    def test_pause_preserves_queue_and_resume_restores_previous_mode(self) -> None:
        import app

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config_file = root / "config.json"
            queue_file = root / "queue.json"
            app.write_json(config_file, {
                "schedule": {"enabled": True, "autoPublish": True, "minIntervalMinutes": 60, "maxIntervalMinutes": 120},
                "publishing": {"mode": "scheduled_auto", "autoPublish": True, "requireUserClick": False},
            })
            rows = [
                {"id": "active", "status": "editor_opening", "autoPublish": True},
                {"id": "next", "status": "scheduled", "autoPublish": True, "scheduleAt": "2099-01-01T10:00:00+09:00", "title": "다음 글"},
            ]
            app.write_json(queue_file, rows)
            with (
                patch.object(app, "CONFIG_FILE", config_file),
                patch.object(app, "QUEUE_FILE", queue_file),
                patch.object(app, "reflow_reservations_after_downtime", return_value={}),
            ):
                paused = app.pause_schedule_after_current()
                self.assertTrue(paused["paused"])
                self.assertEqual(paused["activeCount"], 1)
                self.assertEqual(app.read_json(queue_file, []), rows)
                resumed = app.resume_paused_schedule()
                saved_config = app.read_json(config_file, {})
            self.assertTrue(resumed["enabled"])
            self.assertTrue(resumed["autoPublish"])
            self.assertFalse(resumed["paused"])
            self.assertTrue(saved_config["publishing"]["autoPublish"])


if __name__ == "__main__":
    unittest.main()
