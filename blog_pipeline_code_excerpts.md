# BlogFlow 핵심 코드 발췌본

이 파일은 `C:\Users\PC\Desktop\BL\app.py` 전체가 아니라, 품질·근거·플랫폼 변형·이미지·발행 로직을 검토하기 위한 실제 코드 발췌본입니다. 라인 번호는 2026-07-20 기준입니다.

## 1. 목차 정리 — app.py:3825

```python
def clean_article_outline(raw_outline: Any) -> list[str]:
    if not isinstance(raw_outline, list):
        return []
    cleaned: list[str] = []
    for raw in raw_outline:
        heading = re.sub(r"^\s*(?:#{1,6}\s*|\d+[.)]\s*)", "", str(raw or "")).strip()
        heading = re.sub(r"\s+", " ", heading).strip(" -–—:：")
        heading = normalize_generated_topic_phrase(heading)
        if not heading or re.search(r"^(?:FAQ|자주 묻는 질문|태그|참고 자료|출처)$", heading, re.IGNORECASE):
            continue
        if is_outline_artifact(heading) or len(heading) > 78:
            continue
        if heading not in cleaned:
            cleaned.append(heading[:90])
    return cleaned[:7]

def normalize_generated_topic_phrase(value: str) -> str:
    replacements = (
        ("주제은", "주제는"),
        ("주제이", "주제가"),
        ("정보을", "정보를"),
        ("방법을 다루는 주제는", "방법과 확인 기준은"),
    )
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    for before, after in replacements:
        text = text.replace(before, after)
    return text
```

## 2. FAQ 검수 — app.py:4445

```python
faq_rows = []
for index, line in enumerate(lines):
    match = re.match(
        r"^\s*(?:#{1,6}\s*)?Q\s*([1-9])\s*[.:：)\-]\s*(.+)$",
        line.strip(), flags=re.IGNORECASE
    )
    if match:
        faq_rows.append((index, int(match.group(1))))

faq_heading_present = bool(re.search(
    r"^##\s+.*(?:FAQ|자주 묻는 질문)",
    text, flags=re.MULTILINE | re.IGNORECASE
))
if faq_heading_present and not faq_rows:
    issues.append("FAQ 질문 누락")
if faq_rows:
    numbers = [number for _, number in faq_rows]
    if numbers != list(range(1, len(numbers) + 1)):
        issues.append("FAQ 번호 순서 누락")
```

현재 FAQ가 Markdown 문자열의 `Q1` 패턴에 의존합니다. 문서 블록의 FAQ가 별도 저장되지 않아, 실제 FAQ가 있어도 검수에서 누락될 수 있습니다.

## 3. 본문 생성 프롬프트 — app.py:4651~4697

```python
quality = source_quality_report(sources, keyword)
ai_sources = sources_for_ai(sources, limit=10)
source_text = "\n".join(
    f"- [{item.get('platform') or item.get('type', '자료')}] {item.get('title')}: {item.get('url')}\n"
    f"  유형: {item.get('type', '자료')} · 공식자료: {'예' if item.get('official') else '아니오'}"
    f" · 발행일: {item.get('publishedAt') or item.get('published') or '날짜 미확인'}"
    f" · 최신성: {item.get('freshness', '미확인')}\n"
    f"  요약: {item.get('summary', '요약 없음')}\n"
    f"  짧은 출처 메모: {item.get('excerpt', '없음')}"
    for item in ai_sources
)

numeric_rule = (
    "공식자료에서 확인된 수치만 짧은 기관명 링크와 함께 사용할 것"
    if quality["allowNumericClaims"]
    else "날짜·비율·금액·기준값 등 모든 수치 주장을 쓰지 말 것. 최신 공식자료가 확보되지 않았다"
)

faq_rule = (
    f"본문 내용에서 자연스럽게 이어지는 FAQ를 정확히 {faq_count}개만 마지막에 둔다."
    if faq_count
    else "FAQ 섹션을 만들지 않는다. 글과 무관한 공통 질문으로 분량을 채우지 않는다."
)
```

검토 포인트는 `quality["allowNumericClaims"]`가 실제 발행 차단과 연결되는지, 검색 결과 0건·공식 근거 0건에서 일반 지식이 수치 문장으로 변환되지 않는지입니다.

## 4. structure repair — app.py:4794

```python
prompt = f"""아래 한국어 블로그 초안의 구조 누락만 보수하세요.
키워드: {keyword}
제목: {title}
발견된 문제: {', '.join(issues)}

초안:
{content[:18000]}

허용된 자료:
{source_text}

수정 규칙:
- 사실관계와 원문에 있는 내용은 유지하고, 근거 없는 수치·날짜·기관명·의학적 판단을 새로 만들지 않는다.
- FAQ가 있다면 번호를 연속으로 정리하고, FAQ가 없는 글에는 새 FAQ를 만들지 않는다.
- 분량 부족을 공통 체크리스트나 새 FAQ로 채우지 않는다.
- '출처 입력', 'AI 활용 설정', '사진 설명을 입력하세요', '이미지 제안'을 삭제한다.
- 별도의 참고 자료·출처 섹션을 만들지 않는다.
"""
```

후처리 모델이 구조를 보정하지만, FAQ·근거·분량 계약을 문서 모델 단계에서 먼저 강제하지 않는 것이 주요 검토 대상입니다.

## 5. 생성 결과 SEO·최신성 메타 — app.py:6043~6070

