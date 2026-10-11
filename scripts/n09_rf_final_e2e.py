"""Adversarial N09-RF final-blocker E2E contract.

This is deliberately a script, not a unit-test module.  It creates a real
SQLite database, captures real ResultFiles through ResultService, drives the
FastAPI surface, and exercises the real ModelAdapter SSE parser.  A JSON
artifact is written only when the caller explicitly supplies ``--artifact``.

    uv run python scripts/n09_rf_final_e2e.py
    uv run python scripts/n09_rf_final_e2e.py --artifact E:/tmp/n09-rf.json
"""
from __future__ import annotations

import argparse
import asyncio
import gc
import json
import sqlite3
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any

import httpx
from fastapi.testclient import TestClient

REPOSITORY = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPOSITORY))

from backend.analysis_service import AnalysisRequest, AnalysisService
import backend.evidence_read as evidence_read_module
import backend.evidence_repository as evidence_repository_module
from backend.api import create_app
from backend.contract import CrawlerRequest
from backend.engine import RunStatus, YT_DLP_PACKAGES, YtDlpAdapter, _YtDlpRun
from backend.evidence_identity import MAX_IDENTITY_INPUT_BYTES, source_identity_key
from backend.model_adapter import ModelAdapter, ModelConfig, ModelMessage, ModelRequest, ModelProvider, ModelResponse
from backend.result_repository import SQLiteResultRepository
from backend.result_service import ResultService
from backend.runtime import LogLine, ProcessManager
from backend.safe_serializer import SafePolicy
from backend.schema_manager import migrate
from backend.task import CrawlerTask, TaskStatus, utc_now
from backend.task_repository import SQLiteTaskRepository
from backend.task_service import TaskService


TOKEN = "n09-rf-final-e2e-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
LOCATOR_SENTINELS = (
    "SECRET_LOCATOR_123",
    "SECRET_LOCATOR_456",
    "SECRET_LOCATOR_789",
)
SSE_SECRET = "SECRET_STREAM_123"
RAW_MUTATION = "RAW_MUTATION_MUST_NEVER_BE_SERVED"
ENGINE_METADATA_SECRET = "SECRET_ENGINE_METADATA_456"


def source_provenance() -> dict[str, Any]:
    source_paths = (
        "backend/api.py", "backend/evidence.py", "backend/evidence_repository.py",
        "backend/evidence_read.py", "backend/result_service.py", "backend/result_repository.py",
        "backend/locator_policy.py", "backend/schema_manager.py", "backend/evidence_verify.py",
        "backend/jsonl_records.py", "backend/redactor.py", "backend/evidence_identity.py",
        "backend/engine.py", "backend/safe_serializer.py", "backend/settings.py",
        "scripts/n09_rf_final_e2e.py",
    )
    git_commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=REPOSITORY, text=True).strip()
    tracked_changes = subprocess.check_output(
        ["git", "status", "--porcelain", "--untracked-files=no"], cwd=REPOSITORY, text=True,
    )
    new_sources = subprocess.check_output(
        ["git", "ls-files", "--others", "--exclude-standard", "--", "backend", "scripts", "tests",
         "desktop/src", "desktop/src-tauri/src"], cwd=REPOSITORY, text=True,
    )
    return {
        "gitCommit": git_commit, "workingTreeDirty": bool(tracked_changes.strip() or new_sources.strip()),
        "platform": sys.platform, "runTimeUtc": datetime.now(timezone.utc).isoformat(),
        "sourceDigest": {path: sha256((REPOSITORY / path).read_bytes()).hexdigest() for path in source_paths},
    }


@dataclass
class Proof:
    checks: dict[str, dict[str, Any]] = field(default_factory=dict)
    surfaces: dict[str, dict[str, int]] = field(default_factory=dict)
    durations: dict[str, float] = field(default_factory=dict)
    provenance: dict[str, Any] = field(default_factory=source_provenance)

    def check(self, name: str, passed: bool, **detail: Any) -> None:
        # Details are counts/statuses only: never put a sentinel or filesystem
        # locator in a durable artifact.
        self.checks[name] = {"passed": bool(passed), **detail}

    @property
    def passed(self) -> bool:
        return bool(self.checks) and all(item["passed"] for item in self.checks.values())

    def report(self) -> dict[str, Any]:
        return {
            "artifactSchema": "n09-rf-final-e2e-v1",
            "command": "uv run python scripts/n09_rf_final_e2e.py [--artifact PATH]",
            "provenance": self.provenance,
            "checks": self.checks,
            "secretSurfaceHits": self.surfaces,
            "durationSeconds": self.durations,
            "automatedPass": self.passed,
        }


class IdleEngine:
    """The API lifecycle needs an engine, but this E2E only reads completed tasks."""

    async def start(self, *_args, **_kwargs):  # pragma: no cover - contract guard
        raise AssertionError("the final-blocker E2E must not start a crawler")

    async def wait(self, *_args, **_kwargs):  # pragma: no cover - contract guard
        raise AssertionError("the final-blocker E2E must not wait for a crawler")

    async def stop(self, *_args, **_kwargs):  # pragma: no cover - contract guard
        raise AssertionError("the final-blocker E2E must not stop a crawler")


@dataclass
class Fixture:
    root: Path
    database: Path
    engine_root: Path
    task: CrawlerTask
    repository: SQLiteTaskRepository
    results: ResultService
    task_service: TaskService


def record(record_id: str, body: str) -> dict[str, str]:
    return {
        "note_id": record_id,
        "title": f"title-{record_id}",
        "desc": body,
        "note_url": f"https://example.test/{record_id}",
    }


def write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n" for row in rows),
        encoding="utf-8",
    )


def make_fixture(root: Path, name: str) -> Fixture:
    data_root = root / "data"
    database = data_root / "app.db"
    repository = SQLiteTaskRepository(database)
    engine_root = root / "engine"
    engine_root.mkdir()
    (engine_root / "data").mkdir()
    now = utc_now()
    task = CrawlerTask(
        f"task-{name}", "xhs", "search", name,
        CrawlerRequest(platform="xhs", crawlerType="search", input=name, saveOption="jsonl").model_dump(by_alias=True),
        TaskStatus.COMPLETED, now, now, data_root / "tasks" / f"task-{name}",
        finished_at=now, engine_id="n09-rf-e2e", engine_version="1",
    )
    (task.output_directory / "logs").mkdir(parents=True)
    repository.create(task)
    results = ResultService(
        SQLiteResultRepository(database), repository, engine_root, data_root,
    )
    task_service = TaskService(repository, IdleEngine(), data_root, result_service=results)
    return Fixture(root, database, engine_root, task, repository, results, task_service)


