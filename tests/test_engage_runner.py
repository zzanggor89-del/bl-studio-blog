from __future__ import annotations

import unittest
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from engage_runner import (
    HARD_MIN_DELAY_SEC,
    PACE_NONE,
    PACE_POST,
    EngageRunner,
    clamp_delay_sec,
)
from engage_scripts import ENGAGE_BUDDY_JS, ENGAGE_POST_JS


class EngageUnitBuildTests(unittest.TestCase):
    def test_blog_id_and_post_id_extraction(self) -> None:
        import app

        url = "https://blog.naver.com/Friend123/224330114219"
        self.assertEqual(app.naver_blog_id_from_post_url(url), "friend123")
        self.assertEqual(app.naver_post_id_from_url(url), "friend123/224330114219")
        self.assertEqual(app.naver_blog_id_from_post_url("https://example.com/x"), "")
        self.assertEqual(app.naver_post_id_from_url("https://blog.naver.com/friend"), "")

    def test_build_units_respects_actions_and_drafts(self) -> None:
        import app

        targets = [
            {"id": "t1", "url": "https://blog.naver.com/a/111", "title": "글A", "commentDraft": "댓글A", "neighborMessageDraft": "문구A"},
            {"id": "t2", "url": "https://blog.naver.com/b/222", "title": "글B", "commentDraft": "", "neighborMessageDraft": "문구B"},
        ]
        units = app.engage_build_units(
            targets,
            {"like": True, "comment": True, "neighbor": True},
            "mine",
            history={"comment": set(), "like": set(), "neighbor": set()},
        )
        posts = [unit for unit in units if unit["type"] == "post"]
        buddies = [unit for unit in units if unit["type"] == "buddy"]
        # 댓글 초안이 없는 t2는 댓글 없이 공감만, t1은 공감+댓글.
        self.assertEqual(len(posts), 2)
        self.assertTrue(posts[0]["doLike"] and posts[0]["doComment"])
        self.assertTrue(posts[1]["doLike"] and not posts[1]["doComment"])
        self.assertEqual(posts[0]["blogId"], "a")
        self.assertEqual(posts[0]["postId"], "naver:a/111")
        self.assertEqual(len(buddies), 2)
        self.assertEqual(buddies[0]["blogId"], "a")
        self.assertEqual(posts[0]["pace"], PACE_POST)
        self.assertEqual(buddies[0]["pace"], PACE_NONE)
        self.assertFalse(posts[0]["delayAfterTarget"])
        self.assertTrue(buddies[0]["delayAfterTarget"])

    def test_build_units_like_only(self) -> None:
        import app

        targets = [{"id": "t1", "url": "https://blog.naver.com/a/111", "title": "글A", "commentDraft": "댓글A"}]
        units = app.engage_build_units(
            targets,
            {"like": True, "comment": False, "neighbor": False},
            "mine",
            history={"comment": set(), "like": set(), "neighbor": set()},
        )
        self.assertEqual(len(units), 1)
        self.assertTrue(units[0]["doLike"])
        self.assertFalse(units[0]["doComment"])
        self.assertEqual(units[0]["commentText"], "")

    def test_build_units_skip_completed_post_actions_and_neighbor_blog(self) -> None:
        import app

        with TemporaryDirectory() as folder:
            history_file = Path(folder) / "engagement.json"
            target_file = Path(folder) / "neighbor-targets.json"
            history_file.write_text(json.dumps([
                {"action": "comment", "result": "done", "postId": "a/111", "url": "https://blog.naver.com/a/111"},
                {"action": "like", "result": "done", "postId": "a/111", "url": "https://blog.naver.com/a/111"},
                {"action": "neighbor", "result": "done", "blogId": "a", "url": "https://blog.naver.com/a/111"},
            ]), encoding="utf-8")
            target_file.write_text("[]", encoding="utf-8")
            targets = [
                {"id": "old", "url": "https://blog.naver.com/a/111", "title": "이미 처리", "commentDraft": "댓글", "neighborMessageDraft": "신청"},
                {"id": "new", "url": "https://blog.naver.com/b/222", "title": "새 대상", "commentDraft": "댓글", "neighborMessageDraft": "신청"},
            ]
            with patch.object(app, "ENGAGEMENT_FILE", history_file), patch.object(app, "NEIGHBOR_TARGETS_FILE", target_file):
                units = app.engage_build_units(targets, {"like": True, "comment": True, "neighbor": True}, "mine")

        self.assertEqual({unit["targetId"] for unit in units}, {"new"})
        self.assertEqual(len(units), 2)

    def test_build_units_only_one_neighbor_request_per_blog_in_session(self) -> None:
        import app

        with TemporaryDirectory() as folder:
            history_file = Path(folder) / "engagement.json"
            target_file = Path(folder) / "neighbor-targets.json"
            history_file.write_text("[]", encoding="utf-8")
            target_file.write_text("[]", encoding="utf-8")
            targets = [
                {"id": "p1", "url": "https://blog.naver.com/a/111", "title": "첫 글", "commentDraft": "댓글", "neighborMessageDraft": "신청"},
                {"id": "p2", "url": "https://blog.naver.com/a/222", "title": "둘째 글", "commentDraft": "댓글", "neighborMessageDraft": "신청"},
            ]
            with patch.object(app, "ENGAGEMENT_FILE", history_file), patch.object(app, "NEIGHBOR_TARGETS_FILE", target_file):
                units = app.engage_build_units(targets, {"like": False, "comment": False, "neighbor": True}, "mine")

        self.assertEqual(len(units), 1)
        self.assertEqual(units[0]["blogId"], "a")

    def test_archived_actions_survive_candidate_clear(self) -> None:
        import app

        with TemporaryDirectory() as folder:
            history_file = Path(folder) / "engagement.json"
            target_file = Path(folder) / "neighbor-targets.json"
            history_file.write_text("[]", encoding="utf-8")
            targets = [
                {
                    "id": "commented",
                    "url": "https://blog.naver.com/a/111",
                    "title": "처리 글",
                    "lastAction": "comment",
                    "lastResult": "done",
                    "lastNote": "공감 완료 · 댓글 등록 완료",
                },
                {
                    "id": "neighbor",
                    "url": "https://blog.naver.com/b/222",
                    "title": "이웃 대상",
                    "lastAction": "neighbor",
                    "lastResult": "done",
                    "lastNote": "서로이웃 신청 완료",
                },
            ]
            target_file.write_text(json.dumps(targets, ensure_ascii=False), encoding="utf-8")
            with patch.object(app, "ENGAGEMENT_FILE", history_file), patch.object(app, "NEIGHBOR_TARGETS_FILE", target_file):
                app.archive_neighbor_target_history(targets)
                target_file.write_text("[]", encoding="utf-8")
                history = app.engage_completed_history()

        self.assertIn("naver:a/111", history["comment"])
        self.assertIn("naver:a/111", history["like"])
        self.assertIn("b", history["neighbor"])

    def test_tistory_url_normalization_rejects_non_post_pages(self) -> None:
        import app

        self.assertEqual(
            app.normalize_tistory_post_url("sample.tistory.com/123?ref=home#comments"),
            "https://sample.tistory.com/123",
        )
        self.assertEqual(
            app.normalize_tistory_post_url("https://sample.tistory.com/entry/useful-post"),
            "https://sample.tistory.com/entry/useful-post",
        )
        self.assertIsNone(app.normalize_tistory_post_url("https://sample.tistory.com/"))
        self.assertIsNone(app.normalize_tistory_post_url("https://sample.tistory.com/category/news"))
        self.assertIsNone(app.normalize_tistory_post_url("https://example.com/123"))

    def test_tistory_units_use_post_actions_without_neighbor(self) -> None:
        import app

        targets = [{
            "id": "tistory-1",
            "platformKey": "tistory",
            "url": "https://sample.tistory.com/123",
            "title": "티스토리 글",
            "commentDraft": "내용을 나눠 설명한 부분이 기억에 남네요",
        }]
        units = app.engage_build_units(
            targets,
            {"like": True, "comment": True, "neighbor": True},
            "my-naver-blog",
            history={"comment": set(), "like": set(), "neighbor": set()},
        )

        self.assertEqual(len(units), 1)
        self.assertEqual(units[0]["type"], "post")
        self.assertEqual(units[0]["platform"], "tistory")
        self.assertEqual(units[0]["blogId"], "sample.tistory.com")
        self.assertEqual(units[0]["postId"], "tistory:https://sample.tistory.com/123")
        self.assertTrue(units[0]["doLike"])
        self.assertTrue(units[0]["doComment"])

    def test_daum_tistory_search_parses_direct_post_cards(self) -> None:
        import app

        page = """
        <c-title slot="title" data-href="https://health-note.tistory.com/123">
          [의학정보] 건강검진 확인 방법
        </c-title>
        <c-contents-desc slot="contents">
          검진 대상과 준비 사항을 정리한 공개 글입니다.
        </c-contents-desc>
        </c-doc-web>
        """
        with patch.object(app, "fetch_text", return_value=page):
            rows = app.parse_daum_tistory_results("의학정보", limit=10)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["url"], "https://health-note.tistory.com/123")
        self.assertEqual(rows[0]["collectionProvider"], "Daum Tistory Search")
        self.assertIn("검진 대상", rows[0]["summary"])

    def test_tistory_collection_stops_before_google_when_daum_fills_limit(self) -> None:
        import app

        rows = [
            {
                "title": f"글 {index}",
                "url": f"https://sample{index}.tistory.com/{index}",
                "summary": "관련 공개 글",
            }
            for index in range(1, 4)
        ]
        with patch.object(app, "parse_daum_tistory_results", return_value=rows), patch.object(
            app, "parse_bing_blog_results"
        ) as bing, patch.object(app, "parse_google_blog_results") as google:
            collected = app.collect_tistory_community_posts("의학정보", limit=3)
        self.assertEqual(len(collected), 3)
        bing.assert_not_called()
        google.assert_not_called()

    def test_platform_history_keeps_naver_and_tistory_posts_separate(self) -> None:
        import app

        with TemporaryDirectory() as folder:
            history_file = Path(folder) / "engagement.json"
            target_file = Path(folder) / "neighbor-targets.json"
            history_file.write_text(json.dumps([
                {
                    "action": "comment",
                    "result": "done",
                    "postId": "a/111",
                    "url": "https://blog.naver.com/a/111",
                },
                {
                    "action": "comment",
                    "result": "done",
                    "platformKey": "tistory",
                    "url": "https://sample.tistory.com/111",
                },
            ]), encoding="utf-8")
            target_file.write_text("[]", encoding="utf-8")
            with patch.object(app, "ENGAGEMENT_FILE", history_file), patch.object(app, "NEIGHBOR_TARGETS_FILE", target_file):
                history = app.engage_completed_history()

        self.assertIn("naver:a/111", history["comment"])
        self.assertIn("tistory:https://sample.tistory.com/111", history["comment"])

    def test_default_config_has_engagement_section(self) -> None:
        import app

        section = app.DEFAULT_CONFIG["engagement"]
        self.assertGreaterEqual(section["delayMinSec"], HARD_MIN_DELAY_SEC)
        self.assertGreaterEqual(section["delayMaxSec"], section["delayMinSec"])
        self.assertNotIn("neighborDelaySec", section)

    def test_local_comment_fallback_does_not_claim_fake_experience(self) -> None:
        import app

        draft = app.neighbor_target_drafts({
            "title": "건강e음 활용법",
            "summary": "건강e음에서 검사 결과와 건강 기록을 확인하는 방법을 소개합니다.",
        })
        self.assertNotIn("제 경험", draft["commentDraft"])
        self.assertNotIn("특히 인상적이었어요", draft["commentDraft"])
        self.assertIn("건강e음", draft["commentDraft"])
        self.assertNotIn("정리 감사합니다", draft["commentDraft"])
        self.assertLessEqual(len(draft["commentDraft"]), 120)
        self.assertFalse(any(mark in draft["commentDraft"] for mark in ('"', "'", ",", ".")))

    def test_engagement_sanitizer_removes_generated_copy_punctuation(self) -> None:
        import app

        cleaned = app.sanitize_engagement_text('"측정 조건"이 중요하네요, 다시 봤어요.')
        self.assertEqual(cleaned, "측정 조건 이 중요하네요 다시 봤어요")

    def test_engagement_polisher_removes_stacked_past_tense(self) -> None:
        import app

        cleaned = app.polish_engagement_korean("후반 설명이 도움이 되었어서 다시 확인했어요.")
        self.assertEqual(cleaned, "후반 설명이 도움이 되어 다시 확인했어요")

    def test_engagement_polisher_replaces_formal_model_ending(self) -> None:
        import app

        cleaned = app.polish_engagement_korean("예방형은 시범지역만 가능하다는 점을 처음 알게 되었습니다.")
        self.assertEqual(cleaned, "예방형은 시범지역만 가능하다는 점을 처음 알았네요")
        self.assertFalse(any(mark in cleaned for mark in ('"', "'", ",", ".")))

    def test_long_comment_is_shortened_at_complete_sentence(self) -> None:
        import app

        generated = (
            "기상 직후 공복 커피가 위염이나 불안감이 있는 사람에게 부담이 될 수 있다는 조건을 보고 "
            "그동안 아무 생각 없이 마시던 모닝커피를 다시 돌아보게 되었어요 "
            "아침 커피의 적정 시간이 오전 9~11시라는 설명도 기억해두려고요"
        )
        cleaned = app.complete_engagement_comment(generated, maximum=110)
        self.assertEqual(
            cleaned,
            "기상 직후 공복 커피가 위염이나 불안감이 있는 사람에게 부담이 될 수 있다는 조건을 보고 "
            "그동안 아무 생각 없이 마시던 모닝커피를 다시 돌아보게 되었어요",
        )
        self.assertLessEqual(len(cleaned), 110)

    def test_incomplete_comment_is_rejected_instead_of_sliced(self) -> None:
        import app

        generated = "아침 커피의 적정 시간이 오전 9~11시라는"
        self.assertEqual(app.complete_engagement_comment(generated, maximum=110), "")

    def test_old_ai_comment_version_is_refreshed(self) -> None:
        import app

        with TemporaryDirectory() as folder:
            target_file = Path(folder) / "neighbor-targets.json"
            target_file.write_text(
                '[{"id":"t1","url":"https://blog.naver.com/a/111","title":"검사 조건","status":"draft_ready","commentDraft":"예전 댓글입니다.","draftProvider":"deepseek-v4-flash"}]',
                encoding="utf-8",
            )
            replacement = {
                "commentDraft": "측정 시점을 나눠 본 설명이 기억에 남네요",
                "neighborMessageDraft": "관심사가 비슷해 편하게 소통하고 싶어 신청드려요",
                "draftProvider": "deepseek-test",
                "commentPromptVersion": app.ENGAGEMENT_DRAFT_PROMPT_VERSION,
            }
            with patch.object(app, "NEIGHBOR_TARGETS_FILE", target_file), patch.object(
                app, "generate_neighbor_target_drafts", return_value=replacement
            ):
                result = app.prepare_auto_engage_comment_drafts([{"id": "t1", "draftProvider": "deepseek-v4-flash"}])
            stored = __import__("json").loads(target_file.read_text(encoding="utf-8"))

        self.assertEqual(result["generated"], 1)
        self.assertEqual(stored[0]["commentPromptVersion"], app.ENGAGEMENT_DRAFT_PROMPT_VERSION)
        self.assertNotIn(".", stored[0]["commentDraft"])

    def test_current_prompt_without_source_coverage_is_refreshed(self) -> None:
        import app

        with TemporaryDirectory() as folder:
            target_file = Path(folder) / "neighbor-targets.json"
            target_file.write_text(
                json.dumps([{
                    "id": "t1",
                    "url": "https://blog.naver.com/a/111",
                    "title": "검사 조건",
                    "status": "draft_ready",
                    "commentDraft": "원문 확인 기록이 없는 댓글",
                    "draftProvider": "deepseek-v4-flash",
                    "commentPromptVersion": app.ENGAGEMENT_DRAFT_PROMPT_VERSION,
                    "sourceCoverage": 0,
                }], ensure_ascii=False),
                encoding="utf-8",
            )
            replacement = {
                "commentDraft": "측정 전 휴식 조건을 따로 본 설명이 기억에 남네요",
                "neighborMessageDraft": "관심사가 비슷해 편하게 소통하고 싶어 신청드려요",
                "draftProvider": "deepseek-test",
                "commentPromptVersion": app.ENGAGEMENT_DRAFT_PROMPT_VERSION,
                "sourceCoverage": 1.0,
            }
            with patch.object(app, "NEIGHBOR_TARGETS_FILE", target_file), patch.object(
                app, "generate_neighbor_target_drafts", return_value=replacement
            ):
                result = app.prepare_auto_engage_comment_drafts([{
                    "id": "t1",
                    "draftProvider": "deepseek-v4-flash",
                    "commentPromptVersion": app.ENGAGEMENT_DRAFT_PROMPT_VERSION,
                    "sourceCoverage": 0,
                }])

        self.assertEqual(result["generated"], 1)

    def test_ai_comment_records_full_public_body_coverage(self) -> None:
        import app

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self):
                return json.dumps({
                    "choices": [{"message": {"content": json.dumps({
                        "commentDraft": "시범지역 거주 조건이 적용 대상을 가르는 부분은 기억해두려고요",
                        "neighborMessageDraft": "건강 정책을 살펴보는 관심사가 비슷해 편하게 소통하고 싶어 신청드려요",
                    }, ensure_ascii=False)}}],
                }, ensure_ascii=False).encode("utf-8")

        excerpt = (
            "도입부 뒤 본문에서는 예방형 지원의 적용 대상을 설명합니다 "
            "시범지역 거주 조건이 대상 여부를 가르는 점을 사례와 함께 안내합니다 "
        ) * 30
        details = {"excerpt": excerpt, "fullLength": len(excerpt)}
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test-key"}, clear=False), patch.object(
            app, "source_page_details", return_value=details
        ), patch.object(
            app, "config_data", return_value={"ai": {"writingModel": "deepseek-v4-flash"}}
        ), patch.object(app, "urlopen", return_value=FakeResponse()):
            result = app.generate_neighbor_target_drafts({
                "title": "건강생활 실천지원금 신청 방법",
                "keyword": "건강 정책",
                "url": "https://blog.naver.com/example/123456789",
            })

        self.assertEqual(result["sourceCharCount"], len(excerpt))
        self.assertEqual(result["sourceCharsSent"], len(excerpt.strip()))
        self.assertEqual(result["sourceCoverage"], 1.0)
        self.assertEqual(result["commentPromptVersion"], app.ENGAGEMENT_DRAFT_PROMPT_VERSION)
        self.assertFalse(any(mark in result["commentDraft"] for mark in ('"', "'", ",", ".")))

    def test_old_comment_is_marked_stale_and_hidden_until_full_source_refresh(self) -> None:
        import app

        with TemporaryDirectory() as folder:
            target_file = Path(folder) / "neighbor-targets.json"
            target_file.write_text(
                '[{"id":"t1","commentDraft":"\\\"조건\\\"이 중요하네요, 다시 봤어요.","draftProvider":"deepseek-v4-flash"}]',
                encoding="utf-8",
            )
            with patch.object(app, "NEIGHBOR_TARGETS_FILE", target_file):
                rows = app.neighbor_targets_for_response()

        self.assertTrue(rows[0]["draftStale"])
        self.assertEqual(rows[0]["commentDraft"], "")
        self.assertEqual(rows[0]["neighborMessageDraft"], "")

    def test_auto_engage_refreshes_local_comment_drafts(self) -> None:
        import app

        with TemporaryDirectory() as folder:
            target_file = Path(folder) / "neighbor-targets.json"
            target_file.write_text(
                '[{"id":"t1","url":"https://blog.naver.com/a/111","title":"건강e음","summary":"건강 기록을 확인하는 방법입니다.","status":"candidate","commentDraft":"고정 문구"}]',
                encoding="utf-8",
            )
            with patch.object(app, "NEIGHBOR_TARGETS_FILE", target_file), patch.object(
                app,
                "generate_neighbor_target_drafts",
                return_value={
                    "commentDraft": "관심 있던 내용이라 읽어봤는데, 필요한 부분이 잘 정리돼 있네요.",
                    "neighborMessageDraft": "관심사가 비슷해 보여 서로이웃 신청드려요.",
                    "draftProvider": "deepseek-test",
                },
            ):
                result = app.prepare_auto_engage_comment_drafts([{"id": "t1"}])
            stored = __import__("json").loads(target_file.read_text(encoding="utf-8"))

        self.assertEqual(result["generated"], 1)
        self.assertEqual(stored[0]["draftProvider"], "deepseek-test")
        self.assertIn("관심 있던 내용", stored[0]["commentDraft"])


