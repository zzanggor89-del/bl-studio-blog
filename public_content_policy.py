from __future__ import annotations

"""Reader-facing publication policy shared by every platform renderer.

The research/evidence ledger may contain API catalogue URLs and production
metadata.  This module keeps those details out of the public article while
preserving them for internal audits.  It is intentionally dependency-free so
the same rules work in the packaged desktop build and in tests.
"""

import html
import re
import unicodedata
from datetime import date
from typing import Any, Iterable
from urllib.parse import urlsplit


PUBLIC_CATEGORIES = ("의약품", "건강", "운동", "생활정보")

_CATEGORY_TERMS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("의약품", ("의약품", "약품", "약 복용", "연고", "크림", "정제", "캡슐", "겔", "주사", "허가", "성분", "용량", "복약")),
    ("운동", ("운동", "자전거", "걷기", "러닝", "달리기", "근력", "요가", "홈트", "스트레칭", "수영")),
    ("건강", ("건강", "질환", "질병", "증상", "검진", "혈압", "혈당", "당뇨", "콜레스테롤", "다이어트", "수면", "영양", "치매", "관절", "피부")),
)

_GENERIC_TAGS = {
    "정보형", "정보", "블로그가이드", "블로그 가이드", "태그", "태그입력",
    "핵심정리", "핵심 요약", "실천가이드", "실전가이드", "관련정보", "내용정리",
    "ai", "ai정보", "인공지능정보", "초안", "글쓰기",
}

_CATALOG_URL_MARKERS = (
    "data.go.kr/data/",
    "apis.data.go.kr/",
    "nedrug.mfds.go.kr/",
    "mfds.go.kr/openapi",
    "openapi.do",
    "drbeasydruginfoservice",
    "drugprdtprmsninfoservice",
)