def capture_same_type(fixture: Fixture, *, native_name: str = "search_contents_native.jsonl"):
    """Medium-hard capture: native and engine output both own ordinal zero."""
    native = fixture.engine_root / "data" / "xhs" / "jsonl" / native_name
    engine = fixture.task.output_directory / "engine-output" / "records.jsonl"
    fixture.results.begin_capture(fixture.task)
    write_jsonl(native, [record("native-A", "NATIVE_SNAPSHOT_A")])
    write_jsonl(engine, [record("engine-A", "ENGINE_SNAPSHOT_A")])
    result = fixture.results.finish_capture(fixture.task)
    native_file = next(item for item in result.files if item.path.resolve() == native.resolve())
    engine_file = next(item for item in result.files if item.path.resolve() == engine.resolve())
    return native, engine, result, native_file, engine_file


def api_page(client: TestClient, task_id: str, dataset_id: str, query: str = "") -> dict[str, Any]:
    response = client.get(
        f"/api/tasks/{task_id}/results/{dataset_id}/records?limit=50&q={query}", headers=AUTH
    )
    if response.status_code != 200:
        raise RuntimeError("records endpoint did not return 200")
    return response.json()


def api_summary(client: TestClient, task_id: str) -> dict[str, Any]:
    response = client.get(f"/api/tasks/{task_id}/results", headers=AUTH)
    if response.status_code != 200:
        raise RuntimeError("results endpoint did not return 200")
    return response.json()


class EchoModel:
    """A real AnalysisService model boundary; retains requests for a leak scan."""

    def __init__(self) -> None:
        self.requests: list[str] = []

    async def complete(self, request):
        payload = request.messages[-1].content
        self.requests.append(payload)
        source_id = json.loads(payload)["records"][0]["source"]["recordId"]
        return ModelResponse(
            provider=ModelProvider.OPENAI, model="n09-rf-e2e", finish_reason="stop",
            text=json.dumps({
                "summary": "snapshot only", "warnings": [],
                "findings": [{"observation": "captured", "inference": None, "sourceRecordIds": [source_id]}],
            }),
        )


def run_isolation_and_no_raw_fallback(proof: Proof, root: Path) -> None:
    fixture = make_fixture(root, "isolation")
    native, engine, _result, native_file, engine_file = capture_same_type(fixture)
    # Mutate both real current sources after immutable capture.  A managed
    # read must show A, never reopen either raw B, and never cross scopes.
    write_jsonl(native, [record("native-B", RAW_MUTATION)])
    write_jsonl(engine, [record("engine-B", RAW_MUTATION)])
    app = create_app(fixture.task_service, TOKEN)
    with TestClient(app) as client:
        native_page = api_page(client, fixture.task.id, native_file.id)
        engine_page = api_page(client, fixture.task.id, engine_file.id)
        native_search = api_page(client, fixture.task.id, native_file.id, "ENGINE_SNAPSHOT_A")
        engine_search = api_page(client, fixture.task.id, engine_file.id, "NATIVE_SNAPSHOT_A")
        native_export = client.post(
            f"/api/tasks/{fixture.task.id}/results/{native_file.id}/export",
            headers=AUTH, json={"format": "jsonl"},
        )
        if native_export.status_code != 200:
            raise RuntimeError("export endpoint did not return 200")
        exported = Path(native_export.json()["path"]).read_text(encoding="utf-8")
    model = EchoModel()
    analysis = asyncio.run(AnalysisService(model, fixture.results).analyze(AnalysisRequest(
        taskId=fixture.task.id, datasetId=native_file.id, analysisGoal="verify scoped snapshot",
    )))
    native_json = json.dumps(native_page, ensure_ascii=False)
    engine_json = json.dumps(engine_page, ensure_ascii=False)
    analysis_json = json.dumps(analysis.model_dump(by_alias=True), ensure_ascii=False) + "\n".join(model.requests)
    proof.check(
        "sameTypeResultFilesAreIsolatedAndManagedNeverFallsBackRaw",
        native_file.id != engine_file.id
        and "NATIVE_SNAPSHOT_A" in native_json and "ENGINE_SNAPSHOT_A" not in native_json
        and "ENGINE_SNAPSHOT_A" in engine_json and "NATIVE_SNAPSHOT_A" not in engine_json
        and RAW_MUTATION not in native_json + engine_json + exported + analysis_json
        and native_search["total"] == 0 and engine_search["total"] == 0
        and "ENGINE_SNAPSHOT_A" not in exported + analysis_json,
        nativeStatus=native_page.get("evidenceStatus"), engineStatus=engine_page.get("evidenceStatus"),
    )


