from __future__ import annotations

"""Evidence-first content contracts used by BL Studio.

This module is deliberately independent from the HTTP server and editor
automation.  It owns the durable meaning of an article: sources, excerpts,
claims, structured blocks, visual concepts, reviews, and publish readiness.
Legacy Markdown is accepted at the boundary, but is never treated as the
authoritative representation after ``build_pipeline_bundle`` returns.
"""

import hashlib
import io
import json
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from public_content_policy import (
    clean_public_tags,
    image_public_metadata,
    infer_public_category,
    public_reference_allowed,
    strip_inline_source_links,
)


QUALITY_STATES = ("hard_block", "manual_hold", "pass_unapproved", "publish_ready")
CONTENT_STATES = (
    "NEW", "RESEARCHING", "RESEARCH_READY", "LEDGER_BUILDING", "LEDGER_READY",
    "OUTLINES_READY", "DRAFTS_READY", "AUDITING", "HARD_BLOCKED",
    "HUMAN_REVIEW", "REVISION_REQUIRED", "APPROVED", "PUBLISH_READY",
)
PUBLISH_STATES = (
    "QUEUED", "LEASED", "SESSION_CHECKING", "LOGIN_REQUIRED", "EDITOR_READY",
    "CONTENT_FILLED", "MEDIA_FILLED", "METADATA_FILLED", "PREVIEW_VERIFIED",
    "SUBMITTING", "SUBMITTED_UNCONFIRMED", "PUBLISHED", "FAILED_RETRYABLE",
    "FAILED_MANUAL", "CANCELLED",
)

HIGH_RISK_CLAIM_TYPES = {
    "numeric", "efficacy", "risk_reduction", "eligibility", "legal_obligation",
    "policy_deadline", "price", "current_market_value", "return_forecast",
    "diagnosis", "treatment", "dosage", "side_effect",
}

AUXILIARY_SECTION_TERMS = (
    "faq", "자주 묻는", "태그", "참고 자료", "확인한 공식 자료",
    "함께 보면", "관련 글", "references",
)


def is_auxiliary_section_heading(value: Any) -> bool:
    """Return True for renderer-owned footer/navigation sections.

    These sections remain in Canonical IR so both platform renderers can place
    them consistently, but they are not article claims or image destinations.
    """
    heading = _clean(value).casefold()
    return bool(heading) and any(term in heading for term in AUXILIARY_SECTION_TERMS)

YMYL_TOPIC_TERMS = {
    "건강", "질환", "질병", "혈당", "혈압", "콜레스테롤", "당뇨", "암", "약", "복용",
    "부작용", "치료", "진단", "검사", "임플란트", "다이어트", "영양제", "주식", "투자",
    "대출", "세금", "연금", "보험", "법률", "소송", "지원금", "정책", "자격", "안전",
}
AUTHORITATIVE_REQUIRED_TYPES = {
    "efficacy", "risk_reduction", "eligibility", "legal_obligation",
    "policy_deadline", "diagnosis", "treatment", "dosage", "side_effect",
    "price", "current_market_value", "operating_hours",
}


