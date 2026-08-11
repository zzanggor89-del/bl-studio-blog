from __future__ import annotations

import hashlib
import json
import re
from typing import Any


IMAGE_SOURCE_MODES = {
    "direct_verified_product_asset",
    "reference_asset",
    "context_only",
}
LAYOUT_ROLES = {"hero", "body"}
SEMANTIC_INTENTS = {
    "product_identity",
    "usage",
    "warning",
    "storage",
    "comparison",
    "decision",
    "context",
}
PHYSICAL_FORMS = {
    "tablet",
    "capsule",
    "softgel",
    "cream",
    "ointment",
    "liquid",
    "gel",
    "cosmetic",
    "unknown",
}

# Asset execution state is deliberately normalized here because historical
# generators emitted several rejection suffixes (for example
# ``rejected_unverified_source_asset``).  A rejected or still-running record
# may remain in the append-only asset ledger, but it must never satisfy a
# manifest slot or coverage count.
COMPLETED_ASSET_STATUSES = {"generated", "approved", "validated"}
TERMINAL_REJECTED_ASSET_STATUSES = {
    "failed",
    "error",
    "rejected",
    "cancelled",
    "canceled",
}


def _asset_status_is_rejected(status: str) -> bool:
    normalized = _clean(status).lower()
    return normalized in TERMINAL_REJECTED_ASSET_STATUSES or normalized.startswith("rejected_")


