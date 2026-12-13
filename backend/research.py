from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from .agent_runtime import AgentRequest, AgentResponse, AgentRuntime
from .contract import redact_text
from .engine import EngineSelectionError
from .model_settings import ModelSettingsError, ModelSettingsService
from .task import CrawlerTask, TERMINAL_STATUSES
from .task_service import TaskService
from .tool_registry import ToolRegistry
from .research_repository_kernel import ResearchKernelRepositoryMixin
from .research_kernel import ResearchKernelActions


MAX_RESEARCH_QUESTION_CHARS = 10_000


class ResearchError(RuntimeError):
    code = "RESEARCH_ERROR"

    def __init__(self, code: str | None = None):
        self.code = code or self.code
        super().__init__("Research operation could not be completed.")


class ResearchNotFoundError(ResearchError):
    code = "RESEARCH_NOT_FOUND"


class ResearchInvalidStateError(ResearchError):
    code = "RESEARCH_INVALID_STATE"


class ResearchIdempotencyConflictError(ResearchError):
    code = "RESEARCH_IDEMPOTENCY_CONFLICT"


class ResearchBudgetExceeded(ResearchError):
    code = "RESEARCH_BUDGET_REACHED"


class ResearchWorkerDegradedError(ResearchError):
    code = "RESEARCH_WORKER_DEGRADED"


class ResearchConnectionUnavailableError(ResearchError):
    code = "RESEARCH_CONNECTION_UNAVAILABLE"


