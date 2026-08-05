from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from job_store import JobStore


class PublishPostconditionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.store = JobStore(Path(self.temporary.name) / "jobs.sqlite3")

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def ready_job(self, *, revision: str = "revision-1", representative: str = "") -> dict:
        article_id = "article-1"
        document = {
            "schemaVersion": 3,
            "documentId": article_id,
            "platform": "naver",
            "title": "검증할 글",
            "blocks": [{"blockId": "block-1", "type": "paragraph", "text": "본문"}],
        }
        bundle = {
            "revisionHash": revision,
            "document": document,
            "qualityGateV2": {"state": "pass_unapproved"},
            "sourceRecords": [],
            "evidenceItems": [],
            "claimLedger": {"claims": []},
        }
        self.store.save_article_bundle(article_id, {"id": article_id, "title": "검증할 글"}, bundle, platform="naver")
        self.store.save_human_review(
            article_id=article_id,
            platform="naver",
            reviewer_id="editor",
            decision="approved",
            revision_hash=revision,
            review_types=["editorial", "publish_preview"],
        )
        self.store.set_document_quality_state(article_id, "naver", revision, "publish_ready")
        return self.store.create_publish_job(
            article_id=article_id,
            platform="naver",
            revision_hash=revision,
            desired_settings={"visibility": "public", "representativeAssetId": representative},
        )

    def to_submitting(self, job: dict) -> dict:
        claimed = self.store.claim_due_publish_job("worker", now_utc="2030-01-01T00:00:00+00:00")
        for state in ("SESSION_CHECKING", "EDITOR_READY", "CONTENT_FILLED", "MEDIA_FILLED", "METADATA_FILLED", "PREVIEW_VERIFIED", "SUBMITTING"):
            self.store.transition_publish_job(claimed["publishJobId"], state)
        return self.store.get_publish_job(job["publishJobId"])

    @staticmethod
    def proof(**extra) -> dict:
        return {
            "contentConfirmed": True,
            "visibilityConfirmed": True,
            "remotePublicCheck": {"confirmed": True, "statusCode": 200},
            **extra,
        }

    def test_remote_url_without_public_page_proof_stays_unpublishable(self) -> None:
        job = self.to_submitting(self.ready_job())
        with self.assertRaisesRegex(ValueError, "confirmed remote public page"):
            self.store.transition_publish_job(
                job["publishJobId"],
                "PUBLISHED",
                remote_post_url="https://blog.example/post",
                verification={"contentConfirmed": True, "visibilityConfirmed": True},
            )

    def test_exact_manifest_and_representative_postconditions_are_required(self) -> None:
        job = self.to_submitting(self.ready_job(representative="image-1"))
        with self.assertRaisesRegex(ValueError, "structured manifest"):
            self.store.transition_publish_job(
                job["publishJobId"],
                "PUBLISHED",
                remote_post_url="https://blog.example/post",
                verification=self.proof(renderManifest={"blockIds": ["block-1"]}),
            )
        with self.assertRaisesRegex(ValueError, "representative image"):
            self.store.transition_publish_job(
                job["publishJobId"],
                "PUBLISHED",
                remote_post_url="https://blog.example/post",
                verification=self.proof(renderManifest={"blockIds": ["block-1"]}, inputManifestConfirmed=True),
            )

    def test_revision_change_after_queue_creation_blocks_publish(self) -> None:
        job = self.to_submitting(self.ready_job())
        replacement = {
            "revisionHash": "revision-2",
            "document": {"schemaVersion": 3, "documentId": "article-1", "platform": "naver", "title": "수정된 글", "blocks": []},
            "qualityGateV2": {"state": "pass_unapproved"},
        }
        self.store.save_platform_document("article-1", {"id": "article-1", "title": "수정된 글"}, replacement, platform="naver")
        with self.assertRaisesRegex(ValueError, "approved revision changed"):
            self.store.transition_publish_job(
                job["publishJobId"],
                "PUBLISHED",
                remote_post_url="https://blog.example/post",
                verification=self.proof(),
            )


if __name__ == "__main__":
    unittest.main()
