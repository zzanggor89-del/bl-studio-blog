"""소통 자동화(댓글·공감·서로이웃) 작업 큐와 속도 조절.

대상 블로그 단위의 페이싱 규칙을 적용한다:

- 한 대상에서 공감 → 댓글 → 서로이웃 신청을 연속 처리
- 해당 대상의 마지막 동작이 끝난 뒤 min~max 초 균등 랜덤 대기
- 대상 사이 대기는 30초 하한 강제
- 플랫폼별 세션은 한 번에 하나만 실행되며 에디터 호스트가
  /api/engage/claim 으로 다음 작업 단위를 가져가 실행하고
  /api/engage/report 로 결과를 돌려준다.

이 모듈은 네트워크·파일 저장을 하지 않는 순수 상태 기계만 담당한다.
부수 효과(타겟 상태 갱신, 수집 결과 저장)는 app.py가 처리한다.
"""

from __future__ import annotations

import random
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable

PACE_NONE = "none"
PACE_POST = "post"

HARD_MIN_DELAY_SEC = 30
MAX_LOG_ENTRIES = 120
# 호스트가 작업을 가져간 뒤 응답이 없을 때 실패로 정리하기까지의 시간.
STALE_UNIT_SEC = 240.0


def clamp_delay_sec(min_sec: float, max_sec: float) -> tuple[float, float]:
    """댓글/공감 대기 범위를 30초 하한으로 보정한다."""
    low = max(float(HARD_MIN_DELAY_SEC), float(min_sec))
    high = max(low, float(max_sec))
    return low, high


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