```python
seo_metadata = {
    "primaryKeyword": keyword,
    "secondaryKeywords": related_keywords,
    "metaDescription": meta_description,
    "titleKeywords": unique([keyword, (related_keywords[0] if related_keywords else "")]),
    "internalLinkCandidates": internal_links,
    "topicCluster": topic_cluster_metadata(keyword, title, related_keywords),
    "questionHeadingCount": sum(
        1 for heading in body_headings
        if "?" in heading or any(term in heading for term in ("어떻게", "왜", "언제", "무엇", "괜찮"))
    ),
}

freshness_summary = {
    "asOf": datetime.now().astimezone().date().isoformat(),
    "timeSensitive": is_time_sensitive_topic(keyword),
    "currentSources": sum(1 for source in sources if source.get("freshness") == "current"),
    "recentSources": sum(1 for source in sources if source.get("freshness") == "recent"),
    "staleSources": sum(1 for source in sources if source.get("freshness") == "stale"),
    "undatedSources": sum(1 for source in sources if source.get("freshness") == "undated"),
    "officialSources": sum(1 for source in sources if source.get("official") or source.get("type") == "official"),
    "officialEvidence": quality["officialEvidenceCount"],
    "numericClaimsAllowed": quality["allowNumericClaims"],
}
```

`officialSources`와 `officialEvidence`가 서로 다른 집계 기준을 사용하지 않는지 확인해야 합니다. 수집된 공식 페이지와 실제 주장에 연결된 공식 근거는 별도 필드여야 합니다.

## 6. 이미지 생성·플랫폼 공유 — app.py:6307 부근

```python
for platform, variant in variants.items():
    if not isinstance(variant, dict):
        continue
    variant_images, variant_prompts = _map_shared_images_to_content(
        assets,
        str(variant.get("content") or ""),
        prompts,
        str(variant.get("keyword") or draft.get("keyword") or ""),
    )
    variant["generatedImages"] = variant_images
    variant["imagePrompts"] = variant_prompts
    variant["requestedImageCount"] = requested_count
    variant["imagePromptProvider"] = provider
```

이미지 자산은 공유하고 플랫폼별 본문에 다시 매핑합니다. 섹션 순서·제목이 변한 뒤에도 `sectionId`가 유효한지, 의미 적합도 기준 미달 이미지를 제외·재생성하는지 검토해야 합니다.

## 7. 품질 게이트 — app.py:6417

```python
checks = [
    {"key": "template_repetition", "label": "대량 생성 패턴", ...},
    {"key": "duplicate", "label": "기존 글 중복", ...},
    {"key": "seo_meta", "label": "검색 미리보기 설명", ...},
    {"key": "sources", "label": "근거 자료", ...},
    {"key": "claim_source_integrity", "label": "주장-근거 연결", ...},
    {"key": "freshness", "label": "자료 최신성", ...},
    {"key": "evidence_links", "label": "핵심 주장 근거 연결", ...},
    {"key": "claims", "label": "검증 필요 주장", ...},
    {"key": "evidence_audit", "label": "고위험 주장 근거 검증", ...},
    {"key": "ymyl_review", "label": "고위험 주제 사람 검토", ...},
    {"key": "review", "label": "최종 사용자 검토", "status": "필수"},
]

gate_reasons = []
for check in checks:
    if check.get("key") == "review":
        continue
    if check.get("status") in {"차단", "확인 필요"}:
        gate_reasons.append(f"{check.get('label')}: {check.get('detail')}")

quality_gate_status = (
    "blocked" if any(check.get("status") == "차단" for check in checks if check.get("key") != "review")
    else ("manual_review" if gate_reasons else "pass")
)
```

검토할 핵심은 `확인 필요`가 자동발행을 막는지, YMYL 공식 근거 0건이 `차단`으로 승격되는지, 일반 주제와 고위험 주제의 규칙이 분리되어 있는지입니다.

## 8. 플랫폼 변형 — app.py:7201

```python
def generate_platform_variant(draft: dict[str, Any], platform: str, regenerate: bool = False) -> dict[str, Any]:
    if platform != "tistory":
        raise ValueError("현재 별도 재구성을 지원하는 플랫폼은 티스토리입니다.")
    rewritten = request_tistory_variant(draft)
    title, title_audit = diversify_title(...)
    title, seo_title_audit = optimize_seo_title(keyword, title, related_keywords)
    content = ensure_seo_intro(rewritten["content"], keyword, title)
    content, intro_audit = diversify_intro(content, keyword, title)
    content = repair_draft_structure_locally(content, keyword)
    shared_images, _ = _map_shared_images_to_content(...)
```

현재 티스토리만 별도 재구성하고, 공유 이미지·공유 ledger를 플랫폼 본문에 재매핑합니다. 네이버와 티스토리 모두 독립적인 목차·FAQ·CTA·내부 링크 계약을 갖는지 검토해 주세요.

## 9. 예약·발행 정책 — app.py:7489

```python
blocking = [
    check for check in ((draft.get("checks") or {}).get("checks") or [])
    if check.get("status") == "차단"
]
gate = (draft.get("checks") or {}).get("qualityGate") or {}
eligible = (
    bool(gate.get("autoPublishEligible"))
    and str(gate.get("status") or "") == "pass"
    and bool(schedule.get("enabled") and schedule.get("autoPublish"))
)
if not blocking and eligible:
    item["status"] = "scheduled"
    item["autoPublish"] = True
else:
    item["autoPublish"] = False
    item["manualApprovalRequired"] = True
```

예약 시간·재시작 복구·로그인 세션·플랫폼 발행 결과가 동일한 멱등 작업으로 연결되는지와, 실패 시 중복 발행을 막는지 확인해야 합니다.

## ChatGPT Pro에 요청할 것

이 실제 코드 발췌와 `blog_pipeline_quality_review_request.md`를 함께 검토하여, 각 문제의 원인 → 바꿀 함수·데이터 계약 → 회귀 테스트 순서로 답변해 주세요. 추상적인 SEO 조언, 검색 상위 보장, AI 탐지 우회, 정책 회피 방법은 제외해 주세요.
