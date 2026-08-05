from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import app


INPUT = ROOT / "data" / "health-regenerated-candidate-final.json"
OUTPUT = ROOT / "data" / "health-regenerated-candidate-final-tistory.json"


def main() -> None:
    parent = json.loads(INPUT.read_text(encoding="utf-8"))
    variant = app.generate_platform_variant(parent, "tistory", regenerate=True)
    parent_with_contract, _ = app._attach_v3_contract(
        dict(parent), "naver", article_id=str(parent.get("id") or "verification")
    )
    variant, bundle = app._attach_v3_contract(
        variant, "tistory", article_id=str(parent.get("id") or "verification")
    )
    parent_document = parent_with_contract.get("documentV3") or parent_with_contract.get("documentV2") or {}
    variant_document = bundle.get("document") or {}
    canonical_parity = {
        "sameDocumentId": (
            str(parent_document.get("documentId") or "")
            == str(variant_document.get("documentId") or "")
        ),
        "sameClaimIds": sorted(
            str(item.get("claimId") or "")
            for item in ((parent_with_contract.get("claimLedgerV3") or {}).get("claims") or [])
        ) == sorted(
            str(item.get("claimId") or "")
            for item in ((variant.get("claimLedgerV3") or {}).get("claims") or [])
        ),
        "policy": str(variant.get("platformVariantPolicy") or ""),
    }
    variant["canonicalParityAudit"] = canonical_parity
    variant["verificationBlockers"] = app.draft_generation_blockers(variant)
    OUTPUT.write_text(json.dumps(variant, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "title": variant.get("title"),
        "chars": len(str(variant.get("content") or "")),
        "canonicalParity": canonical_parity,
        "blockers": variant.get("verificationBlockers") or [],
        "output": str(OUTPUT),
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
