"""Repeatable N09 versioned-evidence proof using existing runtime services.

Run from the repository root: uv run python scripts/n09_e2e.py

Uses real ResultService / EvidenceRepository / SQLite / migrations with
synthetic local task and result records. No real platform, provider, engine
or installed-app claim. The artifact schema carries provenance fields from
the start (R-N08-10 lesson); that debt itself remains OPEN for the N08
artifact schema, which this script does not modify.
"""
from __future__ import annotations

import gc
import json
import subprocess
import sys
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

REPOSITORY = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPOSITORY))

from backend.contract import CrawlerRequest
from backend.evidence import EvidenceIntegrityStatus
from backend.evidence_repository import SQLiteEvidenceRepository
from backend.result_repository import SQLiteResultRepository
from backend.result_service import ResultService
from backend.task import CrawlerTask, TaskStatus, utc_now
from backend.task_repository import SQLiteTaskRepository


def make_task(repository, tmp_path, task_id, platform="xhs", engine_id=None, engine_version=None):
    now = utc_now()
    task = CrawlerTask(
        task_id, platform, "search", task_id,
        CrawlerRequest(platform=platform, crawlerType="search", input="synthetic", saveOption="jsonl")
        .model_dump(by_alias=True),
        TaskStatus.COMPLETED, now, now, tmp_path / "data" / "tasks" / task_id,
        finished_at=now, engine_id=engine_id, engine_version=engine_version,
    )
    (task.output_directory / "logs").mkdir(parents=True)
    repository.create(task)
    return task


def record(value):
    return {"note_id": value, "title": f"Title {value}", "desc": f"Body {value}"}


def capture(service, task, records, path):
    service.begin_capture(task)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(item) + "\n" for item in records), encoding="utf-8")
    return service.finish_capture(task)


def git_info():
    def run(*arguments):
        return subprocess.run(
            ["git", *arguments], cwd=REPOSITORY, capture_output=True, text=True
        ).stdout.strip()
    return run("rev-parse", "HEAD"), run("branch", "--show-current")


