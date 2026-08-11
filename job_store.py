from __future__ import annotations

import json
import re
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable


ACTIVE_STATUSES = {"queued", "running", "waiting_editor"}
TERMINAL_STATUSES = {"completed", "failed", "cancelled"}

PUBLISH_TRANSITIONS = {
    "QUEUED": {"LEASED", "CANCELLED"},
    "LEASED": {"SESSION_CHECKING", "FAILED_RETRYABLE", "FAILED_MANUAL", "CANCELLED"},
    "SESSION_CHECKING": {"LOGIN_REQUIRED", "EDITOR_READY", "FAILED_RETRYABLE", "FAILED_MANUAL"},
    "LOGIN_REQUIRED": {"SESSION_CHECKING", "FAILED_MANUAL", "CANCELLED"},
    "EDITOR_READY": {"CONTENT_FILLED", "FAILED_RETRYABLE", "FAILED_MANUAL"},
    "CONTENT_FILLED": {"MEDIA_FILLED", "FAILED_RETRYABLE", "FAILED_MANUAL"},
    "MEDIA_FILLED": {"METADATA_FILLED", "FAILED_RETRYABLE", "FAILED_MANUAL"},
    "METADATA_FILLED": {"PREVIEW_VERIFIED", "FAILED_RETRYABLE", "FAILED_MANUAL"},
    "PREVIEW_VERIFIED": {"SUBMITTING", "FAILED_RETRYABLE", "FAILED_MANUAL"},
    "SUBMITTING": {"SUBMITTED_UNCONFIRMED", "PUBLISHED", "FAILED_MANUAL"},
    "SUBMITTED_UNCONFIRMED": {"PUBLISHED", "FAILED_RETRYABLE", "FAILED_MANUAL"},
    "FAILED_RETRYABLE": {"QUEUED", "CANCELLED"},
    "FAILED_MANUAL": {"QUEUED", "CANCELLED"},
    "PUBLISHED": set(),
    "CANCELLED": set(),
}

LEASED_EXECUTION_STATES = {
    "LEASED", "SESSION_CHECKING", "EDITOR_READY", "CONTENT_FILLED",
    "MEDIA_FILLED", "METADATA_FILLED", "PREVIEW_VERIFIED", "SUBMITTING",
}

