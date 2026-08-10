from __future__ import annotations

import hashlib
import re
from collections import Counter
from difflib import SequenceMatcher
from datetime import datetime, timezone
from typing import Any

from pipeline_v2 import build_pipeline_bundle, stable_id
from image_manifest import build_image_manifest_revision, build_product_identity_set


EXCLUDED_IMAGE_SECTIONS = ("faq", "자주 묻는", "태그", "참고 자료", "함께 보면", "관련 글")
EXPERIENCE_PATTERNS = (
    r"(?:저|제가|나는|저는)\s*(?:직접|실제로|예전에|써\s*보|먹어\s*보|가\s*보|해\s*보)",
    r"(?:제|저의)\s*(?:경험|후기|사례)",
    r"(?:직접\s*경험해\s*보니|제가\s*느끼기에는)",
)


def _clean(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _key(value: Any) -> str:
    return re.sub(r"[^0-9a-z가-힣]+", "", _clean(value).lower())


def _identifier(prefix: str, *parts: Any) -> str:
    seed = "|".join(_key(part) for part in parts)
    return f"{prefix}_{hashlib.sha1(seed.encode('utf-8')).hexdigest()[:12]}"


def _iso_now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def normalize_source_records(sources: list[dict[str, Any]] | None, accessed_at: str = "") -> list[dict[str, Any]]:
    """Normalize legacy search rows into one stable source contract.

    This is intentionally additive. Existing collectors can keep returning their
    old fields while every downstream document receives a sourceId, canonical
    URL, authority tier and an explicit evidence/background-only decision.
    """
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, raw in enumerate(sources or []):
        if not isinstance(raw, dict):
            continue
        url = str(raw.get("canonicalUrl") or raw.get("url") or "").strip()
        key = re.sub(r"#.*$", "", url).rstrip("/").lower() or f"row:{index}"
        if key in seen:
            continue
        seen.add(key)
        official = bool(raw.get("official") or raw.get("type") in {"official", "official_guideline"})
        excerpt = _clean(raw.get("excerpt") or raw.get("summary") or "")
        freshness = str(raw.get("freshness") or "undated").strip().lower()
        dated = bool(raw.get("publishedAt") or raw.get("published") or raw.get("updatedAt"))
        usable = bool(url and excerpt and not raw.get("isFallback") and freshness not in {"stale", "undated"})
        provider = str(raw.get("collectionProvider") or "")
        internal_api_record = bool(
            str(raw.get("sourceBodyType") or "").lower() == "official_api_record"
            and (provider.startswith("MFDS ") or "data.go.kr/data/15075057" in url or "data.go.kr/data/15095677" in url)
        )
        public_citation_allowed = bool(raw.get("publicCitationAllowed", not internal_api_record))
        result.append({
            **raw,
            "sourceId": str(raw.get("sourceId") or raw.get("id") or _identifier("src", url, index)),
            "id": str(raw.get("id") or raw.get("sourceId") or _identifier("src", url, index)),
            "url": url,
            "canonicalUrl": key if url else "",
            "title": _clean(raw.get("title") or ""),
            "publisher": _clean(raw.get("publisher") or raw.get("author") or ""),
            "sourceType": str(raw.get("sourceType") or raw.get("type") or "source"),
            "authorityTier": str(raw.get("authorityTier") or ("A" if official else "B")),
            "official": official,
            "publishedAt": raw.get("publishedAt") or raw.get("published") or "",
            "updatedAt": raw.get("updatedAt") or "",
            "accessedAt": raw.get("accessedAt") or accessed_at or _iso_now(),
            "accessStatus": str(raw.get("accessStatus") or ("success" if url else "missing")),
            "contentHash": str(raw.get("contentHash") or hashlib.sha256(excerpt.encode("utf-8")).hexdigest()),
            "excerpt": excerpt[:1200],
            "usableAsEvidence": bool(raw.get("usableAsEvidence", usable)),
            "backgroundOnly": bool(raw.get("backgroundOnly", not (usable and dated))),
            "publicCitationAllowed": public_citation_allowed,
            "publicCitationReason": str(raw.get("publicCitationReason") or ""),
        })
    return result


def extract_evidence_items(sources: list[dict[str, Any]] | None, claims: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Create evidence records while preserving source-to-claim provenance."""
    normalized = normalize_source_records(sources)
    claim_rows = claims or []
    result: list[dict[str, Any]] = []
    for index, source in enumerate(normalized):
        source_id = str(source.get("sourceId") or source.get("id") or "")
        evidence_id = _identifier("evidence", source_id, source.get("contentHash"), index)
        supports = [str(claim.get("claimId")) for claim in claim_rows if source_id in (claim.get("sourceIds") or [])]
        result.append({
            "evidenceId": evidence_id,
            "id": evidence_id,
            "sourceId": source_id,
            "url": str(source.get("canonicalUrl") or source.get("url") or ""),
            "title": source.get("title") or "",
            "publisher": source.get("publisher") or "",
            "locator": source.get("locator") or {},
            "excerpt": str(source.get("excerpt") or "")[:900],
            "numericMentions": numeric_fact_tokens(source.get("excerpt") or ""),
            "excerptHash": hashlib.sha256(str(source.get("excerpt") or "").encode("utf-8")).hexdigest() if source.get("excerpt") else "",
            "supports": supports,
            "supportScope": "full" if supports else "candidate",
            "retrievedAt": source.get("accessedAt") or _iso_now(),
            "published": source.get("publishedAt") or "",
            "freshness": source.get("freshness") or "undated",
            "official": bool(source.get("official")),
            "authorityTier": source.get("authorityTier") or "B",
            "usable": bool(source.get("usableAsEvidence")),
            "publicCitationAllowed": bool(source.get("publicCitationAllowed", True)),
            "publicCitationReason": str(source.get("publicCitationReason") or ""),
            "backgroundOnly": bool(source.get("backgroundOnly")),
            "type": source.get("sourceType") or "source",
        })
    return result


def stable_section_id(heading: str, occurrence: int = 0, keyword: str = "") -> str:
    """Expose the same section identity used by the document model."""
    return stable_id("sec", keyword, heading, occurrence)


def _tokens(value: Any) -> set[str]:
    stop = {
        "본문", "내용", "핵심", "정리", "방법", "기준", "단계", "주의사항", "관련", "위한",
        "대한", "실제", "일상", "관리", "이미지", "장면", "모습", "사진", "정보", "the", "and",
        "with", "from", "that", "this", "blog", "article", "editorial", "photograph",
    }
    return {
        item for item in re.findall(r"[가-힣]{2,}|[a-z]{3,}|\d+", _clean(value).lower())
        if item not in stop
    }


def numeric_fact_tokens(value: Any) -> list[str]:
    """Return number tokens that can represent a factual claim."""
    text = _clean(value)
    matches = re.findall(
        r"(?<![가-힣\d])\d{4}(?![가-힣\d])|"
        r"(?<![가-힣\d])\d+(?:\.\d+)?\s*(?:%|℃|도|원|만원|억원|개월|주|일|분|시간|mg(?:/dL)?|g|kg|cm|세|명|건|배|년|월|일간)(?![가-힣])",
        text,
        flags=re.IGNORECASE,
    )
    return sorted({re.sub(r"\s+", "", item).lower() for item in matches})


def _numeric_token_in_text(token: str, text: Any) -> bool:
    return str(token or "").replace(" ", "").lower() in _clean(text).replace(" ", "").lower()


def _summary(parts: list[str], limit: int = 320) -> str:
    text = _clean(" ".join(parts))
    if len(text) <= limit:
        return text
    clipped = text[:limit].rsplit(" ", 1)[0].rstrip(" ,.;:")
    return f"{clipped}…"


def remove_unverified_experience(markdown: str, allow_experience: bool = False) -> tuple[str, list[str]]:
    """Remove fabricated first-person experience unless the user chose that style."""
    if allow_experience:
        return str(markdown or "").strip(), []
    removed: list[str] = []
    output: list[str] = []
    patterns = [re.compile(pattern, re.IGNORECASE) for pattern in EXPERIENCE_PATTERNS]
    for raw in str(markdown or "").replace("\r\n", "\n").split("\n"):
        if any(pattern.search(raw) for pattern in patterns):
            removed.append(_clean(raw)[:180])
            continue
        output.append(raw)
    return "\n".join(output).strip(), removed


def _claim_candidates(markdown: str) -> list[str]:
    """Extract fact-like sentences that need a stable evidence reference."""
    return [
        _clean(item)
        for item in re.findall(r"[^.!?。！？\n]+[.!?。！？]?", str(markdown or ""))
        if len(_clean(item)) >= 12
        and re.search(r"\d|연구|통계|기준|효과|위험|권장|피해야|정책|법률|검사|증상|방법|조건", item)
    ][:80]


def build_atomic_claims(
    sources: list[dict[str, Any]],
    markdown: str,
    keyword: str = "",
) -> list[dict[str, Any]]:
    """Create lightweight claim/source references without changing article prose."""
    evidence = build_evidence_ledger(normalize_source_records(sources or []), markdown)
    candidates = _claim_candidates(markdown)
    result: list[dict[str, Any]] = []
    for index, statement in enumerate(candidates):
        claim_tokens = _tokens(f"{keyword} {statement}")
        related_sources: list[dict[str, Any]] = []
        for source in evidence:
            if not source.get("usable"):
                continue
            source_tokens = _tokens(f"{source.get('title')} {source.get('excerpt')}")
            overlap = len(claim_tokens & source_tokens)
            if overlap >= min(2, max(1, len(claim_tokens))):
                related_sources.append(source)
        numeric = bool(numeric_fact_tokens(statement))
        normative = bool(re.search(r"권장|해야|피해야|주의|금지", statement))
        claim_type = "numeric_fact" if numeric else ("normative_guidance" if normative else "factual_claim")
        statement_numbers = numeric_fact_tokens(statement)
        if statement_numbers:
            related_sources = [
                source for source in related_sources
                if all(
                    _numeric_token_in_text(token, f"{source.get('title')} {source.get('excerpt')}")
                    for token in statement_numbers
                )
            ]
        allowed_numbers = list(statement_numbers) if related_sources else []
        result.append({
            "claimId": _identifier("claim", keyword, statement, index),
            "statement": statement[:320],
            "claimType": claim_type,
            "sourceIds": [str(item.get("sourceId") or item.get("id") or "") for item in related_sources if item.get("sourceId") or item.get("id")],
            "sourceRefs": [str(item.get("url") or "") for item in related_sources if item.get("url")],
            "uncertainty": "qualified" if re.search(r"가능|경우|다를|확인", statement) else "standard",
            "status": "supported" if related_sources else "unlinked",
            "mustPreserve": ["조건", "범위"] if normative or numeric else [],
            "allowedNumbers": allowed_numbers,
        })
    return result


def build_document_model(
    *,
    keyword: str,
    title: str,
    markdown: str,
    outline: list[str] | None = None,
    sources: list[dict[str, Any]] | None = None,
    image_prompts: list[dict[str, Any]] | None = None,
    generated_images: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build the stable, platform-neutral article representation.

    A heading, its paragraphs, image brief and generated image share one
    ``sectionId``.  Naver and Tistory can reorder presentation blocks without
    losing the semantic image attachment.
    """
    lines = str(markdown or "").replace("\r\n", "\n").split("\n")
    sections: list[dict[str, Any]] = []
    blocks: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    paragraph: list[str] = []
    list_items: list[str] = []
    list_style = "bullet"
    table_lines: list[str] = []
    seen_headings: Counter[str] = Counter()
    block_order = 0

    def append_block(block_type: str, section_id: str, **values: Any) -> None:
        nonlocal block_order
        block_order += 1
        block = {
            "id": _identifier("block", keyword, title, block_order, block_type, section_id, values.get("text"), values.get("items")),
            "type": block_type,
            "sectionId": section_id,
        }
        block.update(values)
        blocks.append(block)

    def flush_paragraph() -> None:
        nonlocal paragraph
        if not paragraph:
            return
        text = _clean(" ".join(paragraph))
        if text:
            section_id = current["id"] if current else "intro"
            append_block("paragraph", section_id, text=text)
            if current:
                current["bodyParts"].append(text)
        paragraph = []

    def flush_list() -> None:
        nonlocal list_items, list_style
        if not list_items:
            return
        section_id = current["id"] if current else "intro"
        append_block("list", section_id, items=list(list_items), style=list_style, ordered=list_style == "numbered")
        if current:
            current["bodyParts"].extend(list_items)
        list_items = []
        list_style = "bullet"

    def flush_table() -> None:
        nonlocal table_lines
        if not table_lines:
            return
        rows = [[cell.strip() for cell in line.strip().strip("|").split("|")] for line in table_lines]
        valid = len(rows) >= 2 and len(rows[0]) >= 2 and all(re.fullmatch(r":?-{3,}:?", cell.replace(" ", "")) for cell in rows[1])
        section_id = current["id"] if current else "intro"
        if valid:
            width = len(rows[0])
            append_block(
                "table",
                section_id,
                columns=[{"key": f"c{index}", "label": label} for index, label in enumerate(rows[0])],
                rows=[(row + [""] * width)[:width] for row in rows[2:]],
            )
            if current:
                current["bodyParts"].extend(" ".join(row) for row in rows if row)
        else:
            for line in table_lines:
                append_block("paragraph", section_id, text=_clean(line.replace("|", " ")))
        table_lines = []

    for raw in lines:
        line = raw.strip()
        if not line:
            flush_paragraph()
            flush_list()
            flush_table()
            continue
        if line.startswith("|") and line.endswith("|"):
            flush_paragraph()
            flush_list()
            table_lines.append(line)
            continue
        flush_table()
        heading_match = re.match(r"^(#{1,6})\s+(.+)$", line)
        if heading_match:
            flush_paragraph()
            flush_list()
            heading = _clean(heading_match.group(2))
            if len(heading_match.group(1)) == 1 and _key(heading) == _key(title):
                continue
            heading_key = _key(heading) or "section"
            occurrence = seen_headings[heading_key]
            seen_headings[heading_key] += 1
            section_id = stable_id("sec", keyword, heading, occurrence)
            current = {
                "id": section_id,
                "heading": heading,
                "level": min(3, max(2, len(heading_match.group(1)))),
                "order": len(sections),
                "bodyParts": [],
            }
            sections.append(current)
            append_block("heading", section_id, level=current["level"], text=heading)
            continue
        bullet = re.match(r"^[-*+]\s+(.+)$", line)
        if bullet:
            flush_paragraph()
            item = bullet.group(1).strip()
            style = "checklist" if re.match(r"^\[[ xX]\]\s*", item) else "bullet"
            item = re.sub(r"^\[[ xX]\]\s*", "", item).strip()
            if list_items and list_style != style:
                flush_list()
            list_style = style
            list_items.append(_clean(item))
            continue
        numbered = re.match(r"^\d+[.)]\s+(.+)$", line)
        if numbered:
            flush_paragraph()
            if list_items and list_style != "numbered":
                flush_list()
            list_style = "numbered"
            list_items.append(_clean(numbered.group(1)))
            continue
        if line.startswith(">"):
            flush_paragraph()
            flush_list()
            text = _clean(line[1:])
            section_id = current["id"] if current else "intro"
            append_block("callout", section_id, text=text)
            if current:
                current["bodyParts"].append(text)
            continue
        if re.fullmatch(r"(?:---+|\*\*\*+|___+)", line):
            flush_paragraph()
            flush_list()
            append_block("separator", current["id"] if current else "intro")
            continue
        paragraph.append(line)
    flush_paragraph()
    flush_list()
    flush_table()

    outline_keys = {_key(item): _clean(item) for item in (outline or []) if _clean(item)}
    duplicate_ids: set[str] = set()
    for index, section in enumerate(sections):
        for previous in sections[:index]:
            if SequenceMatcher(None, _key(section["heading"]), _key(previous["heading"])).ratio() >= 0.88:
                duplicate_ids.add(section["id"])
                break
    for section in sections:
        body = _summary(section.pop("bodyParts"))
        section["summary"] = body
        issues: list[str] = []
        if not body:
            status = "missing"
            issues.append("본문 누락")
        elif len(body) < 90:
            status = "insufficient"
            issues.append("설명이 짧음")
        elif section["id"] in duplicate_ids:
            status = "duplicate"
            issues.append("다른 소제목과 의미 중복")
        else:
            status = "complete"
        section["status"] = status
        section["issues"] = issues
        lowered = section["heading"].lower()
        section["imageRequired"] = status != "missing" and not any(term in lowered for term in EXCLUDED_IMAGE_SECTIONS)
        section["outlineMatched"] = not outline_keys or any(
            key and (key in _key(section["heading"]) or _key(section["heading"]) in key)
            for key in outline_keys
        )

    normalized_sources = normalize_source_records(sources or [])
    evidence = build_evidence_ledger(normalized_sources, markdown)
    claims = build_atomic_claims(sources or [], markdown, keyword)
    evidence_by_source = {
        str(item.get("sourceId") or ""): item
        for item in extract_evidence_items(normalized_sources, claims)
        if item.get("sourceId")
    }
    for claim in claims:
        source_ids = [str(item) for item in (claim.get("sourceIds") or []) if str(item)]
        claim["evidenceIds"] = [
            str(evidence_by_source[source_id].get("evidenceId") or "")
            for source_id in source_ids
            if source_id in evidence_by_source
        ]
    faq_items = parse_faq_items(markdown)
    claim_by_id = {str(item.get("claimId")): item for item in claims if item.get("claimId")}
    for section in sections:
        section_tokens = _tokens(f"{keyword} {section.get('heading')} {section.get('summary')}")
        section["claimIds"] = [
            claim_id
            for claim_id, claim in claim_by_id.items()
            if len(section_tokens & _tokens(claim.get("statement"))) >= min(2, max(1, len(_tokens(claim.get("statement")))))
        ][:12]
    for block in blocks:
        section = next((item for item in sections if item.get("id") == block.get("sectionId")), None)
        block_text = " ".join(
            [str(block.get("text") or "")] + [str(item) for item in (block.get("items") or [])]
        )
        block_tokens = _tokens(f"{keyword} {block_text}")
        block["claimIds"] = [
            claim_id
            for claim_id in (section or {}).get("claimIds", [])
            if block_tokens & _tokens(claim_by_id.get(claim_id, {}).get("statement"))
        ]
    prompts = bind_image_plan(image_prompts or [], sections, keyword)
    images = bind_generated_images(generated_images or [], prompts, sections, keyword)
    image_by_section = {item.get("sectionId"): item for item in images if item.get("sectionId")}
    for section in sections:
        section["imageStatus"] = (
            image_by_section.get(section["id"], {}).get("placementStatus", "ready")
            if section.get("imageRequired") else "not_needed"
        ) if section["id"] in image_by_section else ("missing" if section.get("imageRequired") else "not_needed")
    faq_group = {
        "type": "faq_group",
        "blockId": _identifier("faq-group", keyword, title),
        "sectionId": stable_id("sec", keyword, "FAQ", 0),
        "items": [
            {
                "faqId": item["id"],
                "question": item["question"],
                "answerBlocks": ([{"type": "paragraph", "blockId": _identifier("faq-answer", item["id"]), "text": item["answer"], "claimIds": [
                    claim_id for claim_id, claim in claim_by_id.items()
                    if _tokens(item.get("answer")) & _tokens(claim.get("statement"))
                ][:12], "evidenceIds": [
                    evidence_id for claim_id, claim in claim_by_id.items()
                    if _tokens(item.get("answer")) & _tokens(claim.get("statement"))
                    for evidence_id in (claim.get("evidenceIds") or [])
                ][:12]}] if item.get("answer") else []),
                "complete": bool(item.get("complete")),
            }
            for item in faq_items
        ],
    }
    outline_contract = {
        "sectionIds": [str(item.get("id") or "") for item in sections],
        "faqRequired": bool(faq_items),
        "faqCount": len(faq_items),
        "referencesRequired": bool(evidence),
        "ctaRequired": False,
    }
    return {
        # v2 exposes explicit claim/evidence and image-decision fields while
        # keeping the Markdown source backward compatible with old drafts.
        "schemaVersion": 2,
        "keyword": keyword,
        "title": title,
        "blocks": blocks,
        "sections": sections,
        "evidence": evidence,
        "sources": normalized_sources,
        "claims": claims,
        "faq": faq_items,
        "faqCount": len(faq_items),
        "faqGroup": faq_group,
        "outlineContract": outline_contract,
        "imagePlan": prompts,
        "images": images,
        "quality": {
            "complete": sum(1 for item in sections if item["status"] == "complete"),
            "insufficient": sum(1 for item in sections if item["status"] == "insufficient"),
            "missing": sum(1 for item in sections if item["status"] == "missing"),
            "duplicate": sum(1 for item in sections if item["status"] == "duplicate"),
            "imageMissing": sum(1 for item in sections if item["imageStatus"] == "missing"),
            "claimCount": len(claims),
            "linkedClaimCount": sum(1 for item in claims if item.get("sourceIds")),
            "faqCount": len(faq_items),
        },
    }


def parse_faq_items(markdown: str) -> list[dict[str, Any]]:
    """Parse FAQ questions into a small structured view for review/export.

    The original Markdown remains the publishing source. This additive view
    prevents FAQ validation and platform renderers from having to rediscover
    questions with a single fragile regular expression.
    """
    lines = str(markdown or "").replace("\r\n", "\n").split("\n")
    question_rows: list[tuple[int, int, str]] = []
    for index, raw in enumerate(lines):
        line = re.sub(r"[*_`]+", "", raw.strip())
        match = re.match(
            r"^(?:#{1,6}\s*)?(?:Q\s*([0-9]{1,3})|질문\s*([0-9]{1,3}))\s*[.:：)\-]\s*(.+)$",
            line,
            flags=re.IGNORECASE,
        )
        if match:
            question_rows.append((index, int(match.group(1) or match.group(2)), _clean(match.group(3))))
    result: list[dict[str, Any]] = []
    for position, (index, number, question) in enumerate(question_rows):
        end = question_rows[position + 1][0] if position + 1 < len(question_rows) else len(lines)
        answer_lines: list[str] = []
        for raw in lines[index + 1:end]:
            line = raw.strip()
            if not line:
                continue
            if re.match(r"^#{1,2}\s+", line):
                break
            answer_lines.append(re.sub(r"[*_`]+", "", line))
        answer = _summary(answer_lines, 900)
        result.append({
            "id": _identifier("faq", question, number),
            "number": number,
            "question": question,
            "answer": answer,
            "complete": bool(answer),
        })
    return result


def _section_for(value: str, sections: list[dict[str, Any]], used: set[str] | None = None) -> dict[str, Any] | None:
    used = used or set()
    normalized = _key(value)
    exact = next((item for item in sections if item["id"] not in used and normalized and _key(item["heading"]) == normalized), None)
    if exact:
        return exact
    fuzzy = [
        (SequenceMatcher(None, normalized, _key(item["heading"])).ratio(), item)
        for item in sections if item["id"] not in used and normalized
    ]
    if fuzzy:
        score, item = max(fuzzy, key=lambda row: row[0])
        if score >= 0.48:
            return item
    return next((item for item in sections if item["id"] not in used and item.get("imageRequired")), None)


def bind_image_plan(prompts: list[dict[str, Any]], sections: list[dict[str, Any]], keyword: str) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    used: set[str] = set()
    for index, raw in enumerate(prompts):
        item = dict(raw)
        is_representative = str(item.get("role") or item.get("assetRole") or "") == "representative"
        if is_representative:
            item["id"] = str(item.get("id") or _identifier("imgplan", keyword, "representative", index))
            item["sectionId"] = ""
            item["section"] = "대표 이미지"
            item["assetRole"] = "representative"
            item["isRepresentative"] = True
            item["textFree"] = False
            item["order"] = 0
            result.append(item)
            continue
        section = _section_for(str(item.get("section") or ""), sections, used)
        if section:
            used.add(section["id"])
            item["sectionId"] = section["id"]
            item["section"] = section["heading"]
            item["sectionSummary"] = section["summary"]
            item["claimIds"] = list(item.get("claimIds") or section.get("claimIds") or [])
        item["id"] = str(item.get("id") or _identifier("imgplan", keyword, item.get("sectionId"), index))
        item["textFree"] = True
        item["order"] = index
        result.append(item)
    return result


def _semantic_score(item: dict[str, Any], section: dict[str, Any] | None, keyword: str) -> float:
    if not section:
        return 0.0
    reference = _tokens(f"{keyword} {section.get('heading')} {section.get('summary')}")
    visual = _tokens(
        " ".join([
            str(item.get("prompt") or ""), str(item.get("alt") or ""), str(item.get("scene") or ""),
            " ".join(str(value) for value in (item.get("visualSubjects") or [])),
        ])
    )
    if not reference or not visual:
        return 0.0
    overlap = len(reference & visual) / max(1, min(len(reference), 10))
    heading_bonus = 0.35 if _key(item.get("section")) == _key(section.get("heading")) else 0.0
    return round(min(1.0, overlap + heading_bonus), 3)


def bind_generated_images(
    images: list[dict[str, Any]],
    prompts: list[dict[str, Any]],
    sections: list[dict[str, Any]],
    keyword: str,
) -> list[dict[str, Any]]:
    prompt_by_section = {item.get("sectionId"): item for item in prompts if item.get("sectionId")}
    used: set[str] = set()
    result: list[dict[str, Any]] = []
    for index, raw in enumerate(images):
        item = dict(raw)
        is_representative = str(item.get("role") or item.get("assetRole") or "") == "representative"
        if is_representative:
            item["sectionId"] = ""
            item["section"] = "대표 이미지"
            item["assetRole"] = "representative"
            item["isRepresentative"] = True
            item["placementStatus"] = "representative"
            item["assetDecision"] = "representative"
            item["requiresRegeneration"] = False
            item["semanticScore"] = 1.0
            item["fitScore"] = 1.0
            item["textFree"] = False
            item["order"] = 0
            result.append(item)
            continue
        section_id = str(item.get("sectionId") or "")
        section = next((row for row in sections if row["id"] == section_id), None)
        if not section:
            section = _section_for(str(item.get("section") or ""), sections, used)
        if section:
            used.add(section["id"])
            item["sectionId"] = section["id"]
            item["section"] = section["heading"]
            item["claimIds"] = list(item.get("claimIds") or section.get("claimIds") or [])
            plan = prompt_by_section.get(section["id"])
            if plan:
                for key in ("prompt", "alt", "scene", "visualSubjects"):
                    if not item.get(key) and plan.get(key):
                        item[key] = plan[key]
        score = _semantic_score(item, section, keyword)
        item["semanticScore"] = score
        item["fitScore"] = score
        item["placementStatus"] = "ready" if score >= 0.28 else "review"
        item["assetDecision"] = "reuse" if score >= 0.65 else "review"
        item["requiresRegeneration"] = score < 0.28
        item["textFree"] = True
        item["order"] = int(item.get("order") if item.get("order") is not None else index)
        result.append(item)
    return sorted(result, key=lambda item: item.get("order", 999))


def build_evidence_ledger(sources: list[dict[str, Any]], markdown: str) -> list[dict[str, Any]]:
    claims = [
        _clean(item) for item in re.findall(r"[^.!?。！？\n]+[.!?。！？]?", str(markdown or ""))
        if re.search(r"\d|연구|통계|기준|효과|위험|권장|정책|법률", item)
    ][:40]
    result: list[dict[str, Any]] = []
    for index, source in enumerate(sources):
        if not isinstance(source, dict) or source.get("isFallback"):
            continue
        evidence_id = _identifier("evidence", source.get("sourceId") or source.get("id") or source.get("url"), source.get("contentHash"), index)
        source_tokens = _tokens(f"{source.get('title')} {source.get('summary')} {source.get('excerpt')}")
        linked_claims = []
        for claim in claims:
            claim_tokens = _tokens(claim)
            if claim_tokens and len(source_tokens & claim_tokens) >= min(2, len(claim_tokens)):
                linked_claims.append(claim[:220])
        result.append({
            "id": evidence_id,
            "evidenceId": evidence_id,
            "sourceId": str(source.get("sourceId") or source.get("id") or ""),
            "title": _clean(source.get("title")),
            "url": str(source.get("url") or ""),
            "published": source.get("publishedAt") or source.get("published") or "",
            "official": bool(source.get("official") or source.get("type") == "official"),
            "freshness": source.get("freshness") or "undated",
            "type": source.get("type") or "source",
            "excerpt": _clean(source.get("excerpt") or source.get("summary"))[:520],
            "claims": linked_claims[:6],
            "usable": bool(source.get("url") and source.get("freshness") not in {"stale", "undated"} and (source.get("excerpt") or source.get("summary"))),
            "backgroundOnly": bool(source.get("backgroundOnly")),
            "authorityTier": source.get("authorityTier") or ("A" if source.get("official") else "B"),
        })
    return result


def numeric_mentions(markdown: str) -> list[str]:
    return sorted(set(re.findall(r"\d+(?:\.\d+)?\s*(?:%|℃|도|원|개월|주|일|분|mg|g|kg|cm)?", str(markdown or ""))))


def audit_document_contract(document: dict[str, Any]) -> dict[str, Any]:
    """Deterministic audit used by the quality gate and migration tooling."""
    blocks = [item for item in (document.get("blocks") or []) if isinstance(item, dict)]
    sections = [item for item in (document.get("sections") or []) if isinstance(item, dict)]
    valid_sections = {str(item.get("id") or "") for item in sections if item.get("id")}
    issues: list[str] = []
    for block in blocks:
        if not block.get("id"):
            issues.append("block_id_missing")
        if str(block.get("sectionId") or "") not in valid_sections and str(block.get("sectionId") or "") != "intro":
            issues.append("orphan_block_section")
    faq = document.get("faqGroup") or {}
    faq_items = list(faq.get("items") or []) if isinstance(faq, dict) else []
    if int(document.get("faqCount") or 0) != len(faq_items):
        issues.append("faq_count_mismatch")
    for item in faq_items:
        if not str(item.get("question") or "").strip():
            issues.append("empty_faq_question")
        if not any(str(block.get("text") or "").strip() for block in (item.get("answerBlocks") or []) if isinstance(block, dict)):
            issues.append("empty_faq_answer")
    claims = [item for item in (document.get("claims") or []) if isinstance(item, dict)]
    unsupported = [item for item in claims if item.get("claimType") in {"numeric_fact", "factual_claim"} and item.get("status") == "unlinked"]
    valid_images = 0
    representative_images = 0
    orphan_images = 0
    review_images = 0
    textful_images = 0
    for image in (document.get("images") or []):
        if not isinstance(image, dict):
            continue
        if str(image.get("role") or image.get("assetRole") or "") == "representative" or image.get("isRepresentative") is True:
            representative_images += 1
            valid_images += 1
            continue
        if str(image.get("sectionId") or "") in valid_sections:
            valid_images += 1
        else:
            orphan_images += 1
        if image.get("requiresRegeneration") is True or image.get("placementStatus") == "review":
            review_images += 1
        if image.get("textFree") is False or str(image.get("visibleText") or "").strip():
            textful_images += 1
    return {
        "valid": not issues,
        "issues": sorted(set(issues)),
        "sectionCount": len(sections),
        "blockCount": len(blocks),
        "faqCount": len(faq_items),
        "claimCount": len(claims),
        "unsupportedClaimCount": len(unsupported),
        "imageCount": valid_images,
        "representativeImageCount": representative_images,
        "orphanImageCount": orphan_images,
        "imageReviewCount": review_images,
        "textfulImageCount": textful_images,
        "numericMentions": numeric_mentions(" ".join(str(block.get("text") or "") for block in blocks)),
    }


def enrich_draft(draft: dict[str, Any]) -> dict[str, Any]:
    result = dict(draft)
    tone = _clean((result.get("profile") or {}).get("tone"))
    cleaned, removed = remove_unverified_experience(
        str(result.get("content") or ""),
        allow_experience="경험" in tone,
    )
    result["content"] = cleaned
    document = build_document_model(
        keyword=str(result.get("keyword") or ""),
        title=str(result.get("title") or ""),
        markdown=cleaned,
        outline=list(result.get("outline") or []),
        sources=list(result.get("sources") or []),
        image_prompts=list(result.get("imagePrompts") or []),
        generated_images=list(result.get("generatedImages") or []),
    )
    result["document"] = document
    result["contentBlocks"] = document["blocks"]
    result["imagePrompts"] = document["imagePlan"]
    ledger_sources = list(document.get("evidence") or [])
    ledger_seed = "\n".join(
        "|".join(
            str(item.get(key) or "")
            for key in ("id", "url", "published", "freshness", "excerpt")
        )
        for item in ledger_sources
        if isinstance(item, dict)
    )
    result["evidenceLedger"] = {
        "schemaVersion": "1.1.0",
        "ledgerId": _identifier("ledger", result.get("keyword"), result.get("id")),
        "asOf": result.get("researchAsOf") or "",
        "locked": bool(ledger_sources),
        "contentHash": hashlib.sha256(ledger_seed.encode("utf-8")).hexdigest() if ledger_seed else "",
        "sourceCount": len(ledger_sources),
        "sources": ledger_sources,
        "claims": list(document.get("claims") or []),
        "claimCount": len(document.get("claims") or []),
        "linkedClaimCount": sum(1 for item in (document.get("claims") or []) if item.get("sourceIds")),
        "claimCoverage": round(
            sum(1 for item in (document.get("claims") or []) if item.get("sourceIds"))
            / max(1, len(document.get("claims") or [])),
            3,
        ),
        "allowedClaims": [
            {
                "claimId": item.get("claimId"),
                "statement": item.get("statement"),
                "claimType": item.get("claimType"),
                "allowedNumbers": item.get("allowedNumbers") or [],
                "evidenceIds": item.get("sourceIds") or [],
                "mustPreserve": item.get("mustPreserve") or [],
            }
            for item in (document.get("claims") or [])
        ],
    }
    if result.get("generatedImages") is not None:
        result["generatedImages"] = document["images"]
    if removed:
        result["removedExperienceClaims"] = removed
    # V3 is the authoritative evidence-first contract.  The V2 document is
    # retained temporarily for editor compatibility while renderers migrate;
    # new audits and publish decisions must read these V3 fields.
    platform = "tistory" if str(result.get("platform") or "").lower() == "tistory" else "naver"
    contract = build_pipeline_bundle(
        result,
        platform=platform,
        domain_review_present=bool((result.get("humanReview") or {}).get("domainReviewPresent")),
        human_review=result.get("humanReview") if isinstance(result.get("humanReview"), dict) else None,
    )
    result["pipelineSchemaVersion"] = 3
    result["structuredContentSource"] = "documentV3"
    result["sourceRecords"] = contract["sourceRecords"]
    result["evidenceItems"] = contract["evidenceItems"]
    result["claimLedgerV2"] = contract["claimLedger"]
    result["outlinePlan"] = contract["outlinePlan"]
    result["documentV2"] = contract["document"]
    result["documentV3"] = contract["document"]
    result["freshnessAudit"] = contract["freshnessAudit"]
    result["seoAuditV2"] = contract["seoAudit"]
    result["qualityGateV2"] = contract["qualityGateV2"]
    result["revisionHashV2"] = contract["revisionHash"]
    result["topicRisk"] = contract["topicRisk"]
    result["platformContract"] = contract["platformContract"]
    result["tags"] = contract["tags"]
    result["imageAssetsV2"] = contract["imageAssets"]
    result["imagePlacementsV2"] = contract["imagePlacements"]
    result["representativeAssetId"] = contract["representativeAssetId"]
    result["imageAuditV2"] = contract["imageAudit"]
    identity_set = build_product_identity_set(
        str(result.get("keyword") or ""),
        str(result.get("title") or ""),
        list(result.get("sources") or []),
    )
    previous_manifest = result.get("imageManifest") if isinstance(result.get("imageManifest"), dict) else {}
    result["productIdentitySet"] = identity_set
    manifest_assets = [dict(item) for item in (contract.get("imageAssets") or []) if isinstance(item, dict)]
    placement_by_asset = {
        _clean(item.get("assetId")): item
        for item in (contract.get("imagePlacements") or [])
        if isinstance(item, dict) and _clean(item.get("assetId"))
    }
    target_section_by_role: dict[str, str] = {}
    target_section_by_slot: dict[str, str] = {}
    for asset in manifest_assets:
        asset_id = _clean(asset.get("assetId") or asset.get("id"))
        placement = placement_by_asset.get(asset_id) or {}
        target_section_id = _clean(placement.get("targetSectionId"))
        if target_section_id:
            asset["sectionId"] = target_section_id
            slot_id = _clean(asset.get("manifestSlotId") or asset.get("slotId"))
            if slot_id:
                target_section_by_slot[slot_id] = target_section_id
            role = _clean(asset.get("role") or asset.get("assetRole"))
            if role:
                target_section_by_role[role] = target_section_id
    manifest_prompts = []
    for item in (document.get("imagePlan") or []):
        if not isinstance(item, dict):
            continue
        prompt = dict(item)
        slot_id = _clean(prompt.get("manifestSlotId") or prompt.get("slotId"))
        role = _clean(prompt.get("role") or prompt.get("assetRole"))
        if slot_id in target_section_by_slot:
            prompt["sectionId"] = target_section_by_slot[slot_id]
        elif role in target_section_by_role:
            prompt["sectionId"] = target_section_by_role[role]
        manifest_prompts.append(prompt)
    result["imageManifest"] = build_image_manifest_revision(
        article_id=str(result.get("id") or ""),
        document_revision_id=str(contract.get("revisionHash") or ""),
        identity_set=identity_set,
        prompts=manifest_prompts,
        assets=manifest_assets,
        required_body_count=max(3, len([
            item for item in manifest_prompts
            if str(item.get("role") or item.get("assetRole") or "") != "representative"
        ])),
        previous_manifest=previous_manifest,
    )
    return result