class FakeClock:
    def __init__(self) -> None:
        self.mono = 0.0
        self.epoch = 1_700_000_000.0

    def advance(self, seconds: float) -> None:
        self.mono += seconds
        self.epoch += seconds


def make_runner(clock: FakeClock | None = None) -> EngageRunner:
    clock = clock or FakeClock()
    return EngageRunner(now_mono=lambda: clock.mono, now_epoch=lambda: clock.epoch, jitter=lambda a, b: a)


def post_unit(unit_id: str = "p1") -> dict:
    return {"id": unit_id, "type": "post", "pace": PACE_POST, "url": "https://blog.naver.com/a/1", "title": "글1", "doLike": True, "doComment": True}


def buddy_unit(unit_id: str = "b1") -> dict:
    return {"id": unit_id, "type": "buddy", "pace": PACE_POST, "delayAfterTarget": True, "blogId": "friend", "title": "친구"}


class ClampTests(unittest.TestCase):
    def test_comment_delay_has_hard_floor(self) -> None:
        self.assertEqual(clamp_delay_sec(3, 8), (HARD_MIN_DELAY_SEC, HARD_MIN_DELAY_SEC))
        self.assertEqual(clamp_delay_sec(45, 10), (45.0, 45.0))
        self.assertEqual(clamp_delay_sec(30, 60), (30.0, 60.0))

