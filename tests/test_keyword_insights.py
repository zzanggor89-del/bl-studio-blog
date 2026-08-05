from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from keyword_insights import KeywordInsightStore, golden_score, smartblock_candidate


class KeywordInsightTests(unittest.TestCase):
    def test_golden_score_is_explainable_and_bounded(self) -> None:
        row = {"keyword": "건강한 식단", "total_search": 12000, "monthly_blog_issue": 150,
               "opportunity_score": 82, "measurement_mode": "measured"}
        result = golden_score(row, [])
        self.assertTrue(0 <= result["goldenScore"] <= 100)
        self.assertEqual(sum(result["scoreBreakdown"].values()), result["goldenScore"])
        self.assertEqual(result["confidence"], "측정")

    def test_snapshot_and_smartblock_cache(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            store = KeywordInsightStore(Path(folder) / "insights.sqlite3")
            store.snapshot([{"keyword": "수면 건강", "demand_signal": 77, "opportunity_score": 70}])
            self.assertEqual(store.history("수면 건강")[0]["demand_signal"], 77)
            result = {"keyword": "수면 건강", "checkedAt": "2099-01-01T00:00:00+00:00", "status": "candidate"}
            store.save_smartblock("수면 건강", result)
            self.assertEqual(store.cached_smartblock("수면 건강")["status"], "candidate")

    def test_smartblock_public_markers_are_candidates(self) -> None:
        result = smartblock_candidate("화담숲 예약", ["화담숲 입장료"], lambda _url: '<div class="view_wrap">blog.naver.com</div>')
        self.assertEqual(result["status"], "candidate")
        self.assertIn("VIEW·블로그", result["blockTypes"])
        self.assertIn("공식 판정이 아닙니다", result["notice"])


if __name__ == "__main__":
    unittest.main()