def run_manifest_fault_matrix(proof: Proof, root: Path) -> None:
    """Each mutation is independent and goes through SQLite -> service -> API."""
    cases = {
        "task": ("task_id", "tampered-task"),
        "dataset": ("dataset_id", "tampered-dataset"),
        "type": ("dataset_type", "comments"),
        "count": ("record_count", 99),
        "schema": ("schema_version", 999),
        "captureStatus": ("capture_status", "not-a-capture-status"),
        "captureId": ("capture_id", "capture_tampered"),
    }
    for name, (column, value) in cases.items():
        fixture = make_fixture(root / name, f"manifest-{name}")
        native, engine, _result, native_file, engine_file = capture_same_type(fixture)
        write_jsonl(native, [record("native-tampered", RAW_MUTATION)])
        with sqlite3.connect(fixture.database) as connection:
            connection.execute(
                f"UPDATE evidence_captures SET {column}=? WHERE dataset_id=?", (value, native_file.id)
            )
        app = create_app(fixture.task_service, TOKEN)
        with TestClient(app) as client:
            page = api_page(client, fixture.task.id, native_file.id)
            summary = api_summary(client, fixture.task.id)
            other = api_page(client, fixture.task.id, engine_file.id)
            export = client.post(
                f"/api/tasks/{fixture.task.id}/results/{native_file.id}/export",
                headers=AUTH, json={"format": "jsonl"},
            )
            if export.status_code != 200:
                raise RuntimeError("owned snapshot export under corrupt manifest failed")
            exported = Path(export.json()["path"]).read_text(encoding="utf-8")
        summary_dataset = next(item for item in summary["datasets"] if item["id"] == native_file.id)
        # The required production contract is explicit, not merely "not an
        # exception": every corrupt manifest reports a safe state and its
        # canonical corruption code; sibling ResultFiles stay independent.
        proof.check(
            f"manifestTamper_{name}_FailsClosedAtServiceAndApi",
            page.get("evidenceStatus") == "unverifiable"
            and page.get("evidenceErrorCode") == "EVIDENCE_METADATA_CORRUPT"
            and summary_dataset.get("evidenceStatus") == "unverifiable"
            and summary_dataset.get("evidenceErrorCode") == "EVIDENCE_METADATA_CORRUPT"
            and RAW_MUTATION not in json.dumps(page, ensure_ascii=False)
            and "NATIVE_SNAPSHOT_A" in exported and RAW_MUTATION not in exported
            and "ENGINE_SNAPSHOT_A" not in exported
            and other.get("evidenceStatus") == "verified"
            and "ENGINE_SNAPSHOT_A" in json.dumps(other, ensure_ascii=False),
            pageStatus=page.get("evidenceStatus"),
            pageError=page.get("evidenceErrorCode"),
            summaryStatus=summary_dataset.get("evidenceStatus"),
            summaryError=summary_dataset.get("evidenceErrorCode"),
            siblingStatus=other.get("evidenceStatus"),
        )
    for name in ("snapshotProvenance", "snapshotRawHash", "snapshotDeepJson", "versionType", "ordinalRange"):
        fixture = make_fixture(root / name, f"manifest-{name}")
        native, _engine, _result, native_file, engine_file = capture_same_type(fixture)
        if name != "snapshotRawHash":
            write_jsonl(native, [record("native-tampered", RAW_MUTATION)])
        with sqlite3.connect(fixture.database) as connection:
            if name in {"snapshotProvenance", "snapshotRawHash"}:
                snapshot_json = connection.execute(
                    "SELECT snapshot_json FROM evidence_versions WHERE dataset_id=?", (native_file.id,)
                ).fetchone()[0]
                snapshot = json.loads(snapshot_json)
                if name == "snapshotProvenance":
                    snapshot["taskId"] = "foreign-task"
                else:
                    snapshot["rawSanitized"]["desc"] = "TAMPERED_SNAPSHOT_HASH_BODY"
                connection.execute(
                    "UPDATE evidence_versions SET snapshot_json=? WHERE dataset_id=?",
                    (json.dumps(snapshot, ensure_ascii=False), native_file.id),
                )
            elif name == "versionType":
                connection.execute(
                    "UPDATE evidence_versions SET dataset_type='comments' WHERE dataset_id=?", (native_file.id,)
                )
            elif name == "snapshotDeepJson":
                connection.execute(
                    "UPDATE evidence_versions SET snapshot_json=? WHERE dataset_id=?",
                    ("[" * 2000 + "0" + "]" * 2000, native_file.id),
                )
            else:
                connection.execute(
                    "UPDATE evidence_versions SET record_ordinal=99 WHERE dataset_id=?", (native_file.id,)
                )
        with TestClient(create_app(fixture.task_service, TOKEN)) as client:
            page = api_page(client, fixture.task.id, native_file.id)
            summary = api_summary(client, fixture.task.id)
            other = api_page(client, fixture.task.id, engine_file.id)
            export = client.post(
                f"/api/tasks/{fixture.task.id}/results/{native_file.id}/export",
                headers=AUTH, json={"format": "jsonl"},
            )
            if export.status_code != 200:
                raise RuntimeError("unsafe metadata empty export failed")
            exported = Path(export.json()["path"]).read_text(encoding="utf-8")
        dataset = next(item for item in summary["datasets"] if item["id"] == native_file.id)
        proof.check(
            f"manifestTamper_{name}_FailsClosedWithoutForeignSnapshot",
            page.get("evidenceStatus") == "unverifiable"
            and page.get("evidenceErrorCode") == "EVIDENCE_METADATA_CORRUPT"
            and dataset.get("evidenceErrorCode") == "EVIDENCE_METADATA_CORRUPT"
            and all(item.get("raw") == {} and item.get("evidence") is None
                    and item["normalized"].get("content") is None for item in page["items"])
            and all(not json.loads(line) for line in exported.splitlines() if line)
            and RAW_MUTATION not in json.dumps(page)
            and other.get("evidenceStatus") == "verified",
            pageStatus=page.get("evidenceStatus"), pageError=page.get("evidenceErrorCode"),
            siblingStatus=other.get("evidenceStatus"), recordCount=len(page["items"]),
        )
    fixture = make_fixture(root / "failed-retained", "manifest-failed-retained")
    _native, _engine, _result, native_file, _engine_file = capture_same_type(fixture)
    with sqlite3.connect(fixture.database) as connection:
        connection.execute(
            "UPDATE evidence_captures SET capture_status='failed',record_count=0 WHERE dataset_id=?",
            (native_file.id,),
        )
    with TestClient(create_app(fixture.task_service, TOKEN)) as client:
        page = api_page(client, fixture.task.id, native_file.id)
    proof.check(
        "failedCaptureManifestRetainsHistoryButCannotClaimVerified",
        "NATIVE_SNAPSHOT_A" in json.dumps(page) and page.get("evidenceStatus") != "verified"
        and all((item.get("evidence") or {}).get("integrityStatus") != "verified" for item in page["items"]),
        pageStatus=page.get("evidenceStatus"),
    )


def sqlite_bytes(path: Path) -> bytes:
    parts = []
    for candidate in (path, path.with_name(path.name + "-wal"), path.with_name(path.name + "-shm")):
        if candidate.is_file():
            parts.append(candidate.read_bytes())
    return b"".join(parts)