class ResearchState(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    PAUSED = "paused"
    COMPLETED = "completed"
    PARTIAL = "partial"
    FAILED = "failed"
    CANCELLING = "cancelling"
    CANCELLED = "cancelled"


class ResearchPhase(str, Enum):
    PLANNING = "planning"
    COLLECTING = "collecting"
    REPORTING = "reporting"
    BUDGET_REACHED = "budget_reached"


TERMINAL_RESEARCH_STATES = {
    ResearchState.COMPLETED,
    ResearchState.PARTIAL,
    ResearchState.FAILED,
    ResearchState.CANCELLED,
}


class ResearchBudget(BaseModel):
    model_config = ConfigDict(populate_by_name=True, frozen=True)

    max_model_calls: int = Field(alias="maxModelCalls", ge=1, le=20)
    max_tool_calls: int = Field(alias="maxToolCalls", ge=1, le=80)
    max_collection_tasks: int = Field(alias="maxCollectionTasks", ge=1, le=32)
    deadline_seconds: int = Field(alias="deadlineSeconds", ge=1, le=600)


class ResearchUsage(BaseModel):
    model_config = ConfigDict(populate_by_name=True, frozen=True)

    model_calls: int = Field(0, alias="modelCalls", ge=0)
    tool_calls: int = Field(0, alias="toolCalls", ge=0)
    collection_tasks: int = Field(0, alias="collectionTasks", ge=0)


class ResearchRun(BaseModel):
    model_config = ConfigDict(populate_by_name=True, frozen=True)

    id: str = Field(alias="researchId")
    question: str
    mode: str = "legacy"
    depth: str
    state: ResearchState
    phase: ResearchPhase
    created_at: datetime = Field(alias="createdAt")
    updated_at: datetime = Field(alias="updatedAt")
    started_at: datetime | None = Field(alias="startedAt")
    finished_at: datetime | None = Field(alias="finishedAt")
    deadline_at: datetime | None = Field(alias="deadlineAt")
    connection_id: str | None = Field(alias="connectionId")
    budget: ResearchBudget
    usage: ResearchUsage
    current_attempt: int = Field(alias="currentAttempt")
    stop_reason: str | None = Field(alias="stopReason")
    error_code: str | None = Field(alias="errorCode")
    resumable: bool
    result_text: str | None = Field(alias="resultText")
    provider: str | None
    actual_model: str | None = Field(alias="actualModel")
    catalog_version: str | None = Field(alias="catalogVersion")
    route_role: str | None = Field(alias="routeRole")
    idempotency_key: str = Field(exclude=True)
    request_fingerprint: str = Field(exclude=True)
    allowed_engine_ids: tuple[str, ...] | None = Field(default=None, alias="allowedEngineIds")


class ResearchAttempt(BaseModel):
    model_config = ConfigDict(populate_by_name=True, frozen=True)

    id: str = Field(alias="attemptId")
    research_id: str = Field(alias="researchId")
    ordinal: int
    status: str
    started_at: datetime | None = Field(alias="startedAt")
    finished_at: datetime | None = Field(alias="finishedAt")
    provider: str | None
    actual_model: str | None = Field(alias="actualModel")
    catalog_version: str | None = Field(alias="catalogVersion")
    route_role: str | None = Field(alias="routeRole")
    checkpoint_fingerprint: str = Field(alias="checkpointFingerprint")
    model_calls: int = Field(alias="modelCalls")
    tool_calls: int = Field(alias="toolCalls")
    collection_tasks: int = Field(alias="collectionTasks")
    completion_watermark: str | None = Field(alias="completionWatermark")
    error_code: str | None = Field(alias="errorCode")
    outcome_unknown: bool = Field(alias="outcomeUnknown")
    engine_id: str | None = Field(default=None, alias="engineId")
    engine_version: str | None = Field(default=None, alias="engineVersion")


def can_resume(run: ResearchRun, now: datetime | None = None) -> bool:
    current = now or datetime.now(timezone.utc)
    return (
        run.usage.model_calls < run.budget.max_model_calls
        and (run.deadline_at is None or current < run.deadline_at)
    )


def default_budget(depth: str) -> ResearchBudget:
    if depth == "standard":
        return ResearchBudget(maxModelCalls=4, maxToolCalls=12, maxCollectionTasks=4, deadlineSeconds=180)
    if depth == "deep":
        return ResearchBudget(maxModelCalls=8, maxToolCalls=24, maxCollectionTasks=8, deadlineSeconds=300)
    raise ResearchError("RESEARCH_INVALID_DEPTH")


def request_fingerprint(
    question: str,
    depth: str,
    connection_id: str | None,
    allowed_engine_ids: tuple[str, ...] | list[str] | None = None,
    mode: str = "legacy",
) -> str:
    # Fingerprint the original request, not the resolved default snapshot. Keep
    # omitted/null compatible with legacy hashes; explicit [] is rejected first.
    payload = json.dumps(
        {
            **({"mode": mode} if mode != "legacy" else {}),
            "question": question,
            "depth": depth,
            "connectionId": connection_id,
            "allowedEngineIds": sorted(allowed_engine_ids or ()),
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def operation_fingerprint(research_id: str, tool_name: str, value: BaseModel) -> str:
    """Fingerprint the semantic, validated call before TaskService fills mutable defaults."""
    payload = json.dumps(
        {
            "researchId": research_id,
            "tool": tool_name,
            "arguments": value.model_dump(by_alias=True, exclude_unset=True),
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class SQLiteResearchRepository(ResearchKernelRepositoryMixin):
    """Safe Research metadata over the application-owned SQLite database."""

    def __init__(self, database: Path):
        self.database = Path(database)
        self._lock = threading.RLock()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    @staticmethod
    def _run(row: sqlite3.Row) -> ResearchRun:
        return ResearchRun(
            researchId=row["id"],
            mode=row["mode"],
            question=row["question"],
            depth=row["depth"],
            state=ResearchState(row["state"]),
            phase=ResearchPhase(row["phase"]),
            createdAt=datetime.fromisoformat(row["created_at"]),
            updatedAt=datetime.fromisoformat(row["updated_at"]),
            startedAt=datetime.fromisoformat(row["started_at"]) if row["started_at"] else None,
            finishedAt=datetime.fromisoformat(row["finished_at"]) if row["finished_at"] else None,
            deadlineAt=datetime.fromisoformat(row["deadline_at"]) if row["deadline_at"] else None,
            connectionId=row["connection_id"],
            budget=ResearchBudget.model_validate(json.loads(row["budget_json"])),
            usage=ResearchUsage.model_validate(json.loads(row["usage_json"])),
            currentAttempt=row["current_attempt"],
            stopReason=row["stop_reason"],
            errorCode=row["error_code"],
            resumable=bool(row["resumable"]),
            resultText=row["result_text"],
            provider=row["provider"],
            actualModel=row["actual_model"],
            catalogVersion=row["catalog_version"],
            routeRole=row["route_role"],
            idempotency_key=row["idempotency_key"],
            request_fingerprint=row["request_fingerprint"],
            allowedEngineIds=tuple(json.loads(row["allowed_engine_ids_json"]))
            if row["allowed_engine_ids_json"] else None,
        )

    @staticmethod
    def _attempt(row: sqlite3.Row) -> ResearchAttempt:
        return ResearchAttempt(
            attemptId=row["id"], researchId=row["research_id"], ordinal=row["ordinal"],
            status=row["status"],
            startedAt=datetime.fromisoformat(row["started_at"]) if row["started_at"] else None,
            finishedAt=datetime.fromisoformat(row["finished_at"]) if row["finished_at"] else None,
            provider=row["provider"], actualModel=row["actual_model"],
            catalogVersion=row["catalog_version"], routeRole=row["route_role"],
            checkpointFingerprint=row["checkpoint_fingerprint"], modelCalls=row["model_calls"],
            toolCalls=row["tool_calls"], collectionTasks=row["collection_tasks"],
            completionWatermark=row["completion_watermark"], errorCode=row["error_code"],
            outcomeUnknown=bool(row["outcome_unknown"]),
            engineId=row["engine_id"], engineVersion=row["engine_version"],
        )

    @staticmethod
    def _run_values(run: ResearchRun) -> tuple[Any, ...]:
        return (
            run.question, run.depth, run.state.value, run.phase.value,
            run.created_at.isoformat(), run.updated_at.isoformat(),
            run.started_at.isoformat() if run.started_at else None,
            run.finished_at.isoformat() if run.finished_at else None,
            run.deadline_at.isoformat() if run.deadline_at else None,
            run.connection_id,
            json.dumps(run.budget.model_dump(by_alias=True), sort_keys=True),
            json.dumps(run.usage.model_dump(by_alias=True), sort_keys=True),
            run.current_attempt, run.stop_reason, run.error_code, int(run.resumable),
            run.result_text, run.provider, run.actual_model, run.catalog_version, run.route_role,
            json.dumps(list(run.allowed_engine_ids), sort_keys=True)
            if run.allowed_engine_ids is not None else None,
            run.id,
        )

    def create_or_get(
        self,
        question: str,
        depth: str,
        connection_id: str | None,
        idempotency_key: str,
        allowed_engine_ids: tuple[str, ...] | list[str] | None = None,
        resolve_default_engines: Callable[[], tuple[str, ...]] | None = None,
        mode: str = "legacy",
    ) -> tuple[ResearchRun, bool]:
        if allowed_engine_ids is not None and not allowed_engine_ids:
            raise ResearchError("RESEARCH_ALLOWED_ENGINES_EMPTY")
        normalized_allowed = (
            tuple(sorted(set(allowed_engine_ids))) if allowed_engine_ids is not None else None
        )
        fingerprint = request_fingerprint(question, depth, connection_id, normalized_allowed, mode)
        with self._lock, self._connect() as connection:
            existing = connection.execute(
                "SELECT * FROM research_runs WHERE idempotency_key=?", (idempotency_key,)
            ).fetchone()
            if existing is not None:
                run = self._run(existing)
                if run.request_fingerprint != fingerprint:
                    raise ResearchIdempotencyConflictError()
                return run, False
            # Only new service-created defaults resolve here. Legacy null rows
            # retain their real history, and replay never re-resolves eligibility.
            frozen_allowed = (
                resolve_default_engines()
                if normalized_allowed is None and resolve_default_engines is not None
                else normalized_allowed
            )
            now = datetime.now(timezone.utc)
            run = ResearchRun(
                researchId=f"research_{uuid4().hex}", question=question, depth=depth, mode=mode,
                state=ResearchState.PAUSED if mode == "explicit" else ResearchState.QUEUED, phase=ResearchPhase.PLANNING,
                createdAt=now, updatedAt=now, startedAt=None, finishedAt=None, deadlineAt=None,
                connectionId=connection_id, budget=default_budget(depth), usage=ResearchUsage(),
                currentAttempt=0, stopReason=None, errorCode=None, resumable=False, resultText=None,
                provider=None, actualModel=None, catalogVersion=None, routeRole=None,
                idempotency_key=idempotency_key, request_fingerprint=fingerprint,
                allowedEngineIds=frozen_allowed,
            )
            connection.execute(
                """INSERT INTO research_runs (
                    id, question, depth, state, phase, created_at, updated_at, started_at, finished_at,
                    deadline_at, connection_id, budget_json, usage_json, current_attempt, stop_reason,
                    error_code, resumable, idempotency_key, request_fingerprint, result_text, provider,
                    actual_model, catalog_version, route_role, allowed_engine_ids_json, mode
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    run.id, run.question, run.depth, run.state.value, run.phase.value,
                    run.created_at.isoformat(), run.updated_at.isoformat(), None, None, None,
                    run.connection_id, json.dumps(run.budget.model_dump(by_alias=True), sort_keys=True),
                    json.dumps(run.usage.model_dump(by_alias=True), sort_keys=True), 0, None, None, 0,
                    idempotency_key, fingerprint, None, None, None, None, None,
                    json.dumps(list(frozen_allowed), sort_keys=True)
                    if frozen_allowed is not None else None, mode,
                ),
            )
        return run, True

    def get(self, research_id: str) -> ResearchRun:
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM research_runs WHERE id=?", (research_id,)).fetchone()
        if row is None:
            raise ResearchNotFoundError()
        return self._run(row)

    def list(self, limit: int, offset: int) -> list[ResearchRun]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM research_runs ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?",
                (limit, offset),
            ).fetchall()
        return [self._run(row) for row in rows]

    def list_recoverable(self) -> list[ResearchRun]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM research_runs WHERE state IN ('queued', 'cancelling') "
                "ORDER BY created_at DESC, rowid DESC"
            ).fetchall()
        return [self._run(row) for row in rows]

    def count(self) -> int:
        with self._connect() as connection:
            return int(connection.execute("SELECT COUNT(*) FROM research_runs").fetchone()[0])

    def has_active_or_queued(self) -> bool:
        with self._connect() as connection:
            return connection.execute(
                "SELECT 1 FROM research_runs WHERE state IN ('queued', 'running', 'cancelling') LIMIT 1"
            ).fetchone() is not None

    def sync_all_collection_usage(self) -> None:
        """Recover an accurate task count after a crash between task insertion and counter update."""
        with self._lock, self._connect() as connection:
            rows = connection.execute("SELECT * FROM research_runs").fetchall()
            now = datetime.now(timezone.utc)
            for row in rows:
                run = self._run(row)
                count = connection.execute(
                    "SELECT COUNT(*) FROM crawler_tasks WHERE research_id=?", (run.id,)
                ).fetchone()[0]
                if count == run.usage.collection_tasks:
                    continue
                added = max(0, count - run.usage.collection_tasks)
                usage = run.usage.model_copy(update={"collection_tasks": count})
                connection.execute(
                    "UPDATE research_runs SET usage_json=?, updated_at=? WHERE id=?",
                    (json.dumps(usage.model_dump(by_alias=True), sort_keys=True), now.isoformat(), run.id),
                )
                if run.current_attempt and added:
                    connection.execute(
                        "UPDATE research_attempts SET collection_tasks=collection_tasks+? "
                        "WHERE research_id=? AND ordinal=?",
                        (added, run.id, run.current_attempt),
                    )

    def save(self, run: ResearchRun) -> None:
        with self._lock, self._connect() as connection:
            cursor = connection.execute(
                """UPDATE research_runs SET question=?, depth=?, state=?, phase=?, created_at=?,
                    updated_at=?, started_at=?, finished_at=?, deadline_at=?, connection_id=?, budget_json=?,
                    usage_json=?, current_attempt=?, stop_reason=?, error_code=?, resumable=?, result_text=?,
                    provider=?, actual_model=?, catalog_version=?, route_role=?,
                    allowed_engine_ids_json=? WHERE id=?""",
                self._run_values(run),
            )
            if cursor.rowcount != 1:
                raise ResearchNotFoundError()

    def create_attempt(self, run: ResearchRun) -> ResearchAttempt:
        now = datetime.now(timezone.utc)
        ordinal = run.current_attempt + 1
        fingerprint = hashlib.sha256(
            f"{run.id}:{ordinal}:{run.usage.model_dump_json()}".encode("utf-8")
        ).hexdigest()
        attempt = ResearchAttempt(
            attemptId=f"research_attempt_{uuid4().hex}", researchId=run.id, ordinal=ordinal,
            status="queued", startedAt=None, finishedAt=None, provider=None, actualModel=None,
            catalogVersion=None, routeRole=None, checkpointFingerprint=fingerprint,
            modelCalls=0, toolCalls=0, collectionTasks=0, completionWatermark=None,
            errorCode=None, outcomeUnknown=False,
        )
        run = run.model_copy(update={"current_attempt": ordinal, "updated_at": now})
        with self._lock, self._connect() as connection:
            connection.execute(
                """INSERT INTO research_attempts (
                    id, research_id, ordinal, status, started_at, finished_at, provider, actual_model,
                    catalog_version, route_role, checkpoint_fingerprint, model_calls, tool_calls,
                    collection_tasks, completion_watermark, error_code, outcome_unknown,
                    engine_id, engine_version
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    attempt.id, attempt.research_id, attempt.ordinal, attempt.status, None, None, None,
                    None, None, None, attempt.checkpoint_fingerprint, 0, 0, 0, None, None, 0,
                    attempt.engine_id, attempt.engine_version,
                ),
            )
            cursor = connection.execute(
                "UPDATE research_runs SET current_attempt=?, updated_at=? WHERE id=?",
                (ordinal, now.isoformat(), run.id),
            )
            if cursor.rowcount != 1:
                raise ResearchNotFoundError()
        return attempt

    def queue_resume(self, run: ResearchRun) -> tuple[ResearchRun, ResearchAttempt]:
        """Atomically append a resume attempt and make its parent runnable."""
        now = datetime.now(timezone.utc)
        ordinal = run.current_attempt + 1
        fingerprint = hashlib.sha256(
            f"{run.id}:{ordinal}:{run.usage.model_dump_json()}".encode("utf-8")
        ).hexdigest()
        attempt = ResearchAttempt(
            attemptId=f"research_attempt_{uuid4().hex}", researchId=run.id, ordinal=ordinal,
            status="queued", startedAt=None, finishedAt=None, provider=None, actualModel=None,
            catalogVersion=None, routeRole=None, checkpointFingerprint=fingerprint,
            modelCalls=0, toolCalls=0, collectionTasks=0, completionWatermark=None,
            errorCode=None, outcomeUnknown=False,
        )
        queued = run.model_copy(update={
            "state": ResearchState.QUEUED, "phase": ResearchPhase.PLANNING,
            "updated_at": now, "finished_at": None, "stop_reason": None, "error_code": None,
            "resumable": False, "current_attempt": ordinal,
        })
        with self._lock, self._connect() as connection:
            cursor = connection.execute(
                """UPDATE research_runs SET state=?, phase=?, updated_at=?, finished_at=?, current_attempt=?,
                   stop_reason=?, error_code=?, resumable=?
                   WHERE id=? AND state IN ('paused', 'partial') AND resumable=1 AND current_attempt=?""",
                (
                    queued.state.value, queued.phase.value, now.isoformat(), None, ordinal,
                    None, None, 0, queued.id, run.current_attempt,
                ),
            )
            if cursor.rowcount != 1:
                raise ResearchInvalidStateError()
            connection.execute(
                """INSERT INTO research_attempts (
                    id, research_id, ordinal, status, started_at, finished_at, provider, actual_model,
                    catalog_version, route_role, checkpoint_fingerprint, model_calls, tool_calls,
                    collection_tasks, completion_watermark, error_code, outcome_unknown,
                    engine_id, engine_version
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    attempt.id, attempt.research_id, attempt.ordinal, attempt.status, None, None, None,
                    None, None, None, attempt.checkpoint_fingerprint, 0, 0, 0, None, None, 0,
                    attempt.engine_id, attempt.engine_version,
                ),
            )
        return queued, attempt

    def current_attempt(self, research_id: str, ordinal: int) -> ResearchAttempt | None:
        if not ordinal:
            return None
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM research_attempts WHERE research_id=? AND ordinal=?",
                (research_id, ordinal),
            ).fetchone()
        return self._attempt(row) if row else None

    def list_attempts(self, research_id: str) -> list[ResearchAttempt]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM research_attempts WHERE research_id=? ORDER BY ordinal", (research_id,)
            ).fetchall()
        return [self._attempt(row) for row in rows]

    def save_attempt(self, attempt: ResearchAttempt) -> None:
        with self._lock, self._connect() as connection:
            cursor = connection.execute(
                """UPDATE research_attempts SET status=?, started_at=?, finished_at=?, provider=?,
                    actual_model=?, catalog_version=?, route_role=?, checkpoint_fingerprint=?, model_calls=?,
                    tool_calls=?, collection_tasks=?, completion_watermark=?, error_code=?, outcome_unknown=?,
                    engine_id=?, engine_version=?
                    WHERE id=?""",
                (
                    attempt.status, attempt.started_at.isoformat() if attempt.started_at else None,
                    attempt.finished_at.isoformat() if attempt.finished_at else None, attempt.provider,
                    attempt.actual_model, attempt.catalog_version, attempt.route_role,
                    attempt.checkpoint_fingerprint, attempt.model_calls, attempt.tool_calls,
                    attempt.collection_tasks, attempt.completion_watermark, attempt.error_code,
                     int(attempt.outcome_unknown), attempt.engine_id, attempt.engine_version, attempt.id,
                ),
            )
            if cursor.rowcount != 1:
                raise ResearchNotFoundError()

    def reserve_usage(self, research_id: str, field: str) -> ResearchRun:
        """Persist a started model/tool call before the side effect can happen."""
        limits = {
            "model_calls": "max_model_calls",
            "tool_calls": "max_tool_calls",
        }
        if field not in limits:
            raise ValueError("unsupported research usage field")
        with self._lock, self._connect() as connection:
            row = connection.execute("SELECT * FROM research_runs WHERE id=?", (research_id,)).fetchone()
            if row is None:
                raise ResearchNotFoundError()
            run = self._run(row)
            current = getattr(run.usage, field)
            if current >= getattr(run.budget, limits[field]):
                raise ResearchBudgetExceeded()
            usage = run.usage.model_copy(update={field: current + 1})
            now = datetime.now(timezone.utc)
            connection.execute(
                "UPDATE research_runs SET usage_json=?, updated_at=? WHERE id=?",
                (json.dumps(usage.model_dump(by_alias=True), sort_keys=True), now.isoformat(), research_id),
            )
            if run.current_attempt:
                column = "model_calls" if field == "model_calls" else "tool_calls"
                connection.execute(
                    f"UPDATE research_attempts SET {column}={column}+1 WHERE research_id=? AND ordinal=?",
                    (research_id, run.current_attempt),
                )
        return run.model_copy(update={"usage": usage, "updated_at": now})

    def sync_collection_usage(self, research_id: str) -> ResearchRun:
        with self._lock, self._connect() as connection:
            row = connection.execute("SELECT * FROM research_runs WHERE id=?", (research_id,)).fetchone()
            if row is None:
                raise ResearchNotFoundError()
            run = self._run(row)
            count = connection.execute(
                "SELECT COUNT(*) FROM crawler_tasks WHERE research_id=?", (research_id,)
            ).fetchone()[0]
            added = max(0, count - run.usage.collection_tasks)
            usage = run.usage.model_copy(update={"collection_tasks": count})
            now = datetime.now(timezone.utc)
            connection.execute(
                "UPDATE research_runs SET usage_json=?, updated_at=? WHERE id=?",
                (json.dumps(usage.model_dump(by_alias=True), sort_keys=True), now.isoformat(), research_id),
            )
            if run.current_attempt and added:
                connection.execute(
                    "UPDATE research_attempts SET collection_tasks=collection_tasks+? "
                    "WHERE research_id=? AND ordinal=?",
                    (added, research_id, run.current_attempt),
                )
        return run.model_copy(update={"usage": usage, "updated_at": now})

    def reconcile_interrupted(self) -> list[ResearchRun]:
        """Turn unknown in-flight model calls into an explicit, non-replayed paused state."""
        recovered: list[ResearchRun] = []
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM research_runs WHERE mode='legacy' AND state='running'"
            ).fetchall()
            now = datetime.now(timezone.utc)
            for row in rows:
                run = self._run(row)
                if run.current_attempt:
                    connection.execute(
                        """UPDATE research_attempts SET status='interrupted', finished_at=?,
                           error_code='RESEARCH_INTERRUPTED', outcome_unknown=1
                           WHERE research_id=? AND ordinal=? AND status IN ('queued', 'running')""",
                        (now.isoformat(), run.id, run.current_attempt),
                    )
                paused = run.model_copy(update={
                    "state": ResearchState.PAUSED, "updated_at": now, "resumable": can_resume(run, now),
                    "stop_reason": "APP_INTERRUPTED", "error_code": "RESEARCH_INTERRUPTED",
                })
                connection.execute(
                    """UPDATE research_runs SET state=?, updated_at=?, stop_reason=?, error_code=?, resumable=?
                    WHERE id=?""",
                    (paused.state.value, now.isoformat(), paused.stop_reason, paused.error_code, int(paused.resumable), paused.id),
                )
                recovered.append(paused)
        return recovered


class ResearchExecutionContext:
    """Server-owned authority passed to the Runtime and Registry, never to model schemas."""

    def __init__(
        self, research_id: str, repository: SQLiteResearchRepository, budget: ResearchBudget
    ) -> None:
        self.research_id = research_id
        self.repository = repository
        self.budget = budget
        self.cancel_event = asyncio.Event()

    def before_model_call(self) -> None:
        self.repository.reserve_usage(self.research_id, "model_calls")

    def before_tool_call(self) -> None:
        self.repository.reserve_usage(self.research_id, "tool_calls")

    async def create_collection_task(
        self, task_service: TaskService, tool_name: str, value: BaseModel, request
    ) -> CrawlerTask:
        if self.cancel_event.is_set():
            raise asyncio.CancelledError
        fingerprint = operation_fingerprint(self.research_id, tool_name, value)
        existing = getattr(task_service.repository, "get_research_operation", lambda *_: None)(
            self.research_id, fingerprint
        )
        if existing is not None:
            return existing
        run = self.repository.get(self.research_id)
        if self.cancel_event.is_set() or run.state is not ResearchState.RUNNING:
            raise asyncio.CancelledError
        if run.allowed_engine_ids is None:
            # Historical rows have no provable creation context. Existing
            # operations above can be read, but new collection fails closed.
            raise ResearchError("RESEARCH_ENGINE_SNAPSHOT_MISSING")
        selected_engine = getattr(value, "engine_id", None)
        if selected_engine and selected_engine not in run.allowed_engine_ids:
            raise ResearchError("RESEARCH_ENGINES_UNAVAILABLE")
        if run.phase is not ResearchPhase.COLLECTING:
            self.repository.save(run.model_copy(update={
                "phase": ResearchPhase.COLLECTING, "updated_at": datetime.now(timezone.utc),
            }))
        if self.cancel_event.is_set():
            raise asyncio.CancelledError
        try:
            task = await task_service.create_task(
                request,
                auto_start=True,
                research_id=self.research_id,
                operation_fingerprint=fingerprint,
                max_collection_tasks=self.budget.max_collection_tasks,
                require_research_running=True,
                allowed_engine_ids=[selected_engine] if selected_engine else run.allowed_engine_ids,
            )
            attempt = self.repository.current_attempt(self.research_id, run.current_attempt)
            if attempt and attempt.engine_id is None and task.engine_id:
                self.repository.save_attempt(attempt.model_copy(update={
                    "engine_id": task.engine_id,
                    "engine_version": task.engine_version,
                }))
        except RuntimeError as exc:
            if str(exc) == "RESEARCH_COLLECTION_BUDGET_REACHED":
                raise ResearchBudgetExceeded() from None
            if str(exc) == "RESEARCH_NOT_RUNNING":
                raise asyncio.CancelledError from None
            raise
        self.repository.sync_collection_usage(self.research_id)
        return task


class ResearchService(ResearchKernelActions):
    """One local persistent Research worker over the existing Agent and Task boundaries."""

    def __init__(
        self,
        repository: SQLiteResearchRepository,
        task_service: TaskService,
        model_settings: ModelSettingsService,
        agent_gate: asyncio.Lock,
    ) -> None:
        self.repository = repository
        self.task_service = task_service
        self.model_settings = model_settings
        self.agent_gate = agent_gate
        self._queue: asyncio.Queue[str] = asyncio.Queue()
        self._scheduled: set[str] = set()
        self._worker: asyncio.Task[None] | None = None
        self._active_execution: asyncio.Task[None] | None = None
        self._active_research_id: str | None = None
        self._contexts: dict[str, ResearchExecutionContext] = {}
        self._shutting_down = False
        self._health = "stopped"
        self._last_error_code: str | None = None
        self._last_error_message: str | None = None
        self._kernel_admission = threading.RLock()
        self._kernel_active: dict[str, asyncio.Task] = {}

    @property
    def health(self) -> dict[str, str | None]:
        if self._health != "degraded" and self._worker and self._worker.done() and not self._shutting_down:
            return {
                "status": "degraded", "lastErrorCode": "RESEARCH_WORKER_FAILED",
                "lastErrorMessage": "Research worker stopped unexpectedly.",
            }
        return {
            "status": self._health,
            "lastErrorCode": self._last_error_code,
            "lastErrorMessage": self._last_error_message,
        }

    async def startup(self) -> None:
        if self._worker and not self._worker.done():
            return
        self._shutting_down = False
        try:
            self.repository.reconcile_interrupted()
            self.repository.reconcile_kernel_interrupted()
            self.repository.sync_all_collection_usage()
            for run in self.repository.list_recoverable():
                if run.mode == "explicit":
                    if run.state is ResearchState.CANCELLING:
                        await self.cancel(run.id)
                    continue
                if run.state is ResearchState.QUEUED:
                    self._schedule(run.id)
                elif run.state is ResearchState.CANCELLING:
                    await self.cancel(run.id)
        except Exception:
            self._degrade("RESEARCH_REPOSITORY_FAILED", "Research state could not be reconciled.")
            return
        self._health = "running"
        self._worker = asyncio.create_task(self._run_worker())

    async def shutdown(self) -> None:
        self._shutting_down = True
        active_kernel = list(self._kernel_active.values())
        for action in active_kernel:
            action.cancel()
        if active_kernel:
            await asyncio.gather(*active_kernel, return_exceptions=True)
        if self._active_execution and not self._active_execution.done():
            self._active_execution.cancel()
            await asyncio.gather(self._active_execution, return_exceptions=True)
        if self._worker and not self._worker.done():
            self._worker.cancel()
            await asyncio.gather(self._worker, return_exceptions=True)
        self._health = "stopped"

    def create(
        self, question: str, depth: str, connection_id: str | None, idempotency_key: str,
        allowed_engine_ids: tuple[str, ...] | list[str] | None = None,
        mode: str = "legacy",
    ) -> tuple[ResearchRun, bool]:
        if mode not in {"legacy", "explicit"}:
            raise ResearchError("RESEARCH_MODE_INVALID")
        if allowed_engine_ids is not None:
            if not allowed_engine_ids:
                raise ResearchError("RESEARCH_ALLOWED_ENGINES_EMPTY")
            known_ids = {item.engine_id for item in self.task_service.engine_registry.definitions()}
            if any(engine_id not in known_ids for engine_id in allowed_engine_ids):
                raise ResearchError("RESEARCH_ENGINE_UNKNOWN")
        if self._shutting_down or self.health["status"] != "running":
            raise ResearchWorkerDegradedError()
        try:
            with self._kernel_admission:
                run, created = self.repository.create_or_get(
                    question, depth, connection_id, idempotency_key, allowed_engine_ids,
                    self._default_allowed_engine_ids, mode=mode,
                )
        except sqlite3.Error:
            self._degrade("RESEARCH_REPOSITORY_FAILED", "Research state could not be saved.")
            raise ResearchWorkerDegradedError() from None
        if run.mode == "legacy" and run.state is ResearchState.QUEUED:
            self._schedule(run.id)
        return run, created

    def _default_allowed_engine_ids(self) -> tuple[str, ...]:
        registry = self.task_service.engine_registry
        allowed: list[str] = []
        for definition in sorted(registry.definitions(), key=lambda item: item.engine_id):
            for capability in definition.capabilities:
                if capability.operation == "account":
                    continue
                try:
                    registry.select(capability.platform, capability.operation, (definition.engine_id,))
                except EngineSelectionError:
                    continue
                allowed.append(definition.engine_id)
                break
        if not allowed:
            raise ResearchError("RESEARCH_ENGINES_UNAVAILABLE")
        return tuple(allowed)

    def list(self, limit: int, offset: int) -> list[ResearchRun]:
        return self.repository.list(limit, offset)

    def get(self, research_id: str) -> ResearchRun:
        return self.repository.get(research_id)

    def has_active_or_queued(self) -> bool:
        try:
            return self.repository.has_active_or_queued()
        except Exception:
            return True

    def attempts(self, research_id: str) -> list[ResearchAttempt]:
        return self.repository.list_attempts(research_id)

    async def owned_tasks(self, research_id: str) -> list[CrawlerTask]:
        return await self.task_service.list_research_tasks(research_id)

    async def _resume_instruction(self, run: ResearchRun) -> str | None:
        if run.current_attempt <= 1:
            return None
        tasks = await self.owned_tasks(run.id)
        remaining = {
            "modelCalls": max(0, run.budget.max_model_calls - run.usage.model_calls),
            "toolCalls": max(0, run.budget.max_tool_calls - run.usage.tool_calls),
            "collectionTasks": max(0, run.budget.max_collection_tasks - run.usage.collection_tasks),
            "deadlineSeconds": max(
                0, int((run.deadline_at - datetime.now(timezone.utc)).total_seconds())
            ) if run.deadline_at else run.budget.deadline_seconds,
        }
        checkpoint = {
            "attempt": run.current_attempt,
            "remainingBudget": remaining,
            "ownedTasks": [
                {
                    "taskId": task.id,
                    "platform": task.platform,
                    "crawlerType": task.crawler_type,
                    "status": task.status.value,
                    "errorCode": task.error_code,
                    "operationFingerprint": task.operation_fingerprint,
                }
                for task in tasks
            ],
            "priorSafeResult": redact_text(run.result_text or "")[:8_000],
        }
        return (
            "This is a resumed Research attempt. Continue from this server-generated checkpoint; "
            "do not repeat a confirmed collection operation or assume an interrupted model response completed.\n"
            + json.dumps(checkpoint, ensure_ascii=False, separators=(",", ":"))
        )

    def resume(self, research_id: str) -> ResearchRun:
        with self._kernel_admission:
            run = self.repository.get(research_id)
            if run.mode != "legacy":
                raise ResearchInvalidStateError()
            if run.allowed_engine_ids is None:
                raise ResearchError("RESEARCH_ENGINE_SNAPSHOT_MISSING")
            if run.state not in {ResearchState.PAUSED, ResearchState.PARTIAL} or not run.resumable:
                raise ResearchInvalidStateError()
            if not can_resume(run):
                return self._finish_budget(run)
            try:
                self._assert_connection_available(run)
                self.model_settings.resolve_model_config(run.connection_id or "")
            except ModelSettingsError:
                raise ResearchConnectionUnavailableError() from None
            queued, _attempt = self.repository.queue_resume(run)
            self._schedule(queued.id)
            return queued

    async def cancel(self, research_id: str) -> ResearchRun:
        with self._kernel_admission:
            run = self.repository.get(research_id)
            if run.state in TERMINAL_RESEARCH_STATES:
                raise ResearchInvalidStateError()
            now = datetime.now(timezone.utc)
            cancelling = run.model_copy(update={
                "state": ResearchState.CANCELLING, "updated_at": now,
                "stop_reason": "CANCELLED_BY_USER", "error_code": None, "resumable": False,
            })
            self.repository.save(cancelling)
            action = self._kernel_active.get(research_id)
        if action and action is not asyncio.current_task():
            action.cancel()
            await asyncio.gather(action, return_exceptions=True)
        context = self._contexts.get(research_id)
        if context:
            context.cancel_event.set()
        if self._active_research_id == research_id and self._active_execution:
            self._active_execution.cancel()
            await asyncio.gather(self._active_execution, return_exceptions=True)
        for task in await self.owned_tasks(research_id):
            if task.status not in TERMINAL_STATUSES:
                try:
                    await self.task_service.stop_task(task.id)
                except Exception:
                    # The task scheduler remains the authority; retain CANCELLING if it cannot stop yet.
                    pass
        cancelled = await self._finalize_cancellation(research_id)
        if cancelled.state is ResearchState.CANCELLING and run.mode == "legacy":
            self._schedule(research_id)
        return cancelled

    def _schedule(self, research_id: str) -> None:
        if research_id not in self._scheduled and not self._shutting_down:
            self._scheduled.add(research_id)
            self._queue.put_nowait(research_id)

    async def _run_worker(self) -> None:
        try:
            while not self._shutting_down:
                research_id = await self._queue.get()
                self._scheduled.discard(research_id)
                if self._health == "degraded":
                    return
                try:
                    queued_run = self.repository.get(research_id)
                    if queued_run.mode != "legacy":
                        continue
                    state = queued_run.state
                    if state is ResearchState.CANCELLING:
                        cancelling = await self.cancel(research_id)
                        if cancelling.state is ResearchState.CANCELLING and not self._shutting_down:
                            await asyncio.sleep(0.1)
                            self._schedule(research_id)
                        continue
                    if state is not ResearchState.QUEUED:
                        continue
                    self._active_research_id = research_id
                    self._active_execution = asyncio.create_task(self._execute(research_id))
                    await self._active_execution
                except asyncio.CancelledError:
                    if self._shutting_down:
                        raise
                except Exception:
                    self._degrade("RESEARCH_WORKER_FAILED", "Research worker failed unexpectedly.")
                    return
                finally:
                    self._active_execution = None
                    self._active_research_id = None
        except asyncio.CancelledError:
            pass

    async def _execute(self, research_id: str) -> None:
        run = self.repository.get(research_id)
        if run.mode != "legacy":
            return
        attempt = self.repository.current_attempt(research_id, run.current_attempt)
        if attempt is None or attempt.status != "queued":
            attempt = self.repository.create_attempt(run)
            run = self.repository.get(research_id)
        now = datetime.now(timezone.utc)
        deadline_at = run.deadline_at or now + timedelta(seconds=run.budget.deadline_seconds)
        if now >= deadline_at:
            self._finish_budget(run, attempt)
            return
        running = run.model_copy(update={
            "state": ResearchState.RUNNING, "phase": ResearchPhase.PLANNING, "updated_at": now,
            "started_at": run.started_at or now, "deadline_at": deadline_at, "resumable": False,
            "stop_reason": None, "error_code": None,
        })
        self.repository.save(running)
        attempt = attempt.model_copy(update={"status": "running", "started_at": now})
        self.repository.save_attempt(attempt)
        context = ResearchExecutionContext(research_id, self.repository, running.budget)
        self._contexts[research_id] = context
        try:
            self._assert_connection_available(running)
            resolved = self.model_settings.resolve_model(running.connection_id or "", "TOOL_AGENT")
            configured = self.repository.get(research_id).model_copy(update={
                "provider": resolved.provider.value, "actual_model": resolved.model,
                "catalog_version": resolved.catalog_version, "route_role": resolved.role,
                "updated_at": datetime.now(timezone.utc),
            })
            self.repository.save(configured)
            attempt = attempt.model_copy(update={
                "provider": resolved.provider.value, "actual_model": resolved.model,
                "catalog_version": resolved.catalog_version, "route_role": resolved.role,
            })
            self.repository.save_attempt(attempt)
            remaining = max(0.001, (deadline_at - datetime.now(timezone.utc)).total_seconds())
            available_model_calls = configured.budget.max_model_calls - configured.usage.model_calls
            if available_model_calls <= 0:
                self._finish_budget(configured, attempt)
                return
            runtime = AgentRuntime(
                self.model_settings.make_model_adapter(
                    self.model_settings.resolve_model_config(configured.connection_id or "")
                ),
                ToolRegistry(self.task_service, self.task_service.result_service, research_context=context),
            )
            resume_instruction = await self._resume_instruction(configured)
            async with self.agent_gate:
                response = await runtime.run(
                    AgentRequest(
                        prompt=configured.question,
                        max_steps=min(available_model_calls, AgentRuntime.MAX_TOOL_CALLS_PER_STEP * 2),
                        timeout_seconds=min(remaining, 600),
                        system_instruction=resume_instruction,
                    ),
                    observer=context,
                    cancel_event=context.cancel_event,
                )
        except asyncio.CancelledError:
            if self._shutting_down:
                self._pause_interrupted(research_id, attempt)
            else:
                await self._finalize_cancellation(research_id)
            raise
        except ResearchBudgetExceeded:
            self._finish_budget(self.repository.get(research_id), attempt)
        except ModelSettingsError:
            self._pause_connection_unavailable(research_id, attempt)
        except Exception:
            self._finish_failure(research_id, attempt)
        else:
            self._finish_response(self.repository.get(research_id), attempt, response)
        finally:
            self._contexts.pop(research_id, None)

    def _assert_connection_available(self, run: ResearchRun) -> None:
        if not run.connection_id:
            raise ModelSettingsError("AI_CONNECTION_REQUIRED")
        self.model_settings.resolve_model(run.connection_id, "TOOL_AGENT")

    def _finish_response(self, run: ResearchRun, attempt: ResearchAttempt, response: AgentResponse) -> None:
        now = datetime.now(timezone.utc)
        attempt = self.repository.current_attempt(run.id, attempt.ordinal) or attempt
        if response.error_code in {"RESEARCH_BUDGET_REACHED", "AGENT_TIMEOUT"} or (
            response.error_code == "AGENT_STEP_LIMIT"
            and run.usage.model_calls >= run.budget.max_model_calls
        ):
            self._finish_budget(run, attempt)
            return
        if response.status == "completed":
            finished = run.model_copy(update={
                "state": ResearchState.COMPLETED, "phase": ResearchPhase.REPORTING,
                "updated_at": now, "finished_at": now, "resumable": False, "error_code": None,
                "stop_reason": "COMPLETED", "result_text": redact_text(response.text),
            })
            status, error = "completed", None
        elif response.status == "incomplete":
            finished = run.model_copy(update={
                "state": ResearchState.PARTIAL, "updated_at": now, "finished_at": now,
                "resumable": can_resume(run, now), "error_code": response.error_code or "AGENT_MODEL_TRUNCATED",
                "stop_reason": "PARTIAL_MODEL_OUTPUT", "result_text": redact_text(response.text),
            })
            status, error = "partial", finished.error_code
        elif response.model_error_code in {"MODEL_OUTPUT_REFUSED", "MODEL_OUTPUT_CANCELLED"}:
            finished = run.model_copy(update={
                "state": ResearchState.FAILED, "updated_at": now, "finished_at": now,
                "resumable": False, "error_code": response.model_error_code,
                "stop_reason": "MODEL_OUTPUT_REFUSED",
            })
            status, error = "failed", finished.error_code
        else:
            has_work = run.usage.collection_tasks > 0
            finished = run.model_copy(update={
                "state": ResearchState.PARTIAL if has_work else ResearchState.FAILED,
                "updated_at": now, "finished_at": now, "resumable": has_work and can_resume(run, now),
                "error_code": response.error_code or "AGENT_ERROR",
                "stop_reason": "AGENT_FAILED",
            })
            status, error = finished.state.value, finished.error_code
        self.repository.save(finished)
        self.repository.save_attempt(attempt.model_copy(update={
            "status": status, "finished_at": now, "completion_watermark": "agent_finished",
            "error_code": error,
        }))

    def _finish_budget(self, run: ResearchRun, attempt: ResearchAttempt | None = None) -> ResearchRun:
        now = datetime.now(timezone.utc)
        if attempt:
            attempt = self.repository.current_attempt(run.id, attempt.ordinal) or attempt
        resumable = can_resume(run, now)
        finished = run.model_copy(update={
            "state": ResearchState.PARTIAL, "phase": ResearchPhase.BUDGET_REACHED,
            "updated_at": now, "finished_at": now, "resumable": resumable,
            "stop_reason": "BUDGET_REACHED", "error_code": "RESEARCH_BUDGET_REACHED",
        })
        self.repository.save(finished)
        if attempt:
            self.repository.save_attempt(attempt.model_copy(update={
                "status": "partial", "finished_at": now, "error_code": "RESEARCH_BUDGET_REACHED",
                "completion_watermark": "budget_reached",
            }))
        return finished

    def _pause_interrupted(self, research_id: str, attempt: ResearchAttempt) -> None:
        now = datetime.now(timezone.utc)
        run = self.repository.get(research_id)
        attempt = self.repository.current_attempt(research_id, attempt.ordinal) or attempt
        self.repository.save(run.model_copy(update={
            "state": ResearchState.PAUSED, "updated_at": now, "resumable": can_resume(run, now),
            "stop_reason": "APP_INTERRUPTED", "error_code": "RESEARCH_INTERRUPTED",
        }))
        self.repository.save_attempt(attempt.model_copy(update={
            "status": "interrupted", "finished_at": now, "error_code": "RESEARCH_INTERRUPTED",
            "outcome_unknown": True,
        }))

    def _pause_connection_unavailable(self, research_id: str, attempt: ResearchAttempt) -> None:
        now = datetime.now(timezone.utc)
        run = self.repository.get(research_id)
        attempt = self.repository.current_attempt(research_id, attempt.ordinal) or attempt
        self.repository.save(run.model_copy(update={
            "state": ResearchState.PAUSED, "updated_at": now, "resumable": can_resume(run, now),
            "stop_reason": "CONNECTION_UNAVAILABLE", "error_code": "RESEARCH_CONNECTION_UNAVAILABLE",
        }))
        self.repository.save_attempt(attempt.model_copy(update={
            "status": "paused", "finished_at": now, "error_code": "RESEARCH_CONNECTION_UNAVAILABLE",
        }))

    def _finish_failure(self, research_id: str, attempt: ResearchAttempt) -> None:
        now = datetime.now(timezone.utc)
        run = self.repository.get(research_id)
        attempt = self.repository.current_attempt(research_id, attempt.ordinal) or attempt
        state = ResearchState.PARTIAL if run.usage.collection_tasks else ResearchState.FAILED
        self.repository.save(run.model_copy(update={
            "state": state, "updated_at": now, "finished_at": now,
            "resumable": state is ResearchState.PARTIAL and can_resume(run, now), "stop_reason": "AGENT_FAILED",
            "error_code": "RESEARCH_EXECUTION_FAILED",
        }))
        self.repository.save_attempt(attempt.model_copy(update={
            "status": state.value, "finished_at": now, "error_code": "RESEARCH_EXECUTION_FAILED",
        }))

    async def _finalize_cancellation(self, research_id: str) -> ResearchRun:
        run = self.repository.get(research_id)
        tasks = await self.owned_tasks(research_id)
        now = datetime.now(timezone.utc)
        if any(task.status not in TERMINAL_STATUSES for task in tasks):
            return run
        cancelled = run.model_copy(update={
            "state": ResearchState.CANCELLED, "updated_at": now, "finished_at": now,
            "resumable": False, "stop_reason": "CANCELLED_BY_USER", "error_code": None,
        })
        self.repository.save(cancelled)
        attempt = self.repository.current_attempt(research_id, run.current_attempt)
        if attempt and attempt.status in {"queued", "running"}:
            self.repository.save_attempt(attempt.model_copy(update={
                "status": "cancelled", "finished_at": now, "error_code": "RESEARCH_CANCELLED",
            }))
        return cancelled

    def _degrade(self, code: str, message: str) -> None:
        self._health = "degraded"
        self._last_error_code = code
        self._last_error_message = message
