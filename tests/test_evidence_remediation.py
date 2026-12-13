"""N09 first-review remediation regression suite.

Covers R-N09-01 (historical read contract: snapshot authority everywhere),
R-N09-02 (secret sanitizer gaps + persisted-output sentinel scans),
R-N09-03 (UTF-8 byte budgets with live consumption),
R-N09-04 (dataset-atomic capture),
R-N09-05 (immutable versions vs mutable verifications),
R-N09-06 (unique duplicate identities), schema v12 migration and
concurrent-capture atomicity.
"""
import asyncio
import json
import sqlite3
import sys
import threading

import pytest
from fastapi.testclient import TestClient

from backend.api import create_app
from backend.evidence import (
    MAX_EVIDENCE_METRIC_RAW_BYTES,
    MAX_EVIDENCE_RECORD_BYTES,
    MAX_EVIDENCE_SNAPSHOT_BYTES,
    MAX_EVIDENCE_URL_BYTES,
    EvidenceIntegrityStatus,
    EvidenceVersion,
    build_evidence_snapshot,
    logical_identity,
    occurrence_identity,
    source_identity_key,
)
from backend.evidence_repository import SQLiteEvidenceRepository
from backend.result import ResultStatus
from backend.task_repository import SQLiteTaskRepository
from backend.task_service import TaskService
from tests.test_evidence import capture_records, evidence_repo, record
from tests.test_results import make_result_service, make_task
from tests.test_tasks import FakeEngine

TOKEN = "remediation-test-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}

SENTINELS = ("SECRET_API_KEY_123", "SECRET_ACCESS_TOKEN_456", "SECRET_SIG_789")


def evidence_id_of(platform, dataset_type, record_id, task_id="t", ordinal=0, seen=None, capture_id="dataset-x"):
    """Expected occurrence evidence ID (opaque occ:<digest> form).

    The occurrence digest derives from (SourceIdentity digest, captureId,
    absolute ordinal); pass the REAL capture id when comparing against
    captured rows.
    """
    _, evidence_id, _ = occurrence_identity(
        platform, dataset_type, record_id, task_id, ordinal, capture_id
    )
    return evidence_id


def sentinel_record():
    return {
        "note_id": "sentinel",
        "title": "Sentinel record",
        "desc": "safe body",
        "xsec_token": SENTINELS[0],
        "modelApiKey": SENTINELS[0],
        "model_api_key": SENTINELS[0],
        "auth": SENTINELS[1],
        "sig": SENTINELS[2],
        "signature": SENTINELS[2],
        "Cookie": f"session={SENTINELS[1]}",
        "X-API-Key": SENTINELS[0],
        "headers_text": f"Authorization: Bearer {SENTINELS[1]}",
        "note_url": (
            f"https://example.test/note?auth={SENTINELS[1]}&sig={SENTINELS[2]}"
            f"&public=kept#access_token={SENTINELS[1]}"
        ),
        "nested": {"deep": [{"refresh_token": SENTINELS[1]}]},
    }


def read_bytes(path):
    return path.read_bytes()


def scan_text(text):
    return [sentinel for sentinel in SENTINELS if sentinel in text]


# ---------------------------------------------------------------- R-N09-01

def test_search_uses_snapshot_content_after_mutation(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path)
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-07.jsonl"
    result = capture_records(service, task, [record("A", desc="AlphaKeyword Body A")], path)
    path.write_text(json.dumps(record("B", desc="BetaKeyword Body B")) + "\n", encoding="utf-8")

    found, total = service.get_records(task.id, result.files[0].id, query="AlphaKeyword")
    assert total == 1
    assert found[0].normalized["content"] == "AlphaKeyword Body A"
    assert found[0].evidence.integrity_status == EvidenceIntegrityStatus.CHANGED.value
    # The mutated source keyword must NOT match historical evidence content.
    _, mutated = service.get_records(task.id, result.files[0].id, query="BetaKeyword")
    assert mutated == 0


def test_export_writes_snapshot_not_mutated_source(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path)
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-08.jsonl"
    result = capture_records(service, task, [record("A")], path)
    path.write_text(json.dumps(record("B")) + "\n", encoding="utf-8")

    export, count = service.export(task.id, result.files[0].id, "jsonl")
    text = export.read_text(encoding="utf-8")
    assert count == 1
    assert "Body A" in text and '"A"' in text
    assert "Body B" not in text and '"B"' not in text


def test_analysis_receives_snapshot_content_after_mutation(tmp_path):
    from backend.analysis_service import AnalysisService, AnalysisRequest

    record_id = evidence_id_of("xhs", "contents", "A")

    class FakeModel:
        def __init__(self):
            self.requests = []

        async def complete(self, request):
            from backend.model_adapter import ModelProvider, ModelResponse, ModelUsage
            self.requests.append(request)
            return ModelResponse(
                provider=ModelProvider.OPENAI, model="fake", text=json.dumps({
                    "summary": "ok", "findings": [{
                        "observation": "seen", "inference": None,
                        "sourceRecordIds": [record_id],
                    }], "warnings": [],
                }), finish_reason="stop", usage=ModelUsage(),
            )

    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-analysis-snapshot")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-09.jsonl"
    result = capture_records(service, task, [record("A")], path)
    path.write_text(json.dumps(record("B")) + "\n", encoding="utf-8")
    record_id = evidence_repo(service).list_versions(result.files[0].id)[0].evidence_id

    model = FakeModel()
    analyzed = asyncio.run(AnalysisService(model, service).analyze(
        AnalysisRequest(taskId=task.id, datasetId=result.files[0].id, analysisGoal="check content"),
    ))
    source = analyzed.sources[0]
    assert source.integrity_status == EvidenceIntegrityStatus.CHANGED.value
    sent = model.requests[0].messages[1].content
    assert "Body A" in sent and "Body B" not in sent


