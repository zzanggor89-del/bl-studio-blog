from __future__ import annotations

import html
import json
import os
import re
from datetime import datetime
from typing import Any
from urllib.parse import urlencode
from urllib.request import Request, urlopen


EASY_DRUG_ENDPOINT = "https://apis.data.go.kr/1471000/DrbEasyDrugInfoService/getDrbEasyDrugList"
PERMIT_BASE = "https://apis.data.go.kr/1471000/DrugPrdtPrmsnInfoService07"
EASY_DRUG_DATASET_URL = "https://www.data.go.kr/data/15075057/openapi.do"
PERMIT_DATASET_URL = "https://www.data.go.kr/data/15095677/openapi.do"

DOSAGE_FORMS = (
    "크림", "연고", "겔", "젤", "정제", "캡슐", "시럽", "현탁액", "점안액", "점이액",
    "주사", "패치", "스프레이", "로션", "액", "정", "산", "과립", "좌제",
)
DRUG_TERMS = (
    "의약품", "일반약", "전문의약품", "약품", "복용", "복용법", "투약", "용법", "용량", "부작용",
    "상호작용", "주성분", "허가사항",
)

# These terms describe products whose ``크림``/``액`` fragments are not dosage
# forms.  Check this context before the weak dosage-form heuristic so
# ``선크림`` cannot be routed to the MFDS medicine pipeline merely because it
# contains the substring ``크림``. Explicit medicine wording still wins.
NON_DRUG_PRODUCT_TERMS = (
    "선크림", "선스크린", "썬크림", "썬스크린", "자외선 차단제", "자외선차단제",
    "spf", "pa++", "화장품", "스킨케어", "메이크업", "클렌저", "클렌징", "세안", "이지워시",
    "핸드크림", "아이크림", "수분크림", "보습크림", "바디크림", "페이셜크림",
    "바디로션", "페이스로션", "선로션", "에센스", "세럼", "토너", "샴푸", "린스",
    "헤어", "네일", "세탁", "세정제", "살균제", "방향제",
)
EXPLICIT_DRUG_TERMS = (
    "의약품", "일반약", "전문의약품", "약품", "복용", "복용법", "투약", "용법", "용량", "허가사항",
)
UNAMBIGUOUS_DRUG_FORMS = (
    "정제", "캡슐", "시럽", "현탁액", "점안액", "점이액", "주사", "과립", "좌제",
)
COMMON_NON_DRUG_JEONG_WORDS = (
    "일정", "결정", "과정", "설정", "측정", "조정", "예정", "행정", "감정", "인정",
    "규정", "재정", "가정", "교정", "추정", "선정", "확정", "판정", "사정",
)

EZN6_EVE_PRODUCT = "이지엔6이브연질캡슐"
EZN6_PRO_PRODUCT = "이지엔6프로연질캡슐"
TYLENOL_TABLET_PRODUCT = "타이레놀정500"
TYLENOL_ER_PRODUCT = "타이레놀8시간이알서방정"
TYLENOL_CHILD_SUSPENSION_PRODUCT = "어린이타이레놀현탁액"
TYLENOL_COLD_PRODUCT = "타이레놀콜드-에스정"
TYLENOL_WOMEN_PRODUCT = "우먼스타이레놀정"


def _known_product_alias_queries(keyword: str) -> list[str]:
    """Expand reader-facing brand aliases into exact MFDS product queries."""
    compact = re.sub(r"[^0-9a-z가-힣]", "", str(keyword or "").casefold())
    compact = compact.replace("이지엔식스", "이지엔6")
    if "이지엔6" in compact:
        queries: list[str] = []
        if "이브" in compact:
            queries.append(EZN6_EVE_PRODUCT)
        if "프로" in compact:
            queries.append(EZN6_PRO_PRODUCT)
        return queries or [EZN6_EVE_PRODUCT, EZN6_PRO_PRODUCT]
    if "타이레놀" not in compact:
        return []
    if any(term in compact for term in ("제형", "함량", "종류", "제품군")):
        return [
            TYLENOL_TABLET_PRODUCT,
            TYLENOL_CHILD_SUSPENSION_PRODUCT,
            TYLENOL_ER_PRODUCT,
        ]
    if any(term in compact for term in ("어린이", "소아", "현탁", "시럽", "160")):
        return [TYLENOL_CHILD_SUSPENSION_PRODUCT]
    if any(term in compact for term in ("8시간", "이알", "서방")):
        return [TYLENOL_ER_PRODUCT]
    if "콜드" in compact:
        return [TYLENOL_COLD_PRODUCT]
    if any(term in compact for term in ("우먼", "여성", "생리")):
        return [TYLENOL_WOMEN_PRODUCT]
    return [TYLENOL_TABLET_PRODUCT]


