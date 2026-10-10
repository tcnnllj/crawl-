"""Repeatable N09 versioned-evidence proof using existing runtime services.

Run from the repository root: uv run python scripts/n09_e2e.py

Uses real ResultService / EvidenceRepository / SQLite / migrations with
synthetic local task and result records. No real platform, provider, engine
or installed-app claim. The artifact schema carries provenance fields from
the start (R-N08-10 lesson); that debt itself remains OPEN for the N08
artifact schema, which this script does not modify.

Remediation scope: every R04 failure mode (replacement / reorder / truncate
/ missing file / append) checks the full chain - current integrity, snapshot
content, Result projection content and dataset status - plus the second
review's failure modes: blank JSONL logical ordinals, malformed rollback,
failed re-capture authority, stale-summary invalidation, no raw fallback,
structured secret redaction, crafted duplicate identities and truly bounded
wide-dict traversal. A persisted-output secret scan (SQLite bytes and the
artifact itself must never contain the sentinel secrets) closes the run.
"""
from __future__ import annotations

import gc
import json
import sqlite3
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
from backend.evidence import (
    EVIDENCE_SANITIZE_BOUNDS,
    EvidenceIntegrityStatus,
    occurrence_identity,
    source_identity_key,
)
from backend.contract import sanitize_recursive_bounded
from backend.evidence_repository import SQLiteEvidenceRepository
from backend.result_repository import SQLiteResultRepository
from backend.result_service import ResultService
from backend.task import CrawlerTask, TaskStatus, utc_now
from backend.task_repository import SQLiteTaskRepository

SENTINELS = (
    "SECRET_API_KEY_123", "SECRET_ACCESS_TOKEN_456", "SECRET_SIG_789",
    "SECRET_BEARER_321",
)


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


def sentinel_record():
    return {
        "note_id": "sentinel",
        "title": "Sentinel record",
        "desc": "safe body",
        "modelApiKey": SENTINELS[0],
        "auth": f"Bearer {SENTINELS[3]}",
        "authorization": f"Basic {SENTINELS[3]}",
        "token": f"Token {SENTINELS[3]}",
        "sig": SENTINELS[2],
        "X-API-Key": SENTINELS[0],
        "headers_text": (
            f"Authorization: Bearer {SENTINELS[3]}"
            f"\nCookie: session={SENTINELS[1]}"
        ),
        "note_url": (
            f"https://example.test/note?auth={SENTINELS[1]}&sig={SENTINELS[2]}"
            f"#access_token={SENTINELS[1]}"
        ),
        "nested": {"deep": [{"refresh_token": SENTINELS[1]}]},
    }


def capture(service, task, records, path):
    service.begin_capture(task)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(item) + "\n" for item in records), encoding="utf-8")
    return service.finish_capture(task)


def dataset_id_for(service, task_id):
    """The v15 Evidence namespace is the persisted ResultFile ID."""
    result = service.repository.get_for_task(task_id)
    assert len(result.files) == 1, f"expected one ResultFile for {task_id}"
    return result.files[0].id


def write_jsonl(path, lines):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(line + "\n" for line in lines), encoding="utf-8")


def evidence_id_of(platform, dataset_type, record_id, ordinal=0, capture_id="dataset-x"):
    """Expected occurrence evidence ID (opaque occ:<digest> form)."""
    _, evidence_id, _ = occurrence_identity(
        platform, dataset_type, record_id, "task-result", ordinal, capture_id
    )
    return evidence_id


def git_info():
    def run(*arguments):
        return subprocess.run(
            ["git", *arguments], cwd=REPOSITORY, capture_output=True, text=True
        ).stdout.strip()
    return run("rev-parse", "HEAD"), run("branch", "--show-current")


def scan_text(text: str) -> list[str]:
    return [sentinel for sentinel in SENTINELS if sentinel in text]


