from __future__ import annotations

import json
import math
import re
import sqlite3
import threading
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _number(value: Any) -> int:
    try:
        return max(0, int(float(str(value or 0).replace(",", ""))))
    except (TypeError, ValueError):
        return 0


class KeywordInsightStore:
    """Small SQLite-backed observation store for transparent keyword signals."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=15)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA busy_timeout=15000")
        return connection

    def _initialize(self) -> None:
        with closing(self._connect()) as connection:
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS keyword_snapshots (
                    keyword TEXT NOT NULL,
                    observed_date TEXT NOT NULL,
                    observed_at TEXT NOT NULL,
                    total_search INTEGER NOT NULL DEFAULT 0,
                    monthly_publish INTEGER NOT NULL DEFAULT 0,
                    demand_signal INTEGER NOT NULL DEFAULT 0,
                    opportunity INTEGER NOT NULL DEFAULT 0,
                    measurement_mode TEXT NOT NULL DEFAULT 'signal',
                    PRIMARY KEY(keyword, observed_date)
                );
                CREATE TABLE IF NOT EXISTS smartblock_checks (
                    keyword TEXT PRIMARY KEY,
                    checked_at TEXT NOT NULL,
                    result_json TEXT NOT NULL
                );
            """)

    def snapshot(self, rows: list[dict[str, Any]]) -> None:
        today = datetime.now().astimezone().date().isoformat()
        observed_at = _now()
        values = []
        for row in rows:
            keyword = re.sub(r"\s+", " ", str(row.get("keyword") or "")).strip()
            if not keyword:
                continue
            values.append((keyword, today, observed_at, _number(row.get("total_search")),
                           _number(row.get("monthly_blog_issue")), _number(row.get("demand_signal")),
                           _number(row.get("opportunity_score")), str(row.get("measurement_mode") or "signal")))
        if not values:
            return
        with self._lock, closing(self._connect()) as connection:
            connection.executemany("""
                INSERT INTO keyword_snapshots
                    (keyword, observed_date, observed_at, total_search, monthly_publish,
                     demand_signal, opportunity, measurement_mode)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(keyword, observed_date) DO UPDATE SET
                    observed_at=excluded.observed_at, total_search=excluded.total_search,
                    monthly_publish=excluded.monthly_publish, demand_signal=excluded.demand_signal,
                    opportunity=excluded.opportunity, measurement_mode=excluded.measurement_mode
            """, values)
            connection.commit()

    def history(self, keyword: str, limit: int = 30) -> list[dict[str, Any]]:
        with closing(self._connect()) as connection:
            rows = connection.execute("""
                SELECT * FROM keyword_snapshots WHERE keyword=?
                ORDER BY observed_date DESC LIMIT ?
            """, (keyword, max(1, min(limit, 90)))).fetchall()
        return [dict(row) for row in reversed(rows)]

    def histories(self, keywords: list[str], limit_per_keyword: int = 30) -> dict[str, list[dict[str, Any]]]:
        selected = [str(keyword) for keyword in keywords if str(keyword).strip()][:900]
        if not selected:
            return {}
        placeholders = ",".join("?" for _ in selected)
        with closing(self._connect()) as connection:
            rows = connection.execute(f"""
                SELECT * FROM keyword_snapshots WHERE keyword IN ({placeholders})
                ORDER BY keyword, observed_date DESC
            """, selected).fetchall()
        result: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            bucket = result.setdefault(str(row["keyword"]), [])
            if len(bucket) < max(1, min(limit_per_keyword, 90)):
                bucket.append(dict(row))
        return {keyword: list(reversed(items)) for keyword, items in result.items()}

    def cached_smartblock(self, keyword: str, max_age_hours: int = 12) -> dict[str, Any] | None:
        with closing(self._connect()) as connection:
            row = connection.execute("SELECT checked_at, result_json FROM smartblock_checks WHERE keyword=?", (keyword,)).fetchone()
        if not row:
            return None
        try:
            checked = datetime.fromisoformat(row["checked_at"])
            age = (datetime.now(timezone.utc).astimezone() - checked).total_seconds()
            if age > max_age_hours * 3600:
                return None
            return json.loads(row["result_json"])
        except (ValueError, TypeError, json.JSONDecodeError):
            return None

    def save_smartblock(self, keyword: str, result: dict[str, Any]) -> None:
        with self._lock, closing(self._connect()) as connection:
            connection.execute("""
                INSERT INTO smartblock_checks(keyword, checked_at, result_json) VALUES (?, ?, ?)
                ON CONFLICT(keyword) DO UPDATE SET checked_at=excluded.checked_at, result_json=excluded.result_json
            """, (keyword, result["checkedAt"], json.dumps(result, ensure_ascii=False)))
            connection.commit()