def run_manifest_resource_faults(proof: Proof, root: Path) -> None:
    """Corrupt SQLite counts/spans must fail before unbounded work occurs."""
    cases = {
        "spanHuge": ("evidence_versions", "source_byte_end", 10**12),
        "spanNegative": ("evidence_versions", "source_byte_start", -1),
        "spanReversed": ("evidence_versions", "source_byte_end", 0),
        "spanWrongType": ("evidence_versions", "source_byte_end", "not-an-integer"),
        "resultCountHuge": ("result_files", "record_count", 10**9),
    }
    for name, (table, column, value) in cases.items():
        fixture = make_fixture(root / name, f"resource-{name}")
        native, _engine, _result, native_file, engine_file = capture_same_type(fixture)
        write_jsonl(native, [record("native-B", RAW_MUTATION)])
        with sqlite3.connect(fixture.database) as connection:
            connection.execute(
                f"UPDATE {table} SET {column}=? WHERE {'id' if table == 'result_files' else 'dataset_id'}=?",
                (value, native_file.id),
            )
        ranges: list[int] = []
        reads: list[int] = []
        original_reader = fixture.results.registry.read_locator

        def bounded_range(*args):
            generated = range(*args)
            ranges.append(len(generated))
            if len(generated) > 10_000:
                raise AssertionError("corrupt metadata requested an unbounded ordinal walk")
            return generated

        def bounded_read(path, byte_start, byte_end):
            if path == native:
                reads.append(1)
                # The tripwire protects the verifier process; the required
                # production result is zero calls, not catching this guard.
                raise AssertionError("corrupt native span reached the source reader")
            return original_reader(path, byte_start, byte_end)

        originals = {module: module.__dict__.get("range") for module in (evidence_repository_module, evidence_read_module)}
        fixture.results.registry.read_locator = bounded_read
        for module in originals:
            module.range = bounded_range
        page: dict[str, Any] = {}
        summary: dict[str, Any] = {}
        sibling: dict[str, Any] = {}
        exported = ""
        error = None
        try:
            with TestClient(create_app(fixture.task_service, TOKEN)) as client:
                page = api_page(client, fixture.task.id, native_file.id)
                summary = api_summary(client, fixture.task.id)
                sibling = api_page(client, fixture.task.id, engine_file.id)
                export = client.post(
                    f"/api/tasks/{fixture.task.id}/results/{native_file.id}/export",
                    headers=AUTH, json={"format": "jsonl"},
                )
                if export.status_code == 200:
                    exported = Path(export.json()["path"]).read_text(encoding="utf-8")
                else:
                    error = "export-status"
        except Exception as exc:
            error = type(exc).__name__
        finally:
            fixture.results.registry.read_locator = original_reader
            for module, original in originals.items():
                if original is None:
                    del module.range
                else:
                    module.range = original
        dataset = next((item for item in summary.get("datasets", []) if item["id"] == native_file.id), {})
        state_ok = (
            page.get("evidenceStatus") in {"unverifiable", "verification_required"}
            and dataset.get("evidenceStatus") in {"unverifiable", "verification_required"}
            if name == "spanHuge" else page.get("evidenceStatus") == "unverifiable"
            and page.get("evidenceErrorCode") == "EVIDENCE_METADATA_CORRUPT"
            and dataset.get("evidenceErrorCode") == "EVIDENCE_METADATA_CORRUPT"
        )
        proof.check(
            f"manifestResourceFault_{name}_FailsClosedBeforeSourceOrUnboundedWalk",
            error is None and state_ok
            and not reads and max(ranges, default=0) <= 10_000
            and RAW_MUTATION not in json.dumps(page) + exported
            and "ENGINE_SNAPSHOT_A" not in exported
            and sibling.get("evidenceStatus") == "verified",
            exception=error, pageStatus=page.get("evidenceStatus"), pageError=page.get("evidenceErrorCode"),
            sourceReadCalls=len(reads), largestOrdinalWalk=max(ranges, default=0),
            siblingStatus=sibling.get("evidenceStatus"),
        )


def run_existing_locator_repair(proof: Proof, root: Path) -> None:
    """Repair an authentic v15 database with an old writer's real WAL pages."""
    fixture = make_fixture(root, "locator-repair")
    native, _engine, _result, native_file, engine_file = capture_same_type(fixture)
    unsafe = native.parent / "search_contents_auth=Bearer_SECRET_LOCATOR_123_access_token=SECRET_LOCATOR_456_sig=SECRET_LOCATOR_789.jsonl"
    write_jsonl(unsafe, [record("external-secret-file", "UNCHANGED_EXTERNAL_SOURCE")])
    immutable_before = fixture.results.evidence_repository.list_versions(native_file.id)[0]
    old_writer = sqlite3.connect(fixture.database)
    try:
        old_writer.execute("PRAGMA journal_mode=WAL")
        old_writer.execute("PRAGMA secure_delete=OFF")
        for table, column in (("result_files", "path"), ("evidence_captures", "source_locator"),
                              ("evidence_verifications", "current_source_locator")):
            key = "id" if table == "result_files" else "dataset_id" if table == "evidence_captures" else "evidence_version_id"
            identity = immutable_before.evidence_version_id if table == "evidence_verifications" else native_file.id
            old_writer.execute(f"UPDATE {table} SET {column}=? WHERE {key}=?", (str(unsafe), identity))
        old_writer.commit()
        before_hits = sum(sqlite_bytes(fixture.database).count(sentinel.encode("utf-8")) for sentinel in LOCATOR_SENTINELS)
        migrate(fixture.database)
        first_repair = sqlite_bytes(fixture.database)
        migrate(fixture.database)
        second_repair = sqlite_bytes(fixture.database)
    finally:
        old_writer.close()
    repository = SQLiteTaskRepository(fixture.database)
    results = ResultService(SQLiteResultRepository(fixture.database), repository, fixture.engine_root, root / "data")
    tasks = TaskService(repository, IdleEngine(), root / "data", result_service=results)
    with TestClient(create_app(tasks, TOKEN)) as client:
        summary = api_summary(client, fixture.task.id)
        page = api_page(client, fixture.task.id, native_file.id)
        sibling = api_page(client, fixture.task.id, engine_file.id)
        export = client.post(
            f"/api/tasks/{fixture.task.id}/results/{native_file.id}/export", headers=AUTH, json={"format": "jsonl"}
        )
        if export.status_code != 200:
            raise RuntimeError("repaired locator safe-snapshot export failed")
        export_text = export.text + Path(export.json()["path"]).read_text(encoding="utf-8")
        logs = client.get(f"/api/tasks/{fixture.task.id}/logs", headers=AUTH).text
    immutable_after = results.evidence_repository.list_versions(native_file.id)[0]
    after = sqlite_bytes(fixture.database) + json.dumps({"summary": summary, "page": page}).encode("utf-8") + (export_text + logs).encode("utf-8")
    hits = sum(after.count(sentinel.encode("utf-8")) for sentinel in LOCATOR_SENTINELS)
    proof.check(
        "existingV15LocatorRepairRemovesSqliteAndWalSecretsIdempotently",
        before_hits > 0 and not any(sentinel.encode("utf-8") in first_repair + second_repair for sentinel in LOCATOR_SENTINELS)
        and hits == 0 and immutable_after == immutable_before and unsafe.is_file()
        and "UNCHANGED_EXTERNAL_SOURCE" in unsafe.read_text(encoding="utf-8")
        and page.get("evidenceStatus") == "unverifiable" and page.get("evidenceErrorCode") == "EVIDENCE_LOCATOR_UNSAFE"
        and "NATIVE_SNAPSHOT_A" in export_text and sibling.get("evidenceStatus") == "verified",
        preRepairSecretHits=before_hits, postRepairSecretHits=hits,
        pageStatus=page.get("evidenceStatus"), pageError=page.get("evidenceErrorCode"),
        historicalVersionUnchanged=immutable_after == immutable_before, externalSourcePreserved=unsafe.is_file(),
    )


