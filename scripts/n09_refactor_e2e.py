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
import csv
import gc
import inspect
import json
import os
import sqlite3
import subprocess
import sys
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
from backend.model_adapter import ModelProvider, ModelResponse
from backend.result_repository import SQLiteResultRepository
from backend.result_service import ResultService
from backend.safe_serializer import SafePolicy, _bounded_string, project
from backend.schema_manager import (
    CAPTURE_MANIFEST_DDL,
    DATASET_METADATA_DDL,
    EVIDENCE_TABLE_DDL,
    EVIDENCE_VERIFICATION_DDL,
    EVIDENCE_VERSION_LOCATOR_COLUMNS,
    SCHEMA_VERSION,
)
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


def create_ambiguous_v14_database(path: Path) -> tuple[str, str]:
    """Create the smallest v14 namespace that is unsafe to map by guessing."""
    task_id = "migration-task"
    file_a = "migration-file-a"
    file_b = "migration-file-b"
    now = "2026-10-09T00:00:00+00:00"
    with sqlite3.connect(path) as connection:
        connection.executescript("""
            CREATE TABLE crawler_tasks (id TEXT PRIMARY KEY);
            CREATE TABLE result_files (
                id TEXT PRIMARY KEY,
                task_id TEXT NOT NULL,
                dataset_type TEXT NOT NULL,
                evidence_mode TEXT NOT NULL DEFAULT 'legacy'
            );
            CREATE TABLE evidence_versions (
                evidence_version_id TEXT PRIMARY KEY,
                evidence_id TEXT NOT NULL,
                schema_version INTEGER NOT NULL,
                platform TEXT NOT NULL,
                dataset_type TEXT NOT NULL,
                platform_record_id TEXT,
                logical_identity TEXT NOT NULL,
                task_id TEXT NOT NULL,
                dataset_id TEXT NOT NULL,
                record_ordinal INTEGER NOT NULL,
                engine_id TEXT,
                engine_version TEXT,
                operation TEXT,
                captured_at TEXT NOT NULL,
                content_hash TEXT,
                integrity_status TEXT NOT NULL,
                snapshot_json TEXT,
                created_at TEXT NOT NULL,
                physical_line INTEGER,
                source_byte_start INTEGER,
                source_byte_end INTEGER,
                UNIQUE(task_id, dataset_type, record_ordinal)
            );
            CREATE TABLE evidence_datasets (
                task_id TEXT NOT NULL,
                dataset_type TEXT NOT NULL,
                dataset_id TEXT NOT NULL,
                status TEXT NOT NULL,
                captured_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                source_size INTEGER,
                source_mtime_ns INTEGER,
                PRIMARY KEY(task_id, dataset_type)
            );
            CREATE TABLE evidence_captures (
                capture_id TEXT PRIMARY KEY,
                task_id TEXT NOT NULL,
                dataset_id TEXT NOT NULL,
                dataset_type TEXT NOT NULL,
                capture_status TEXT NOT NULL,
                record_count INTEGER NOT NULL DEFAULT 0,
                captured_at TEXT NOT NULL,
                source_locator TEXT,
                source_format TEXT,
                source_size INTEGER,
                source_mtime_ns INTEGER,
                schema_version INTEGER NOT NULL,
                UNIQUE(task_id, dataset_type)
            );
            CREATE TABLE evidence_verifications (
                evidence_version_id TEXT PRIMARY KEY,
                integrity_status TEXT NOT NULL,
                last_verified_at TEXT NOT NULL,
                current_source_locator TEXT,
                current_dataset_locator TEXT,
                verification_error TEXT
            );
        """)
        connection.execute("INSERT INTO crawler_tasks VALUES (?)", (task_id,))
        connection.executemany(
            "INSERT INTO result_files (id, task_id, dataset_type, evidence_mode) VALUES (?, ?, 'contents', 'legacy')",
            ((file_a, task_id), (file_b, task_id)),
        )
        connection.execute(
            """INSERT INTO evidence_versions VALUES (?, ?, 14, 'xhs', 'contents', 'legacy-id',
               'xhs:contents:legacy', ?, 'legacy-shared-dataset', 0, NULL, NULL, 'search', ?,
               'hash', 'verified', '{}', ?, 1, 0, 2)""",
            ("legacy-version", "legacy-evidence", task_id, now, now),
        )
        connection.execute(
            "INSERT INTO evidence_datasets VALUES (?, 'contents', 'legacy-shared-dataset', 'verified', ?, ?, 2, 3)",
            (task_id, now, now),
        )
        connection.execute(
            """INSERT INTO evidence_captures VALUES ('legacy-capture', ?, 'legacy-shared-dataset',
               'contents', 'created', 1, ?, 'legacy.jsonl', 'jsonl', 2, 3, 1)""",
            (task_id, now),
        )
        connection.execute(
            "INSERT INTO evidence_verifications VALUES ('legacy-version', 'verified', ?, 'legacy.jsonl', 'legacy-shared-dataset', NULL)",
            (now,),
        )
        connection.execute("PRAGMA user_version = 14")
    return file_a, file_b