def _clean(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _score(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _stable_id(prefix: str, value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    return f"{prefix}_{hashlib.sha256(raw.encode('utf-8')).hexdigest()[:20]}"


def _physical_form(*values: Any) -> str:
    corpus = " ".join(_clean(value).lower() for value in values)
    if any(term in corpus for term in ("연질캡슐", "soft capsule", "softgel")):
        return "softgel"
    if any(term in corpus for term in ("경질캡슐", "캡슐", "capsule")):
        return "capsule"
    if any(term in corpus for term in ("정제", "필름코팅정", "장용정", "서방정", "구강붕해정", "tablet")):
        return "tablet"
    if any(term in corpus for term in ("연고", "ointment")):
        return "ointment"
    if any(term in corpus for term in ("크림", "cream")):
        return "cream"
    if any(term in corpus for term in ("겔", " gel")):
        return "gel"
    if any(term in corpus for term in ("액", "용액", "시럽", "현탁", "liquid", "solution", "syrup")):
        return "liquid"
    if any(term in corpus for term in ("화장품", "로션", "보습", "스킨케어", "cosmetic", "lotion")):
        return "cosmetic"
    return "unknown"


def _domain(source: dict[str, Any], *values: Any) -> str:
    provider = _clean(source.get("collectionProvider"))
    corpus = " ".join(_clean(value).lower() for value in values)
    if provider.startswith("MFDS ") or re.search(r"(?:의약품|처방약|정제|캡슐|연고|(?:^|\s)[가-힣0-9]+정(?:\s|\(|$))", corpus):
        return "medicinal_product"
    if any(term in corpus for term in ("의료기기", "medical device")):
        return "device"
    if any(term in corpus for term in ("건강기능식품", "supplement")):
        return "supplement"
    if any(term in corpus for term in ("화장품", "로션", "보습", "스킨케어", "크림")):
        return "cosmetic"
    return "unknown"


def _route(physical_form: str, source: dict[str, Any]) -> str:
    corpus = f"{_clean(source.get('route'))} {_clean(source.get('dosageForm'))}".lower()
    if any(term in corpus for term in ("점안", "안과", "ophthalmic")):
        return "ophthalmic"
    if physical_form in {"tablet", "capsule", "softgel"} or any(term in corpus for term in ("경구", "복용", "oral")):
        return "oral"
    if physical_form in {"cream", "ointment", "gel"} or any(term in corpus for term in ("외용", "도포", "topical")):
        return "topical"
    return "unknown"


def _container(source: dict[str, Any], physical_form: str) -> str:
    corpus = " ".join(
        _clean(source.get(key)).lower()
        for key in ("containerType", "container", "packUnit", "packaging", "appearance")
    )
    if "펌프" in corpus or "pump" in corpus:
        return "pump"
    if "튜브" in corpus or "tube" in corpus:
        return "tube"
    if "블리스터" in corpus or "blister" in corpus:
        return "blister"
    if "병" in corpus or "bottle" in corpus or physical_form == "liquid":
        return "bottle"
    return "unknown"


def _publication_rights(source: dict[str, Any], *, local_asset: bool, mfds: bool) -> dict[str, Any]:
    explicit = _clean(source.get("publicationRights") or source.get("licenseStatus")).lower()
    allowed = local_asset or mfds or explicit in {"allowed", "approved", "licensed", "operator_owned"}
    return {
        "status": "allowed" if allowed else "unknown",
        "basis": (
            "operator_uploaded"
            if local_asset
            else "mfds_official_public_asset"
            if mfds
            else explicit or "not_verified"
        ),
    }


def build_product_identity_set(
    keyword: str,
    title: str,
    sources: list[dict[str, Any]] | None,
    content: str = "",
) -> dict[str, Any]:
    source_rows = [item for item in (sources or []) if isinstance(item, dict)]

    def compact(value: Any) -> str:
        return re.sub(r"[^0-9A-Za-z가-힣]", "", _clean(value)).lower()

    # Broad product discovery can return similarly named medicines. Once the
    # finalized article explicitly names one or more exact source products,
    # the image identity set must use only those products. With no exact match
    # we preserve the full source set instead of guessing from a short alias.
    article_corpus = compact(f"{title} {content}")
    mentioned_product_keys: set[str] = set()
    source_product_keys: dict[int, str] = {}
    for source in source_rows:
        name = _clean(source.get("itemName") or source.get("productName"))
        key = compact(name)
        source_product_keys[id(source)] = key
        variants = (name, re.split(r"[\[(]", name, maxsplit=1)[0].strip())
        if key and any(len(compact(variant)) >= 3 and compact(variant) in article_corpus for variant in variants):
            mentioned_product_keys.add(key)

    subjects: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, source in enumerate(source_rows):
        name = _clean(source.get("itemName") or source.get("productName"))
        source_product_key = source_product_keys.get(id(source), "")
        if mentioned_product_keys and source_product_key and source_product_key not in mentioned_product_keys:
            continue
        provider = _clean(source.get("collectionProvider"))
        is_mfds = provider.startswith("MFDS ")
        is_official = bool(is_mfds or source.get("official") or source.get("isOfficialSource"))
        local_asset = _clean(
            source.get("sourceAssetFile")
            or source.get("uploadedProductImage")
            or source.get("productAssetFile")
        )
        image_url = _clean(source.get("officialProductImageUrl") or source.get("referenceImageUrl"))
        if not image_url and is_mfds:
            image_url = _clean(source.get("referenceImagePageUrl"))
            if not image_url:
                item_seq = re.sub(r"[^0-9A-Za-z_-]", "", _clean(source.get("itemSeq")))
                if item_seq:
                    image_url = f"https://nedrug.mfds.go.kr/pbp/CCBBB01/getItemDetail?itemSeq={item_seq}"
        if not name or not (is_official or local_asset):
            continue
        identity_key = re.sub(r"[^0-9a-z가-힣]+", "", name.lower())
        if not identity_key or identity_key in seen:
            continue
        seen.add(identity_key)
        physical_form = _physical_form(source.get("dosageKind"), source.get("dosageForm"), name)
        rights = _publication_rights(source, local_asset=bool(local_asset), mfds=is_mfds)
        official_assets = []
        if local_asset or image_url:
            official_assets.append({
                "asset": local_asset or image_url,
                "kind": "operator_upload" if local_asset else "official_remote",
                "provenance": "operator_uploaded_product_asset" if local_asset else "mfds" if is_mfds else "official_product_source",
                "publicationRights": rights,
                "exactSubject": True,
                "exactVariant": True,
            })
        subjects.append({
            "subjectId": _stable_id("product", [name, source.get("itemSeq") or index]),
            "canonicalName": name,
            "domain": _domain(source, keyword, title, name),
            "physicalForm": physical_form,
            "route": _route(physical_form, source),
            "container": _container(source, physical_form),
            "appearance": {
                "description": _clean(source.get("appearance") or source.get("chart")),
                "shape": _clean(source.get("shape")),
                "color": _clean(source.get("color")),
                "imprint": _clean(source.get("imprint")),
            },
            "officialAssets": official_assets,
            "publicationRights": rights,
            "evidenceRefs": [value for value in (_clean(source.get("sourceId")), _clean(source.get("itemSeq"))) if value],
            "confidence": "official" if is_official else "operator_verified",
        })
    if not subjects:
        physical_form = _physical_form(keyword, title)
        subjects.append({
            "subjectId": _stable_id("product", [keyword, title]),
            "canonicalName": _clean(keyword),
            "domain": _domain({}, keyword, title),
            "physicalForm": physical_form,
            "route": _route(physical_form, {}),
            "container": "unknown",
            "appearance": {"description": "", "shape": "", "color": "", "imprint": ""},
            "officialAssets": [],
            "publicationRights": {"status": "unknown", "basis": "not_verified"},
            "evidenceRefs": [],
            "confidence": "inferred",
        })
    projection = {"keyword": _clean(keyword), "title": _clean(title), "subjects": subjects}
    return {
        "schemaVersion": 1,
        "identitySetId": _stable_id("identityset", [keyword, title]),
        "revisionId": _stable_id("identityrev", projection),
        "status": "verified" if all(item["confidence"] != "inferred" for item in subjects) else "partial",
        "subjects": subjects,
    }


def _semantic_intent(prompt: dict[str, Any], *, hero: bool) -> str:
    if hero:
        return "comparison" if _clean(prompt.get("visualIntent")) == "comparison" or " vs " in _clean(prompt.get("prompt")).lower() else "context"
    purpose = _clean(prompt.get("scenePurpose")).lower()
    role = _clean(prompt.get("role") or prompt.get("assetRole")).lower()
    visual = _clean(prompt.get("visualIntent")).lower()
    scene_corpus = " ".join(
        _clean(prompt.get(key)).lower()
        for key in ("scenePurpose", "scene", "section", "prompt")
    )
    if visual == "comparison" or "comparison" in purpose or purpose in {"paired_identity", "primary_difference", "secondary_difference"}:
        return "comparison"
    if purpose in {"dosage_form_identity", "verified_product_identity"}:
        return "product_identity"
    if role == "action" or "administration" in purpose or "usage" in purpose or "preparation" in purpose:
        return "usage"
    if role == "environment" or "storage" in purpose:
        return "storage"
    if (
        role == "decision"
        or "warning" in purpose
        or "interaction" in purpose
        or any(term in scene_corpus for term in ("consult", "상담", "의료진 확인"))
    ):
        return "warning"
    return "context"


def _negative_prompt(physical_form: str, semantic_intent: str) -> str:
    other_forms = {
        "tablet": "capsule, softgel, tube, pump bottle, cream, ointment, liquid bottle",
        "capsule": "tablet, softgel, tube, pump bottle, cream, ointment",
        "softgel": "tablet, hard capsule, tube, pump bottle, cream, ointment",
        "cream": "tablet, capsule, softgel, medicine bottle, pill blister",
        "ointment": "tablet, capsule, softgel, pump bottle, cosmetic jar",
        "liquid": "tablet, capsule, tube, cosmetic pump, beverage bottle, kitchen jug",
        "cosmetic": "tablet, capsule, softgel, medicine bottle, pharmaceutical blister",
    }.get(physical_form, "unrelated medicine package, unrelated cosmetic container")
    product_guard = (
        "invented package, fake brand, fake label, blank generic tube, blank generic bottle, readable dosage text"
        if semantic_intent != "product_identity"
        else "AI redrawing, altered package, fake label, substituted product"
    )
    return f"{other_forms}, {product_guard}, watermark, unrelated person pose, before-and-after treatment claim"


def _verified_assets(identity_set: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        asset
        for subject in identity_set.get("subjects") or []
        for asset in subject.get("officialAssets") or []
        if (asset.get("publicationRights") or {}).get("status") == "allowed"
        and asset.get("exactSubject") is True
        and asset.get("exactVariant") is True
    ]


def build_image_manifest_revision(
    *,
    article_id: str,
    document_revision_id: str,
    identity_set: dict[str, Any],
    prompts: list[dict[str, Any]],
    assets: list[dict[str, Any]] | None = None,
    required_body_count: int = 3,
    previous_manifest: dict[str, Any] | None = None,
) -> dict[str, Any]:
    assets = [item for item in (assets or []) if isinstance(item, dict)]
    asset_by_slot = {
        _clean(item.get("manifestSlotId") or item.get("slotId")): item
        for item in assets
        if _clean(item.get("manifestSlotId") or item.get("slotId"))
    }
    asset_by_role = {
        _clean(item.get("role") or item.get("assetRole")): item
        for item in assets
        if _clean(item.get("role") or item.get("assetRole"))
    }
    verified_assets = _verified_assets(identity_set)
    subjects = identity_set.get("subjects") or []
    physical_form = _clean((subjects[0] if subjects else {}).get("physicalForm")) or "unknown"
    def visual_identity_required(item: dict[str, Any]) -> bool:
        if _clean(item.get("role") or item.get("assetRole")).lower() in {"representative", "cover", "hero"}:
            return False
        intent = _semantic_intent(item, hero=False)
        if intent == "product_identity":
            return True
        corpus = " ".join(_clean(item.get(key)).lower() for key in ("slotId", "scenePurpose", "section", "prompt"))
        return intent == "comparison" and any(
            term in corpus for term in ("paired_identity", "dosage_form", "외형", "모양", "제형", "식별", "package", "appearance")
        )

    product_visual_essential = bool(verified_assets) and any(
        visual_identity_required(item) for item in prompts if isinstance(item, dict)
    )
    slots: list[dict[str, Any]] = []
    for index, raw in enumerate(item for item in prompts if isinstance(item, dict)):
        legacy_role = _clean(raw.get("role") or raw.get("assetRole"))
        hero = legacy_role in {"representative", "cover", "hero"} or raw.get("isRepresentative") is True
        layout_role = "hero" if hero else "body"
        semantic_intent = _semantic_intent(raw, hero=hero)
        requested_semantic_intent = semantic_intent
        missing_identity_asset = not hero and visual_identity_required(raw) and not verified_assets
        if missing_identity_asset:
            # A product identity slot is only truthful when a publishable, verified
            # source asset exists.  Otherwise fulfil the section with a context
            # scene instead of blocking the article or asking AI to invent a pack.
            semantic_intent = "context"
        slot_id = _clean(raw.get("manifestSlotId") or raw.get("slotId")) or _stable_id(
            "imageslot", [article_id, document_revision_id, index, layout_role, semantic_intent, raw.get("sectionId")]
        )
        source_mode = "context_only"
        source_asset: Any = None
        production_mode = "generated_scene"
        fallback_reason = ""
        verified_hero_source = _clean(raw.get("sourceAsset"))
        if (
            hero
            and _clean(raw.get("sourceAssetMode")) == "reference_asset"
            and raw.get("sourceAssetVerified") is True
            and verified_hero_source
        ):
            source_mode = "reference_asset"
            source_asset = verified_hero_source
            production_mode = "reference_guided_scene"
        elif (
            hero
            and _clean(raw.get("sourceAssetMode")) == "direct_verified_product_asset"
            and raw.get("sourceAssetVerified") is True
            and verified_hero_source
        ):
            # Legacy hero direct-composite prompts are migrated to the same
            # reference-guided scene policy before execution.
            source_mode = "reference_asset"
            source_asset = verified_hero_source
            production_mode = "reference_guided_scene"
        elif (
            not hero
            and _clean(raw.get("sourceAssetMode")) == "reference_asset"
            and raw.get("sourceAssetVerified") is True
            and _clean(raw.get("sourceAsset"))
            and _clean(raw.get("productionMode")) == "direct_copy"
            and _clean(raw.get("referenceProvenance")) == "operator_review_photo"
        ):
            source_mode = "reference_asset"
            source_asset = _clean(raw.get("sourceAsset"))
            production_mode = "direct_copy"
        elif not hero and semantic_intent == "product_identity" and verified_assets:
            source_mode = "direct_verified_product_asset"
            source_asset = verified_assets[0].get("asset")
            production_mode = "direct_copy"
        elif (
            not hero
            and semantic_intent == "comparison"
            and _clean(raw.get("slotId")) == "paired_identity"
            and len(verified_assets) >= 2
        ):
            source_mode = "direct_verified_product_asset"
            source_asset = [item.get("asset") for item in verified_assets[:2]]
            production_mode = "deterministic_composite"
        elif missing_identity_asset:
            fallback_reason = "verified_product_asset_missing_context_fallback"
        slot_candidate = asset_by_slot.get(slot_id)
        candidate = slot_candidate or asset_by_role.get(legacy_role)
        resolved_section_id = _clean(raw.get("sectionId"))
        placement_migration = ""
        if candidate and not hero:
            candidate_section_id = _clean(candidate.get("sectionId"))
            planned_heading = _clean(raw.get("section")).casefold()
            candidate_heading = _clean(candidate.get("section")).casefold()
            if (
                slot_candidate is candidate
                and candidate_section_id
                and candidate_section_id != resolved_section_id
                and planned_heading
                and planned_heading == candidate_heading
            ):
                # Canonical document compilation may replace a legacy section
                # id while retaining the exact heading. The immutable slot id
                # plus an exact heading match is sufficient to migrate that
                # placement without fuzzy remapping or another paid image call.
                resolved_section_id = candidate_section_id
                placement_migration = "exact_heading_same_slot"
        selected_binding = None
        execution_state = "pending"
        validation = {
            "plan": "passed",
            "source": "verified" if source_mode in {"direct_verified_product_asset", "reference_asset"} else "not_required",
            "generation": "pending",
            "visual": "pending",
            "placement": "pending" if not hero else "not_required",
            "issues": [],
        }
        if candidate:
            asset_id = _clean(candidate.get("assetId") or candidate.get("id"))
            candidate_status = _clean(candidate.get("status") or "generated").lower()
            recorded_human_approval = bool(
                candidate.get("approved") is True
                or (
                    _clean(candidate.get("decision")).lower() == "approved_by_human_review"
                    and candidate.get("manualImageReviewRequired") is False
                )
            )
            completed_status = candidate_status in COMPLETED_ASSET_STATUSES or recorded_human_approval
            candidate_source_mode = _clean(candidate.get("sourceAssetMode")).lower()
            candidate_production_mode = _clean(candidate.get("productionMode")).lower()
            operator_review_original = bool(
                source_mode == "reference_asset"
                and production_mode == "direct_copy"
                and candidate_source_mode == "reference_asset"
                and candidate_production_mode == "direct_copy"
                and _clean(candidate.get("referenceProvenance")) == "operator_review_photo"
                and candidate.get("sourceAssetVerified") is True
            )
            source_policy_mismatch = bool(
                (
                    source_mode == "direct_verified_product_asset"
                    and (
                        candidate_source_mode != "direct_verified_product_asset"
                        or candidate.get("sourceAssetVerified") is not True
                    )
                )
                or (
                    source_mode == "reference_asset"
                    and candidate.get("sourceAssetVerified") is not True
                )
                or (
                    candidate_source_mode
                    and candidate_source_mode != source_mode
                )
            )
            production_mode_mismatch = bool(
                production_mode in {"direct_copy", "deterministic_composite", "reference_guided_scene"}
                and candidate_production_mode != production_mode
            )
            reference_audit_status = _clean(candidate.get("productReferenceAuditStatus")).lower()
            reference_audit_failed = bool(
                source_mode == "reference_asset"
                and not operator_review_original
                and reference_audit_status == "inspected"
                and (
                    _score(candidate.get("productReferenceMatchScore")) < 0.72
                    or candidate.get("productReferenceIdentityMismatch") is True
                    or candidate.get("productReferencePastedCardVisible") is True
                )
            )
            hard_reject = bool(
                candidate.get("requiresRegeneration")
                or _asset_status_is_rejected(candidate_status)
                or source_policy_mismatch
                or production_mode_mismatch
                or reference_audit_failed
            ) and not (
                recorded_human_approval
                and not source_policy_mismatch
                and not production_mode_mismatch
            )
            audit_status = _clean(candidate.get("actualAuditStatus")).lower()
            human_approved = candidate_status == "approved" or recorded_human_approval
            audit_exempt = (
                source_mode == "direct_verified_product_asset"
                and production_mode == "direct_copy"
            ) or operator_review_original
            audit_required = completed_status and not human_approved and not audit_exempt
            human_hold = not hard_reject and bool(
                candidate.get("manualImageReviewRequired")
                or audit_status in {"inspection_unavailable", "manual_review"}
                or (audit_required and audit_status != "inspected")
                or (
                    source_mode == "reference_asset"
                    and not operator_review_original
                    and reference_audit_status != "inspected"
                )
            )
            execution_state = (
                "rejected" if hard_reject
                else "human_hold" if human_hold
                else "validated" if completed_status
                else "running"
            )
            validation["generation"] = "failed" if hard_reject else "complete" if completed_status else candidate_status
            validation["visual"] = "human_hold" if human_hold else "passed" if not hard_reject else "failed"
            validation["placement"] = "passed" if hero or _clean(candidate.get("sectionId")) == resolved_section_id else "failed"
            if placement_migration:
                validation["placementMigration"] = placement_migration
            if source_policy_mismatch:
                validation["source"] = "failed"
                validation["issues"].append("source_asset_policy_mismatch")
            if production_mode_mismatch:
                validation["issues"].append("production_mode_mismatch")
            if reference_audit_failed:
                validation["issues"].append("verified_product_reference_mismatch")
            if human_hold:
                validation["issues"].append("image_requires_human_visual_review")
                if audit_required and audit_status != "inspected":
                    validation["issues"].append("image_actual_audit_missing")
                if source_mode == "reference_asset" and not operator_review_original and reference_audit_status != "inspected":
                    validation["issues"].append("product_reference_audit_missing")
            if validation["placement"] == "failed":
                validation["issues"].append("section_binding_mismatch")
            # Presence in the asset ledger is not a successful binding.  Only
            # a completed, non-rejected immutable asset can be selected; a
            # pending/running/rejected candidate remains visible through its
            # execution and validation fields without inflating coverage.
            if asset_id and completed_status and not hard_reject:
                selected_binding = {
                    "assetId": asset_id,
                    "bindingRevisionId": _stable_id("imagebinding", [slot_id, asset_id, document_revision_id]),
                    "immutableAsset": True,
                }
        compatibility_role = "hero" if hero else semantic_intent
        slots.append({
            "slotId": slot_id,
            "role": compatibility_role,
            "layoutRole": layout_role,
            "semanticIntent": semantic_intent,
            "requestedSemanticIntent": requested_semantic_intent,
            "sectionId": "" if hero else resolved_section_id,
            "subjectRefs": [item.get("subjectId") for item in subjects if item.get("subjectId")],
            "productType": physical_form,
            "sourceAssetMode": source_mode,
            "sourcePolicy": source_mode,
            "sourceAsset": source_asset,
            "productionMode": production_mode,
            # Product identity is part of the canonical slot contract.  It
            # must not live only inside legacyPrompt because generation and
            # pixel validation consume the normalized manifest projection.
            "productIdentityMode": (
                "direct_source_asset"
                if source_mode == "direct_verified_product_asset" and semantic_intent == "product_identity"
                else _clean(raw.get("productIdentityMode"))
                or ("context_without_recreated_product" if source_mode == "context_only" else "")
            ),
            "prompt": _clean(raw.get("prompt")),
            "negativePrompt": _clean(raw.get("negativePrompt")) or _negative_prompt(physical_form, semantic_intent),
            "requiredCount": 1,
            "fallbackReason": fallback_reason,
            "legacyRole": legacy_role,
            "legacyPrompt": dict(raw),
            "executionState": execution_state,
            "selectedBinding": selected_binding,
            "validation": validation,
        })
    verified_identity_slot_id = next((
        _clean(slot.get("slotId"))
        for slot in slots
        if slot.get("semanticIntent") == "product_identity"
        and slot.get("sourceAssetMode") == "direct_verified_product_asset"
        and slot.get("validation", {}).get("source") == "verified"
    ), "")
    for slot in slots:
        if slot.get("productIdentityMode") != "context_with_separate_product_asset":
            continue
        if verified_identity_slot_id:
            slot["separateProductIdentitySlotId"] = verified_identity_slot_id
        else:
            # The product may be omitted from a context scene only when the
            # same immutable package includes a separately verified identity
            # slot.  Without that link this is a normal product-free fallback.
            slot["productIdentityMode"] = "context_without_recreated_product"
    manifest_projection = {
        "articleId": _clean(article_id),
        "documentRevisionId": _clean(document_revision_id),
        "identityRevisionId": _clean(identity_set.get("revisionId")),
        "productVisualEssential": product_visual_essential,
        "coveragePolicy": {"requiredHeroCount": 1, "requiredBodyCount": max(3, int(required_body_count or 3))},
        "slots": slots,
    }
    manifest_revision_id = _stable_id("imagemanifest", manifest_projection)
    previous_revision_id = _clean((previous_manifest or {}).get("manifestRevisionId"))
    same_revision = previous_revision_id == manifest_revision_id
    manifest = {
        "schemaVersion": 1,
        "manifestRevisionId": manifest_revision_id,
        **manifest_projection,
        "lifecycle": (
            "active"
            if same_revision and _clean((previous_manifest or {}).get("lifecycle")) == "active"
            else "draft"
        ),
        "previousManifestRevisionId": (
            _clean((previous_manifest or {}).get("previousManifestRevisionId"))
            if same_revision
            else previous_revision_id
        ),
    }
    manifest["readiness"] = image_manifest_readiness(manifest)
    return manifest


def image_manifest_readiness(manifest: dict[str, Any]) -> dict[str, Any]:
    slots = [item for item in (manifest.get("slots") or []) if isinstance(item, dict)]
    policy = manifest.get("coveragePolicy") or {}
    required_hero = int(policy.get("requiredHeroCount") or 1)
    required_body = max(3, int(policy.get("requiredBodyCount") or 3))
    hero = [item for item in slots if item.get("layoutRole") == "hero"]
    body = [item for item in slots if item.get("layoutRole") == "body"]
    bound = [
        item for item in slots
        if (item.get("selectedBinding") or {}).get("assetId")
        and item.get("executionState") in {"validated", "human_hold"}
    ]
    rejected = [item for item in slots if item.get("executionState") == "rejected"]
    holds = [item for item in slots if (item.get("validation") or {}).get("visual") == "human_hold"]
    placement_failures = [
        item for item in body
        if (item.get("validation") or {}).get("placement") == "failed"
    ]
    coverage_complete = len(hero) == required_hero and len(body) >= required_body and len(bound) == len(slots)
    if rejected or placement_failures:
        state = "failed"
    elif holds:
        state = "human_hold"
    elif coverage_complete:
        state = "ready"
    elif bound:
        state = "partial"
    else:
        state = "incomplete"
    return {
        "state": state,
        "ready": state == "ready",
        "coverageComplete": coverage_complete,
        "requiredHeroCount": required_hero,
        "requiredBodyCount": required_body,
        "heroCount": len(hero),
        "bodyCount": len(body),
        "boundCount": len(bound),
        "slotCount": len(slots),
        "rejectedSlotIds": [item.get("slotId") for item in rejected],
        "humanHoldSlotIds": [item.get("slotId") for item in holds],
        "placementFailureSlotIds": [item.get("slotId") for item in placement_failures],
    }


def project_validated_manifest_bindings(
    images: list[dict[str, Any]],
    manifest: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """Project READY manifest decisions onto legacy image rows.

    Render/evidence contracts still consume ``generatedImages`` while the
    migration to ImageManifest is completed.  This adapter is deliberately
    one-way: only an exact selected binding from a READY immutable revision can
    override the old semantic scorer.  An incomplete/held manifest or an
    unrelated asset receives no approval fields.
    """
    result = [dict(item) for item in (images or []) if isinstance(item, dict)]
    manifest = manifest if isinstance(manifest, dict) else {}
    if not image_manifest_readiness(manifest).get("ready"):
        return result
    manifest_revision_id = _clean(manifest.get("manifestRevisionId"))
    validated_by_asset: dict[str, dict[str, Any]] = {}
    for slot in manifest.get("slots") or []:
        if not isinstance(slot, dict) or _clean(slot.get("executionState")) != "validated":
            continue
        validation = slot.get("validation") if isinstance(slot.get("validation"), dict) else {}
        if (
            validation.get("source") == "failed"
            or validation.get("generation") not in {"complete", "passed"}
            or validation.get("visual") != "passed"
            or validation.get("placement") not in {"passed", "not_required"}
        ):
            continue
        binding = slot.get("selectedBinding") if isinstance(slot.get("selectedBinding"), dict) else {}
        asset_id = _clean(binding.get("assetId"))
        if asset_id:
            validated_by_asset[asset_id] = slot
    for item in result:
        asset_id = _clean(item.get("assetId") or item.get("id"))
        slot = validated_by_asset.get(asset_id)
        if not slot:
            continue
        hero = _clean(slot.get("layoutRole")) == "hero"
        item.update({
            "manifestRevisionId": manifest_revision_id,
            "manifestSlotId": _clean(slot.get("slotId")),
            "manifestBindingValidated": True,
            "manifestBindingRevisionId": _clean(
                (slot.get("selectedBinding") or {}).get("bindingRevisionId")
            ),
            "placementStatus": "representative" if hero else "bound",
            "assetDecision": "representative" if hero else "reuse",
            "requiresRegeneration": False,
        })
        if not hero:
            item["sectionId"] = _clean(slot.get("sectionId"))
        if slot.get("productIdentityMode"):
            item["productIdentityMode"] = slot.get("productIdentityMode")
        if slot.get("separateProductIdentitySlotId"):
            item["separateProductIdentitySlotId"] = slot.get("separateProductIdentitySlotId")
    return result


def image_manifest_generation_prompts(manifest: dict[str, Any]) -> list[dict[str, Any]]:
    prompts: list[dict[str, Any]] = []
    for slot in manifest.get("slots") or []:
        legacy = dict(slot.get("legacyPrompt") or {})
        mode = _clean(slot.get("sourceAssetMode"))
        source_asset = slot.get("sourceAsset")
        production_mode = _clean(slot.get("productionMode"))
        direct_copy = production_mode == "direct_copy"
        urls = source_asset if isinstance(source_asset, list) else [source_asset] if isinstance(source_asset, str) and source_asset.startswith(("http://", "https://")) else []
        legacy.update({
            "articleId": manifest.get("articleId"),
            "manifestRevisionId": manifest.get("manifestRevisionId"),
            "manifestSlotId": slot.get("slotId"),
            "sourceAssetMode": mode,
            "sourceAssetRequired": mode == "direct_verified_product_asset" or direct_copy,
            "sourceAsset": source_asset,
            "sourceAssetVerified": mode in {"direct_verified_product_asset", "reference_asset"},
            "sourceAssetFile": source_asset if isinstance(source_asset, str) and not source_asset.startswith(("http://", "https://")) else "",
            "referenceImageUrls": urls if mode in {"direct_verified_product_asset", "reference_asset"} else [],
            "referenceUsage": "direct" if mode == "direct_verified_product_asset" or direct_copy else "reference" if mode == "reference_asset" else "none",
            "referenceMode": (
                legacy.get("referenceMode")
                if direct_copy
                else "verified_reference_scene" if mode == "reference_asset" else legacy.get("referenceMode")
            ),
            "productionMode": production_mode,
            "negativePrompt": slot.get("negativePrompt"),
            "productType": slot.get("productType"),
            "productIdentityMode": slot.get("productIdentityMode") or legacy.get("productIdentityMode"),
            "separateProductIdentitySlotId": slot.get("separateProductIdentitySlotId") or "",
        })
        if mode == "context_only":
            legacy["referenceImagePageUrls"] = []
            legacy["referenceProvenance"] = ""
            if legacy.get("productIdentityMode") != "context_with_separate_product_asset":
                legacy["productIdentityMode"] = "context_without_recreated_product"
        if str(slot.get("fallbackReason") or "").endswith("context_fallback"):
            legacy["role"] = "context"
            legacy["semanticIntent"] = "context"
            legacy["visualIntent"] = "context"
            legacy["scenePurpose"] = "context_without_product"
            legacy["prompt"] = (
                f"{str(slot.get('prompt') or legacy.get('prompt') or '').strip()} "
                "Verified product artwork is unavailable. Show only a truthful editorial context "
                "scene for this section, such as a usage checklist, consultation, hygiene tools, "
                "or storage environment. Do not show any medicine package, tube, bottle, tablet, "
                "capsule, logo, brand name, label, or invented product."
            ).strip()
            legacy["negativePrompt"] = (
                f"{str(slot.get('negativePrompt') or '').strip()}, fake package, invented label, "
                "unbranded tube, medicine bottle, product mockup, logo, brand text"
            ).strip(", ")
        prompts.append(legacy)
    return prompts


def image_manifest_bound_asset_ids(manifest: dict[str, Any]) -> list[str]:
    return [
        _clean((slot.get("selectedBinding") or {}).get("assetId"))
        for slot in (manifest.get("slots") or [])
        if _clean((slot.get("selectedBinding") or {}).get("assetId"))
    ]


def image_manifest_representative_asset_id(manifest: dict[str, Any]) -> str:
    return next(
        (
            _clean((slot.get("selectedBinding") or {}).get("assetId"))
            for slot in (manifest.get("slots") or [])
            if slot.get("layoutRole") == "hero"
            and _clean((slot.get("selectedBinding") or {}).get("assetId"))
        ),
        "",
    )
