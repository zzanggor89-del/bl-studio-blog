from __future__ import annotations

import copy
import json
import shutil
from datetime import datetime
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]

PUBLIC_TEXT_FIELDS = (
    "content", "body", "markdown", "html", "text", "naverContent", "tistoryContent",
)
PUBLIC_STRUCTURED_FIELDS = (
    "contentBlocks", "imagePrompts", "document", "documentV2", "documentV3",
)
PRIVATE_SOURCE_FRAGMENTS = (
    "data.go.kr/data/15075057",
    "data.go.kr/data/15095677",
    "apis.data.go.kr/1471000/drbeasydruginfoservice",
    "apis.data.go.kr/1471000/drugprdtprmsninfoservice",
    "식약처 e약은요",
    "식약처 의약품 허가정보",
)


def _load(path: Path, fallback):
    if not path.exists():
        return copy.deepcopy(fallback)
    return json.loads(path.read_text(encoding="utf-8"))


def _backup(path: Path, stamp: str) -> Path | None:
    if not path.exists():
        return None
    target = path.with_name(f"{path.stem}.before-public-cleanup-{stamp}{path.suffix}")
    shutil.copy2(path, target)
    return target


def _reader_facing_values(post: dict) -> list[str]:
    """Collect only fields that can reach a preview or platform editor.

    ``sources`` and evidence ledgers intentionally remain private audit data,
    so counting the whole post would report expected internal URLs as leaks.
    """
    values: list[str] = []

    def collect(value) -> None:
        if isinstance(value, str):
            values.append(value)
        elif isinstance(value, list):
            for item in value:
                collect(item)
        elif isinstance(value, dict):
            for item in value.values():
                collect(item)

    for field in PUBLIC_TEXT_FIELDS + PUBLIC_STRUCTURED_FIELDS:
        collect(post.get(field))
    variants = post.get("platformVariants")
    if isinstance(variants, dict):
        for variant in variants.values():
            if not isinstance(variant, dict):
                continue
            for field in PUBLIC_TEXT_FIELDS + PUBLIC_STRUCTURED_FIELDS:
                collect(variant.get(field))
    return values


def _private_fragment_occurrences(values: list[str]) -> int:
    blob = "\n".join(values).lower()
    return sum(blob.count(fragment.lower()) for fragment in PRIVATE_SOURCE_FRAGMENTS)


def main() -> None:
    import sys

    sys.path.insert(0, str(ROOT))
    import app

    posts_path = ROOT / "data" / "posts.json"
    transfer_path = ROOT / "data" / "editor-transfer.json"
    stamp = datetime.now().astimezone().strftime("%Y%m%d-%H%M%S")
    backups = [item for item in (_backup(posts_path, stamp), _backup(transfer_path, stamp)) if item]

    posts = _load(posts_path, [])
    cleaned_posts = []
    for post in posts if isinstance(posts, list) else []:
        if not isinstance(post, dict):
            continue
        clean = app.sanitize_nonpublic_citations_in_draft(post)
        clean["contentBlocks"] = app.parse_content_blocks(str(clean.get("content") or ""))
        variants = clean.get("platformVariants")
        if isinstance(variants, dict):
            for variant in variants.values():
                if isinstance(variant, dict):
                    variant["contentBlocks"] = app.parse_content_blocks(str(variant.get("content") or ""))
        cleaned_posts.append(clean)
    app.write_json(posts_path, cleaned_posts)

    transfer = _load(transfer_path, {})
    transfer_rebuilt = False
    if isinstance(transfer, dict) and transfer.get("draftId"):
        draft_id = str(transfer.get("draftId") or "")
        post = next((row for row in cleaned_posts if str(row.get("id") or "") == draft_id), None)
        if post:
            platform = "tistory" if str(transfer.get("platform") or "").lower() == "tistory" else "naver"
            working = dict(post)
            if platform == "tistory":
                variant = (post.get("platformVariants") or {}).get("tistory")
                if isinstance(variant, dict):
                    working = {
                        **variant,
                        "id": draft_id,
                        "parentId": draft_id,
                        "generatedImages": post.get("generatedImages") or variant.get("generatedImages") or [],
                        "sources": variant.get("sources") or post.get("sources") or [],
                    }
            working, bundle = app._attach_v3_contract(working, platform, article_id=draft_id)
            rendered = app.render_platform_document(
                bundle.get("document") or {},
                platform=platform,
                assets=bundle.get("imageAssets") or [],
                placements=bundle.get("imagePlacements") or [],
                tags=working.get("tags") if isinstance(working.get("tags"), list) else [],
                desired_settings=transfer.get("desiredSettings") if isinstance(transfer.get("desiredSettings"), dict) else {},
            )
            package = app.build_server_editor_package(rendered.get("document") or {}, sources=working.get("sources") or [])
            transfer.update({
                "keyword": str(working.get("keyword") or ""),
                "title": package.get("title") or str(working.get("title") or ""),
                "html": package.get("html") or "",
                "text": package.get("text") or "",
                "blocks": package.get("blocks") or [],
                "images": package.get("images") or [],
                "imageAnchors": package.get("imageAnchors") or [],
                "sourceBlockIds": package.get("sourceBlockIds") or [],
                "sourceBlockTypeCounts": package.get("sourceBlockTypeCounts") or {},
                "document": package.get("document") or {},
                "renderManifest": rendered.get("manifest") or {},
                "tags": working.get("tags") if isinstance(working.get("tags"), list) else [],
                "metaDescription": str(working.get("metaDescription") or ""),
                "category": str(working.get("category") or ""),
                "migratedAt": app.now_iso(),
            })
            transfer_rebuilt = True
    if isinstance(transfer, dict):
        app.write_json(transfer_path, transfer)

    public_values = [value for post in cleaned_posts for value in _reader_facing_values(post)]
    transfer_values = []
    if isinstance(transfer, dict):
        for field in PUBLIC_TEXT_FIELDS + PUBLIC_STRUCTURED_FIELDS + ("blocks",):
            value = transfer.get(field)
            if isinstance(value, str):
                transfer_values.append(value)
            elif value is not None:
                transfer_values.append(json.dumps(value, ensure_ascii=False))
    print(json.dumps({
        "posts": len(cleaned_posts),
        "transferRebuilt": transfer_rebuilt,
        "backups": [str(path) for path in backups],
        "readerFacingLeakOccurrences": _private_fragment_occurrences(public_values),
        "editorTransferLeakOccurrences": _private_fragment_occurrences(transfer_values),
        "note": "catalogue URLs remain only inside private sources/evidence ledgers by design",
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
