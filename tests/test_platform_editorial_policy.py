from __future__ import annotations

import unittest

from platform_editorial_policy import (
    content_length_profile,
    platform_package_issues,
    platform_policy,
    resolve_platform_category,
)


class PlatformEditorialPolicyTests(unittest.TestCase):
    def test_dual_platform_uses_richer_canonical_length(self) -> None:
        profile = content_length_profile("long", ["naver", "tistory"])
        self.assertEqual(profile["platform"], "tistory")
        self.assertEqual(profile["minimum"], 2600)

    def test_short_and_medium_modes_remain_explicit_overrides(self) -> None:
        self.assertEqual(content_length_profile("short", ["tistory"])["minimum"], 550)
        self.assertEqual(content_length_profile("medium", ["tistory"])["minimum"], 1000)

    def test_tistory_requires_category_and_complete_image_set(self) -> None:
        issues = platform_package_issues(
            "tistory",
            category="",
            representative_asset_id="",
            body_image_count=2,
        )
        self.assertIn("platform_category_missing", issues)
        self.assertIn("representative_image_missing", issues)
        self.assertIn("body_images_short:2/3", issues)

    def test_category_default_is_only_used_for_uncategorized_drafts(self) -> None:
        settings = {"tistory": {"defaultCategory": "생활정보", "categoryMap": {}}}
        self.assertEqual(resolve_platform_category("tistory", "건강", settings), "건강")
        self.assertEqual(resolve_platform_category("tistory", "", settings), "생활정보")

    def test_related_link_policy_has_a_relevance_floor(self) -> None:
        self.assertGreaterEqual(platform_policy("naver").related_post_min_score, 4)


if __name__ == "__main__":
    unittest.main()
