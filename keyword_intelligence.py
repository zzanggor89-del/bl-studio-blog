from __future__ import annotations

import csv
import math
import os
import re
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any


SORT_FIELDS = {
    "tier": "_tier_priority",
    "keyword": "keyword",
    "total": "total_search",
    "published": "monthly_blog_issue",
    "pc": "pc_search",
    "mobile": "mobile_search",
    "opportunity": "opportunity_score",
}


def _integer(value: Any) -> int:
    try:
        return max(0, int(float(str(value or "0").replace(",", ""))))
    except (TypeError, ValueError):
        return 0


def normalize_keyword(value: str) -> str:
    return re.sub(r"\s+", "", str(value or "")).casefold()


def opportunity_score(total_search: int, monthly_published: int) -> int:
    """Derived 0-100 demand/supply score; never presented as a measured value."""
    if total_search <= 0:
        return 0
    demand = min(70.0, math.log10(total_search + 1) * 14.0)
    supply_per_thousand = (monthly_published * 1000.0) / total_search
    supply_bonus = max(0.0, 30.0 - math.log10(supply_per_thousand + 1) * 16.0)
    return max(0, min(100, round(demand + supply_bonus)))


class KeywordCatalog:
    """Read-only local keyword catalog with mtime-aware in-memory caching."""

    def __init__(self, workspace_data: Path):
        self.workspace_data = Path(workspace_data)
        self._lock = threading.RLock()
        self._rows: list[dict[str, Any]] = []
        self._mtime_ns = -1
        self._source: Path | None = None

    def source_path(self) -> Path | None:
        configured = str(os.environ.get("BLOGFLOW_KEYWORD_DATA_FILE") or "").strip()
        candidates = [Path(configured)] if configured else []
        candidates.append(self.workspace_data / "keyword_gui_data.csv")
        return next((path for path in candidates if path.is_file()), None)

    def _normalize_row(self, row: dict[str, Any]) -> dict[str, Any] | None:
        keyword = re.sub(r"\s+", " ", str(row.get("keyword") or "")).strip()
        if not keyword:
            return None
        pc = _integer(row.get("pc_search"))
        mobile = _integer(row.get("mobile_search"))
        total = _integer(row.get("total_search")) or pc + mobile
        published = _integer(row.get("monthly_blog_issue"))
        raw_mode = str(row.get("measurement_mode") or "").strip().lower()
        observed_at = str(row.get("observed_at") or "").strip()
        source = str(row.get("source") or "").strip()
        # Old imports did not record provenance.  Keep their numeric values
        # available, but never label them as a current official measurement.
        measurement_mode = raw_mode or ("legacy" if total or published else "signal")
        demand_signal = _integer(row.get("demand_signal"))
        stored_opportunity = _integer(row.get("opportunity_score"))
        priority = _integer(row.get("_tier_priority"))
        return {
            "keyword": keyword,
            "normalized": normalize_keyword(keyword),
            "pc_search": pc,
            "mobile_search": mobile,
            "total_search": total,
            "monthly_blog_issue": published,
            "publication_available": str(row.get("monthly_blog_issue") or "").strip() != "",
            "related_keywords": [
                item.strip() for item in str(row.get("related_keywords") or "").split("|")
                if item.strip()
            ][:20],
            "_tier_name": str(row.get("_tier_name") or "Silver").strip() or "Silver",
            "_tier_color": str(row.get("_tier_color") or "#64748B").strip() or "#64748B",
            "_tier_priority": priority or 1,
            "measurement_mode": measurement_mode,
            "demand_signal": demand_signal,
            "opportunity_score": stored_opportunity if measurement_mode == "signal" else opportunity_score(total, published),
            "supply_per_thousand": round((published * 1000 / total), 2) if total else None,
            "observed_at": observed_at,
            "metric_source": source or (
                "출처 메타데이터가 없는 이전 로컬 자료"
                if measurement_mode == "legacy"
                else "공개 검색 신호"
                if measurement_mode == "signal"
                else "네이버 검색광고·공개 발행량 측정"
            ),
            "evidence": self._evidence_metadata(
                measurement_mode=measurement_mode,
                observed_at=observed_at,
                source=source,
            ),
        }

    @staticmethod
    def _evidence_metadata(*, measurement_mode: str, observed_at: str, source: str) -> dict[str, Any]:
        observed: datetime | None = None
        if observed_at:
            try:
                observed = datetime.fromisoformat(observed_at.replace("Z", "+00:00"))
                if observed.tzinfo is None:
                    observed = observed.replace(tzinfo=timezone.utc)
            except ValueError:
                observed = None
        ttl_days = 35 if measurement_mode == "measured" else 7 if measurement_mode == "signal" else 0
        expires = observed + timedelta(days=ttl_days) if observed and ttl_days else None
        now = datetime.now(timezone.utc)
        fresh = bool(expires and expires.astimezone(timezone.utc) >= now)
        confidence = (
            "high" if measurement_mode == "measured" and fresh and source
            else "medium" if measurement_mode == "signal" and fresh and source
            else "low"
        )
        return {
            "mode": measurement_mode,
            "source": source or "legacy_local_import",
            "observedAt": observed_at,
            "expiresAt": expires.isoformat(timespec="seconds") if expires else "",
            "fresh": fresh,
            "confidence": confidence,
        }

    def load(self) -> list[dict[str, Any]]:
        source = self.source_path()
        if not source:
            with self._lock:
                self._rows = []
                self._source = None
                self._mtime_ns = -1
            return []
        mtime_ns = source.stat().st_mtime_ns
        with self._lock:
            if self._source == source and self._mtime_ns == mtime_ns and self._rows:
                return self._rows
            rows: list[dict[str, Any]] = []
            with source.open("r", encoding="utf-8-sig", newline="") as handle:
                for raw in csv.DictReader(handle):
                    normalized = self._normalize_row(raw)
                    if normalized:
                        rows.append(normalized)
            self._rows = rows
            self._source = source
            self._mtime_ns = mtime_ns
            return self._rows

    def metadata(self) -> dict[str, Any]:
        rows = self.load()
        source = self._source
        updated = ""
        if source:
            updated = datetime.fromtimestamp(source.stat().st_mtime).astimezone().isoformat(timespec="minutes")
        return {
            "available": bool(source),
            "catalogTotal": len(rows),
            "updatedAt": updated,
            "source": "로컬 키워드 데이터셋" if source else "데이터셋 없음",
            "sourceFile": source.name if source else "",
        }

    def query(
        self,
        *,
        query: str = "",
        tier: str = "all",
        sort: str = "total",
        direction: str = "desc",
        page: int = 1,
        limit: int = 100,
    ) -> dict[str, Any]:
        rows = self.load()
        needle = normalize_keyword(query)
        selected = rows
        if needle:
            selected = [row for row in selected if needle in row["normalized"]]
        if tier and tier.lower() != "all":
            selected = [row for row in selected if row["_tier_name"].casefold() == tier.casefold()]
        sort_field = SORT_FIELDS.get(sort, "total_search")
        reverse = direction.lower() != "asc"
        if sort_field == "keyword":
            selected = sorted(selected, key=lambda item: item[sort_field].casefold(), reverse=reverse)
        elif sort_field == "total_search":
            selected = sorted(selected, key=lambda item: item.get("total_search") or item.get("demand_signal") or 0, reverse=reverse)
        else:
            selected = sorted(selected, key=lambda item: item.get(sort_field) or 0, reverse=reverse)
        page = max(1, int(page or 1))
        limit = max(10, min(200, int(limit or 100)))
        start = (page - 1) * limit
        total = len(selected)
        public_rows = [{key: value for key, value in row.items() if key != "normalized"} for row in selected[start:start + limit]]
        return {
            "keywords": public_rows,
            "total": total,
            "page": page,
            "limit": limit,
            "pages": max(1, math.ceil(total / limit)),
            "query": query,
            "tier": tier,
            "sort": sort,
            "direction": direction,
            **self.metadata(),
        }

    def lookup(self, keyword: str) -> dict[str, Any]:
        rows = self.load()
        needle = normalize_keyword(keyword)
        exact = next((row for row in rows if row["normalized"] == needle), None)
        candidates = []
        if not exact and needle:
            candidates = sorted(
                (row for row in rows if needle in row["normalized"] or row["normalized"] in needle),
                key=lambda row: (-row["total_search"], abs(len(row["normalized"]) - len(needle))),
            )[:10]
        if not exact:
            return {
                "found": False,
                "exact": False,
                "keyword": re.sub(r"\s+", " ", keyword).strip(),
                "candidates": [
                    {key: value for key, value in item.items() if key != "normalized"}
                    for item in candidates[:5]
                ],
                **self.metadata(),
            }
        row = exact
        public = {key: value for key, value in row.items() if key != "normalized"}
        return {
            "found": True,
            "exact": bool(exact),
            "keyword": public["keyword"],
            "metrics": public,
            "candidates": [
                {key: value for key, value in item.items() if key != "normalized"}
                for item in candidates[:5]
            ],
            **self.metadata(),
        }
