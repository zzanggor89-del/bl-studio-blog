from __future__ import annotations

from typing import Any
from urllib.parse import urlparse


CHECKPOINT_ORDER = (
    "research",
    "focused_research",
    "naver_final_evidence",
    "final_evidence",
    "draft",
    "images",
    "quality",
    "saved",
)


def _check(
    code: str,
    label: str,
    status: str,
    detail: str,
    *,
    action: str = "",
    required: bool = True,
) -> dict[str, Any]:
    return {
        "code": code,
        "label": label,
        "status": status,
        "detail": detail,
        "action": action,
        "required": required,
    }


def build_preflight_contract(
    request: dict[str, Any],
    config: dict[str, Any],
    health: dict[str, Any],
    sessions: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Build a read-only readiness report without contacting paid providers."""
    keyword = str(request.get("keyword") or "").strip()
    content_mode = str(request.get("contentMode") or "keyword").strip().lower()
    source_url = str(request.get("sourceUrl") or "").strip()
    review_notes = str(request.get("reviewNotes") or "").strip()
    review_values = request.get("reviewAssetIds") or request.get("reviewAssets") or []
    review_photo_count = min(5, len(review_values) if isinstance(review_values, list) else 0)
    generate_images = request.get("generateImages", True) is not False
    image_count = max(3, min(5, int(request.get("imageCount") or 3)))
    platforms = [
        item
        for item in dict.fromkeys(
            str(value).strip().lower() for value in (request.get("platforms") or [])
        )
        if item in {"naver", "tistory"}
    ]
    generation: list[dict[str, Any]] = []
    generation.append(
        _check(
            "KEYWORD_READY",
            "키워드",
            "pass" if keyword else "block",
            keyword or "키워드가 비어 있습니다.",
            action="키워드를 입력하세요.",
        )
    )
    generation.append(
        _check(
            "AUTHORING_MODE_READY",
            "작성 유형",
            "pass" if content_mode in {"keyword", "url", "review"} else "block",
            {"keyword": "키워드 정보형", "url": "URL 참고형", "review": "사용 후기형"}.get(content_mode, "지원하지 않는 작성 유형"),
            action="키워드·URL·사용 후기 중 하나를 선택하세요.",
        )
    )
    if content_mode == "url":
        parsed_source = urlparse(source_url)
        source_ready = bool(
            parsed_source.scheme in {"http", "https"}
            and parsed_source.hostname
            and not parsed_source.username
            and not parsed_source.password
        )
        generation.append(
            _check(
                "SOURCE_URL_READY",
                "참고 URL",
                "pass" if source_ready else "block",
                source_url if source_ready else "공개된 전체 URL이 필요합니다.",
                action="URL 분석에서 공개 본문을 확인하세요.",
            )
        )
    if content_mode == "review":
        generation.append(
            _check(
                "REVIEW_NOTES_READY",
                "실제 후기 메모",
                "pass" if review_notes else "block",
                f"운영자 관찰 메모 {len(review_notes)}자" if review_notes else "사용자가 직접 관찰한 메모가 비어 있습니다.",
                action="효과를 꾸미지 말고 실제 사용 상황과 느낀 점을 적어 주세요.",
            )
        )
        generation.append(
            _check(
                "REVIEW_PHOTOS_READY",
                "후기 원본 사진",
                "pass" if review_photo_count else "warn",
                f"선택 순서대로 본문 사진 {review_photo_count}장을 직접 사용합니다." if review_photo_count else "선택한 원본 사진이 없어 본문 이미지는 기존 생성 경로를 사용합니다.",
                action="원본 사진이 있다면 업로드하고 순서를 확인하세요.",
                required=False,
            )
        )
    generation.append(
        _check(
            "AI_PROVIDER_READY",
            "원고 생성 API",
            "pass" if health.get("aiConfigured") else "block",
            str(health.get("aiProvider") or "DeepSeek")
            if health.get("aiConfigured")
            else "원고 생성 API 키가 설정되지 않았습니다.",
            action="플랫폼·설정에서 원고 API 연결을 확인하세요.",
        )
    )
    if generate_images:
        generation.append(
            _check(
                "IMAGE_PROVIDER_READY",
                "이미지 생성 API",
                "pass" if health.get("imageConfigured") else "block",
                (
                    f"{health.get('imageProvider') or '이미지 제공자'} · "
                    f"{health.get('imageModel') or '모델 미확인'} · 대표 1장 + 본문 {image_count}장"
                    if health.get("imageConfigured")
                    else "선택한 이미지 제공자의 API 키가 설정되지 않았습니다."
                ),
                action="이미지 제공자와 API 키를 확인하세요.",
            )
        )
    else:
        generation.append(
            _check(
                "IMAGE_NOT_REQUESTED",
                "이미지 생성",
                "pass",
                "이번 작업에서는 유료 이미지 생성을 요청하지 않습니다.",
                required=False,
            )
        )
    generation.append(
        _check(
            "PLATFORM_SELECTION_READY",
            "플랫폼 선택",
            "pass" if platforms else "block",
            ", ".join(platforms) if platforms else "선택된 플랫폼이 없습니다.",
            action="네이버 또는 티스토리를 하나 이상 선택하세요.",
        )
    )

    account = config.get("account") if isinstance(config.get("account"), dict) else {}
    tistory = config.get("tistory") if isinstance(config.get("tistory"), dict) else {}
    editor: dict[str, dict[str, Any]] = {}
    for platform in platforms:
        session = sessions.get(platform) if isinstance(sessions.get(platform), dict) else {}
        configured = bool(
            str(account.get("blogId") or "").strip()
            if platform == "naver"
            else str(tistory.get("blogUrl") or tistory.get("blogName") or "").strip()
        )
        rows = [
            _check(
                f"{platform.upper()}_BLOG_READY",
                "블로그 주소",
                "pass" if configured else "block",
                "블로그 주소 설정 완료" if configured else "블로그 주소가 설정되지 않았습니다.",
                action="플랫폼·설정에서 블로그 주소를 저장하세요.",
            ),
            _check(
                f"{platform.upper()}_EDITOR_WORKER_READY",
                "에디터 worker",
                "pass" if session.get("serverBrowserOnline") else "block",
                str(session.get("message") or "서버 에디터 worker가 응답 중입니다.")
                if session.get("serverBrowserOnline")
                else "서버 에디터 worker가 오프라인입니다.",
                action="서버 에디터 worker 상태를 확인하세요.",
            ),
            _check(
                f"{platform.upper()}_SESSION_READY",
                "로그인 세션",
                "pass" if session.get("loggedIn") else "block",
                "실제 로그인 확인" if session.get("loggedIn") else "로그인이 확인되지 않았습니다.",
                action=f"{platform} 서버 에디터를 열어 로그인하세요.",
            ),
        ]
        editor[platform] = {
            "ready": not any(row["status"] == "block" for row in rows),
            "checks": rows,
        }

    image_settings = config.get("image") if isinstance(config.get("image"), dict) else {}
    direct_review_slots = min(image_count, review_photo_count) if generate_images and content_mode == "review" else 0
    image_slots = (image_count + 1 - direct_review_slots) if generate_images else 0
    vision_calls = image_slots if generate_images and image_settings.get("visionAuditEnabled", True) else 0
    image_min = float(image_settings.get("estimatedImageCostMinUsd") or 0.006)
    image_max = float(image_settings.get("estimatedImageCostMaxUsd") or 0.020)
    vision_each = float(image_settings.get("estimatedVisionCostUsd") or 0.0007)
    text_min = 0.003 + (0.001 if "tistory" in platforms else 0.0)
    text_max = 0.015 + (0.006 if "tistory" in platforms else 0.0)
    estimate = {
        "currency": "USD",
        "minimum": round(text_min + image_slots * image_min + vision_calls * vision_each, 6),
        "maximum": round(text_max + image_slots * image_max + vision_calls * vision_each, 6),
        "exact": False,
        "basis": "최근 관찰 단가와 설정값을 이용한 호출 전 추정치",
        "expectedPaidCalls": {
            "articleDraft": 1,
            "tistoryRewrite": 1 if "tistory" in platforms else 0,
            "imageGeneration": image_slots,
            "operatorDirectCopy": direct_review_slots,
            "visionAudit": vision_calls,
        },
    }
    return {
        "generationReady": not any(row["status"] == "block" for row in generation),
        "editorReady": {platform: bool(item.get("ready")) for platform, item in editor.items()},
        "generationChecks": generation,
        "editorChecks": editor,
        "estimate": estimate,
        "paidProviderContacted": False,
        "note": "원고·이미지 생성 조건과 플랫폼 에디터 로그인 조건은 독립적으로 판정합니다.",
    }


def classify_failure(message: str, stage: str = "") -> dict[str, Any]:
    text = str(message or "").strip()
    lowered = text.lower()
    failed_stage = str(stage or "unknown")
    code = "PIPELINE_FAILED"
    category = "pipeline"
    retryable = True
    action = "오류 상세를 확인한 뒤 실패 단계부터 이어서 실행하세요."

    if any(term in lowered for term in ("api 키", "api key", "not_configured", "설정되지 않았")):
        code, category, retryable = "PROVIDER_NOT_CONFIGURED", "configuration", False
        action = "플랫폼·설정에서 해당 API 연결을 확인한 뒤 다시 실행하세요."
    elif any(term in lowered for term in ("quota", "credit", "잔액", "한도", "insufficient balance")):
        code, category, retryable = "PROVIDER_QUOTA_EXHAUSTED", "configuration", False
        action = "제공자 잔액 또는 사용 한도를 확인한 뒤 다시 실행하세요."
    elif any(term in lowered for term in ("timeout", "timed out", "connection reset", "remote end closed")):
        code, category = "PROVIDER_TRANSIENT_FAILURE", "provider"
        action = "완료된 단계는 유지됩니다. 잠시 후 실패 단계만 다시 실행하세요."
    elif any(term in lowered for term in ("tistory_independent", "티스토리 최종", "티스토리 근거")):
        code, category = "TISTORY_VARIANT_CONTRACT", "platform_variant"
        action = "네이버 원고와 이미지는 유지하고 티스토리 원고만 다시 준비하세요."
    elif any(term in lowered for term in ("manifest", "이미지 세트", "이미지 1장과 본문", "이미지 품질")):
        code, category = "IMAGE_PACKAGE_INCOMPLETE", "image"
        action = "완료된 이미지 슬롯은 유지하고 실패한 슬롯만 다시 생성하세요."
    elif any(term in lowered for term in ("근거", "evidence", "claim_contract", "claim spec")):
        code, category = "CONTENT_EVIDENCE_CONTRACT", "content"
        action = "공식 근거와 ClaimSpec 상태를 확인한 뒤 원고 단계부터 이어서 실행하세요."
    elif any(term in lowered for term in ("login", "로그인", "session", "세션")):
        code, category = "PLATFORM_SESSION_REQUIRED", "editor"
        action = "서버 에디터에서 로그인한 뒤 에디터 입력만 다시 실행하세요."
    elif any(term in lowered for term in ("editor", "에디터", "browser", "브라우저")):
        code, category = "EDITOR_TRANSFER_FAILED", "editor"
        action = "원고와 이미지는 유지하고 해당 플랫폼 에디터 입력만 다시 실행하세요."

    return {
        "code": code,
        "category": category,
        "stage": failed_stage,
        "message": text[:1200],
        "retryable": retryable,
        "action": action,
    }


def checkpoint_summary(checkpoints: dict[str, dict[str, Any]]) -> dict[str, Any]:
    stages = [stage for stage in CHECKPOINT_ORDER if stage in checkpoints]
    last_stage = stages[-1] if stages else ""
    paid_preserved = [
        stage for stage in stages if stage in {"naver_final_evidence", "draft", "images"}
    ]
    return {
        "stages": stages,
        "lastStage": last_stage,
        "resumeAvailable": bool(stages),
        "preservedPaidStages": paid_preserved,
    }
