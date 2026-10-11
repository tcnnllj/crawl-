"""Repeatable N09-RF v15 architecture proof.

Run from the repository root:
    uv run python scripts/n09_refactor_e2e.py

This is intentionally an end-to-end harness, not a unit-test suite. It drives
real migrations, SQLite repositories, ResultService capture/read/search/export,
and AnalysisService over a medium-hard same-task scenario containing two
same-type ResultFiles at ordinal zero. It writes a self-describing artifact
under ``data/n09-rf-e2e/`` for independent review.
"""
from __future__ import annotations

import asyncio
import argparse
import csv
import gc
import hashlib
import inspect
import json
import os
import platform
import sqlite3
import subprocess
import sys
import types
from collections.abc import Mapping, Sequence
from contextlib import ExitStack, closing
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

REPOSITORY = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPOSITORY))

from backend.analysis_service import AnalysisRequest, AnalysisService
from backend.contract import CrawlerRequest
from backend.evidence import EvidenceIntegrityStatus, EvidenceMetadataMissing
from backend.evidence_identity import source_identity_key
from backend.evidence_repository import SQLiteEvidenceRepository
from backend.locator_policy import LocatorPersistencePolicy
from backend.model_adapter import ModelProvider, ModelResponse
from backend.result_repository import SQLiteResultRepository
from backend.result_service import ResultService
from backend.safe_serializer import SafePolicy, _bounded_string, project
from backend import schema_manager as current_schema_manager
from backend.schema_manager import SCHEMA_VERSION
from backend.task import CrawlerTask, TaskStatus, utc_now
from backend.task_repository import SQLiteTaskRepository


# These literal values deliberately never enter the artifact. The harness
# records counts only, so its own proof cannot become a secret persistence
# path if a check fails.
SENTINELS = {
    "malformedUrl": "SECRET_MALFORMED_URL_01",
    "escapedQuote": "SECRET_ESCAPED_QUOTE_02",
    "foldedHeader": "SECRET_FOLDED_HEADER_03",
    "modelAPIKey": "SECRET_MODEL_API_KEY_04",
    "xAPIKey": "SECRET_X_API_KEY_05",
    "nestedEscapedDoubleQuote": "SECRET_NESTED_ESCAPED_DOUBLE_06",
    "nestedEscapedSingleQuote": "SECRET_NESTED_ESCAPED_SINGLE_07",
    "nestedEscapedWrapper": "SECRET_NESTED_ESCAPED_WRAPPER_08",
    "nestedFoldedHeader": "SECRET_NESTED_FOLDED_HEADER_09",
    "serializedJsonEscapes": "SECRET_SERIALIZED_JSON_ESCAPES_10",
    "serializedJsonInnerEscapes": "SECRET_SERIALIZED_JSON_INNER_ESCAPES_11",
    "serializedJsonInnerN1": "SECRET_SERIALIZED_JSON_INNER_N1_12",
    "serializedJsonInnerN4": "SECRET_SERIALIZED_JSON_INNER_N4_13",
}
MUTATED_RAW_B = "MUTATED_RAW_B"

# Failure modes recorded BEFORE the E2E implementation. The artifact copies
# this list verbatim so a reviewer can see which regressions the scenario is
# designed to falsify rather than inferring intent from assertions.
FAILURE_MODES = (
    "Two ResultFiles of one task and dataset type overwrite or read each other's ordinal zero.",
    "An ambiguous v11-v14 task/type namespace migration assigns old evidence to an arbitrary ResultFile.",
    "An orphaned historical namespace collides with a live ResultFile id from another task/type and becomes reachable.",
    "A v10, v11, v12, v13, or v14 database does not reach the ResultFile-scoped v15 schema.",
    "A migration failure advances user_version or changes historical rows before a successful retry.",
    "A second startup repeats migration work or changes already migrated schema and rows.",
    "A source changed with restored size and mtime is reported verified without content verification.",
    "Whitespace or Unicode-normalization changes to a source ID collapse into one identity.",
    "An escaped quote in a nested non-sensitive value prematurely ends a sensitive value and persists its secret.",
    "A folded sensitive header nested in a quoted diagnostic leaves its indented continuation unredacted.",
    "Literal serialized JSON with preserved backslash escapes bypasses pair recognition and persists a sensitive value.",
    "Any inner slash-parity in a serialized sensitive value prematurely terminates redaction and persists its secret.",
    "Malformed URLs, escaped quoted values, or folded Authorization headers persist secret sentinels.",
    "CamelCase credential keys such as modelAPIKey or xAPIKey evade exact semantic redaction and persist their values.",
    "SafeSerializer visits an unbounded sequence, encodes a whole oversized string, or reprs an opaque scalar before truncation.",
    "SafeSerializer normalizes many multi-megabyte mapping keys before its total-byte budget stops traversal.",
    "SafeSerializer counts source UTF-8 bytes instead of JSON wire bytes, allowing escaped controls, quotes, separators, or non-finite scalars to exceed max_total_bytes.",
    "A negative SafePolicy string budget silently becomes an unbounded or malformed serialization path.",
    "A SafePolicy accepts a total-byte budget too small to represent any JSON value.",
    "Two same-task/type ResultFiles with missing platform source IDs reuse the same Evidence or Analysis source reference.",
    "A failed evidence observation write leaves an old verified marker visible through the record-page API.",
    "A failed fresh capture clears a quarantined migration ambiguity marker or changes it from unverifiable.",
    "A same-ResultFile re-capture detects changed or unfingerprintable immutable content but leaves its dataset marker verified.",
    "An unknown frontend evidence status/mode is treated as verified, loses its conservative fallback, or metadata/store unavailability leaves export enabled.",
    "A result-tab switch briefly reuses a prior ResultFile's verified page marker and enables export before the target evidence metadata loads.",
    "A managed read, export, or analysis uses current raw source after mutation or source deletion.",
    "A JSON or CSV source shrinks after discovery and commits a verified prefix instead of a failed capture.",
    "A missing or corrupt owned EvidenceVersion leaves an optimistic summary or record-page status after evidence failure.",
    "A managed dataset missing its capture manifest, or both marker and manifest, exposes no metadata error and leaves export enabled.",
)


def make_task(
    repository: SQLiteTaskRepository,
    root: Path,
    task_id: str,
    *,
    platform: str = "xhs",
    engine_id: str | None = "e2e-engine",
    engine_version: str | None = "1.0",
    save_option: str = "jsonl",
) -> CrawlerTask:
    now = utc_now()
    task = CrawlerTask(
        task_id,
        platform,
        "search",
        task_id,
        CrawlerRequest(
            platform=platform, crawlerType="search", input="synthetic", saveOption=save_option
        ).model_dump(by_alias=True),
        TaskStatus.COMPLETED,
        now,
        now,
        root / "data" / "tasks" / task_id,
        finished_at=now,
        engine_id=engine_id,
        engine_version=engine_version,
    )
    (task.output_directory / "logs").mkdir(parents=True, exist_ok=True)
    repository.create(task)
    return task


def record(record_id: str, title: str, content: str, **extra: object) -> dict[str, object]:
    return {"note_id": record_id, "title": title, "desc": content, **extra}


def jsonl_bytes(records: list[dict[str, object]]) -> bytes:
    return "".join(
        json.dumps(item, ensure_ascii=False, separators=(",", ":")) + "\n" for item in records
    ).encode("utf-8")