def _clean(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _key(value: Any) -> str:
    normalized = unicodedata.normalize("NFKC", _clean(value)).casefold()
    return re.sub(r"[^0-9a-z가-힣]+", "", normalized)


def _tokens(value: Any) -> set[str]:
    stop = {
        "그리고", "하지만", "대한", "위한", "관련", "정보", "정리", "방법", "기준",
        "내용", "경우", "수있", "합니다", "됩니다", "the", "and", "with", "from",
    }
    tokens = {
        token for token in re.findall(r"[가-힣]{2,}|[a-z]{3,}|\d+(?:\.\d+)?", _clean(value).casefold())
        if token not in stop
    }
    medical_aliases = {
        "오심": "메스꺼움",
        "구역": "메스꺼움",
        "구역질": "메스꺼움",
        "기면": "졸림",
        "현기증": "어지러움",
        "어지럼": "어지러움",
        "이상반응": "부작용",
        "유해반응": "부작용",
    }
    tokens.update(medical_aliases[token] for token in tuple(tokens) if token in medical_aliases)
    return tokens


def _object_phrase(value: Any) -> str:
    """Attach 을/를 to Korean text without importing the application layer."""
    text = _clean(value)
    if not text:
        return text
    last = text[-1]
    if "가" <= last <= "힣":
        has_final = (ord(last) - ord("가")) % 28 != 0
        return f"{text}{'을' if has_final else '를'}"
    return f"{text}을"


def stable_id(prefix: str, *parts: Any) -> str:
    seed = "|".join(_key(part) for part in parts)
    return f"{prefix}_{hashlib.sha256(seed.encode('utf-8')).hexdigest()[:16]}"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def parse_datetime(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    text = text.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        for fmt in ("%Y-%m-%d", "%a, %d %b %Y %H:%M:%S %z", "%Y.%m.%d"):
            try:
                parsed = datetime.strptime(text, fmt)
                break
            except ValueError:
                parsed = None
        if parsed is None:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def canonical_url(value: Any) -> str:
    url = str(value or "").strip()
    if not url:
        return ""
    try:
        parts = urlsplit(url)
        query = [
            (key, val) for key, val in parse_qsl(parts.query, keep_blank_values=True)
            if not key.casefold().startswith("utm_") and key.casefold() not in {"fbclid", "gclid"}
        ]
        path = parts.path.rstrip("/") or "/"
        return urlunsplit((parts.scheme.casefold(), parts.netloc.casefold(), path, urlencode(query), ""))
    except ValueError:
        return url


def numeric_tokens(value: Any) -> list[str]:
    text = unicodedata.normalize("NFKC", _clean(value))
    tokens: set[str] = set()

    def normalized_number(raw: str) -> str:
        rendered = str(raw or "").replace(",", "").strip()
        if "." in rendered:
            rendered = rendered.rstrip("0").rstrip(".")
        return rendered or "0"

    unit_aliases = {
        "밀리그램": "mg",
        "그램": "g",
        "킬로그램": "kg",
        "마이크로그램": "mcg",
        "밀리리터": "ml",
        "리터": "l",
        "국제단위": "iu",
        "㎎": "mg",
        "㎖": "ml",
        "㎍": "mcg",
        "μg": "mcg",
        "µg": "mcg",
    }
    structured_amount_pattern = (
        r"분량\s*:\s*(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
        r"(?:\s*\|)?[^\n]{0,80}?단위\s*:\s*(밀리그램|킬로그램|그램|mg|kg|g)"
    )
    for match in re.finditer(structured_amount_pattern, text, re.I):
        number, unit = match.groups()
        canonical_unit = unit_aliases.get(unit, unit.casefold())
        tokens.add(f"{normalized_number(number)}{canonical_unit}")

    unit_pattern = (
        r"mg/dL|mmHg|°C|℃|만원|억원|달러|개월|시간|마이크로그램|밀리그램|"
        r"킬로그램|밀리리터|국제단위|그램|리터|mcg|μg|µg|mg|kg|mL|ml|cm|"
        r"IU|iu|g|L|l|㎎|㎖|㎍|%|원|주|일|분|세|명|건|배|년|월|회|정|캡슐|포"
    )
    range_pattern = (
        rf"(?<![\d,가-힣\w])"
        rf"(\d{{1,3}}(?:,\d{{3}})+(?:\.\d+)?|\d+(?:\.\d+)?)"
        rf"\s*[~〜∼-]\s*"
        rf"(\d{{1,3}}(?:,\d{{3}})+(?:\.\d+)?|\d+(?:\.\d+)?)"
        rf"\s*({unit_pattern})(?![A-Za-z0-9_])"
    )
    for match in re.finditer(range_pattern, text, re.I):
        start, end, unit = match.groups()
        canonical_unit = unit_aliases.get(unit, unit.casefold())
        tokens.update({
            f"{normalized_number(start)}{canonical_unit}",
            f"{normalized_number(end)}{canonical_unit}",
        })
    pattern = (
        rf"(?<![\d,가-힣\w])"
        rf"(\d{{1,3}}(?:,\d{{3}})+(?:\.\d+)?|\d+(?:\.\d+)?)"
        rf"\s*({unit_pattern})(?![A-Za-z0-9_])"
    )
    for match in re.finditer(pattern, text, re.I):
        number, unit = match.groups()
        canonical_unit = unit_aliases.get(unit, unit.casefold())
        tokens.add(f"{normalized_number(number)}{canonical_unit}")
    for match in re.finditer(r"(?<!\d)(20\d{2})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(?!\d)", text):
        year, month, day = (int(part) for part in match.groups())
        tokens.update({f"{year}년", f"{month}월", f"{day}일"})
    concentration_patterns = (
        r"(?:총량\s*:\s*)?(\d+(?:\.\d+)?)\s*(?:그램|g)(?![가-힣A-Za-z]).{0,100}?"
        r"(?:분량\s*:\s*)?(\d+(?:\.\d+)?)\s*(?:밀리그램|mg)(?![가-힣A-Za-z])",
        r"(?:총량\s*:\s*)?(\d+(?:\.\d+)?)\s*(?:그램|g)(?![가-힣A-Za-z]).{0,120}?"
        r"분량\s*:\s*(\d+(?:\.\d+)?).{0,40}?단위\s*:\s*(?:밀리그램|mg)(?![가-힣A-Za-z])",
        r"(\d+(?:\.\d+)?)\s*(?:그램|g)\s*당\s*(\d+(?:\.\d+)?)\s*(?:밀리그램|mg)(?![가-힣A-Za-z])",
    )
    for expression in concentration_patterns:
        for match in re.finditer(expression, text, re.I):
            grams, milligrams = (float(part) for part in match.groups())
            if grams <= 0:
                continue
            percentage = milligrams / (grams * 1000) * 100
            if 0 < percentage <= 100:
                rendered = f"{percentage:.6f}".rstrip("0").rstrip(".")
                rendered_grams = f"{grams:.6f}".rstrip("0").rstrip(".")
                rendered_milligrams = f"{milligrams:.6f}".rstrip("0").rstrip(".")
                tokens.update({f"{rendered_grams}g", f"{rendered_milligrams}mg"})
                tokens.add(f"{rendered}%")
    return sorted(tokens)


def _content_hash(value: Any) -> str:
    return hashlib.sha256(str(value or "").encode("utf-8")).hexdigest()


def infer_topic_risk(keyword: Any, text: Any = "", declared: Any = "") -> str:
    explicit = str(declared or "").casefold()
    if explicit in {"ymyl", "high", "high_risk"}:
        return "high"
    corpus = f"{_clean(keyword)} {_clean(text)}"
    return "high" if any(term in corpus for term in YMYL_TOPIC_TERMS) else "normal"


def normalize_source_records(
    sources: list[dict[str, Any]] | None,
    *,
    accessed_at: str = "",
    default_jurisdiction: str = "KR",
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Normalize collectors without confusing collection with evidence use."""
    now = now or datetime.now(timezone.utc)
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, raw in enumerate(sources or []):
        if not isinstance(raw, dict):
            continue
        url = str(raw.get("url") or raw.get("canonicalUrl") or "").strip()
        canonical = canonical_url(raw.get("canonicalUrl") or url)
        identity = canonical or f"row:{index}:{_content_hash(raw)[:12]}"
        if identity in seen:
            continue
        seen.add(identity)
        excerpt = _clean(raw.get("excerpt") or raw.get("summary") or raw.get("body") or "")
        official = bool(raw.get("official") or str(raw.get("sourceType") or raw.get("type") or "") in {"official", "official_guideline", "law", "government"})
        source_type = str(raw.get("sourceType") or raw.get("type") or "web")
        published = str(raw.get("publishedAt") or raw.get("published") or "")
        updated = str(raw.get("updatedAt") or "")
        valid_until = str(raw.get("validUntil") or "")
        published_dt = parse_datetime(updated or published)
        valid_until_dt = parse_datetime(valid_until)
        age_days = (now - published_dt).days if published_dt else None
        freshness = str(raw.get("freshness") or "").casefold()
        if valid_until_dt and valid_until_dt < now:
            freshness = "expired"
        elif not freshness:
            freshness = "current" if age_days is not None and age_days <= 90 else ("recent" if age_days is not None and age_days <= 730 else ("stale" if age_days is not None else "undated"))
        access_status = str(raw.get("accessStatus") or ("success" if url else "missing"))
        usable = bool(
            canonical and excerpt and access_status in {"success", "200", "ok"}
            and freshness not in {"stale", "expired"} and not raw.get("isFallback")
        )
        background_only = bool(raw.get("backgroundOnly", not usable or not excerpt))
        source_id = str(raw.get("sourceId") or raw.get("id") or stable_id("src", identity))
        result.append({
            **raw,
            "sourceId": source_id,
            "url": url,
            "canonicalUrl": canonical,
            "title": _clean(raw.get("title")),
            "publisher": _clean(raw.get("publisher") or raw.get("author") or raw.get("platform")),
            "sourceType": source_type,
            "official": official,
            "authorityTier": str(raw.get("authorityTier") or ("A" if official else "B")),
            "publishedAt": published,
            "updatedAt": updated,
            "accessedAt": str(raw.get("accessedAt") or accessed_at or utc_now()),
            "jurisdiction": str(raw.get("jurisdiction") or default_jurisdiction),
            "accessStatus": access_status,
            "contentHash": str(raw.get("contentHash") or _content_hash(excerpt)),
            "usableAsEvidence": bool(raw.get("usableAsEvidence", usable)),
            "backgroundOnly": background_only,
            "validUntil": valid_until,
            "freshness": freshness,
            "excerpt": excerpt,
            "locator": raw.get("locator") if isinstance(raw.get("locator"), dict) else {},
        })
    return result


def extract_evidence_items(sources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for index, source in enumerate(sources):
        excerpt = _clean(source.get("excerpt"))
        if not excerpt:
            continue
        evidence_id = str(source.get("evidenceId") or stable_id("evi", source.get("sourceId"), source.get("contentHash"), index))
        result.append({
            "evidenceId": evidence_id,
            "sourceId": str(source.get("sourceId") or ""),
            "locator": source.get("locator") if isinstance(source.get("locator"), dict) else {},
            "excerpt": excerpt,
            "excerptHash": _content_hash(excerpt),
            "supports": list(source.get("supports") or []),
            "supportScope": str(source.get("supportScope") or "candidate"),
            "retrievedAt": str(source.get("accessedAt") or utc_now()),
            "validUntil": str(source.get("validUntil") or ""),
            "freshness": str(source.get("freshness") or "undated"),
            "official": bool(source.get("official")),
            "authorityTier": str(source.get("authorityTier") or "B"),
            "jurisdiction": str(source.get("jurisdiction") or ""),
            "usable": bool(source.get("usableAsEvidence") and not source.get("backgroundOnly")),
            "numericMentions": numeric_tokens(excerpt),
            "publishedAt": str(source.get("publishedAt") or ""),
            "updatedAt": str(source.get("updatedAt") or ""),
            "contradicts": bool(source.get("contradicts")),
            "relation": str(source.get("relation") or "supports"),
            "url": str(source.get("canonicalUrl") or source.get("url") or ""),
            "title": str(source.get("title") or ""),
        })
    return result


CLAIM_MARKER_RE = re.compile(r"〔C:(clm_[a-z0-9]+)〕", re.I)
# Internal claim IDs are metadata, never reader-facing copy.  Older drafts
# can contain a raw bracketed list after a renderer retry, so strip both forms
# at every public-text boundary.
PUBLIC_CLAIM_ARTIFACT_RE = re.compile(
    r"(?:〔\s*(?:C:\s*)?clm_[a-z0-9_-]+\s*〕|\[\s*(?:C:\s*)?clm_[a-z0-9_-]+(?:\s*,\s*(?:C:\s*)?clm_[a-z0-9_-]+)*\s*\])",
    re.I,
)


def claim_ids_in_text(value: Any) -> list[str]:
    """Read explicit claim references; never infer support from similar prose."""
    return list(dict.fromkeys(match.group(1).lower() for match in CLAIM_MARKER_RE.finditer(str(value or ""))))


def strip_claim_markers(value: Any) -> str:
    without_markers = PUBLIC_CLAIM_ARTIFACT_RE.sub("", str(value or ""))
    normalized_lines = [re.sub(r"[^\S\r\n]{2,}", " ", line).rstrip() for line in without_markers.splitlines()]
    return "\n".join(normalized_lines).strip()


def _evidence_claim_units(excerpt: str) -> list[str]:
    """Split a source record into atomic, independently citable evidence units."""
    normalized = re.sub(
        r"(?=(?:제품명|업체명|전문·일반\s*구분|허가일|주성분|성상|"
        r"효능·효과|용법·용량|사용법|사용상의\s*주의사항|주의사항|부작용|보관법)\s*:)",
        "\n",
        str(excerpt or ""),
    )
    units: list[str] = []
    for row in re.split(r"(?<=[.!?。！？])\s+|\n+", normalized):
        clean = _clean(row)
        if len(clean) < 10:
            continue
        # Very long API fields are split on semicolons without inventing text.
        parts = [_clean(item) for item in re.split(r"\s*[;；]\s*", clean) if _clean(item)]
        units.extend(part for part in parts if len(part) >= 10)
    return units


def build_evidence_catalog(
    sources: list[dict[str, Any]],
    *,
    expected_jurisdiction: str = "KR",
) -> dict[str, Any]:
    normalized_sources = normalize_source_records(sources, default_jurisdiction=expected_jurisdiction)
    evidence_items = extract_evidence_items(normalized_sources)
    return {
        "schemaVersion": 1,
        "catalogId": stable_id(
            "catalog",
            expected_jurisdiction,
            *[item.get("contentHash") for item in normalized_sources],
        ),
        "expectedJurisdiction": expected_jurisdiction,
        "sources": normalized_sources,
        "evidenceItems": evidence_items,
        "createdAt": utc_now(),
    }


def build_claim_specs(
    evidence_catalog: dict[str, Any],
    *,
    limit: int = 96,
) -> list[dict[str, Any]]:
    """Create the only facts an article generator is allowed to assert."""
    specs: list[dict[str, Any]] = []
    for evidence in evidence_catalog.get("evidenceItems") or []:
        if not evidence.get("usable"):
            continue
        for unit_index, statement in enumerate(_evidence_claim_units(str(evidence.get("excerpt") or ""))):
            claim_type = classify_claim(statement)
            claim_id = stable_id("clm", evidence.get("evidenceId"), unit_index, statement)
            specs.append({
                "claimId": claim_id,
                "canonicalStatement": statement,
                "claimType": claim_type,
                "riskLevel": "high" if claim_type in HIGH_RISK_CLAIM_TYPES else "medium",
                "uncertainty": claim_uncertainty(statement),
                "evidenceIds": [str(evidence.get("evidenceId") or "")],
                "sourceIds": [str(evidence.get("sourceId") or "")],
                "allowedNumbers": numeric_tokens(statement),
                "authoritativeEvidence": bool(
                    evidence.get("official") or evidence.get("authorityTier") == "A"
                ),
                "freshness": str(evidence.get("freshness") or "undated"),
                "status": "supported",
            })
            if len(specs) >= limit:
                return specs
    return specs


def claim_spec_prompt_contract(claim_specs: list[dict[str, Any]]) -> str:
    rows = []
    for spec in claim_specs:
        rows.append(
            f"- {spec['claimId']} | {spec['claimType']} | "
            f"{spec['canonicalStatement']}"
        )
    return "\n".join(rows)


def compile_claim_ledger(
    annotated_text: str,
    evidence_catalog: dict[str, Any],
    claim_specs: list[dict[str, Any]],
    *,
    keyword: str = "",
) -> dict[str, Any]:
    """Compile generated claims by explicit IDs, with deterministic value checks."""
    # Saved drafts may carry an allowedNumbers projection created before new
    # unit/range support was added. The canonical statement is the durable
    # truth, so every compile self-heals that projection before validating a
    # rendered table or paragraph.
    claim_specs = [
        {
            **item,
            "allowedNumbers": sorted({
                *[str(number) for number in (item.get("allowedNumbers") or [])],
                *numeric_tokens(item.get("canonicalStatement") or ""),
            }),
        }
        for item in claim_specs
        if isinstance(item, dict)
    ]
    marker_pattern = r"(?:〔C:clm_[a-z0-9]+〕\s*)+"
    annotated_text = re.sub(
        rf"([.!?。！？])\s*({marker_pattern})",
        r" \2\1 ",
        str(annotated_text or ""),
        flags=re.I,
    )
    specs_by_id = {str(item.get("claimId") or ""): item for item in claim_specs}
    evidence_items = [dict(item) for item in evidence_catalog.get("evidenceItems") or []]
    used_by_evidence: dict[str, list[str]] = {}
    claims: list[dict[str, Any]] = []
    claims_by_id: dict[str, dict[str, Any]] = {}
    for sentence in split_claim_candidates(annotated_text):
        clean_statement = strip_claim_markers(sentence)
        sentence_claim_ids = claim_ids_in_text(sentence)
        known_specs = [specs_by_id[claim_id] for claim_id in sentence_claim_ids if claim_id in specs_by_id]
        group_allowed_numbers = {
            str(number)
            for spec in known_specs
            for number in (spec.get("allowedNumbers") or [])
        }
        actual_numbers = set(numeric_tokens(clean_statement))
        group_number_mismatch = bool(actual_numbers - group_allowed_numbers)
        for claim_id in sentence_claim_ids:
            existing = claims_by_id.get(claim_id)
            if existing is not None:
                occurrences = list(existing.get("occurrences") or [])
                if clean_statement not in occurrences:
                    occurrences.append(clean_statement)
                existing["occurrences"] = occurrences
                existing["occurrenceCount"] = len(occurrences)
                existing["numericTokens"] = sorted({
                    *[str(item) for item in (existing.get("numericTokens") or [])],
                    *actual_numbers,
                })
                if group_number_mismatch:
                    existing["status"] = "unsupported"
                    existing["supportRejections"] = sorted({
                        *[str(item) for item in (existing.get("supportRejections") or [])],
                        "numeric_value_outside_claim_spec",
                    })
                continue
            spec = specs_by_id.get(claim_id)
            if not spec:
                claim = {
                    "claimId": claim_id,
                    "statement": clean_statement,
                    "claimType": classify_claim(clean_statement),
                    "riskLevel": "high",
                    "numericTokens": numeric_tokens(clean_statement),
                    "allowedNumbers": [],
                    "evidenceIds": [],
                    "sourceIds": [],
                    "status": "unsupported",
                    "supportRejections": ["unknown_claim_id"],
                    "occurrences": [clean_statement],
                    "occurrenceCount": 1,
                }
                claims.append(claim)
                claims_by_id[claim_id] = claim
                continue
            status = "unsupported" if group_number_mismatch else "supported"
            claim = {
                **spec,
                "statement": clean_statement,
                "numericTokens": sorted(actual_numbers),
                "status": status,
                "supportRejections": ["numeric_value_outside_claim_spec"] if group_number_mismatch else [],
                "occurrences": [clean_statement],
                "occurrenceCount": 1,
            }
            claims.append(claim)
            claims_by_id[claim_id] = claim
    for claim in claims:
        if claim.get("status") != "supported":
            continue
        for evidence_id in claim.get("evidenceIds") or []:
            used_by_evidence.setdefault(str(evidence_id), []).append(str(claim.get("claimId") or ""))
    enriched_evidence = []
    for item in evidence_items:
        evidence_id = str(item.get("evidenceId") or "")
        supports = sorted(set(used_by_evidence.get(evidence_id, [])))
        enriched_evidence.append({
            **item,
            "supports": supports,
            "supportScope": "full" if supports else "candidate",
            "usedAsEvidence": bool(supports),
        })
    return {
        "schemaVersion": 3,
        "ledgerId": stable_id("ledger", keyword, _content_hash(annotated_text)),
        "catalogId": str(evidence_catalog.get("catalogId") or ""),
        "claimSpecMode": "explicit_id",
        "claims": claims,
        "claimSpecs": claim_specs,
        "sources": list(evidence_catalog.get("sources") or []),
        "evidenceItems": enriched_evidence,
        "conflicts": [],
        "expectedJurisdiction": str(evidence_catalog.get("expectedJurisdiction") or "KR"),
        "createdAt": utc_now(),
    }


def split_claim_candidates(value: Any) -> list[str]:
    text = str(value or "").replace("\r\n", "\n")
    rows: list[str] = []
    for raw in re.split(r"(?<=[.!?。！？])\s+|\n+", text):
        stripped = raw.strip()
        if re.match(r"^#{1,6}\s+", stripped):
            continue
        if re.fullmatch(r"[-*+]?\s*\[[^\]]+\]\(https?://[^)]+\)", stripped):
            continue
        sentence = re.sub(r"^#{1,6}\s*|^[-*+]\s*", "", _clean(raw))
        if len(sentence) >= 10 and not sentence.startswith(("http://", "https://")):
            rows.append(sentence)
    return rows


def is_editorial_nonclaim(statement: str) -> bool:
    """Return True for navigation prose that does not assert a fact."""
    text = _clean(re.sub(r"\[[^\]]+\]\([^)]+\)", " ", statement))
    if not text or numeric_tokens(text):
        return False
    if re.search(
        r"진단|치료|처방|복용|투여|중단|금기|부작용|이상반응|효능|효과|"
        r"위험|증상|의사|약사|의료진|병원|사용하면|사용해야|피해야",
        text,
    ):
        return False
    return bool(
        re.search(
            r"^(?:지금부터|이 글에서는|이 글은|아래(?:의)?|먼저|마지막으로|"
            r"정리하면|요약하면).{0,120}"
            r"(?:정리|살펴|확인|비교|구분|짚어|알아보|점검표|체크리스트)",
            text,
        )
        or re.search(
            r"(?:한 번쯤 (?:듣|궁금)|함께 (?:살펴|확인)|"
            r"차근차근 (?:살펴|정리)|정리해 ?보겠습니다|살펴보겠습니다)[.!?]?$",
            text,
        )
    )


def classify_claim(statement: str) -> str:
    lowered = statement.casefold()
    if re.search(r"현재가|주가|환율|시세", lowered) and re.search(r"\d|현재|기준", lowered):
        return "current_market_value"
    if re.search(r"수익|상승할|오를 것|보장|전망", lowered):
        return "return_forecast"
    if re.search(r"복용량|투여량|하루\s*\d|mg", lowered):
        return "dosage" if re.search(r"복용|투여", lowered) else "numeric"
    if re.search(r"부작용|이상반응", lowered):
        return "side_effect"
    if re.search(r"진단|검사로 확인", lowered):
        return "diagnosis"
    if re.search(
        r"(?:치료(?:에\s*사용|한다|합니다|됩니다|목적|효과|제로\s*사용)|"
        r"처방(?:받|하|됩니다|이\s*필요))",
        lowered,
    ):
        return "treatment"
    if re.search(r"위험.*(?:감소|낮)|예방", lowered):
        return "risk_reduction"
    if re.search(
        r"(?:확인|선택|비교|정리|기록|메모|상담).{0,36}(?:도움|유용)|"
        r"(?:도움|유용).{0,20}(?:확인|선택|비교|정리|기록|메모|상담)",
        lowered,
    ):
        return "general_fact"
    if re.search(r"효과|효능|개선|완화|도움", lowered):
        return "efficacy"
    if re.search(r"지원\s*대상|신청\s*자격|자격|대상자", lowered):
        return "eligibility"
    # ``해야 한다`` alone is ordinary Korean advice (for example,
    # "부담을 내려놓아야 한다") and is not a legal obligation.  Requiring
    # legal context prevents lifestyle prose from being promoted to a
    # high-risk legal claim merely because it uses that ending.
    if re.search(r"의무|법률|법에 따라|법적으로|규정상|신고해야|제출해야|납부해야", lowered):
        return "legal_obligation"
    if re.search(r"마감|신청 기간|기한", lowered):
        return "policy_deadline"
    if re.search(r"가격|요금|비용|\d[\d,.]*\s*원", lowered):
        return "price"
    if re.search(r"운영\s*시간|영업\s*시간|입장\s*시간|관람\s*시간", lowered):
        return "operating_hours"
    if numeric_tokens(statement):
        return "numeric"
    if re.search(r"경험|직접|다녀오|사용해", lowered):
        return "experience"
    return "general_fact"


def claim_uncertainty(statement: str) -> str:
    if re.search(r"논쟁|엇갈|다툼|일치하지", statement):
        return "disputed"
    # ``가능`` alone is also used for a confirmed permission/contraindication
    # such as "경미한 발적에는 사용이 가능하지만".  Treating the whole
    # official drug record as provisional because that word appeared anywhere
    # caused exact MFDS directions (dose, patch test, stop criteria) to lose
    # their evidence links.  Only genuine uncertainty expressions qualify.
    if re.search(
        r"가능성(?:이|은|을|도)|가능할\s*수|일\s*수\s*있|"
        r"도움이\s*될\s*수|경우에\s*따라|추정|잠정",
        statement,
    ):
        return "provisional"
    return "confirmed"


def _semantic_overlap(left: Any, right: Any) -> float:
    a, b = _tokens(left), _tokens(right)
    if not a or not b:
        return 0.0
    return len(a & b) / max(1, min(len(a), len(b)))


def build_outline_plan(outline: Iterable[Any] | None, *, keyword: str = "", faq_required: bool = False, faq_count: int = 0, references_required: bool = False, cta_required: bool = False) -> dict[str, Any]:
    sections: list[dict[str, Any]] = []
    semantic_warnings: list[dict[str, Any]] = []
    occurrences: Counter[str] = Counter()
    for index, raw in enumerate(outline or []):
        if isinstance(raw, dict):
            heading = _clean(raw.get("heading") or raw.get("title"))
            intent = _clean(raw.get("semanticIntent") or raw.get("semantic_intent") or heading)
            required_claim_ids = list(raw.get("requiredClaimIds") or raw.get("required_claim_ids") or [])
            required_block_types = list(raw.get("requiredBlockTypes") or raw.get("required_block_types") or ["paragraph"])
        else:
            heading = _clean(raw)
            intent = heading
            required_claim_ids = []
            required_block_types = ["paragraph"]
        if not heading:
            continue
        identity = _key(heading)
        occurrence = occurrences[identity]
        occurrences[identity] += 1
        section = {
            "sectionId": str(raw.get("sectionId") if isinstance(raw, dict) else "") or stable_id("sec", keyword, heading, occurrence),
            "heading": heading,
            "semanticIntent": intent,
            "requiredClaimIds": required_claim_ids,
            "requiredBlockTypes": required_block_types,
            "order": index,
        }
        for previous in sections:
            ratio = SequenceMatcher(None, _key(previous["semanticIntent"]), _key(intent)).ratio()
            token_overlap = _semantic_overlap(previous["semanticIntent"], intent)
            contained = _key(previous["semanticIntent"]) in _key(intent) or _key(intent) in _key(previous["semanticIntent"])
            if ratio >= 0.82 or token_overlap >= 0.75 or contained:
                semantic_warnings.append({"code": "semantic_duplicate_heading", "sectionIds": [previous["sectionId"], section["sectionId"]], "score": round(ratio, 3)})
        sections.append(section)
    return {
        "schemaVersion": 2,
        "sections": sections,
        "faqRequired": bool(faq_required),
        "faqCount": max(0, int(faq_count or 0)),
        "referencesRequired": bool(references_required),
        "ctaRequired": bool(cta_required),
        "issues": semantic_warnings + ([{"code": "empty_outline"}] if not sections else []),
    }


def _block(block_type: str, section_id: str, order: int, **payload: Any) -> dict[str, Any]:
    seed = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return {
        "blockId": stable_id("blk", section_id, order, block_type, seed),
        "type": block_type,
        "sectionId": section_id,
        "order": order,
        "claimIds": list(payload.pop("claimIds", []) or []),
        "evidenceIds": list(payload.pop("evidenceIds", []) or []),
        "platformVisibility": list(payload.pop("platformVisibility", ["naver", "tistory"]) or []),
        **payload,
    }


def parse_legacy_faq(markdown: str) -> list[dict[str, Any]]:
    """Recognize Q1/Q10/Q./heading/bold legacy FAQ without making regex truth."""
    lines = str(markdown or "").replace("\r\n", "\n").split("\n")
    starts: list[tuple[int, str]] = []
    faq_heading_index = next((i for i, row in enumerate(lines) if re.match(r"^#{1,6}\s+.*(?:FAQ|자주\s*묻)", row.strip(), re.I)), -1)
    patterns = (
        r"^(?:#{1,6}\s*)?(?:\*{1,2})?Q\s*(?:\d+)?\s*[.:：)\-]?\s*(.+?)(?:\*{1,2})?$",
        r"^(?:#{1,6}\s*)?(?:\*{1,2})?(?:질문\s*\d*)\s*[.:：)\-]?\s*(.+?)(?:\*{1,2})?$",
        r"^#{3,6}\s+(.+\?)$",
        r"^\*\*(.+\?)\*\*$",
    )
    for index, raw in enumerate(lines):
        line = raw.strip()
        for pattern in patterns:
            match = re.match(pattern, line, re.I)
            if match and _clean(match.group(1)) and (
                pattern.startswith(r"^(?:#{1,6}\s*)?(?:\*{1,2})?Q")
                or pattern.startswith(r"^(?:#{1,6}\s*)?(?:\*{1,2})?(?:질문")
                or faq_heading_index >= 0 and index > faq_heading_index
            ):
                starts.append((index, _clean(match.group(1))))
                break
    result: list[dict[str, Any]] = []
    for position, (start, question) in enumerate(starts):
        end = starts[position + 1][0] if position + 1 < len(starts) else len(lines)
        answer_rows: list[str] = []
        for raw in lines[start + 1:end]:
            value = raw.strip()
            if not value:
                continue
            if re.match(r"^#{1,2}\s+", value):
                break
            value = re.sub(r"^(?:A\s*\d*\s*[.:：)\-]\s*)", "", value, flags=re.I)
            # Claim IDs contain underscores. Removing Markdown underscores here
            # corrupted the ID before the deterministic evidence audit ran.
            answer_rows.append(re.sub(r"[*`]", "", value))
        annotated_answer = _clean(" ".join(answer_rows))
        answer_claim_ids = claim_ids_in_text(annotated_answer)
        answer = strip_claim_markers(annotated_answer)
        result.append({
            "faqId": stable_id("faq", question),
            "question": strip_claim_markers(question),
            "answerBlocks": [_block("paragraph", "faq", 0, text=answer, claimIds=answer_claim_ids)] if answer else [],
            "claimIds": answer_claim_ids,
            "evidenceIds": [],
        })
    return result


def _prefixed_faq_question(value: Any) -> str:
    """Return the question text for an explicit Q/질문 label."""
    text = str(value or "").strip()
    text = re.sub(r"^#{1,6}\s*", "", text)
    text = re.sub(r"^\*{1,2}|\*{1,2}$", "", text).strip()
    for pattern in (
        r"^Q\s*(?:\d+)?\s*[.:：)\-]?\s*(.+)$",
        r"^질문\s*\d*\s*[.:：)\-]?\s*(.+)$",
    ):
        match = re.match(pattern, text, re.I)
        if match and _clean(match.group(1)):
            return _clean(match.group(1))
    return ""


def parse_flattened_markdown_table(value: Any) -> tuple[list[str], list[list[str]]] | None:
    """Recover a Markdown table whose row newlines were flattened by an older renderer."""
    text = str(value or "").strip()
    if not (text.startswith("|") and text.endswith("|") and re.search(r"\|\s+\|\s*:?-{3,}", text)):
        return None
    row_texts = [row.strip().strip("|").strip() for row in re.split(r"\|\s+\|", text) if row.strip(" |")]
    rows = [[cell.strip() for cell in row.split("|")] for row in row_texts]
    if len(rows) < 3 or len(rows[0]) < 2:
        return None
    width = len(rows[0])
    if len(rows[1]) != width or not all(re.fullmatch(r":?-{3,}:?", cell.replace(" ", "")) for cell in rows[1]):
        return None
    if any(len(row) != width for row in rows[2:]):
        return None
    return rows[0], rows[2:]


def markdown_to_blocks(markdown: str, outline_plan: dict[str, Any], claim_ledger: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    sections = [dict(item) for item in outline_plan.get("sections", [])]
    by_heading = {_key(item.get("heading")): item for item in sections}
    claims = list(claim_ledger.get("claims") or [])
    lines = str(markdown or "").replace("\r\n", "\n").split("\n")
    blocks: list[dict[str, Any]] = []
    current_section = "intro"
    order = 0
    index = 0
    paragraph: list[str] = []
    list_items: list[str] = []
    faq_parent_level: int | None = None

    claims_by_id = {str(claim.get("claimId") or ""): claim for claim in claims}

    def claims_for(text: str) -> tuple[list[str], list[str]]:
        claim_ids = claim_ids_in_text(text)
        evidence_ids = sorted({
            str(eid)
            for claim_id in claim_ids
            for eid in (claims_by_id.get(claim_id) or {}).get("evidenceIds", [])
            if str(eid)
        })
        return claim_ids, evidence_ids

    def emit(block_type: str, **payload: Any) -> None:
        nonlocal order
        order += 1
        text = str(payload.get("text") or " ".join(payload.get("items") or []))
        claim_ids, evidence_ids = claims_for(text)
        if "text" in payload:
            payload["text"] = strip_claim_markers(payload["text"])
        if "items" in payload:
            payload["items"] = [strip_claim_markers(item) for item in payload["items"]]
        blocks.append(_block(block_type, current_section, order, claimIds=claim_ids, evidenceIds=evidence_ids, **payload))

    def flush() -> None:
        nonlocal paragraph, list_items
        if paragraph:
            emit("paragraph", text=_clean(" ".join(paragraph)))
            paragraph = []
        if list_items:
            emit("list", ordered=False, items=list_items)
            list_items = []

    while index < len(lines):
        raw = lines[index]
        line = raw.strip()
        if not line:
            flush(); index += 1; continue
        heading = re.match(r"^(#{1,6})\s+(.+)$", line)
        if heading:
            flush()
            text = _clean(heading.group(2))
            level = len(heading.group(1))
            if re.search(r"FAQ|자주\s*묻", text, re.I):
                current_section = "faq"
                faq_parent_level = level
            elif _prefixed_faq_question(text) or (
                faq_parent_level is not None
                and level > faq_parent_level
                and text.rstrip().endswith("?")
            ):
                # FAQ questions are represented once by the structured
                # faq_group. Do not also emit their legacy headings/answers as
                # ordinary article sections.
                current_section = "faq"
            elif re.search(r"참고\s*자료|출처|references", text, re.I):
                faq_parent_level = None
                current_section = "references"
            else:
                if faq_parent_level is not None and level <= faq_parent_level:
                    faq_parent_level = None
                section = by_heading.get(_key(text))
                if section is None:
                    section = {"sectionId": stable_id("sec", text), "heading": text, "semanticIntent": text, "requiredClaimIds": [], "requiredBlockTypes": ["paragraph"], "order": len(sections)}
                    sections.append(section)
                    by_heading[_key(text)] = section
                current_section = section["sectionId"]
                emit("heading", level=min(3, max(2, len(heading.group(1)))), text=text)
            index += 1; continue
        if _prefixed_faq_question(line):
            flush()
            current_section = "faq"
            index += 1
            continue
        flattened_table = parse_flattened_markdown_table(line)
        if flattened_table:
            flush()
            headers, flattened_rows = flattened_table
            rows = [
                [
                    {
                        "text": strip_claim_markers(cell),
                        "claimIds": claims_for(cell)[0],
                        "evidenceIds": claims_for(cell)[1],
                    }
                    for cell in cells
                ]
                for cells in flattened_rows
            ]
            emit("table", columns=[{"key": f"c{idx}", "label": label} for idx, label in enumerate(headers)], rows=rows)
            index += 1
            continue
        if line.startswith("|") and index + 1 < len(lines) and re.match(r"^\s*\|?\s*:?-{3,}(?:\s*\|\s*:?-{3,})+\s*\|?\s*$", lines[index + 1]):
            flush()
            headers = [cell.strip() for cell in line.strip("|").split("|")]
            index += 2
            rows: list[list[dict[str, Any]]] = []
            while index < len(lines) and lines[index].strip().startswith("|"):
                cells = [cell.strip() for cell in lines[index].strip().strip("|").split("|")]
                rows.append([{"text": strip_claim_markers(cell), "claimIds": claims_for(cell)[0], "evidenceIds": claims_for(cell)[1]} for cell in cells])
                index += 1
            emit("table", columns=[{"key": f"c{idx}", "label": label} for idx, label in enumerate(headers)], rows=rows)
            continue
        bullet = re.match(r"^[-*+]\s+(.+)$", line)
        if bullet:
            if paragraph: flush()
            list_items.append(_clean(bullet.group(1))); index += 1; continue
        numbered = re.match(r"^\d+[.)]\s+(.+)$", line)
        if numbered:
            if paragraph: flush()
            list_items.append(_clean(numbered.group(1))); index += 1; continue
        if line.startswith(">"):
            flush()
            quote_text = _clean(line.lstrip(">"))
            exact = next((evidence for evidence in (claim_ledger.get("evidenceItems") or []) if quote_text and quote_text in str(evidence.get("excerpt") or "")), None)
            locator = (exact or {}).get("locator") or {}
            emit("quote", text=quote_text, quoteKind="direct" if exact else "summary", sourceId=str((exact or {}).get("sourceId") or ""), locator=locator, exactVerified=bool(exact and locator))
            index += 1; continue
        if re.fullmatch(r"(?:---+|\*\*\*+|___+)", line):
            flush(); emit("separator"); index += 1; continue
        if current_section == "references" and re.search(r"https?://", line):
            flush()
            urls = re.findall(r"https?://[^\s)]+", line)
            emit("references", entries=[{"url": canonical_url(url), "sourceId": next((str(src.get("sourceId")) for src in claim_ledger.get("sources", []) if canonical_url(src.get("canonicalUrl") or src.get("url")) == canonical_url(url)), ""), "usedClaimIds": []} for url in urls])
            index += 1; continue
        paragraph.append(line); index += 1
    flush()
    return blocks, sections


def build_article_document(*, keyword: str, title: str, markdown: str, outline_plan: dict[str, Any], claim_ledger: dict[str, Any], platform: str = "common") -> dict[str, Any]:
    ledger = dict(claim_ledger)
    # Keep the research ledger intact, but remove inline source clutter from
    # the reader-facing body.  The dedicated references block below remains
    # the only public citation surface.
    raw_markdown = str(markdown or "")
    reference_split = re.split(r"(?im)^##\s*참고\s*자료\s*$", raw_markdown, maxsplit=1)
    public_body = strip_inline_source_links(reference_split[0], ledger.get("sources") or [])
    markdown = public_body + ("\n\n## 참고 자료\n" + reference_split[1] if len(reference_split) == 2 else "")
    blocks, sections = markdown_to_blocks(markdown, outline_plan, ledger)
    faq_items = parse_legacy_faq(markdown)
    claims = list(ledger.get("claims") or [])
    for item in faq_items:
        answer_text = " ".join(str(block.get("text") or "") for block in item.get("answerBlocks", []))
        item_claim_ids = list(dict.fromkeys(
            list(item.get("claimIds") or []) + claim_ids_in_text(f"{item.get('question')} {answer_text}")
        ))
        item["claimIds"] = item_claim_ids
        item["evidenceIds"] = sorted({
            str(eid)
            for claim_id in item_claim_ids
            for eid in (next((claim for claim in claims if str(claim.get("claimId") or "") == claim_id), {}) or {}).get("evidenceIds", [])
            if str(eid)
        })
    faq_block = _block("faq_group", "faq", len(blocks) + 1, items=faq_items)
    if faq_items:
        blocks = [block for block in blocks if block.get("sectionId") != "faq"] + [faq_block]
        faq_question_keys = {_key(item.get("question")) for item in faq_items}
        sections = [
            section for section in sections
            if not re.search(r"FAQ|자주\s*묻", str(section.get("heading") or ""), re.I)
            and _key(_prefixed_faq_question(section.get("heading"))) not in faq_question_keys
        ]
    used_evidence = {eid for block in blocks for eid in block.get("evidenceIds", [])}
    references: list[dict[str, Any]] = []
    for source in ledger.get("sources", []):
        source_id = str(source.get("sourceId") or "")
        url = str(source.get("canonicalUrl") or source.get("url") or "").strip()
        authority = str(source.get("authorityTier") or "").lower()
        source_type = str(source.get("sourceType") or source.get("type") or "").lower()
        official = bool(source.get("official")) or authority in {"official", "primary"} or source_type == "official"
        if not official or not public_reference_allowed(source):
            continue
        evidence_used = any(
            source_id == str(item.get("sourceId") or "")
            and str(item.get("evidenceId") or "") in used_evidence
            for item in ledger.get("evidenceItems", [])
        )
        if not evidence_used:
            continue
        claim_ids = [
            str(claim.get("claimId") or "")
            for claim in ledger.get("claims", [])
            if source_id in [str(item) for item in (claim.get("sourceIds") or [])]
        ]
        references.append({
            "sourceId": source_id,
            "url": url,
            "title": source.get("title") or url,
            "usedClaimIds": [item for item in claim_ids if item],
            "official": True,
        })
    references.sort(key=lambda item: (-len(item.get("usedClaimIds") or []), str(item.get("title") or "")))
    references = references[:3]
    if references:
        blocks.append(_block("references", "references", len(blocks) + 1, entries=references))
    document = {
        "schemaVersion": 3,
        "sourceOfTruth": "blocks",
        "documentId": stable_id("doc", keyword, title, platform),
        "platform": platform,
        "keyword": keyword,
        "title": title,
        "category": infer_public_category(keyword, title, markdown),
        "editorialMetadata": {
            "author": "잡학사전 편집팀",
            "reviewedAt": utc_now()[:10],
            "healthDisclaimer": "건강·의약품 정보는 개인 진료를 대신하지 않으며, 복용·치료 결정 전 공식 안내와 의료진 상담을 확인하세요." if infer_public_category(keyword, title, markdown) in {"건강", "의약품"} else "",
        },
        "sections": sections,
        "blocks": blocks,
        "outlinePlan": outline_plan,
        "faqGroup": faq_block if faq_items else None,
        "references": references,
        "legacyMarkdown": markdown,
        "createdAt": utc_now(),
    }
    document["revisionHash"] = revision_hash(document)
    return document


def render_document_markdown(document: dict[str, Any]) -> str:
    rows: list[str] = []
    for block in sorted(document.get("blocks", []), key=lambda item: int(item.get("order") or 0)):
        kind = block.get("type")
        if kind == "heading": rows += [f"{'#' * int(block.get('level') or 2)} {block.get('text', '')}", ""]
        elif kind == "paragraph": rows += [str(block.get("text") or ""), ""]
        elif kind == "list": rows += [f"{'1.' if block.get('ordered') else '-'} {item}" for item in block.get("items", [])] + [""]
        elif kind == "quote": rows += [f"> {block.get('text', '')}", ""]
        elif kind == "callout": rows += [f"> {block.get('text', '')}", ""]
        elif kind == "separator": rows += ["---", ""]
        elif kind == "table":
            labels = [str(column.get("label") or "") for column in block.get("columns", [])]
            rows += ["| " + " | ".join(labels) + " |", "| " + " | ".join("---" for _ in labels) + " |"]
            for cells in block.get("rows", []):
                rows.append("| " + " | ".join(str(cell.get("text") or "") for cell in cells) + " |")
            rows.append("")
        elif kind == "faq_group":
            rows += ["## 자주 묻는 질문", ""]
            for number, item in enumerate(block.get("items", []), 1):
                rows += [f"### Q{number}. {item.get('question', '')}", ""]
                for answer in item.get("answerBlocks", []):
                    rows += [str(answer.get("text") or ""), ""]
        elif kind == "references":
            rows += ["## 참고 자료", ""]
            for entry in block.get("entries", []):
                rows.append(f"- [{entry.get('title') or entry.get('url')}]({entry.get('url')})")
            rows.append("")
        elif kind == "image":
            rows += [f"![{block.get('alt', '')}]({block.get('url', '')})", ""]
    return "\n".join(rows).strip()


def repair_article_document(
    document: dict[str, Any],
    ledger: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Regenerate invalid claim blocks from ClaimSpec instead of deleting prose."""
    repaired = json.loads(json.dumps(document, ensure_ascii=False))
    issues: list[str] = []
    sections = {str(item.get("sectionId")) for item in repaired.get("sections", [])}
    claims_by_id = {
        str(item.get("claimId") or ""): item
        for item in (ledger or {}).get("claims", [])
    }
    specs_by_id = {
        str(item.get("claimId") or ""): item
        for item in (ledger or {}).get("claimSpecs", [])
    }
    cleaned_blocks: list[dict[str, Any]] = []
    for block in sorted(repaired.get("blocks", []), key=lambda item: int(item.get("order") or 0)):
        kind = str(block.get("type") or "")
        empty = kind in {"paragraph", "heading", "quote", "callout"} and not _clean(block.get("text"))
        if empty:
            issues.append("empty_block_removed"); continue
        invalid_claim_ids = [
            str(claim_id)
            for claim_id in (block.get("claimIds") or [])
            if str((claims_by_id.get(str(claim_id)) or {}).get("status") or "unsupported") != "supported"
        ]
        if invalid_claim_ids and kind in {"paragraph", "quote", "callout"}:
            grounded_rows = list(dict.fromkeys(
                (
                    f"{str((specs_by_id.get(claim_id) or {}).get('canonicalStatement') or '').strip()} "
                    f"〔C:{claim_id}〕"
                ).strip()
                for claim_id in invalid_claim_ids
                if (specs_by_id.get(claim_id) or {}).get("canonicalStatement")
            ))
            if grounded_rows:
                block["text"] = " ".join(grounded_rows)
                block["repairMode"] = "claim_spec_regeneration"
                block["claimIds"] = invalid_claim_ids
                block["evidenceIds"] = sorted({
                    str(evidence_id)
                    for claim_id in invalid_claim_ids
                    for evidence_id in (specs_by_id.get(claim_id) or {}).get("evidenceIds", [])
                    if str(evidence_id)
                })
                for claim_id in invalid_claim_ids:
                    if claim_id in claims_by_id:
                        claims_by_id[claim_id]["statement"] = block["text"]
                        claims_by_id[claim_id]["numericTokens"] = numeric_tokens(block["text"])
                        claims_by_id[claim_id]["status"] = "supported"
                        claims_by_id[claim_id]["supportRejections"] = []
                issues.append("claim_block_regenerated_from_spec")
        if kind == "image" and str(block.get("sectionId") or "") not in sections:
            block["orphan"] = True
            block["render"] = False
            issues.append("orphan_image_suppressed")
        block["order"] = len(cleaned_blocks) + 1
        cleaned_blocks.append(block)
    repaired["blocks"] = cleaned_blocks
    repaired["revisionHash"] = revision_hash(repaired)
    return repaired, issues


def audit_claim_ledger(ledger: dict[str, Any], *, domain_review_present: bool = False, topic_risk: str = "normal") -> dict[str, Any]:
    hard: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    for claim in ledger.get("claims", []):
        claim_type = str(claim.get("claimType") or "general_fact")
        status = str(claim.get("status") or "unsupported")
        if status == "contradicted":
            hard.append({"code": "unresolved_source_conflict", "claimId": claim.get("claimId")})
        elif status == "stale" and claim_type in HIGH_RISK_CLAIM_TYPES:
            hard.append({"code": "stale_time_sensitive_evidence", "claimId": claim.get("claimId")})
        elif status not in {"supported", "deprecated"} and claim_type in HIGH_RISK_CLAIM_TYPES:
            code = "numeric_claim_without_exact_supported_value" if claim.get("numericTokens") else f"{claim_type}_claim_without_evidence"
            hard.append({"code": code, "claimId": claim.get("claimId")})
        elif status not in {"supported", "deprecated"}:
            warnings.append({"code": "general_claim_without_evidence", "claimId": claim.get("claimId")})
        if claim_type == "return_forecast":
            hard.append({"code": "financial_return_prediction_present", "claimId": claim.get("claimId")})
        if claim_type in AUTHORITATIVE_REQUIRED_TYPES and status in {"supported", "partially_supported"} and not claim.get("authoritativeEvidence"):
            hard.append({"code": "authoritative_evidence_required", "claimId": claim.get("claimId")})
    domain_review_needed = topic_risk == "high" or any(claim.get("claimType") in {"diagnosis", "treatment", "dosage", "side_effect", "return_forecast", "legal_obligation", "eligibility", "policy_deadline"} for claim in ledger.get("claims", []))
    if domain_review_needed and not domain_review_present:
        warnings.append({"code": "high_risk_content_review_required"})
    used_evidence_ids = {str(eid) for claim in ledger.get("claims", []) if claim.get("status") == "supported" for eid in claim.get("evidenceIds", [])}
    evidence_by_id = {str(item.get("evidenceId")): item for item in ledger.get("evidenceItems", [])}
    used_official = sum(1 for eid in used_evidence_ids if (evidence_by_id.get(eid) or {}).get("official"))
    return {
        "hardFailures": hard,
        "warnings": warnings,
        "domainReviewRequired": domain_review_needed,
        "usedEvidenceCount": len(used_evidence_ids),
        "usedOfficialEvidenceCount": used_official,
    }


def audit_article_document(document: dict[str, Any], ledger: dict[str, Any]) -> dict[str, Any]:
    hard: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    section_ids = {str(item.get("sectionId") or "") for item in document.get("sections", [])}
    faq_group = next((item for item in document.get("blocks", []) if item.get("type") == "faq_group"), None)
    contract = document.get("outlinePlan") or {}
    if not contract.get("sections") or any(item.get("code") == "empty_outline" for item in contract.get("issues", [])):
        hard.append({"code": "empty_outline"})
    faq_items = list((faq_group or {}).get("items") or [])
    if contract.get("faqRequired") and len(faq_items) != int(contract.get("faqCount") or 0):
        hard.append({"code": "faq_count_mismatch"})
    if not contract.get("faqRequired") and faq_items:
        warnings.append({"code": "unexpected_faq"})
    normalized_questions: list[str] = []
    claims_by_id = {str(item.get("claimId")): item for item in ledger.get("claims", [])}
    for item in faq_items:
        question = _clean(item.get("question"))
        answers = [block for block in item.get("answerBlocks", []) if _clean(block.get("text"))]
        if not question or not answers:
            hard.append({"code": "faq_answer_missing", "faqId": item.get("faqId")})
        for previous in normalized_questions:
            ratio = SequenceMatcher(None, _key(previous), _key(question)).ratio()
            if _key(previous) == _key(question):
                hard.append({"code": "duplicate_faq_question", "faqId": item.get("faqId")})
            elif ratio >= 0.55 or _semantic_overlap(previous, question) >= 0.65:
                warnings.append({"code": "duplicate_faq_semantics", "faqId": item.get("faqId")})
        normalized_questions.append(question)
        high_risk = any(claims_by_id.get(str(cid), {}).get("riskLevel") == "high" for cid in item.get("claimIds", []))
        if high_risk and not item.get("evidenceIds"):
            hard.append({"code": "high_risk_faq_without_evidence", "faqId": item.get("faqId")})
    for block in document.get("blocks", []):
        if block.get("type") == "image" and str(block.get("sectionId") or "") not in section_ids:
            warnings.append({"code": "orphan_image", "blockId": block.get("blockId")})
        if block.get("type") == "quote" and block.get("quoteKind") == "direct" and not block.get("exactVerified"):
            hard.append({"code": "direct_quote_without_exact_locator", "blockId": block.get("blockId")})
        if block.get("type") == "quote" and block.get("quoteKind") == "direct" and not block.get("locator"):
            hard.append({"code": "direct_quote_without_exact_locator", "blockId": block.get("blockId")})
        if block.get("type") == "table":
            for row in block.get("rows", []):
                for cell in row:
                    if numeric_tokens(cell.get("text")) and not cell.get("evidenceIds"):
                        hard.append({"code": "table_numeric_cell_without_evidence", "blockId": block.get("blockId")})
        if block.get("type") in {"paragraph", "quote", "callout"}:
            block_text = str(block.get("text") or "")
            block_claims = [
                claims_by_id.get(str(claim_id))
                for claim_id in (block.get("claimIds") or [])
                if claims_by_id.get(str(claim_id))
            ]
            actual_numbers = set(numeric_tokens(block_text))
            allowed_numbers = {
                str(number)
                for claim in block_claims
                for number in (claim.get("allowedNumbers") or [])
            }
            if actual_numbers - allowed_numbers:
                hard.append({
                    "code": "block_numeric_value_outside_claim_spec",
                    "blockId": block.get("blockId"),
                    "values": sorted(actual_numbers - allowed_numbers),
                })
            detected_type = classify_claim(block_text)
            if detected_type in HIGH_RISK_CLAIM_TYPES and not block_claims:
                hard.append({
                    "code": "high_risk_block_without_claim_id",
                    "blockId": block.get("blockId"),
                    "claimType": detected_type,
                })
    return {"hardFailures": hard, "warnings": warnings, "faqCount": len(faq_items)}


def freshness_metadata(sources: list[dict[str, Any]], claims: list[dict[str, Any]], *, research_started_at: str = "", research_completed_at: str = "", ledger_verified_at: str = "", publish_rechecked_at: str = "") -> dict[str, Any]:
    used_source_ids = {str(source_id) for claim in claims for source_id in claim.get("sourceIds", [])}
    used = [source for source in sources if str(source.get("sourceId")) in used_source_ids]
    dated = [parse_datetime(source.get("publishedAt") or source.get("updatedAt")) for source in used]
    dated = [item for item in dated if item]
    return {
        "researchStartedAt": research_started_at,
        "researchCompletedAt": research_completed_at,
        "ledgerVerifiedAt": ledger_verified_at,
        "publishRecheckedAt": publish_rechecked_at,
        "oldestUsedEvidencePublishedAt": min(dated).isoformat() if dated else "",
        "staleUsedEvidenceCount": sum(1 for source in used if source.get("freshness") == "stale"),
        "undatedUsedEvidenceCount": sum(1 for source in used if source.get("freshness") == "undated"),
        "timeSensitiveClaimCount": sum(1 for claim in claims if claim.get("claimType") in HIGH_RISK_CLAIM_TYPES),
        "expiredClaimCount": sum(1 for claim in claims if claim.get("status") == "stale"),
    }


def seo_quality_metadata(*, keyword: str, title: str, document: dict[str, Any], ledger: dict[str, Any], primary_intent: str = "") -> dict[str, Any]:
    headings = [str(block.get("text") or "") for block in document.get("blocks", []) if block.get("type") == "heading"]
    paragraphs = [str(block.get("text") or "") for block in document.get("blocks", []) if block.get("type") == "paragraph"]
    intro = " ".join(paragraphs[:2])
    duplicate_count = 0
    for index, heading in enumerate(headings):
        duplicate_count += sum(1 for other in headings[:index] if SequenceMatcher(None, _key(heading), _key(other)).ratio() >= 0.86)
    claims = ledger.get("claims", [])
    high_risk = [claim for claim in claims if claim.get("riskLevel") == "high"]
    linked = [claim for claim in claims if claim.get("status") == "supported"]
    intent_terms = _tokens(primary_intent or keyword)
    source_urls = {
        canonical_url(source.get("canonicalUrl") or source.get("url"))
        for source in (ledger.get("sources") or [])
        if canonical_url(source.get("canonicalUrl") or source.get("url"))
    }
    inline_links: list[tuple[str, str]] = []
    dosage_sentences: list[str] = []
    for block in document.get("blocks", []):
        values = [str(block.get("text") or "")]
        values.extend(str(item.get("text") or item) if isinstance(item, dict) else str(item or "") for item in (block.get("items") or []))
        for row in (block.get("rows") or []):
            values.extend(str(cell.get("text") or cell) if isinstance(cell, dict) else str(cell or "") for cell in (row or []))
        for value in values:
            inline_links.extend((anchor, canonical_url(url)) for anchor, url in re.findall(r"\[([^\]]+)\]\((https?://[^)]+)\)", value))
            dosage_sentences.extend(
                sentence.strip() for sentence in re.split(r"(?<=[.!?다요])\s+|\n+", value)
                if re.search(r"\d+(?:\.\d+)?\s*(?:mL|mg|g|회|정|캡슐|시간|일)", sentence, re.I)
            )
    internal_links = [(anchor, url) for anchor, url in inline_links if url and url not in source_urls]
    link_scores = [_semantic_overlap(f"{keyword} {title}", anchor) for anchor, _url in internal_links]
    numeric_consistency: list[dict[str, Any]] = []
    for index, sentence in enumerate(dosage_sentences):
        numbers = set(re.findall(r"\d+(?:\.\d+)?", sentence))
        for other in dosage_sentences[:index]:
            other_numbers = set(re.findall(r"\d+(?:\.\d+)?", other))
            if numbers == other_numbers or _semantic_overlap(sentence, other) < 0.72:
                continue
            numeric_consistency.append({"left": other[:180], "right": sentence[:180]})
            break
        if len(numeric_consistency) >= 5:
            break
    return {
        "primaryIntent": primary_intent or keyword,
        "intentCoverageScore": round(_semantic_overlap(primary_intent or keyword, f"{title} {intro} {' '.join(headings)}"), 3),
        "titlePromiseAlignment": round(_semantic_overlap(title, f"{intro} {' '.join(headings)}"), 3),
        "metaDescriptionSupported": bool(linked or not claims),
        "headingSemanticDuplicationCount": duplicate_count,
        "internalLinkRelevanceScore": round(sum(link_scores) / len(link_scores), 3) if link_scores else 0.0,
        "internalLinkCount": len(internal_links),
        "citationCoverage": round(len(linked) / max(1, len(claims)), 3),
        "highRiskClaimCoverage": round(sum(1 for claim in high_risk if claim.get("status") == "supported") / max(1, len(high_risk)), 3),
        "questionHeadingCount": sum(1 for heading in headings if "?" in heading),
        "readerIntentAddressed": bool(intent_terms & _tokens(f"{title} {intro} {' '.join(headings)}")),
        "numericConsistencyIssues": numeric_consistency,
    }


def seo_quality_advisories(seo: dict[str, Any]) -> list[dict[str, Any]]:
    """Add non-blocking editorial advisories to the quality gate.

    These signals must never turn a successful evidence/image pipeline into a
    late 96% failure.  They are review cues attached to the frozen revision.
    """
    advisories: list[dict[str, Any]] = []
    if not seo.get("readerIntentAddressed"):
        advisories.append({"code": "seo_primary_intent_missing", "severity": "warning"})
    if float(seo.get("titlePromiseAlignment") or 0) < 0.12:
        advisories.append({"code": "seo_title_promise_alignment_low", "severity": "warning"})
    if int(seo.get("headingSemanticDuplicationCount") or 0) > 0:
        advisories.append({"code": "seo_heading_duplication", "severity": "warning"})
    if seo.get("numericConsistencyIssues"):
        advisories.append({
            "code": "seo_numeric_consistency_review",
            "severity": "warning",
            "count": len(seo.get("numericConsistencyIssues") or []),
        })
    return advisories


def render_platform_document(
    document: dict[str, Any],
    *,
    platform: str,
    assets: list[dict[str, Any]] | None = None,
    placements: list[dict[str, Any]] | None = None,
    tags: Iterable[Any] | None = None,
    desired_settings: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Render from structured blocks and emit verifiable postconditions."""
    platform = "tistory" if platform == "tistory" else "naver"
    desired = dict(desired_settings or {})
    assets_by_id = {str(item.get("assetId") or item.get("id") or ""): item for item in (assets or [])}
    placement_by_section: dict[str, list[dict[str, Any]]] = {}
    visible_sections = [
        item for item in (document.get("sections") or [])
        if isinstance(item, dict) and str(item.get("sectionId") or "")
    ]
    valid_section_ids = {str(item.get("sectionId") or "") for item in visible_sections}
    accepted_placements = [
        item for item in (placements or [])
        if isinstance(item, dict) and item.get("decision") not in {"exclude", "exclude_or_regenerate"}
    ]
    used_section_ids: set[str] = set()
    for index, item in enumerate(accepted_placements):
        if item.get("decision") in {"exclude", "exclude_or_regenerate"}:
            continue
        target_section_id = str(item.get("targetSectionId") or "")
        if target_section_id not in valid_section_ids and visible_sections:
            spread_index = min(
                len(visible_sections) - 1,
                max(0, round((index + 1) * len(visible_sections) / (len(accepted_placements) + 1)) - 1),
            )
            candidates = [
                visible_sections[(spread_index + offset) % len(visible_sections)]
                for offset in range(len(visible_sections))
            ]
            selected = next(
                (
                    section for section in candidates
                    if str(section.get("sectionId") or "") not in used_section_ids
                ),
                candidates[0],
            )
            target_section_id = str(selected.get("sectionId") or "")
        if target_section_id:
            used_section_ids.add(target_section_id)
            placement_by_section.setdefault(target_section_id, []).append({
                **item,
                "targetSectionId": target_section_id,
            })
    rendered_blocks: list[dict[str, Any]] = []
    image_ids: list[str] = []
    rendered_image_asset_ids: set[str] = set()
    representative_asset_id = str(desired.get("representativeAssetId") or "")
    representative_asset = assets_by_id.get(representative_asset_id)
    if representative_asset:
        representative_data = image_public_metadata(
            {**representative_asset, "section": "대표 이미지"},
            keyword=document.get("keyword") or document.get("title") or "대표 이미지",
            section="대표 이미지",
        )
        rendered_blocks.append(_block(
            "image", "", 0,
            assetId=representative_asset_id,
            url=str(representative_asset.get("url") or ""),
            localPath=str(representative_asset.get("localPath") or representative_asset.get("path") or ""),
            alt=representative_data["alt"],
            caption=representative_data["caption"],
            role="representative",
            assetRole="representative",
            isRepresentative=True,
            placement="top",
        ))
        image_ids.append(representative_asset_id)
        rendered_image_asset_ids.add(representative_asset_id)
    for block in sorted(document.get("blocks", []), key=lambda item: int(item.get("order") or 0)):
        if platform not in (block.get("platformVisibility") or ["naver", "tistory"]):
            continue
        rendered_blocks.append(dict(block))
        if block.get("type") == "heading":
            for placement in placement_by_section.get(str(block.get("sectionId") or ""), []):
                asset_id = str(placement.get("assetId") or "")
                if representative_asset and asset_id == representative_asset_id:
                    continue
                if not asset_id or asset_id in rendered_image_asset_ids:
                    continue
                asset = assets_by_id.get(asset_id)
                if not asset:
                    continue
                image_data = image_public_metadata(
                    {**asset, **placement, "section": str(block.get("text") or "")},
                    keyword=document.get("keyword") or document.get("title") or "본문 이미지",
                    section=block.get("text") or document.get("title") or "본문 이미지",
                )
                rendered_blocks.append(_block(
                    "image", str(block.get("sectionId") or ""), len(rendered_blocks) + 1,
                    assetId=asset_id,
                    url=str(asset.get("url") or ""),
                    localPath=str(asset.get("localPath") or asset.get("path") or ""),
                    alt=image_data["alt"],
                    caption=image_data["caption"],
                ))
                image_ids.append(asset_id)
                rendered_image_asset_ids.add(asset_id)
    rendered_document = {**document, "platform": platform, "blocks": rendered_blocks}
    normalized_tags = clean_public_tags(
        tags or [],
        keyword=document.get("keyword") or "",
        title=document.get("title") or "",
        limit=6,
    )
    visible_blocks = [block for block in rendered_blocks if block.get("type") != "image"]
    block_ids = [str(block.get("blockId") or "") for block in visible_blocks]
    block_type_counts = dict(Counter(str(block.get("type") or "unknown") for block in visible_blocks))
    markdown = render_document_markdown(rendered_document)
    manifest = {
        "schemaVersion": 1,
        "platform": platform,
        "revisionHash": revision_hash({**rendered_document, "tags": normalized_tags, "images": image_ids, "desiredSettings": desired}),
        "title": str(document.get("title") or ""),
        "blockCount": len(visible_blocks),
        "blockIds": block_ids,
        "blockTypeCounts": block_type_counts,
        "contentDigest": _content_hash(markdown),
        "imageAssetIds": image_ids,
        "imageCount": len(image_ids),
        "tags": normalized_tags,
        "visibility": str(desired.get("visibility") or "public"),
        "representativeAssetId": str(desired.get("representativeAssetId") or ""),
    }
    return {"document": rendered_document, "markdown": markdown, "manifest": manifest}


def verify_render_manifest(manifest: dict[str, Any], observed: dict[str, Any]) -> dict[str, Any]:
    def is_ordered_subsequence(expected: list[str], actual: list[str]) -> bool:
        """Allow renderer-only supplemental blocks without hiding omissions.

        Platform packages may append derived blocks such as a references
        heading/list after the approved canonical document.  Requiring exact
        list equality incorrectly rejects that safe superset.  Every approved
        block must still be present, once, and in the original order.
        """
        if not expected:
            return True
        cursor = iter(actual)
        return all(any(candidate == item for candidate in cursor) for item in expected)

    failures: list[str] = []
    for key in ("title", "visibility"):
        if _key(manifest.get(key)) != _key(observed.get(key)):
            failures.append(f"{key}_mismatch")
    if int(observed.get("blockCount") or 0) < int(manifest.get("blockCount") or 0):
        failures.append("content_blocks_missing")
    expected_block_ids = [str(item) for item in (manifest.get("blockIds") or []) if str(item)]
    observed_block_ids = [str(item) for item in (observed.get("blockIds") or []) if str(item)]
    if expected_block_ids and not is_ordered_subsequence(expected_block_ids, observed_block_ids):
        failures.append("content_block_identity_mismatch")
    expected_types = {str(key): int(value or 0) for key, value in (manifest.get("blockTypeCounts") or {}).items()}
    observed_types = {str(key): int(value or 0) for key, value in (observed.get("blockTypeCounts") or {}).items()}
    if expected_types and any(observed_types.get(key, 0) < value for key, value in expected_types.items()):
        failures.append("content_block_types_mismatch")
    expected_digest = str(manifest.get("contentDigest") or "")
    if expected_digest and str(observed.get("contentDigest") or "") and expected_digest != str(observed.get("contentDigest") or ""):
        failures.append("content_digest_mismatch")
    if set(manifest.get("imageAssetIds") or []) - set(observed.get("imageAssetIds") or []):
        failures.append("images_missing")
    if set(normalize_tags(manifest.get("tags") or [])) - set(normalize_tags(observed.get("tags") or [])):
        failures.append("tags_missing")
    representative = str(manifest.get("representativeAssetId") or "")
    if representative and representative != str(observed.get("representativeAssetId") or ""):
        failures.append("representative_image_mismatch")
    return {"passed": not failures, "failures": failures}


def normalize_tags(tags: Iterable[Any]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for raw in tags:
        visible = unicodedata.normalize("NFKC", str(raw or "")).strip().lstrip("#")
        identity = _key(visible)
        if visible and identity and identity not in seen:
            seen.add(identity); result.append(visible)
    return result


def compute_perceptual_hash(path: str | Path) -> str:
    """64-bit dHash using the bundled Qt image stack; SHA fallback is explicit."""
    target = str(path)
    try:
        from PyQt6.QtCore import Qt
        from PyQt6.QtGui import QImage
        image = QImage(target)
        if image.isNull():
            raise ValueError("unreadable image")
        scaled = image.convertToFormat(QImage.Format.Format_Grayscale8).scaled(9, 8, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
        bits = 0
        for y in range(8):
            for x in range(8):
                bits = (bits << 1) | int(scaled.pixelColor(x, y).value() > scaled.pixelColor(x + 1, y).value())
        return f"{bits:016x}"
    except Exception:
        try:
            return "sha:" + hashlib.sha256(Path(target).read_bytes()).hexdigest()[:16]
        except OSError:
            return ""


def perceptual_distance(left: str, right: str) -> int:
    if not left or not right or left.startswith("sha:") or right.startswith("sha:"):
        return 64
    try:
        return (int(left, 16) ^ int(right, 16)).bit_count()
    except ValueError:
        return 64


def inspect_image_asset(asset: dict[str, Any], *, vision_analyzer: Callable[[str], dict[str, Any]] | None = None, ocr_analyzer: Callable[[str], str] | None = None) -> dict[str, Any]:
    path = str(asset.get("localPath") or asset.get("path") or "")
    vision = vision_analyzer(path) if vision_analyzer and path else {}
    ocr_text = ocr_analyzer(path) if ocr_analyzer and path else str(asset.get("ocrText") or "")
    description = _clean(vision.get("description") or asset.get("actualDescription") or "")
    current_year = datetime.now(timezone.utc).year
    stale_dates = [token for token in re.findall(r"(?<!\d)(?:19|20)\d{2}(?!\d)", ocr_text) if int(token) != current_year]
    status = "inspected" if description or ocr_text else "inspection_unavailable"
    return {
        **asset,
        "actualDescription": description,
        "detectedSubjects": list(vision.get("subjects") or asset.get("detectedSubjects") or []),
        "ocrText": ocr_text,
        "visibleText": ocr_text,
        "perceptualHash": str(asset.get("perceptualHash") or (compute_perceptual_hash(path) if path else "")),
        "staleDateTokens": stale_dates,
        "actualAuditStatus": status,
        "actualAuditedAt": utc_now() if status == "inspected" else "",
    }


def residual_visible_text(asset: dict[str, Any]) -> str:
    """Return OCR text that is not explicitly allowed by the image contract."""
    residual = str(asset.get("ocrText") or asset.get("visibleText") or "").strip()
    for allowed_text in sorted(
        (str(item).strip() for item in (asset.get("allowedVisibleText") or []) if str(item).strip()),
        key=len,
        reverse=True,
    ):
        residual = re.sub(re.escape(allowed_text), "", residual, flags=re.I)
    return re.sub(r"[^0-9A-Za-z가-힣]+", "", residual)


def image_fit_score(asset: dict[str, Any], placement: dict[str, Any], section: dict[str, Any], *, adjacent_assets: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    claim_ids = set(asset.get("claimIds") or [])
    required_claim_ids = set(section.get("requiredClaimIds") or [])
    claim_score = len(claim_ids & required_claim_ids) / max(1, len(required_claim_ids)) if required_claim_ids else 1.0
    semantic = _semantic_overlap(f"{asset.get('semanticIntent')} {asset.get('actualDescription')}", f"{section.get('heading')} {section.get('semanticIntent')}")
    subject = _semantic_overlap(asset.get("subject"), section.get("semanticIntent") or section.get("heading"))
    purpose = _semantic_overlap(asset.get("scenePurpose"), section.get("semanticIntent") or section.get("heading"))
    actual = _semantic_overlap(asset.get("actualDescription"), f"{asset.get('semanticIntent')} {section.get('semanticIntent')}") if asset.get("actualDescription") else 0.0
    layout = float(placement.get("platformLayoutScore") or 0.0)
    duplicate_penalty = 0.0
    for other in adjacent_assets or []:
        if perceptual_distance(str(asset.get("perceptualHash") or ""), str(other.get("perceptualHash") or "")) <= 8:
            duplicate_penalty = max(duplicate_penalty, 0.3)
        if _semantic_overlap(
            f"{asset.get('actualDescription')} {' '.join(asset.get('semanticKeywords') or [])}",
            f"{other.get('actualDescription')} {' '.join(other.get('semanticKeywords') or [])}",
        ) >= 0.8:
            duplicate_penalty = max(duplicate_penalty, 0.25)
    verified_direct_product_asset = (
        asset.get("sourceAssetMode") == "direct_verified_product_asset"
        and asset.get("sourceAssetVerified") is True
        and str(asset.get("referenceUsage") or "") == "direct"
        and str(asset.get("productionMode") or "") == "direct_copy"
        and str(asset.get("referenceProvenance") or "").lower() in {
            "mfds", "manufacturer", "official", "operator_upload",
        }
        and bool(
            asset.get("referenceImageUrls")
            or asset.get("sourceAsset")
            or asset.get("localPath")
        )
    )
    operator_review_original = (
        asset.get("sourceAssetMode") == "reference_asset"
        and asset.get("sourceAssetVerified") is True
        and str(asset.get("referenceUsage") or "") == "direct"
        and str(asset.get("productionMode") or "") == "direct_copy"
        and str(asset.get("referenceProvenance") or "") == "operator_review_photo"
        and asset.get("approved") is True
        and bool(asset.get("sourceAsset") or asset.get("sourceAssetFile") or asset.get("localPath"))
    )
    # A byte-for-byte official/MFDS/operator asset is identity-verified by its
    # provenance contract, not by asking a vision model to describe it again.
    # Generated/context assets still require the normal visual inspection.
    inspected = asset.get("actualAuditStatus") == "inspected" or verified_direct_product_asset or operator_review_original
    topic_fit_available = inspected and (
        asset.get("topicFitScore") not in (None, "") or verified_direct_product_asset or operator_review_original
    )
    try:
        topic_fit = (
            max(0.0, min(1.0, float(asset.get("topicFitScore"))))
            if asset.get("topicFitScore") not in (None, "")
            else (0.9 if verified_direct_product_asset or operator_review_original else max(semantic, actual))
        )
    except (TypeError, ValueError):
        topic_fit = 0.0
    score = 0.25 * claim_score + 0.20 * semantic + 0.10 * subject + 0.10 * purpose + 0.10 * actual + 0.05 * layout + 0.20 * topic_fit - duplicate_penalty
    if (
        operator_review_original
        and str(asset.get("sectionId") or "") == str(placement.get("targetSectionId") or "")
    ):
        # The operator explicitly selected and ordered this owned source photo
        # for the bound section. Preserve that human decision without paying
        # a vision model to second-guess or redraw the original pixels.
        score = max(score, 0.95)
    hard_conflicts: list[str] = []
    manual_holds: list[str] = []
    if asset.get("staleDateTokens"):
        hard_conflicts.append("visible_stale_date")
    if asset.get("crossArticleDuplicate"):
        hard_conflicts.append("cross_article_perceptual_duplicate")
    if asset.get("crossArticleSemanticDuplicate"):
        manual_holds.append("cross_article_semantic_duplicate")
    if asset.get("visualDefects"):
        manual_holds.append("visual_defect_detected")
    if topic_fit_available and topic_fit < 0.65:
        manual_holds.append("actual_topic_fit_below_threshold")
    if asset.get("textFree") and residual_visible_text(asset):
        manual_holds.append("visible_text_in_text_free_asset")
    if asset.get("mustNotImply") and any(_key(term) in _key(asset.get("actualDescription")) for term in asset.get("mustNotImply", [])):
        hard_conflicts.append("forbidden_implication")
    if not inspected:
        manual_holds.append("actual_image_not_inspected")
    manifest_approved_binding = (
        bool(str(asset.get("manifestSlotId") or "").strip())
        and bool(str(asset.get("manifestRevisionId") or "").strip())
        and str(asset.get("placementStatus") or "") in {"ready", "bound"}
        and str(asset.get("assetDecision") or "") == "reuse"
        and asset.get("requiresRegeneration") is not True
        and inspected
        and topic_fit >= 0.75
    )
    # ImageManifest is the single approval boundary. Recomputing a weaker
    # literal-heading score in the renderer used to discard an already audited
    # Naver body asset, while Tistory kept the same byte-for-byte asset. Hard
    # conflicts, duplicate penalties, and explicit review findings still win.
    if (
        manifest_approved_binding
        and not hard_conflicts
        and not manual_holds
        and duplicate_penalty == 0.0
    ):
        score = max(score, 0.80)
    # Naver and Tistory intentionally rewrite their headings independently.
    # A vision-inspected image can therefore remain strongly relevant to the
    # article while literal overlap with the rewritten target heading is low.
    # When the contract has explicitly remapped such an image, trust the
    # article-level vision score instead of dropping the asset from the editor
    # package. Hard conflicts and manual inspection findings still win.
    if (
        placement.get("platformRewriteRemapped")
        and inspected
        and topic_fit_available
        and topic_fit >= 0.75
        and not hard_conflicts
        and not manual_holds
        and duplicate_penalty == 0.0
    ):
        score = max(score, 0.80)
    if hard_conflicts:
        decision = "exclude"
    elif manual_holds:
        decision = "manual_review"
    elif score >= 0.80:
        decision = "reuse"
    elif score >= 0.65:
        decision = "crop_or_regenerate_once"
    else:
        decision = "exclude_or_regenerate"
    return {"fitScore": round(max(0.0, min(1.0, score)), 3), "decision": decision, "hardConflicts": hard_conflicts, "manualHolds": manual_holds}


def audit_images(assets: list[dict[str, Any]], placements: list[dict[str, Any]], sections: list[dict[str, Any]], *, representative_asset_id: str = "", require_representative: bool = False) -> dict[str, Any]:
    by_id = {str(asset.get("assetId") or asset.get("id") or ""): asset for asset in assets}
    by_section = {str(section.get("sectionId") or section.get("id") or ""): section for section in sections}
    hard: list[dict[str, Any]] = []
    holds: list[dict[str, Any]] = []
    decisions: list[dict[str, Any]] = []
    previous: list[dict[str, Any]] = []
    for placement in placements:
        asset = by_id.get(str(placement.get("assetId") or ""), {})
        section = by_section.get(str(placement.get("targetSectionId") or ""))
        if not asset or not section:
            holds.append({"code": "orphan_image_placement", "assetId": placement.get("assetId")}); continue
        decision = image_fit_score(asset, placement, section, adjacent_assets=previous[-1:])
        decisions.append({**placement, **decision})
        if decision["hardConflicts"]:
            hard.extend({"code": code, "assetId": placement.get("assetId")} for code in decision["hardConflicts"])
        if decision.get("manualHolds"):
            holds.extend({"code": code, "assetId": placement.get("assetId")} for code in decision["manualHolds"])
        elif decision["fitScore"] < 0.80:
            holds.append({"code": "image_fit_below_reuse_threshold", "assetId": placement.get("assetId"), "score": decision["fitScore"]})
        previous.append(asset)
    if representative_asset_id:
        representative = by_id.get(representative_asset_id)
        if not representative:
            hard.append({"code": "representative_image_missing_asset"})
        else:
            try:
                product_reference_match = float(representative.get("productReferenceMatchScore") or 0)
            except (TypeError, ValueError):
                product_reference_match = 0.0
            verified_product_composite = (
                representative.get("sourceAssetMode") == "direct_verified_product_asset"
                and representative.get("sourceAssetVerified") is True
                and representative.get("productionMode") == "deterministic_composite"
                and bool(str(representative.get("sourceAsset") or "").strip())
                and bool(str(representative.get("referenceProvenance") or "").strip())
                and representative.get("approved") is True
                and representative.get("actualAuditStatus") == "inspected"
            )
            verified_reference_scene = (
                representative.get("sourceAssetMode") == "reference_asset"
                and representative.get("sourceAssetVerified") is True
                and representative.get("referenceMode") == "verified_reference_scene"
                and representative.get("referenceUsage") == "reference"
                and representative.get("productionMode") == "reference_guided_scene"
                and bool(representative.get("referenceImageUrls") or representative.get("sourceAssetFile"))
                and bool(str(representative.get("referenceProvenance") or "").strip())
                and representative.get("referenceApplied") is True
                and representative.get("productReferenceAuditStatus") == "inspected"
                and product_reference_match >= 0.72
                and representative.get("productReferenceIdentityMismatch") is not True
                and representative.get("productReferencePastedCardVisible") is not True
                and representative.get("approved") is True
                and representative.get("actualAuditStatus") == "inspected"
            )
            if not (verified_product_composite or verified_reference_scene) and (
                representative.get("referenceUsage") == "direct"
                or representative.get("referenceUsage") == "reference"
                or representative.get("provider") == "MFDS official source"
                or representative.get("sourceAssetRequired") is True
            ):
                hard.append({"code": "representative_image_must_be_generated_cover", "assetId": representative_asset_id})
            if representative.get("status") != "approved" and representative.get("approved") is not True:
                holds.append({"code": "representative_image_requires_approval", "assetId": representative_asset_id})
            if representative.get("actualAuditStatus") != "inspected":
                holds.append({"code": "representative_image_not_inspected", "assetId": representative_asset_id})
    elif require_representative:
        holds.append({"code": "representative_image_missing"})
    return {"hardFailures": hard, "manualHolds": holds, "placements": decisions}


def build_image_contract(draft: dict[str, Any], sections: list[dict[str, Any]], *, platform: str) -> dict[str, Any]:
    """Normalize generated assets and bind them to stable section IDs."""
    assets: list[dict[str, Any]] = []
    placements: list[dict[str, Any]] = []
    generated_images = [item for item in (draft.get("generatedImages") or []) if isinstance(item, dict)]
    section_rows = [
        section for section in sections
        if isinstance(section, dict) and str(section.get("sectionId") or "").strip()
        and not is_auxiliary_section_heading(section.get("heading"))
    ]
    ordered_section_ids = [str(section.get("sectionId") or "") for section in section_rows]
    section_ids = set(ordered_section_ids)
    used_target_ids: set[str] = set()
    body_total = sum(
        1 for item in generated_images
        if str(item.get("status") or "").strip().lower() not in {
            "failed", "error", "rejected", "rejected_after_pixel_audit", "cancelled", "canceled",
        }
        and not (
            str(item.get("role") or item.get("assetRole") or "") == "representative"
            or item.get("isRepresentative") is True
        )
    )
    body_index = 0
    for index, raw in enumerate(generated_images):
        if not isinstance(raw, dict):
            continue
        status = str(raw.get("status") or "").strip().lower()
        # Failed generations must never become durable placeholder assets.
        if status in {
            "failed", "error", "rejected", "rejected_after_pixel_audit",
            "cancelled", "canceled",
        }:
            continue
        asset_id = str(raw.get("assetId") or raw.get("id") or stable_id("img", draft.get("id"), index, raw.get("url"), raw.get("file")))
        is_representative = str(raw.get("role") or raw.get("assetRole") or "") == "representative" or raw.get("isRepresentative") is True
        semantic_intent = _clean(" ".join(
            str(raw.get(key) or "")
            for key in ("semanticIntent", "section", "alt", "actualDescription", "scenePurpose", "prompt")
        ))
        target_id = "" if is_representative else str(raw.get("sectionId") or "")
        source_section_id = "" if is_representative else str(raw.get("sourceSectionId") or target_id)
        platform_rewrite_remapped = bool(raw.get("platformRewriteRemapped"))
        if not is_representative and ordered_section_ids:
            needs_remap = target_id not in section_ids or (
                target_id in used_target_ids and len(used_target_ids) < len(ordered_section_ids)
            )
            if needs_remap:
                candidates = [section for section in section_rows if str(section.get("sectionId") or "") not in used_target_ids]
                candidates = candidates or section_rows
                asset_tokens = _tokens(semantic_intent)
                scored = []
                for section_index, section in enumerate(candidates):
                    section_text = " ".join(
                        str(section.get(key) or "")
                        for key in ("heading", "semanticIntent", "purpose", "summary")
                    )
                    section_tokens = _tokens(section_text)
                    overlap = len(asset_tokens & section_tokens)
                    union = len(asset_tokens | section_tokens) or 1
                    scored.append((overlap / union, -section_index, str(section.get("sectionId") or "")))
                best_score, _position, best_id = max(scored, default=(0.0, 0, ""))
                if best_score <= 0 and candidates:
                    preferred_index = (
                        round(body_index * (len(ordered_section_ids) - 1) / max(1, body_total - 1))
                        if body_total > 1 else 0
                    )
                    preferred_id = ordered_section_ids[preferred_index]
                    best_id = (
                        preferred_id
                        if any(str(section.get("sectionId") or "") == preferred_id for section in candidates)
                        else str(candidates[0].get("sectionId") or "")
                    )
                target_id = best_id
                platform_rewrite_remapped = True
            if target_id:
                used_target_ids.add(target_id)
            body_index += 1
        normalized = inspect_image_asset({
            **raw,
            "assetId": asset_id,
            "isRepresentative": is_representative,
            "assetRole": "representative" if is_representative else raw.get("assetRole") or "common-topic-image",
            "role": "representative" if is_representative else raw.get("role") or "",
            "semanticIntent": semantic_intent,
            "subject": raw.get("subject") or raw.get("visualSubjects") or raw.get("alt") or "",
            "scenePurpose": raw.get("scenePurpose") or raw.get("role") or "section_explanation",
            "status": raw.get("status") or ("approved" if raw.get("approved") else "generated"),
            "sectionId": target_id,
            "sourceSectionId": source_section_id,
            "platformRewriteRemapped": platform_rewrite_remapped,
        })
        assets.append(normalized)
        if not is_representative:
            placements.append({
                "assetId": asset_id,
                "targetSectionId": target_id,
                "sourceSectionId": source_section_id,
                "platformRewriteRemapped": platform_rewrite_remapped,
                "afterBlockId": str(raw.get("afterBlockId") or ""),
                "platformLayoutScore": float(raw.get("platformLayoutScore") or 0.0),
                "caption": str(raw.get("caption") or ""),
                "alt": str(raw.get("alt") or ""),
            })
    representative_id = str(draft.get("representativeAssetId") or "")
    if not representative_id:
        representative_id = next(
            (str(item.get("assetId") or "") for item in assets if item.get("isRepresentative") is True or str(item.get("assetRole") or item.get("role") or "") == "representative"),
            "",
        )
    audit = audit_images(
        assets,
        placements,
        sections,
        representative_asset_id=representative_id,
        require_representative=bool(assets),
    )
    return {"assets": assets, "placements": audit.get("placements") or placements, "representativeAssetId": representative_id, "audit": audit}


def revision_hash(value: dict[str, Any]) -> str:
    relevant = {key: value.get(key) for key in ("title", "blocks", "tags", "images", "imagePlacements", "platform", "desiredSettings") if key in value}
    return _content_hash(json.dumps(relevant or value, ensure_ascii=False, sort_keys=True, default=str))


def revision_image_projection(assets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep only image facts that can change the approved publication.

    Audit timestamps, retry diagnostics and cross-article match lists are
    operational metadata.  Including them in the revision hash invalidates a
    human approval merely because the app restarted or re-ran the same audit.
    """
    fields = (
        "assetId", "conceptId", "localPath", "path", "url", "perceptualHash",
        "semanticIntent", "actualDescription", "ocrText", "visibleText", "allowedVisibleText",
        "topicFitScore", "status", "caption", "alt",
    )
    return [
        {field: asset.get(field) for field in fields if field in asset}
        for asset in assets if isinstance(asset, dict)
    ]


def revision_placement_projection(placements: list[dict[str, Any]]) -> list[dict[str, Any]]:
    fields = ("assetId", "targetSectionId", "afterBlockId", "caption", "alt")
    return [
        {field: placement.get(field) for field in fields if field in placement}
        for placement in placements if isinstance(placement, dict)
    ]


def invalidate_review_on_change(review: dict[str, Any] | None, current_revision_hash: str) -> dict[str, Any]:
    current = dict(review or {})
    approved_hash = str(current.get("approvedRevisionHash") or current.get("approved_revision_hash") or "")
    if approved_hash:
        current["approvedRevisionHash"] = approved_hash
    if current.get("decision") == "approved" and approved_hash != current_revision_hash:
        current.update({"decision": "invalidated", "invalidatedAt": utc_now(), "reason": "revision_changed"})
    return current


def quality_state(*, hard_failures: list[Any], manual_holds: list[Any], review: dict[str, Any] | None, revision_hash_value: str) -> dict[str, Any]:
    def collapse(items: list[Any]) -> list[Any]:
        grouped: dict[tuple[str, str, str], Any] = {}
        for item in items:
            if not isinstance(item, dict):
                grouped.setdefault((str(item), "", ""), item)
                continue
            key = (
                str(item.get("code") or item.get("message") or "확인 필요"),
                str(item.get("scope") or ""),
                str(item.get("assetId") or ""),
            )
            if key not in grouped:
                grouped[key] = {**item, "count": 1}
            else:
                grouped[key]["count"] = int(grouped[key].get("count") or 1) + 1
        return list(grouped.values())

    hard_failures = collapse(hard_failures)
    manual_holds = collapse(manual_holds)
    review = invalidate_review_on_change(review, revision_hash_value)
    if hard_failures:
        state = "hard_block"
    elif manual_holds:
        state = "manual_hold"
    elif review.get("decision") != "approved" or review.get("approvedRevisionHash") != revision_hash_value:
        state = "pass_unapproved"
    else:
        state = "publish_ready"
    return {
        "state": state,
        "autoPublishEligible": state == "publish_ready",
        "hardFailures": hard_failures,
        "manualHolds": manual_holds,
        "review": review,
        "revisionHash": revision_hash_value,
    }


def build_pipeline_bundle(draft: dict[str, Any], *, platform: str = "common", domain_review_present: bool = False, human_review: dict[str, Any] | None = None) -> dict[str, Any]:
    keyword = str(draft.get("keyword") or "")
    catalog = (
        dict(draft.get("evidenceCatalog"))
        if isinstance(draft.get("evidenceCatalog"), dict)
        else build_evidence_catalog(list(draft.get("sources") or []))
    )
    sources = list(catalog.get("sources") or [])
    evidence = list(catalog.get("evidenceItems") or [])
    claim_specs = (
        list(draft.get("claimSpecs") or [])
        if isinstance(draft.get("claimSpecs"), list)
        else build_claim_specs(catalog)
    )
    annotated_content = str(draft.get("annotatedContent") or draft.get("content") or "")
    ledger = compile_claim_ledger(
        annotated_content,
        catalog,
        claim_specs,
        keyword=keyword,
    )
    plan = draft.get("articlePlan") if isinstance(draft.get("articlePlan"), dict) else {}
    faq_contract_present = "faqCount" in plan
    faq_count = int(plan.get("faqCount") or 0) if faq_contract_present else len(parse_legacy_faq(str(draft.get("content") or "")))
    outline_plan = build_outline_plan(
        draft.get("outline") or [], keyword=keyword,
        faq_required=faq_count > 0,
        faq_count=faq_count,
        references_required=bool(evidence),
    )
    document = build_article_document(
        keyword=keyword,
        title=str(draft.get("title") or ""),
        markdown=annotated_content,
        outline_plan=outline_plan,
        claim_ledger=ledger,
        platform="canonical",
    )
    document, repair_issues = repair_article_document(document, ledger)
    topic_risk = infer_topic_risk(keyword, draft.get("content"), draft.get("topicRisk"))
    active_review = human_review or draft.get("humanReview") or {}
    review_types = set(active_review.get("reviewTypes") or active_review.get("review_types") or [])
    domain_review_present = bool(domain_review_present or {"domain", "medical", "financial", "legal"} & review_types)
    claim_audit = audit_claim_ledger(ledger, domain_review_present=domain_review_present, topic_risk=topic_risk)
    document_audit = audit_article_document(document, ledger)
    image_contract = build_image_contract(draft, document.get("sections", []), platform=platform)
    image_audit = image_contract["audit"]
    hard = list(claim_audit["hardFailures"]) + list(document_audit["hardFailures"]) + list(image_audit.get("hardFailures") or [])
    holds = list(claim_audit["warnings"]) + list(document_audit["warnings"]) + list(image_audit.get("manualHolds") or []) + [{"code": code} for code in repair_issues]
    # A hold is intentionally different from a hard failure: it may be
    # resolved by a reviewer who inspected the exact revision.  Keep this
    # resolution explicit and review-type scoped so a generic approval can
    # never waive medical/evidence or visual checks by accident.
    if active_review.get("decision") == "approved":
        resolvable_by_type = {
            "visual": {
                "image_content_inspection_unavailable",
                "representative_image_not_inspected",
                "representative_image_requires_approval",
                "actual_image_not_inspected",
                "image_fit_below_reuse_threshold",
                "image_requires_human_visual_review",
            },
            "domain": {
                "domain_review_required",
                "high_risk_domain_review_required",
            },
            "medical": {
                "domain_review_required",
                "high_risk_domain_review_required",
            },
            "financial": {
                "domain_review_required",
                "high_risk_domain_review_required",
            },
            "legal": {
                "domain_review_required",
                "high_risk_domain_review_required",
            },
            "editorial": {
                "semantic_duplicate_heading",
                "faq_intent_overlap_high",
                "first_three_section_sequence_same",
                "platform_body_similarity_high",
                "general_claim_without_evidence",
                "high_risk_content_review_required",
            },
        }
        resolved_codes = set().union(*(resolvable_by_type.get(name, set()) for name in review_types))
        holds = [item for item in holds if str((item or {}).get("code") if isinstance(item, dict) else item) not in resolved_codes]
    normalized_tags = clean_public_tags(
        draft.get("tags") or [],
        keyword=keyword,
        title=str(draft.get("title") or ""),
        limit=6,
    )
    rev = revision_hash({
        **document,
        "tags": normalized_tags,
        "images": revision_image_projection(image_contract["assets"]),
        "imagePlacements": revision_placement_projection(image_contract["placements"]),
        "platform": platform,
        "desiredSettings": draft.get("desiredSettings") or {},
    })
    freshness = freshness_metadata(sources, ledger.get("claims", []), research_started_at=str(draft.get("researchStartedAt") or ""), research_completed_at=str(draft.get("researchCompletedAt") or draft.get("createdAt") or ""), ledger_verified_at=utc_now())
    seo = seo_quality_metadata(keyword=keyword, title=str(draft.get("title") or ""), document=document, ledger=ledger, primary_intent=str(draft.get("intent") or keyword))
    seo["advisories"] = seo_quality_advisories(seo)
    gate = quality_state(hard_failures=hard, manual_holds=holds, review=active_review, revision_hash_value=rev)
    gate["advisories"] = list(seo["advisories"])
    return {
        "schemaVersion": 4,
        "evidenceCatalog": catalog,
        "claimSpecs": claim_specs,
        "sourceRecords": sources,
        "evidenceItems": evidence,
        "claimLedger": ledger,
        "outlinePlan": outline_plan,
        "document": document,
        "freshnessAudit": freshness,
        "seoAudit": seo,
        "claimAudit": claim_audit,
        "documentAudit": document_audit,
        "qualityGateV2": gate,
        "revisionHash": rev,
        "topicRisk": topic_risk,
        "platformContract": {
            "platform": platform,
            "mode": "canonical_ir_renderer_only",
            "canonicalDocumentId": str(document.get("documentId") or ""),
        },
        "tags": normalized_tags,
        "imageAssets": image_contract["assets"],
        "imagePlacements": image_contract["placements"],
        "representativeAssetId": image_contract["representativeAssetId"],
        "imageAudit": image_audit,
    }