def test_missing_source_file_still_serves_snapshots(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path)
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-10.jsonl"
    result = capture_records(service, task, [record("A"), record("B")], path)
    path.unlink()

    rows, total = service.get_records(task.id, result.files[0].id)
    assert total == 2
    assert [row.normalized["content"] for row in rows] == ["Body A", "Body B"]
    assert [row.evidence.integrity_status for row in rows] == [
        EvidenceIntegrityStatus.MISSING.value,
        EvidenceIntegrityStatus.MISSING.value,
    ]
    assert evidence_repo(service).dataset_status(result.files[0].id)[0] == EvidenceIntegrityStatus.MISSING.value
    # The Result Center still reports the file as missing, honestly.
    assert service.get_task_result(task.id).status.value == "missing"


def test_pagination_projects_snapshots_after_change(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path)
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-11.jsonl"
    result = capture_records(service, task, [record(v) for v in ("A", "B", "C")], path)
    path.write_text("".join(json.dumps(record(v)) + "\n" for v in ("A", "X", "C")), encoding="utf-8")

    page, total = service.get_records(task.id, result.files[0].id, offset=1, limit=1)
    assert total == 3
    assert page[0].normalized["content"] == "Body B"
    assert page[0].evidence.integrity_status == EvidenceIntegrityStatus.CHANGED.value


def test_verified_reads_use_snapshot_authority_too(tmp_path):
    # Unified read rule: even when the source is currently identical, the
    # projection comes from the snapshot (content authority is always the
    # EvidenceVersion, never the live file).
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path)
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-12.jsonl"
    result = capture_records(service, task, [record("A")], path)
    stored = evidence_repo(service).list_versions(result.files[0].id)[0]
    normalized = stored.snapshot()["rawSanitized"]

    rows, total = service.get_records(task.id, result.files[0].id)
    assert total == 1
    assert rows[0].raw == normalized
    assert rows[0].evidence.integrity_status == EvidenceIntegrityStatus.VERIFIED.value


# ---------------------------------------------------------------- R-N09-02