class RunnerFlowTests(unittest.TestCase):
    def test_platform_runners_are_independent(self) -> None:
        naver = make_runner()
        tistory = make_runner()
        naver_unit = post_unit("naver-1")
        tistory_unit = post_unit("tistory-1")
        tistory_unit["platform"] = "tistory"
        naver.start([naver_unit], {})
        tistory.start([tistory_unit], {})
        self.assertTrue(naver.state()["running"])
        self.assertTrue(tistory.state()["running"])
        self.assertEqual(naver.claim()["unit"]["id"], "naver-1")
        self.assertEqual(tistory.claim()["unit"]["id"], "tistory-1")

    def test_claim_returns_first_unit_then_blocks_until_report(self) -> None:
        clock = FakeClock()
        runner = make_runner(clock)
        runner.start([post_unit()], {"delayMinSec": 30, "delayMaxSec": 30})
        first = runner.claim()
        self.assertTrue(first["running"])
        self.assertEqual(first["unit"]["id"], "p1")
        again = runner.claim()
        self.assertIsNone(again["unit"])

    def test_claim_does_not_skip_to_second_unit_before_first_report(self) -> None:
        runner = make_runner()
        runner.start([post_unit("p1"), post_unit("p2")], {"delayMinSec": 30, "delayMaxSec": 30})
        first = runner.claim()
        self.assertEqual(first["unit"]["id"], "p1")
        blocked = runner.claim()
        self.assertIsNone(blocked["unit"])
        self.assertEqual(blocked["waitingReason"], "in_progress")
        self.assertEqual(blocked["current"]["id"], "p1")

    def test_host_restart_requeues_current_unit_for_retry(self) -> None:
        runner = make_runner()
        runner.start([post_unit("p1"), post_unit("p2")], {"delayMinSec": 30, "delayMaxSec": 30})
        runner.claim()
        recovered = runner.recover_host_restart("호스트 재시작")
        self.assertEqual(recovered["recovered"], 1)
        self.assertEqual(runner.state()["units"][0]["status"], "pending")
        retry = runner.claim()
        self.assertEqual(retry["unit"]["id"], "p1")

    def test_host_restart_retry_cap_prevents_infinite_loop(self) -> None:
        runner = make_runner()
        runner.start([post_unit("p1")], {})
        for attempt in range(3):
            runner.claim()
            runner.recover_host_restart("호스트 재시작")
        runner.claim()
        recovered = runner.recover_host_restart("호스트 재시작")
        self.assertEqual(recovered["failedAfterRecovery"], 1)
        self.assertEqual(runner.state()["failed"], 1)


    def test_post_pace_waits_full_delay_between_units(self) -> None:
        clock = FakeClock()
        runner = make_runner(clock)
        runner.start([post_unit("p1"), post_unit("p2")], {"delayMinSec": 30, "delayMaxSec": 30})
        runner.claim()
        runner.report("p1", {"ok": True})
        blocked = runner.claim()
        self.assertIsNone(blocked["unit"])
        self.assertGreater(blocked["waitingUntil"], 0)
        clock.advance(29)
        self.assertIsNone(runner.claim()["unit"])
        clock.advance(1.1)
        nxt = runner.claim()
        self.assertEqual(nxt["unit"]["id"], "p2")

    def test_buddy_only_targets_use_the_shared_target_delay(self) -> None:
        clock = FakeClock()
        runner = make_runner(clock)
        runner.start([buddy_unit("b1"), buddy_unit("b2")], {"delayMinSec": 30, "delayMaxSec": 30})
        runner.claim()
        runner.report("b1", {"ok": True})
        clock.advance(29.9)
        self.assertIsNone(runner.claim()["unit"])
        clock.advance(0.2)
        self.assertEqual(runner.claim()["unit"]["id"], "b2")

    def test_post_and_buddy_run_as_one_target_then_wait(self) -> None:
        clock = FakeClock()
        runner = make_runner(clock)
        first_post = post_unit("p1")
        first_post["delayAfterTarget"] = False
        first_buddy = buddy_unit("b1")
        first_buddy["pace"] = PACE_NONE
        runner.start([first_post, first_buddy, post_unit("p2")], {"delayMinSec": 30, "delayMaxSec": 30})
        runner.claim()
        runner.report("p1", {"ok": True})
        # 같은 대상의 서로이웃 신청은 별도 간격 없이 바로 이어진다.
        self.assertEqual(runner.claim()["unit"]["id"], "b1")
        runner.report("b1", {"ok": True})
        clock.advance(29.9)
        self.assertIsNone(runner.claim()["unit"])
        clock.advance(0.2)
        self.assertEqual(runner.claim()["unit"]["id"], "p2")

    def test_session_finishes_when_all_units_done(self) -> None:
        clock = FakeClock()
        runner = make_runner(clock)
        runner.start([post_unit()], {})
        runner.claim()
        runner.report("p1", {"ok": True})
        result = runner.claim()
        self.assertFalse(result["running"])
        self.assertTrue(result["finished"])
        self.assertFalse(runner.state()["running"])

    def test_stop_cancels_pending_units(self) -> None:
        clock = FakeClock()
        runner = make_runner(clock)
        runner.start([post_unit("p1"), post_unit("p2")], {})
        runner.claim()
        runner.report("p1", {"ok": True})
        runner.stop()
        state = runner.state()
        self.assertFalse(state["running"])
        self.assertEqual(state["cancelled"], 1)
        self.assertIsNone(runner.claim()["unit"])

    def test_daily_limit_stops_session(self) -> None:
        clock = FakeClock()
        runner = make_runner(clock)
        runner.start([buddy_unit("b1"), buddy_unit("b2")], {})
        runner.claim()
        runner.report("b1", {"ok": True, "skipped": True, "dailyLimitReached": True, "reason": "한도"})
        state = runner.state()
        self.assertFalse(state["running"])
        self.assertIn("한도", state["stopReason"])

    def test_buddy_auth_expiry_skips_only_remaining_buddy_units(self) -> None:
        clock = FakeClock()
        runner = make_runner(clock)
        runner.start(
            [post_unit("p1"), buddy_unit("b1"), post_unit("p2"), buddy_unit("b2")],
            {"delayMinSec": 30, "delayMaxSec": 30},
        )
        runner.claim()
        runner.report("p1", {"ok": True})
        clock.advance(31)
        self.assertEqual(runner.claim()["unit"]["id"], "b1")
        runner.report(
            "b1",
            {
                "ok": True,
                "skipped": True,
                "buddyAuthRequired": True,
                "reason": "네이버 서로이웃 팝업 재로그인 필요",
            },
        )

        state = runner.state()
        self.assertTrue(state["running"])
        self.assertEqual(next(unit for unit in state["units"] if unit["id"] == "b2")["status"], "skipped")
        self.assertEqual(next(unit for unit in state["units"] if unit["id"] == "p2")["status"], "pending")
        clock.advance(31)
        self.assertEqual(runner.claim()["unit"]["id"], "p2")

    def test_stale_in_progress_unit_is_failed_and_queue_moves_on(self) -> None:
        clock = FakeClock()
        runner = make_runner(clock)
        runner.start([post_unit("p1"), post_unit("p2")], {"delayMinSec": 30, "delayMaxSec": 30})
        runner.claim()
        clock.advance(241)
        # p1은 시간 초과로 실패 처리되고, 240초가 이미 지났으므로 p2가 바로 나온다.
        nxt = runner.claim()
        self.assertEqual(runner.state()["failed"], 1)
        self.assertEqual(nxt["unit"]["id"], "p2")

    def test_second_session_rejected_while_running(self) -> None:
        runner = make_runner()
        runner.start([post_unit()], {})
        with self.assertRaises(RuntimeError):
            runner.start([post_unit("p2")], {})

    def test_state_counts(self) -> None:
        clock = FakeClock()
        runner = make_runner(clock)
        runner.start([post_unit("p1"), post_unit("p2"), post_unit("p3")], {"delayMinSec": 30, "delayMaxSec": 30})
        runner.claim()
        runner.report("p1", {"ok": True})
        clock.advance(31)
        runner.claim()
        runner.report("p2", {"ok": True, "skipped": True, "reason": "이미 댓글"})
        clock.advance(31)
        runner.claim()
        runner.report("p3", {"ok": False, "reason": "실패"})
        state = runner.state()
        self.assertEqual((state["done"], state["skipped"], state["failed"]), (1, 1, 1))