def run_pinned_wal_locator_repair(proof: Proof, root: Path) -> None:
    """A pinned old WAL snapshot must prevent a false cleanup claim."""
    fixture = make_fixture(root, "locator-pinned-wal")
    native, _engine, _result, native_file, _engine_file = capture_same_type(fixture)
    old_locator = str(native.parent / "search_contents_auth=Bearer_SECRET_LOCATOR_123.jsonl")
    writer = sqlite3.connect(fixture.database)
    reader = sqlite3.connect(fixture.database)
    before_version = fixture.results.evidence_repository.list_versions(native_file.id)[0]
    failure = None
    safe_message = False
    first_hits = 0
    try:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("PRAGMA secure_delete=OFF")
        writer.execute("UPDATE result_files SET path=? WHERE id=?", (old_locator, native_file.id))
        writer.commit()
        reader.execute("BEGIN")
        reader.execute("SELECT path FROM result_files WHERE id=?", (native_file.id,)).fetchone()
        try:
            migrate(fixture.database)
        except Exception as exc:
            failure = type(exc).__name__
            safe_message = not any(sentinel in str(exc) for sentinel in LOCATOR_SENTINELS)
        first_hits = sum(sqlite_bytes(fixture.database).count(sentinel.encode()) for sentinel in LOCATOR_SENTINELS)
        reader.rollback()
        reader.close()
        migrate(fixture.database)
        migrate(fixture.database)
        final_bytes = sqlite_bytes(fixture.database)
        final_hits = sum(final_bytes.count(sentinel.encode()) for sentinel in LOCATOR_SENTINELS)
        after_version = fixture.results.evidence_repository.list_versions(native_file.id)[0]
    finally:
        reader.close()
        writer.close()
    proof.check(
        "pinnedWalLocatorRepairFailsSafelyThenRetriesWithoutSecretBytes",
        failure == "RuntimeError" and safe_message and first_hits > 0 and final_hits == 0
        and before_version == after_version,
        firstAttemptException=failure, safeFailureMessage=safe_message,
        pinnedWalSecretHits=first_hits, finalSecretHits=final_hits,
        historicalVersionUnchanged=before_version == after_version,
    )


def run_locator_surface_scan(proof: Proof, root: Path, *, syntax: str = "plain") -> None:
    fixture = make_fixture(root, f"locator-{syntax}")
    # All sentinels occur in a real, legal source filename.  Current source
    # verification runs during the API read, covering capture + verification
    # locator persistence rather than only ResultFile discovery.
    name = {
        "plain": "search_contents_auth=Bearer_SECRET_LOCATOR_123_access_token=SECRET_LOCATOR_456_sig=SECRET_LOCATOR_789.jsonl",
        "brackets": "search_contents_auth[]=SECRET_LOCATOR_123_my_token[]=SECRET_LOCATOR_456_access_token[]=SECRET_LOCATOR_789.jsonl",
        "quoted": "search_contents_'auth'=SECRET_LOCATOR_123_'my_token'=SECRET_LOCATOR_456_'access_token'=SECRET_LOCATOR_789.jsonl",
    }[syntax]
    native, _engine, result, _native_file, engine_file = capture_same_type(fixture, native_name=name)
    app = create_app(fixture.task_service, TOKEN)
    model = EchoModel()
    with TestClient(app) as client:
        result_json = api_summary(client, fixture.task.id)
        pages = [api_page(client, fixture.task.id, item.id) for item in result.files]
        export = client.post(
            f"/api/tasks/{fixture.task.id}/results/{engine_file.id}/export",
            headers=AUTH, json={"format": "jsonl"},
        )
        if export.status_code != 200:
            raise RuntimeError("export endpoint did not return 200")
        export_json = export.text + Path(export.json()["path"]).read_text(encoding="utf-8")
        logs = client.get(f"/api/tasks/{fixture.task.id}/logs", headers=AUTH)
        if logs.status_code != 200:
            raise RuntimeError("logs endpoint did not return 200")
        logs_json = logs.text
    analysis = asyncio.run(AnalysisService(model, fixture.results).analyze(AnalysisRequest(
        taskId=fixture.task.id, datasetId=engine_file.id, analysisGoal="check captured record",
    )))
    surfaces = {
        "sqlite": sqlite_bytes(fixture.database).decode("utf-8", errors="replace"),
        "api": json.dumps({"result": result_json, "pages": pages}, ensure_ascii=False),
        "export": export_json,
        "logs": logs_json,
        "analysis": json.dumps(analysis.model_dump(by_alias=True), ensure_ascii=False) + "\n".join(model.requests),
    }
    counts = {surface: sum(text.count(sentinel) for sentinel in LOCATOR_SENTINELS) for surface, text in surfaces.items()}
    proof.surfaces[f"locator_{syntax}"] = counts
    proof.check(
        f"secretBearingLocator_{syntax}_NeverPersistsOrLeaks",
        all(count == 0 for count in counts.values()), **counts,
    )