def is_known_drug_alias(keyword: str) -> bool:
    return bool(_known_product_alias_queries(keyword))


def _service_key() -> str:
    return (
        os.environ.get("DATA_GO_KR_SERVICE_KEY")
        or os.environ.get("BLOGFLOW_DATA_GO_KR_SERVICE_KEY")
        or ""
    ).strip()


def configured() -> bool:
    return bool(_service_key())


def _dosage_form_candidates(text: str) -> set[str]:
    tokens = re.findall(r"[0-9a-z가-힣+]+", text)
    matches: set[str] = set()
    for token in tokens:
        for form in sorted(DOSAGE_FORMS, key=len, reverse=True):
            if token == form:
                matches.add(form)
                break
            if not token.endswith(form):
                continue
            prefix = token[:-len(form)]
            if len(prefix) < 2:
                continue
            if form == "정" and any(token.endswith(word) for word in COMMON_NON_DRUG_JEONG_WORDS):
                continue
            matches.add(form)
            break
    return matches


def _contains_drug_term(text: str, term: str) -> bool:
    # ``용법`` is a suffix of the ordinary word ``사용법``. Treat these short
    # regulatory terms as words, while longer terms can safely match phrases.
    if term in {"용법", "용량"}:
        return term in re.findall(r"[0-9a-z가-힣]+", text)
    return term in text


def classify_drug_topic(keyword: str) -> str:
    """Classify text as a confirmed drug topic, a candidate, or non-drug.

    Dosage-form words shared with cosmetics and household products are only
    candidates. They may be looked up in MFDS, but they must not trigger a
    medicine-only evidence blocker unless official drug identity is found.
    """
    text = re.sub(r"\s+", " ", str(keyword or "")).strip().lower()
    if not text:
        return "other"
    if _known_product_alias_queries(text):
        return "drug"
    if any(_contains_drug_term(text, term) for term in EXPLICIT_DRUG_TERMS):
        return "drug"
    if any(term in text for term in NON_DRUG_PRODUCT_TERMS):
        return "non_drug"
    if any(_contains_drug_term(text, term) for term in DRUG_TERMS):
        return "drug"
    forms = _dosage_form_candidates(text)
    if forms.intersection(UNAMBIGUOUS_DRUG_FORMS) or "정" in forms:
        return "drug"
    if forms:
        return "candidate"
    return "other"


def may_be_drug_topic(keyword: str) -> bool:
    return classify_drug_topic(keyword) in {"drug", "candidate"}


def looks_like_drug_topic(keyword: str) -> bool:
    return classify_drug_topic(keyword) == "drug"


def _clean(value: Any, limit: int = 2400) -> str:
    raw = re.sub(
        r"<!\[CDATA\[(.*?)\]\]>",
        r" \1 ",
        str(value or ""),
        flags=re.DOTALL | re.IGNORECASE,
    )
    text = html.unescape(re.sub(r"<[^>]+>", " ", raw))
    return re.sub(r"\s+", " ", text).strip()[:limit]


def _normalized_row(row: dict[str, Any]) -> dict[str, Any]:
    return {str(key).lower(): value for key, value in row.items()}


def _dosage_form(name: str) -> str:
    compact = re.sub(r"\s+", "", str(name or ""))
    # Product names commonly append strength and an ingredient in parentheses,
    # for example ``로섹스겔0.75%(메트로니다졸)``.  Requiring the entire name to
    # end with the dosage form silently discarded that approved form.
    match = re.search(
        rf"({'|'.join(re.escape(form) for form in sorted(DOSAGE_FORMS, key=len, reverse=True))})"
        r"(?=\d|mg|밀리그램|%|\(|$)",
        compact,
        flags=re.IGNORECASE,
    )
    return match.group(1) if match else ""


def _first_url(row: dict[str, Any], *keys: str) -> str:
    for key in keys:
        value = str(row.get(key.lower()) or row.get(key) or "").strip()
        lowered = value.lower()
        if lowered.startswith(("https://", "http://")):
            scheme, remainder = value.split("://", 1)
            return f"{scheme.lower()}://{remainder}"
    return ""