def main():
    started_at = datetime.now(timezone.utc)
    git_commit, branch = git_info()
    artifact_root = REPOSITORY / "data" / "n09-e2e" / (
        started_at.strftime("%Y%m%dT%H%M%SZ") + "-" + uuid4().hex[:8]
    )
    artifact_root.mkdir(parents=True)
    evidence = {
        "artifactSchema": "n09-e2e/1",
        "scope": "local ResultService/EvidenceRepository/SQLite/migration; synthetic records and engines",
        "startedAt": started_at.isoformat(),
        "finishedAt": None,
        "gitCommit": git_commit,
        "branch": branch,
        "platform": sys.platform,
        "command": "uv run python scripts/n09_e2e.py",
        "pythonVersion": sys.version.split()[0],
        "databaseSchemaVersion": None,
        "checks": {},
        "automatedPass": False,
        "cleanup": None,
    }
    temporary_removed = False

    def check(name, value):
        evidence["checks"][name] = bool(value)
        assert value, name

    try:
        with TemporaryDirectory(prefix="n09-proof-") as temporary, ExitStack() as cleanup:
            cleanup.callback(gc.collect)
            root = Path(temporary)
            repository = SQLiteTaskRepository(root / "app.db")
            engine_root = root / "engine"
            engine_root.mkdir()
            evidence_repository = SQLiteEvidenceRepository(repository.path)
            service = ResultService(
                SQLiteResultRepository(repository.path), repository, engine_root, root / "data",
                evidence_repository=evidence_repository,
            )
            evidence["databaseSchemaVersion"] = repository.SCHEMA_VERSION

            # fresh DB -> task A -> capture evidence A -> verify A
            task_a = make_task(repository, root, "task-n09-a", engine_id="engine-a", engine_version="1.0")
            path_a = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-01.jsonl"
            result_a = capture(service, task_a, [record("A"), record("B")], path_a)
            rows_a = evidence_repository.list_for_dataset(task_a.id, "contents")
            check("fresh_capture_creates_versions", len(rows_a) == 2)
            check("capture_carries_engine_provenance", rows_a[0].engine_id == "engine-a" and rows_a[0].engine_version == "1.0")
            check("capture_initial_status_verified", all(
                row.integrity_status == EvidenceIntegrityStatus.VERIFIED.value for row in rows_a
            ))
            first_snapshots = {row.evidence_version_id: row.snapshot() for row in rows_a}
            page, total = service.get_records(task_a.id, result_a.files[0].id)
            check("preview_reads_verified_evidence", total == 2 and all(
                item.evidence.integrity_status == EvidenceIntegrityStatus.VERIFIED.value for item in page
            ))

            # append -> old range remains verified
            path_a.write_text("".join(json.dumps(record(v)) + "\n" for v in ("A", "B", "C", "D")), encoding="utf-8")
            page, total = service.get_records(task_a.id, result_a.files[0].id)
            check("append_keeps_old_range_verified", total == 2 and all(
                item.evidence.integrity_status == EvidenceIntegrityStatus.VERIFIED.value for item in page
            ) and len(evidence_repository.list_for_dataset(task_a.id, "contents")) == 2)

            # replace + reorder -> changed, snapshot still original
            path_a.write_text("".join(json.dumps(record(v)) + "\n" for v in ("B", "C", "A", "D")), encoding="utf-8")
            page, total = service.get_records(task_a.id, result_a.files[0].id)
            check("mutation_flags_affected_records", (
                total == 2
                and page[0].evidence.integrity_status == EvidenceIntegrityStatus.CHANGED.value
                and page[1].evidence.integrity_status == EvidenceIntegrityStatus.CHANGED.value
            ))
            stored_a = {row.evidence_version_id: row for row in evidence_repository.list_for_dataset(task_a.id, "contents")}
            check("snapshots_survive_source_mutation", all(
                stored_a[version_id].snapshot() == snapshot
                for version_id, snapshot in first_snapshots.items()
            ))
            check("dataset_aggregate_is_changed", evidence_repository.dataset_status(task_a.id, "contents")[0] == EvidenceIntegrityStatus.CHANGED.value)

            # task B isolation: disjoint range in the shared daily file
            task_b = make_task(repository, root, "task-n09-b", engine_id="engine-b", engine_version="2.0")
            service.begin_capture(task_b)
            path_a.write_text("".join(json.dumps(record(v)) + "\n" for v in ("B", "C", "A", "D", "E", "F")), encoding="utf-8")
            result_b = service.finish_capture(task_b)
            rows_b = evidence_repository.list_for_dataset(task_b.id, "contents")
            check("task_b_captures_own_disjoint_range", (
                len(rows_b) == 2 and all(row.record_ordinal >= 4 for row in rows_b)
            ))
            page_b, total_b = service.get_records(task_b.id, result_b.files[0].id)
            check("task_b_reads_only_its_own_records", all(
                item.normalized["id"] in {"E", "F"} for item in page_b
            ))
            check("task_b_evidence_verified", all(
                item.evidence.integrity_status == EvidenceIntegrityStatus.VERIFIED.value for item in page_b
            ))
            check("task_isolation_does_not_touch_task_a", all(
                row.integrity_status == EvidenceIntegrityStatus.CHANGED.value
                for row in evidence_repository.list_for_dataset(task_a.id, "contents")
            ))

            # Engine A + Engine B same logical record: both provenances retained
            task_c = make_task(repository, root, "task-n09-engine-c", engine_id="engine-c", engine_version="3.0")
            task_d = make_task(repository, root, "task-n09-engine-d", engine_id="engine-d", engine_version="4.0")
            path_c = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-02.jsonl"
            path_d = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-03.jsonl"
            shared = record("shared-1")
            capture(service, task_c, [shared], path_c)
            capture(service, task_d, [shared], path_d)
            row_c = evidence_repository.list_for_dataset(task_c.id, "contents")[0]
            row_d = evidence_repository.list_for_dataset(task_d.id, "contents")[0]
            check("cross_engine_logical_identity_equal", row_c.evidence_id == row_d.evidence_id == "xhs:contents:shared-1")
            check("cross_engine_versions_both_retained", (
                row_c.evidence_version_id != row_d.evidence_version_id
                and row_c.engine_id == "engine-c" and row_d.engine_id == "engine-d"
            ))

            # legacy dataset (pre-N09): unverifiable, never verified
            legacy_repo = SQLiteTaskRepository(root / "legacy.db")
            legacy_service = ResultService(
                SQLiteResultRepository(legacy_repo.path), legacy_repo, engine_root, root / "data",
            )
            legacy_service.evidence_repository = None
            legacy_task = make_task(legacy_repo, root, "task-n09-legacy")
            legacy_path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-04.jsonl"
            legacy_result = capture(legacy_service, legacy_task, [record("L")], legacy_path)
            legacy_evidence = SQLiteEvidenceRepository(legacy_repo.path)
            check("legacy_is_unverifiable", (
                legacy_evidence.dataset_status(legacy_task.id, "contents")
                == (EvidenceIntegrityStatus.LEGACY_UNVERIFIABLE.value, 0)
            ))
            page_legacy, _ = legacy_service.get_records(legacy_task.id, legacy_result.files[0].id)
            check("legacy_records_carry_no_evidence_claim", page_legacy[0].evidence is None)

            # restart backend/repository: EvidenceVersion rows stay stable
            restarted_repository = SQLiteTaskRepository(repository.path)
            restarted_evidence = SQLiteEvidenceRepository(repository.path)
            restarted_service = ResultService(
                SQLiteResultRepository(repository.path), restarted_repository, engine_root, root / "data",
                evidence_repository=restarted_evidence,
            )
            restarted_rows = restarted_evidence.list_for_dataset(task_a.id, "contents")
            check("restart_keeps_versions_stable", {
                (row.evidence_version_id, row.evidence_id, row.snapshot()["content"])
                for row in restarted_rows
            } == {
                (row.evidence_version_id, row.evidence_id, row.snapshot()["content"])
                for row in stored_a.values()
            })
            result_files = restarted_service.repository.get_for_task(task_a.id).files
            page_r, _ = restarted_service.get_records(task_a.id, result_files[0].id)
            check("restart_reads_reports_changed_honestly", all(
                item.evidence.integrity_status == EvidenceIntegrityStatus.CHANGED.value for item in page_r
            ))
            check("schema_version_is_current", restarted_repository.SCHEMA_VERSION == 11)

            evidence["automatedPass"] = True
        temporary_removed = True
    except Exception as exc:
        evidence["automatedPass"] = False
        evidence["errorCode"] = "N09_PROOF_FAILED"
        evidence["failureType"] = type(exc).__name__
    finally:
        evidence["finishedAt"] = datetime.now(timezone.utc).isoformat()
        evidence["cleanup"] = {"temporaryDatabaseRemoved": bool(temporary_removed)}
        raw = json.dumps(evidence, ensure_ascii=False, indent=2)
        (artifact_root / "artifact.json").write_text(raw, encoding="utf-8")
        print(json.dumps({"artifact": str(artifact_root / "artifact.json"), "automatedPass": evidence["automatedPass"]}))
    return 0 if evidence["automatedPass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