class CountingDict(dict):
    """Instrumented dict: counts how many entries its items() iterator yielded."""

    def __init__(self, values):
        super().__init__()
        self.accessed = 0
        self._values = values

    def __len__(self):
        return len(self._values)

    def items(self):
        for key in self._values:
            self.accessed += 1
            yield key, self._values[key]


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
            rows_a = evidence_repository.list_versions(result_a.files[0].id)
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
            ) and len(evidence_repository.list_versions(result_a.files[0].id)) == 2)
            check("append_projection_is_snapshot_content", (
                [item.normalized["content"] for item in page] == ["Body A", "Body B"]
            ))

            # replace + reorder -> changed, projection still the original snapshots
            path_a.write_text("".join(json.dumps(record(v)) + "\n" for v in ("B", "C", "A", "D")), encoding="utf-8")
            page, total = service.get_records(task_a.id, result_a.files[0].id)
            check("mutation_flags_affected_records", (
                total == 2
                and page[0].evidence.integrity_status == EvidenceIntegrityStatus.CHANGED.value
                and page[1].evidence.integrity_status == EvidenceIntegrityStatus.CHANGED.value
            ))
            check("mutation_projection_still_snapshot_content", (
                [item.normalized["content"] for item in page] == ["Body A", "Body B"]
                and [item.raw.get("note_id") for item in page] == ["A", "B"]
            ))
            stored_a = {row.evidence_version_id: row for row in evidence_repository.list_versions(result_a.files[0].id)}
            check("snapshots_survive_source_mutation", all(
                stored_a[version_id].snapshot() == snapshot
                for version_id, snapshot in first_snapshots.items()
            ))
            check("dataset_aggregate_is_changed", evidence_repository.dataset_status(result_a.files[0].id)[0] == EvidenceIntegrityStatus.CHANGED.value)

            # task B isolation: disjoint range in the shared daily file
            task_b = make_task(repository, root, "task-n09-b", engine_id="engine-b", engine_version="2.0")
            service.begin_capture(task_b)
            path_a.write_text("".join(json.dumps(record(v)) + "\n" for v in ("B", "C", "A", "D", "E", "F")), encoding="utf-8")
            result_b = service.finish_capture(task_b)
            rows_b = evidence_repository.list_versions(result_b.files[0].id)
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
            task_a_verifications = evidence_repository.verifications_for_dataset(result_a.files[0].id)
            check("task_isolation_does_not_touch_task_a", all(
                verification.integrity_status == EvidenceIntegrityStatus.CHANGED.value
                for verification in task_a_verifications.values()
            ) and all(
                row.integrity_status == EvidenceIntegrityStatus.VERIFIED.value  # capture-time fact
                for row in evidence_repository.list_versions(result_a.files[0].id)
            ))

            # Engine A + Engine B same logical record: both provenances retained
            task_c = make_task(repository, root, "task-n09-engine-c", engine_id="engine-c", engine_version="3.0")
            task_d = make_task(repository, root, "task-n09-engine-d", engine_id="engine-d", engine_version="4.0")
            path_c = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-02.jsonl"
            path_d = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-03.jsonl"
            shared = record("shared-1")
            capture(service, task_c, [shared], path_c)
            capture(service, task_d, [shared], path_d)
            row_c = evidence_repository.list_versions(dataset_id_for(service, task_c.id))[0]
            row_d = evidence_repository.list_versions(dataset_id_for(service, task_d.id))[0]
            # N09-RF identity contract: the logical SOURCE identity is shared
            # across engines; the occurrence identity is capture-local.
            check("cross_engine_logical_identity_equal", (
                row_c.logical_identity == row_d.logical_identity
                and row_c.evidence_id != row_d.evidence_id
                and row_c.evidence_id == evidence_id_of(
                    "xhs", "contents", "shared-1", capture_id=row_c.dataset_id
                )
            ))
            check("cross_engine_versions_both_retained", (
                row_c.evidence_version_id != row_d.evidence_version_id
                and row_c.engine_id == "engine-c" and row_d.engine_id == "engine-d"
            ))

            # duplicate platform IDs: unique deterministic identities
            task_dup = make_task(repository, root, "task-n09-dup")
            path_dup = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-05.jsonl"
            dup_records = [record(str(index)) for index in range(11)]
            dup_records[3] = {"note_id": "dup", "title": "Dup one", "desc": "first dup"}
            dup_records[10] = {"note_id": "dup", "title": "Dup two", "desc": "second dup"}
            capture(service, task_dup, dup_records, path_dup)
            dup_rows = evidence_repository.list_versions(dataset_id_for(service, task_dup.id))
            dup_digest = source_identity_key("xhs", "contents", "dup")
            dup_capture_id = dup_rows[3].dataset_id
            check("duplicate_identities_unique_and_ordinal_stable", (
                dup_rows[3].evidence_id == evidence_id_of(
                    "xhs", "contents", "dup", 3, capture_id=dup_capture_id
                )
                and dup_rows[10].evidence_id == evidence_id_of(
                    "xhs", "contents", "dup", 10, capture_id=dup_capture_id
                )
                and len({row.evidence_id for row in dup_rows}) == 11
            ))

            # crafted duplicate identity: a REAL id that looks like a synthetic
            # suffix can never collide with the duplicate occurrence marker
            task_crafted = make_task(repository, root, "task-n09-crafted")
            path_crafted = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-09.jsonl"
            crafted_records = [
                {"note_id": "dup", "title": "Dup one", "desc": "first dup"},
                {"note_id": "dup~dup:3", "title": "Real crafted id", "desc": "crafted"},
                {"note_id": "dup", "title": "Dup two", "desc": "second dup"},
            ]
            capture(service, task_crafted, crafted_records, path_crafted)
            crafted_rows = evidence_repository.list_versions(dataset_id_for(service, task_crafted.id))
            crafted_ids = [row.evidence_id for row in crafted_rows]
            crafted_capture_id = crafted_rows[0].dataset_id
            check("crafted_duplicate_ids_never_collide", (
                len(crafted_ids) == len(set(crafted_ids)) == 3
                and crafted_rows[0].evidence_id == evidence_id_of(
                    "xhs", "contents", "dup", 0, capture_id=crafted_capture_id
                )
                and crafted_rows[1].evidence_id == evidence_id_of(
                    "xhs", "contents", "dup~dup:3", 1, capture_id=crafted_capture_id
                )
                and crafted_rows[2].evidence_id == evidence_id_of(
                    "xhs", "contents", "dup", 2, capture_id=crafted_capture_id
                )
            ))

            # blank JSONL lines: logical ordinals stay contiguous, both records
            # captured with evidence - never a physical/logical split
            task_blank = make_task(repository, root, "task-n09-blank")
            path_blank = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-10.jsonl"
            service.begin_capture(task_blank)
            write_jsonl(path_blank, [json.dumps(record("A")), "", json.dumps(record("B"))])
            result_blank = service.finish_capture(task_blank)
            blank_rows = evidence_repository.list_versions(result_blank.files[0].id)
            check("blank_jsonl_logical_ordinals_contiguous", (
                [row.record_ordinal for row in blank_rows] == [0, 1]
            ))
            page_blank, total_blank = service.get_records(task_blank.id, result_blank.files[0].id)
            check("blank_jsonl_both_records_evidence_backed", (
                total_blank == 2
                and [item.normalized["content"] for item in page_blank] == ["Body A", "Body B"]
                and all(item.evidence is not None for item in page_blank)
            ))

            # malformed tail: whole dataset capture fails, 0 evidence versions
            task_malformed = make_task(repository, root, "task-n09-malformed")
            path_malformed = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-11.jsonl"
            service.begin_capture(task_malformed)
            write_jsonl(path_malformed, [json.dumps(record("A")), "{broken"])
            result_malformed = service.finish_capture(task_malformed)
            check("malformed_tail_rolls_back_to_zero_versions", (
                evidence_repository.list_versions(result_malformed.files[0].id) == []
                and evidence_repository.dataset_status(result_malformed.files[0].id)
                == (EvidenceIntegrityStatus.PARSE_ERROR.value, 0)
            ))

            # failed re-capture: the old verified snapshot stays immutable and
            # readable, but the authoritative dataset state is parse_error
            task_recap = make_task(repository, root, "task-n09-recapture")
            path_recap = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-12.jsonl"
            result_recap = capture(service, task_recap, [record("A")], path_recap)
            service.begin_capture(task_recap)
            write_jsonl(path_recap, [json.dumps(record("A")), "{corrupt", json.dumps(record("E"))])
            failed_recap_result = service.finish_capture(task_recap)
            recap_rows = evidence_repository.list_versions(result_recap.files[0].id)
            failed_recap_file = failed_recap_result.files[0]
            check("failed_recapture_dataset_not_verified", (
                evidence_repository.dataset_status(failed_recap_file.id)
                == (EvidenceIntegrityStatus.PARSE_ERROR.value, 0)
            ))
            check("failed_recapture_old_snapshot_remains", (
                len(recap_rows) == 1 and recap_rows[0].snapshot()["content"] == "Body A"
            ))

            # stale summary: A -> B without any /records call; the result
            # summary must surface changed (cheap metadata invalidation +
            # targeted range verification)
            task_stale = make_task(repository, root, "task-n09-stale")
            path_stale = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-13.jsonl"
            result_stale = capture(service, task_stale, [record("A")], path_stale)
            check("summary_verified_after_capture", (
                service.evidence_dataset_summary(task_stale.id, result_stale.files[0])[0]
                == EvidenceIntegrityStatus.VERIFIED.value
            ))
            path_stale.write_text(json.dumps(record("B")) + "\n", encoding="utf-8")
            check("summary_not_stale_verified_after_mutation", (
                service.evidence_dataset_summary(task_stale.id, result_stale.files[0])[0]
                == EvidenceIntegrityStatus.CHANGED.value
            ))

            # no raw fallback: delete an EvidenceVersion row; the ordinal must
            # never project the raw current source
            task_fallback = make_task(repository, root, "task-n09-fallback")
            path_fallback = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-14.jsonl"
            result_fallback = capture(service, task_fallback, [record("A"), record("B")], path_fallback)
            connection = sqlite3.connect(repository.path)
            try:
                connection.execute(
                    "DELETE FROM evidence_versions WHERE dataset_id=? AND record_ordinal=?",
                    (result_fallback.files[0].id, 1),
                )
                connection.commit()
            finally:
                connection.close()
            page_fallback, total_fallback = service.get_records(task_fallback.id, result_fallback.files[0].id)
            check("missing_evidence_row_never_raw_fallback", (
                total_fallback == 2
                and page_fallback[1].normalized["content"] is None
                and page_fallback[1].raw == {}
                and page_fallback[1].evidence is None
                and evidence_repository.dataset_status(result_fallback.files[0].id)[0]
                == EvidenceIntegrityStatus.UNVERIFIABLE.value
            ))

            # truly bounded traversal: instrumented 250k-key dict - at most
            # max_dict_items entries may be visited
            wide = CountingDict({f"k{index}": index for index in range(250_000)})
            bounded = sanitize_recursive_bounded(
                {"note_id": "wide", "big": wide}, bounds=EVIDENCE_SANITIZE_BOUNDS
            )
            # The walk visits max_dict_items entries plus ONE truncation
            # probe poll (never len() on an arbitrary Mapping).
            check("wide_dict_iteration_bounded", (
                EVIDENCE_SANITIZE_BOUNDS.max_dict_items
                <= wide.accessed
                <= EVIDENCE_SANITIZE_BOUNDS.max_dict_items + 1
                and bounded.truncated is True
                and len(bounded.value["big"]) == EVIDENCE_SANITIZE_BOUNDS.max_dict_items
            ))

            # truncate -> removed records stay snapshot-readable with missing
            task_e = make_task(repository, root, "task-n09-truncate")
            path_e = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-06.jsonl"
            result_e = capture(service, task_e, [record("A"), record("B"), record("C")], path_e)
            path_e.write_text(json.dumps(record("A")) + "\n", encoding="utf-8")
            page_e, total_e = service.get_records(task_e.id, result_e.files[0].id)
            check("truncate_projection_keeps_all_snapshots", (
                total_e == 3
                and [item.normalized["content"] for item in page_e] == ["Body A", "Body B", "Body C"]
            ))
            check("truncate_flags_removed_records_missing", (
                [item.evidence.integrity_status for item in page_e]
                == [EvidenceIntegrityStatus.VERIFIED.value,
                    EvidenceIntegrityStatus.MISSING.value,
                    EvidenceIntegrityStatus.MISSING.value]
            ))
            check("truncate_dataset_aggregate_missing", (
                evidence_repository.dataset_status(result_e.files[0].id)[0]
                == EvidenceIntegrityStatus.MISSING.value
            ))

            # missing file -> all captured evidence snapshot-readable, missing
            task_f = make_task(repository, root, "task-n09-missing")
            path_f = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-07.jsonl"
            result_f = capture(service, task_f, [record("A"), record("B")], path_f)
            path_f.unlink()
            page_f, total_f = service.get_records(task_f.id, result_f.files[0].id)
            check("missing_file_projection_is_snapshots", (
                total_f == 2
                and [item.normalized["content"] for item in page_f] == ["Body A", "Body B"]
                and all(item.evidence.integrity_status == EvidenceIntegrityStatus.MISSING.value
                        for item in page_f)
            ))
            check("missing_file_result_status_is_missing", (
                service.get_task_result(task_f.id).status.value == "missing"
            ))

            # sentinel secrets must never reach any persisted evidence output
            task_g = make_task(repository, root, "task-n09-sentinels")
            path_g = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-08.jsonl"
            capture(service, task_g, [sentinel_record()], path_g)
            database_bytes = repository.path.read_bytes().decode("utf-8", errors="replace")
            check("sentinel_scan_sqlite_bytes_zero_hits", scan_text(database_bytes) == [])

            # legacy dataset (pre-N09): classification comes from the DATABASE
            # row (as the v15 migration preserves it), never from runtime.
            legacy_repo = SQLiteTaskRepository(root / "legacy.db")
            legacy_service = ResultService(
                SQLiteResultRepository(legacy_repo.path), legacy_repo, engine_root, root / "data",
            )
            legacy_task = make_task(legacy_repo, root, "task-n09-legacy")
            legacy_path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-04.jsonl"
            legacy_path.parent.mkdir(parents=True, exist_ok=True)
            legacy_path.write_text(json.dumps(record("L")) + "\n", encoding="utf-8")
            from backend.result import ResultFile, ResultStatus, TaskResult
            legacy_now = utc_now()
            legacy_file = ResultFile(
                "dataset-legacy", "result-legacy", legacy_task.id, "contents", "jsonl",
                legacy_path, legacy_path.stat().st_size, legacy_now,
                record_count=1, evidence_mode="legacy",
            )
            legacy_service.repository.save(TaskResult(
                "result-legacy", legacy_task.id, legacy_task.platform, legacy_task.crawler_type,
                legacy_task.status.value, ResultStatus.AVAILABLE, legacy_now, files=[legacy_file],
            ))
            legacy_evidence = SQLiteEvidenceRepository(legacy_repo.path)
            check("legacy_is_unverifiable", (
                legacy_evidence.dataset_status(legacy_file.id)
                == (EvidenceIntegrityStatus.LEGACY_UNVERIFIABLE.value, 0)
            ))
            page_legacy, _ = legacy_service.get_records(legacy_task.id, legacy_file.id)
            check("legacy_records_carry_no_evidence_claim", page_legacy[0].evidence is None)

            # restart backend/repository: EvidenceVersion rows stay stable
            restarted_repository = SQLiteTaskRepository(repository.path)
            restarted_evidence = SQLiteEvidenceRepository(repository.path)
            restarted_service = ResultService(
                SQLiteResultRepository(repository.path), restarted_repository, engine_root, root / "data",
                evidence_repository=restarted_evidence,
            )
            restarted_rows = restarted_evidence.list_versions(result_a.files[0].id)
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
            check("schema_version_is_current", restarted_repository.SCHEMA_VERSION == 15)

            evidence["automatedPass"] = True
        temporary_removed = True
    except Exception as exc:
        import traceback
        evidence["automatedPass"] = False
        evidence["errorCode"] = "N09_PROOF_FAILED"
        evidence["failureType"] = type(exc).__name__
        evidence["failureTraceback"] = traceback.format_exc()
    finally:
        evidence["finishedAt"] = datetime.now(timezone.utc).isoformat()
        evidence["cleanup"] = {"temporaryDatabaseRemoved": bool(temporary_removed)}
        # The artifact itself must never contain the sentinel secrets either.
        evidence["sentinelScan"] = {
            "artifactBytesHits": len(scan_text(json.dumps(evidence, ensure_ascii=False))),
        }
        raw = json.dumps(evidence, ensure_ascii=False, indent=2)
        (artifact_root / "artifact.json").write_text(raw, encoding="utf-8")
        print(json.dumps({"artifact": str(artifact_root / "artifact.json"), "automatedPass": evidence["automatedPass"]}))
    return 0 if evidence["automatedPass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