def _official_item_detail_url(item_seq: Any) -> str:
    """Return the MFDS detail page that may contain packaging imagery.

    Some MFDS API records expose an empty product-image field even though the
    corresponding official detail page embeds a ``포장/용기정보`` image. Keep
    that page as a secondary, trusted reference instead of falling back to a
    guessed product package or an unaudited search-result image.
    """
    seq = re.sub(r"[^0-9A-Za-z_-]", "", str(item_seq or "")).strip()
    return f"https://nedrug.mfds.go.kr/pbp/CCBBB01/getItemDetail?itemSeq={seq}" if seq else ""


def _items(payload: Any) -> list[dict[str, Any]]:
    if not isinstance(payload, dict):
        return []
    body = payload.get("body") or (payload.get("response") or {}).get("body") or {}
    raw = body.get("items") if isinstance(body, dict) else None
    if isinstance(raw, dict):
        raw = raw.get("item") or raw.get("items") or []
    if isinstance(raw, dict):
        raw = [raw]
    return [_normalized_row(item) for item in (raw or []) if isinstance(item, dict)]


def _get_json(endpoint: str, params: dict[str, Any], timeout: int = 14) -> dict[str, Any]:
    key = _service_key()
    if not key:
        return {}
    query = urlencode({"serviceKey": key, "type": "json", "pageNo": 1, "numOfRows": 10, **params})
    request = Request(
        f"{endpoint}?{query}",
        headers={"User-Agent": "BLStudio/1.8 (official-evidence-collector)", "Accept": "application/json"},
    )
    with urlopen(request, timeout=timeout) as response:
        raw = response.read().decode("utf-8-sig", errors="replace")
    return json.loads(raw)


def _query_candidates(keyword: str) -> list[str]:
    text = re.sub(r"\s+", " ", str(keyword or "")).strip()
    candidates: list[str] = list(_known_product_alias_queries(text))
    for form in sorted(DOSAGE_FORMS, key=len, reverse=True):
        match = re.search(rf"([가-힣A-Za-z0-9][가-힣A-Za-z0-9+\-\.\s]{{1,35}}?\s*{re.escape(form)})(?:\s|,|\?|$)", text)
        if match:
            candidates.append(match.group(1).strip())
            break
    context_match = re.search(
        r"\s+(?:복용량|복용(?:\s*(?:전|후|법))?|투약|용법|용량|효능|효과|부작용|"
        r"사용법|바르는\s*법|가격|후기|주의사항|성분|허가사항)(?:\s|$)",
        text,
    )
    if context_match:
        trimmed = text[:context_match.start()].strip()
        candidates.append(trimmed)
    else:
        trimmed = re.split(r"[,?:|/]", text, maxsplit=1)[0].strip()
        trimmed = re.sub(
            r"\s+(효능|효과|부작용|사용법|복용량|복용(?:\s*(?:전|후|법))?|바르는\s*법|"
            r"가격|후기|주의사항|성분|허가사항)(?:\s|$).*$",
            "",
            trimmed,
        ).strip()
        candidates.extend([trimmed, text])
    result: list[str] = []
    for item in candidates:
        item = re.sub(r"\s+", " ", item).strip(" -–—")
        compact = item.replace(" ", "")
        for candidate in (compact, item):
            if len(candidate) >= 2 and candidate not in result:
                result.append(candidate)
    return result[:4]


def _best_matches(rows: list[dict[str, Any]], query: str, limit: int = 3) -> list[dict[str, Any]]:
    needle = re.sub(r"[^0-9a-z가-힣]", "", query.lower())

    def score(row: dict[str, Any]) -> tuple[int, int]:
        name = _clean(row.get("itemname") or row.get("item_name"), 200)
        normalized = re.sub(r"[^0-9a-z가-힣]", "", name.lower())
        exact = int(normalized == needle)
        contains = int(bool(needle and (needle in normalized or normalized in needle)))
        return exact * 100 + contains * 20, -abs(len(normalized) - len(needle))

    return sorted(rows, key=score, reverse=True)[:limit]