def _clean(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _key(value: Any) -> str:
    return re.sub(r"[^0-9a-z가-힣]+", "", unicodedata.normalize("NFKC", _clean(value)).casefold())


def is_internal_catalog_url(url: Any) -> bool:
    lowered = html.unescape(str(url or "")).strip().lower()
    return bool(lowered) and any(marker in lowered for marker in _CATALOG_URL_MARKERS)


def public_reference_allowed(source: dict[str, Any]) -> bool:
    """Return whether a source is suitable for the reader-facing footer."""
    if not isinstance(source, dict):
        return False
    url = _clean(source.get("canonicalUrl") or source.get("url"))
    source_type = _clean(source.get("sourceType") or source.get("type")).lower()
    if not url.startswith(("https://", "http://")) or is_internal_catalog_url(url):
        return False
    if source_type == "blog" or source.get("publicCitationAllowed") is False:
        return False
    return bool(source.get("official") or source.get("authorityTier") in {"A", "a", "official", "primary"} or source_type == "official")


def infer_public_category(keyword: Any = "", title: Any = "", content: Any = "") -> str:
    """Choose one of the four reader-facing categories deterministically."""
    text = _clean(f"{keyword} {title} {content}").lower()
    for category, terms in _CATEGORY_TERMS:
        if any(term.lower() in text for term in terms):
            return category
    return "생활정보"


def _title_candidates(title: str) -> list[str]:
    stop = {
        "방법", "기준", "정리", "확인", "알아보기", "알아야", "어떻게", "무엇", "언제",
        "왜", "있는", "없는", "경우", "주의사항", "사용법", "가이드", "핵심", "실전",
        "효과", "효능", "차이", "다르다", "느낄", "나타나는지", "아는", "것", "있나요", "언제부터",
        "있을까", "정도", "시작", "첫", "사람", "제품", "약국", "가격", "비교", "포인트",
        "사용", "공식", "관련", "정확한", "가장", "알려", "알려드립니다", "플러스", "일반", "다를까",
    }
    result: list[str] = []
    for raw_token in re.findall(r"[가-힣A-Za-z0-9]{2,14}", _clean(title)):
        if re.fullmatch(r"\d+(?:g|mg|ml|kg|%|정)", raw_token, flags=re.IGNORECASE):
            continue
        token = re.sub(r"(으로|에서|에게|부터|까지|만|이|가|은|는|을|를|의|에|와|과)$", "", raw_token)
        if len(token) < 2:
            continue
        if token in stop or token.isdigit():
            continue
        if _key(token) not in {_key(item) for item in result}:
            result.append(token)
    return result


def clean_public_tags(tags: Iterable[Any], *, keyword: Any = "", title: Any = "", limit: int = 6) -> list[str]:
    """Remove boilerplate/meta tags without erasing topic-specific tags."""
    result: list[str] = []
    seen: set[str] = set()
    primary = _key(keyword)
    generic_token_keys = {
        _key(item)
        for item in (
            "효과", "효능", "방법", "기준", "정리", "확인", "언제부터", "느낄", "나타나는지",
            "아는", "것", "있나요", "있을까", "차이", "다르다", "흔한", "증상과", "예방법",
            "크림과", "일반", "플러스", "가격", "약국마다", "다르다", "다를까",
        )
    }
    for raw in list(tags or []) + _title_candidates(_clean(title)):
        tag = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", str(raw or "")).strip().lstrip("#"))
        if not tag:
            continue
        # Repair legacy tags that were copied from a question-style title
        # (e.g. ``성분이``, ``순응도의``, ``것이``).  Keep the meaningful noun
        # where possible, but never publish particles or question fragments as
        # standalone search tags.
        tag = re.sub(r"(으로|에서|에게|부터|까지|만|이|가|은|는|을|를|의|에|와|과)$", "", tag)
        if re.fullmatch(r"\d+(?:g|mg|ml|kg|%|정)", tag, flags=re.IGNORECASE):
            continue
        identity = _key(tag)
        if not identity or identity in seen or len(identity) < 2:
            continue
        if identity in generic_token_keys or _key(tag.rstrip("?")) in generic_token_keys:
            continue
        compact = tag.replace(" ", "")
        lower = tag.casefold()
        if lower in {_key(item) for item in _GENERIC_TAGS} or compact.casefold() in {item.replace(" ", "").casefold() for item in _GENERIC_TAGS}:
            continue
        # These are generated metadata variants rather than useful search
        # concepts: ``건강정보`` and ``당뇨병정보`` add no new meaning.
        if compact.endswith("정보") and (len(compact) <= 6 or compact[:-2].casefold() == primary):
            continue
        if compact.endswith("가이드") and len(compact) <= 8:
            continue
        seen.add(identity)
        result.append(tag[:40])
        if len(result) >= max(1, int(limit)):
            break
    # Drop redundant fragments when a more specific tag already contains them
    # (``독시사이클린`` beside ``독시사이클린 정`` or ``순응`` beside
    # ``순응도``).  This keeps the public tag row short without removing
    # genuinely different concepts such as ``부작용``.
    compact_identities = [_key(item) for item in result]
    result = [
        item for index, item in enumerate(result)
        if not any(
            index != other_index
            and len(compact_identities[index]) >= 2
            and compact_identities[index] in compact_identities[other_index]
            and len(compact_identities[other_index]) > len(compact_identities[index])
            for other_index in range(len(result))
        )
    ]
    # Preserve the primary keyword when it is the only reliable topic token.
    if not result and _clean(keyword):
        result.append(_clean(keyword)[:40].lstrip("#"))
    return result[: max(1, int(limit))]


def strip_inline_source_links(markdown: Any, sources: Iterable[dict[str, Any]] | None = None) -> str:
    """Remove research citations from the body; footer references stay separate.

    Own-site links can be injected later by the internal-link policy.  External
    source links, API URLs, and model-generated source labels are not allowed
    to appear repeatedly throughout the reader-facing body.
    """
    value = str(markdown or "")
    blocked = {
        _clean(item.get("canonicalUrl") or item.get("url")).rstrip("/")
        for item in (sources or [])
        if isinstance(item, dict) and (not public_reference_allowed(item) or is_internal_catalog_url(item.get("canonicalUrl") or item.get("url")))
    }

    def should_remove(url: str) -> bool:
        normalized = html.unescape(str(url or "")).strip().rstrip("/")
        lowered = normalized.lower()
        return normalized in blocked or is_internal_catalog_url(normalized) or any(host in lowered for host in ("data.go.kr", "apis.data.go.kr", "nedrug.mfds.go.kr"))

    def markdown_link(match: re.Match[str]) -> str:
        label, url = match.group(1), match.group(2)
        if should_remove(url):
            return label
        # Source links are presented once in the footer, not after every fact.
        if url.startswith(("http://", "https://")) and not any(host in url.lower() for host in ("blog.naver.com/fredby", "trendhouse.tistory.com")):
            return label
        return match.group(0)

    value = re.sub(r"\[([^\]]+)\]\((https?://[^)]+)\)", markdown_link, value)
    value = re.sub(r"https?://[^\s<>'\"\])]+", lambda match: "" if should_remove(match.group(0).rstrip(".,;:!?")) else match.group(0), value, flags=re.IGNORECASE)
    value = re.sub(r"식약처\s*(?:e약은요|의약품\s*허가정보)(?:\s*[·:：|\-–—]\s*[가-힣A-Za-z0-9+%().\-]{1,40})?", "", value, flags=re.IGNORECASE)
    value = re.sub(r"\[\s*\]\(\s*\)", "", value)
    value = re.sub(r"[ \t]{2,}", " ", value)
    return value.strip()


def editorial_metadata(transparency: dict[str, Any] | None = None, *, category: Any = "", review_date: Any = "") -> dict[str, Any]:
    source = transparency if isinstance(transparency, dict) else {}
    author = source.get("author") if isinstance(source.get("author"), dict) else {}
    reviewer = source.get("reviewer") if isinstance(source.get("reviewer"), dict) else {}
    reviewed = _clean(review_date) or _clean(source.get("lastReviewedAt")) or date.today().isoformat()
    return {
        "category": _clean(category) or "생활정보",
        "author": _clean(author.get("displayName")) or "잡학사전 편집팀",
        "reviewer": _clean(reviewer.get("name")),
        "reviewedAt": reviewed[:32],
        "disclaimer": _clean(source.get("healthDisclaimer") or "건강·의약품 정보는 개인 진료를 대신하지 않으며, 복용·치료 결정 전 공식 안내와 의료진 상담을 확인하세요.") if _clean(category) in {"건강", "의약품"} else "",
    }


def image_public_metadata(image: dict[str, Any], *, keyword: Any = "", section: Any = "") -> dict[str, Any]:
    """Guarantee meaningful alt/caption values at the final editor boundary."""
    result = dict(image or {})
    heading = _clean(section) or _clean(result.get("section")) or _clean(keyword) or "본문 이미지"
    alt = _clean(result.get("alt"))
    caption = _clean(result.get("caption"))
    # A few legacy image rows were saved after a console encoding failure and
    # contain only question marks. Treat that as missing metadata at the final
    # publication boundary instead of uploading meaningless alt text.
    if not re.search(r"[0-9A-Za-z가-힣]", alt):
        alt = f"{_clean(keyword)} {heading}".strip()
    if not re.search(r"[0-9A-Za-z가-힣]", caption):
        caption = heading
    result["alt"] = alt[:180]
    result["caption"] = caption[:120]
    return result