def run_locator_restart_and_scope(proof: Proof, root: Path) -> None:
    fixture = make_fixture(root, "locator-restart")
    native, engine, result, native_file, engine_file = capture_same_type(
        fixture, native_name="search_contents_中文_🙂.jsonl"
    )
    # Exercise relative Windows paths at the actual repository write boundary
    # before reconstructing every service from SQLite.
    result.files = [replace(item, path=item.path.relative_to(REPOSITORY)) for item in result.files]
    fixture.results.repository.save(result)
    repository = SQLiteTaskRepository(fixture.database)
    results = ResultService(SQLiteResultRepository(fixture.database), repository, fixture.engine_root, root / "data")
    tasks = TaskService(repository, IdleEngine(), root / "data", result_service=results)
    reloaded = results.repository.get_for_task(fixture.task.id)
    with TestClient(create_app(tasks, TOKEN)) as client:
        native_page = api_page(client, fixture.task.id, native_file.id)
        engine_page = api_page(client, fixture.task.id, engine_file.id)
    with sqlite3.connect(fixture.database) as connection:
        persisted = [item[0] for item in connection.execute("SELECT path FROM result_files")]
        locators = [item[0] for item in connection.execute("SELECT source_locator FROM evidence_captures")]
        locators.extend(item[0] for item in connection.execute("SELECT current_source_locator FROM evidence_verifications"))
    proof.check(
        "normalUnicodeRelativeWindowsLocatorsSurviveRestartWithSameTypeIsolation",
        native_page.get("evidenceStatus") == "verified" and engine_page.get("evidenceStatus") == "verified"
        and "NATIVE_SNAPSHOT_A" in json.dumps(native_page) and "ENGINE_SNAPSHOT_A" not in json.dumps(native_page)
        and "ENGINE_SNAPSHOT_A" in json.dumps(engine_page) and "NATIVE_SNAPSHOT_A" not in json.dumps(engine_page)
        and all(value.replace("\\", "/").startswith("locator-v1/") for value in persisted + locators if value)
        and {results._indexed_path(item) for item in reloaded.files} == {native, engine},
        nativeStatus=native_page.get("evidenceStatus"), engineStatus=engine_page.get("evidenceStatus"),
        persistedPaths=len(persisted), observedLocators=len(locators), platform=sys.platform,
    )
    # A syntactically valid locator for an unowned parent must not grant
    # filesystem access, even when its leaf is an ordinary Unicode filename.
    with sqlite3.connect(fixture.database) as connection:
        connection.execute(
            "UPDATE result_files SET path=? WHERE id=?",
            (f"locator-v1/{'0' * 64}/{native.name}", native_file.id),
        )
    with TestClient(create_app(tasks, TOKEN)) as client:
        blocked = api_page(client, fixture.task.id, native_file.id)
        sibling = api_page(client, fixture.task.id, engine_file.id)
    proof.check(
        "opaqueLocatorCannotCrossOwnedDirectoryAfterRestart",
        blocked.get("evidenceStatus") != "verified" and "NATIVE_SNAPSHOT_A" in json.dumps(blocked)
        and sibling.get("evidenceStatus") == "verified",
        blockedStatus=blocked.get("evidenceStatus"), siblingStatus=sibling.get("evidenceStatus"),
    )


class ReusableSseHarness:
    """Reuse the real adapter and transport across every split boundary.

    Each assertion still crosses the full ModelAdapter SSE parser/redactor;
    only setup is shared.  This removes hundreds of AsyncClient/transport
    constructions without reducing the exhaustive split matrix.
    """

    def __init__(self) -> None:
        self.chunks: list[str] = []

        async def handler(_request: httpx.Request) -> httpx.Response:
            events = [
                {"choices": [{
                    "delta": {"content": text},
                    "finish_reason": "stop" if index == len(self.chunks) - 1 else None,
                }]}
                for index, text in enumerate(self.chunks)
            ]
            return httpx.Response(
                200,
                content="".join(f"data: {json.dumps(event)}\n\n" for event in events) + "data: [DONE]\n\n",
                headers={"content-type": "text/event-stream"},
            )

        self.adapter = ModelAdapter(
            ModelConfig(provider="openai", model="n09-rf-e2e", api_key="configured-secret"),
            httpx.MockTransport(handler),
        )
        self.request = ModelRequest(messages=[ModelMessage(role="user", content="stream")])

    async def streamed_text(self, chunks: list[str]) -> str:
        self.chunks = chunks
        return "".join([chunk.text async for chunk in self.adapter.stream(self.request)])


def run_sse_split_matrix(proof: Proof) -> None:
    sensitive = (
        f"my_token = {SSE_SECRET} done",
        f"auth_token: {SSE_SECRET} done",
        f"Authorization: Bearer {SSE_SECRET}\nnext",
    )

    async def scenario() -> tuple[bool, bool]:
        harness = ReusableSseHarness()
        protected = True
        for value in sensitive:
            for split in range(1, len(value)):
                # Do not short-circuit: every split must actually execute,
                # even after an early red baseline failure.
                output = await harness.streamed_text([value[:split], value[split:]])
                protected = protected and SSE_SECRET not in output
            output = await harness.streamed_text(list(value))
            protected = protected and SSE_SECRET not in output
        benign = "authorizationStatus=allowed signatureCount=7 tokenCount=8 keyCount=9 monkey=banana keyboard=mechanical"
        benign_output = await harness.streamed_text(list(benign))
        return protected, all(item in benign_output for item in (
            "authorizationStatus=allowed", "signatureCount=7", "tokenCount=8", "keyCount=9",
            "monkey=banana", "keyboard=mechanical",
        ))

    protected, benign = asyncio.run(scenario())
    proof.check("sseCredentialSplitMatrixRedactsMyTokenAndPeers", protected)
    proof.check("sseBenignSemanticKeysRemainVisible", benign)