def _official_source(title: str, url: str, excerpt: str, provider: str, item_name: str, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    excerpt = _clean(excerpt, 5200)
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    return {
        "title": title[:180],
        "url": url,
        "publisherUrl": "https://www.mfds.go.kr",
        "summary": excerpt[:320],
        "excerpt": excerpt,
        "excerptLength": len(excerpt),
        "sourceBodyLength": len(excerpt),
        "sourceBodyType": "official_api_record",
        "sourceFetchAttempted": True,
        "sourceFetchSucceeded": True,
        "preverifiedBody": True,
        "freshnessOverride": "current",
        "verifiedAt": now,
        "published": now,
        "type": "official",
        "official": True,
        "platform": "식품의약품안전처",
        "collectionProvider": provider,
        "itemName": item_name,
        "usableAsEvidence": bool(excerpt),
        # data.go.kr exposes the API catalogue, not a stable reader-facing
        # page for this individual medicine.  Keep the catalogue URL as
        # provenance for the internal evidence ledger, but never publish it
        # as an inline citation or a public reference link.
        "publicCitationAllowed": False,
        "publicCitationReason": "official_api_catalogue_not_reader_source",
        **(extra or {}),
    }


def _easy_sources(query: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    payload = _get_json(EASY_DRUG_ENDPOINT, {"itemName": query})
    rows = _best_matches(_items(payload), query)
    sources: list[dict[str, Any]] = []
    for row in rows:
        name = _clean(row.get("itemname"), 180) or query
        sections = [
            ("업체", row.get("entpname")),
            ("효능·효과", row.get("efcyqesitm")),
            ("사용법", row.get("usemethodqesitm")),
            ("사용 전 주의", row.get("atpnwarnqesitm")),
            ("주의사항", row.get("atpnqesitm")),
            ("상호작용", row.get("intrcqesitm")),
            ("부작용", row.get("seqesitm")),
            ("보관법", row.get("depositmethodqesitm")),
        ]
        excerpt = "\n".join(f"{label}: {_clean(value)}" for label, value in sections if _clean(value))
        if excerpt:
            sources.append(_official_source(
                f"식약처 e약은요 · {name}", EASY_DRUG_DATASET_URL, excerpt,
                "MFDS DrbEasyDrugInfoService", name,
                {
                    "itemSeq": _clean(row.get("itemseq"), 80),
                    "manufacturer": _clean(row.get("entpname"), 180),
                    "dosageForm": _dosage_form(name),
                    "referenceImageUrl": _first_url(row, "itemimage", "item_image", "bigprdtimgurl", "big_prdt_img_url"),
                    "referenceImagePageUrl": _official_item_detail_url(row.get("itemseq")),
                    "evidenceScope": "approved_consumer_label",
                },
            ))
    return sources, rows


def _permit_sources(query: str, easy_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = _best_matches(_items(_get_json(f"{PERMIT_BASE}/getDrugPrdtPrmsnInq07", {"item_name": query})), query)
    if not rows and easy_rows:
        rows = easy_rows
    sources: list[dict[str, Any]] = []
    for row in rows[:2]:
        seq = _clean(row.get("item_seq") or row.get("itemseq") or row.get("prdlst_stdr_code"), 100)
        detail_rows: list[dict[str, Any]] = []
        ingredient_rows: list[dict[str, Any]] = []
        if seq:
            try:
                detail_rows = _items(_get_json(f"{PERMIT_BASE}/getDrugPrdtPrmsnDtlInq06", {"item_seq": seq}))
            except Exception:
                detail_rows = []
            try:
                ingredient_rows = _items(_get_json(f"{PERMIT_BASE}/getDrugPrdtMcpnDtlInq07", {"item_seq": seq}))
            except Exception:
                ingredient_rows = []
        merged = {**row, **(detail_rows[0] if detail_rows else {})}
        name = _clean(merged.get("item_name") or merged.get("itemname"), 180) or query
        ingredient_values: list[str] = []
        for candidate in [merged.get("main_item_ingr"), merged.get("item_ingr_name"), merged.get("material_name"), merged.get("ingr_name")]:
            value = _clean(candidate)
            if value and value not in ingredient_values:
                ingredient_values.append(value)
        for ingredient in ingredient_rows:
            value = _clean(ingredient.get("ingr_name") or ingredient.get("item_ingr_name") or ingredient.get("cpnt_ctnt_cont"))
            if value and value not in ingredient_values:
                ingredient_values.append(value)
        sections = [
            ("제품명", name),
            ("업체명", merged.get("entp_name") or merged.get("entpname")),
            ("전문·일반 구분", merged.get("etc_otc_code") or merged.get("spclty_pblc")),
            ("허가일", merged.get("item_permit_date") or merged.get("prduct_prmisn_ymd")),
            ("주성분", "; ".join(ingredient_values)),
            ("성상", merged.get("chart")),
            # The detail endpoint already returns the approved label documents.
            # These fields were previously fetched and then dropped, leaving
            # medicine articles with product metadata but no approved efficacy,
            # administration or caution evidence.
            ("효능·효과", _clean(merged.get("ee_doc_data"), 5000)),
            ("용법·용량", _clean(merged.get("ud_doc_data"), 5000)),
            ("사용상의 주의사항", _clean(merged.get("nb_doc_data"), 7000)),
            ("저장방법", merged.get("storage_method")),
            ("유효기간", merged.get("valid_term")),
            ("포장단위", merged.get("pack_unit")),
        ]
        excerpt = "\n".join(f"{label}: {_clean(value, 7000)}" for label, value in sections if _clean(value, 7000))
        if len(excerpt) >= 30:
            approved_document_url = _first_url(
                merged,
                "insert_file",
                "ud_doc_id",
                "ee_doc_id",
                "nb_doc_id",
            )
            sources.append(_official_source(
                f"식약처 의약품 허가정보 · {name}",
                approved_document_url or PERMIT_DATASET_URL,
                excerpt,
                "MFDS DrugPrdtPrmsnInfoService07", name,
                {
                    "itemSeq": seq,
                    "ingredients": ingredient_values,
                    "manufacturer": _clean(merged.get("entp_name") or merged.get("entpname"), 180),
                    "dosageForm": _dosage_form(name),
                    "appearance": _clean(merged.get("chart"), 500),
                    "packageUnit": _clean(merged.get("pack_unit"), 300),
                    "referenceImageUrl": _first_url(merged, "big_prdt_img_url", "bigprdtimgurl", "item_image", "itemimage"),
                    "referenceImagePageUrl": _official_item_detail_url(seq),
                    "evidenceScope": "product_authorization",
                    "catalogueUrl": PERMIT_DATASET_URL,
                    "approvedDocumentUrl": approved_document_url,
                    "publicCitationAllowed": bool(approved_document_url),
                    "publicCitationReason": (
                        "approved_product_insert"
                        if approved_document_url
                        else "official_api_catalogue_not_reader_source"
                    ),
                },
            ))
    return sources


def collect_mfds_drug_sources(keyword: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    audit: dict[str, Any] = {
        "configured": configured(),
        "eligible": may_be_drug_topic(keyword),
        "provider": "식품의약품안전처 공공데이터",
        "queries": [],
        "resultCount": 0,
        "errors": [],
    }
    if not audit["configured"] or not audit["eligible"]:
        return [], audit
    sources: list[dict[str, Any]] = []
    required_alias_queries = _known_product_alias_queries(keyword)
    for query in _query_candidates(keyword):
        audit["queries"].append(query)
        try:
            easy, easy_rows = _easy_sources(query)
            permit = _permit_sources(query, easy_rows)
            sources.extend(easy + permit)
        except Exception as exc:
            audit["errors"].append(type(exc).__name__)
        if sources and (
            not required_alias_queries
            or all(item in audit["queries"] for item in required_alias_queries)
        ):
            break
    deduped: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for source in sources:
        key = (str(source.get("collectionProvider")), str(source.get("itemName")))
        if key not in seen:
            seen.add(key)
            deduped.append(source)
    audit["resultCount"] = len(deduped)
    audit["matchedProducts"] = [str(item.get("itemName") or "") for item in deduped]
    return deduped[:5], audit


def neutralize_unsupported_drug_title(title: str, keyword: str, sources: list[dict[str, Any]]) -> tuple[str, str]:
    if not any(str(item.get("collectionProvider") or "").startswith("MFDS ") for item in sources):
        return title, ""
    risky = re.compile(r"(효과가\s*달라|효과를?\s*(?:높|키우|극대)|빨리\s*(?:낫|없애)|완치|즉시\s*효과|부작용\s*없이|바꾸기만\s*해도)")
    if not risky.search(title):
        return title, ""
    product = next((str(item.get("itemName") or "").strip() for item in sources if item.get("itemName")), keyword)
    # Remove only the unsupported promise while retaining the reader's chosen
    # angle. Replacing every risky hook with the same generic title made the
    # topic picker feel ignored and produced repetitive blog titles.
    if re.search(r"바르|도포|겔|크림|연고", title):
        safe = f"{product}, 바르는 순서와 함께 확인할 사용 전 주의점"
    elif re.search(r"복용|먹는|정|캡슐", title):
        safe = f"{product}, 복용 순서와 함께 확인할 사용 전 주의점"
    else:
        safe = f"{product}, 사용법과 주의사항에서 먼저 확인할 기준"
    return safe[:90], "공식 허가자료가 직접 뒷받침하지 않는 효능 약속만 제거하고 선택한 글의 관점은 유지했습니다."


def _official_drug_sources(sources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        item
        for item in sources
        if str(item.get("collectionProvider") or "").startswith("MFDS ")
        and bool(item.get("excerpt") or item.get("summary"))
    ]


def drug_contract_evidence_gaps(
    title: str,
    outline: list[str] | None,
    keyword: str,
    sources: list[dict[str, Any]],
) -> list[str]:
    """Return risky drug promises that are not present in approved information."""
    official_sources = _official_drug_sources(sources)
    if not official_sources:
        return []
    corpus = re.sub(
        r"[^0-9a-z가-힣]+",
        "",
        " ".join(
            f"{item.get('title', '')} {item.get('excerpt', '')} {item.get('summary', '')}"
            for item in official_sources
        ).lower(),
    )
    product_terms = {
        re.sub(r"[^0-9a-z가-힣]+", "", value.lower())
        for value in [
            keyword,
            *(str(item.get("itemName") or "") for item in official_sources),
        ]
        if str(value or "").strip()
    }
    risky_phrases = (
        "언제까지", "효과를볼", "효과가나타", "효과가느껴", "줄어드는",
        "완전히소실", "완전히없", "바로중단", "중단해도", "중단하면",
        "확실한신호", "낫는시점", "개선되는시점",
    )
    gaps: list[str] = []
    for line in [str(title or "").strip(), *(str(item or "").strip() for item in (outline or []))]:
        if not line:
            continue
        compact = re.sub(r"[^0-9a-z가-힣]+", "", line.lower())
        unsupported: list[str] = []
        for duration in re.findall(r"\d+\s*(?:시간|일|주일|주|개월|회|가지)", line):
            normalized = re.sub(r"\s+", "", duration.lower())
            if normalized not in corpus:
                unsupported.append(duration)
        for condition in re.findall(r"[가-힣]{2,}(?:염|증|병)", line):
            normalized = re.sub(r"[^가-힣]+", "", condition.lower())
            if normalized and normalized not in product_terms and normalized not in corpus:
                unsupported.append(condition)
        for phrase in risky_phrases:
            if phrase in compact and phrase not in corpus:
                unsupported.append(phrase)
        if unsupported:
            label = ", ".join(dict.fromkeys(unsupported))
            gaps.append(f"{line} (공식 근거에서 확인되지 않은 표현: {label})")
    return gaps


def drug_evidence_gap_queries(keyword: str, gaps: list[str], limit: int = 3) -> list[str]:
    """Turn blog-derived medical promises into bounded official-evidence searches."""
    queries: list[str] = []
    for gap in gaps:
        heading = str(gap).split(" (공식 근거", 1)[0].strip()
        query = re.sub(r"\s+", " ", f"{keyword} {heading} 식약처 허가사항").strip()
        if query not in queries:
            queries.append(query[:180])
        if len(queries) >= limit:
            break
    return queries


def align_drug_article_contract(
    title: str,
    outline: list[str] | None,
    keyword: str,
    sources: list[dict[str, Any]],
) -> tuple[str, list[str], dict[str, Any]]:
    """Constrain an unsupported medicine article to the approved label scope."""
    gaps = drug_contract_evidence_gaps(title, outline, keyword, sources)
    if not gaps:
        return title, list(outline or []), {"changed": False, "gaps": []}
    official_sources = _official_drug_sources(sources)
    product = next(
        (str(item.get("itemName") or "").strip() for item in official_sources if item.get("itemName")),
        keyword,
    )
    safe_title = f"{product}, 허가정보로 확인하는 효능·사용법·주의사항"[:90]
    safe_outline = [
        f"{product}의 제품명·성분·제형",
        "허가된 효능·효과에서 확인할 내용",
        "공식 사용법과 사용 전에 확인할 사항",
        "사용 중 주의할 반응과 상호작용",
        "보관법과 의료진에게 확인해야 할 상황",
    ]
    return safe_title, safe_outline, {
        "changed": True,
        "originalTitle": title,
        "originalOutline": list(outline or []),
        "gaps": gaps,
        "reason": "추가 공식 검색 후에도 확인되지 않은 치료 기간·효과·중단 기준을 허가정보 범위로 교정했습니다.",
    }