class NaverAdapterTests(unittest.TestCase):
    def test_public_blog_slug_is_separate_from_login_id(self) -> None:
        from platforms.naver import NaverPlatformAdapter

        adapter = NaverPlatformAdapter(
            Path("."),
            lambda: {"account": {"blogId": "example_public_blog", "loginId": "example_login_id"}},
        )
        self.assertIn("blogId=example_public_blog", adapter.editor_url())
        self.assertNotIn("example_login_id", adapter.editor_url())


class BuddyScriptContractTests(unittest.TestCase):
    def test_post_script_never_counts_timeout_or_submit_failure_as_success(self) -> None:
        self.assertIn('{ ok: false, reason: "공감 결과 확인 30초 초과" }', ENGAGE_POST_JS)
        self.assertIn(': { ok: false, reason: submitted.reason || "댓글 등록 실패" };', ENGAGE_POST_JS)
        self.assertNotIn('댓글 등록 실패"} — 건너뜀', ENGAGE_POST_JS)

    def test_buddy_script_uses_loaded_buddy_form_and_has_own_timeout(self) -> None:
        self.assertIn('#each_buddy_add', ENGAGE_BUDDY_JS)
        self.assertIn('._buddyAddNext', ENGAGE_BUDDY_JS)
        self.assertIn('._addBothBuddy', ENGAGE_BUDDY_JS)
        self.assertIn('서로이웃을\\s*신청하였습니다', ENGAGE_BUDDY_JS)
        self.assertIn('window.alert = (message)', ENGAGE_BUDDY_JS)
        self.assertIn('상대 이웃 수가 5000명을 초과', ENGAGE_BUDDY_JS)
        self.assertIn("서로이웃 처리 35초 초과", ENGAGE_BUDDY_JS)
        self.assertNotIn('fetch("https://blog.naver.com/BuddyAdd.naver"', ENGAGE_BUDDY_JS)

    def test_server_worker_verifies_buddy_submission_before_recording_success(self) -> None:
        worker = (Path(__file__).resolve().parents[1] / "scripts" / "server-browser-worker.mjs").read_text(
            encoding="utf-8"
        )
        self.assertIn("async function verifyBuddySubmission", worker)
        self.assertIn("submittedUnconfirmed: true", worker)
        self.assertNotIn("result ||= {ok: true, reason: '서로이웃 신청 버튼 제출을 완료했습니다.'}", worker)

    def test_tistory_worker_waits_for_late_reaction_widget(self) -> None:
        worker = (Path(__file__).resolve().parents[1] / "scripts" / "server-browser-worker.mjs").read_text(
            encoding="utf-8"
        )
        self.assertIn("async function waitForVisibleLocator", worker)
        self.assertIn("const button = await waitForVisibleLocator(page", worker)
        self.assertIn("'button.uoc-icon'", worker)
        self.assertIn("timeoutMs = 6_000", worker)
        self.assertIn("공감 버튼이 없어 공감만 건너뜁니다.", worker)

    def test_engagement_worker_recovers_and_restarts_when_a_task_stalls(self) -> None:
        worker = (Path(__file__).resolve().parents[1] / "scripts" / "server-browser-worker.mjs").read_text(
            encoding="utf-8"
        )
        self.assertIn("await apiPost('/api/engage/recover'", worker)
        self.assertIn("withTimeout(page.close(), 5_000, null)", worker)
        self.assertIn("engage worker stalled for 180 seconds", worker)
        self.assertIn("process.exit(1)", worker)

    def test_server_worker_dispatches_native_tistory_comment_events(self) -> None:
        worker = (Path(__file__).resolve().parents[1] / "scripts" / "server-browser-worker.mjs").read_text(
            encoding="utf-8"
        )
        self.assertIn("await editor.pressSequentially(text", worker)
        self.assertIn("new InputEvent('input'", worker)
        self.assertIn("new KeyboardEvent('keyup'", worker)
        self.assertIn("submit.isDisabled()", worker)
        self.assertIn("스킨이 등록 버튼을 활성화하지 않았습니다.", worker)

    def test_server_worker_waits_for_naver_buddy_message_step(self) -> None:
        worker = (Path(__file__).resolve().parents[1] / "scripts" / "server-browser-worker.mjs").read_text(
            encoding="utf-8"
        )
        self.assertIn('label[for="each_buddy_add"]', worker)
        self.assertIn("textarea[name*=\"message\"]", worker)
        self.assertIn("timeout: 15_000", worker)
        self.assertIn("화면: ${diagnostic.slice(0, 120)", worker)
        self.assertIn("buddyAuthRequired: true", worker)
        self.assertIn("서로이웃 팝업 재로그인이 필요", worker)

    def test_official_deepseek_default_model_is_supported(self) -> None:
        import app

        self.assertEqual(app.DEFAULT_CONFIG["ai"]["writingModel"], "deepseek-v4-flash")
        payload = app.deepseek_completion_body({"model": "deepseek-v4-flash", "messages": []})
        self.assertEqual(payload["thinking"], {"type": "disabled"})


if __name__ == "__main__":
    unittest.main()
