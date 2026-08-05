from __future__ import annotations

"""Read-only audit for the public Tistory archive.

The script never edits a post.  It produces a local report so category, tag,
source-link, image metadata and duplicate cleanup can be reviewed before any
browser-side save is attempted.
"""

import html
import json
import re
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor, as_completed
from difflib import SequenceMatcher
from html.parser import HTMLParser
from pathlib import Path
from urllib.request import Request, urlopen
from xml.etree import ElementTree as ET
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
BASE = "https://trendhouse.tistory.com"
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36"
CATALOG_MARKERS = ("data.go.kr/data/", "apis.data.go.kr/", "openapi.do", "nedrug.mfds.go.kr")
PRODUCTION_ARTIFACT_PATTERNS = (
    r"\[\s*이미지\s*:",
    r"네이버\s*글과는\s*전혀\s*다른\s*구조",
    r"티스토리와\s*구글\s*검색",
    r"같은\s*취재\s*자료",
    r"(?:작성|편집|이미지)\s*(?:메모|지시|프롬프트)",
)
HIGH_RISK_HEALTH_PATTERNS = (
    r"혀.{0,20}코르티솔",
    r"증상만.{0,30}(?:원인|진단).{0,20}(?:알|찾)",
    r"(?:바르면|먹으면|복용하면).{0,30}(?:치료|낫|없어|개선)",
    r"(?:혈당|갱년기|피로).{0,30}(?:효과|개선|도움)",
    r"(?:절대|무조건).{0,40}(?:사용|복용|치료)",
)
OFFICIAL_EVIDENCE_MARKERS = (
    "허가정보",
    "식품의약품안전처",
    "의약품안전나라",
    "공식 사용법",
    "공식 원문",
)