PUBLISH_EXECUTION_ORDER = (
    "LEASED", "SESSION_CHECKING", "EDITOR_READY", "CONTENT_FILLED",
    "MEDIA_FILLED", "METADATA_FILLED", "PREVIEW_VERIFIED", "SUBMITTING",
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _json(value: Any) -> str:
    return json.dumps(value if value is not None else {}, ensure_ascii=False, separators=(",", ":"))


def _decode(value: str | None, fallback: Any) -> Any:
    if not value:
        return fallback
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return fallback


class JobStore:
    """Thread-safe local job ledger with restart recovery.

    Content continues to live in the existing JSON documents for backwards
    compatibility. Long-running work, progress, failures, and editor hand-off
    state are centralized here so the desktop shell and web UI share one truth.
    """

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path, timeout=10, check_same_thread=False)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 10000")
        return connection

    @contextmanager
    def _session(self):
        connection = self._connect()
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._lock, self._session() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute("PRAGMA synchronous = NORMAL")
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY,
                    kind TEXT NOT NULL,
                    keyword TEXT NOT NULL DEFAULT '',
                    platform TEXT NOT NULL DEFAULT 'all',
                    status TEXT NOT NULL DEFAULT 'queued',
                    stage TEXT NOT NULL DEFAULT 'queued',
                    stage_label TEXT NOT NULL DEFAULT '작업 시작 대기 중',
                    progress INTEGER NOT NULL DEFAULT 0,
                    current_index INTEGER NOT NULL DEFAULT 0,
                    total INTEGER NOT NULL DEFAULT 1,
                    completed INTEGER NOT NULL DEFAULT 0,
                    skipped INTEGER NOT NULL DEFAULT 0,
                    title TEXT NOT NULL DEFAULT '',
                    draft_id TEXT NOT NULL DEFAULT '',
                    queue_id TEXT NOT NULL DEFAULT '',
                    error TEXT NOT NULL DEFAULT '',
                    recoverable INTEGER NOT NULL DEFAULT 0,
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    started_at TEXT,
                    finished_at TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_jobs_status_updated
                    ON jobs(status, updated_at DESC);
                CREATE INDEX IF NOT EXISTS idx_jobs_draft_platform
                    ON jobs(draft_id, platform, updated_at DESC);
                CREATE TABLE IF NOT EXISTS job_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id TEXT NOT NULL,
                    stage TEXT NOT NULL,
                    status TEXT NOT NULL,
                    message TEXT NOT NULL DEFAULT '',
                    progress INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(job_id) REFERENCES jobs(id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_job_events_job
                    ON job_events(job_id, id DESC);
                CREATE TABLE IF NOT EXISTS migrations (
                    name TEXT PRIMARY KEY,
                    applied_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS draft_checkpoints (
                    pipeline_id TEXT NOT NULL,
                    stage TEXT NOT NULL,
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (pipeline_id, stage)
                );
                CREATE INDEX IF NOT EXISTS idx_draft_checkpoints_pipeline
                    ON draft_checkpoints(pipeline_id, updated_at DESC);
                CREATE TABLE IF NOT EXISTS usage_ledger (
                    usage_key TEXT PRIMARY KEY,
                    job_id TEXT NOT NULL DEFAULT '',
                    article_id TEXT NOT NULL DEFAULT '',
                    stage TEXT NOT NULL DEFAULT '',
                    purpose TEXT NOT NULL,
                    provider TEXT NOT NULL DEFAULT '',
                    model TEXT NOT NULL DEFAULT '',
                    request_count INTEGER NOT NULL DEFAULT 1,
                    input_tokens INTEGER NOT NULL DEFAULT 0,
                    output_tokens INTEGER NOT NULL DEFAULT 0,
                    estimated_cost_usd REAL NOT NULL DEFAULT 0,
                    actual_cost_usd REAL NOT NULL DEFAULT 0,
                    cost_status TEXT NOT NULL DEFAULT 'estimated',
                    status TEXT NOT NULL DEFAULT 'completed',
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_usage_ledger_job
                    ON usage_ledger(job_id, updated_at DESC);
                CREATE INDEX IF NOT EXISTS idx_usage_ledger_article
                    ON usage_ledger(article_id, updated_at DESC);

                CREATE TABLE IF NOT EXISTS articles (
                    article_id TEXT PRIMARY KEY,
                    keyword TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL DEFAULT '',
                    topic_risk TEXT NOT NULL DEFAULT 'normal',
                    content_state TEXT NOT NULL DEFAULT 'NEW',
                    current_revision_hash TEXT NOT NULL DEFAULT '',
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS source_records (
                    article_id TEXT NOT NULL,
                    source_id TEXT NOT NULL,
                    canonical_url TEXT NOT NULL DEFAULT '',
                    source_type TEXT NOT NULL DEFAULT 'web',
                    official INTEGER NOT NULL DEFAULT 0,
                    authority_tier TEXT NOT NULL DEFAULT 'B',
                    jurisdiction TEXT NOT NULL DEFAULT '',
                    published_at TEXT NOT NULL DEFAULT '',
                    updated_at_source TEXT NOT NULL DEFAULT '',
                    accessed_at TEXT NOT NULL DEFAULT '',
                    valid_until TEXT NOT NULL DEFAULT '',
                    freshness TEXT NOT NULL DEFAULT 'undated',
                    access_status TEXT NOT NULL DEFAULT '',
                    content_hash TEXT NOT NULL DEFAULT '',
                    usable_as_evidence INTEGER NOT NULL DEFAULT 0,
                    background_only INTEGER NOT NULL DEFAULT 1,
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    PRIMARY KEY(article_id, source_id),
                    FOREIGN KEY(article_id) REFERENCES articles(article_id) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS evidence_items (
                    article_id TEXT NOT NULL,
                    evidence_id TEXT NOT NULL,
                    source_id TEXT NOT NULL,
                    excerpt_hash TEXT NOT NULL DEFAULT '',
                    excerpt TEXT NOT NULL DEFAULT '',
                    locator_json TEXT NOT NULL DEFAULT '{}',
                    support_scope TEXT NOT NULL DEFAULT 'candidate',
                    freshness TEXT NOT NULL DEFAULT 'undated',
                    valid_until TEXT NOT NULL DEFAULT '',
                    retrieved_at TEXT NOT NULL DEFAULT '',
                    usable INTEGER NOT NULL DEFAULT 0,
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    PRIMARY KEY(article_id, evidence_id),
                    FOREIGN KEY(article_id, source_id) REFERENCES source_records(article_id, source_id) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS claims (
                    article_id TEXT NOT NULL,
                    claim_id TEXT NOT NULL,
                    statement TEXT NOT NULL,
                    claim_type TEXT NOT NULL DEFAULT 'general_fact',
                    risk_level TEXT NOT NULL DEFAULT 'medium',
                    status TEXT NOT NULL DEFAULT 'candidate',
                    uncertainty TEXT NOT NULL DEFAULT 'insufficient',
                    jurisdiction TEXT NOT NULL DEFAULT '',
                    numeric_tokens_json TEXT NOT NULL DEFAULT '[]',
                    must_preserve_json TEXT NOT NULL DEFAULT '[]',
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    PRIMARY KEY(article_id, claim_id),
                    FOREIGN KEY(article_id) REFERENCES articles(article_id) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS claim_evidence (
                    article_id TEXT NOT NULL,
                    claim_id TEXT NOT NULL,
                    evidence_id TEXT NOT NULL,
                    relation TEXT NOT NULL DEFAULT 'supports',
                    exact_value_supported INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY(article_id, claim_id, evidence_id),
                    FOREIGN KEY(article_id, claim_id) REFERENCES claims(article_id, claim_id) ON DELETE CASCADE,
                    FOREIGN KEY(article_id, evidence_id) REFERENCES evidence_items(article_id, evidence_id) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS documents (
                    article_id TEXT NOT NULL,
                    platform TEXT NOT NULL,
                    revision_hash TEXT NOT NULL,
                    schema_version INTEGER NOT NULL DEFAULT 3,
                    document_json TEXT NOT NULL DEFAULT '{}',
                    quality_state TEXT NOT NULL DEFAULT 'pass_unapproved',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(article_id, platform, revision_hash),
                    FOREIGN KEY(article_id) REFERENCES articles(article_id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_documents_current
                    ON documents(article_id, platform, updated_at DESC);
                CREATE TABLE IF NOT EXISTS image_assets (
                    article_id TEXT NOT NULL,
                    asset_id TEXT NOT NULL,
                    concept_id TEXT NOT NULL DEFAULT '',
                    local_path TEXT NOT NULL DEFAULT '',
                    semantic_intent TEXT NOT NULL DEFAULT '',
                    subject TEXT NOT NULL DEFAULT '',
                    scene_purpose TEXT NOT NULL DEFAULT '',
                    prompt_hash TEXT NOT NULL DEFAULT '',
                    perceptual_hash TEXT NOT NULL DEFAULT '',
                    actual_description TEXT NOT NULL DEFAULT '',
                    ocr_text TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'generated',
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    PRIMARY KEY(article_id, asset_id),
                    FOREIGN KEY(article_id) REFERENCES articles(article_id) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS image_placements (
                    article_id TEXT NOT NULL,
                    platform TEXT NOT NULL,
                    asset_id TEXT NOT NULL,
                    target_section_id TEXT NOT NULL,
                    after_block_id TEXT NOT NULL DEFAULT '',
                    fit_score REAL NOT NULL DEFAULT 0,
                    decision TEXT NOT NULL DEFAULT 'review',
                    caption TEXT NOT NULL DEFAULT '',
                    alt TEXT NOT NULL DEFAULT '',
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    PRIMARY KEY(article_id, platform, asset_id),
                    FOREIGN KEY(article_id, asset_id) REFERENCES image_assets(article_id, asset_id) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS product_identity_revisions (
                    article_id TEXT NOT NULL,
                    identity_revision_hash TEXT NOT NULL,
                    parent_revision_hash TEXT NOT NULL DEFAULT '',
                    schema_version INTEGER NOT NULL DEFAULT 1,
                    payload_json TEXT NOT NULL CHECK(json_valid(payload_json)),
                    created_at TEXT NOT NULL,
                    created_by TEXT NOT NULL DEFAULT 'pipeline',
                    PRIMARY KEY(article_id, identity_revision_hash),
                    FOREIGN KEY(article_id) REFERENCES articles(article_id) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS image_manifest_revisions (
                    article_id TEXT NOT NULL,
                    manifest_revision_hash TEXT NOT NULL,
                    parent_manifest_revision_hash TEXT NOT NULL DEFAULT '',
                    document_revision_hash TEXT NOT NULL,
                    identity_revision_hash TEXT NOT NULL,
                    lifecycle TEXT NOT NULL CHECK(lifecycle IN ('draft','active','superseded','abandoned')),
                    readiness TEXT NOT NULL CHECK(readiness IN ('incomplete','partial','ready','human_hold','failed')),
                    payload_json TEXT NOT NULL CHECK(json_valid(payload_json)),
                    created_at TEXT NOT NULL,
                    activated_at TEXT NOT NULL DEFAULT '',
                    superseded_at TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY(article_id, manifest_revision_hash),
                    FOREIGN KEY(article_id) REFERENCES articles(article_id) ON DELETE CASCADE,
                    FOREIGN KEY(article_id, identity_revision_hash)
                        REFERENCES product_identity_revisions(article_id, identity_revision_hash)
                );
                CREATE INDEX IF NOT EXISTS idx_image_manifest_readiness
                    ON image_manifest_revisions(article_id, readiness, lifecycle);
                CREATE TABLE IF NOT EXISTS manifest_slot_bindings (
                    article_id TEXT NOT NULL,
                    manifest_revision_hash TEXT NOT NULL,
                    slot_id TEXT NOT NULL,
                    slot_order INTEGER NOT NULL CHECK(slot_order >= 0),
                    layout_role TEXT NOT NULL CHECK(layout_role IN ('hero','body')),
                    semantic_intent TEXT NOT NULL,
                    target_section_id TEXT NOT NULL DEFAULT '',
                    source_policy TEXT NOT NULL CHECK(source_policy IN ('direct_verified_product_asset','reference_asset','context_only')),
                    production_mode TEXT NOT NULL CHECK(production_mode IN ('direct_copy','deterministic_composite','generated_scene','reference_guided_scene')),
                    binding_state TEXT NOT NULL CHECK(binding_state IN ('unbound','validated','rejected','human_hold')),
                    selected_asset_id TEXT NOT NULL DEFAULT '',
                    payload_json TEXT NOT NULL CHECK(json_valid(payload_json)),
                    PRIMARY KEY(article_id, manifest_revision_hash, slot_id),
                    FOREIGN KEY(article_id, manifest_revision_hash)
                        REFERENCES image_manifest_revisions(article_id, manifest_revision_hash) ON DELETE CASCADE
                );
                CREATE UNIQUE INDEX IF NOT EXISTS uq_manifest_one_hero
                    ON manifest_slot_bindings(article_id, manifest_revision_hash)
                    WHERE layout_role='hero';
                CREATE TABLE IF NOT EXISTS article_active_manifests (
                    article_id TEXT PRIMARY KEY,
                    manifest_revision_hash TEXT NOT NULL,
                    pointer_version INTEGER NOT NULL CHECK(pointer_version >= 1),
                    activated_at TEXT NOT NULL,
                    FOREIGN KEY(article_id, manifest_revision_hash)
                        REFERENCES image_manifest_revisions(article_id, manifest_revision_hash)
                );
                CREATE TABLE IF NOT EXISTS image_execution_records (
                    execution_id TEXT PRIMARY KEY,
                    article_id TEXT NOT NULL,
                    manifest_revision_hash TEXT NOT NULL,
                    slot_id TEXT NOT NULL,
                    operation TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL UNIQUE,
                    state TEXT NOT NULL CHECK(state IN ('pending','running','validated','rejected','human_hold','ambiguous_outcome','failed')),
                    attempt_count INTEGER NOT NULL DEFAULT 0,
                    asset_id TEXT NOT NULL DEFAULT '',
                    request_hash TEXT NOT NULL,
                    error_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY(article_id, manifest_revision_hash, slot_id)
                        REFERENCES manifest_slot_bindings(article_id, manifest_revision_hash, slot_id) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS platform_render_executions (
                    article_id TEXT NOT NULL,
                    manifest_revision_hash TEXT NOT NULL,
                    platform TEXT NOT NULL CHECK(platform IN ('naver','tistory')),
                    state TEXT NOT NULL CHECK(state IN ('queued','running','rendered','verified','failed')),
                    attempt_count INTEGER NOT NULL DEFAULT 0,
                    idempotency_key TEXT NOT NULL UNIQUE,
                    error_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(article_id, manifest_revision_hash, platform),
                    FOREIGN KEY(article_id, manifest_revision_hash)
                        REFERENCES image_manifest_revisions(article_id, manifest_revision_hash) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS publish_packages (
                    article_id TEXT NOT NULL,
                    platform TEXT NOT NULL CHECK(platform IN ('naver','tistory')),
                    document_revision_hash TEXT NOT NULL,
                    manifest_revision_hash TEXT NOT NULL,
                    settings_hash TEXT NOT NULL,
                    package_hash TEXT NOT NULL,
                    payload_json TEXT NOT NULL CHECK(json_valid(payload_json)),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(
                        article_id, platform, document_revision_hash,
                        manifest_revision_hash, settings_hash
                    ),
                    FOREIGN KEY(article_id, manifest_revision_hash)
                        REFERENCES image_manifest_revisions(article_id, manifest_revision_hash)
                );
                CREATE UNIQUE INDEX IF NOT EXISTS uq_publish_package_hash
                    ON publish_packages(package_hash);
                CREATE INDEX IF NOT EXISTS idx_publish_packages_article
                    ON publish_packages(article_id, platform, updated_at DESC);
                CREATE TABLE IF NOT EXISTS outbox_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_key TEXT NOT NULL UNIQUE,
                    event_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL CHECK(json_valid(payload_json)),
                    state TEXT NOT NULL CHECK(state IN ('pending','processing','processed','dead_letter')),
                    attempts INTEGER NOT NULL DEFAULT 0,
                    available_at TEXT NOT NULL,
                    locked_by TEXT NOT NULL DEFAULT '',
                    locked_at TEXT NOT NULL DEFAULT '',
                    last_error TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_outbox_due
                    ON outbox_events(state, available_at, event_id);
                CREATE TABLE IF NOT EXISTS human_reviews (
                    review_id TEXT PRIMARY KEY,
                    article_id TEXT NOT NULL,
                    platform TEXT NOT NULL,
                    reviewer_id TEXT NOT NULL,
                    decision TEXT NOT NULL,
                    approved_revision_hash TEXT NOT NULL DEFAULT '',
                    review_types_json TEXT NOT NULL DEFAULT '[]',
                    notes TEXT NOT NULL DEFAULT '',
                    approved_at TEXT NOT NULL DEFAULT '',
                    invalidated_at TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(article_id) REFERENCES articles(article_id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_human_reviews_article
                    ON human_reviews(article_id, platform, created_at DESC);
                CREATE TABLE IF NOT EXISTS publish_jobs (
                    publish_job_id TEXT PRIMARY KEY,
                    article_id TEXT NOT NULL,
                    platform TEXT NOT NULL,
                    revision_hash TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL UNIQUE,
                    state TEXT NOT NULL DEFAULT 'QUEUED',
                    scheduled_at_utc TEXT NOT NULL DEFAULT '',
                    schedule_timezone TEXT NOT NULL DEFAULT 'Asia/Seoul',
                    desired_settings_json TEXT NOT NULL DEFAULT '{}',
                    lease_owner TEXT NOT NULL DEFAULT '',
                    lease_until TEXT NOT NULL DEFAULT '',
                    attempt_count INTEGER NOT NULL DEFAULT 0,
                    remote_post_id TEXT NOT NULL DEFAULT '',
                    remote_post_url TEXT NOT NULL DEFAULT '',
                    error_code TEXT NOT NULL DEFAULT '',
                    error_message TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY(article_id) REFERENCES articles(article_id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_publish_jobs_due
                    ON publish_jobs(state, scheduled_at_utc, lease_until);
                CREATE INDEX IF NOT EXISTS idx_publish_jobs_article
                    ON publish_jobs(article_id, platform, updated_at DESC);
                CREATE TABLE IF NOT EXISTS publish_attempts (
                    attempt_id TEXT PRIMARY KEY,
                    publish_job_id TEXT NOT NULL,
                    attempt_no INTEGER NOT NULL,
                    from_state TEXT NOT NULL DEFAULT '',
                    to_state TEXT NOT NULL DEFAULT '',
                    event TEXT NOT NULL DEFAULT '',
                    remote_post_id TEXT NOT NULL DEFAULT '',
                    remote_post_url TEXT NOT NULL DEFAULT '',
                    manifest_json TEXT NOT NULL DEFAULT '{}',
                    verification_json TEXT NOT NULL DEFAULT '{}',
                    error_code TEXT NOT NULL DEFAULT '',
                    error_message TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(publish_job_id) REFERENCES publish_jobs(publish_job_id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_publish_attempts_job
                    ON publish_attempts(publish_job_id, created_at DESC);
                """
            )
            self._migrate_manifest_slot_production_modes(connection)

    @staticmethod
    def _migrate_manifest_slot_production_modes(connection: sqlite3.Connection) -> None:
        """Expand the immutable slot contract without discarding old revisions."""
        row = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='manifest_slot_bindings'"
        ).fetchone()
        table_sql = str((row[0] if row else "") or "")
        if not table_sql:
            return
        if "reference_guided_scene" in table_sql:
            connection.execute(
                "INSERT OR REPLACE INTO migrations(name, applied_at) VALUES (?, ?)",
                ("manifest-slot-reference-guided-scene-v1", _now_iso()),
            )
            return

        # SQLite cannot alter a CHECK expression in place. Rebuild the exact
        # table atomically with foreign keys paused, then verify the complete
        # graph before normal writes resume.
        connection.commit()
        connection.execute("PRAGMA foreign_keys = OFF")
        try:
            connection.executescript(
                """
                BEGIN IMMEDIATE;
                DROP TABLE IF EXISTS manifest_slot_bindings_new;
                CREATE TABLE manifest_slot_bindings_new (
                    article_id TEXT NOT NULL,
                    manifest_revision_hash TEXT NOT NULL,
                    slot_id TEXT NOT NULL,
                    slot_order INTEGER NOT NULL CHECK(slot_order >= 0),
                    layout_role TEXT NOT NULL CHECK(layout_role IN ('hero','body')),
                    semantic_intent TEXT NOT NULL,
                    target_section_id TEXT NOT NULL DEFAULT '',
                    source_policy TEXT NOT NULL CHECK(source_policy IN ('direct_verified_product_asset','reference_asset','context_only')),
                    production_mode TEXT NOT NULL CHECK(production_mode IN ('direct_copy','deterministic_composite','generated_scene','reference_guided_scene')),
                    binding_state TEXT NOT NULL CHECK(binding_state IN ('unbound','validated','rejected','human_hold')),
                    selected_asset_id TEXT NOT NULL DEFAULT '',
                    payload_json TEXT NOT NULL CHECK(json_valid(payload_json)),
                    PRIMARY KEY(article_id, manifest_revision_hash, slot_id),
                    FOREIGN KEY(article_id, manifest_revision_hash)
                        REFERENCES image_manifest_revisions(article_id, manifest_revision_hash) ON DELETE CASCADE
                );
                INSERT INTO manifest_slot_bindings_new(
                    article_id, manifest_revision_hash, slot_id, slot_order,
                    layout_role, semantic_intent, target_section_id, source_policy,
                    production_mode, binding_state, selected_asset_id, payload_json
                )
                SELECT
                    article_id, manifest_revision_hash, slot_id, slot_order,
                    layout_role, semantic_intent, target_section_id, source_policy,
                    production_mode, binding_state, selected_asset_id, payload_json
                FROM manifest_slot_bindings;
                DROP TABLE manifest_slot_bindings;
                ALTER TABLE manifest_slot_bindings_new RENAME TO manifest_slot_bindings;
                CREATE UNIQUE INDEX uq_manifest_one_hero
                    ON manifest_slot_bindings(article_id, manifest_revision_hash)
                    WHERE layout_role='hero';
                COMMIT;
                """
            )
        except Exception:
            if connection.in_transaction:
                connection.rollback()
            raise
        finally:
            connection.execute("PRAGMA foreign_keys = ON")
        violations = connection.execute("PRAGMA foreign_key_check").fetchall()
        relevant_violations = [
            row for row in violations
            if str(row[0]) in {"manifest_slot_bindings", "image_execution_records"}
        ]
        if relevant_violations:
            raise sqlite3.IntegrityError(
                "foreign key violations after manifest slot migration: "
                f"{len(relevant_violations)}"
            )
        connection.execute(
            "INSERT OR REPLACE INTO migrations(name, applied_at) VALUES (?, ?)",
            ("manifest-slot-reference-guided-scene-v1", _now_iso()),
        )

    @staticmethod
    def _row(row: sqlite3.Row | None) -> dict[str, Any]:
        if row is None:
            return {}
        item = dict(row)
        item["metadata"] = _decode(item.pop("metadata_json", "{}"), {})
        for name in ("progress", "current_index", "total", "completed", "skipped"):
            item[name] = int(item.get(name) or 0)
        item["recoverable"] = bool(item.get("recoverable"))
        aliases = {
            "stage_label": "stageLabel",
            "current_index": "currentIndex",
            "draft_id": "draftId",
            "queue_id": "queueId",
            "created_at": "createdAt",
            "updated_at": "updatedAt",
            "started_at": "startedAt",
            "finished_at": "finishedAt",
            "skipped": "skippedCount",
        }
        for source, target in aliases.items():
            item[target] = item.pop(source, None)
        return item

    def create_job(
        self,
        *,
        kind: str,
        keyword: str = "",
        platform: str = "all",
        total: int = 1,
        metadata: dict[str, Any] | None = None,
        job_id: str | None = None,
        status: str = "queued",
        stage: str = "queued",
        stage_label: str = "작업 시작 대기 중",
        draft_id: str = "",
        queue_id: str = "",
        title: str = "",
    ) -> dict[str, Any]:
        identifier = job_id or str(uuid.uuid4())
        now = _now_iso()
        with self._lock, self._session() as connection:
            connection.execute(
                """INSERT OR REPLACE INTO jobs (
                    id, kind, keyword, platform, status, stage, stage_label,
                    progress, current_index, total, completed, skipped, title,
                    draft_id, queue_id, error, recoverable, metadata_json,
                    created_at, updated_at, started_at, finished_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', 0, ?, ?, ?, NULL, NULL)""",
                (
                    identifier,
                    kind,
                    keyword,
                    platform,
                    status,
                    stage,
                    stage_label,
                    0,
                    0,
                    max(1, int(total or 1)),
                    0,
                    0,
                    title,
                    draft_id,
                    queue_id,
                    _json(metadata),
                    now,
                    now,
                ),
            )
            self._event(connection, identifier, stage, status, stage_label, 0)
        return self.get_job(identifier)

    def _event(
        self,
        connection: sqlite3.Connection,
        job_id: str,
        stage: str,
        status: str,
        message: str,
        progress: int,
    ) -> None:
        connection.execute(
            "INSERT INTO job_events(job_id, stage, status, message, progress, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (job_id, stage, status, message[:500], max(0, min(100, int(progress))), _now_iso()),
        )

    def update_job(self, job_id: str, **changes: Any) -> dict[str, Any]:
        current = self.get_job(job_id)
        if not current:
            return {}
        mapping = {
            "stageLabel": "stage_label",
            "currentIndex": "current_index",
            "draftId": "draft_id",
            "queueId": "queue_id",
            "skippedCount": "skipped",
            "startedAt": "started_at",
            "finishedAt": "finished_at",
        }
        allowed = {
            "keyword", "platform", "status", "stage", "stage_label", "progress",
            "current_index", "total", "completed", "skipped", "title", "draft_id",
            "queue_id", "error", "recoverable", "metadata_json", "started_at", "finished_at",
        }
        fields: dict[str, Any] = {}
        metadata = dict(current.get("metadata") or {})
        metadata_changes = changes.pop("metadata", None)
        if isinstance(metadata_changes, dict):
            metadata.update(metadata_changes)
        if isinstance(changes.get("result"), dict):
            metadata["result"] = changes.pop("result")
        for key, value in changes.items():
            column = mapping.get(key, key)
            if column in allowed:
                fields[column] = value
            elif key not in {"id", "createdAt", "updatedAt"}:
                metadata[key] = value
        fields["metadata_json"] = _json(metadata)
        fields["updated_at"] = _now_iso()
        status = str(fields.get("status") or current.get("status") or "queued")
        if status == "running" and not current.get("startedAt"):
            fields.setdefault("started_at", _now_iso())
        if status in TERMINAL_STATUSES:
            fields.setdefault("finished_at", _now_iso())
        if "progress" in fields:
            fields["progress"] = max(0, min(100, int(fields["progress"] or 0)))
        if "recoverable" in fields:
            fields["recoverable"] = 1 if fields["recoverable"] else 0
        assignments = ", ".join(f"{name} = ?" for name in fields)
        values = list(fields.values()) + [job_id]
        with self._lock, self._session() as connection:
            connection.execute(f"UPDATE jobs SET {assignments} WHERE id = ?", values)
            updated = {**current, **changes}
            stage = str(fields.get("stage") or updated.get("stage") or "queued")
            label = str(fields.get("stage_label") or updated.get("stageLabel") or "")
            progress = int(fields.get("progress") if "progress" in fields else updated.get("progress") or 0)
            self._event(connection, job_id, stage, status, label, progress)
        return self.get_job(job_id)

    def get_job(self, job_id: str) -> dict[str, Any]:
        with self._lock, self._session() as connection:
            row = connection.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return self._row(row)

    def list_jobs(
        self,
        *,
        statuses: Iterable[str] | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        query = "SELECT * FROM jobs"
        params: list[Any] = []
        status_list = [str(item) for item in (statuses or []) if str(item)]
        if status_list:
            query += " WHERE status IN (" + ",".join("?" for _ in status_list) + ")"
            params.extend(status_list)
        query += " ORDER BY updated_at DESC LIMIT ?"
        params.append(max(1, min(int(limit or 50), 500)))
        with self._lock, self._session() as connection:
            rows = connection.execute(query, params).fetchall()
        return [self._row(row) for row in rows]

    def delete_jobs(
        self,
        *,
        ids: Iterable[str] | None = None,
        statuses: Iterable[str] | None = None,
        include_active: bool = False,
    ) -> int:
        """Delete job ledger rows without touching drafts, queue items, or media.

        The work-status screen is a progress ledger, not the content store. Keep
        its cleanup separate so a user can clear stale rows safely while the
        generated article and images remain available in the other screens.
        Active editor/generator jobs are protected by default.
        """
        id_list = [str(item).strip() for item in (ids or []) if str(item).strip()]
        status_list = [str(item).strip() for item in (statuses or []) if str(item).strip()]
        if not id_list and not status_list:
            return 0
        clauses: list[str] = []
        params: list[Any] = []
        if id_list:
            clauses.append("id IN (" + ",".join("?" for _ in id_list) + ")")
            params.extend(id_list)
        if status_list:
            clauses.append("status IN (" + ",".join("?" for _ in status_list) + ")")
            params.extend(status_list)
        where = " OR ".join(clauses)
        if not include_active:
            protected = sorted(ACTIVE_STATUSES)
            where = f"({where}) AND status NOT IN (" + ",".join("?" for _ in protected) + ")"
            params.extend(protected)
        with self._lock, self._session() as connection:
            result = connection.execute(f"DELETE FROM jobs WHERE {where}", params)
            return int(result.rowcount or 0)

    def delete_articles(self, article_ids: Iterable[str]) -> int:
        """Delete article-ledger rows and every dependent record atomically."""
        ids = [str(item).strip() for item in article_ids if str(item).strip()]
        if not ids:
            return 0
        placeholders = ",".join("?" for _ in ids)
        with self._lock, self._session() as connection:
            result = connection.execute(
                f"DELETE FROM articles WHERE article_id IN ({placeholders})",
                ids,
            )
            return int(result.rowcount or 0)

    def events(self, job_id: str, limit: int = 30) -> list[dict[str, Any]]:
        with self._lock, self._session() as connection:
            rows = connection.execute(
                "SELECT stage, status, message, progress, created_at FROM job_events WHERE job_id = ? ORDER BY id DESC LIMIT ?",
                (job_id, max(1, min(int(limit or 30), 200))),
            ).fetchall()
        return [dict(row) for row in rows]

    def latest_for_draft(self, draft_id: str, platform: str = "") -> dict[str, Any]:
        query = "SELECT * FROM jobs WHERE draft_id = ?"
        params: list[Any] = [draft_id]
        if platform:
            query += " AND platform = ?"
            params.append(platform)
        query += " ORDER BY updated_at DESC LIMIT 1"
        with self._lock, self._session() as connection:
            row = connection.execute(query, params).fetchone()
        return self._row(row)

    def recover_interrupted(self) -> int:
        """Move orphaned in-memory work to an explicit recoverable state."""
        now = _now_iso()
        with self._lock, self._session() as connection:
            rows = connection.execute(
                "SELECT id, progress FROM jobs WHERE status IN ('queued', 'running')"
            ).fetchall()
            for row in rows:
                connection.execute(
                    """UPDATE jobs SET status='interrupted', stage='interrupted',
                    stage_label='프로그램 재시작 후 복구 대기', recoverable=1,
                    updated_at=?, finished_at=? WHERE id=?""",
                    (now, now, row["id"]),
                )
                self._event(
                    connection,
                    row["id"],
                    "interrupted",
                    "interrupted",
                    "프로그램 재시작 후 복구 대기",
                    int(row["progress"] or 0),
                )
        return len(rows)

    def migration_done(self, name: str) -> bool:
        with self._lock, self._session() as connection:
            row = connection.execute("SELECT 1 FROM migrations WHERE name = ?", (name,)).fetchone()
        return bool(row)

    def mark_migration(self, name: str) -> None:
        with self._lock, self._session() as connection:
            connection.execute(
                "INSERT OR REPLACE INTO migrations(name, applied_at) VALUES (?, ?)",
                (name, _now_iso()),
            )

    def backup_database(self, destination: str | Path) -> str:
        """Create a transactionally consistent SQLite backup."""
        target = Path(destination)
        target.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            source = sqlite3.connect(self.db_path)
            backup = sqlite3.connect(target)
            try:
                source.backup(backup)
            finally:
                backup.close()
                source.close()
        return str(target)

    def summary(self) -> dict[str, Any]:
        with self._lock, self._session() as connection:
            rows = connection.execute(
                "SELECT status, COUNT(*) AS count FROM jobs GROUP BY status"
            ).fetchall()
        counts = {row["status"]: int(row["count"] or 0) for row in rows}
        return {
            "total": sum(counts.values()),
            "active": sum(counts.get(item, 0) for item in ACTIVE_STATUSES),
            "recoverable": counts.get("interrupted", 0),
            "waitingReview": counts.get("waiting_review", 0) + counts.get("blocked", 0),
            "completed": counts.get("completed", 0),
            "failed": counts.get("failed", 0),
            "counts": counts,
        }

    def save_checkpoint(self, pipeline_id: str, stage: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Persist one completed pipeline stage without rewriting draft data."""
        pipeline_id = str(pipeline_id or "").strip()
        stage = str(stage or "").strip()
        if not pipeline_id or not stage:
            return {}
        now = _now_iso()
        with self._lock, self._session() as connection:
            connection.execute(
                """INSERT INTO draft_checkpoints(pipeline_id, stage, payload_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(pipeline_id, stage) DO UPDATE SET
                    payload_json=excluded.payload_json, updated_at=excluded.updated_at""",
                (pipeline_id, stage, _json(payload), now, now),
            )
        return {"pipelineId": pipeline_id, "stage": stage, "payload": payload, "updatedAt": now}

    def checkpoints(self, pipeline_id: str) -> dict[str, dict[str, Any]]:
        pipeline_id = str(pipeline_id or "").strip()
        if not pipeline_id:
            return {}
        with self._lock, self._session() as connection:
            rows = connection.execute(
                "SELECT stage, payload_json, updated_at FROM draft_checkpoints WHERE pipeline_id = ? ORDER BY updated_at",
                (pipeline_id,),
            ).fetchall()
        return {
            str(row["stage"]): {
                "payload": _decode(row["payload_json"], {}),
                "updatedAt": row["updated_at"],
            }
            for row in rows
        }

    def clear_checkpoints(self, pipeline_id: str) -> int:
        with self._lock, self._session() as connection:
            result = connection.execute("DELETE FROM draft_checkpoints WHERE pipeline_id = ?", (str(pipeline_id or ""),))
            return int(result.rowcount or 0)

    def record_usage(
        self,
        *,
        usage_key: str,
        purpose: str,
        job_id: str = "",
        article_id: str = "",
        stage: str = "",
        provider: str = "",
        model: str = "",
        request_count: int = 1,
        input_tokens: int = 0,
        output_tokens: int = 0,
        estimated_cost_usd: float = 0,
        actual_cost_usd: float = 0,
        cost_status: str = "estimated",
        status: str = "completed",
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Upsert one paid-call identity so retries never double-count cost."""
        key = str(usage_key or "").strip()
        if not key:
            raise ValueError("usage_key is required")
        now = _now_iso()
        with self._lock, self._session() as connection:
            connection.execute(
                """INSERT INTO usage_ledger(
                    usage_key, job_id, article_id, stage, purpose, provider, model,
                    request_count, input_tokens, output_tokens, estimated_cost_usd,
                    actual_cost_usd, cost_status, status, metadata_json, created_at, updated_at
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(usage_key) DO UPDATE SET
                    job_id=excluded.job_id,
                    article_id=excluded.article_id,
                    stage=excluded.stage,
                    purpose=excluded.purpose,
                    provider=excluded.provider,
                    model=excluded.model,
                    request_count=excluded.request_count,
                    input_tokens=excluded.input_tokens,
                    output_tokens=excluded.output_tokens,
                    estimated_cost_usd=excluded.estimated_cost_usd,
                    actual_cost_usd=excluded.actual_cost_usd,
                    cost_status=excluded.cost_status,
                    status=excluded.status,
                    metadata_json=excluded.metadata_json,
                    updated_at=excluded.updated_at""",
                (
                    key,
                    str(job_id or ""),
                    str(article_id or ""),
                    str(stage or ""),
                    str(purpose or "unknown"),
                    str(provider or ""),
                    str(model or ""),
                    max(0, int(request_count or 0)),
                    max(0, int(input_tokens or 0)),
                    max(0, int(output_tokens or 0)),
                    max(0.0, float(estimated_cost_usd or 0)),
                    max(0.0, float(actual_cost_usd or 0)),
                    str(cost_status or "estimated"),
                    str(status or "completed"),
                    _json(metadata),
                    now,
                    now,
                ),
            )
        return self.usage_event(key)

    def usage_event(self, usage_key: str) -> dict[str, Any]:
        with self._lock, self._session() as connection:
            row = connection.execute(
                "SELECT * FROM usage_ledger WHERE usage_key=?", (str(usage_key or ""),)
            ).fetchone()
        if not row:
            return {}
        item = dict(row)
        item["metadata"] = _decode(item.pop("metadata_json", "{}"), {})
        return item

    def usage_events(
        self,
        *,
        job_id: str = "",
        article_id: str = "",
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if job_id:
            clauses.append("job_id=?")
            params.append(str(job_id))
        if article_id:
            clauses.append("article_id=?")
            params.append(str(article_id))
        query = "SELECT * FROM usage_ledger"
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY updated_at DESC LIMIT ?"
        params.append(max(1, min(1000, int(limit or 200))))
        with self._lock, self._session() as connection:
            rows = connection.execute(query, params).fetchall()
        result: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            item["metadata"] = _decode(item.pop("metadata_json", "{}"), {})
            result.append(item)
        return result

    def usage_summary(self, *, job_id: str = "", article_id: str = "") -> dict[str, Any]:
        clauses: list[str] = []
        params: list[Any] = []
        if job_id:
            clauses.append("job_id=?")
            params.append(str(job_id))
        if article_id:
            clauses.append("article_id=?")
            params.append(str(article_id))
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._lock, self._session() as connection:
            total = connection.execute(
                "SELECT COUNT(*) AS events, COALESCE(SUM(request_count), 0) AS requests, "
                "COALESCE(SUM(estimated_cost_usd), 0) AS estimated, "
                "COALESCE(SUM(actual_cost_usd), 0) AS actual FROM usage_ledger" + where,
                params,
            ).fetchone()
            rows = connection.execute(
                "SELECT purpose, COALESCE(SUM(request_count), 0) AS requests, "
                "COALESCE(SUM(estimated_cost_usd), 0) AS estimated, "
                "COALESCE(SUM(actual_cost_usd), 0) AS actual FROM usage_ledger"
                + where + " GROUP BY purpose ORDER BY purpose",
                params,
            ).fetchall()
        by_purpose = [
            {
                "purpose": str(row["purpose"] or "unknown"),
                "requests": int(row["requests"] or 0),
                "estimatedCostUsd": round(float(row["estimated"] or 0), 8),
                "actualCostUsd": round(float(row["actual"] or 0), 8),
            }
            for row in rows
        ]
        return {
            "events": int(total["events"] or 0),
            "requests": int(total["requests"] or 0),
            "estimatedCostUsd": round(float(total["estimated"] or 0), 8),
            "actualCostUsd": round(float(total["actual"] or 0), 8),
            "byPurpose": by_purpose,
        }

    # ------------------------------------------------------------------
    # Evidence-first V2 storage
    # ------------------------------------------------------------------
    def save_article_bundle(self, article_id: str, draft: dict[str, Any], bundle: dict[str, Any], *, platform: str = "naver") -> dict[str, Any]:
        """Persist one complete source/evidence/claim/document revision atomically."""
        article_id = str(article_id or draft.get("id") or "").strip()
        if not article_id:
            raise ValueError("article_id is required")
        now = _now_iso()
        revision = str(bundle.get("revisionHash") or (bundle.get("document") or {}).get("revisionHash") or "")
        gate = bundle.get("qualityGateV2") if isinstance(bundle.get("qualityGateV2"), dict) else {}
        content_state = {
            "hard_block": "HARD_BLOCKED",
            "manual_hold": "HUMAN_REVIEW",
            "pass_unapproved": "HUMAN_REVIEW",
            "publish_ready": "PUBLISH_READY",
        }.get(str(gate.get("state") or ""), "AUDITING")
        sources = [item for item in (bundle.get("sourceRecords") or []) if isinstance(item, dict)]
        evidence = [item for item in (bundle.get("evidenceItems") or []) if isinstance(item, dict)]
        ledger = bundle.get("claimLedger") if isinstance(bundle.get("claimLedger"), dict) else {}
        claims = [item for item in (ledger.get("claims") or []) if isinstance(item, dict)]
        document = bundle.get("document") if isinstance(bundle.get("document"), dict) else {}
        with self._lock, self._session() as connection:
            existing_article = connection.execute(
                "SELECT title, created_at FROM articles WHERE article_id=?", (article_id,)
            ).fetchone()
            article_title = (
                str(draft.get("title") or "")
                if platform == "naver" or not existing_article
                else str(existing_article["title"] or draft.get("title") or "")
            )
            connection.execute(
                """INSERT INTO articles(article_id, keyword, title, topic_risk, content_state,
                current_revision_hash, metadata_json, created_at, updated_at)
                VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(article_id) DO UPDATE SET keyword=excluded.keyword,
                title=excluded.title, topic_risk=excluded.topic_risk,
                content_state=excluded.content_state,
                current_revision_hash=excluded.current_revision_hash,
                metadata_json=excluded.metadata_json, updated_at=excluded.updated_at""",
                (
                    article_id, str(draft.get("keyword") or ""), article_title,
                    "high" if any(claim.get("riskLevel") == "high" for claim in claims) else "normal",
                    content_state, revision,
                    _json({
                        "freshnessAudit": bundle.get("freshnessAudit"),
                        "seoAudit": bundle.get("seoAudit"),
                        "qualityGate": gate,
                        "productIdentitySet": draft.get("productIdentitySet") or {},
                        "imageManifest": draft.get("imageManifest") or {},
                        "representativeAssetId": str(draft.get("representativeAssetId") or ""),
                    }),
                    str(draft.get("createdAt") or now), now,
                ),
            )
            identity = draft.get("productIdentitySet") if isinstance(draft.get("productIdentitySet"), dict) else {}
            manifest = draft.get("imageManifest") if isinstance(draft.get("imageManifest"), dict) else {}
            if identity.get("revisionId") and manifest.get("manifestRevisionId"):
                self._persist_image_revision_rows(connection, article_id, identity, manifest, now=now)
            connection.execute("DELETE FROM claim_evidence WHERE article_id = ?", (article_id,))
            connection.execute("DELETE FROM claims WHERE article_id = ?", (article_id,))
            connection.execute("DELETE FROM evidence_items WHERE article_id = ?", (article_id,))
            connection.execute("DELETE FROM source_records WHERE article_id = ?", (article_id,))
            for source in sources:
                connection.execute(
                    """INSERT INTO source_records(article_id, source_id, canonical_url,
                    source_type, official, authority_tier, jurisdiction, published_at,
                    updated_at_source, accessed_at, valid_until, freshness, access_status,
                    content_hash, usable_as_evidence, background_only, payload_json)
                    VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        article_id, str(source.get("sourceId") or ""), str(source.get("canonicalUrl") or ""),
                        str(source.get("sourceType") or "web"), int(bool(source.get("official"))),
                        str(source.get("authorityTier") or "B"), str(source.get("jurisdiction") or ""),
                        str(source.get("publishedAt") or ""), str(source.get("updatedAt") or ""),
                        str(source.get("accessedAt") or ""), str(source.get("validUntil") or ""),
                        str(source.get("freshness") or "undated"), str(source.get("accessStatus") or ""),
                        str(source.get("contentHash") or ""), int(bool(source.get("usableAsEvidence"))),
                        int(bool(source.get("backgroundOnly"))), _json(source),
                    ),
                )
            source_ids = {str(source.get("sourceId") or "") for source in sources}
            for item in evidence:
                if str(item.get("sourceId") or "") not in source_ids:
                    continue
                connection.execute(
                    """INSERT INTO evidence_items(article_id, evidence_id, source_id,
                    excerpt_hash, excerpt, locator_json, support_scope, freshness,
                    valid_until, retrieved_at, usable, payload_json)
                    VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        article_id, str(item.get("evidenceId") or ""), str(item.get("sourceId") or ""),
                        str(item.get("excerptHash") or ""), str(item.get("excerpt") or ""),
                        _json(item.get("locator") or {}), str(item.get("supportScope") or "candidate"),
                        str(item.get("freshness") or "undated"), str(item.get("validUntil") or ""),
                        str(item.get("retrievedAt") or ""), int(bool(item.get("usable"))), _json(item),
                    ),
                )
            evidence_ids = {str(item.get("evidenceId") or "") for item in evidence}
            for claim in claims:
                claim_id = str(claim.get("claimId") or "")
                connection.execute(
                    """INSERT INTO claims(article_id, claim_id, statement, claim_type,
                    risk_level, status, uncertainty, jurisdiction, numeric_tokens_json,
                    must_preserve_json, payload_json)
                    VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        article_id, claim_id, str(claim.get("statement") or ""),
                        str(claim.get("claimType") or "general_fact"), str(claim.get("riskLevel") or "medium"),
                        str(claim.get("status") or "candidate"), str(claim.get("uncertainty") or "insufficient"),
                        str(claim.get("jurisdiction") or ledger.get("expectedJurisdiction") or ""),
                        _json(claim.get("numericTokens") or []), _json(claim.get("mustPreserve") or []), _json(claim),
                    ),
                )
                for evidence_id in claim.get("evidenceIds") or []:
                    if str(evidence_id) not in evidence_ids:
                        continue
                    connection.execute(
                        """INSERT OR REPLACE INTO claim_evidence(article_id, claim_id,
                        evidence_id, relation, exact_value_supported) VALUES(?, ?, ?, ?, ?)""",
                        (
                            article_id, claim_id, str(evidence_id),
                            "contradicts" if claim.get("status") == "contradicted" else "supports",
                            int(bool(claim.get("numericTokens") and claim.get("status") == "supported")),
                        ),
                    )
            connection.execute(
                """INSERT OR REPLACE INTO documents(article_id, platform, revision_hash,
                schema_version, document_json, quality_state, created_at, updated_at)
                VALUES(?, ?, ?, ?, ?, ?, ?, ?)""",
                (article_id, platform, revision, int(document.get("schemaVersion") or 3), _json(document), str(gate.get("state") or "pass_unapproved"), now, now),
            )
            connection.execute(
                """UPDATE human_reviews SET decision='invalidated', invalidated_at=?
                WHERE article_id=? AND platform=? AND decision='approved'
                AND approved_revision_hash<>?""",
                (now, article_id, platform, revision),
            )
        return self.article_bundle(article_id, platform=platform)

    def save_platform_document(self, article_id: str, draft: dict[str, Any], bundle: dict[str, Any], *, platform: str) -> dict[str, Any]:
        """Persist a platform revision without replacing the shared evidence ledger.

        Naver and Tistory are separate renderings of one researched article.  The
        common source/evidence/claim ledger is written by ``save_article_bundle``
        for the parent article; a later platform variant must not delete it.
        """
        article_id = str(article_id or "").strip()
        platform = "tistory" if str(platform).lower() == "tistory" else "naver"
        if not article_id:
            raise ValueError("article_id is required")
        now = _now_iso()
        revision = str(bundle.get("revisionHash") or (bundle.get("document") or {}).get("revisionHash") or "")
        gate = bundle.get("qualityGateV2") if isinstance(bundle.get("qualityGateV2"), dict) else {}
        document = bundle.get("document") if isinstance(bundle.get("document"), dict) else {}
        if not revision or not document:
            raise ValueError("platform document revision is required")
        with self._lock, self._session() as connection:
            article = connection.execute("SELECT article_id FROM articles WHERE article_id=?", (article_id,)).fetchone()
            if not article:
                raise ValueError("parent article must be persisted before a platform document")
            connection.execute(
                """INSERT OR REPLACE INTO documents(article_id, platform, revision_hash,
                schema_version, document_json, quality_state, created_at, updated_at)
                VALUES(?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    article_id, platform, revision, int(document.get("schemaVersion") or 3),
                    _json(document), str(gate.get("state") or "pass_unapproved"), now, now,
                ),
            )
            connection.execute(
                """UPDATE human_reviews SET decision='invalidated', invalidated_at=?
                WHERE article_id=? AND platform=? AND decision='approved'
                AND approved_revision_hash<>?""",
                (now, article_id, platform, revision),
            )
            connection.execute(
                "UPDATE articles SET updated_at=? WHERE article_id=?", (now, article_id)
            )
        return self.article_bundle(article_id, platform=platform)

    def article_bundle(self, article_id: str, *, platform: str = "naver") -> dict[str, Any]:
        with self._lock, self._session() as connection:
            article_row = connection.execute("SELECT * FROM articles WHERE article_id=?", (article_id,)).fetchone()
            if not article_row:
                return {}
            source_rows = connection.execute("SELECT payload_json FROM source_records WHERE article_id=?", (article_id,)).fetchall()
            evidence_rows = connection.execute("SELECT payload_json FROM evidence_items WHERE article_id=?", (article_id,)).fetchall()
            claim_rows = connection.execute("SELECT payload_json FROM claims WHERE article_id=?", (article_id,)).fetchall()
            document_row = connection.execute(
                "SELECT document_json, revision_hash, quality_state FROM documents WHERE article_id=? AND platform=? ORDER BY updated_at DESC LIMIT 1",
                (article_id, platform),
            ).fetchone()
        article = dict(article_row)
        article["metadata"] = _decode(article.pop("metadata_json", "{}"), {})
        return {
            "article": article,
            "sourceRecords": [_decode(row["payload_json"], {}) for row in source_rows],
            "evidenceItems": [_decode(row["payload_json"], {}) for row in evidence_rows],
            "claims": [_decode(row["payload_json"], {}) for row in claim_rows],
            "document": _decode(document_row["document_json"], {}) if document_row else {},
            "revisionHash": document_row["revision_hash"] if document_row else "",
            "qualityState": document_row["quality_state"] if document_row else "",
        }

    def save_image_assets(self, article_id: str, assets: list[dict[str, Any]], placements: list[dict[str, Any]] | None = None, *, platform: str = "naver") -> int:
        count = 0
        with self._lock, self._session() as connection:
            connection.execute(
                "DELETE FROM image_placements WHERE article_id=? AND platform=?",
                (article_id, platform),
            )
            for asset in assets:
                asset_id = str(asset.get("assetId") or asset.get("id") or "")
                if not asset_id:
                    continue
                connection.execute(
                    """INSERT INTO image_assets(article_id, asset_id,
                    concept_id, local_path, semantic_intent, subject, scene_purpose,
                    prompt_hash, perceptual_hash, actual_description, ocr_text, status, payload_json)
                    VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(article_id, asset_id) DO NOTHING""",
                    (
                        article_id, asset_id, str(asset.get("conceptId") or ""),
                        str(asset.get("localPath") or asset.get("path") or ""),
                        str(asset.get("semanticIntent") or ""), str(asset.get("subject") or ""),
                        str(asset.get("scenePurpose") or ""), str(asset.get("promptHash") or ""),
                        str(asset.get("perceptualHash") or ""), str(asset.get("actualDescription") or ""),
                        str(asset.get("ocrText") or ""), str(asset.get("status") or "generated"), _json(asset),
                    ),
                )
                count += 1
            for placement in placements or []:
                asset_id = str(placement.get("assetId") or "")
                if not asset_id:
                    continue
                connection.execute(
                    """INSERT OR REPLACE INTO image_placements(article_id, platform,
                    asset_id, target_section_id, after_block_id, fit_score, decision,
                    caption, alt, payload_json) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        article_id, platform, asset_id, str(placement.get("targetSectionId") or ""),
                        str(placement.get("afterBlockId") or ""), float(placement.get("fitScore") or 0),
                        str(placement.get("decision") or "review"), str(placement.get("caption") or ""),
                        str(placement.get("alt") or ""), _json(placement),
                    ),
                )
        return count

    def image_contract(self, article_id: str, *, platform: str = "naver") -> dict[str, Any]:
        with self._lock, self._session() as connection:
            placement_rows = connection.execute(
                "SELECT payload_json FROM image_placements WHERE article_id=? AND platform=? ORDER BY target_section_id, asset_id",
                (article_id, platform),
            ).fetchall()
            placements = [_decode(row["payload_json"], {}) for row in placement_rows]
            asset_ids = [str(item.get("assetId") or "") for item in placements if item.get("assetId")]
            asset_rows = []
            if asset_ids:
                placeholders = ",".join("?" for _ in asset_ids)
                asset_rows = connection.execute(
                    f"SELECT payload_json FROM image_assets WHERE article_id=? AND asset_id IN ({placeholders}) ORDER BY asset_id",
                    [article_id, *asset_ids],
                ).fetchall()
        return {
            "assets": [_decode(row["payload_json"], {}) for row in asset_rows],
            "placements": placements,
        }

    def image_assets_by_ids(self, article_id: str, asset_ids: Iterable[str]) -> list[dict[str, Any]]:
        identifiers = list(dict.fromkeys(
            str(item).strip() for item in asset_ids if str(item).strip()
        ))
        if not identifiers:
            return []
        placeholders = ",".join("?" for _ in identifiers)
        with self._lock, self._session() as connection:
            rows = connection.execute(
                f"""SELECT asset_id, payload_json FROM image_assets
                WHERE article_id=? AND asset_id IN ({placeholders})""",
                [str(article_id), *identifiers],
            ).fetchall()
        by_id = {
            str(row["asset_id"]): _decode(row["payload_json"], {}) for row in rows
        }
        return [by_id[item] for item in identifiers if item in by_id]

    def save_publish_package(self, package: dict[str, Any]) -> dict[str, Any]:
        """Persist one immutable editor hand-off package.

        A package is addressed by the approved document revision, active image
        manifest revision and normalized platform settings. Reopening an editor
        must read this snapshot instead of rebuilding or activating manifests.
        """
        article_id = str(package.get("articleId") or "").strip()
        platform = "tistory" if str(package.get("platform") or "").lower() == "tistory" else "naver"
        document_hash = str(package.get("revisionHash") or "").strip()
        manifest_hash = str(package.get("manifestRevisionId") or "").strip()
        settings_hash = str(package.get("settingsHash") or "").strip()
        package_hash = str(package.get("packageHash") or "").strip()
        if not all((article_id, document_hash, manifest_hash, settings_hash, package_hash)):
            raise ValueError("publish package identity is incomplete")
        now = _now_iso()
        payload = _json(package)
        with self._lock, self._session() as connection:
            existing = connection.execute(
                """SELECT package_hash, payload_json FROM publish_packages
                WHERE article_id=? AND platform=? AND document_revision_hash=?
                AND manifest_revision_hash=? AND settings_hash=?""",
                (article_id, platform, document_hash, manifest_hash, settings_hash),
            ).fetchone()
            if existing:
                if str(existing["package_hash"] or "") != package_hash or str(existing["payload_json"] or "") != payload:
                    raise ValueError("immutable publish package conflict")
                return _decode(existing["payload_json"], {})
            connection.execute(
                """INSERT INTO publish_packages(
                    article_id, platform, document_revision_hash,
                    manifest_revision_hash, settings_hash, package_hash,
                    payload_json, created_at, updated_at
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    article_id, platform, document_hash, manifest_hash,
                    settings_hash, package_hash, payload, now, now,
                ),
            )
        return dict(package)

    def publish_package(
        self,
        article_id: str,
        platform: str,
        document_revision_hash: str,
        manifest_revision_hash: str,
        settings_hash: str,
    ) -> dict[str, Any]:
        platform = "tistory" if str(platform).lower() == "tistory" else "naver"
        with self._lock, self._session() as connection:
            row = connection.execute(
                """SELECT payload_json FROM publish_packages
                WHERE article_id=? AND platform=? AND document_revision_hash=?
                AND manifest_revision_hash=? AND settings_hash=?""",
                (
                    str(article_id), platform, str(document_revision_hash),
                    str(manifest_revision_hash), str(settings_hash),
                ),
            ).fetchone()
        return _decode(row["payload_json"], {}) if row else {}

    def latest_publish_package(self, article_id: str, platform: str) -> dict[str, Any]:
        """Return the newest immutable package for post-publication comparison."""
        platform = "tistory" if str(platform).lower() == "tistory" else "naver"
        with self._lock, self._session() as connection:
            row = connection.execute(
                """SELECT payload_json FROM publish_packages
                WHERE article_id=? AND platform=? ORDER BY updated_at DESC, rowid DESC LIMIT 1""",
                (str(article_id), platform),
            ).fetchone()
        return _decode(row["payload_json"], {}) if row else {}

    # ------------------------------------------------------------------
    # Immutable image revisions, active pointer, render execution, outbox
    # ------------------------------------------------------------------
    @staticmethod
    def _persist_image_revision_rows(
        connection: sqlite3.Connection,
        article_id: str,
        identity: dict[str, Any],
        manifest: dict[str, Any],
        *,
        now: str,
    ) -> str:
        identity_hash = str(identity.get("revisionId") or "").strip()
        manifest_hash = str(manifest.get("manifestRevisionId") or "").strip()
        if not identity_hash or not manifest_hash:
            raise ValueError("identity/manifest revision id is required")
        identity_payload = _json(identity)
        manifest_payload = _json(manifest)
        existing_identity = connection.execute(
            "SELECT payload_json FROM product_identity_revisions WHERE article_id=? AND identity_revision_hash=?",
            (article_id, identity_hash),
        ).fetchone()
        if existing_identity and str(existing_identity["payload_json"]) != identity_payload:
            raise ValueError("immutable product identity revision payload conflict")
        connection.execute(
            """INSERT INTO product_identity_revisions(
                article_id, identity_revision_hash, parent_revision_hash, schema_version,
                payload_json, created_at, created_by
            ) VALUES(?, ?, ?, ?, ?, ?, 'pipeline') ON CONFLICT DO NOTHING""",
            (
                article_id, identity_hash, str(identity.get("previousRevisionId") or ""),
                int(identity.get("schemaVersion") or 1), identity_payload, now,
            ),
        )
        readiness = manifest.get("readiness") if isinstance(manifest.get("readiness"), dict) else {}
        readiness_state = str(readiness.get("state") or "incomplete")
        immutable_manifest = {
            key: value for key, value in manifest.items()
            if key not in {"pointerVersion", "activatedAt", "supersededAt"}
        }
        immutable_manifest.update({"lifecycle": "draft", "readiness": readiness})
        immutable_manifest_payload = _json(immutable_manifest)
        existing_manifest = connection.execute(
            "SELECT payload_json FROM image_manifest_revisions WHERE article_id=? AND manifest_revision_hash=?",
            (article_id, manifest_hash),
        ).fetchone()
        if existing_manifest:
            existing_payload = _decode(existing_manifest["payload_json"], {})
            existing_payload["lifecycle"] = "draft"
            if _json(existing_payload) != immutable_manifest_payload:
                raise ValueError("immutable image manifest revision payload conflict")
        connection.execute(
            """INSERT INTO image_manifest_revisions(
                article_id, manifest_revision_hash, parent_manifest_revision_hash,
                document_revision_hash, identity_revision_hash, lifecycle, readiness,
                payload_json, created_at
            ) VALUES(?, ?, ?, ?, ?, 'draft', ?, ?, ?) ON CONFLICT DO NOTHING""",
            (
                article_id, manifest_hash, str(manifest.get("previousManifestRevisionId") or ""),
                str(manifest.get("documentRevisionId") or ""), identity_hash,
                readiness_state, immutable_manifest_payload, now,
            ),
        )
        for slot_order, slot in enumerate(manifest.get("slots") or []):
            if not isinstance(slot, dict):
                continue
            slot_id = str(slot.get("slotId") or "").strip()
            if not slot_id:
                raise ValueError("manifest slot id is required")
            binding = slot.get("selectedBinding") if isinstance(slot.get("selectedBinding"), dict) else {}
            execution_state = str(slot.get("executionState") or "pending")
            binding_state = (
                "human_hold" if (slot.get("validation") or {}).get("visual") == "human_hold"
                else "rejected" if execution_state == "rejected"
                else "validated" if binding.get("assetId") and execution_state == "validated"
                else "unbound"
            )
            connection.execute(
                """INSERT INTO manifest_slot_bindings(
                    article_id, manifest_revision_hash, slot_id, slot_order, layout_role,
                    semantic_intent, target_section_id, source_policy, production_mode,
                    binding_state, selected_asset_id, payload_json
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING""",
                (
                    article_id, manifest_hash, slot_id, slot_order,
                    str(slot.get("layoutRole") or "body"), str(slot.get("semanticIntent") or "context"),
                    str(slot.get("sectionId") or ""), str(slot.get("sourcePolicy") or slot.get("sourceAssetMode") or "context_only"),
                    str(slot.get("productionMode") or "generated_scene"), binding_state,
                    str(binding.get("assetId") or ""), _json(slot),
                ),
            )
        return manifest_hash

    def persist_image_revision(
        self, article_id: str, identity: dict[str, Any], manifest: dict[str, Any]
    ) -> str:
        now = _now_iso()
        with self._lock, self._session() as connection:
            return self._persist_image_revision_rows(connection, str(article_id), identity, manifest, now=now)

    def update_image_projection(
        self, article_id: str, identity: dict[str, Any], manifest: dict[str, Any]
    ) -> bool:
        with self._lock, self._session() as connection:
            row = connection.execute("SELECT metadata_json FROM articles WHERE article_id=?", (str(article_id),)).fetchone()
            if not row:
                return False
            metadata = _decode(row["metadata_json"], {})
            metadata["productIdentitySet"] = identity
            metadata["imageManifest"] = manifest
            metadata["representativeAssetId"] = next((
                str(((slot.get("selectedBinding") or {}).get("assetId") or ""))
                for slot in (manifest.get("slots") or []) if slot.get("layoutRole") == "hero"
            ), "")
            result = connection.execute(
                "UPDATE articles SET metadata_json=?, updated_at=? WHERE article_id=?",
                (_json(metadata), _now_iso(), str(article_id)),
            )
            return result.rowcount == 1

    def activate_image_revision(
        self,
        article_id: str,
        manifest_revision_hash: str,
        *,
        expected_pointer_version: int | None = None,
        expected_previous_manifest_hash: str | None = None,
        platforms: Iterable[str] = ("naver", "tistory"),
    ) -> dict[str, Any]:
        """Atomically CAS the active READY manifest and enqueue platform renders."""
        article_id = str(article_id or "").strip()
        manifest_revision_hash = str(manifest_revision_hash or "").strip()
        now = _now_iso()
        with self._lock:
            connection = self._connect()
            try:
                connection.execute("BEGIN IMMEDIATE")
                manifest_row = connection.execute(
                    """SELECT readiness, lifecycle, document_revision_hash, payload_json
                    FROM image_manifest_revisions WHERE article_id=? AND manifest_revision_hash=?""",
                    (article_id, manifest_revision_hash),
                ).fetchone()
                if not manifest_row:
                    raise ValueError("image manifest revision not found")
                if str(manifest_row["readiness"]) != "ready":
                    raise ValueError("READY가 아닌 이미지 manifest는 활성화할 수 없습니다.")
                slot_rows = connection.execute(
                    """SELECT layout_role, binding_state, selected_asset_id
                    FROM manifest_slot_bindings WHERE article_id=? AND manifest_revision_hash=?""",
                    (article_id, manifest_revision_hash),
                ).fetchall()
                manifest_payload = _decode(manifest_row["payload_json"], {})
                required_body = max(3, int(((manifest_payload.get("coveragePolicy") or {}).get("requiredBodyCount") or 3)))
                hero_count = sum(str(row["layout_role"]) == "hero" for row in slot_rows)
                body_count = sum(str(row["layout_role"]) == "body" for row in slot_rows)
                invalid_bindings = [
                    row for row in slot_rows
                    if str(row["binding_state"]) != "validated" or not str(row["selected_asset_id"] or "")
                ]
                if hero_count != 1 or body_count < required_body or invalid_bindings:
                    raise ValueError("manifest slot coverage/binding constraint failed")
                article_row = connection.execute(
                    "SELECT current_revision_hash FROM articles WHERE article_id=?", (article_id,)
                ).fetchone()
                if not article_row:
                    raise ValueError("article not found")
                document_hash = str(manifest_row["document_revision_hash"] or "")
                current_hash = str(article_row["current_revision_hash"] or "")
                if document_hash and current_hash and document_hash != current_hash:
                    raise ValueError("document revision changed before image activation")
                pointer = connection.execute(
                    "SELECT manifest_revision_hash, pointer_version FROM article_active_manifests WHERE article_id=?",
                    (article_id,),
                ).fetchone()
                current_version = int(pointer["pointer_version"]) if pointer else 0
                previous_hash = str(pointer["manifest_revision_hash"] or "") if pointer else ""
                # A retried request that already activated this exact immutable
                # revision is successful, even if its remembered pointer version
                # is now stale because of that first activation.
                if previous_hash == manifest_revision_hash:
                    connection.commit()
                    return self.active_image_revision(article_id)
                if expected_pointer_version is not None and int(expected_pointer_version) != current_version:
                    raise RuntimeError("concurrent image manifest activation")
                if expected_previous_manifest_hash is not None and str(expected_previous_manifest_hash) != previous_hash:
                    raise RuntimeError("concurrent image manifest activation")
                if previous_hash and previous_hash != manifest_revision_hash:
                    connection.execute(
                        """UPDATE image_manifest_revisions SET lifecycle='superseded', superseded_at=?
                        WHERE article_id=? AND manifest_revision_hash=? AND lifecycle='active'""",
                        (now, article_id, previous_hash),
                    )
                connection.execute(
                    """UPDATE image_manifest_revisions SET lifecycle='active', activated_at=?
                    WHERE article_id=? AND manifest_revision_hash=? AND readiness='ready'""",
                    (now, article_id, manifest_revision_hash),
                )
                if pointer:
                    result = connection.execute(
                        """UPDATE article_active_manifests
                        SET manifest_revision_hash=?, pointer_version=pointer_version+1, activated_at=?
                        WHERE article_id=? AND pointer_version=?""",
                        (manifest_revision_hash, now, article_id, current_version),
                    )
                    if result.rowcount != 1:
                        raise RuntimeError("concurrent image manifest activation")
                    pointer_version = current_version + 1
                else:
                    connection.execute(
                        """INSERT INTO article_active_manifests(
                        article_id, manifest_revision_hash, pointer_version, activated_at
                        ) VALUES(?, ?, 1, ?)""",
                        (article_id, manifest_revision_hash, now),
                    )
                    pointer_version = 1
                for platform in dict.fromkeys(str(item) for item in platforms if str(item) in {"naver", "tistory"}):
                    event_key = f"render:{article_id}:{manifest_revision_hash}:{platform}"
                    connection.execute(
                        """INSERT INTO platform_render_executions(
                            article_id, manifest_revision_hash, platform, state, attempt_count,
                            idempotency_key, error_json, created_at, updated_at
                        ) VALUES(?, ?, ?, 'queued', 0, ?, '{}', ?, ?) ON CONFLICT DO NOTHING""",
                        (article_id, manifest_revision_hash, platform, event_key, now, now),
                    )
                    connection.execute(
                        """INSERT INTO outbox_events(
                            event_key, event_type, payload_json, state, attempts, available_at,
                            created_at, updated_at
                        ) VALUES(?, 'platform_render_requested', ?, 'pending', 0, ?, ?, ?)
                        ON CONFLICT(event_key) DO NOTHING""",
                        (event_key, _json({"articleId": article_id, "manifestRevisionId": manifest_revision_hash, "platform": platform}), now, now, now),
                    )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
            finally:
                connection.close()
        active = self.active_image_revision(article_id)
        active["pointerVersion"] = pointer_version
        return active

    def active_image_revision(self, article_id: str) -> dict[str, Any]:
        with self._lock, self._session() as connection:
            row = connection.execute(
                """SELECT m.payload_json, p.pointer_version, p.activated_at
                FROM article_active_manifests p JOIN image_manifest_revisions m
                  ON m.article_id=p.article_id AND m.manifest_revision_hash=p.manifest_revision_hash
                WHERE p.article_id=?""",
                (str(article_id),),
            ).fetchone()
        if not row:
            return {}
        manifest = _decode(row["payload_json"], {})
        manifest["lifecycle"] = "active"
        manifest["pointerVersion"] = int(row["pointer_version"])
        manifest["activatedAt"] = str(row["activated_at"] or "")
        return manifest

    def latest_incomplete_image_revision(self, article_id: str) -> dict[str, Any]:
        """Return the newest durable non-READY package attempt for safe resume."""
        with self._lock, self._session() as connection:
            row = connection.execute(
                """SELECT payload_json, lifecycle, readiness, created_at
                FROM image_manifest_revisions
                WHERE article_id=? AND readiness!='ready'
                ORDER BY created_at DESC, rowid DESC LIMIT 1""",
                (str(article_id),),
            ).fetchone()
        if not row:
            return {}
        manifest = _decode(row["payload_json"], {})
        manifest["lifecycle"] = str(row["lifecycle"] or "draft")
        manifest["persistedReadiness"] = str(row["readiness"] or "incomplete")
        manifest["persistedAt"] = str(row["created_at"] or "")
        return manifest

    def image_revision_has_ancestor(
        self,
        article_id: str,
        descendant_revision_hash: str,
        ancestor_revision_hash: str,
    ) -> bool:
        """Return whether an immutable manifest descends from an active revision."""
        descendant = str(descendant_revision_hash or "").strip()
        ancestor = str(ancestor_revision_hash or "").strip()
        if not descendant or not ancestor:
            return False
        seen: set[str] = set()
        with self._lock, self._session() as connection:
            current = descendant
            while current and current not in seen:
                if current == ancestor:
                    return True
                seen.add(current)
                row = connection.execute(
                    """SELECT parent_manifest_revision_hash
                    FROM image_manifest_revisions
                    WHERE article_id=? AND manifest_revision_hash=?""",
                    (str(article_id), current),
                ).fetchone()
                if not row:
                    return False
                current = str(row["parent_manifest_revision_hash"] or "")
        return False

    def transition_platform_render(
        self, article_id: str, manifest_revision_hash: str, platform: str, state: str, *, error: dict[str, Any] | None = None
    ) -> bool:
        if state not in {"queued", "running", "rendered", "verified", "failed"}:
            raise ValueError("invalid platform render state")
        with self._lock, self._session() as connection:
            result = connection.execute(
                """UPDATE platform_render_executions SET state=?,
                attempt_count=attempt_count+CASE WHEN ?='running' THEN 1 ELSE 0 END,
                error_json=?, updated_at=?
                WHERE article_id=? AND manifest_revision_hash=? AND platform=?""",
                (state, state, _json(error), _now_iso(), article_id, manifest_revision_hash, platform),
            )
            return result.rowcount == 1

    def begin_image_execution(
        self,
        article_id: str,
        manifest_revision_hash: str,
        slot_id: str,
        *,
        operation: str,
        idempotency_key: str,
        request_hash: str,
    ) -> dict[str, Any]:
        now = _now_iso()
        execution_id = str(uuid.uuid4())
        with self._lock, self._session() as connection:
            inserted = connection.execute(
                """INSERT INTO image_execution_records(
                    execution_id, article_id, manifest_revision_hash, slot_id, operation,
                    idempotency_key, state, attempt_count, asset_id, request_hash,
                    error_json, created_at, updated_at
                ) VALUES(?, ?, ?, ?, ?, ?, 'running', 1, '', ?, '{}', ?, ?)
                ON CONFLICT(idempotency_key) DO NOTHING""",
                (execution_id, article_id, manifest_revision_hash, slot_id, operation, idempotency_key, request_hash, now, now),
            )
            resumed = 0
            if not inserted.rowcount:
                # A definitive failure means no usable asset was produced.
                # Retrying the same immutable request is safe after an
                # operator fixes configuration; ambiguous/rejected outcomes
                # remain locked to prevent duplicate paid calls.
                resumed = connection.execute(
                    """UPDATE image_execution_records
                    SET state='running', attempt_count=attempt_count+1,
                        error_json='{}', updated_at=?
                    WHERE idempotency_key=? AND request_hash=? AND state='failed'""",
                    (now, idempotency_key, request_hash),
                ).rowcount
            row = connection.execute(
                "SELECT * FROM image_execution_records WHERE idempotency_key=?", (idempotency_key,)
            ).fetchone()
        item = dict(row) if row else {}
        item["created"] = bool(inserted.rowcount or resumed) if row else False
        return item

    def finish_image_execution(
        self,
        idempotency_key: str,
        state: str,
        *,
        asset_id: str = "",
        error: dict[str, Any] | None = None,
    ) -> bool:
        if state not in {"validated", "rejected", "human_hold", "ambiguous_outcome", "failed"}:
            raise ValueError("invalid image execution state")
        with self._lock, self._session() as connection:
            result = connection.execute(
                """UPDATE image_execution_records SET state=?, asset_id=?, error_json=?, updated_at=?
                WHERE idempotency_key=? AND state IN ('pending','running')""",
                (state, str(asset_id), _json(error), _now_iso(), str(idempotency_key)),
            )
            return result.rowcount == 1

    def latest_image_execution(
        self,
        article_id: str,
        manifest_revision_hash: str,
        slot_id: str,
    ) -> dict[str, Any]:
        """Return the latest durable execution result for one immutable slot."""
        if not (str(article_id).strip() and str(manifest_revision_hash).strip() and str(slot_id).strip()):
            return {}
        with self._lock, self._session() as connection:
            row = connection.execute(
                """SELECT * FROM image_execution_records
                WHERE article_id=? AND manifest_revision_hash=? AND slot_id=?
                ORDER BY updated_at DESC, created_at DESC LIMIT 1""",
                (str(article_id), str(manifest_revision_hash), str(slot_id)),
            ).fetchone()
        item = dict(row) if row else {}
        if item:
            item["error"] = _decode(item.pop("error_json", "{}"), {})
        return item

    def claim_outbox_event(self, worker_id: str) -> dict[str, Any]:
        """Lease one due event. Replays are idempotent by unique event_key."""
        now = _now_iso()
        with self._lock:
            connection = self._connect()
            try:
                connection.execute("BEGIN IMMEDIATE")
                row = connection.execute(
                    """SELECT * FROM outbox_events
                    WHERE state='pending' AND available_at<=?
                    ORDER BY event_id LIMIT 1""",
                    (now,),
                ).fetchone()
                if not row:
                    connection.commit()
                    return {}
                updated = connection.execute(
                    """UPDATE outbox_events SET state='processing', locked_by=?, locked_at=?,
                    attempts=attempts+1, updated_at=? WHERE event_id=? AND state='pending'""",
                    (str(worker_id), now, now, int(row["event_id"])),
                )
                if updated.rowcount != 1:
                    connection.rollback()
                    return {}
                connection.commit()
                item = dict(row)
                item["payload"] = _decode(item.pop("payload_json", "{}"), {})
                item["attempts"] = int(item.get("attempts") or 0) + 1
                return item
            except Exception:
                connection.rollback()
                raise
            finally:
                connection.close()

    def claim_outbox_event_by_key(
        self, event_key: str, worker_id: str, *, lease_timeout_seconds: int = 300,
    ) -> dict[str, Any]:
        now = _now_iso()
        with self._lock:
            connection = self._connect()
            try:
                connection.execute("BEGIN IMMEDIATE")
                row = connection.execute(
                    "SELECT * FROM outbox_events WHERE event_key=?", (str(event_key),)
                ).fetchone()
                if not row:
                    connection.commit()
                    return {}
                state = str(row["state"])
                if state == "pending":
                    updated = connection.execute(
                        """UPDATE outbox_events SET state='processing', locked_by=?, locked_at=?,
                        attempts=attempts+1, updated_at=? WHERE event_id=? AND state='pending'""",
                        (str(worker_id), now, now, int(row["event_id"])),
                    )
                    if updated.rowcount != 1:
                        connection.rollback()
                        return {}
                    row = connection.execute("SELECT * FROM outbox_events WHERE event_id=?", (int(row["event_id"]),)).fetchone()
                elif state == "processing":
                    try:
                        locked_at = datetime.fromisoformat(str(row["locked_at"] or ""))
                        if locked_at.tzinfo is None:
                            locked_at = locked_at.replace(tzinfo=timezone.utc)
                        lease_expired = locked_at <= (
                            datetime.now(timezone.utc).astimezone()
                            - timedelta(seconds=max(30, int(lease_timeout_seconds)))
                        )
                    except (TypeError, ValueError):
                        lease_expired = True
                    if lease_expired:
                        updated = connection.execute(
                            """UPDATE outbox_events SET locked_by=?, locked_at=?,
                            attempts=attempts+1, updated_at=?
                            WHERE event_id=? AND state='processing' AND locked_at=?""",
                            (
                                str(worker_id), now, now, int(row["event_id"]),
                                str(row["locked_at"] or ""),
                            ),
                        )
                        if updated.rowcount == 1:
                            row = connection.execute(
                                "SELECT * FROM outbox_events WHERE event_id=?", (int(row["event_id"]),)
                            ).fetchone()
                connection.commit()
                item = dict(row)
                item["payload"] = _decode(item.pop("payload_json", "{}"), {})
                return item
            except Exception:
                connection.rollback()
                raise
            finally:
                connection.close()

    def finish_outbox_event(
        self, event_id: int, *, success: bool, error: str = "", retryable: bool = True, max_attempts: int = 5
    ) -> bool:
        with self._lock, self._session() as connection:
            row = connection.execute(
                "SELECT attempts FROM outbox_events WHERE event_id=? AND state='processing'", (int(event_id),)
            ).fetchone()
            if not row:
                return False
            attempts = int(row["attempts"] or 0)
            state = "processed" if success else "pending" if retryable and attempts < max_attempts else "dead_letter"
            available_at = (
                datetime.now(timezone.utc).astimezone() + timedelta(seconds=min(3600, 2 ** min(attempts, 10)))
            ).isoformat(timespec="seconds")
            result = connection.execute(
                """UPDATE outbox_events SET state=?, available_at=?, locked_by='', locked_at='',
                last_error=?, updated_at=? WHERE event_id=? AND state='processing'""",
                (state, available_at, str(error)[:1000], _now_iso(), int(event_id)),
            )
            return result.rowcount == 1

    def complete_outbox_event(self, event_key: str) -> bool:
        with self._lock, self._session() as connection:
            result = connection.execute(
                """UPDATE outbox_events SET state='processed', locked_by='', locked_at='',
                updated_at=? WHERE event_key=? AND state<>'processed'""",
                (_now_iso(), str(event_key)),
            )
            return result.rowcount == 1

    def requeue_dead_letter_event(self, event_key: str, *, reason: str = "manual_retry") -> bool:
        """Requeue one terminal outbox event without erasing its audit history.

        This is intentionally limited to ``dead_letter`` rows.  It gives an
        explicit operator retry a safe path after code or configuration has
        changed, while concurrent/automatic workers remain unable to revive a
        terminal event implicitly.
        """
        now = _now_iso()
        retry_note = f"retry requested: {str(reason or 'manual_retry')[:240]}"
        with self._lock, self._session() as connection:
            row = connection.execute(
                "SELECT last_error FROM outbox_events WHERE event_key=? AND state='dead_letter'",
                (str(event_key),),
            ).fetchone()
            if not row:
                return False
            previous_error = str(row["last_error"] or "").strip()
            audit_error = retry_note if not previous_error else f"{retry_note} | previous: {previous_error}"
            result = connection.execute(
                """UPDATE outbox_events SET state='pending', available_at=?,
                locked_by='', locked_at='', last_error=?, updated_at=?
                WHERE event_key=? AND state='dead_letter'""",
                (now, audit_error[:1000], now, str(event_key)),
            )
            return result.rowcount == 1

    def backfill_image_revisions(self) -> dict[str, int]:
        """Idempotently import compatibility metadata; evidence tables are untouched."""
        imported = active = skipped = 0
        with self._lock, self._session() as connection:
            rows = connection.execute("SELECT article_id, metadata_json FROM articles").fetchall()
            for row in rows:
                metadata = _decode(row["metadata_json"], {})
                identity = metadata.get("productIdentitySet") if isinstance(metadata.get("productIdentitySet"), dict) else {}
                manifest = metadata.get("imageManifest") if isinstance(metadata.get("imageManifest"), dict) else {}
                if not identity.get("revisionId") or not manifest.get("manifestRevisionId"):
                    skipped += 1
                    continue
                self._persist_image_revision_rows(connection, str(row["article_id"]), identity, manifest, now=_now_iso())
                imported += 1
        for row in rows:
            metadata = _decode(row["metadata_json"], {})
            identity = metadata.get("productIdentitySet") if isinstance(metadata.get("productIdentitySet"), dict) else {}
            manifest = metadata.get("imageManifest") if isinstance(metadata.get("imageManifest"), dict) else {}
            legacy_mfds_rights = any(
                str(((asset.get("publicationRights") or {}).get("basis") or "")) == "operator_policy_mfds"
                for subject in (identity.get("subjects") or []) if isinstance(subject, dict)
                for asset in (subject.get("officialAssets") or []) if isinstance(asset, dict)
            )
            if legacy_mfds_rights:
                continue
            if manifest.get("manifestRevisionId") and (manifest.get("readiness") or {}).get("state") == "ready":
                try:
                    self.activate_image_revision(str(row["article_id"]), str(manifest["manifestRevisionId"]), expected_pointer_version=0)
                    active += 1
                except RuntimeError:
                    pass
                except ValueError:
                    pass
        return {"imported": imported, "activated": active, "skipped": skipped}

    def find_near_duplicate_images(self, perceptual_hash: str, *, exclude_article_id: str = "", max_distance: int = 6, limit: int = 20) -> list[dict[str, Any]]:
        """Return previously persisted images that are visually near-identical.

        The comparison is deliberately cross-article.  Reusing one shared
        asset for Naver and Tistory inside the same article is valid, while
        recycling it across unrelated articles is not.
        """
        value = str(perceptual_hash or "")
        if not value or value.startswith("sha:"):
            return []
        try:
            needle = int(value, 16)
        except ValueError:
            return []
        query = "SELECT article_id, asset_id, perceptual_hash, payload_json FROM image_assets WHERE perceptual_hash<>''"
        params: list[Any] = []
        if exclude_article_id:
            query += " AND article_id<>?"
            params.append(str(exclude_article_id))
        query += " ORDER BY rowid DESC LIMIT 2000"
        with self._lock, self._session() as connection:
            rows = connection.execute(query, params).fetchall()
        matches: list[dict[str, Any]] = []
        for row in rows:
            candidate = str(row["perceptual_hash"] or "")
            if not candidate or candidate.startswith("sha:"):
                continue
            try:
                distance = (needle ^ int(candidate, 16)).bit_count()
            except ValueError:
                continue
            if distance <= max(0, int(max_distance)):
                matches.append({
                    "articleId": str(row["article_id"] or ""),
                    "assetId": str(row["asset_id"] or ""),
                    "distance": distance,
                    "asset": _decode(row["payload_json"], {}),
                })
                if len(matches) >= max(1, int(limit)):
                    break
        return matches

    def find_semantic_duplicate_images(self, description: str, *, exclude_article_id: str = "", threshold: float = 0.82, limit: int = 20) -> list[dict[str, Any]]:
        """Find repeated visible scenes from vision descriptions, never prompts."""
        stop = {"이미지", "사진", "장면", "모습", "사람", "한국", "있는", "보이는", "the", "and", "with", "image", "photo", "scene"}

        def tokens(value: str) -> set[str]:
            return {
                item for item in re.findall(r"[가-힣]{2,}|[a-z]{3,}", str(value or "").lower())
                if item not in stop
            }

        target = tokens(description)
        if len(target) < 2:
            return []
        query = "SELECT article_id, asset_id, actual_description FROM image_assets WHERE actual_description<>''"
        params: list[Any] = []
        if exclude_article_id:
            query += " AND article_id<>?"
            params.append(str(exclude_article_id))
        query += " ORDER BY rowid DESC LIMIT 2000"
        with self._lock, self._session() as connection:
            rows = connection.execute(query, params).fetchall()
        matches: list[dict[str, Any]] = []
        for row in rows:
            candidate = tokens(str(row["actual_description"] or ""))
            if not candidate:
                continue
            score = len(target & candidate) / max(1, len(target | candidate))
            if score >= float(threshold):
                matches.append({"articleId": str(row["article_id"] or ""), "assetId": str(row["asset_id"] or ""), "score": round(score, 3)})
        matches.sort(key=lambda item: float(item.get("score") or 0), reverse=True)
        return matches[: max(1, int(limit or 20))]

    def save_human_review(self, *, article_id: str, platform: str, reviewer_id: str, decision: str, revision_hash: str, review_types: list[str], notes: str = "") -> dict[str, Any]:
        if decision == "approved":
            with self._lock, self._session() as connection:
                document = connection.execute(
                    "SELECT revision_hash FROM documents WHERE article_id=? AND platform=? ORDER BY updated_at DESC LIMIT 1",
                    (article_id, platform),
                ).fetchone()
            if not document or str(document["revision_hash"] or "") != str(revision_hash or ""):
                raise ValueError("current revision does not match review revision")
        review_id = str(uuid.uuid4())
        now = _now_iso()
        with self._lock, self._session() as connection:
            connection.execute(
                """INSERT INTO human_reviews(review_id, article_id, platform,
                reviewer_id, decision, approved_revision_hash, review_types_json,
                notes, approved_at, invalidated_at, created_at)
                VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, '', ?)""",
                (review_id, article_id, platform, reviewer_id, decision, revision_hash, _json(review_types), notes, now if decision == "approved" else "", now),
            )
        return self.latest_human_review(article_id, platform)

    def set_document_quality_state(self, article_id: str, platform: str, revision_hash: str, state: str) -> dict[str, Any]:
        if state not in {"hard_block", "manual_hold", "pass_unapproved", "publish_ready"}:
            raise ValueError("invalid document quality state")
        with self._lock, self._session() as connection:
            result = connection.execute(
                "UPDATE documents SET quality_state=?, updated_at=? WHERE article_id=? AND platform=? AND revision_hash=?",
                (state, _now_iso(), article_id, platform, revision_hash),
            )
            if result.rowcount != 1:
                raise ValueError("document revision not found")
        return self.article_bundle(article_id, platform=platform)

    def latest_human_review(self, article_id: str, platform: str) -> dict[str, Any]:
        with self._lock, self._session() as connection:
            row = connection.execute(
                "SELECT * FROM human_reviews WHERE article_id=? AND platform=? ORDER BY created_at DESC LIMIT 1",
                (article_id, platform),
            ).fetchone()
        if not row:
            return {}
        item = dict(row)
        item["reviewTypes"] = _decode(item.pop("review_types_json", "[]"), [])
        return item

    # ------------------------------------------------------------------
    # Durable publish state machine
    # ------------------------------------------------------------------
    def create_publish_job(self, *, article_id: str, platform: str, revision_hash: str, scheduled_at_utc: str = "", schedule_timezone: str = "Asia/Seoul", desired_settings: dict[str, Any] | None = None, publish_job_id: str | None = None) -> dict[str, Any]:
        key_seed = f"{article_id}|{platform}|{revision_hash}|{scheduled_at_utc}"
        idempotency_key = str(uuid.uuid5(uuid.NAMESPACE_URL, key_seed))
        identifier = publish_job_id or str(uuid.uuid4())
        now = _now_iso()
        with self._lock, self._session() as connection:
            document = connection.execute(
                "SELECT quality_state FROM documents WHERE article_id=? AND platform=? AND revision_hash=?",
                (article_id, platform, revision_hash),
            ).fetchone()
            review = connection.execute(
                """SELECT decision, approved_revision_hash, invalidated_at FROM human_reviews
                WHERE article_id=? AND platform=? ORDER BY created_at DESC LIMIT 1""",
                (article_id, platform),
            ).fetchone()
            if not document or str(document["quality_state"] or "") != "publish_ready":
                raise ValueError("document is not publish_ready")
            if not review or review["decision"] != "approved" or review["approved_revision_hash"] != revision_hash or review["invalidated_at"]:
                raise ValueError("current revision is not approved")
            connection.execute(
                """INSERT INTO publish_jobs(publish_job_id, article_id, platform,
                revision_hash, idempotency_key, state, scheduled_at_utc,
                schedule_timezone, desired_settings_json, created_at, updated_at)
                VALUES(?, ?, ?, ?, ?, 'QUEUED', ?, ?, ?, ?, ?)
                ON CONFLICT(idempotency_key) DO NOTHING""",
                (identifier, article_id, platform, revision_hash, idempotency_key, scheduled_at_utc, schedule_timezone, _json(desired_settings), now, now),
            )
            row = connection.execute("SELECT * FROM publish_jobs WHERE idempotency_key=?", (idempotency_key,)).fetchone()
        return self._publish_row(row)

    @staticmethod
    def _publish_row(row: sqlite3.Row | None) -> dict[str, Any]:
        if not row:
            return {}
        item = dict(row)
        item["desiredSettings"] = _decode(item.pop("desired_settings_json", "{}"), {})
        aliases = {
            "publish_job_id": "publishJobId", "article_id": "articleId",
            "revision_hash": "revisionHash", "idempotency_key": "idempotencyKey",
            "scheduled_at_utc": "scheduledAtUtc", "schedule_timezone": "scheduleTimezone",
            "lease_owner": "leaseOwner", "lease_until": "leaseUntil",
            "attempt_count": "attemptCount", "remote_post_id": "remotePostId",
            "remote_post_url": "remotePostUrl", "error_code": "errorCode",
            "error_message": "errorMessage", "created_at": "createdAt", "updated_at": "updatedAt",
        }
        for source, target in aliases.items():
            item[target] = item.pop(source, None)
        return item

    def get_publish_job(self, publish_job_id: str) -> dict[str, Any]:
        with self._lock, self._session() as connection:
            row = connection.execute("SELECT * FROM publish_jobs WHERE publish_job_id=?", (publish_job_id,)).fetchone()
        return self._publish_row(row)

    def list_publish_jobs(self, *, states: Iterable[str] | None = None, limit: int = 200) -> list[dict[str, Any]]:
        query = "SELECT * FROM publish_jobs"
        params: list[Any] = []
        values = [str(item) for item in (states or []) if str(item)]
        if values:
            query += " WHERE state IN (" + ",".join("?" for _ in values) + ")"
            params.extend(values)
        query += " ORDER BY updated_at DESC LIMIT ?"
        params.append(max(1, min(1000, int(limit or 200))))
        with self._lock, self._session() as connection:
            rows = connection.execute(query, params).fetchall()
        return [self._publish_row(row) for row in rows]

    def transition_publish_job(self, publish_job_id: str, to_state: str, *, event: str = "", expected_state: str = "", remote_post_id: str = "", remote_post_url: str = "", manifest: dict[str, Any] | None = None, verification: dict[str, Any] | None = None, error_code: str = "", error_message: str = "") -> dict[str, Any]:
        to_state = str(to_state or "").upper()
        current = self.get_publish_job(publish_job_id)
        if not current:
            raise ValueError("publish job not found")
        from_state = str(current.get("state") or "")
        if expected_state and from_state != expected_state:
            raise ValueError(f"publish state changed: expected {expected_state}, got {from_state}")
        if to_state not in PUBLISH_TRANSITIONS.get(from_state, set()):
            raise ValueError(f"invalid publish transition: {from_state} -> {to_state}")
        if to_state == "PUBLISHED" and not (remote_post_id or remote_post_url or current.get("remotePostId") or current.get("remotePostUrl")):
            raise ValueError("remote post identity is required before PUBLISHED")
        if to_state == "PUBLISHED":
            proof = verification if isinstance(verification, dict) else {}
            desired = current.get("desiredSettings") if isinstance(current.get("desiredSettings"), dict) else {}
            if not proof.get("contentConfirmed") or not proof.get("visibilityConfirmed"):
                raise ValueError("content and visibility postconditions are required before PUBLISHED")
            remote_check = proof.get("remotePublicCheck") if isinstance(proof.get("remotePublicCheck"), dict) else {}
            if not remote_check.get("confirmed"):
                raise ValueError("confirmed remote public page is required before PUBLISHED")
            render_manifest = proof.get("renderManifest") if isinstance(proof.get("renderManifest"), dict) else {}
            if (render_manifest.get("blockIds") or render_manifest.get("blockTypeCounts")) and not proof.get("inputManifestConfirmed"):
                raise ValueError("exact structured manifest postcondition is required before PUBLISHED")
            if desired.get("representativeAssetId") and not proof.get("representativeImageConfirmed"):
                raise ValueError("representative image postcondition is required before PUBLISHED")
        now = _now_iso()
        keep_lease = to_state in LEASED_EXECUTION_STATES
        with self._lock, self._session() as connection:
            if to_state == "PUBLISHED":
                latest_document = connection.execute(
                    "SELECT revision_hash, quality_state FROM documents WHERE article_id=? AND platform=? ORDER BY updated_at DESC, rowid DESC LIMIT 1",
                    (str(current.get("articleId") or ""), str(current.get("platform") or "")),
                ).fetchone()
                latest_review = connection.execute(
                    """SELECT decision, approved_revision_hash, invalidated_at FROM human_reviews
                    WHERE article_id=? AND platform=? ORDER BY created_at DESC, rowid DESC LIMIT 1""",
                    (str(current.get("articleId") or ""), str(current.get("platform") or "")),
                ).fetchone()
                expected_revision = str(current.get("revisionHash") or "")
                if (
                    not latest_document
                    or str(latest_document["revision_hash"] or "") != expected_revision
                    or str(latest_document["quality_state"] or "") != "publish_ready"
                    or not latest_review
                    or str(latest_review["decision"] or "") != "approved"
                    or str(latest_review["approved_revision_hash"] or "") != expected_revision
                    or bool(latest_review["invalidated_at"])
                ):
                    raise ValueError("approved revision changed before PUBLISHED")
            result = connection.execute(
                """UPDATE publish_jobs SET state=?, remote_post_id=?, remote_post_url=?,
                error_code=?, error_message=?, lease_owner=?, lease_until=?, updated_at=?
                WHERE publish_job_id=? AND state=?""",
                (
                    to_state, remote_post_id or current.get("remotePostId") or "",
                    remote_post_url or current.get("remotePostUrl") or "", error_code,
                    error_message,
                    str(current.get("leaseOwner") or "") if keep_lease else "",
                    str(current.get("leaseUntil") or "") if keep_lease else "",
                    now, publish_job_id, from_state,
                ),
            )
            if result.rowcount != 1:
                raise ValueError("publish transition lost optimistic lock")
            self._insert_publish_attempt(connection, publish_job_id, int(current.get("attemptCount") or 0), from_state, to_state, event, remote_post_id, remote_post_url, manifest, verification, error_code, error_message)
        return self.get_publish_job(publish_job_id)

    def advance_publish_job(
        self,
        publish_job_id: str,
        target_state: str,
        *,
        event: str = "runtime_progress",
        manifest: dict[str, Any] | None = None,
        verification: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Advance an active publish job without skipping durable checkpoints.

        Desktop progress events can be coalesced or arrive late.  Persisting
        every intermediate state here keeps restart recovery deterministic and
        prevents UI timing from bypassing content/media/metadata verification.
        Terminal and failure transitions must still use ``transition_publish_job``.
        """
        target = str(target_state or "").upper()
        if target not in PUBLISH_EXECUTION_ORDER:
            raise ValueError(f"unsupported execution target: {target}")
        current = self.get_publish_job(publish_job_id)
        if not current:
            raise ValueError("publish job not found")
        state = str(current.get("state") or "")
        if state in {"PUBLISHED", "CANCELLED", "FAILED_MANUAL", "SUBMITTED_UNCONFIRMED"}:
            return current
        if state == "QUEUED":
            raise ValueError("publish job must be leased before execution")
        if state == "FAILED_RETRYABLE":
            raise ValueError("retryable job must be requeued and leased before execution")
        try:
            start_index = PUBLISH_EXECUTION_ORDER.index(state)
            target_index = PUBLISH_EXECUTION_ORDER.index(target)
        except ValueError as exc:
            raise ValueError(f"publish job is not in an execution state: {state}") from exc
        if target_index <= start_index:
            return current
        for next_state in PUBLISH_EXECUTION_ORDER[start_index + 1:target_index + 1]:
            current = self.transition_publish_job(
                publish_job_id,
                next_state,
                event=f"{event}:{next_state.lower()}",
                manifest=manifest if next_state == target else None,
                verification=verification if next_state == target else None,
            )
        return current

    def reschedule_publish_job(self, publish_job_id: str, scheduled_at_utc: str) -> dict[str, Any]:
        """Move only a non-submitted job and keep its idempotency identity."""
        current = self.get_publish_job(publish_job_id)
        if not current:
            raise ValueError("publish job not found")
        if current.get("state") not in {"QUEUED", "FAILED_RETRYABLE", "FAILED_MANUAL"}:
            raise ValueError("only queued or failed jobs can be rescheduled")
        with self._lock, self._session() as connection:
            connection.execute(
                """UPDATE publish_jobs SET scheduled_at_utc=?, updated_at=?
                WHERE publish_job_id=?""",
                (str(scheduled_at_utc or ""), _now_iso(), publish_job_id),
            )
        return self.get_publish_job(publish_job_id)

    def renew_publish_lease(self, publish_job_id: str, owner: str, *, lease_seconds: int = 300) -> dict[str, Any]:
        current = self.get_publish_job(publish_job_id)
        if not current or current.get("state") not in LEASED_EXECUTION_STATES:
            raise ValueError("publish job is not actively leased")
        if str(current.get("leaseOwner") or "") != str(owner or ""):
            raise ValueError("publish lease owner mismatch")
        until = (datetime.now(timezone.utc) + timedelta(seconds=max(30, int(lease_seconds or 300)))).isoformat(timespec="seconds")
        with self._lock, self._session() as connection:
            connection.execute(
                "UPDATE publish_jobs SET lease_until=?, updated_at=? WHERE publish_job_id=? AND lease_owner=?",
                (until, _now_iso(), publish_job_id, owner),
            )
        return self.get_publish_job(publish_job_id)

    def _insert_publish_attempt(self, connection: sqlite3.Connection, publish_job_id: str, attempt_no: int, from_state: str, to_state: str, event: str, remote_post_id: str, remote_post_url: str, manifest: dict[str, Any] | None, verification: dict[str, Any] | None, error_code: str, error_message: str) -> None:
        connection.execute(
            """INSERT INTO publish_attempts(attempt_id, publish_job_id, attempt_no,
            from_state, to_state, event, remote_post_id, remote_post_url,
            manifest_json, verification_json, error_code, error_message, created_at)
            VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (str(uuid.uuid4()), publish_job_id, attempt_no, from_state, to_state, event, remote_post_id, remote_post_url, _json(manifest), _json(verification), error_code, error_message, _now_iso()),
        )

    def claim_due_publish_job(self, owner: str, *, lease_seconds: int = 300, now_utc: str = "") -> dict[str, Any]:
        now_dt = datetime.fromisoformat((now_utc or _now_iso()).replace("Z", "+00:00"))
        if now_dt.tzinfo is None:
            now_dt = now_dt.replace(tzinfo=timezone.utc)
        now = now_dt.astimezone(timezone.utc).isoformat(timespec="seconds")
        lease_until = (now_dt.astimezone(timezone.utc) + timedelta(seconds=max(30, lease_seconds))).isoformat(timespec="seconds")
        with self._lock, self._session() as connection:
            row = connection.execute(
                """SELECT * FROM publish_jobs WHERE state='QUEUED'
                AND (scheduled_at_utc='' OR scheduled_at_utc<=?)
                AND remote_post_id='' AND remote_post_url=''
                AND attempt_count<3
                ORDER BY scheduled_at_utc, created_at LIMIT 1""",
                (now,),
            ).fetchone()
            if not row:
                return {}
            result = connection.execute(
                """UPDATE publish_jobs SET state='LEASED', lease_owner=?, lease_until=?,
                attempt_count=attempt_count+1, updated_at=?
                WHERE publish_job_id=? AND state='QUEUED'""",
                (owner, lease_until, now, row["publish_job_id"]),
            )
            if result.rowcount != 1:
                return {}
            self._insert_publish_attempt(connection, row["publish_job_id"], int(row["attempt_count"] or 0) + 1, "QUEUED", "LEASED", "lease_claimed", "", "", {}, {}, "", "")
        return self.get_publish_job(str(row["publish_job_id"]))

    def recover_expired_publish_leases(self, *, now_utc: str = "") -> dict[str, int]:
        now = (now_utc or _now_iso()).replace("Z", "+00:00")
        counts = {"requeued": 0, "unconfirmed": 0}
        with self._lock, self._session() as connection:
            rows = connection.execute(
                """SELECT * FROM publish_jobs WHERE state NOT IN ('PUBLISHED','CANCELLED','FAILED_MANUAL')
                AND lease_until<>'' AND lease_until<?""",
                (now,),
            ).fetchall()
            for row in rows:
                old = str(row["state"])
                new = "SUBMITTED_UNCONFIRMED" if old in {"SUBMITTING", "SUBMITTED_UNCONFIRMED"} else "QUEUED"
                connection.execute(
                    "UPDATE publish_jobs SET state=?, lease_owner='', lease_until='', updated_at=? WHERE publish_job_id=?",
                    (new, now, row["publish_job_id"]),
                )
                self._insert_publish_attempt(connection, row["publish_job_id"], int(row["attempt_count"] or 0), old, new, "expired_lease_recovery", "", "", {}, {}, "", "")
                counts["unconfirmed" if new == "SUBMITTED_UNCONFIRMED" else "requeued"] += 1
        return counts

    def reconcile_publish_job(self, publish_job_id: str, *, remote_post_id: str = "", remote_post_url: str = "", confirmed_missing: bool = False, verification: dict[str, Any] | None = None) -> dict[str, Any]:
        current = self.get_publish_job(publish_job_id)
        if not current:
            raise ValueError("publish job not found")
        if current.get("remotePostId") or current.get("remotePostUrl"):
            if current.get("state") != "PUBLISHED":
                return self.transition_publish_job(publish_job_id, "PUBLISHED", event="existing_remote_identity", remote_post_id=str(current.get("remotePostId") or ""), remote_post_url=str(current.get("remotePostUrl") or ""), verification=verification)
            return current
        if remote_post_id or remote_post_url:
            if current.get("state") not in {"SUBMITTING", "SUBMITTED_UNCONFIRMED"}:
                raise ValueError("remote reconciliation is only allowed after submit")
            return self.transition_publish_job(publish_job_id, "PUBLISHED", event="remote_reconciled", remote_post_id=remote_post_id, remote_post_url=remote_post_url, verification=verification)
        if confirmed_missing and current.get("state") == "SUBMITTED_UNCONFIRMED":
            return self.transition_publish_job(publish_job_id, "FAILED_RETRYABLE", event="remote_confirmed_missing", verification=verification, error_code="REMOTE_NOT_FOUND", error_message="remote post was not found during reconciliation")
        return current

    def publish_attempts(self, publish_job_id: str) -> list[dict[str, Any]]:
        with self._lock, self._session() as connection:
            rows = connection.execute("SELECT * FROM publish_attempts WHERE publish_job_id=? ORDER BY created_at", (publish_job_id,)).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["manifest"] = _decode(item.pop("manifest_json", "{}"), {})
            item["verification"] = _decode(item.pop("verification_json", "{}"), {})
            result.append(item)
        return result