def golden_score(row: dict[str, Any], history: list[dict[str, Any]]) -> dict[str, Any]:
    """Explainable local score. It is intentionally not Gazet's private score."""
    total = _number(row.get("total_search"))
    supply = _number(row.get("monthly_blog_issue"))
    signal = _number(row.get("demand_signal"))
    opportunity = _number(row.get("opportunity_score"))
    # Blog topics benefit from meaningful demand, but a giant navigational
    # query is not automatically a useful article opportunity. The sweet spot
    # is around 10k-500k monthly searches and tapers outside that range.
    demand = max(4, min(35, round(35 - abs(math.log10(total + 1) - 5.1) * 10))) if total else min(35, round(signal * .35))
    supply_score = min(25, round(opportunity * .25))
    observations = len(history)
    persistence = min(15, 4 + observations * 2)
    trend_score = 5
    trend_label = "관찰 시작"
    if len(history) >= 2:
        first = history[0]
        last = history[-1]
        old = _number(first.get("total_search")) or _number(first.get("demand_signal"))
        new = _number(last.get("total_search")) or _number(last.get("demand_signal"))
        delta = (new - old) / max(1, old)
        if delta >= .15:
            trend_score, trend_label = 10, "상승"
        elif delta <= -.15:
            trend_score, trend_label = 2, "하락"
        else:
            trend_score, trend_label = 7, "꾸준"
    freshness = 15 if observations <= 1 else max(5, 15 - observations)
    score = max(0, min(100, demand + supply_score + persistence + trend_score + freshness))
    return {
        "goldenScore": score,
        "scoreBreakdown": {"demand": demand, "supplyOpportunity": supply_score, "freshness": freshness,
                           "persistence": persistence, "trend": trend_score},
        "trendLabel": trend_label,
        "observationDays": observations,
        "confidence": "측정" if row.get("measurement_mode") == "measured" else "추정",
        "saturation": round((supply * 100 / total), 2) if total else None,
    }


def smartblock_candidate(keyword: str, related: list[str], fetch: Callable[[str], str]) -> dict[str, Any]:
    checked_at = _now()
    url = f"https://search.naver.com/search.naver?where=nexearch&query={quote(keyword)}"
    signals: list[str] = []
    block_types: list[str] = []
    status = "unknown"
    confidence = 25
    try:
        html = fetch(url)
        lowered = html.casefold()
        markers = {
            "인기주제": ("fds-comps-right-image-text", "인기주제"),
            "VIEW·블로그": ("view_wrap", "sp_nreview", "blog.naver.com"),
            "지식·FAQ": ("related_question", "지식in", "kin.naver.com"),
        }
        for label, values in markers.items():
            if any(value.casefold() in lowered for value in values):
                block_types.append(label)
        if block_types:
            status, confidence = "candidate", min(90, 55 + len(block_types) * 10)
            signals.append("통합검색 HTML에서 주제형·콘텐츠형 블록 신호를 확인했습니다.")
        else:
            status, confidence = "not_observed", 55
            signals.append("현재 응답에서는 알려진 주제형 블록 표식을 찾지 못했습니다.")
    except Exception:
        signals.append("네이버 결과 응답을 읽지 못해 연관어 구조만으로 추정했습니다.")
        if len(related) >= 5:
            status, confidence = "candidate", 40
    if related:
        signals.append(f"연관 키워드 {len(related)}개가 확인됩니다.")
    return {
        "keyword": keyword, "status": status, "confidence": confidence,
        "blockTypes": block_types, "related": related[:12], "signals": signals,
        "checkedAt": checked_at, "searchUrl": url,
        "notice": "스마트블록 후보 진단은 공개 검색 화면 신호 기반 추정이며 네이버의 공식 판정이 아닙니다.",
    }