class ArticleParser(HTMLParser):
    """Extract the article body without being confused by nested div elements."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.capture_depth = 0
        self.text_parts: list[str] = []
        self.headings: list[str] = []
        self.images: list[dict[str, str]] = []
        self.links: list[str] = []
        self._heading_depth = 0
        self._heading_parts: list[str] = []
        self._ignored_depth = 0

    @staticmethod
    def _attrs(attrs: list[tuple[str, str | None]]) -> dict[str, str]:
        return {str(key): str(value or "") for key, value in attrs}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = self._attrs(attrs)
        if self.capture_depth:
            self.capture_depth += 1
        elif (
            values.get("id") == "article-view"
            or "contents_style" in values.get("class", "").split()
            or "tt_article_useless_p_margin" in values.get("class", "").split()
        ):
            self.capture_depth = 1
        if not self.capture_depth:
            return
        if self._ignored_depth:
            self._ignored_depth += 1
            return
        if tag in {"script", "style", "noscript"}:
            self._ignored_depth = 1
            return
        if tag in {"p", "div", "li", "br", "h1", "h2", "h3", "h4", "blockquote"}:
            self.text_parts.append("\n")
        if tag in {"h1", "h2", "h3", "h4"}:
            self._heading_depth = self.capture_depth
            self._heading_parts = []
        if tag == "img":
            self.images.append({
                "src": values.get("src") or values.get("data-src") or "",
                "alt": values.get("alt") or "",
                "caption": values.get("data-alt") or "",
            })
        if tag == "a" and values.get("href"):
            self.links.append(values["href"])

    def handle_endtag(self, tag: str) -> None:
        if not self.capture_depth:
            return
        if self._ignored_depth:
            self._ignored_depth -= 1
            self.capture_depth -= 1
            return
        if self._heading_depth and self.capture_depth == self._heading_depth and tag in {"h1", "h2", "h3", "h4"}:
            heading = re.sub(r"\s+", " ", "".join(self._heading_parts)).strip()
            if heading:
                self.headings.append(heading)
            self._heading_depth = 0
            self._heading_parts = []
        self.capture_depth -= 1

    def handle_data(self, data: str) -> None:
        if not self.capture_depth or self._ignored_depth:
            return
        self.text_parts.append(data)
        if self._heading_depth:
            self._heading_parts.append(data)

    @property
    def body(self) -> str:
        return re.sub(r"\s+", " ", " ".join(self.text_parts)).strip()


def fetch(url: str) -> str:
    # Tistory may return 406 to urllib's request fingerprint even when a
    # normal browser/curl request is allowed.  Use the system curl client for
    # this read-only audit and fail closed on network errors.
    curl = shutil.which("curl.exe") or shutil.which("curl")
    if curl:
        completed = subprocess.run(
            [curl, "-fsSL", "--max-time", "20", "-A", USER_AGENT, url],
            capture_output=True,
            check=False,
        )
        if completed.returncode != 0:
            raise RuntimeError(completed.stderr.decode("utf-8", errors="replace").strip() or "curl failed")
        return completed.stdout.decode("utf-8", errors="replace")
    request = Request(url, headers={"User-Agent": USER_AGENT})
    with urlopen(request, timeout=20) as response:
        return response.read().decode("utf-8", errors="replace")


def norm(value: str) -> str:
    return re.sub(r"[^0-9a-z가-힣]+", "", html.unescape(value or "").casefold())


def canonical_post_url(value: str) -> str:
    """Collapse Tistory desktop/mobile aliases to one public post URL."""
    value = html.unescape(str(value or "")).strip()
    value = re.sub(r"/m(?=/|$)", "", value, flags=re.I)
    value = value.split("?", 1)[0].rstrip("/")
    return value


def is_post_url(value: str) -> bool:
    """Keep article URLs and exclude Tistory navigation pages."""
    path = urlsplit(canonical_post_url(value)).path.strip("/")
    if not path or path.casefold() in {"category", "tag", "guestbook", "notice"}:
        return False
    if path.casefold().startswith(("category/", "tag/", "guestbook/", "notice/")):
        return False
    return bool(re.fullmatch(r"\d+", path) or path.casefold().startswith("entry/"))


def text_only(value: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", value or ""))).strip()


def parse_article(raw: str) -> ArticleParser:
    parser = ArticleParser()
    parser.feed(raw)
    return parser


def sitemap_links() -> list[tuple[str, str]]:
    """Use the current sitemap as the authoritative public-post inventory."""
    try:
        raw = fetch(f"{BASE}/sitemap.xml")
    except Exception:
        return []
    urls = re.findall(r"<loc>\s*(https?://[^<\s]+)\s*</loc>", raw, re.I)
    result: list[tuple[str, str]] = []
    seen: set[str] = set()
    for value in urls:
        url = canonical_post_url(value)
        if url in seen or not url.startswith(BASE) or not is_post_url(url):
            continue
        seen.add(url)
        result.append((url, ""))
    return result


def rss_links() -> list[tuple[str, str]]:
    """Return current public posts, using RSS only to enrich sitemap titles."""
    urls: list[tuple[str, str]] = []
    try:
        root = ET.fromstring(fetch(f"{BASE}/rss"))
        for item in root.findall(".//item"):
            link = canonical_post_url(item.findtext("link") or "")
            title = (item.findtext("title") or "").strip()
            if link:
                urls.append((link, title))
    except (ET.ParseError, RuntimeError):
        pass
    rss_titles = {url: title for url, title in urls}
    sitemap = sitemap_links()
    if sitemap:
        return [(url, rss_titles.get(url, "")) for url, _ in sitemap]

    # Fall back to RSS only when Tistory's sitemap is temporarily unavailable.
    result: list[tuple[str, str]] = []
    seen: set[str] = set()
    for url, title in urls:
        url = canonical_post_url(url)
        if url in seen or not url.startswith(BASE) or not is_post_url(url):
            continue
        seen.add(url)
        result.append((url, title))
    return result


def classify_post(title: str, body: str, issues: list[str]) -> tuple[str, list[str]]:
    """Classify conservatively; only high-confidence failures become deletion candidates."""
    combined = f"{title}\n{body}"
    reasons: list[str] = []
    compact_title = re.sub(r"\s+", "", title)
    short_title = len(compact_title) < 8
    artifact_hits = [
        pattern for pattern in PRODUCTION_ARTIFACT_PATTERNS
        if re.search(pattern, combined, re.I)
    ]
    if artifact_hits:
        reasons.append("제작 메모·플랫폼 지시문이 공개 본문에 노출됨")
    health_risk_hits = [
        pattern for pattern in HIGH_RISK_HEALTH_PATTERNS
        if re.search(pattern, combined, re.I)
    ]
    has_official_evidence = any(marker in combined for marker in OFFICIAL_EVIDENCE_MARKERS)
    bundled_food_claims = all(term in combined for term in ("갱년기", "혈당", "피로"))
    if (len(health_risk_hits) >= 2 or bundled_food_claims) and not has_official_evidence:
        reasons.append("공식 근거 없이 진단·효능을 단정하는 건강 표현이 반복됨")
    if reasons and (artifact_hits or len(health_risk_hits) >= 2 or bundled_food_claims):
        return "delete", reasons

    improvement_reasons: list[str] = []
    if short_title:
        improvement_reasons.append("검색 의도와 범위를 설명하도록 제목 보강 필요")
    if "thin_body" in issues:
        improvement_reasons.append("본문이 짧아 독립적인 검색 문서로 보강 필요")
    if not re.search(r"함께\s*보면\s*좋은\s*글", body):
        improvement_reasons.append("관련 내부 링크 없음")
    if any(term in combined for term in ("효능", "효과", "치료", "복용", "의약품")) and not has_official_evidence:
        improvement_reasons.append("건강·의약 표현의 공식 근거 재검토 필요")
    if improvement_reasons:
        return "improve", improvement_reasons
    return "keep", ["현재 공개 상태 유지"]


def audit_post(item: tuple[str, str]) -> dict:
    url, rss_title = item
    try:
        raw = fetch(url)
    except Exception as exc:
        return {"url": url, "title": rss_title, "error": str(exc), "issues": ["fetch_failed"]}
    title_match = re.search(r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)', raw, re.I)
    title = html.unescape(title_match.group(1).strip()) if title_match else rss_title
    article = parse_article(raw)
    images = article.images
    external_links = [href for href in article.links if href.startswith(("http://", "https://")) and BASE not in href]
    catalog_links = [href for href in external_links if any(marker in href.lower() for marker in CATALOG_MARKERS)]
    body = article.body
    category_match = re.search(r"(?:category|분류)[^>]{0,100}>([^<]{1,30})<", raw, re.I)
    category = html.unescape(category_match.group(1).strip()) if category_match else ""
    issues: list[str] = []
    if not category or category in {"카테고리 없음", "분류 없음"}:
        issues.append("missing_category")
    if images and any(not str(image.get("alt") or "").strip() for image in images):
        issues.append("missing_image_alt")
    if images and any(not str(image.get("caption") or "").strip() for image in images):
        issues.append("missing_image_caption")
    if catalog_links:
        issues.append("catalog_link_in_public_body")
    if len(external_links) > 3:
        issues.append("too_many_external_links")
    if len(body) < 1800:
        issues.append("thin_body")
    if "최종 검토" not in raw or "작성자" not in raw:
        issues.append("missing_editorial_metadata")
    action, action_reasons = classify_post(title, body, issues)
    return {
        "url": url,
        "title": title,
        "category": category,
        "bodyChars": len(body),
        "opening": body[:700],
        "headings": article.headings,
        "imageCount": len(images),
        "imagesMissingAlt": sum(1 for image in images if not str(image.get("alt") or "").strip()),
        "externalLinkCount": len(external_links),
        "catalogLinkCount": len(catalog_links),
        "issues": issues,
        "recommendedAction": action,
        "actionReasons": action_reasons,
    }


def duplicate_pairs(posts: list[dict]) -> list[dict]:
    pairs: list[dict] = []
    canonical_posts: list[dict] = []
    seen_urls: set[str] = set()
    for post in posts:
        url = canonical_post_url(str(post.get("url") or ""))
        if not url or url in seen_urls:
            continue
        seen_urls.add(url)
        canonical_posts.append({**post, "url": url})
    for left_index, left in enumerate(canonical_posts):
        if left.get("error"):
            continue
        left_title = norm(str(left.get("title") or ""))
        for right in canonical_posts[left_index + 1:]:
            if right.get("error"):
                continue
            right_title = norm(str(right.get("title") or ""))
            ratio = SequenceMatcher(None, left_title, right_title).ratio()
            opening_ratio = SequenceMatcher(
                None,
                norm(str(left.get("opening") or "")),
                norm(str(right.get("opening") or "")),
            ).ratio()
            if ratio >= 0.72 or opening_ratio >= 0.86:
                pairs.append({
                    "titleSimilarity": round(ratio, 3),
                    "openingSimilarity": round(opening_ratio, 3),
                    "similarity": round(max(ratio, opening_ratio), 3),
                    "left": left.get("url"),
                    "right": right.get("url"),
                    "titles": [left.get("title"), right.get("title")],
                })
    return sorted(pairs, key=lambda item: -item["similarity"])


def main() -> None:
    previous_report = {}
    report_path = DATA / "public_content_audit.json"
    if report_path.exists():
        try:
            previous_report = json.loads(report_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            previous_report = {}
    candidates = rss_links()
    posts: list[dict] = []
    with ThreadPoolExecutor(max_workers=6) as executor:
        futures = [executor.submit(audit_post, item) for item in candidates]
        for future in as_completed(futures):
            posts.append(future.result())
    posts.sort(key=lambda item: str(item.get("url") or ""))
    pairs = duplicate_pairs(posts)
    issue_counts: dict[str, int] = {}
    for post in posts:
        for issue in post.get("issues") or []:
            issue_counts[issue] = issue_counts.get(issue, 0) + 1
    current_urls = {canonical_post_url(str(post.get("url") or "")) for post in posts}
    previous_urls = {
        canonical_post_url(str(post.get("url") or ""))
        for post in (previous_report.get("posts") or [])
        if isinstance(post, dict)
    }
    removed_urls = sorted(url for url in previous_urls - current_urls if url)
    action_counts: dict[str, int] = {}
    for post in posts:
        action = str(post.get("recommendedAction") or "keep")
        action_counts[action] = action_counts.get(action, 0) + 1
    report = {
        "site": BASE,
        "inventorySource": "sitemap",
        "postCount": len(posts),
        "removedFromSitemap": removed_urls,
        "issueCounts": issue_counts,
        "actionCounts": action_counts,
        "duplicatePairs": pairs,
        "posts": posts,
    }
    DATA.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = ["# 공개 글 정리 감사 보고서", "", f"- 대상: {BASE}", f"- 검사 글 수: {len(posts)}", "", "## 요약", ""]
    for key in ("delete", "improve", "keep"):
        lines.append(f"- `{key}`: {action_counts.get(key, 0)}건")
    if issue_counts:
        for key, count in sorted(issue_counts.items(), key=lambda item: (-item[1], item[0])):
            lines.append(f"- `{key}`: {count}건")
    else:
        lines.append("- 감지된 정리 항목이 없습니다.")
    lines += ["", "## 중복·통합 검토 후보", ""]
    if pairs:
        for pair in pairs[:50]:
            lines.append(f"- 제목 {pair['titleSimilarity']:.0%} / 도입부 {pair['openingSimilarity']:.0%} · {pair['titles'][0]} ↔ {pair['titles'][1]}")
            lines.append(f"  - {pair['left']}")
            lines.append(f"  - {pair['right']}")
    else:
        lines.append("- 제목 기준 유사 후보가 없습니다.")
    lines += ["", "## 삭제 권고", ""]
    deletion_candidates = [post for post in posts if post.get("recommendedAction") == "delete"]
    if deletion_candidates:
        for post in deletion_candidates:
            lines.append(f"- {post.get('title')}")
            lines.append(f"  - {post.get('url')}")
            for reason in post.get("actionReasons") or []:
                lines.append(f"  - 사유: {reason}")
    else:
        lines.append("- 확정적인 삭제 권고가 없습니다.")
    lines += ["", "## 보강 권고", ""]
    improvement_candidates = [post for post in posts if post.get("recommendedAction") == "improve"]
    if improvement_candidates:
        for post in improvement_candidates:
            lines.append(f"- {post.get('title')} · {post.get('url')}")
            lines.append(f"  - {', '.join(post.get('actionReasons') or [])}")
    else:
        lines.append("- 보강 권고가 없습니다.")
    lines += ["", "## 원칙", "", "- 이 보고서는 읽기 전용 점검이며 공개 글을 자동 수정하지 않습니다.", "- 의약품·건강 글의 성분·용량·허가 범위는 공식 자료 대조 후에만 수정합니다.", "- 한 번에 대량 삭제하지 않고, 유사 글은 대표 글을 정한 뒤 통합 또는 개별 재작성합니다.", ""]
    (ROOT / "PUBLIC_CONTENT_MIGRATION.md").write_text("\n".join(lines), encoding="utf-8")
    print(json.dumps({
        "postCount": len(posts),
        "actionCounts": action_counts,
        "issueCounts": issue_counts,
        "duplicatePairs": len(pairs),
        "removedFromSitemap": len(removed_urls),
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