def create_minimal_historical_database(path: Path, version: int) -> None:
    """Build a valid minimal v10--v14 schema before running real migration.

    This avoids treating a mislabeled empty database as historical evidence:
    each starting version has the evidence tables and additive columns that
    the production migration chain had actually introduced by that point.
    """
    if version not in range(10, 15):
        raise ValueError("historical version must be between v10 and v14")
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE crawler_tasks (id TEXT PRIMARY KEY)")
        if version >= 11:
            for statement in EVIDENCE_TABLE_DDL:
                if "CREATE TABLE IF NOT EXISTS evidence_datasets" in statement:
                    # v11/v12 really predate the v13 source-observation
                    # columns; keep this fixture historically shaped so the
                    # additive v13 step is exercised rather than skipped.
                    connection.execute("""CREATE TABLE evidence_datasets (
                        task_id TEXT NOT NULL REFERENCES crawler_tasks(id) ON DELETE CASCADE,
                        dataset_type TEXT NOT NULL,
                        dataset_id TEXT NOT NULL,
                        status TEXT NOT NULL,
                        captured_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        PRIMARY KEY (task_id, dataset_type)
                    )""")
                else:
                    connection.execute(statement)
        if version >= 12:
            for statement in EVIDENCE_VERIFICATION_DDL:
                connection.execute(statement)
        if version >= 13:
            columns = {
                row[1] for row in connection.execute("PRAGMA table_info(evidence_datasets)")
            }
            for index, name in enumerate(("source_size", "source_mtime_ns")):
                if name not in columns:
                    connection.execute(DATASET_METADATA_DDL[index])
        if version >= 14:
            for statement in CAPTURE_MANIFEST_DDL:
                connection.execute(statement)
            columns = {
                row[1] for row in connection.execute("PRAGMA table_info(evidence_versions)")
            }
            for name, statement in EVIDENCE_VERSION_LOCATOR_COLUMNS:
                if name not in columns:
                    connection.execute(statement)
        connection.execute(f"PRAGMA user_version = {version}")


def create_cross_scope_v14_database(path: Path) -> str:
    """Create an orphaned old namespace that aliases an unrelated live id."""
    live_file, _ = create_ambiguous_v14_database(path)
    orphan_task = "orphaned-historical-task"
    with sqlite3.connect(path) as connection:
        connection.execute("INSERT INTO crawler_tasks VALUES (?)", (orphan_task,))
        for table in ("evidence_versions", "evidence_datasets", "evidence_captures"):
            connection.execute(
                f"UPDATE {table} SET task_id=?, dataset_type='comments', dataset_id=?",
                (orphan_task, live_file),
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
  });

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
                and short_status == EvidenceIntegrityStatus.UNVERIFIABLE.value
                and short_error == "EVIDENCE_METADATA_MISSING"
                and all(item.raw == {} and item.normalized["content"] is None for item in short_page)
                and short_summary_count == 0
                and short_summary_status == EvidenceIntegrityStatus.UNVERIFIABLE.value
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
            with sqlite3.connect(tasks.path) as connection:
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
                and corrupt_error == "EVIDENCE_METADATA_MISSING"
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
            with sqlite3.connect(tasks.path) as connection:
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
            with sqlite3.connect(tasks.path) as connection:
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

            # Real historical starting schemas v10 through v14 must each
            # converge to the ResultFile-scoped v15 schema and stay there on
            # an idempotent second migration.
            migration_versions: dict[int, tuple[int, list[tuple]]] = {}
            for historical_version in range(10, 15):
                historical_db = root / f"v{historical_version}.db"
                create_minimal_historical_database(historical_db, historical_version)
                migrated = SQLiteTaskRepository(historical_db)
                SQLiteTaskRepository(historical_db)  # idempotent second startup
                with closing(sqlite3.connect(historical_db)) as connection:
                    final_version = connection.execute("PRAGMA user_version").fetchone()[0]
                    foreign_key_issues = connection.execute("PRAGMA foreign_key_check").fetchall()
                migration_versions[historical_version] = (final_version, foreign_key_issues)
                check(
                    f"v{historical_version}MigrationReachesV15",
                    migrated.SCHEMA_VERSION == 15
                    and final_version == 15
                    and foreign_key_issues == [],
                )
            check("historicalMigrationIdempotence", all(
                final_version == 15 and not foreign_key_issues
                for final_version, foreign_key_issues in migration_versions.values()
            ))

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


if __name__ == "__main__":
    raise SystemExit(main())
