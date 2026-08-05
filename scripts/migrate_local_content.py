from __future__ import annotations

"""Normalize existing local drafts without pretending to fact-check them.

This is intentionally a local migration.  It updates the draft store and
creates a timestamped backup, but it never opens a platform editor or saves a
public post.  Medical claims remain marked for official re-check when the
existing evidence profile is incomplete.
"""

import json
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
POSTS = DATA / "posts.json"
BACKUP_PREFIX = "posts.before-local-content-migration-"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from public_content_policy import (  # noqa: E402
    clean_public_tags,
    editorial_metadata,
    image_public_metadata,
    infer_public_category,
    public_reference_allowed,
    strip_inline_source_links,
)


def now_local() -> datetime:
    return datetime.now().astimezone()


def broken_text(value: Any) -> bool:
    text = str(value or "").strip()
    return not text or "�" in text or bool(re.fullmatch(r"[?\s]+", text))


def public_references(post: dict[str, Any], category: str) -> list[dict[str, str]]:
    """Build a short reader-facing footer from the internal source ledger."""
    result: list[dict[str, str]] = []
    seen: set[str] = set()
    for source in list(post.get("sources") or []) + list(post.get("sourceRecords") or []):
        if not isinstance(source, dict):
            continue
        url = str(source.get("canonicalUrl") or source.get("url") or "").strip()
        if public_reference_allowed(source):
            candidate = url
            title = str(source.get("title") or source.get("publisher") or "공식 자료").strip()
        elif source.get("official") and source.get("publisherUrl"):
            # Drug catalogue/API endpoints are internal verification inputs.
            # Keep only the official institution homepage in the public footer.
            candidate = str(source.get("publisherUrl") or "").strip()
            title = "식품의약품안전처 공식 안내" if category == "의약품" else "공식 기관 안내"
        else:
            continue
        if not candidate.startswith(("https://", "http://")) or candidate in seen:
            continue
        seen.add(candidate)
        result.append({"title": title[:120], "url": candidate})
        if len(result) >= 3:
            break
    return result


def normalize_images(items: Any, *, keyword: str) -> list[dict[str, Any]]:
    if not isinstance(items, list):
        return []
    result: list[dict[str, Any]] = []
    for index, raw in enumerate(items):
        if not isinstance(raw, dict):
            continue
        image = dict(raw)
        if broken_text(image.get("alt")):
            image["alt"] = ""
        if broken_text(image.get("caption")):
            image["caption"] = ""
        image = image_public_metadata(
            image,
            keyword=keyword,
            section=image.get("section") or image.get("scene") or f"{keyword} 관련 장면",
        )
        image.setdefault("order", index)
        result.append(image)
    return result


def normalize_document(document: dict[str, Any], *, post: dict[str, Any], category: str, tags: list[str], metadata: dict[str, Any]) -> None:
    keyword = str(post.get("keyword") or document.get("keyword") or "").strip()
    title = str(post.get("title") or document.get("title") or "").strip()
    sources = list(post.get("sources") or [])
    document["category"] = category
    document["tags"] = tags
    document["editorialMetadata"] = metadata
    document["references"] = public_references(post, category)
    document["sourcePolicy"] = {
        "inlineSourceLinks": False,
        "catalogApiLinksPublic": False,
        "footerReferenceLimit": 3,
    }
    if isinstance(document.get("images"), list):
        document["images"] = normalize_images(document["images"], keyword=keyword)
    for key in ("blocks", "contentBlocks"):
        blocks = document.get(key)
        if not isinstance(blocks, list):
            continue
        for block in blocks:
            if not isinstance(block, dict):
                continue
            for field in ("text", "content", "body"):
                if isinstance(block.get(field), str):
                    block[field] = strip_inline_source_links(block[field], sources)
    if isinstance(document.get("legacyMarkdown"), str):
        document["legacyMarkdown"] = strip_inline_source_links(document["legacyMarkdown"], sources)


