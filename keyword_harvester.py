from __future__ import annotations

"""Local keyword-catalog harvesting helpers.

This module deliberately keeps API credentials out of the catalog and never
invents search volume.  Callers provide two measurements:

* search_metrics(keyword) -> {monthlyPc, monthlyMobile} | None
* publication_count(keyword) -> int | None

The first is normally the official Naver Search Ads API.  The second is a
public Naver blog-search result count for the last 31 days.  A row becomes a
measured catalog row only when both values are available.
"""

import csv
import math
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable


FIELDS = [
    "keyword", "pc_search", "mobile_search", "total_search",
    "monthly_blog_issue", "related_keywords", "_tier_name",
    "_tier_color", "_tier_priority", "measurement_mode",
    "demand_signal", "opportunity_score", "observed_at", "source",
]


def _number(value: Any) -> int:
    if value is None or str(value).strip() in {"", "< 10", "<10"}:
        return 0
    try:
        return max(0, int(float(str(value).replace(",", ""))))
    except (TypeError, ValueError):
        return 0


def _key(value: str) -> str:
    return re.sub(r"\s+", "", str(value or "")).casefold()


def clean_keywords(values: Iterable[str], limit: int = 60) -> list[str]:
    seen: set[str] = set()
    output: list[str] = []
    for value in values:
        keyword = re.sub(r"\s+", " ", str(value or "")).strip(" -_·,./")
        if len(keyword) < 2 or len(keyword) > 60:
            continue
        normalized = _key(keyword)
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        output.append(keyword)
        if len(output) >= limit:
            break
    return output


def phrases_from_titles(titles: Iterable[str], limit: int = 36) -> list[str]:
    """Produce compact Korean/English keyword candidates from public titles."""
    candidates: list[str] = []
    for raw_title in titles:
        words = re.sub(r"[^가-힣a-zA-Z0-9\s]", " ", str(raw_title or "")).split()
        words = [word for word in words if len(word) >= 2]
        for size in (1, 2, 3):
            for index in range(0, len(words) - size + 1):
                candidates.append(" ".join(words[index:index + size]))
    return clean_keywords(candidates, limit=limit)


def classify_tier(total_search: int, monthly_published: int) -> tuple[str, str, int]:
    """Label a measured demand/supply ratio; it is not a platform ranking."""
    if total_search <= 0 or monthly_published < 0:
        return "측정 대기", "#94A3B8", 0
    supply_per_thousand = (monthly_published * 1000.0) / max(total_search, 1)
    if total_search >= 20000 and supply_per_thousand <= 20:
        return "Diamond", "#4F46E5", 4
    if total_search >= 8000 and supply_per_thousand <= 55:
        return "Platinum", "#0F766E", 3
    if total_search >= 2500 and supply_per_thousand <= 130:
        return "Gold", "#B7791F", 2
    return "Silver", "#64748B", 1


def signal_opportunity_score(demand_signal: int, monthly_published: int | None) -> int:
    """Estimate opportunity from public signals without pretending they are search volume."""
    demand = max(0, min(100, int(demand_signal or 0)))
    if monthly_published is None:
        return round(demand * 0.62)
    supply_penalty = min(48.0, math.log10(max(0, monthly_published) + 1) * 11.0)
    return max(0, min(100, round(demand - supply_penalty + 24)))


def classify_signal_tier(score: int) -> tuple[str, str, int]:
    if score >= 70:
        return "Signal A", "#4F8BFF", 3
    if score >= 48:
        return "Signal B", "#8B5CF6", 2
    return "Signal C", "#64748B", 1


def _read_rows(path: Path) -> dict[str, dict[str, str]]:
    if not path.is_file():
        return {}
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            return {
                _key(row.get("keyword", "")): {field: str(row.get(field, "")) for field in FIELDS}
                for row in csv.DictReader(handle)
                if _key(row.get("keyword", ""))
            }
    except OSError:
        return {}