def write_jsonl(path: Path, records: list[dict[str, object]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(jsonl_bytes(records))


def write_csv(path: Path, records: list[dict[str, object]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = list(records[0]) if records else ["note_id", "title", "desc"]
    with path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(records)


def file_for_path(result, path: Path):
    target = path.resolve()
    return next(file for file in result.files if file.path.resolve() == target)


def sqlite_text(path: Path) -> str:
    parts: list[bytes] = []
    for candidate in (path, path.with_name(path.name + "-wal"), path.with_name(path.name + "-shm")):
        if candidate.is_file():
            parts.append(candidate.read_bytes())
    return b"".join(parts).decode("utf-8", errors="replace")


class EvidenceEchoModel:
    """A local model boundary that cites only the ResultService-supplied ID."""

    def __init__(self):
        self.requests: list[str] = []

    async def complete(self, request):
        payload = request.messages[-1].content
        self.requests.append(payload)
        decoded = json.loads(payload)
        source_id = decoded["records"][0]["source"]["recordId"]
        return ModelResponse(
            provider=ModelProvider.OPENAI,
            model="n09-rf-e2e",
            finish_reason="stop",
            text=json.dumps({
                "summary": "Captured snapshot checked.",
                "findings": [{
                    "observation": "One captured record was supplied.",
                    "inference": None,
                    "sourceRecordIds": [source_id],
                }],
                "warnings": [],
            }),
        )


def analyze_dataset(service: ResultService, task_id: str, dataset_id: str):
    model = EvidenceEchoModel()
    result = asyncio.run(AnalysisService(model, service).analyze(AnalysisRequest(
        taskId=task_id,
        datasetId=dataset_id,
        analysisGoal="Confirm the snapshot citation remains dataset scoped.",
    )))
    return result, model


def unique_index_columns(connection: sqlite3.Connection, table: str) -> set[tuple[str, ...]]:
    values: set[tuple[str, ...]] = set()
    for index in connection.execute(f"PRAGMA index_list({table})").fetchall():
        if not index[2]:
            continue
        name = index[1]
        columns = tuple(row[2] for row in connection.execute(f"PRAGMA index_info({name})"))
        values.add(columns)
    return values


HISTORICAL_SCHEMA_SOURCES = {
    10: {
        "commit": "4cccd86f0ce089548a0bd00554f617158614c191",
        "paths": ("backend/task_repository.py",),
        "builder": "task_repository",
    },
    11: {
        "commit": "ff4cb29c55351ac8f8b512ba5d982fb9678c1830",
        "paths": ("backend/task_repository.py", "backend/evidence_repository.py"),
        "builder": "task_repository",
    },
    12: {
        "commit": "4a748370501bbeaff5bb16983a68379bf895eb39",
        "paths": ("backend/task_repository.py", "backend/evidence_repository.py"),
        "builder": "task_repository",
    },
    13: {
        "commit": "674fef87ac06c6a477df08a24ea3123e1494c634",
        "paths": ("backend/task_repository.py", "backend/evidence_repository.py"),
        "builder": "task_repository",
    },
    14: {
        "commit": "ecb8237a1d241246bf44aa43e86bf55201011b07",
        "paths": ("backend/schema_manager.py",),
        "builder": "schema_manager",
    },
}
_HISTORICAL_SOURCE_CACHE: dict[tuple[str, str], str] = {}
_MIGRATION_TABLES = (
    "crawler_tasks",
    "task_results",
    "result_files",
    "application_settings",
    "research_runs",
    "research_attempts",
    "task_engine_provenance",
    "evidence_versions",
    "evidence_datasets",
    "evidence_verifications",
    "evidence_captures",
)


def _historical_git_show(commit: str, path: str) -> str:
    """Load the exact archived migration source, never a current DDL copy."""
    key = (commit, path)
    if key not in _HISTORICAL_SOURCE_CACHE:
        completed = subprocess.run(
            ["git", "show", f"{commit}:{path}"],
            cwd=REPOSITORY,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        if completed.returncode or not completed.stdout:
            raise RuntimeError(
                f"cannot load historical migration source {commit}:{path}: "
                f"{completed.stderr.strip()[-300:]}"
            )
        _HISTORICAL_SOURCE_CACHE[key] = completed.stdout
    return _HISTORICAL_SOURCE_CACHE[key]


def _execute_historical_module(name: str, source: str) -> types.ModuleType:
    """Run a historical source in an isolated backend-package module."""
    module = types.ModuleType(name)
    module.__file__ = f"<git-show:{name}>"
    module.__package__ = "backend"
    sys.modules[name] = module
    try:
        exec(compile(source, module.__file__, "exec"), module.__dict__)
    except Exception:
        sys.modules.pop(name, None)
        raise
    return module


def _table_exists(connection: sqlite3.Connection, table: str) -> bool:
    return connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone() is not None


def _table_columns(connection: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in connection.execute(f'PRAGMA table_info("{table}")')}


def _insert_historical_row(
    connection: sqlite3.Connection, table: str, values: dict[str, object]
) -> None:
    """Insert fixture data only into columns owned by that historical schema."""
    columns = _table_columns(connection, table)
    payload = [(name, value) for name, value in values.items() if name in columns]
    if not payload:
        raise AssertionError(f"historical table has no expected columns: {table}")
    names = ", ".join(f'"{name}"' for name, _ in payload)
    placeholders = ", ".join("?" for _ in payload)
    connection.execute(
        f'INSERT INTO "{table}" ({names}) VALUES ({placeholders})',
        [value for _, value in payload],
    )


def _historical_source_provenance(version: int) -> dict[str, object]:
    specification = HISTORICAL_SCHEMA_SOURCES[version]
    commit = str(specification["commit"])
    source_files = []
    for path in specification["paths"]:
        source = _historical_git_show(commit, str(path))
        source_files.append({
            "path": path,
            "sha256": hashlib.sha256(source.encode("utf-8")).hexdigest(),
            "command": ["git", "show", f"{commit}:{path}"],
        })
    return {
        "version": version,
        "commit": commit,
        "method": "execute committed migration source loaded by git show; retarget only its archived Evidence module import; no current DDL or PRAGMA-only fixture",
        "builder": specification["builder"],
        "sourceFiles": source_files,
    }


def materialize_historical_schema(path: Path, version: int) -> dict[str, object]:
    """Build v10--v14 by executing its committed production migration code."""
    if version not in HISTORICAL_SCHEMA_SOURCES:
        raise ValueError("historical version must be between v10 and v14")
    specification = HISTORICAL_SCHEMA_SOURCES[version]
    provenance = _historical_source_provenance(version)
    commit = str(specification["commit"])
    modules: list[types.ModuleType] = []
    try:
        if specification["builder"] == "schema_manager":
            source = _historical_git_show(commit, "backend/schema_manager.py")
            module = _execute_historical_module(
                f"backend._n09_rf_v{version}_schema_{uuid4().hex}", source
            )
            modules.append(module)
            module.migrate(path)
        else:
            task_source = _historical_git_show(commit, "backend/task_repository.py")
            historical_import = "from .evidence_repository import "
            if version >= 11:
                evidence_source = _historical_git_show(commit, "backend/evidence_repository.py")
                evidence_name = f"backend._n09_rf_v{version}_evidence_{uuid4().hex}"
                evidence_module = _execute_historical_module(evidence_name, evidence_source)
                modules.append(evidence_module)
                if historical_import not in task_source:
                    raise AssertionError(f"v{version} task migration did not import its Evidence source")
                task_source = task_source.replace(
                    historical_import, f"from {evidence_name} import "
                )
            task_module = _execute_historical_module(
                f"backend._n09_rf_v{version}_tasks_{uuid4().hex}", task_source
            )
            modules.append(task_module)
            task_module.SQLiteTaskRepository(path)
    finally:
        for module in modules:
            sys.modules.pop(module.__name__, None)
    with closing(sqlite3.connect(path)) as connection:
        actual_version = connection.execute("PRAGMA user_version").fetchone()[0]
    if actual_version != version:
        raise AssertionError(f"historical v{version} builder produced v{actual_version}")
    return provenance


def _insert_historical_result_file(
    connection: sqlite3.Connection,
    *,
    task_id: str,
    result_id: str,
    dataset_id: str,
    dataset_type: str,
    version: int,
    label: str,
) -> None:
    _insert_historical_row(connection, "result_files", {
        "id": dataset_id,
        "result_id": result_id,
        "task_id": task_id,
        "dataset_type": dataset_type,
        "format": "jsonl",
        "path": f"historical/v{version}/{label}.jsonl",
        "size": 123,
        "modified_at": "2026-10-09T00:00:00+00:00",
        "start_record": 0,
        "record_count": 1,
        "parse_errors": 0,
        "evidence_mode": "managed" if version >= 14 else "legacy",
    })


def _insert_historical_task_scope(
    connection: sqlite3.Connection,
    *,
    version: int,
    label: str,
    dataset_type: str = "contents",
    supporting_data: bool = False,
) -> dict[str, str]:
    now = "2026-10-09T00:00:00+00:00"
    task_id = f"historical-v{version}-{label}-task"
    result_id = f"historical-v{version}-{label}-result"
    dataset_id = f"historical-v{version}-{label}-file"
    research_id = f"historical-v{version}-{label}-research"
    if supporting_data:
        _insert_historical_row(connection, "application_settings", {
            "id": 1,
            "language": "zh-CN",
            "theme": "system",
            "start_behavior": "restore",
            "browser_mode": "embedded",
            "data_directory": "historical-data",
            "proxy_mode": "none",
            "proxy_url": "",
            "default_max_items": 25,
            "comments_default": 1,
            "debug_log_level": "info",
            "updated_at": now,
        })
        _insert_historical_row(connection, "research_runs", {
            "id": research_id,
            "question": f"Historical migration v{version}",
            "depth": "standard",
            "state": "completed",
            "phase": "complete",
            "created_at": now,
            "updated_at": now,
            "budget_json": "{}",
            "usage_json": "{}",
            "idempotency_key": f"historical-v{version}-{label}-idempotency",
            "request_fingerprint": f"historical-v{version}-{label}-fingerprint",
        })
    _insert_historical_row(connection, "crawler_tasks", {
        "id": task_id,
        "platform": "xhs",
        "crawler_type": "search",
        "input": f"historical query v{version} {label}",
        "configuration_json": '{"platform":"xhs","saveOption":"jsonl"}',
        "status": "completed",
        "created_at": now,
        "finished_at": now,
        "updated_at": now,
        "output_directory": f"historical-data/tasks/{task_id}",
        "research_id": research_id if supporting_data else None,
        "operation_fingerprint": f"historical-v{version}-{label}-operation",
    })
    _insert_historical_row(connection, "task_results", {
        "id": result_id,
        "task_id": task_id,
        "platform": "xhs",
        "crawler_type": "search",
        "task_status": "completed",
        "status": "available",
        "discovered_at": now,
        "error_message": None,
    })
    _insert_historical_result_file(
        connection,
        task_id=task_id,
        result_id=result_id,
        dataset_id=dataset_id,
        dataset_type=dataset_type,
        version=version,
        label=label,
    )
    if supporting_data:
        _insert_historical_row(connection, "research_attempts", {
            "id": f"historical-v{version}-{label}-attempt",
            "research_id": research_id,
            "ordinal": 0,
            "status": "completed",
            "checkpoint_fingerprint": f"historical-v{version}-{label}-checkpoint",
        })
        _insert_historical_row(connection, "task_engine_provenance", {
            "task_id": task_id,
            "engine_id": "historical-engine",
            "engine_version": "10.4",
            "engine_selection_reason": "historical-e2e",
        })
    return {
        "taskId": task_id,
        "resultId": result_id,
        "datasetId": dataset_id,
        "researchId": research_id,
    }


def _insert_historical_evidence(
    connection: sqlite3.Connection,
    *,
    version: int,
    scope: dict[str, str],
    legacy_dataset_id: str,
    dataset_type: str = "contents",
) -> dict[str, str]:
    now = "2026-10-09T00:00:00+00:00"
    label = scope["datasetId"]
    evidence_version_id = f"historical-evidence-{label}"
    _insert_historical_row(connection, "evidence_versions", {
        "evidence_version_id": evidence_version_id,
        "evidence_id": f"historical-evidence-id-{label}",
        "schema_version": 1,
        "platform": "xhs",
        "dataset_type": dataset_type,
        "platform_record_id": f"historical-record-{label}",
        "logical_identity": f"xhs:{dataset_type}:{label}",
        "task_id": scope["taskId"],
        "dataset_id": legacy_dataset_id,
        "record_ordinal": 0,
        "engine_id": "historical-engine",
        "engine_version": "10.4",
        "operation": "search",
        "captured_at": now,
        "content_hash": f"historical-hash-{label}",
        "integrity_status": EvidenceIntegrityStatus.VERIFIED.value,
        "snapshot_json": json.dumps({"historical": label}, sort_keys=True),
        "created_at": now,
        "physical_line": 1,
        "source_byte_start": 0,
        "source_byte_end": 64,
    })
    _insert_historical_row(connection, "evidence_datasets", {
        "task_id": scope["taskId"],
        "dataset_type": dataset_type,
        "dataset_id": legacy_dataset_id,
        "status": EvidenceIntegrityStatus.VERIFIED.value,
        "captured_at": now,
        "updated_at": now,
        "source_size": 64,
        "source_mtime_ns": 1_700_000_000_000_000_000,
    })
    if version >= 12:
        _insert_historical_row(connection, "evidence_verifications", {
            "evidence_version_id": evidence_version_id,
            "integrity_status": EvidenceIntegrityStatus.VERIFIED.value,
            "last_verified_at": now,
            "current_source_locator": f"historical/{label}.jsonl",
            "current_dataset_locator": legacy_dataset_id,
            "verification_error": None,
        })
    if version >= 14:
        _insert_historical_row(connection, "evidence_captures", {
            "capture_id": f"historical-capture-{label}",
            "task_id": scope["taskId"],
            "dataset_id": legacy_dataset_id,
            "dataset_type": dataset_type,
            "capture_status": "created",
            "record_count": 1,
            "captured_at": now,
            "source_locator": f"historical/{label}.jsonl",
            "source_format": "jsonl",
            "source_size": 64,
            "source_mtime_ns": 1_700_000_000_000_000_000,
            "schema_version": 1,
        })
    return {
        "legacyDatasetId": legacy_dataset_id,
        "evidenceVersionId": evidence_version_id,
        "captureId": f"historical-capture-{label}",
    }


def seed_authentic_historical_database(path: Path, version: int) -> dict[str, object]:
    """Add nontrivial real-world rows after the historical code built its schema."""
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("PRAGMA foreign_keys = ON")
        exact = _insert_historical_task_scope(
            connection, version=version, label="exact", supporting_data=True
        )
        unique = _insert_historical_task_scope(connection, version=version, label="unique")
        fixture: dict[str, object] = {"exact": exact, "unique": unique}
        if version >= 11:
            exact_alternative = f"historical-v{version}-exact-second-file"
            _insert_historical_result_file(
                connection, task_id=exact["taskId"], result_id=exact["resultId"],
                dataset_id=exact_alternative, dataset_type="contents", version=version,
                label="exact-second",
            )
            fixture["exactAlternativeDatasetId"] = exact_alternative
            fixture["exactEvidence"] = _insert_historical_evidence(
                connection,
                version=version,
                scope=exact,
                legacy_dataset_id=exact["datasetId"],
            )
            fixture["uniqueEvidence"] = _insert_historical_evidence(
                connection,
                version=version,
                scope=unique,
                legacy_dataset_id=f"legacy-{unique['datasetId']}",
            )
            ambiguous = _insert_historical_task_scope(
                connection, version=version, label="ambiguous"
            )
            ambiguous_b = f"historical-v{version}-ambiguous-second-file"
            _insert_historical_result_file(
                connection, task_id=ambiguous["taskId"], result_id=ambiguous["resultId"],
                dataset_id=ambiguous_b, dataset_type="contents", version=version,
                label="ambiguous-second",
            )
            fixture["ambiguous"] = {**ambiguous, "secondDatasetId": ambiguous_b}
            fixture["ambiguousEvidence"] = _insert_historical_evidence(
                connection, version=version, scope=ambiguous,
                legacy_dataset_id=f"legacy-v{version}-ambiguous",
            )
            live = _insert_historical_task_scope(
                connection, version=version, label="orphan-live"
            )
            if version >= 14:
                connection.execute(
                    "UPDATE result_files SET evidence_mode='legacy' WHERE id=?", (live["datasetId"],)
                )
            orphan = {**live, "taskId": f"historical-v{version}-orphan-task"}
            _insert_historical_row(connection, "crawler_tasks", {
                "id": orphan["taskId"], "platform": "xhs", "crawler_type": "search",
                "input": "orphan", "configuration_json": "{}", "status": "completed",
                "created_at": "2026-10-09T00:00:00+00:00",
                "updated_at": "2026-10-09T00:00:00+00:00",
                "output_directory": "historical-data/tasks/orphan",
            })
            fixture["orphanLive"] = live
            fixture["orphanEvidence"] = _insert_historical_evidence(
                connection, version=version, scope=orphan, legacy_dataset_id=live["datasetId"],
                dataset_type="comments",
            )
    return fixture


def _migration_row_counts(connection: sqlite3.Connection) -> dict[str, int]:
    return {
        table: int(connection.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])
        for table in _MIGRATION_TABLES
        if _table_exists(connection, table)
    }


def _migration_fingerprint(connection: sqlite3.Connection) -> str:
    """Stable schema-and-row digest used only to prove retry idempotence."""
    payload: dict[str, object] = {}
    for table in _MIGRATION_TABLES:
        if not _table_exists(connection, table):
            continue
        columns = [row[1] for row in connection.execute(f'PRAGMA table_info("{table}")')]
        rows = connection.execute(f'SELECT * FROM "{table}" ORDER BY rowid').fetchall()
        payload[table] = {"columns": columns, "rows": [list(row) for row in rows]}
    payload["schema"] = connection.execute(
        "SELECT name, sql FROM sqlite_master WHERE type IN ('table', 'index') ORDER BY name"
    ).fetchall()
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _immutable_history_fingerprint(connection: sqlite3.Connection) -> str:
    fields = (
        "evidence_version_id", "evidence_id", "schema_version", "platform", "dataset_type",
        "platform_record_id", "logical_identity", "task_id", "record_ordinal", "engine_id",
        "engine_version", "operation", "captured_at", "content_hash", "integrity_status",
        "snapshot_json", "created_at", "physical_line", "source_byte_start", "source_byte_end",
    )
    rows = []
    if _table_exists(connection, "evidence_versions"):
        columns = _table_columns(connection, "evidence_versions")
        projection = ", ".join(f'"{field}"' if field in columns else "NULL" for field in fields)
        rows = connection.execute(
            f"SELECT {projection} FROM evidence_versions ORDER BY evidence_version_id"
        ).fetchall()
    return hashlib.sha256(json.dumps(rows, ensure_ascii=False).encode("utf-8")).hexdigest()


def _historical_outcome(
    path: Path, version: int, fixture: dict[str, object]
) -> dict[str, object]:
    exact = fixture["exact"]
    unique = fixture["unique"]
    assert isinstance(exact, dict) and isinstance(unique, dict)
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        final_version = connection.execute("PRAGMA user_version").fetchone()[0]
        row_counts = _migration_row_counts(connection)
        foreign_key_issues = connection.execute("PRAGMA foreign_key_check").fetchall()
        base_task = connection.execute(
            "SELECT input, research_id FROM crawler_tasks WHERE id=?", (exact["taskId"],)
        ).fetchone()
        base_result = connection.execute(
            "SELECT task_id, dataset_type, format, path FROM result_files WHERE id=?",
            (exact["datasetId"],),
        ).fetchone()
        settings = connection.execute(
            "SELECT language FROM application_settings WHERE id=1"
        ).fetchone()
        research = connection.execute(
            "SELECT id FROM research_runs WHERE id=?", (exact["researchId"],)
        ).fetchone()
        attempt = connection.execute(
            "SELECT COUNT(*) FROM research_attempts WHERE research_id=?", (exact["researchId"],)
        ).fetchone()[0]
        engine = connection.execute(
            "SELECT engine_id FROM task_engine_provenance WHERE task_id=?", (exact["taskId"],)
        ).fetchone()
        base_preserved = (
            base_task == (f"historical query v{version} exact", exact["researchId"])
            and base_result == (
                exact["taskId"], "contents", "jsonl",
                LocatorPersistencePolicy.persist(f"historical/v{version}/exact.jsonl"),
            )
            and settings == ("zh-CN",)
            and research == (exact["researchId"],)
            and attempt == 1
            and engine == ("historical-engine",)
        )
        ambiguous_safe = orphan_safe = True
        if version == 10:
            modes = connection.execute(
                "SELECT evidence_mode FROM result_files WHERE id IN (?, ?) ORDER BY id",
                (exact["datasetId"], unique["datasetId"]),
            ).fetchall()
            evidence_preserved = modes == [("legacy",), ("legacy",)]
            exact_mapping = unique_mapping = False
        else:
            exact_evidence = fixture["exactEvidence"]
            unique_evidence = fixture["uniqueEvidence"]
            assert isinstance(exact_evidence, dict) and isinstance(unique_evidence, dict)
            exact_version = connection.execute(
                """SELECT dataset_id, legacy_dataset_id, snapshot_json FROM evidence_versions
                   WHERE evidence_version_id=?""",
                (exact_evidence["evidenceVersionId"],),
            ).fetchone()
            unique_version = connection.execute(
                """SELECT dataset_id, legacy_dataset_id, snapshot_json FROM evidence_versions
                   WHERE evidence_version_id=?""",
                (unique_evidence["evidenceVersionId"],),
            ).fetchone()
            exact_marker = connection.execute(
                "SELECT dataset_id, legacy_dataset_id, status FROM evidence_datasets WHERE dataset_id=?",
                (exact["datasetId"],),
            ).fetchone()
            unique_marker = connection.execute(
                "SELECT dataset_id, legacy_dataset_id, status FROM evidence_datasets WHERE dataset_id=?",
                (unique["datasetId"],),
            ).fetchone()
            modes = connection.execute(
                "SELECT evidence_mode FROM result_files WHERE id IN (?, ?) ORDER BY id",
                (exact["datasetId"], unique["datasetId"]),
            ).fetchall()
            exact_mapping = (
                exact_version is not None
                and exact_version[0] == exact["datasetId"]
                and exact_version[1] == exact_evidence["legacyDatasetId"]
                and exact_marker is not None
                and exact_marker[0] == exact["datasetId"]
                and connection.execute(
                    "SELECT COUNT(*) FROM evidence_versions WHERE dataset_id=?",
                    (fixture["exactAlternativeDatasetId"],),
                ).fetchone()[0] == 0
            )
            unique_mapping = (
                unique_version is not None
                and unique_version[0] == unique["datasetId"]
                and unique_version[1] == unique_evidence["legacyDatasetId"]
                and unique_marker is not None
                and unique_marker[0] == unique["datasetId"]
            )
            verification_rows = connection.execute(
                "SELECT evidence_version_id, integrity_status, current_source_locator FROM evidence_verifications WHERE evidence_version_id IN (?, ?)",
                (exact_evidence["evidenceVersionId"], unique_evidence["evidenceVersionId"]),
            ).fetchall()
            capture_rows = connection.execute(
                "SELECT capture_id, dataset_id, record_count, schema_version, source_locator FROM evidence_captures WHERE dataset_id IN (?, ?)",
                (exact["datasetId"], unique["datasetId"]),
            ).fetchall()
            verification_preserved = set(verification_rows) == {
                (
                    scope["evidenceVersionId"], "verified",
                    LocatorPersistencePolicy.persist(f"historical/{owner['datasetId']}.jsonl") if version >= 12 else None,
                )
                for owner, scope in ((exact, exact_evidence), (unique, unique_evidence))
            }
            capture_preserved = version < 14 or (
                set(capture_rows) == {
                    (
                        scope["captureId"], owner["datasetId"], 1, 1,
                        LocatorPersistencePolicy.persist(f"historical/{owner['datasetId']}.jsonl"),
                    )
                    for owner, scope in ((exact, exact_evidence), (unique, unique_evidence))
                }
            )
            evidence_preserved = (
                exact_mapping
                and unique_mapping
                and exact_version[2] == json.dumps({"historical": exact["datasetId"]}, sort_keys=True)
                and unique_version[2] == json.dumps({"historical": unique["datasetId"]}, sort_keys=True)
                and modes == [("managed",), ("managed",)]
                and verification_preserved
                and capture_preserved
            )
            ambiguous = fixture["ambiguous"]
            ambiguous_evidence = fixture["ambiguousEvidence"]
            orphan_live = fixture["orphanLive"]
            orphan_evidence = fixture["orphanEvidence"]
            assert all(isinstance(value, dict) for value in (
                ambiguous, ambiguous_evidence, orphan_live, orphan_evidence
            ))
            candidate_ids = (ambiguous["datasetId"], ambiguous["secondDatasetId"])
            markers = connection.execute(
                "SELECT dataset_id, status, error_code FROM evidence_datasets WHERE dataset_id IN (?, ?) ORDER BY dataset_id",
                candidate_ids,
            ).fetchall()
            candidate_versions = connection.execute(
                "SELECT COUNT(*) FROM evidence_versions WHERE dataset_id IN (?, ?)", candidate_ids
            ).fetchone()[0]
            quarantined = connection.execute(
                "SELECT dataset_id, legacy_dataset_id, snapshot_json FROM evidence_versions WHERE evidence_version_id=?",
                (ambiguous_evidence["evidenceVersionId"],),
            ).fetchone()
            ambiguous_safe = (
                len(markers) == 2 and candidate_versions == 0
                and all(row[1:] == ("unverifiable", "EVIDENCE_MIGRATION_AMBIGUOUS") for row in markers)
                and quarantined is not None and quarantined[0] not in candidate_ids
                and quarantined[1] == ambiguous_evidence["legacyDatasetId"]
                and quarantined[2] == json.dumps({"historical": ambiguous["datasetId"]}, sort_keys=True)
            )
            live_rows = sum(connection.execute(
                f'SELECT COUNT(*) FROM "{table}" WHERE dataset_id=?', (orphan_live["datasetId"],)
            ).fetchone()[0] for table in ("evidence_versions", "evidence_datasets", "evidence_captures"))
            orphan_row = connection.execute(
                "SELECT dataset_id, legacy_dataset_id, dataset_type FROM evidence_versions WHERE evidence_version_id=?",
                (orphan_evidence["evidenceVersionId"],),
            ).fetchone()
            live_mode = connection.execute(
                "SELECT evidence_mode FROM result_files WHERE id=?", (orphan_live["datasetId"],)
            ).fetchone()
            orphan_safe = (
                live_rows == 0 and live_mode == ("legacy",) and orphan_row is not None
                and orphan_row[0] != orphan_live["datasetId"]
                and orphan_row[1:] == (orphan_live["datasetId"], "comments")
            )
    return {
        "finalVersion": final_version,
        "rowCounts": row_counts,
        "foreignKeyIssues": len(foreign_key_issues),
        "baseRowsPreserved": base_preserved,
        "exactMappingPreserved": exact_mapping,
        "uniqueMappingPreserved": unique_mapping,
        "evidenceRowsPreserved": evidence_preserved,
        "ambiguousMappingFailsClosed": ambiguous_safe,
        "orphanMappingFailsClosed": orphan_safe,
        "passed": (
            final_version == SCHEMA_VERSION
            and not foreign_key_issues
            and base_preserved
            and evidence_preserved
            and ambiguous_safe
            and orphan_safe
        ),
    }


def authentic_migration_proof(root: Path) -> dict[str, object]:
    """Exercise each archived schema, transactional failure, retry and restart."""
    cases: list[dict[str, object]] = []
    for version in range(10, 15):
        path = root / f"authentic-v{version}.db"
        provenance = materialize_historical_schema(path, version)
        fixture = seed_authentic_historical_database(path, version)
        gc.collect()  # Archived repositories relied on finalization to close SQLite connections.
        with closing(sqlite3.connect(path)) as connection:
            initial_counts = _migration_row_counts(connection)
            initial_fingerprint = _migration_fingerprint(connection)
            immutable_history = _immutable_history_fingerprint(connection)
        rebuild = current_schema_manager._rebuild_evidence_namespace_v15

        def fail_after_rebuild(connection: sqlite3.Connection) -> None:
            rebuild(connection)
            raise RuntimeError("N09_RF_E2E_INJECTED_MIGRATION_FAILURE")

        current_schema_manager._rebuild_evidence_namespace_v15 = fail_after_rebuild
        injected_failure_observed = False
        try:
            current_schema_manager.migrate(path)
        except RuntimeError as exc:
            if str(exc) != "N09_RF_E2E_INJECTED_MIGRATION_FAILURE":
                raise
            injected_failure_observed = True
        finally:
            current_schema_manager._rebuild_evidence_namespace_v15 = rebuild
        with closing(sqlite3.connect(path)) as connection:
            rollback_version = connection.execute("PRAGMA user_version").fetchone()[0]
            rollback_unchanged = _migration_fingerprint(connection) == initial_fingerprint
        rollback_safe = injected_failure_observed and rollback_version == version and rollback_unchanged
        current_schema_manager.migrate(path)
        outcome = _historical_outcome(path, version, fixture)
        with closing(sqlite3.connect(path)) as connection:
            migrated_fingerprint = _migration_fingerprint(connection)
            history_preserved = _immutable_history_fingerprint(connection) == immutable_history
        current_schema_manager.migrate(path)
        with closing(sqlite3.connect(path)) as connection:
            retry_idempotent = (
                connection.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
                and _migration_fingerprint(connection) == migrated_fingerprint
            )
        cases.append({
            **provenance,
            "historicalCommit": provenance["commit"],
            "historicalSchemaVersion": version,
            "fixtureMethod": provenance["method"],
            "startingVersion": version,
            "startingRowCounts": initial_counts,
            "rowCountsBefore": initial_counts,
            "rowCountsAfter": outcome["rowCounts"],
            "mappingCases": ["exact", "unique", "ambiguous", "orphan"] if version >= 11 else ["legacy-no-evidence"],
            "rollback": {
                "injectedAfter": "complete v15 Evidence table rebuild, before version advance",
                "failureObserved": injected_failure_observed,
                "versionAfterFailure": rollback_version,
                "schemaAndRowsUnchanged": rollback_unchanged,
                "passed": rollback_safe,
            },
            "outcome": outcome,
            "immutableHistoryPreserved": history_preserved,
            "preservationChecks": {
                "baseRowsPreserved": outcome["baseRowsPreserved"],
                "evidenceRowsPreserved": outcome["evidenceRowsPreserved"],
                "immutableHistoryPreserved": history_preserved,
                "exactMappingPreserved": outcome["exactMappingPreserved"],
                "uniqueMappingPreserved": outcome["uniqueMappingPreserved"],
                "foreignKeyIssues": outcome["foreignKeyIssues"],
            },
            "ambiguityChecks": {
                "applicable": version >= 11,
                "ambiguousMappingFailsClosed": outcome["ambiguousMappingFailsClosed"],
                "orphanMappingFailsClosed": outcome["orphanMappingFailsClosed"],
            },
            "idempotence": {"secondStartupSchemaAndRowsUnchanged": retry_idempotent},
            "secondStartupIdempotent": retry_idempotent,
            "passed": rollback_safe and outcome["passed"] and history_preserved and retry_idempotent,
        })
    return {
        "command": "uv run python scripts/n09_refactor_e2e.py --migration-only",
        "platform": platform.platform(),
        "pythonVersion": sys.version.split()[0],
        "sqliteVersion": sqlite3.sqlite_version,
        "targetSchemaVersion": SCHEMA_VERSION,
        "cases": cases,
        "passed": all(case["passed"] for case in cases),
    }


def create_ambiguous_v14_database(path: Path) -> tuple[str, str]:
    """Use the committed v14 schema for a namespace collision, never hand DDL."""
    materialize_historical_schema(path, 14)
    now = "2026-10-09T00:00:00+00:00"
    task_id = "migration-task"
    result_id = "migration-result"
    file_a = "migration-file-a"
    file_b = "migration-file-b"
    with closing(sqlite3.connect(path)) as connection, connection:
        _insert_historical_row(connection, "crawler_tasks", {
            "id": task_id, "platform": "xhs", "crawler_type": "search", "input": "migration",
            "configuration_json": "{}", "status": "completed", "created_at": now,
            "updated_at": now, "output_directory": "historical-data/tasks/migration-task",
        })
        _insert_historical_row(connection, "task_results", {
            "id": result_id, "task_id": task_id, "platform": "xhs", "crawler_type": "search",
            "task_status": "completed", "status": "available", "discovered_at": now,
        })
        _insert_historical_result_file(
            connection, task_id=task_id, result_id=result_id, dataset_id=file_a,
            dataset_type="contents", version=14, label="ambiguous-a",
        )
        _insert_historical_result_file(
            connection, task_id=task_id, result_id=result_id, dataset_id=file_b,
            dataset_type="contents", version=14, label="ambiguous-b",
        )
        scope = {"taskId": task_id, "resultId": result_id, "datasetId": file_a, "researchId": ""}
        _insert_historical_evidence(
            connection, version=14, scope=scope, legacy_dataset_id="legacy-shared-dataset"
        )
    return file_a, file_b


def create_cross_scope_v14_database(path: Path) -> str:
    """Create an authentic orphan whose old id collides with a live foreign scope."""
    materialize_historical_schema(path, 14)
    now = "2026-10-09T00:00:00+00:00"
    live_task = "live-historical-task"
    live_result = "live-historical-result"
    live_file = "migration-file-a"
    orphan_task = "orphaned-historical-task"
    with closing(sqlite3.connect(path)) as connection, connection:
        _insert_historical_row(connection, "crawler_tasks", {
            "id": live_task, "platform": "xhs", "crawler_type": "search", "input": "live",
            "configuration_json": "{}", "status": "completed", "created_at": now,
            "updated_at": now, "output_directory": "historical-data/tasks/live-historical-task",
        })
        _insert_historical_row(connection, "task_results", {
            "id": live_result, "task_id": live_task, "platform": "xhs", "crawler_type": "search",
            "task_status": "completed", "status": "available", "discovered_at": now,
        })
        _insert_historical_result_file(
            connection, task_id=live_task, result_id=live_result, dataset_id=live_file,
            dataset_type="contents", version=14, label="cross-scope-live",
        )
        connection.execute("UPDATE result_files SET evidence_mode='legacy' WHERE id=?", (live_file,))
        _insert_historical_row(connection, "crawler_tasks", {
            "id": orphan_task, "platform": "xhs", "crawler_type": "search", "input": "orphan",
            "configuration_json": "{}", "status": "completed", "created_at": now,
            "updated_at": now, "output_directory": "historical-data/tasks/orphaned-historical-task",
        })
        orphan_scope = {
            "taskId": orphan_task,
            "resultId": "unused-orphan-result",
            "datasetId": live_file,
            "researchId": "",
        }
        _insert_historical_evidence(
            connection,
            version=14,
            scope=orphan_scope,
            legacy_dataset_id=live_file,
            dataset_type="comments",
        )
    return live_file


def frontend_contract_is_complete() -> tuple[bool, dict[str, object]]:
    """Run the desktop's real result route against representative API payloads.

    This remains part of the repeatable N09-RF E2E harness rather than a
    checked-in frontend unit test.  A temporary Vitest entry is created only
    for this run, rendered through the real App/React/Ant Design route, then
    removed before the artifact is written.  It proves presentation, refresh,
    and export enablement for safe, corrupt, unavailable, future-status,
    future-mode, and delayed cross-dataset responses.
    """
    desktop = REPOSITORY / "desktop"
    source_root = desktop / "src"
    task_source = (source_root / "task.ts").read_text(encoding="utf-8")
    page_source = (source_root / "pages.tsx").read_text(encoding="utf-8")
    backend_statuses = {status.value for status in EvidenceIntegrityStatus}
    fields = ("evidenceMode", "evidenceStatus", "evidenceErrorCode", "evidenceVersions")
    static_contract = (
        all(f'"{status}"' in task_source for status in backend_statuses)
        and all(field in task_source for field in fields)
        and "EvidenceModeValue" in task_source
        and "isEvidenceMode" in task_source
        and "isEvidenceStatus(status) ? details[status] : fallback" in page_source
        and "未知证据状态，需验证" in page_source
        and "未知证据模式，需验证" in page_source
        and "证据模式缺失，需验证" in page_source
        and "isEvidenceMode(mode) && isEvidenceStatus(status) && errorCode === null" in page_source
        and "pageEvidenceDatasetId === dataset?.id" in page_source
        and "刷新证据状态" in page_source
    )
    npm = "npm.cmd" if sys.platform.startswith("win") else "npm"
    runtime_name = f"n09_rf_runtime_e2e_{uuid4().hex}.test.tsx"
    runtime_path = source_root / runtime_name
    runtime_source = """
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import App from "./App";
import { MockTaskApiClient } from "./mockTaskApi";
import type { ResultExport, ResultRecordPage, TaskResult } from "./task";

class EvidenceScenarioClient extends MockTaskApiClient {
  recordCalls = 0;
  exportCalls = 0;

  constructor(
    private readonly status: string | null,
    private readonly errorCode: string | null,
    private readonly mode: string | null,
  ) {
    super();
  }

  private result(): TaskResult {
    return {
      id: "result_runtime_evidence",
      taskId: "task_mock_completed",
      platform: "xhs",
      platformName: "小红书",
      crawlerType: "search",
      taskStatus: "completed",
      status: "available",
      discoveredAt: "2026-10-09T00:00:00.000Z",
      errorMessage: null,
      recordCount: 1,
      datasets: [{
        id: "dataset_mock_contents",
        type: "contents",
        format: "jsonl",
        recordCount: 1,
        parseErrors: 0,
        evidenceMode: this.mode,
        evidenceStatus: this.status,
        evidenceVersions: 1,
        evidenceErrorCode: this.errorCode,
      }],
    };
  }

  async listResults(): Promise<TaskResult[]> {
    return [this.result()];
  }

  async getTaskResult(_taskId: string): Promise<TaskResult> {
    return this.result();
  }

  async getResultRecords(
    _taskId: string, datasetId: string, offset = 0, limit = 50, _query = "",
  ): Promise<ResultRecordPage> {
    this.recordCalls += 1;
    return {
      datasetId,
      offset,
      limit,
      total: 1,
      items: [{ normalized: { id: "runtime-evidence", title: "Runtime evidence" }, raw: {} }],
      evidenceStatus: this.status,
      evidenceErrorCode: this.errorCode,
    };
  }

  async exportResult(
    _taskId: string, _datasetId: string, format: "json" | "jsonl" | "csv",
  ): Promise<ResultExport> {
    this.exportCalls += 1;
    return { fileName: `runtime.${format}`, path: `mock/exports/runtime.${format}`, recordCount: 1 };
  }
}

class DelayedDatasetSwitchClient extends MockTaskApiClient {
  commentRecordCalls = 0;
  exportCalls = 0;
  private resolveComments: ((page: ResultRecordPage) => void) | null = null;
  private readonly commentsPending = new Promise<ResultRecordPage>((resolve) => {
    this.resolveComments = resolve;
  });

  private result(): TaskResult {
    return {
      id: "result_runtime_switch",
      taskId: "task_mock_completed",
      platform: "xhs",
      platformName: "小红书",
      crawlerType: "search",
      taskStatus: "completed",
      status: "available",
      discoveredAt: "2026-10-09T00:00:00.000Z",
      errorMessage: null,
      recordCount: 2,
      datasets: [
        {
          id: "dataset_switch_contents",
          type: "contents",
          format: "jsonl",
          recordCount: 1,
          parseErrors: 0,
          evidenceMode: "managed",
          evidenceStatus: "verified",
          evidenceVersions: 1,
          evidenceErrorCode: null,
        },
        {
          id: "dataset_switch_comments",
          type: "comments",
          format: "jsonl",
          recordCount: 1,
          parseErrors: 0,
          evidenceMode: "managed",
          evidenceStatus: "unverifiable",
          evidenceVersions: 1,
          evidenceErrorCode: "EVIDENCE_UNAVAILABLE",
        },
      ],
    };
  }

  async listResults(): Promise<TaskResult[]> {
    return [this.result()];
  }

  async getTaskResult(_taskId: string): Promise<TaskResult> {
    return this.result();
  }

  async getResultRecords(
    _taskId: string, datasetId: string, offset = 0, limit = 50, _query = "",
  ): Promise<ResultRecordPage> {
    if (datasetId === "dataset_switch_comments") {
      this.commentRecordCalls += 1;
      return this.commentsPending;
    }
    return {
      datasetId,
      offset,
      limit,
      total: 1,
      items: [{ normalized: { id: "runtime-content", title: "Runtime content" }, raw: {} }],
      evidenceStatus: "verified",
      evidenceErrorCode: null,
    };
  }

  releaseComments() {
    this.resolveComments?.({
      datasetId: "dataset_switch_comments",
      offset: 0,
      limit: 50,
      total: 1,
      items: [{ normalized: { id: "runtime-comment", author: "Reviewer", content: "Delayed response" }, raw: {} }],
      evidenceStatus: "unverifiable",
      evidenceErrorCode: "EVIDENCE_UNAVAILABLE",
    });
    this.resolveComments = null;
  }

  async exportResult(
    _taskId: string, _datasetId: string, format: "json" | "jsonl" | "csv",
  ): Promise<ResultExport> {
    this.exportCalls += 1;
    return { fileName: `switch.${format}`, path: `mock/exports/switch.${format}`, recordCount: 1 };
  }
}

function mountClient<T extends MockTaskApiClient>(client: T) {
  window.location.hash = "#/results?task=task_mock_completed";
  const view = render(<App client={client} />);
  return { client, unmount: view.unmount };
}

function mount(status: string | null, errorCode: string | null, mode: string | null) {
  return mountClient(new EvidenceScenarioClient(status, errorCode, mode));
}

afterEach(() => { window.location.hash = "#/"; });

describe("N09-RF frontend runtime contract", () => {
  it("keeps a verification-required snapshot exportable and refreshes it", async () => {
    const { client } = mount("verification_required", null, "managed");
    expect(await screen.findByText("需要验证")).toBeInTheDocument();
    expect(await screen.findByText("Runtime evidence")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /导出/ })).toBeEnabled();
    fireEvent.click(screen.getByRole("button", { name: "刷新证据状态" }));
    await waitFor(() => expect(client.recordCalls).toBeGreaterThanOrEqual(2));
    fireEvent.click(screen.getByRole("button", { name: /导出/ }));
    await waitFor(() => expect(client.exportCalls).toBe(1));
  }, 15_000);

  it("renders metadata-missing and unavailable payloads without enabling export", async () => {
    const metadata = mount("verification_required", "EVIDENCE_METADATA_MISSING", "managed");
    expect(await screen.findByText("证据元数据不完整")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /导出/ })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: /导出/ }));
    expect(metadata.client.exportCalls).toBe(0);
    metadata.unmount();

    window.location.hash = "#/results?task=task_mock_completed";
    const unavailable = mount("unverifiable", "EVIDENCE_UNAVAILABLE", "managed");
    expect(await screen.findByText("证据不可用")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /导出/ })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: /导出/ }));
    expect(unavailable.client.exportCalls).toBe(0);
  }, 15_000);

  it("fails safe for future status and mode values", async () => {
    const futureStatus = mount("future_status", null, "managed");
    expect(await screen.findByText("未知证据状态，需验证")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /导出/ })).toBeDisabled();
    expect(futureStatus.client.exportCalls).toBe(0);
    futureStatus.unmount();

    window.location.hash = "#/results?task=task_mock_completed";
    const futureMode = mount("verified", null, "future_mode");
    expect(await screen.findByText("未知证据模式，需验证")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /导出/ })).toBeDisabled();
    expect(futureMode.client.exportCalls).toBe(0);
  });

  it("fails safe when all evidence metadata is missing", async () => {
    const missing = mount(null, null, null);
    expect(await screen.findByText("证据模式缺失，需验证")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /导出/ })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: /导出/ }));
    expect(missing.client.exportCalls).toBe(0);
    missing.unmount();
  });

  it("does not inherit verified export permission during a delayed unsafe dataset switch", async () => {
    const switched = mountClient(new DelayedDatasetSwitchClient());
    expect(await screen.findByText("证据已验证")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /导出/ })).toBeEnabled();

    fireEvent.click(screen.getByRole("tab", { name: "评论 (1)" }));
    expect(screen.getByRole("button", { name: /导出/ })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: /导出/ }));
    expect(switched.client.exportCalls).toBe(0);
    await waitFor(() => expect(switched.client.commentRecordCalls).toBe(1));

    await act(async () => { switched.client.releaseComments(); });
    expect(await screen.findByText("证据不可用")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /导出/ })).toBeDisabled();
    expect(switched.client.exportCalls).toBe(0);
    switched.unmount();
  });
});
""".strip()
    runtime_command = [
        npm, "--prefix", str(desktop), "run", "test", "--", f"src/{runtime_name}",
    ]
    build_command = [npm, "--prefix", str(desktop), "run", "build"]
    try:
        runtime_path.write_text(runtime_source, encoding="utf-8")
        runtime = subprocess.run(
            runtime_command, cwd=REPOSITORY, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=180, check=False,
        )
        build = subprocess.run(
            build_command, cwd=REPOSITORY, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=180, check=False,
        )
        runtime_path.unlink(missing_ok=True)
        return static_contract and runtime.returncode == 0 and build.returncode == 0, {
            "runtimeCommand": runtime_command,
            "runtimeReturnCode": runtime.returncode,
            "buildCommand": build_command,
            "buildReturnCode": build.returncode,
            "staticContract": static_contract,
            "runtimeFileRemoved": not runtime_path.exists(),
            "runtimeOutputTail": (runtime.stdout + runtime.stderr)[-50_000:],
        }
    except (OSError, subprocess.TimeoutExpired):
        return False, {
            "runtimeCommand": runtime_command,
            "runtimeReturnCode": None,
            "buildCommand": build_command,
            "buildReturnCode": None,
            "staticContract": static_contract,
            "runtimeFileRemoved": False,
        }
    finally:
        runtime_path.unlink(missing_ok=True)


def main() -> int:
    try:
        commit = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=REPOSITORY, capture_output=True, text=True, check=False
        ).stdout.strip() or None
        branch = subprocess.run(
            ["git", "branch", "--show-current"], cwd=REPOSITORY,
            capture_output=True, text=True, check=False,
        ).stdout.strip() or None
    except OSError:
        commit = branch = None

    started_at = datetime.now(timezone.utc).isoformat()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid4().hex[:8]
    artifact_root = REPOSITORY / "data" / "n09-rf-e2e" / stamp
    artifact_root.mkdir(parents=True, exist_ok=False)
    evidence: dict[str, object] = {
        "artifactSchema": "n09-rf-e2e-v2",
        "startedAt": started_at,
        "finishedAt": None,
        "gitCommit": commit,
        "branch": branch,
        "command": "uv run python scripts/n09_refactor_e2e.py",
        "pythonVersion": sys.version.split()[0],
        "schemaVersion": SCHEMA_VERSION,
        "failureModes": list(FAILURE_MODES),
        "checks": {},
        "architectureInvariants": {},
        "sentinelScan": {},
        "cleanup": None,
        "automatedPass": False,
    }
    temporary_path: Path | None = None
    sentinel_scan: dict[str, object] = {
        "malformedUrl": None,
        "escapedQuote": None,
        "foldedHeader": None,
        "modelAPIKey": None,
        "xAPIKey": None,
        "nestedEscapedDoubleQuote": None,
        "nestedEscapedSingleQuote": None,
        "nestedEscapedWrapper": None,
        "nestedFoldedHeader": None,
        "serializedJsonEscapes": None,
        "serializedJsonInnerEscapes": None,
        "serializedJsonInnerN1": None,
        "serializedJsonInnerN4": None,
        "mutatedRawB": {"needle": MUTATED_RAW_B, "occurrences": None},
    }

    def check(name: str, value: object) -> None:
        evidence["checks"][name] = bool(value)  # type: ignore[index]
        if not value:
            raise AssertionError(name)

    try:
        with TemporaryDirectory(prefix="n09-rf-e2e-") as temporary, ExitStack() as cleanup:
            temporary_path = Path(temporary)
            cleanup.callback(gc.collect)
            root = temporary_path
            tasks = SQLiteTaskRepository(root / "app.db")
            evidence_repository = SQLiteEvidenceRepository(tasks.path)
            engine_root = root / "engine"
            engine_root.mkdir()
            service = ResultService(
                SQLiteResultRepository(tasks.path), tasks, engine_root, root / "data",
                evidence_repository=evidence_repository,
            )

            # Fresh schema: inspect live SQLite DDL and PRAGMA state, not source text.
            with closing(sqlite3.connect(tasks.path)) as connection:
                connection.row_factory = sqlite3.Row
                schema_sql = {
                    row["name"]: row["sql"]
                    for row in connection.execute(
                        "SELECT name, sql FROM sqlite_master WHERE type='table'"
                    )
                }
                version_unique = unique_index_columns(connection, "evidence_versions")
                capture_unique = unique_index_columns(connection, "evidence_captures")
                dataset_primary = tuple(
                    row["name"] for row in connection.execute("PRAGMA table_info(evidence_datasets)")
                    if row["pk"]
                )
                pragma_version = connection.execute("PRAGMA user_version").fetchone()[0]
            normalized_versions = " ".join(schema_sql["evidence_versions"].upper().split())
            check("schemaVersionIsV15", tasks.SCHEMA_VERSION == 15 and pragma_version == 15)
            check("freshMigrationReachesV15", tasks.SCHEMA_VERSION == 15 and pragma_version == 15)
            check("schemaResultFileScoped", (
                ("dataset_id", "record_ordinal") in version_unique
                and ("task_id", "dataset_type", "record_ordinal") not in version_unique
                and dataset_primary == ("dataset_id",)
                and ("dataset_id",) in capture_unique
                and "UNIQUE(DATASET_ID, RECORD_ORDINAL)" in normalized_versions
                and "UNIQUE(TASK_ID, DATASET_TYPE, RECORD_ORDINAL)" not in normalized_versions
            ))

            # Same task + same type + same ordinal zero, but native discovery
            # and task-owned engine output must remain different ResultFiles.
            shared_task = make_task(tasks, root, "task-n09rf-shared")
            native_path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-09.jsonl"
            engine_path = shared_task.output_directory / "engine-output" / "records.jsonl"
            native_records = [record("native-a", "Native isolated", "NATIVE_A")]
            engine_records = [record("engine-b", "Engine isolated", "ENGINE_B")]
            service.begin_capture(shared_task)
            write_jsonl(native_path, native_records)
            write_jsonl(engine_path, engine_records)
            shared_result = service.finish_capture(shared_task)
            native_file = file_for_path(shared_result, native_path)
            engine_file = file_for_path(shared_result, engine_path)
            native_rows = evidence_repository.list_versions(native_file.id)
            engine_rows = evidence_repository.list_versions(engine_file.id)
            native_marker = evidence_repository.get_dataset_marker(native_file.id)
            engine_marker = evidence_repository.get_dataset_marker(engine_file.id)
            native_manifest = evidence_repository.get_capture_manifest(native_file.id)
            engine_manifest = evidence_repository.get_capture_manifest(engine_file.id)
            native_page, native_total = service.get_records(shared_task.id, native_file.id, query="native")
            engine_page, engine_total = service.get_records(shared_task.id, engine_file.id, query="engine")
            native_export, native_export_count = service.export(shared_task.id, native_file.id, "jsonl")
            engine_export, engine_export_count = service.export(shared_task.id, engine_file.id, "jsonl")
            native_analysis, native_model = analyze_dataset(service, shared_task.id, native_file.id)
            engine_analysis, engine_model = analyze_dataset(service, shared_task.id, engine_file.id)
            check("multiSameTypeDatasetIsolation", (
                len(shared_result.files) == 2
                and native_file.id != engine_file.id
                and native_file.dataset_type == engine_file.dataset_type == "contents"
                and native_file.start_record == engine_file.start_record == 0
                and len(native_rows) == len(engine_rows) == 1
                and native_rows[0].record_ordinal == engine_rows[0].record_ordinal == 0
                and native_rows[0].dataset_id == native_file.id
                and engine_rows[0].dataset_id == engine_file.id
                and native_total == engine_total == 1
                and native_page[0].normalized["content"] == "NATIVE_A"
                and engine_page[0].normalized["content"] == "ENGINE_B"
                and native_export_count == engine_export_count == 1
                and "NATIVE_A" in native_export.read_text(encoding="utf-8")
                and "ENGINE_B" in engine_export.read_text(encoding="utf-8")
                and native_marker is not None and engine_marker is not None
                and native_marker["dataset_id"] == native_file.id
                and engine_marker["dataset_id"] == engine_file.id
                and native_manifest is not None and engine_manifest is not None
                and native_manifest["dataset_id"] == native_file.id
                and engine_manifest["dataset_id"] == engine_file.id
                and native_analysis.sources[0].dataset_id == native_file.id
                and engine_analysis.sources[0].dataset_id == engine_file.id
                and native_analysis.sources[0].evidence_id == native_rows[0].evidence_id
                and engine_analysis.sources[0].evidence_id == engine_rows[0].evidence_id
            ))

            # Missing source IDs use the internal identity namespace. They
            # still need capture-local Evidence and Analysis references when
            # two same-task/type ResultFiles both own ordinal zero.
            anonymous_task = make_task(tasks, root, "task-n09rf-anonymous")
            anonymous_native_path = (
                engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-15.jsonl"
            )
            anonymous_engine_path = anonymous_task.output_directory / "engine-output" / "records.jsonl"
            service.begin_capture(anonymous_task)
            write_jsonl(anonymous_native_path, [{"title": "Anonymous native", "desc": "ANON_NATIVE"}])
            write_jsonl(anonymous_engine_path, [{"title": "Anonymous engine", "desc": "ANON_ENGINE"}])
            anonymous_result = service.finish_capture(anonymous_task)
            anonymous_native_file = file_for_path(anonymous_result, anonymous_native_path)
            anonymous_engine_file = file_for_path(anonymous_result, anonymous_engine_path)
            anonymous_native_row = evidence_repository.list_versions(anonymous_native_file.id)[0]
            anonymous_engine_row = evidence_repository.list_versions(anonymous_engine_file.id)[0]
            anonymous_native_page, anonymous_native_total = service.get_records(
                anonymous_task.id, anonymous_native_file.id
            )
            anonymous_engine_page, anonymous_engine_total = service.get_records(
                anonymous_task.id, anonymous_engine_file.id
            )
            anonymous_native_analysis, _ = analyze_dataset(
                service, anonymous_task.id, anonymous_native_file.id
            )
            anonymous_engine_analysis, _ = analyze_dataset(
                service, anonymous_task.id, anonymous_engine_file.id
            )
            check("missingSourceIdDatasetIsolation", (
                anonymous_native_file.dataset_type == anonymous_engine_file.dataset_type == "contents"
                and anonymous_native_file.start_record == anonymous_engine_file.start_record == 0
                and anonymous_native_row.platform_record_id is None
                and anonymous_engine_row.platform_record_id is None
                and anonymous_native_row.evidence_id != anonymous_engine_row.evidence_id
                and anonymous_native_row.evidence_version_id != anonymous_engine_row.evidence_version_id
                and anonymous_native_total == anonymous_engine_total == 1
                and anonymous_native_page[0].evidence is not None
                and anonymous_engine_page[0].evidence is not None
                and anonymous_native_page[0].evidence.evidence_id != anonymous_engine_page[0].evidence.evidence_id
                and anonymous_native_analysis.sources[0].dataset_id == anonymous_native_file.id
                and anonymous_engine_analysis.sources[0].dataset_id == anonymous_engine_file.id
                and anonymous_native_analysis.sources[0].record_id
                != anonymous_engine_analysis.sources[0].record_id
                and anonymous_native_analysis.sources[0].evidence_id
                != anonymous_engine_analysis.sources[0].evidence_id
            ))

            # B mutates after capture. Its historical projections must stay
            # B's old snapshot, and A must remain unaffected. Then delete B's
            # source entirely and prove it still cannot poison A.
            write_jsonl(engine_path, [record("engine-b", "Engine isolated", MUTATED_RAW_B)])
            mutated_b, mutated_b_total = service.get_records(shared_task.id, engine_file.id)
            stable_a, stable_a_total = service.get_records(shared_task.id, native_file.id)
            mutated_export, mutated_export_count = service.export(shared_task.id, engine_file.id, "jsonl")
            mutated_analysis, mutated_model = analyze_dataset(service, shared_task.id, engine_file.id)
            protected_channels = "\n".join((
                sqlite_text(tasks.path),
                json.dumps([item.raw for item in mutated_b], ensure_ascii=False),
                mutated_export.read_text(encoding="utf-8"),
                "\n".join(mutated_model.requests),
                json.dumps(mutated_analysis.model_dump(by_alias=True), ensure_ascii=False),
            ))
            mutated_hits = protected_channels.count(MUTATED_RAW_B)
            sentinel_scan["mutatedRawB"] = {"needle": MUTATED_RAW_B, "occurrences": mutated_hits}
            check("mutatedRawBZeroOccurrences", mutated_hits == 0)
            check("mutatedBDoesNotAffectA", (
                mutated_b_total == stable_a_total == 1
                and mutated_b[0].normalized["content"] == "ENGINE_B"
                and mutated_b[0].evidence is not None
                # A longer rewrite may cut the old immutable byte span in
                # the middle of JSON and therefore honestly surface
                # parse_error; it must never surface verified or raw B.
                and mutated_b[0].evidence.integrity_status in {
                    EvidenceIntegrityStatus.CHANGED.value,
                    EvidenceIntegrityStatus.PARSE_ERROR.value,
                }
                and mutated_export_count == 1
                and MUTATED_RAW_B not in mutated_export.read_text(encoding="utf-8")
                and stable_a[0].normalized["content"] == "NATIVE_A"
                and stable_a[0].evidence is not None
                and stable_a[0].evidence.integrity_status == EvidenceIntegrityStatus.VERIFIED.value
            ))
            engine_path.unlink()
            deleted_b, deleted_b_total = service.get_records(shared_task.id, engine_file.id)
            surviving_a, surviving_a_total = service.get_records(shared_task.id, native_file.id)
            check("deletedBDoesNotAffectA", (
                deleted_b_total == surviving_a_total == 1
                and deleted_b[0].normalized["content"] == "ENGINE_B"
                and deleted_b[0].evidence is not None
                and deleted_b[0].evidence.integrity_status == EvidenceIntegrityStatus.MISSING.value
                and surviving_a[0].normalized["content"] == "NATIVE_A"
                and surviving_a[0].evidence is not None
                and surviving_a[0].evidence.integrity_status == EvidenceIntegrityStatus.VERIFIED.value
            ))

            # Same-size mutation with its old mtime restored. Call summary
            # directly: no preceding records read can mask the defect.
            same_task = make_task(tasks, root, "task-n09rf-same-size")
            same_path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-10.jsonl"
            before_records = [record("same-id", "Same title", "ORIGINAL_SAME")]
            after_records = [record("same-id", "Same title", "MUTATED_SAME!")]
            before_bytes = jsonl_bytes(before_records)
            after_bytes = jsonl_bytes(after_records)
            check("sameSizeFixture", len(before_bytes) == len(after_bytes))
            service.begin_capture(same_task)
            same_path.parent.mkdir(parents=True, exist_ok=True)
            same_path.write_bytes(before_bytes)
            same_result = service.finish_capture(same_task)
            same_file = file_for_path(same_result, same_path)
            original_stat = same_path.stat()
            same_path.write_bytes(after_bytes)
            os.utime(same_path, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
            same_status, same_count = service.evidence_dataset_summary(same_task.id, same_file)
            check("sameSizeRestoredMtimeDetected", (
                same_count == 1 and same_status == EvidenceIntegrityStatus.CHANGED.value
            ))

            # A persistence outage must not leave an old verified marker
            # visible through the in-memory read result.  The real service
            # and SQLite capture path establish the marker; only the single
            # observation write is fault-injected after the source vanishes.
            fallback_task = make_task(tasks, root, "task-n09rf-observation-fallback")
            fallback_path = (
                engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-10b.jsonl"
            )
            service.begin_capture(fallback_task)
            write_jsonl(fallback_path, [record("fallback-id", "Fallback", "FALLBACK_SNAPSHOT")])
            fallback_result = service.finish_capture(fallback_task)
            fallback_file = file_for_path(fallback_result, fallback_path)
            fallback_marker = evidence_repository.get_dataset_marker(fallback_file.id)
            fallback_path.unlink()
            original_observe = evidence_repository.observe_dataset

            def unavailable_observation(*_args, **_kwargs):
                raise RuntimeError("synthetic observation persistence outage")

            evidence_repository.observe_dataset = unavailable_observation  # type: ignore[method-assign]
            try:
                fallback_page, fallback_total, fallback_status, fallback_error = service.get_records_page(
                    fallback_task.id, fallback_file.id
                )
            finally:
                evidence_repository.observe_dataset = original_observe  # type: ignore[method-assign]
            check("observationFailureOverridesVerifiedMarker", (
                fallback_marker is not None
                and fallback_marker["status"] == EvidenceIntegrityStatus.VERIFIED.value
                and fallback_total == 1
                and fallback_status == EvidenceIntegrityStatus.MISSING.value
                and fallback_error is None
                and fallback_page[0].evidence is not None
                and fallback_page[0].evidence.integrity_status == EvidenceIntegrityStatus.MISSING.value
                and fallback_page[0].normalized["content"] == "FALLBACK_SNAPSHOT"
            ))

            # Re-capture the same ResultFile directly (the production retry
            # path) after content changes.  The old snapshot must remain the
            # historical payload and its marker must inherit the worst new
            # observation instead of the optimistic input capture status.
            recapture_task = make_task(tasks, root, "task-n09rf-recapture")
            recapture_path = (
                engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-10c.jsonl"
            )
            service.begin_capture(recapture_task)
            write_jsonl(recapture_path, [record("recapture-id", "Re-capture", "RECAPTURE_A")])
            recapture_result = service.finish_capture(recapture_task)
            recapture_file = file_for_path(recapture_result, recapture_path)
            write_jsonl(recapture_path, [record("recapture-id", "Re-capture", "RECAPTURE_B")])
            service.capture_service.capture(
                recapture_task, [recapture_file], service._indexed_path
            )
            recapture_marker = evidence_repository.get_dataset_marker(recapture_file.id)
            recapture_page, recapture_total, recapture_status, recapture_error = service.get_records_page(
                recapture_task.id, recapture_file.id
            )
            check("recaptureMarkerTracksWorstObservation", (
                recapture_marker is not None
                and recapture_marker["status"] == EvidenceIntegrityStatus.CHANGED.value
                and recapture_total == 1
                and recapture_status == EvidenceIntegrityStatus.CHANGED.value
                and recapture_error is None
                and recapture_page[0].normalized["content"] == "RECAPTURE_A"
                and recapture_page[0].evidence is not None
                and recapture_page[0].evidence.integrity_status == EvidenceIntegrityStatus.CHANGED.value
            ))

            # The discovery/capture race must fail closed for non-JSONL too.
            # Discovery indexes three CSV rows; a controlled source rewrite
            # immediately before the real capture leaves one row. The real
            # capture service must create no partial immutable prefix.
            short_task = make_task(
                tasks, root, "task-n09rf-short-csv", save_option="csv"
            )
            short_path = (
                engine_root / "data" / "xhs" / "csv" / "search_contents_2026-10-10d.csv"
            )
            service.begin_capture(short_task)
            write_csv(short_path, [
                record("short-a", "Short A", "CSV_A"),
                record("short-b", "Short B", "CSV_B"),
                record("short-c", "Short C", "CSV_C"),
            ])
            original_capture = service.capture_service.capture

            def shorten_csv_before_capture(captured_task, files, resolve_path):
                write_csv(short_path, [record("short-a", "Short A", "CSV_SURVIVOR")])
                return original_capture(captured_task, files, resolve_path)

            service.capture_service.capture = shorten_csv_before_capture  # type: ignore[method-assign]
            try:
                short_result = service.finish_capture(short_task)
            finally:
                service.capture_service.capture = original_capture  # type: ignore[method-assign]
            short_file = file_for_path(short_result, short_path)
            short_initial_marker = evidence_repository.get_dataset_marker(short_file.id)
            short_manifest = evidence_repository.get_capture_manifest(short_file.id)
            short_page, short_total, short_status, short_error = service.get_records_page(
                short_task.id, short_file.id
            )
            short_summary_status, short_summary_count = service.evidence_dataset_summary(
                short_task.id, short_file
            )
            check("nonJsonlShortCaptureFailsClosed", (
                short_initial_marker is not None
                and short_initial_marker["status"] == EvidenceIntegrityStatus.PARSE_ERROR.value
                and short_manifest is not None
                and short_manifest["capture_status"] == "failed"
                and evidence_repository.list_versions(short_file.id) == []
                and short_total == short_file.record_count == 3
                and short_status == EvidenceIntegrityStatus.PARSE_ERROR.value
                and short_error == "EVIDENCE_METADATA_MISSING"
                and all(item.raw == {} and item.normalized["content"] is None for item in short_page)
                and short_summary_count == 0
                and short_summary_status == EvidenceIntegrityStatus.PARSE_ERROR.value
            ))

            # Corrupt one persisted snapshot after a real two-row capture.
            # The summary runs first so it proves that it cannot re-persist a
            # verified marker by checking only the intact current source.
            corrupt_task = make_task(tasks, root, "task-n09rf-corrupt-snapshot")
            corrupt_path = (
                engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-10e.jsonl"
            )
            service.begin_capture(corrupt_task)
            write_jsonl(corrupt_path, [
                record("corrupt-a", "Corrupt A", "CORRUPT_SNAPSHOT_A"),
                record("corrupt-b", "Corrupt B", "CORRUPT_SNAPSHOT_B"),
            ])
            corrupt_result = service.finish_capture(corrupt_task)
            corrupt_file = file_for_path(corrupt_result, corrupt_path)
            with closing(sqlite3.connect(tasks.path)) as connection, connection:
                connection.execute(
                    "UPDATE evidence_versions SET snapshot_json=? WHERE dataset_id=? AND record_ordinal=1",
                    ('["not-a-snapshot"]', corrupt_file.id),
                )
            corrupt_summary_missing = False
            try:
                service.evidence_dataset_summary(corrupt_task.id, corrupt_file)
            except EvidenceMetadataMissing:
                corrupt_summary_missing = True
            corrupt_after_summary = evidence_repository.get_dataset_marker(corrupt_file.id)
            corrupt_page, corrupt_total, corrupt_status, corrupt_error = service.get_records_page(
                corrupt_task.id, corrupt_file.id
            )
            corrupt_after_page = evidence_repository.get_dataset_marker(corrupt_file.id)
            check("corruptOwnedSnapshotFailsClosed", (
                corrupt_summary_missing
                and corrupt_after_summary is not None
                and corrupt_after_summary["status"] == EvidenceIntegrityStatus.UNVERIFIABLE.value
                and corrupt_total == 2
                and corrupt_status == EvidenceIntegrityStatus.UNVERIFIABLE.value
                and corrupt_error == "EVIDENCE_METADATA_CORRUPT"
                and corrupt_page[0].normalized["content"] == "CORRUPT_SNAPSHOT_A"
                and corrupt_page[1].normalized["content"] is None
                and corrupt_page[1].raw == {}
                and corrupt_page[1].evidence is None
                and corrupt_after_page is not None
                and corrupt_after_page["status"] == EvidenceIntegrityStatus.UNVERIFIABLE.value
            ))

            # Metadata deletion remains a managed snapshot read, but both the
            # page and summary must surface EVIDENCE_METADATA_MISSING so the
            # Desktop export gate cannot treat it as a normal warning state.
            metadata_task = make_task(tasks, root, "task-n09rf-missing-metadata")
            metadata_path = (
                engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-10f.jsonl"
            )
            service.begin_capture(metadata_task)
            write_jsonl(metadata_path, [
                record("metadata-a", "Metadata A", "METADATA_SNAPSHOT_A"),
                record("metadata-b", "Metadata B", "METADATA_SNAPSHOT_B"),
            ])
            metadata_result = service.finish_capture(metadata_task)
            metadata_file = file_for_path(metadata_result, metadata_path)
            with closing(sqlite3.connect(tasks.path)) as connection, connection:
                connection.execute(
                    "DELETE FROM evidence_captures WHERE dataset_id=?", (metadata_file.id,)
                )
            missing_manifest_page, missing_manifest_total, missing_manifest_status, missing_manifest_error = (
                service.get_records_page(metadata_task.id, metadata_file.id)
            )
            missing_manifest_summary = False
            try:
                service.evidence_dataset_summary(metadata_task.id, metadata_file)
            except EvidenceMetadataMissing:
                missing_manifest_summary = True
            with closing(sqlite3.connect(tasks.path)) as connection, connection:
                connection.execute(
                    "DELETE FROM evidence_datasets WHERE dataset_id=?", (metadata_file.id,)
                )
            missing_both_summary = False
            try:
                service.evidence_dataset_summary(metadata_task.id, metadata_file)
            except EvidenceMetadataMissing:
                missing_both_summary = True
            missing_both_page, missing_both_total, missing_both_status, missing_both_error = (
                service.get_records_page(metadata_task.id, metadata_file.id)
            )
            check("missingManifestAndMarkerFailClosed", (
                missing_manifest_total == missing_both_total == 2
                and missing_manifest_status == missing_both_status == EvidenceIntegrityStatus.UNVERIFIABLE.value
                and missing_manifest_error == missing_both_error == "EVIDENCE_METADATA_MISSING"
                and missing_manifest_summary and missing_both_summary
                and missing_manifest_page[0].normalized["content"] == "METADATA_SNAPSHOT_A"
                and missing_both_page[1].normalized["content"] == "METADATA_SNAPSHOT_B"
            ))

            # Exact source identity input: no trim, no Unicode normalization.
            exact_ids = ("A", " A", "A ", "\tA\n", "Å", "A\u030A")
            exact_digests = {source_identity_key("xhs", "contents", value) for value in exact_ids}
            check("exactSourceIdWhitespaceDistinct", len(exact_digests) == len(exact_ids))

            # One captured record exercises the three distinct text paths.
            secret_task = make_task(tasks, root, "task-n09rf-redaction")
            secret_path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-11.jsonl"
            escaped_double_quote = "\\\""
            escaped_single_quote = "\\'"
            serialized_inner_quote = "\\" * 3 + '"'
            serialized_inner_n1_quote = "\\" * 1 + '"'
            serialized_inner_n4_quote = "\\" * 4 + '"'
            secret_record = record(
                "secret-record",
                "Redaction paths",
                "\n".join((
                    f'diagnostic "auth" = "Bearer \\"{SENTINELS["escapedQuote"]}\\""',
                    f"Authorization: Bearer {SENTINELS['foldedHeader']}",
                    f" {SENTINELS['foldedHeader']}",
                    f"headers = 'auth={escaped_double_quote}{SENTINELS['nestedEscapedDoubleQuote']}{escaped_double_quote}'",
                    f'headers = "auth={escaped_single_quote}{SENTINELS["nestedEscapedSingleQuote"]}{escaped_single_quote}"',
                    f"headers={{auth={escaped_double_quote}{SENTINELS['nestedEscapedWrapper']}{escaped_double_quote}}}",
                    f'"headers": "Authorization: Bearer {SENTINELS["nestedFoldedHeader"]}\n {SENTINELS["nestedFoldedHeader"]}"',
                    f'headers={{\\"Authorization\\": \\"{SENTINELS["serializedJsonEscapes"]}\\"}}',
                    f'headers={{\\"auth\\": \\"{SENTINELS["serializedJsonEscapes"]}\\"}}',
                    f'headers={{\\"Authorization\\": \\"Bearer {serialized_inner_quote}{SENTINELS["serializedJsonInnerEscapes"]}{serialized_inner_quote}{escaped_double_quote}}}',
                    f'headers={{\\"Authorization\\": \\"Bearer {serialized_inner_n1_quote}{SENTINELS["serializedJsonInnerN1"]}{serialized_inner_n1_quote}{escaped_double_quote}}}',
                    f'headers={{\\"Authorization\\": \\"Bearer {serialized_inner_n4_quote}{SENTINELS["serializedJsonInnerN4"]}{serialized_inner_n4_quote}{escaped_double_quote}}}',
                )),
                note_url=f"https://[bad-host/?auth={SENTINELS['malformedUrl']}",
                modelAPIKey=SENTINELS["modelAPIKey"],
                xAPIKey=SENTINELS["xAPIKey"],
                authorizationStatus="retained",
                signatureCount=7,
                tokenCount=8,
                keyCount=9,
                monkey="retained",
                keyboard="retained",
            )
            service.begin_capture(secret_task)
            write_jsonl(secret_path, [secret_record])
            secret_result = service.finish_capture(secret_task)
            secret_file = file_for_path(secret_result, secret_path)
            secret_page, secret_total = service.get_records(secret_task.id, secret_file.id)
            secret_export, secret_export_count = service.export(secret_task.id, secret_file.id, "jsonl")
            secret_analysis, secret_model = analyze_dataset(service, secret_task.id, secret_file.id)
            secret_channels = "\n".join((
                sqlite_text(tasks.path),
                json.dumps([item.raw for item in secret_page], ensure_ascii=False),
                secret_export.read_text(encoding="utf-8"),
                "\n".join(secret_model.requests),
                json.dumps(secret_analysis.model_dump(by_alias=True), ensure_ascii=False),
            ))
            for kind, sentinel in SENTINELS.items():
                sentinel_scan[kind] = secret_channels.count(sentinel)
            check("malformedUrlSecretNoPersistence", sentinel_scan["malformedUrl"] == 0)
            check("escapedQuoteSecretNoPersistence", sentinel_scan["escapedQuote"] == 0)
            check("foldedHeaderSecretNoPersistence", sentinel_scan["foldedHeader"] == 0)
            check("modelAPIKeySecretNoPersistence", sentinel_scan["modelAPIKey"] == 0)
            check("xAPIKeySecretNoPersistence", sentinel_scan["xAPIKey"] == 0)
            check("nestedEscapedDoubleQuoteSecretNoPersistence", sentinel_scan["nestedEscapedDoubleQuote"] == 0)
            check("nestedEscapedSingleQuoteSecretNoPersistence", sentinel_scan["nestedEscapedSingleQuote"] == 0)
            check("nestedEscapedWrapperSecretNoPersistence", sentinel_scan["nestedEscapedWrapper"] == 0)
            check("nestedFoldedHeaderSecretNoPersistence", sentinel_scan["nestedFoldedHeader"] == 0)
            check("serializedJsonEscapesSecretNoPersistence", sentinel_scan["serializedJsonEscapes"] == 0)
            check("serializedJsonInnerEscapesSecretNoPersistence", sentinel_scan["serializedJsonInnerEscapes"] == 0)
            check("serializedJsonInnerN1SecretNoPersistence", sentinel_scan["serializedJsonInnerN1"] == 0)
            check("serializedJsonInnerN4SecretNoPersistence", sentinel_scan["serializedJsonInnerN4"] == 0)
            raw_secret_snapshot = evidence_repository.list_versions(secret_file.id)[0].snapshot() or {}
            raw_secret_values = raw_secret_snapshot.get("rawSanitized", {})
            check("semanticSensitiveKeyClassifier", (
                secret_total == secret_export_count == 1
                and raw_secret_values.get("authorizationStatus") == "retained"
                and raw_secret_values.get("signatureCount") == 7
                and raw_secret_values.get("tokenCount") == 8
                and raw_secret_values.get("keyCount") == 9
                and raw_secret_values.get("monkey") == "retained"
                and raw_secret_values.get("keyboard") == "retained"
            ))

            # Work-bound proofs use instrumented inputs, then keep the
            # result inside a normal production projection boundary.
            class CountingSequence(Sequence):
                def __init__(self, size: int):
                    self.size = size
                    self.accesses = 0

                def __len__(self) -> int:
                    raise AssertionError("SafeSerializer must not ask an arbitrary Sequence for len()")

                def __getitem__(self, index: int) -> int:
                    self.accesses += 1
                    if index >= self.size:
                        raise IndexError(index)
                    return index

            sequence = CountingSequence(250_000)
            sequence_projection = project(
                sequence,
                policy=SafePolicy(max_sequence_items=32, max_total_bytes=4_096),
            )
            check("sequenceWorkBounded", (
                sequence_projection.truncated
                and sequence_projection.value == list(range(32))
                and sequence.accesses == 33
            ))

            class CountingMappingKey(str):
                def __new__(cls, value: str):
                    value_object = super().__new__(cls, value)
                    value_object.slices = []
                    return value_object

                def __getitem__(self, item):
                    self.slices.append(item)
                    return super().__getitem__(item)

            class CountingMapping(Mapping):
                def __init__(self):
                    self.keys = [
                        CountingMappingKey(f"key-{index}-" + "x" * (2 * 1024 * 1024))
                        for index in range(8)
                    ]
                    self.item_pulls = 0

                def __iter__(self):
                    return iter(self.keys)

                def __len__(self):
                    raise AssertionError("SafeSerializer must not ask an arbitrary Mapping for len()")

                def __getitem__(self, _key):
                    return "value"

                def items(self):
                    for key in self.keys:
                        self.item_pulls += 1
                        yield key, "value"

            mapping = CountingMapping()
            mapping_projection = project(
                mapping,
                policy=SafePolicy(
                    max_mapping_items=512,
                    max_string_bytes=2 * 1024 * 1024,
                    max_total_bytes=64,
                ),
            )
            key_slices = [slice_.stop for slice_ in mapping.keys[0].slices if isinstance(slice_, slice)]
            check("mappingKeyWorkBounded", (
                mapping_projection.truncated
                and mapping_projection.value == {}
                and mapping_projection.utf8_bytes <= 64
                and mapping.item_pulls == 2
                and key_slices != []
                and max(key_slices) <= 61
                and mapping.keys[1].slices == []
            ))

            # The persisted wire value contains JSON syntax and escaping;
            # count the real compact JSON bytes, not only source UTF-8.
            wire_policy = SafePolicy(max_string_bytes=64, max_total_bytes=64)
            wire_projections = (
                project("\x00" * 64, policy=wire_policy),
                project(
                    {"quoted\"key": "\\" * 30, "control": "\x00" * 30},
                    policy=wire_policy,
                ),
                project(float("-inf"), policy=wire_policy),
            )
            wire_bytes = tuple(
                len(json.dumps(item.value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
                for item in wire_projections
            )
            check("jsonWireBudgetBounded", (
                any(item.truncated for item in wire_projections)
                and all(item.utf8_bytes <= 64 for item in wire_projections)
                and all(size <= 64 for size in wire_bytes)
            ))

            class CountingString(str):
                def __new__(cls, value: str):
                    value_object = super().__new__(cls, value)
                    value_object.encoded_lengths = []
                    return value_object

                def encode(self, *args, **kwargs):
                    self.encoded_lengths.append(len(self))
                    return super().encode(*args, **kwargs)

            huge_string = CountingString("x" * (2 * 1024 * 1024))
            string_projection = project(
                huge_string,
                policy=SafePolicy(max_string_bytes=64, max_total_bytes=256),
            )
            bounded_source = inspect.getsource(_bounded_string)
            check("largeStringWorkBounded", (
                string_projection.truncated
                and isinstance(string_projection.value, str)
                and len(string_projection.value.encode("utf-8")) <= 64
                and max(huge_string.encoded_lengths, default=0) <= 65
                and "prefix = text[:max_bytes + 1]" in bounded_source
                and "text.encode(" not in bounded_source
            ))

            class RejectingReprBytes(bytes):
                def __repr__(self):
                    raise AssertionError("SafeSerializer must not repr untrusted bytes")

            class RejectingReprObject:
                def __repr__(self):
                    raise AssertionError("SafeSerializer must not repr arbitrary objects")

            opaque_projection = project(
                {
                    "binary": RejectingReprBytes(b"x" * (2 * 1024 * 1024)),
                    "object": RejectingReprObject(),
                },
                policy=SafePolicy(max_string_bytes=64, max_total_bytes=256),
            )
            check("opaqueScalarWorkBounded", (
                opaque_projection.truncated
                and opaque_projection.value["binary"].startswith("<opaque:")
                and opaque_projection.value["object"].startswith("<opaque:")
                and opaque_projection.utf8_bytes <= 256 + 128
            ))
            negative_budget_string = CountingString("y" * (2 * 1024 * 1024))
            negative_budget_rejected = False
            try:
                project(
                    negative_budget_string,
                    policy=SafePolicy(max_string_bytes=-1, max_total_bytes=256),
                )
            except ValueError:
                negative_budget_rejected = True
            check("negativeStringBudgetRejected", (
                negative_budget_rejected
                and max(negative_budget_string.encoded_lengths, default=0) == 0
            ))
            impossible_wire_budget_rejected = True
            for total_budget in (0, 1):
                try:
                    SafePolicy(max_total_bytes=total_budget)
                except ValueError:
                    continue
                impossible_wire_budget_rejected = False
            check("impossibleWireBudgetRejected", impossible_wire_budget_rejected)

            # A real v14 namespace collision migrates to quarantine markers,
            # never guesses a ResultFile. The old immutable row survives
            # outside either live namespace; both live candidates fail closed.
            migration_db = root / "ambiguous-v14.db"
            migration_a, migration_b = create_ambiguous_v14_database(migration_db)
            migrated_evidence = SQLiteEvidenceRepository(migration_db)
            marker_a = migrated_evidence.get_dataset_marker(migration_a)
            marker_b = migrated_evidence.get_dataset_marker(migration_b)
            with closing(sqlite3.connect(migration_db)) as connection:
                migration_version = connection.execute("PRAGMA user_version").fetchone()[0]
                candidate_modes = connection.execute(
                    "SELECT id, evidence_mode FROM result_files ORDER BY id"
                ).fetchall()
                quarantined = connection.execute(
                    "SELECT COUNT(*) FROM evidence_versions WHERE legacy_dataset_id='legacy-shared-dataset'"
                ).fetchone()[0]
            check("migrationAmbiguityFailsClosed", (
                migration_version == 15
                and migrated_evidence.list_versions(migration_a) == []
                and migrated_evidence.list_versions(migration_b) == []
                and marker_a is not None and marker_b is not None
                and marker_a["status"] == marker_b["status"] == EvidenceIntegrityStatus.UNVERIFIABLE.value
                and marker_a["error_code"] == marker_b["error_code"] == "EVIDENCE_MIGRATION_AMBIGUOUS"
                and quarantined == 1
                and all(mode == "managed" for _, mode in candidate_modes)
            ))
            # A failed new capture is not proof that quarantined history has
            # acquired a safe owner.  It may record its failed manifest, but
            # cannot clear the stronger migration ambiguity marker.
            migrated_evidence.commit_failed_capture(
                migration_a,
                task_id="migration-task",
                dataset_type="contents",
                status=EvidenceIntegrityStatus.PARSE_ERROR.value,
                captured_at=utc_now(),
                source_locator="failed-recapture.jsonl",
                source_format="jsonl",
            )
            failed_capture_marker = migrated_evidence.get_dataset_marker(migration_a)
            check("failedCapturePreservesMigrationAmbiguity", (
                failed_capture_marker is not None
                and failed_capture_marker["status"] == EvidenceIntegrityStatus.UNVERIFIABLE.value
                and failed_capture_marker["error_code"] == "EVIDENCE_MIGRATION_AMBIGUOUS"
            ))

            # An orphaned historical task/type must not retain a dataset_id
            # that happens to name a live ResultFile elsewhere.  Every old
            # artifact stays quarantined with its legacy id preserved.
            cross_scope_db = root / "cross-scope-v14.db"
            cross_scope_file = create_cross_scope_v14_database(cross_scope_db)
            cross_scope_evidence = SQLiteEvidenceRepository(cross_scope_db)
            cross_scope_marker = cross_scope_evidence.get_dataset_marker(cross_scope_file)
            cross_scope_versions = cross_scope_evidence.list_versions(cross_scope_file)
            with closing(sqlite3.connect(cross_scope_db)) as connection:
                live_namespace_rows = sum(
                    connection.execute(
                        f"SELECT COUNT(*) FROM {table} WHERE dataset_id=?",
                        (cross_scope_file,),
                    ).fetchone()[0]
                    for table in ("evidence_versions", "evidence_datasets", "evidence_captures")
                )
                preserved_orphan_rows = sum(
                    connection.execute(
                        f"SELECT COUNT(*) FROM {table} WHERE legacy_dataset_id=?",
                        (cross_scope_file,),
                    ).fetchone()[0]
                    for table in ("evidence_versions", "evidence_datasets", "evidence_captures")
                )
                (cross_scope_mode,) = connection.execute(
                    "SELECT evidence_mode FROM result_files WHERE id=?", (cross_scope_file,)
                ).fetchone()
            check("orphanedMigrationCannotCrossScope", (
                cross_scope_marker is None
                and cross_scope_versions == []
                and live_namespace_rows == 0
                and preserved_orphan_rows == 3
                and cross_scope_mode == "legacy"
            ))

            historical_proof = authentic_migration_proof(root)
            evidence["historicalMigrations"] = historical_proof
            for case in historical_proof["cases"]:
                check(f"v{case['startingVersion']}MigrationReachesV15", case["passed"])
            check("historicalMigrationRollback", all(
                case["rollback"]["passed"] for case in historical_proof["cases"]
            ))
            check("historicalMigrationIdempotence", historical_proof["passed"])

            frontend_ok, frontend_proof = frontend_contract_is_complete()
            evidence["frontendContract"] = frontend_proof
            check("frontendEvidenceStatusContract", frontend_ok)

            evidence["automatedPass"] = True
    except Exception as exc:
        import traceback

        evidence["automatedPass"] = False
        evidence["errorCode"] = "N09RF_PROOF_FAILED"
        evidence["failureType"] = type(exc).__name__
        evidence["failureTraceback"] = traceback.format_exc()
    finally:
        evidence["finishedAt"] = datetime.now(timezone.utc).isoformat()
        evidence["cleanup"] = {
            "temporaryDatabaseRemoved": bool(temporary_path is not None and not temporary_path.exists()),
            "artifactRetained": True,
        }
        evidence["sentinelScan"] = sentinel_scan
        checks = evidence["checks"]  # type: ignore[assignment]
        evidence["architectureInvariants"] = {
            "EVIDENCE_NAMESPACE_IS_RESULTFILE_SCOPED": checks.get("schemaResultFileScoped", False),
            "TASK_TYPE_IS_NOT_DATASET_IDENTITY": (
                checks.get("schemaResultFileScoped", False)
                and checks.get("multiSameTypeDatasetIsolation", False)
            ),
            "AMBIGUOUS_MIGRATION_FAILS_CLOSED": checks.get("migrationAmbiguityFailsClosed", False),
            "VERIFIED_REQUIRES_CONTENT_VERIFICATION": checks.get("sameSizeRestoredMtimeDetected", False),
            "IDENTITY_PRESERVES_EXACT_SOURCE_ID": checks.get("exactSourceIdWhitespaceDistinct", False),
            "FRONTEND_STATUS_CONTRACT_MATCHES_BACKEND": checks.get("frontendEvidenceStatusContract", False),
            "resultFileScopedEvidenceNamespace": checks.get("schemaResultFileScoped", False),
            "sameTypeDatasetsAreIsolated": checks.get("multiSameTypeDatasetIsolation", False),
            "missingSourceIdsRemainCaptureLocal": checks.get("missingSourceIdDatasetIsolation", False),
            "ambiguousMigrationFailsClosed": checks.get("migrationAmbiguityFailsClosed", False),
            "failedCapturePreservesMigrationAmbiguity": checks.get("failedCapturePreservesMigrationAmbiguity", False),
            "orphanedMigrationCannotCrossScope": checks.get("orphanedMigrationCannotCrossScope", False),
            "historicalMigrationsReachV15": checks.get("historicalMigrationIdempotence", False),
            "verifiedRequiresBoundedContentCheck": checks.get("sameSizeRestoredMtimeDetected", False),
            "observationFailureNeverOverstatesVerified": checks.get("observationFailureOverridesVerifiedMarker", False),
            "recaptureNeverOverstatesVerified": checks.get("recaptureMarkerTracksWorstObservation", False),
            "exactSourceIdentity": checks.get("exactSourceIdWhitespaceDistinct", False),
            "managedNeverRawFallback": checks.get("mutatedRawBZeroOccurrences", False)
            and checks.get("deletedBDoesNotAffectA", False),
            "secretPersistenceFailsClosed": all(
                checks.get(name, False) for name in (
                    "malformedUrlSecretNoPersistence",
                    "escapedQuoteSecretNoPersistence",
                    "foldedHeaderSecretNoPersistence",
                    "modelAPIKeySecretNoPersistence",
                    "xAPIKeySecretNoPersistence",
                    "nestedEscapedDoubleQuoteSecretNoPersistence",
                    "nestedEscapedSingleQuoteSecretNoPersistence",
                    "nestedEscapedWrapperSecretNoPersistence",
                    "nestedFoldedHeaderSecretNoPersistence",
                    "serializedJsonEscapesSecretNoPersistence",
                    "serializedJsonInnerEscapesSecretNoPersistence",
                    "serializedJsonInnerN1SecretNoPersistence",
                    "serializedJsonInnerN4SecretNoPersistence",
                )
            ),
            "serializerWorkBounded": checks.get("sequenceWorkBounded", False)
            and checks.get("mappingKeyWorkBounded", False)
            and checks.get("jsonWireBudgetBounded", False)
            and checks.get("largeStringWorkBounded", False)
            and checks.get("opaqueScalarWorkBounded", False)
            and checks.get("negativeStringBudgetRejected", False)
            and checks.get("impossibleWireBudgetRejected", False),
            "frontendStatusContract": checks.get("frontendEvidenceStatusContract", False),
        }
        artifact_text = json.dumps(evidence, ensure_ascii=False, indent=2)
        artifact_hits = sum(artifact_text.count(sentinel) for sentinel in SENTINELS.values())
        evidence["sentinelScan"]["artifactBytesHits"] = artifact_hits  # type: ignore[index]
        artifact_text = json.dumps(evidence, ensure_ascii=False, indent=2)
        (artifact_root / "artifact.json").write_text(artifact_text, encoding="utf-8")
        print(json.dumps({
            "artifact": str(artifact_root / "artifact.json"),
            "automatedPass": evidence["automatedPass"],
        }))
    return 0 if evidence["automatedPass"] else 1


def migration_main() -> int:
    """Retain the same migration proof separately for review and reproduction."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid4().hex[:8]
    artifact_root = REPOSITORY / "data" / "n09-rf-e2e" / stamp
    artifact_root.mkdir(parents=True, exist_ok=False)
    proof: dict[str, object] = {
        "artifactSchema": "n09-rf-authentic-migration-v1",
        "startedAt": datetime.now(timezone.utc).isoformat(),
        "gitCommit": subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=REPOSITORY, capture_output=True, text=True, check=True,
        ).stdout.strip(),
        "branch": subprocess.run(
            ["git", "branch", "--show-current"], cwd=REPOSITORY, capture_output=True, text=True, check=True,
        ).stdout.strip(),
        "failureModes": [mode for mode in FAILURE_MODES if "migration" in mode.lower() or "v10" in mode.lower()],
        "passed": False,
    }
    temporary_path: Path | None = None
    try:
        with TemporaryDirectory(prefix="n09-rf-migrations-") as temporary:
            temporary_path = Path(temporary)
            proof.update(authentic_migration_proof(temporary_path))
            gc.collect()
    except Exception as exc:
        proof["passed"] = False
        proof["failureType"] = type(exc).__name__
    proof["finishedAt"] = datetime.now(timezone.utc).isoformat()
    proof["temporaryDatabaseRemoved"] = bool(temporary_path is not None and not temporary_path.exists())
    artifact_text = json.dumps(proof, ensure_ascii=False, indent=2)
    proof["sentinelScan"] = {"artifactBytesHits": sum(artifact_text.count(value) for value in SENTINELS.values())}
    if proof["sentinelScan"]["artifactBytesHits"]:
        proof["passed"] = False
    artifact = artifact_root / "migration-artifact.json"
    artifact.write_text(json.dumps(proof, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"artifact": str(artifact), "automatedPass": proof["passed"]}))
    return 0 if proof["passed"] else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--migration-only", action="store_true", help="Run authentic v10-v14 migration proof only")
    arguments = parser.parse_args()
    raise SystemExit(migration_main() if arguments.migration_only else main())
