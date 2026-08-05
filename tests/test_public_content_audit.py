from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path


MODULE_PATH = Path(__file__).resolve().parents[1] / "scripts" / "audit_public_content.py"
SPEC = importlib.util.spec_from_file_location("audit_public_content", MODULE_PATH)
audit = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
SPEC.loader.exec_module(audit)


class PublicContentAuditTests(unittest.TestCase):
    def test_article_parser_keeps_nested_body_content(self) -> None:
        raw = """
        <html><body>
          <div id="article-view">
            <div class="tt_article_useless_p_margin contents_style">
              <h2>사용 기준</h2>
              <p>첫 문단입니다.</p>
              <div><p>중첩된 둘째 문단입니다.</p></div>
              <img src="a.png" alt="제품 이미지">
              <a href="https://trendhouse.tistory.com/37">관련 글</a>
            </div>
          </div>
        </body></html>
        """
        parsed = audit.parse_article(raw)
        self.assertIn("첫 문단입니다.", parsed.body)
        self.assertIn("중첩된 둘째 문단입니다.", parsed.body)
        self.assertIn("사용 기준", parsed.headings)
        self.assertEqual(parsed.images[0]["alt"], "제품 이미지")

    def test_classification_deletes_broken_production_copy(self) -> None:
        action, reasons = audit.classify_post(
            "검사 결과가",
            "같은 취재 자료를 사용해 네이버 글과는 전혀 다른 구조로 작성한다. [이미지: 예시]",
            [],
        )
        self.assertEqual(action, "delete")
        self.assertTrue(reasons)

    def test_classification_keeps_official_medicine_article(self) -> None:
        action, _ = audit.classify_post(
            "마그밀정, 공식 허가정보로 확인한 효능·복용법·주의사항",
            "식품의약품안전처 의약품안전나라의 허가정보와 공식 사용법을 기준으로 정리했다. 함께 보면 좋은 글",
            [],
        )
        self.assertEqual(action, "keep")


if __name__ == "__main__":
    unittest.main()