class EngageRunner:
    """한 세션의 작업 단위 목록과 진행 상태를 관리한다."""

    def __init__(
        self,
        now_mono: Callable[[], float] = time.monotonic,
        now_epoch: Callable[[], float] = time.time,
        jitter: Callable[[float, float], float] = random.uniform,
    ) -> None:
        self._now_mono = now_mono
        self._now_epoch = now_epoch
        self._jitter = jitter
        self._lock = threading.RLock()
        self._reset()

    def _reset(self) -> None:
        self.running = False
        self.session_id = 0
        self.kind = ""
        self.units: list[dict[str, Any]] = []
        self.log: list[dict[str, str]] = []
        self.started_at = ""
        self.finished_at = ""
        self.stop_reason = ""
        self.speed = {"delayMinSec": HARD_MIN_DELAY_SEC, "delayMaxSec": HARD_MIN_DELAY_SEC}
        self._next_available: dict[str, float] = {PACE_POST: 0.0}

    # ------------------------------------------------------------------ 세션

    def start(
        self,
        units: list[dict[str, Any]],
        speed: dict[str, Any],
        kind: str = "engage",
    ) -> dict[str, Any]:
        if not units:
            raise ValueError("실행할 작업 단위가 없습니다.")
        with self._lock:
            if self.running:
                raise RuntimeError("이미 소통 자동화가 실행 중입니다.")
            self._reset()
            self.session_id = int(self._now_epoch())
            self.kind = kind
            low, high = clamp_delay_sec(speed.get("delayMinSec", HARD_MIN_DELAY_SEC), speed.get("delayMaxSec", HARD_MIN_DELAY_SEC))
            self.speed = {
                "delayMinSec": low,
                "delayMaxSec": high,
            }
            self.units = []
            for index, unit in enumerate(units):
                item = dict(unit)
                item["id"] = item.get("id") or f"u{self.session_id}-{index + 1}"
                item["status"] = "pending"
                item["reason"] = ""
                self.units.append(item)
            self.running = True
            self.started_at = utc_now_iso()
            self._log("info", f"소통 자동화 시작 · 작업 {len(self.units)}개")
            return self.state()

    def stop(self, reason: str = "사용자가 중지했습니다.") -> dict[str, Any]:
        with self._lock:
            if not self.running:
                return self.state()
            self.running = False
            self.stop_reason = reason
            self.finished_at = utc_now_iso()
            for unit in self.units:
                if unit.get("status") == "pending":
                    unit["status"] = "cancelled"
                elif unit.get("status") == "in_progress":
                    unit["status"] = "cancelled"
                    unit["reason"] = reason
            self._log("warn", f"중단됨 · {reason}")
            return self.state()

    # ------------------------------------------------------------------ 클레임

    def claim(self) -> dict[str, Any]:
        """호스트가 다음 작업 단위를 요청한다. 속도 제한이 여기서 적용된다."""
        with self._lock:
            if not self.running:
                return {"running": False, "unit": None}
            self._expire_stale_unit()
            # 한 번에 하나의 브라우저 작업만 허용한다. 호스트가 결과를
            # 보고하기 전에 다음 단위를 가져가면, 에디터 충돌·중복 댓글·
            # 순서 역전이 발생하므로 현재 작업이 끝날 때까지 기다린다.
            current = next((unit for unit in self.units if unit.get("status") == "in_progress"), None)
            if current is not None:
                return {
                    "running": True,
                    "unit": None,
                    "waitingReason": "in_progress",
                    "current": self._public_unit(current),
                }
            head = next((unit for unit in self.units if unit.get("status") == "pending"), None)
            if head is None:
                self._finish("모든 작업이 끝났습니다.")
                return {"running": False, "unit": None, "finished": True, "state": self.state()}
            pace = head.get("pace", PACE_NONE)
            now = self._now_mono()
            if pace != PACE_NONE:
                deadline = self._next_available.get(pace, 0.0)
                if now < deadline:
                    remaining = deadline - now
                    return {
                        "running": True,
                        "unit": None,
                        "waitingUntil": self._now_epoch() + remaining,
                        "waitingReason": "pace",
                    }
            head["status"] = "in_progress"
            head["startedMono"] = now
            head["startedAt"] = utc_now_iso()
            self._log("info", self._describe_unit(head))
            return {"running": True, "unit": self._public_unit(head)}

    # ------------------------------------------------------------------ 결과 보고

    def report(self, unit_id: str, outcome: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            unit = next((row for row in self.units if row.get("id") == unit_id), None)
            if unit is None:
                return {"ok": False, "error": "알 수 없는 작업 단위입니다."}
            ok = bool(outcome.get("ok"))
            skipped = bool(outcome.get("skipped"))
            reason = str(outcome.get("reason") or "").strip()
            if ok:
                unit["status"] = "skipped" if skipped else "done"
            else:
                unit["status"] = "error"
            unit["reason"] = reason
            unit["finishedAt"] = utc_now_iso()
            unit.pop("startedMono", None)
            now = self._now_mono()
            pace = unit.get("pace", PACE_NONE)
            delay_after_target = unit.get("delayAfterTarget")
            # 새 작업 큐는 대상의 마지막 동작에만 delayAfterTarget=true를
            # 부여한다. 필드가 없는 예전 복구 큐는 기존 post 페이싱을 유지한다.
            should_delay = bool(delay_after_target) if delay_after_target is not None else pace == PACE_POST
            if should_delay:
                delay = self._jitter(self.speed["delayMinSec"], self.speed["delayMaxSec"])
                self._next_available[PACE_POST] = now + delay
            level = "success" if ok and not skipped else ("info" if skipped else "error")
            label = {"done": "완료", "skipped": "건너뜀", "error": "실패"}.get(unit["status"], unit["status"])
            detail = f" — {reason}" if reason else ""
            self._log(level, f"[{label}] {unit.get('title') or unit.get('url') or unit.get('blogId')}{detail}")
            if outcome.get("dailyLimitReached"):
                self.stop("네이버 1일 이웃 신청 한도에 도달했습니다.")
            elif outcome.get("buddyAuthRequired"):
                skipped_buddies = 0
                for pending in self.units:
                    if pending.get("status") != "pending" or pending.get("type") != "buddy":
                        continue
                    pending["status"] = "skipped"
                    pending["reason"] = "네이버 서로이웃 팝업 재로그인 필요"
                    pending["finishedAt"] = utc_now_iso()
                    skipped_buddies += 1
                if skipped_buddies:
                    self._log(
                        "info",
                        f"서로이웃 팝업 인증이 만료되어 남은 이웃 신청 {skipped_buddies}건만 건너뜁니다.",
                    )
            return {"ok": True, "state": self.state()}

    # ------------------------------------------------------------------ 상태

    def state(self) -> dict[str, Any]:
        with self._lock:
            total = len(self.units)
            done = sum(1 for unit in self.units if unit.get("status") == "done")
            skipped = sum(1 for unit in self.units if unit.get("status") == "skipped")
            failed = sum(1 for unit in self.units if unit.get("status") == "error")
            cancelled = sum(1 for unit in self.units if unit.get("status") == "cancelled")
            current = next((unit for unit in self.units if unit.get("status") == "in_progress"), None)
            waiting_until = None
            if self.running and current is None:
                head = next((unit for unit in self.units if unit.get("status") == "pending"), None)
                if head is not None and head.get("pace", PACE_NONE) != PACE_NONE:
                    deadline = self._next_available.get(head.get("pace"), 0.0)
                    remaining = deadline - self._now_mono()
                    if remaining > 0:
                        waiting_until = self._now_epoch() + remaining
            return {
                "running": self.running,
                "kind": self.kind,
                "sessionId": self.session_id,
                "startedAt": self.started_at,
                "finishedAt": self.finished_at,
                "stopReason": self.stop_reason,
                "total": total,
                "done": done,
                "skipped": skipped,
                "failed": failed,
                "cancelled": cancelled,
                "completed": done + skipped + failed + cancelled,
                "current": self._public_unit(current) if current else None,
                "waitingUntil": waiting_until,
                "speed": dict(self.speed),
                "log": list(self.log[-60:]),
                "units": [self._public_unit(unit) for unit in self.units],
            }

    def mark_interrupted(self, reason: str = "앱이 다시 시작되어 중단되었습니다.") -> None:
        with self._lock:
            if not self.running:
                return
            self.running = False
            self.stop_reason = reason
            self.finished_at = utc_now_iso()
            for unit in self.units:
                if unit.get("status") in {"pending", "in_progress"}:
                    unit["status"] = "cancelled"
                    unit["reason"] = reason

    def recover_host_restart(self, reason: str = "에디터 호스트가 재시작되어 현재 작업을 재시도합니다.") -> dict[str, Any]:
        """Put work claimed by a crashed editor host back into the queue.

        The desktop watchdog calls this before starting a replacement host. A
        small retry cap prevents a permanently broken page from looping forever.
        """
        with self._lock:
            if not self.running:
                return self.state()
            recovered = 0
            failed = 0
            for unit in self.units:
                if unit.get("status") != "in_progress":
                    continue
                attempts = int(unit.get("hostRecoveryAttempts") or 0) + 1
                unit["hostRecoveryAttempts"] = attempts
                unit.pop("startedMono", None)
                if attempts > 3:
                    unit["status"] = "error"
                    unit["reason"] = f"{reason} 재시도 횟수를 초과했습니다."
                    unit["finishedAt"] = utc_now_iso()
                    failed += 1
                else:
                    unit["status"] = "pending"
                    unit["reason"] = f"{reason} ({attempts}/3)"
                    recovered += 1
            if recovered:
                self._log("warn", f"호스트 재시작 복구 · {recovered}개 작업을 대기열로 되돌렸습니다.")
            if failed:
                self._log("error", f"호스트 재시작 복구 실패 · {failed}개 작업이 실패 처리되었습니다.")
            state = self.state()
            state["recovered"] = recovered
            state["failedAfterRecovery"] = failed
            return state

    # ------------------------------------------------------------------ 남은 헬퍼

    def _finish(self, message: str) -> None:
        self.running = False
        self.finished_at = utc_now_iso()
        if not self.stop_reason:
            self.stop_reason = message
        self._log("success", message)

    def _expire_stale_unit(self) -> None:
        now = self._now_mono()
        for unit in self.units:
            if unit.get("status") != "in_progress":
                continue
            started_raw = unit.get("startedMono")
            started = float(started_raw) if started_raw is not None else now
            if now - started <= STALE_UNIT_SEC:
                continue
            unit["status"] = "error"
            unit["reason"] = "에디터 호스트 응답 시간 초과"
            unit["finishedAt"] = utc_now_iso()
            unit.pop("startedMono", None)
            self._log("error", f"[실패] {unit.get('title') or unit.get('url')} — 호스트 응답 시간 초과")

    def _describe_unit(self, unit: dict[str, Any]) -> str:
        title = unit.get("title") or unit.get("url") or unit.get("blogId") or unit.get("id")
        kind = unit.get("type")
        if kind == "collect":
            return "이웃 새글 목록을 수집합니다…"
        if kind == "buddy":
            return f"{title} 서로이웃 신청 중…"
        actions = []
        if unit.get("doLike"):
            actions.append("공감")
        if unit.get("doComment"):
            actions.append("댓글")
        return f"{title} · {'·'.join(actions) or '확인'} 진행 중…"

    def _public_unit(self, unit: dict[str, Any] | None) -> dict[str, Any] | None:
        if unit is None:
            return None
        return {key: value for key, value in unit.items() if key != "startedMono"}

    def _log(self, level: str, message: str) -> None:
        self.log.append({"time": utc_now_iso(), "level": level, "message": message})
        if len(self.log) > MAX_LOG_ENTRIES:
            del self.log[: len(self.log) - MAX_LOG_ENTRIES]
