import unittest

from desktop_shell import classify_engage_buddy_alert, tistory_structure_is_verified


class TistoryManifestGateTests(unittest.TestCase):
    def test_accepts_full_dom_match_for_legacy_block_metadata_mismatch(self):
        audit = {
            "passed": False,
            "failures": [
                "content_blocks_missing",
                "content_block_identity_mismatch",
                "content_block_types_mismatch",
            ],
        }
        self.assertTrue(tistory_structure_is_verified(audit, 28, 28))

    def test_does_not_hide_image_or_content_loss(self):
        self.assertFalse(
            tistory_structure_is_verified(
                {"passed": False, "failures": ["images_missing"]},
                28,
                28,
            )
        )
        self.assertFalse(
            tistory_structure_is_verified(
                {"passed": False, "failures": ["content_blocks_missing"]},
                20,
                28,
            )
        )

    def test_buddy_5000_alert_is_acknowledged_as_a_skip(self):
        result = classify_engage_buddy_alert(
            "죄송합니다. zoe_peak님은 이웃수 5000명 초과로 서로이웃을 더 맺을 수 없습니다. 이웃으로 신청해주세요."
        )
        self.assertTrue(result["ok"])
        self.assertTrue(result["skipped"])
        self.assertNotIn("dailyLimitReached", result)

    def test_unknown_buddy_alert_is_not_hidden(self):
        self.assertIsNone(classify_engage_buddy_alert("알 수 없는 오류가 발생했습니다."))


if __name__ == "__main__":
    unittest.main()