def _write_rows(path: Path, rows: dict[str, dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    ordered = sorted(rows.values(), key=lambda row: (-_number(row.get("total_search")), row.get("keyword", "").casefold()))
    with temporary.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(ordered)
    temporary.replace(path)


def refresh_catalog(
    path: Path,
    seeds: Iterable[str],
    suggest: Callable[[str], list[str]],
    search_metrics: Callable[[str], dict[str, Any] | None],
    publication_count: Callable[[str], int | None],
    title_candidates: Callable[[str], list[str]] | None = None,
    progress: Callable[[int, int, str, str], None] | None = None,
    candidate_limit: int = 40,
) -> dict[str, Any]:
    """Refresh an owner-controlled CSV without copying another product's data."""
    normalized_seeds = clean_keywords(seeds, limit=12)
    if not normalized_seeds:
        raise ValueError("수집할 키워드를 하나 이상 입력하세요.")

    candidates: list[str] = list(normalized_seeds)
    related_by_seed: dict[str, list[str]] = {}
    for seed in normalized_seeds:
        related = clean_keywords(suggest(seed), limit=16)
        related_by_seed[seed] = related
        candidates.extend(related)
        if title_candidates:
            candidates.extend(phrases_from_titles(title_candidates(seed), limit=12))
    candidates = clean_keywords(candidates, limit=max(1, min(int(candidate_limit or 40), 100)))

    rows = _read_rows(path)
    measured = 0
    unavailable = 0
    failed: list[str] = []
    total = len(candidates)
    for index, keyword in enumerate(candidates, start=1):
        if progress:
            progress(index, total, keyword, "검색량·발행량을 측정하는 중")
        live = search_metrics(keyword)
        published = publication_count(keyword)
        if not live or published is None:
            unavailable += 1
            continue
        pc = _number(live.get("monthlyPc"))
        mobile = _number(live.get("monthlyMobile"))
        total_search = pc + mobile
        if total_search <= 0:
            failed.append(keyword)
            continue
        tier, color, priority = classify_tier(total_search, int(published))
        related = related_by_seed.get(keyword) or []
        rows[_key(keyword)] = {
            "keyword": keyword,
            "pc_search": str(pc),
            "mobile_search": str(mobile),
            "total_search": str(total_search),
            "monthly_blog_issue": str(max(0, int(published))),
            "related_keywords": "|".join(related[:20]),
            "_tier_name": tier,
            "_tier_color": color,
            "_tier_priority": str(priority),
            "measurement_mode": "measured",
            "demand_signal": "0",
            "opportunity_score": "0",
            "observed_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "source": "Naver Search Ads API + Naver public blog search (31d)",
        }
        measured += 1
    if measured:
        _write_rows(path, rows)
    return {
        "seedCount": len(normalized_seeds),
        "candidateCount": total,
        "measuredCount": measured,
        "unavailableCount": unavailable,
        "failedKeywords": failed[:12],
        "catalogPath": path.name,
        "storedCount": len(rows),
        "mode": "measured",
    }


def refresh_signal_catalog(
    path: Path,
    seeds: Iterable[str],
    suggest: Callable[[str], list[str]],
    publication_count: Callable[[str], int | None],
    title_candidates: Callable[[str], list[str]] | None = None,
    progress: Callable[[int, int, str, str], None] | None = None,
    candidate_limit: int = 40,
) -> dict[str, Any]:
    """Build an owner-controlled catalog from public, API-free demand signals.

    The stored `demand_signal` and `opportunity_score` are explicitly estimates.
    `total_search`, `pc_search`, and `mobile_search` remain zero so the UI can
    never present the estimate as an official monthly search count.
    """
    normalized_seeds = clean_keywords(seeds, limit=12)
    if not normalized_seeds:
        raise ValueError("수집할 키워드를 하나 이상 입력하세요.")

    candidates: list[str] = list(normalized_seeds)
    seed_related: dict[str, list[str]] = {}
    seed_rank: dict[str, int] = {}
    for seed in normalized_seeds:
        related = clean_keywords(suggest(seed), limit=18)
        seed_related[seed] = related
        candidates.extend(related)
        for rank, item in enumerate(related, start=1):
            seed_rank[_key(item)] = min(seed_rank.get(_key(item), 99), rank)
        if title_candidates:
            candidates.extend(phrases_from_titles(title_candidates(seed), limit=12))
    candidates = clean_keywords(candidates, limit=max(1, min(int(candidate_limit or 40), 100)))

    rows = _read_rows(path)
    observed = 0
    unavailable_supply = 0
    failed: list[str] = []
    total = len(candidates)
    observed_at = datetime.now().astimezone().isoformat(timespec="minutes")
    seed_keys = {_key(item) for item in normalized_seeds}
    for index, keyword in enumerate(candidates, start=1):
        if progress:
            progress(index, total, keyword, "공개 수요 신호·발행량을 관찰하는 중")
        try:
            related = clean_keywords(suggest(keyword), limit=20)
        except Exception:
            related = []
        try:
            published = publication_count(keyword)
        except Exception:
            published = None
        if published is None:
            unavailable_supply += 1

        rank = seed_rank.get(_key(keyword), 20)
        demand_signal = 28
        demand_signal += min(34, len(related) * 3)
        demand_signal += max(0, 18 - min(rank, 18))
        if _key(keyword) in seed_keys:
            demand_signal += 12
        demand_signal = max(10, min(100, demand_signal))
        opportunity = signal_opportunity_score(demand_signal, published)
        tier, color, priority = classify_signal_tier(opportunity)
        rows[_key(keyword)] = {
            "keyword": keyword,
            "pc_search": "0",
            "mobile_search": "0",
            "total_search": "0",
            "monthly_blog_issue": "" if published is None else str(max(0, int(published))),
            "related_keywords": "|".join(related[:20]),
            "_tier_name": tier,
            "_tier_color": color,
            "_tier_priority": str(priority),
            "measurement_mode": "signal",
            "demand_signal": str(demand_signal),
            "opportunity_score": str(opportunity),
            "observed_at": observed_at,
            "source": "네이버·구글 자동완성 및 공개 블로그 발행량",
        }
        observed += 1
    if observed:
        _write_rows(path, rows)
    return {
        "seedCount": len(normalized_seeds),
        "candidateCount": total,
        "measuredCount": 0,
        "observedCount": observed,
        "unavailableCount": unavailable_supply,
        "failedKeywords": failed[:12],
        "catalogPath": path.name,
        "storedCount": len(rows),
        "mode": "signal",
    }