def test_persisted_outputs_never_contain_sentinels(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-sentinels")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-13.jsonl"
    result = capture_records(service, task, [sentinel_record()], path)

    # 1. Direct SQLite bytes scan of the whole database file: 0 hits.
    db_bytes = read_bytes(service.task_repository.path)
    assert scan_text(db_bytes.decode("utf-8", errors="replace")) == []
    # 2. Every persisted evidence column scan: 0 hits.
    connection = sqlite3.connect(service.task_repository.path)
    try:
        columns = " || '|' || ".join(
            row[1] for row in connection.execute("PRAGMA table_info(evidence_versions)")
        )
        for row in connection.execute(
            f"SELECT COALESCE({columns}, '') FROM evidence_versions"
        ):
            assert scan_text(row[0]) == []
        for row in connection.execute(
            "SELECT COALESCE(snapshot_json, '') FROM evidence_versions"
        ):
            assert scan_text(row[0]) == []
        verification_columns = " || '|' || ".join(
            row[1] for row in connection.execute("PRAGMA table_info(evidence_verifications)")
        )
        for row in connection.execute(
            f"SELECT COALESCE({verification_columns}, '') FROM evidence_verifications"
        ):
            assert scan_text(row[0]) == []
    finally:
        connection.close()
    # 3. Result API JSON scan: 0 hits.
    task_service = TaskService(repository, FakeEngine(), tmp_path / "data", result_service=service)
    with TestClient(create_app(task_service, TOKEN)) as client:
        page = client.get(
            f"/api/tasks/{task.id}/results/{result.files[0].id}/records", headers=AUTH
        ).json()
        assert scan_text(json.dumps(page, ensure_ascii=False)) == []
    # 4. Export output scan: 0 hits.
    export, _ = service.export(task.id, result.files[0].id, "json")
    assert scan_text(export.read_text(encoding="utf-8")) == []
    # 5. Evidence dataset summary API scan: 0 hits.
    with TestClient(create_app(task_service, TOKEN)) as client:
        summary = client.get("/api/tasks/" + task.id + "/results", headers=AUTH).json()
        assert scan_text(json.dumps(summary, ensure_ascii=False)) == []


def test_snapshot_redacts_all_sentinel_key_forms(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-sentinel-forms")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-14.jsonl"
    result = capture_records(service, task, [sentinel_record()], path)
    snapshot = evidence_repo(service).list_versions(result.files[0].id)[0].snapshot()
    raw = snapshot["rawSanitized"]
    assert raw["xsec_token"] == "***"
    assert raw["modelApiKey"] == "***" and raw["model_api_key"] == "***"
    assert raw["auth"] == "***" and raw["sig"] == "***" and raw["signature"] == "***"
    assert raw["Cookie"] == "***" and raw["X-API-Key"] == "***"
    assert raw["headers_text"].count("***") >= 1 and SENTINELS[1] not in raw["headers_text"]
    assert SENTINELS[0] not in raw["nested"]["deep"][0]["refresh_token"]
    url = snapshot["relations"]["sourceUrl"]
    assert SENTINELS[1] not in url and SENTINELS[2] not in url
    assert "public=kept" in url  # non-sensitive query keys survive redaction


# ---------------------------------------------------------------- R-N09-03

def test_emoji_under_byte_limit_is_verified(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-emoji-ok")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-15.jsonl"
    # 7000 emoji = 28,000 UTF-8 bytes < 32 KiB record budget.
    body = "😀" * 7000
    result = capture_records(service, task, [{"note_id": "emoji-ok", "desc": body}], path)
    row = evidence_repo(service).list_versions(result.files[0].id)[0]
    assert row.content_hash is not None
    assert row.integrity_status == EvidenceIntegrityStatus.VERIFIED.value
    assert evidence_repo(service).dataset_status(result.files[0].id)[0] == EvidenceIntegrityStatus.VERIFIED.value


def test_emoji_over_byte_limit_is_unverifiable(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-emoji-over")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-16.jsonl"
    # 9000 emoji: 9000 characters (< old 32 KiB char limit) but 36,000 UTF-8
    # bytes (> 32 KiB byte limit). Must be unverifiable, never fingerprinted.
    body = "😀" * 9000
    assert len(body) < MAX_EVIDENCE_RECORD_BYTES
    result = capture_records(service, task, [{"note_id": "emoji-over", "desc": body}], path)
    row = evidence_repo(service).list_versions(result.files[0].id)[0]
    assert row.content_hash is None
    assert row.integrity_status == EvidenceIntegrityStatus.UNVERIFIABLE.value
    assert row.snapshot()["snapshotTruncated"] is True


def test_every_snapshot_respects_hard_byte_budget(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-snapshot-bytes")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-17.jsonl"
    records = [
        record("small"),
        {"note_id": "big", "desc": "字" * 9000},  # multibyte, within record budget
        {"note_id": "wide", "desc": "w", "extra": {f"k{i}": "v" for i in range(200)}},
    ]
    result = capture_records(service, task, records, path)
    for row in evidence_repo(service).list_versions(result.files[0].id):
        assert row.snapshot_json is not None
        assert len(row.snapshot_json.encode("utf-8")) <= MAX_EVIDENCE_SNAPSHOT_BYTES


def test_deep_nested_object_is_safe_bounded_state(tmp_path):
    sys.setrecursionlimit(6000)
    try:
        nested: object = "bottom"
        for _ in range(1000):
            nested = {"value": nested}
        service, repository, engine_root = make_result_service(tmp_path)
        task = make_task(repository, tmp_path, task_id="task-deep")
        path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-18.jsonl"
        result = capture_records(service, task, [{"note_id": "deep", "desc": "d", "nested": nested}], path)

        row = evidence_repo(service).list_versions(result.files[0].id)[0]
        assert row.content_hash is None
        assert row.integrity_status == EvidenceIntegrityStatus.UNVERIFIABLE.value
        # The read path stays bounded as well: no RecursionError, safe state.
        rows, total = service.get_records(task.id, service.repository.get_for_task(task.id).files[0].id)
        assert total == 1
        assert rows[0].evidence.integrity_status == EvidenceIntegrityStatus.UNVERIFIABLE.value
    finally:
        sys.setrecursionlimit(1000)


def test_wide_dict_and_list_are_bounded_and_unverifiable(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-wide")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-19.jsonl"
    wide_dict = {"note_id": "wide-dict", "desc": "d", "big": {f"k{i}": i for i in range(50_000)}}
    wide_list = {"note_id": "wide-list", "desc": "d", "big": [i for i in range(50_000)]}
    result = capture_records(service, task, [wide_dict, wide_list], path)
    rows = evidence_repo(service).list_versions(result.files[0].id)
    assert len(rows) == 2
    for row in rows:
        assert row.content_hash is None
        assert row.integrity_status == EvidenceIntegrityStatus.UNVERIFIABLE.value
        assert len(row.snapshot_json.encode("utf-8")) <= MAX_EVIDENCE_SNAPSHOT_BYTES


def test_huge_metric_raw_is_bounded_inside_snapshot(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-metric-raw")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-20.jsonl"
    result = capture_records(service, task, [{"note_id": "metric", "desc": "d", "liked_count": "9" * 10_000}], path)
    snapshot = evidence_repo(service).list_versions(result.files[0].id)[0].snapshot()
    likes = next(item for item in snapshot["metrics"] if item["name"] == "likes")
    assert len(str(likes["raw"]).encode("utf-8")) <= MAX_EVIDENCE_METRIC_RAW_BYTES
    assert len(json.dumps(snapshot, ensure_ascii=False).encode("utf-8")) <= MAX_EVIDENCE_SNAPSHOT_BYTES


def test_huge_url_and_relations_are_bounded(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-huge-url")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-21.jsonl"
    # URL within the record budget: snapshot stores a bounded redacted copy.
    url = "https://example.test/" + "x" * 20_000
    result = capture_records(service, task, [{"note_id": "url", "desc": "d", "note_url": url}], path)
    snapshot = evidence_repo(service).list_versions(result.files[0].id)[0].snapshot()
    assert snapshot["contentHash"] is not None
    assert len(snapshot["relations"]["sourceUrl"].encode("utf-8")) <= MAX_EVIDENCE_URL_BYTES
    # Creator relation far beyond the record budget: whole record unverifiable.
    task_two = make_task(repository, tmp_path, task_id="task-huge-creator")
    path2 = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-22.jsonl"
    creator_result = capture_records(service, task_two, [{"note_id": "creator", "desc": "d", "user_id": "u" * 50_000}], path2)
    row = evidence_repo(service).list_versions(creator_result.files[0].id)[0]
    assert row.content_hash is None
    assert row.integrity_status == EvidenceIntegrityStatus.UNVERIFIABLE.value


def test_ascii_record_within_byte_limit_stays_verified(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-ascii-ok")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-23.jsonl"
    body = "x" * (MAX_EVIDENCE_RECORD_BYTES - 1024)
    result = capture_records(service, task, [{"note_id": "ascii-ok", "desc": body}], path)
    row = evidence_repo(service).list_versions(result.files[0].id)[0]
    assert row.content_hash is not None
    assert row.integrity_status == EvidenceIntegrityStatus.VERIFIED.value


# ---------------------------------------------------------------- R-N09-04

def test_normalization_failure_rolls_back_whole_dataset(tmp_path, monkeypatch):
    from backend.platforms import get_platform_adapter

    real = get_platform_adapter("xhs")

    class FlakyAdapter:
        """Delegates to the real adapter but fails on the 2nd normalization."""

        def __init__(self):
            self.calls = 0

        def __getattr__(self, name):
            return getattr(real, name)

        def normalize_result(self, dataset_type, raw):
            self.calls += 1
            if self.calls == 2:
                raise KeyError("normalization failure")
            return real.normalize_result(dataset_type, raw)

    monkeypatch.setattr(
        "backend.platforms.get_platform_adapter", lambda platform: FlakyAdapter()
    )
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-atomic-normalize")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-24.jsonl"
    result = capture_records(service, task, [record("A"), record("B"), record("C")], path)

    # Zero partial verified rows: the whole dataset capture rolled back.
    assert evidence_repo(service).list_versions(result.files[0].id) == []
    status, count = evidence_repo(service).dataset_status(result.files[0].id)
    assert status != EvidenceIntegrityStatus.VERIFIED.value and count == 0
    assert status == EvidenceIntegrityStatus.UNVERIFIABLE.value
    # The Result Center itself remains usable.
    assert result.status == ResultStatus.AVAILABLE


def test_malformed_jsonl_rolls_back_and_marks_parse_error(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-atomic-jsonl")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-25.jsonl"
    service.begin_capture(task)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(record("A"), ensure_ascii=False) + "\n{this is not json\n"
        + json.dumps(record("C"), ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    result = service.finish_capture(task)

    assert evidence_repo(service).list_versions(result.files[0].id) == []
    assert evidence_repo(service).dataset_status(result.files[0].id) == (
        EvidenceIntegrityStatus.PARSE_ERROR.value, 0,
    )
    assert result.status == ResultStatus.AVAILABLE


def test_mid_batch_db_failure_rolls_back_everything(tmp_path):
    task_repo = SQLiteTaskRepository(tmp_path / "data" / "app.db")
    repo = SQLiteEvidenceRepository(task_repo.path)
    from tests.test_evidence import make_task as evidence_make_task
    task = evidence_make_task(task_repo, tmp_path)
    from datetime import datetime, timezone
    from backend.result import ResultFile, TaskResult
    from backend.result_repository import SQLiteResultRepository

    captured_at = datetime(2026, 10, 5, tzinfo=timezone.utc)
    dataset_id = "dataset-atomic"
    SQLiteResultRepository(task_repo.path).save(TaskResult(
        "result-atomic", task.id, task.platform, task.crawler_type,
        task.status.value, ResultStatus.AVAILABLE, captured_at,
        files=[ResultFile(
            dataset_id, "result-atomic", task.id, "contents", "jsonl",
            tmp_path / "results" / "atomic.jsonl", 0, captured_at,
        )],
    ))

    def version(ordinal, unique_id):
        return EvidenceVersion(
            evidence_version_id=unique_id,
            evidence_id=f"xhs:contents:{ordinal}",
            schema_version=1,
            platform="xhs",
            dataset_type="contents",
            platform_record_id=str(ordinal),
            logical_identity=f"xhs:contents:{ordinal}",
            task_id=task.id,
            dataset_id=dataset_id,
            record_ordinal=ordinal,
            engine_id=None,
            engine_version=None,
            operation="search",
            captured_at=datetime(2026, 10, 5, tzinfo=timezone.utc),
            content_hash="a" * 64,
            integrity_status=EvidenceIntegrityStatus.VERIFIED.value,
            snapshot_json=json.dumps({"content": f"Body {ordinal}"}),
            created_at=datetime(2026, 10, 5, tzinfo=timezone.utc),
        )

    duplicate_id = "evidencev_duplicate"
    with pytest.raises(sqlite3.IntegrityError):
        repo.commit_capture(
            dataset_id,
            task_id=task.id,
            dataset_type="contents",
            status=EvidenceIntegrityStatus.VERIFIED.value,
            captured_at=captured_at,
            versions=[version(0, duplicate_id), version(1, duplicate_id)],
        )
    # Nothing survived the failed transaction: no rows, no marker.
    assert repo.list_versions(dataset_id) == []
    assert repo.get_dataset_marker(dataset_id) is None


def test_service_survives_repository_failure_with_safe_marker(tmp_path, monkeypatch):
    import sqlite3 as sqlite3_module
    from backend.evidence_repository import SQLiteEvidenceRepository

    def broken_capture(self, dataset_id, **_):
        raise sqlite3_module.IntegrityError("simulated mid-batch database failure")

    monkeypatch.setattr(SQLiteEvidenceRepository, "commit_capture", broken_capture)
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-atomic-db")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-26.jsonl"
    result = capture_records(service, task, [record("A"), record("B")], path)

    assert result.status == ResultStatus.AVAILABLE
    assert evidence_repo(service).list_versions(result.files[0].id) == []
    status, count = evidence_repo(service).dataset_status(result.files[0].id)
    assert status == EvidenceIntegrityStatus.UNVERIFIABLE.value and count == 0


# ---------------------------------------------------------------- R-N09-05

def test_captured_dataset_provenance_immutable_after_locator_change(tmp_path):
    from datetime import datetime, timezone

    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-immutable-locator")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-27.jsonl"
    first = capture_records(service, task, [record("A")], path)
    before = evidence_repo(service).list_versions(first.files[0].id)[0]
    first_dataset_id = first.files[0].id
    assert before.dataset_id == first_dataset_id

    # A v15 capture cannot attach a row from ResultFile A to a different
    # ResultFile scope.  Reject it before any immutable history or current
    # observation can move across files.
    now = datetime(2026, 10, 5, tzinfo=timezone.utc)
    repo = evidence_repo(service)
    with pytest.raises(ValueError, match="requested ResultFile"):
        repo.commit_capture(
            first_dataset_id,
            task_id=task.id,
            dataset_type="contents",
            status=EvidenceIntegrityStatus.VERIFIED.value,
            captured_at=now,
            versions=[EvidenceVersion(
                evidence_version_id=before.evidence_version_id,
                evidence_id=before.evidence_id,
                schema_version=before.schema_version,
                platform=before.platform,
                dataset_type=before.dataset_type,
                platform_record_id=before.platform_record_id,
                logical_identity=before.logical_identity,
                task_id=before.task_id,
                dataset_id="dataset-B",
                record_ordinal=before.record_ordinal,
                engine_id=before.engine_id,
                engine_version=before.engine_version,
                operation=before.operation,
                captured_at=before.captured_at,
                content_hash=before.content_hash,
                integrity_status=before.integrity_status,
                snapshot_json=before.snapshot_json,
                created_at=before.created_at,
            )],
        )
    after = repo.get(before.evidence_version_id)
    # Historical provenance and current locator both stay in ResultFile A.
    assert after.dataset_id == first_dataset_id
    assert after.snapshot()["datasetId"] == first_dataset_id
    assert after.provenance().dataset_id == first_dataset_id
    verification = repo.get_verification(after.evidence_version_id)
    assert verification.current_dataset_locator == first_dataset_id
    assert verification.integrity_status == EvidenceIntegrityStatus.VERIFIED.value
    assert repo.get_dataset_marker(first_dataset_id)["dataset_id"] == first_dataset_id


def test_integrity_updates_never_mutate_version_fields(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-immutable-status")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-28.jsonl"
    result = capture_records(service, task, [record("A")], path)
    before = evidence_repo(service).list_versions(result.files[0].id)[0]
    frozen = (
        before.snapshot_json, before.content_hash, before.dataset_id,
        before.captured_at, before.integrity_status, before.evidence_id,
        before.logical_identity, before.record_ordinal,
    )
    path.write_text(json.dumps(record("B")) + "\n", encoding="utf-8")
    service.get_records(task.id, result.files[0].id)

    after = evidence_repo(service).get(before.evidence_version_id)
    assert (
        after.snapshot_json, after.content_hash, after.dataset_id,
        after.captured_at, after.integrity_status, after.evidence_id,
        after.logical_identity, after.record_ordinal,
    ) == frozen
    verification = evidence_repo(service).get_verification(after.evidence_version_id)
    assert verification.integrity_status == EvidenceIntegrityStatus.CHANGED.value


def test_truncation_marks_verification_not_version(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-immutable-missing")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-29.jsonl"
    result = capture_records(service, task, [record("A"), record("B")], path)
    path.write_text(json.dumps(record("A")) + "\n", encoding="utf-8")
    service.get_records(task.id, result.files[0].id)

    rows = evidence_repo(service).list_versions(result.files[0].id)
    assert rows[1].integrity_status == EvidenceIntegrityStatus.VERIFIED.value
    verification = evidence_repo(service).get_verification(rows[1].evidence_version_id)
    assert verification.integrity_status == EvidenceIntegrityStatus.MISSING.value


# ---------------------------------------------------------------- R-N09-06

def test_duplicate_identities_unique_stable_across_restart_and_recapture(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-dup-stable")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-30.jsonl"
    records = [record(str(index)) for index in range(11)]
    records[3] = record("dup", desc="first dup")
    records[10] = record("dup", desc="second dup")
    first = capture_records(service, task, records, path)

    identities = lambda repo, dataset_id: {
        row.record_ordinal: row.evidence_id
        for row in repo.list_versions(dataset_id)
    }
    capture_id = first.files[0].id
    expected_3 = identities(evidence_repo(service), capture_id)[3]
    expected_10 = identities(evidence_repo(service), capture_id)[10]
    assert expected_3 == evidence_id_of("xhs", "contents", "dup", task.id, 3, capture_id=capture_id)
    assert expected_10 == evidence_id_of("xhs", "contents", "dup", task.id, 10, capture_id=capture_id)
    assert expected_3 != expected_10  # occurrences are structurally distinct
    all_identities = identities(evidence_repo(service), capture_id).values()
    assert len(all_identities) == len(set(all_identities)) == 11

    # Pagination shows the same identities on every page.
    page_a, total = service.get_records(task.id, first.files[0].id, offset=0, limit=4)
    page_c, _ = service.get_records(task.id, first.files[0].id, offset=8, limit=3)
    assert total == 11
    assert page_a[3].evidence.evidence_id == expected_3
    assert page_c[2].evidence.evidence_id == expected_10

    # Restart (new repository instances on the same database): identical.
    restarted_evidence = SQLiteEvidenceRepository(repository.path)
    assert identities(restarted_evidence, capture_id)[3] == expected_3
    assert identities(restarted_evidence, capture_id)[10] == expected_10

    # Re-capture (file grows between begin and finish: a new disjoint range
    # is indexed while the old rows stay): existing identities and version
    # rows stay exactly the same; duplicates are never renumbered.
    service.begin_capture(task)
    path.write_text(
        "".join(json.dumps(item) + "\n" for item in records) + json.dumps(record("extra")) + "\n",
        encoding="utf-8",
    )
    second = service.finish_capture(task)
    after = identities(evidence_repo(service), capture_id)
    assert after[3] == expected_3 and after[10] == expected_10
    assert len(after) == 11
    appended = identities(evidence_repo(service), second.files[0].id)
    assert set(appended) == {11}  # the appended record has its own ResultFile scope
    assert appended[11] not in after.values()


def test_three_duplicates_are_all_unique(tmp_path):
    capture_id = "dataset-capture"
    first_base, first, _ = occurrence_identity("xhs", "contents", "dup", "t", 1, capture_id)
    second_base, second, _ = occurrence_identity("xhs", "contents", "dup", "t", 3, capture_id)
    third_base, third, _ = occurrence_identity("xhs", "contents", "dup", "t", 9, capture_id)
    digest = source_identity_key("xhs", "contents", "dup")
    assert first == evidence_id_of("xhs", "contents", "dup", "t", 1, capture_id=capture_id)
    assert second == evidence_id_of("xhs", "contents", "dup", "t", 3, capture_id=capture_id)
    assert third == evidence_id_of("xhs", "contents", "dup", "t", 9, capture_id=capture_id)
    assert len({first, second, third}) == 3
    # The base logical identity is shared by duplicates; the occurrence
    # digest (occ:<digest>) is what makes every occurrence addressable.
    assert first_base == second_base == third_base == f"xhs:contents:{digest}"
    # Missing IDs keep the ordinal-unique internal namespace.
    internal_base, internal, candidate = occurrence_identity("xhs", "contents", None, "t", 4, capture_id)
    assert internal == evidence_id_of("xhs", "contents", None, "t", 4, capture_id=capture_id)
    assert internal_base == f"internal:t:contents:{internal.removeprefix('occ:')}" and candidate is None
    # A crafted real ID that looks like a synthetic duplicate marker cannot
    # collide: every synthetic identity is now an opaque digest, and the
    # crafted ID lives behind its own digest.
    crafted_base, crafted, crafted_candidate = occurrence_identity(
        "xhs", "contents", "dup~dup:3", "t", 3, capture_id
    )
    crafted_digest = source_identity_key("xhs", "contents", "dup~dup:3")
    assert crafted == evidence_id_of("xhs", "contents", "dup~dup:3", "t", 3, capture_id=capture_id)
    assert crafted_candidate == "dup~dup:3"
    assert len({first, second, third, crafted, internal}) == 5


def test_analysis_cites_unique_evidence_identities_for_all_duplicates(tmp_path):
    from backend.analysis_service import AnalysisService, AnalysisRequest

    dup_base = None
    dup_second = None

    class FakeModel:
        async def complete(self, request):
            from backend.model_adapter import ModelProvider, ModelResponse, ModelUsage
            return ModelResponse(
                provider=ModelProvider.OPENAI, model="fake", text=json.dumps({
                    "summary": "ok", "findings": [{
                        "observation": "seen", "inference": None,
                        "sourceRecordIds": [dup_base, dup_second],
                    }], "warnings": [],
                }), finish_reason="stop", usage=ModelUsage(),
            )

    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-dup-analysis")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-31.jsonl"
    captured = capture_records(service, task, [
        {"note_id": "dup", "title": "Dup one", "desc": "first"},
        {"note_id": "dup", "title": "Dup two", "desc": "second"},
    ], path)
    rows = evidence_repo(service).list_versions(captured.files[0].id)
    dup_base, dup_second = rows[0].evidence_id, rows[1].evidence_id
    result = asyncio.run(AnalysisService(FakeModel(), service).analyze(
        AnalysisRequest(taskId=task.id, datasetId=captured.files[0].id,
                        analysisGoal="check duplicates"),
    ))
    ids = [source.record_id for source in result.sources]
    assert ids == [dup_base, dup_second]
    assert result.sources[0].evidence_id != result.sources[1].evidence_id


# ------------------------------------------------------- migration / schema

def test_fresh_database_is_schema_v15(tmp_path):
    repository = SQLiteTaskRepository(tmp_path / "app.db")
    connection = sqlite3.connect(repository.path)
    try:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 16
        tables = {
            row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        assert "evidence_versions" in tables
        assert "evidence_datasets" in tables
        assert "evidence_verifications" in tables
        assert "evidence_captures" in tables
        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(evidence_datasets)")
        }
        assert {"legacy_dataset_id", "error_code", "source_size", "source_mtime_ns"} <= columns
        result_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(result_files)")
        }
        assert "evidence_mode" in result_columns
        version_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(evidence_versions)")
        }
        assert {"legacy_dataset_id", "physical_line", "source_byte_start", "source_byte_end"} <= version_columns
    finally:
        connection.close()


def test_schema_v10_migrates_to_v15_preserving_tables(tmp_path):
    from scripts.n09_refactor_e2e import materialize_historical_schema

    path = tmp_path / "app.db"
    materialize_historical_schema(path, 10)
    migrated = SQLiteTaskRepository(path)
    assert migrated.SCHEMA_VERSION == 16
    connection = sqlite3.connect(path)
    try:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 16
        tables = {
            row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        # N08 research / engine / task / result / settings surfaces preserved.
        for table in ("crawler_tasks", "task_results", "result_files", "application_settings",
                      "research_runs", "research_attempts", "task_engine_provenance",
                      "evidence_versions", "evidence_datasets", "evidence_verifications"):
            assert table in tables
        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(evidence_datasets)")
        }
        assert "source_size" in columns and "source_mtime_ns" in columns
    finally:
        connection.close()


def test_schema_v11_migrates_to_v15_with_quarantined_orphan_verification(tmp_path):
    from scripts.n09_refactor_e2e import materialize_historical_schema, _insert_historical_row

    path = tmp_path / "app.db"
    materialize_historical_schema(path, 11)
    connection = sqlite3.connect(path)
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        _insert_historical_row(connection, "crawler_tasks", {
            "id": "legacy-task", "platform": "xhs", "crawler_type": "search", "input": "legacy",
            "configuration_json": "{}", "status": "completed",
            "created_at": "2026-10-05T00:00:00+00:00", "updated_at": "2026-10-05T00:00:00+00:00",
            "output_directory": "historical-data/tasks/legacy-task",
        })
        connection.execute(
            """INSERT INTO evidence_versions (
                evidence_version_id, evidence_id, schema_version, platform,
                dataset_type, platform_record_id, logical_identity, task_id,
                dataset_id, record_ordinal, engine_id, engine_version, operation,
                captured_at, content_hash, integrity_status, snapshot_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            ("evidencev_v11", "xhs:contents:v11", 1, "xhs", "contents", "v11",
             "xhs:contents:v11", "legacy-task", "dataset-v11", 0, None, None, "search",
             "2026-10-05T00:00:00+00:00", "a" * 64, "verified", "{}", "2026-10-05T00:00:00+00:00"),
        )
        connection.commit()
    finally:
        connection.close()
    SQLiteTaskRepository(path)
    evidence = SQLiteEvidenceRepository(path)
    row = evidence.get("evidencev_v11")
    assert row.dataset_id.startswith("migration_ambiguous:version:")
    with sqlite3.connect(path) as connection:
        legacy_dataset_id = connection.execute(
            "SELECT legacy_dataset_id FROM evidence_versions WHERE evidence_version_id=?",
            ("evidencev_v11",),
        ).fetchone()[0]
    assert legacy_dataset_id == "dataset-v11"
    verification = evidence.get_verification("evidencev_v11")
    assert verification is not None
    assert verification.integrity_status == "verified"
    assert verification.current_dataset_locator == "dataset-v11"


def test_schema_v12_migrates_to_v15_adding_source_metadata(tmp_path):
    """A v12 database (evidence marker without source metadata) upgrades
    in place: the marker row survives and the new columns arrive as NULL."""
    from scripts.n09_refactor_e2e import materialize_historical_schema, _insert_historical_row

    path = tmp_path / "app.db"
    materialize_historical_schema(path, 12)
    connection = sqlite3.connect(path)
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        _insert_historical_row(connection, "crawler_tasks", {
            "id": "task-v12", "platform": "xhs", "crawler_type": "search", "input": "legacy",
            "configuration_json": "{}", "status": "completed",
            "created_at": "2026-10-05T00:00:00+00:00", "updated_at": "2026-10-05T00:00:00+00:00",
            "output_directory": "historical-data/tasks/task-v12",
        })
        connection.execute(
            """INSERT INTO evidence_datasets
               (task_id, dataset_type, dataset_id, status, captured_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            ("task-v12", "contents", "dataset-v12", "verified",
             "2026-10-05T00:00:00+00:00", "2026-10-05T00:00:00+00:00"),
        )
        connection.commit()
    finally:
        connection.close()
    migrated = SQLiteTaskRepository(path)
    assert migrated.SCHEMA_VERSION == 16
    evidence = SQLiteEvidenceRepository(path)
    with sqlite3.connect(path) as connection:
        dataset_id = connection.execute(
            "SELECT dataset_id FROM evidence_datasets WHERE legacy_dataset_id='dataset-v12'"
        ).fetchone()[0]
    marker = evidence.get_dataset_marker(dataset_id)
    assert marker is not None and marker["status"] == "verified"
    assert marker["legacy_dataset_id"] == "dataset-v12"
    assert marker["source_size"] is None and marker["source_mtime_ns"] is None
    manifest = evidence.get_capture_manifest(dataset_id)
    assert manifest is None  # the historical marker predates the manifest contract


# ------------------------------------------------------------- concurrency

def test_concurrent_capture_of_same_dataset_never_duplicates_or_partials(tmp_path):
    repository = SQLiteTaskRepository(tmp_path / "app.db")
    task = make_task(repository, tmp_path, task_id="task-concurrent")
    from datetime import datetime, timezone
    from backend.result import ResultFile, TaskResult
    from backend.result_repository import SQLiteResultRepository

    captured_at = datetime(2026, 10, 5, tzinfo=timezone.utc)
    dataset_id = "dataset-concurrent"
    SQLiteResultRepository(repository.path).save(TaskResult(
        "result-concurrent", task.id, task.platform, task.crawler_type,
        task.status.value, ResultStatus.AVAILABLE, captured_at,
        files=[ResultFile(
            dataset_id, "result-concurrent", task.id, "contents", "jsonl",
            tmp_path / "results" / "concurrent.jsonl", 0, captured_at,
        )],
    ))

    def version(ordinal):
        return EvidenceVersion(
            evidence_version_id=f"evidencev_conc_{ordinal}",
            evidence_id=f"xhs:contents:{ordinal}",
            schema_version=1,
            platform="xhs",
            dataset_type="contents",
            platform_record_id=str(ordinal),
            logical_identity=f"xhs:contents:{ordinal}",
            task_id=task.id,
            dataset_id=dataset_id,
            record_ordinal=ordinal,
            engine_id=None,
            engine_version=None,
            operation="search",
            captured_at=datetime(2026, 10, 5, tzinfo=timezone.utc),
            content_hash="b" * 64,
            integrity_status=EvidenceIntegrityStatus.VERIFIED.value,
            snapshot_json=json.dumps({"content": f"Body {ordinal}"}),
            created_at=datetime(2026, 10, 5, tzinfo=timezone.utc),
        )

    evidence = SQLiteEvidenceRepository(repository.path)
    versions = [version(ordinal) for ordinal in range(3)]
    barrier = threading.Barrier(2)
    outcomes: list[str] = []
    errors: list[BaseException] = []

    def capture():
        barrier.wait()
        try:
            outcomes.append(evidence.commit_capture(
                dataset_id,
                task_id=task.id,
                dataset_type="contents",
                status=EvidenceIntegrityStatus.VERIFIED.value,
                captured_at=captured_at,
                versions=versions,
            ))
        except BaseException as exc:  # noqa: BLE001 - collected for the assert below
            errors.append(exc)

    threads = [threading.Thread(target=capture) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert errors == []
    assert sorted(outcomes) == ["created", "unchanged"]
    # No duplicate versions, no partial marker, final state verified.
    assert len(evidence.list_versions(dataset_id)) == 3
    assert evidence.dataset_status(dataset_id) == (
        EvidenceIntegrityStatus.VERIFIED.value, 3,
    )
    for verification in evidence.verifications_for_dataset(dataset_id).values():
        assert verification.integrity_status == EvidenceIntegrityStatus.VERIFIED.value


# ------------------------------------------------------- snapshot projection

def test_snapshot_projection_matches_legacy_normalize_shape(tmp_path):
    from backend.platforms import get_platform_adapter
    from backend.evidence import snapshot_projection

    adapter = get_platform_adapter("xhs")
    raw = record("shape")
    snapshot = build_evidence_snapshot(
        adapter, "contents", raw, task_id="t", dataset_id="d", ordinal=0,
        engine_id=None, engine_version=None, operation="search",
        captured_at=__import__("datetime").datetime(2026, 10, 5),
        content_hash="c" * 64, capture_id="d",
    )
    normalized, projected_raw = snapshot_projection(adapter, "contents", snapshot)
    assert normalized == adapter.normalize_result("contents", raw)
    assert projected_raw == raw