def normalize_variant(variant: dict[str, Any], *, post: dict[str, Any], category: str, tags: list[str], metadata: dict[str, Any]) -> None:
    variant["category"] = category
    variant["tags"] = tags
    variant["editorialMetadata"] = metadata
    if isinstance(variant.get("content"), str):
        variant["content"] = strip_inline_source_links(variant["content"], post.get("sources") or [])
    if isinstance(variant.get("document"), dict):
        normalize_document(variant["document"], post=post, category=category, tags=tags, metadata=metadata)


def migrate_post(post: dict[str, Any], reviewed_at: str) -> dict[str, Any]:
    keyword = str(post.get("keyword") or "").strip()
    title = str(post.get("title") or "").strip()
    content = str(post.get("content") or "")
    category = infer_public_category(keyword, title, content)
    tags = clean_public_tags(post.get("tags") or [], keyword=keyword, title=title, limit=6)
    metadata = editorial_metadata(post.get("transparency"), category=category, review_date=reviewed_at)
    metadata["reviewStatus"] = "자동 정리 완료 · 발행 전 사람 확인 필요"
    if category in {"의약품", "건강"}:
        metadata["healthDisclaimer"] = "건강·의약품 정보는 개인 진료를 대신하지 않으며, 복용·치료 결정 전 공식 안내와 의료진 상담을 확인하세요."
        post["sourceReviewRequired"] = True
        post["sourceReviewWarning"] = "성분명·용량·허가 범위는 최신 공식 자료와 대조한 뒤 발행하세요."
    post["category"] = category
    post["tags"] = tags
    post["content"] = strip_inline_source_links(content, post.get("sources") or [])
    post["transparency"] = {
        **(post.get("transparency") if isinstance(post.get("transparency"), dict) else {}),
        "author": {
            "displayName": "잡학사전 편집팀",
            "bio": "공식 자료를 확인하고 실제 생활에 적용할 수 있도록 정리하는 콘텐츠 편집팀입니다.",
            "aboutUrl": "",
        },
        "lastReviewedAt": reviewed_at,
        "reviewStatus": metadata["reviewStatus"],
    }
    post["document"] = post.get("document") if isinstance(post.get("document"), dict) else {}
    normalize_document(post["document"], post=post, category=category, tags=tags, metadata=metadata)
    for key in ("documentV2", "documentV3"):
        if isinstance(post.get(key), dict):
            normalize_document(post[key], post=post, category=category, tags=tags, metadata=metadata)
    if isinstance(post.get("generatedImages"), list):
        post["generatedImages"] = normalize_images(post["generatedImages"], keyword=keyword)
    if isinstance(post.get("imageAssetsV2"), list):
        post["imageAssetsV2"] = normalize_images(post["imageAssetsV2"], keyword=keyword)
    variants = post.get("platformVariants")
    if isinstance(variants, dict):
        for variant in variants.values():
            if isinstance(variant, dict):
                normalize_variant(variant, post=post, category=category, tags=tags, metadata=metadata)
    post["localCleanup"] = {
        "completedAt": now_local().isoformat(timespec="seconds"),
        "publicPostsNotEdited": True,
        "requiresHumanReviewBeforePublish": True,
    }
    return post


def main() -> None:
    posts = json.loads(POSTS.read_text(encoding="utf-8"))
    if not isinstance(posts, list):
        raise SystemExit("data/posts.json must contain a list")
    stamp = now_local().strftime("%Y%m%d-%H%M%S")
    backup = DATA / f"{BACKUP_PREFIX}{stamp}.json"
    shutil.copy2(POSTS, backup)
    reviewed_at = now_local().date().isoformat()
    migrated = [migrate_post(dict(post), reviewed_at) for post in posts if isinstance(post, dict)]
    POSTS.write_text(json.dumps(migrated, ensure_ascii=False, indent=2), encoding="utf-8")
    report = {
        "completedAt": now_local().isoformat(timespec="seconds"),
        "backup": str(backup),
        "postCount": len(migrated),
        "categories": {category: sum(1 for post in migrated if post.get("category") == category) for category in ("의약품", "건강", "운동", "생활정보")},
        "medicalReviewRequired": sum(1 for post in migrated if post.get("sourceReviewRequired")),
        "publicPostsEdited": False,
    }
    (DATA / "local_content_cleanup_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()
