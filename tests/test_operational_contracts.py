from __future__ import annotations

import tempfile
import unittest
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


if __name__ == "__main__":
    unittest.main()