def run_identity_boundary(proof: Proof) -> None:
    """RF-FINAL-04: exact identity and actual bounded UTF-8 encoding work."""
    exact_ids = (
        "A", " A", "A ", "\tA\n", "中文", "🙂", "Å", "A\u030A",
        "#occ:crafted", "~dup:crafted", "internal:crafted",
    )
    exact = {source_identity_key("xhs", "contents", value) for value in exact_ids}
    near = "n" * (MAX_IDENTITY_INPUT_BYTES - 1)
    at = "n" * MAX_IDENTITY_INPUT_BYTES
    over_a = "n" * (MAX_IDENTITY_INPUT_BYTES + 257) + "A"
    over_b = "n" * (MAX_IDENTITY_INPUT_BYTES + 257) + "B"
    boundary_ids = (near, at, over_a, over_b, "汉" * 21845, "汉" * 21846, "🙂" * 16384, "🙂" * 16385)

    def historical_digest(value: str) -> str:
        encoded = value.encode("utf-8")
        domain = (["platform-record", "xhs", "contents", value] if len(encoded) <= MAX_IDENTITY_INPUT_BYTES
                  else ["platform-record-hashed", "xhs", "contents", sha256(encoded).hexdigest(), len(encoded)])
        canonical = json.dumps(domain, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return sha256(canonical.encode("utf-8")).hexdigest()

    class EncodingProbe(str):
        def __new__(cls, value: str):
            instance = super().__new__(cls, value)
            instance.encode_lengths: list[int] = []
            instance.access_spans: list[int] = []
            return instance

        def encode(self, *args, **kwargs):
            self.encode_lengths.append(len(self))
            return super().encode(*args, **kwargs)

        def __getitem__(self, item):
            if isinstance(item, slice):
                start, stop, step = item.indices(len(self))
                self.access_spans.append(len(range(start, stop, step)))
            else:
                self.access_spans.append(1)
            return super().__getitem__(item)

    probe = EncodingProbe("汉" * (MAX_IDENTITY_INPUT_BYTES + 11))
    source_identity_key("xhs", "contents", probe)
    largest_encode = max(probe.encode_lengths, default=0)
    largest_span = max(probe.access_spans, default=0)
    proof.check(
        "identityPreservesExactInputAcross64KiBBoundaryAndStreamsOversizeHash",
        len(exact) == len(exact_ids)
        and len({source_identity_key("xhs", "contents", value) for value in boundary_ids}) == len(boundary_ids)
        and all(source_identity_key("xhs", "contents", value) == historical_digest(value) for value in boundary_ids)
        # A correct incremental implementation may use codecs directly and
        # thus never call this subclass's .encode().  It must nevertheless
        # access the original value in strictly smaller spans.  The current
        # implementation fails both limbs by full-encoding the probe twice.
        and bool(probe.access_spans)
        and largest_span < len(probe)
        and all(length < len(probe) for length in probe.encode_lengths),
        encodingCalls=len(probe.encode_lengths), largestEncodedChars=largest_encode,
        accessedSpans=len(probe.access_spans), largestAccessedSpan=largest_span,
        inputChars=len(probe), thresholdBytes=MAX_IDENTITY_INPUT_BYTES,
    )


def run_engine_metadata_bounds(proof: Proof, root: Path) -> None:
    """Each budget must reject safely; normal metadata must still capture.

    Separate dimensions ensure a wide Mapping cannot consume the total-byte
    budget before the Sequence/depth/string boundaries are actually visited.
    Every persistence attempt crosses the real optional-engine writer, real
    capture, SQLite, and the API; work probes never allocate a million items.
    """
    policy = SafePolicy()

    class MillionSequence(Sequence):
        def __init__(self) -> None:
            self.accesses = 0

        def __len__(self) -> int:
            raise AssertionError("serializer must not ask a custom Sequence for length")

        def __getitem__(self, index: int) -> int:
            self.accesses += 1
            if self.accesses > policy.max_sequence_items + 1:
                raise AssertionError("sequence budget exceeded")
            if index >= 1_000_000:
                raise IndexError(index)
            return index

    class MillionMapping(Mapping):
        def __init__(self) -> None:
            self.item_pulls = 0

        def __len__(self) -> int:
            raise AssertionError("serializer must not ask a custom Mapping for length")

        def __iter__(self):
            raise AssertionError("serializer must iterate items directly")

        def __getitem__(self, key: str) -> Any:
            return "BV1Q541167Qg" if key == "id" else 1

        def items(self):
            for index in range(1_000_000):
                self.item_pulls += 1
                if self.item_pulls > policy.max_mapping_items + 1:
                    raise AssertionError("mapping budget exceeded")
                yield ("id", "BV1Q541167Qg") if index == 0 else (f"k{index}", 1)

    class LargeString(str):
        def __new__(cls):
            instance = super().__new__(cls, "汉" * 100_000)
            instance.spans: list[int] = []
            instance.full_encodes = 0
            return instance

        def encode(self, *args, **kwargs):
            self.full_encodes += 1
            raise AssertionError("external metadata string must not be encoded whole")

        def __getitem__(self, item):
            if isinstance(item, slice):
                start, stop, step = item.indices(len(self))
                span = len(range(start, stop, step))
                self.spans.append(span)
                if span > policy.max_string_bytes + 1:
                    raise AssertionError("external metadata string prefix exceeded budget")
            return super().__getitem__(item)

    mapping, sequence, large = MillionMapping(), MillionSequence(), LargeString()
    deep: dict[str, Any] = {}
    nested = deep
    for _ in range(40):
        child: dict[str, Any] = {}
        nested["deep"] = child
        nested = child
    cases = {
        "mapping": mapping,
        "sequence": {"id": "BV1Q541167Qg", "sequence": sequence, "my_token": ENGINE_METADATA_SECRET},
        "depth": {"id": "BV1Q541167Qg", "nested": deep, "my_token": ENGINE_METADATA_SECRET},
        "string": {"id": "BV1Q541167Qg", "description": large, "my_token": ENGINE_METADATA_SECRET},
        "nodes": {"id": "BV1Q541167Qg", "nodes": {f"k{i}": [{} for _ in range(8)] for i in range(500)}},
        "totalBytes": {"id": "BV1Q541167Qg", **{f"k{i}": "x" * 3000 for i in range(16)}},
    }

    def write_metadata(fixture: Fixture, metadata: Any):
        config = CrawlerRequest(platform="xhs", crawlerType="search", input="engine-metadata", saveOption="jsonl")
        process = SimpleNamespace(stdout_buffer=[LogLine(datetime.now(timezone.utc), "stdout", "{}")])
        adapter = YtDlpAdapter(ProcessManager(), YT_DLP_PACKAGES[0], root / "optional-engine")
        run = _YtDlpRun("metadata-run", process, config, fixture.task.output_directory, RunStatus.RUNNING)
        # Preserve the staticmethod descriptor, not its unwrapped function.
        original = YtDlpAdapter.__dict__["_metadata"]
        error = None
        try:
            YtDlpAdapter._metadata = staticmethod(lambda _stdout: metadata)
            adapter._write_output(run)
        except Exception as exc:
            error = type(exc).__name__
        finally:
            YtDlpAdapter._metadata = original
        return run, error

    for name, metadata in cases.items():
        fixture = make_fixture(root / name, f"engine-metadata-{name}")
        fixture.results.begin_capture(fixture.task)
        run, error = write_metadata(fixture, metadata)
        output = fixture.task.output_directory / "engine-output" / "records.jsonl"
        captured = fixture.results.finish_capture(fixture.task)
        with TestClient(create_app(fixture.task_service, TOKEN)) as client:
            summary = api_summary(client, fixture.task.id)
        surface = sqlite_bytes(fixture.database).decode("utf-8", errors="replace") + json.dumps(summary)
        work_ok = (mapping.item_pulls == policy.max_mapping_items + 1 if name == "mapping"
                   else sequence.accesses == policy.max_sequence_items + 1 if name == "sequence"
                   else bool(large.spans) and max(large.spans) <= policy.max_string_bytes + 1 and large.full_encodes == 0
                   if name == "string" else True)
        proof.check(
            f"externalEngineMetadata_{name}_RejectsBeforeDurableOutput",
            error == "ValueError" and work_ok and not output.exists() and not run.output_written
            and not captured.files and not summary["datasets"] and ENGINE_METADATA_SECRET not in surface,
            writerException=error, outputWritten=run.output_written, discoveredFiles=len(captured.files),
            mappingPulls=mapping.item_pulls if name == "mapping" else 0,
            sequenceAccesses=sequence.accesses if name == "sequence" else 0,
            stringAccessedSpans=len(large.spans) if name == "string" else 0,
            largestStringSpan=max(large.spans, default=0) if name == "string" else 0,
            policy={"depth": policy.max_depth, "nodes": policy.max_nodes, "mapping": policy.max_mapping_items,
                    "sequence": policy.max_sequence_items, "stringBytes": policy.max_string_bytes,
                    "totalBytes": policy.max_total_bytes},
        )

    fixture = make_fixture(root / "normal", "engine-metadata-normal")
    fixture.results.begin_capture(fixture.task)
    metadata = {
        "id": "BV1Q541167Qg", "title": "中文 optional engine", "description": "complete metadata",
        "webpage_url": "https://example.test/video", "my_token": ENGINE_METADATA_SECRET,
        "details": [{"auth_token": ENGINE_METADATA_SECRET, "tokenCount": 9, "signatureCount": 7}],
    }
    run, error = write_metadata(fixture, metadata)
    output = fixture.task.output_directory / "engine-output" / "records.jsonl"
    output_bytes = output.read_bytes() if output.exists() else b""
    output_text = output_bytes.decode("utf-8", errors="replace")
    captured = fixture.results.finish_capture(fixture.task)
    if not captured.files:
        proof.check("externalEngineNormalMetadataCapturesAsVerifiedWithoutSecretLeak", False, writerException=error)
        return
    engine_file = next(item for item in captured.files if item.path.name == "records.jsonl")
    with TestClient(create_app(fixture.task_service, TOKEN)) as client:
        page = api_page(client, fixture.task.id, engine_file.id)
        exported = client.post(
            f"/api/tasks/{fixture.task.id}/results/{engine_file.id}/export", headers=AUTH, json={"format": "jsonl"}
        )
        if exported.status_code != 200:
            raise RuntimeError("engine metadata export endpoint did not return 200")
        export_text = exported.text + Path(exported.json()["path"]).read_text(encoding="utf-8")
    model = EchoModel()
    analysis = asyncio.run(AnalysisService(model, fixture.results).analyze(AnalysisRequest(
        taskId=fixture.task.id, datasetId=engine_file.id, analysisGoal="complete safe engine output"
    )))
    surfaces = {
        "engineOutput": output_text, "sqlite": sqlite_bytes(fixture.database).decode("utf-8", errors="replace"),
        "api": json.dumps(page, ensure_ascii=False), "export": export_text,
        "analysis": json.dumps(analysis.model_dump(by_alias=True)) + "\n".join(model.requests),
    }
    counts = {surface: text.count(ENGINE_METADATA_SECRET) for surface, text in surfaces.items()}
    proof.surfaces["engineMetadata"] = counts
    proof.check(
        "externalEngineNormalMetadataCapturesAsVerifiedWithoutSecretLeak",
        error is None and run.output_written and 0 < len(output_bytes) <= 64 * 1024
        and page.get("evidenceStatus") == "verified"
        and all(count == 0 for count in counts.values())
        and '"tokenCount": 9' in output_text and '"signatureCount": 7' in output_text,
        writerException=error, outputBytes=len(output_bytes), pageStatus=page.get("evidenceStatus"), **counts,
    )


def run(proof: Proof) -> None:
    # The desktop sandbox does not grant Python write access to its default
    # user temp directory.  Keep an ephemeral, automatically removed test
    # root under the checked-out workspace instead; it is not an artifact.
    with TemporaryDirectory(prefix=".n09-rf-final-e2e-", dir=REPOSITORY) as temporary:
        root = Path(temporary)
        for name, operation in (
            ("isolationHarness", lambda: run_isolation_and_no_raw_fallback(proof, root / "isolation")),
            ("manifestHarness", lambda: run_manifest_fault_matrix(proof, root / "manifest")),
            ("manifestResourceHarness", lambda: run_manifest_resource_faults(proof, root / "manifest-resources")),
            ("locatorHarness", lambda: run_locator_surface_scan(proof, root / "locator")),
            ("locatorBracketHarness", lambda: run_locator_surface_scan(proof, root / "locator-brackets", syntax="brackets")),
            ("locatorQuotedHarness", lambda: run_locator_surface_scan(proof, root / "locator-quoted", syntax="quoted")),
            ("locatorRestartHarness", lambda: run_locator_restart_and_scope(proof, root / "locator-restart")),
            ("locatorRepairHarness", lambda: run_existing_locator_repair(proof, root / "locator-repair")),
            ("pinnedWalRepairHarness", lambda: run_pinned_wal_locator_repair(proof, root / "pinned-wal-repair")),
            ("sseHarness", lambda: run_sse_split_matrix(proof)),
            ("identityHarness", lambda: run_identity_boundary(proof)),
            ("engineMetadataHarness", lambda: run_engine_metadata_bounds(proof, root / "engine-metadata")),
        ):
            started = time.perf_counter()
            try:
                operation()
            except Exception as exc:
                # Never serialize exception text: it could contain a source
                # locator.  The class is enough to distinguish setup failure.
                proof.check(name, False, exception=type(exc).__name__)
            finally:
                proof.durations[name] = round(time.perf_counter() - started, 3)
        # sqlite3 context managers commit but do not necessarily close their
        # connection until collection on Windows.  Collect before temporary
        # workspace cleanup so this harness leaves no default artifact.
        gc.collect()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifact", type=Path, help="explicit JSON proof output path")
    args = parser.parse_args()
    selector_policy = getattr(asyncio, "WindowsSelectorEventLoopPolicy", None)
    if selector_policy is not None and sys.platform == "win32":
        # Some desktop sandbox hosts deny the Proactor loop's socketpair used
        # by TestClient's lifespan portal.  The selector policy keeps the
        # same real FastAPI API request path without a host-specific hang.
        asyncio.set_event_loop_policy(selector_policy())
    proof = Proof()
    run(proof)
    report = proof.report()
    if args.artifact is not None:
        target = args.artifact.resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        report["artifact"] = str(target)
    print(json.dumps(report, ensure_ascii=False))
    return 0 if proof.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
