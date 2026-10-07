"""N09 versioned Evidence regression and contract tests.

R04 failure modes were first reproduced against the pre-N09 Result Center
(path + record range could not prove record content; replacement/reorder/
truncation were served silently as "available" - see docs/EVIDENCE.md).
These tests encode the N09 contract.
"""
import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from backend.api import create_app
from backend.contract import CrawlerRequest
from backend.evidence import (
    MAX_EVIDENCE_RECORD_BYTES,
    EvidenceIntegrityStatus,
    build_evidence_snapshot,
    logical_identity,
    occurrence_identity,
    parse_published_time,
    source_identity_key,
)
from backend.evidence_repository import SQLiteEvidenceRepository
from backend.result_service import ResultService
from backend.task import CrawlerTask, TaskStatus, utc_now
from backend.task_service import TaskService
from tests.test_results import make_result_service, make_task
from tests.test_tasks import FakeEngine

TOKEN = "evidence-test-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def capture_records(service, task, records, path):
    service.begin_capture(task)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records), encoding="utf-8")
    return service.finish_capture(task)


def save_legacy_result_file(service, task, path, records):
    """Persist a pre-N09 legacy ResultFile (evidence_mode='legacy').

    Legacy classification comes from the DATABASE row (as the v14 migration
    backfilled it), never from runtime state: N09+ ResultFiles are managed
    from creation, and the only way a legacy row exists is having been
    created pre-Evidence.
    """
    from datetime import datetime, timezone

    from backend.result import EVIDENCE_MODE_LEGACY, ResultFile, ResultStatus, TaskResult

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records),
        encoding="utf-8",
    )
    now = datetime.now(timezone.utc)
    file = ResultFile(
        "dataset-legacy-" + task.id, "result-legacy-" + task.id, task.id, "contents", "jsonl",
        path, path.stat().st_size, now, record_count=len(records), evidence_mode=EVIDENCE_MODE_LEGACY,
    )
    service.repository.save(TaskResult(
        "result-legacy-" + task.id, task.id, task.platform, task.crawler_type,
        task.status.value, ResultStatus.AVAILABLE, now, files=[file],
    ))
    return file


def record(value, **extra):
    return {"note_id": value, "title": f"Title {value}", "desc": f"Body {value}",
            "note_url": "https://example.test/" + str(value), **extra}


def evidence_repo(service):
    return SQLiteEvidenceRepository(service.task_repository.path)


def row_snapshot(repository, task, dataset_type, ordinal):
    rows = repository.list_for_dataset(task.id, dataset_type)
    match = [row for row in rows if row.record_ordinal == ordinal]
    assert match, f"no evidence row for ordinal {ordinal}"
    return match[0]


def evidence_id_of(platform, dataset_type, record_id, task_id="t", ordinal=0, seen=None, capture_id="dataset-x"):
    """Expected occurrence evidence identity: the opaque ``occ:<digest>`` form.

    OccurrenceIdentity derives from (SourceIdentity digest, captureId,
    absolute ordinal) - no string-suffix markers.
    """
    _, evidence_id, _ = occurrence_identity(
        platform, dataset_type, record_id, task_id, ordinal, capture_id
    )
    return evidence_id


def logical_identity_of(platform, dataset_type, record_id, task_id="t", ordinal=0):
    base, _ = logical_identity(platform, dataset_type, record_id, task_id, ordinal)
    return base


# ---------------------------------------------------------------- R04 cases

def test_r04_replacement_detects_changed_and_keeps_snapshot(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path)
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-09-14.jsonl"
    result = capture_records(service, task, [record("A")], path)
    path.write_text(json.dumps(record("B")) + "\n", encoding="utf-8")

    rows, total = service.get_records(task.id, result.files[0].id)
    evidence = rows[0].evidence
    assert total == 1
    assert evidence.integrity_status == EvidenceIntegrityStatus.CHANGED.value
    assert evidence.evidence_id == evidence_id_of("xhs", "contents", "A", capture_id=result.files[0].id)
    # Historical read contract: the projection shows snapshot A, never the
    # mutated source B; the mutation only surfaces through the status.
    assert rows[0].normalized["content"] == "Body A"
    assert rows[0].raw.get("note_id") == "A"
    # The immutable snapshot still holds what Task A actually captured.
    stored = evidence_repo(service).get(evidence.evidence_version_id)
    assert stored.content_hash is not None and stored.snapshot()["content"] == "Body A"
    assert stored.snapshot()["platformRecordId"] == "A"
    # The version row keeps its capture-time status; the CURRENT observation
    # lives in the verification row.
    assert stored.integrity_status == EvidenceIntegrityStatus.VERIFIED.value
    verification = evidence_repo(service).get_verification(evidence.evidence_version_id)
    assert verification.integrity_status == EvidenceIntegrityStatus.CHANGED.value
    assert evidence_repo(service).dataset_status(task.id, "contents")[0] == EvidenceIntegrityStatus.CHANGED.value
    assert service.get_task_result(task.id).status.value == "available"


def test_r04_reorder_flags_each_affected_record(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path)
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-09-15.jsonl"
    capture_records(service, task, [record(v) for v in ("A", "B", "C")], path)
    path.write_text("".join(json.dumps(record(v)) + "\n" for v in ("B", "A", "C")), encoding="utf-8")

    rows, total = service.get_records(task.id, service.repository.get_for_task(task.id).files[0].id)
    assert total == 3
    # Only ordinals whose content actually moved are flagged; C stayed in place.
    assert [row.evidence.integrity_status for row in rows] == [
        EvidenceIntegrityStatus.CHANGED.value,
        EvidenceIntegrityStatus.CHANGED.value,
        EvidenceIntegrityStatus.VERIFIED.value,
    ]
    # The projection still shows the captured order/content from snapshots,
    # never the reordered current source (B, A, C).
    assert [row.normalized["content"] for row in rows] == ["Body A", "Body B", "Body C"]
    assert [row.raw.get("note_id") for row in rows] == ["A", "B", "C"]
    stored = evidence_repo(service).list_for_dataset(task.id, "contents")
    assert [row.snapshot()["content"] for row in stored] == ["Body A", "Body B", "Body C"]


def test_r04_truncate_marks_removed_records_missing(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path)
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-09-16.jsonl"
    result = capture_records(service, task, [record(v) for v in ("A", "B", "C")], path)
    path.write_text(json.dumps(record("A")) + "\n", encoding="utf-8")

    # Truncated-away records stay readable from their snapshots with a
    # missing current observation; the Result Center never silently loses
    # them, but it also never claims they are still verified.
    rows, total = service.get_records(task.id, result.files[0].id)
    assert total == 3
    assert [row.normalized["content"] for row in rows] == ["Body A", "Body B", "Body C"]
    assert [row.evidence.integrity_status for row in rows] == [
        EvidenceIntegrityStatus.VERIFIED.value,
        EvidenceIntegrityStatus.MISSING.value,
        EvidenceIntegrityStatus.MISSING.value,
    ]
    verifications = evidence_repo(service).verifications_for_dataset(task.id, "contents")
    stored = {row.record_ordinal: row for row in evidence_repo(service).list_for_dataset(task.id, "contents")}
    assert verifications[stored[1].evidence_version_id].integrity_status == EvidenceIntegrityStatus.MISSING.value
    assert verifications[stored[2].evidence_version_id].integrity_status == EvidenceIntegrityStatus.MISSING.value
    assert stored[0].snapshot()["content"] == "Body A"
    assert evidence_repo(service).dataset_status(task.id, "contents")[0] == EvidenceIntegrityStatus.MISSING.value


def test_r04_append_keeps_old_range_verified(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path)
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-09-17.jsonl"
    result = capture_records(service, task, [record(v) for v in ("A", "B")], path)
    path.write_text("".join(json.dumps(record(v)) + "\n" for v in ("A", "B", "C", "D")), encoding="utf-8")

    rows, total = service.get_records(task.id, result.files[0].id)
    assert total == 2
    assert [row.evidence.integrity_status for row in rows] == [EvidenceIntegrityStatus.VERIFIED.value] * 2
    assert [row.normalized["id"] for row in rows] == ["A", "B"]


def test_r04_same_path_rewrite_is_never_taken_as_original(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path)
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-09-18.jsonl"
    result = capture_records(service, task, [record("A")], path)
    before = evidence_repo(service).list_for_dataset(task.id, "contents")
    path.write_text(json.dumps(record("B")) + "\n", encoding="utf-8")

    # Reading the changed source surfaces the mutation honestly.
    rows, _ = service.get_records(task.id, result.files[0].id)
    assert rows[0].evidence.integrity_status == EvidenceIntegrityStatus.CHANGED.value

    # Re-capture never launders the mutated content into a new original
    # version: the same immutable row keeps snapshot A and its capture-time
    # status; the CURRENT changed observation lives in the verification row.
    service.begin_capture(task)
    service.finish_capture(task)
    after = evidence_repo(service).list_for_dataset(task.id, "contents")
    assert [row.evidence_version_id for row in before] == [row.evidence_version_id for row in after]
    assert after[0].snapshot()["content"] == "Body A"
    assert after[0].integrity_status == EvidenceIntegrityStatus.VERIFIED.value
    verification = evidence_repo(service).get_verification(after[0].evidence_version_id)
    assert verification.integrity_status == EvidenceIntegrityStatus.CHANGED.value


def test_r04_legacy_rows_are_legacy_unverifiable_not_verified(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path)
    # A pre-N09 deployment row: evidence_mode='legacy' in the DATABASE (as
    # the v14 migration backfilled it).  Legacy classification comes from
    # the row, never from runtime state.
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-09-19.jsonl"
    file = save_legacy_result_file(service, task, path, [record("A")])
    assert evidence_repo(service).list_for_dataset(task.id, "contents") == []
    assert evidence_repo(service).dataset_status(task.id, "contents") == (
        EvidenceIntegrityStatus.LEGACY_UNVERIFIABLE.value, 0,
    )

    rows, total = service.get_records(task.id, file.id)
    assert total == 1 and rows[0].evidence is None

    task_service = TaskService(repository, FakeEngine(), tmp_path / "data", result_service=service)
    with TestClient(create_app(task_service, TOKEN)) as client:
        summary = client.get("/api/tasks/" + task.id + "/results", headers=AUTH).json()
        assert summary["datasets"][0]["evidenceStatus"] == EvidenceIntegrityStatus.LEGACY_UNVERIFIABLE.value
        page = client.get(
            f"/api/tasks/{task.id}/results/{file.id}/records", headers=AUTH
        ).json()
        assert page["items"][0]["evidence"] is None


# ------------------------------------------------------------- identity rules

def test_identity_real_id_and_fallback_use_separate_namespaces(tmp_path):
    task_id = "task-identity"
    digest = source_identity_key("bili", "contents", "8903802")
    assert logical_identity("bili", "contents", "8903802", task_id, 3) == (
        f"bili:contents:{digest}", "8903802",
    )
    assert logical_identity("xhs", "contents", None, task_id, 7) == ("internal:task-identity:contents:7", None)
    assert logical_identity("xhs", "contents", "", task_id, 7) == ("internal:task-identity:contents:7", None)
    # A real ID crafted to look like the fallback or like a duplicate suffix
    # lives behind its own digest and can never collide with either: the
    # platform-ID namespace is structurally separated from internal ids and
    # from synthetic #occ: markers.
    crafted = f"internal:{task_id}:contents:7"
    identity, candidate = logical_identity("xhs", "contents", crafted, task_id, 7)
    assert identity == f"xhs:contents:{source_identity_key('xhs', 'contents', crafted)}"
    assert candidate == crafted
    assert identity != f"internal:{task_id}:contents:7"


def test_identity_missing_duplicate_and_pagination_are_distinct(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path)
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-09-20.jsonl"
    records = [
        {"title": "Missing id", "desc": "first"},
        {"note_id": "dup", "title": "Dup one", "desc": "second"},
        {"note_id": "dup", "title": "Dup two", "desc": "third"},
    ]
    result = capture_records(service, task, records, path)

    rows, total = service.get_records(task.id, result.files[0].id)
    identities = [row.evidence.logical_identity for row in rows]
    assert total == 3
    assert identities[0] == f"internal:{task.id}:contents:0"
    # Duplicate platform IDs get deterministic #occ:<absolute ordinal> segments
    # at capture: the first keeps the base identity, later ones are unique.
    dup_digest = source_identity_key("xhs", "contents", "dup")
    assert identities[1] == f"xhs:contents:{dup_digest}"
    assert identities[2] == f"xhs:contents:{dup_digest}"
    assert len(set(identities)) == 2  # base logical identity is shared by duplicates
    evidence_ids = [row.evidence.evidence_id for row in rows]
    assert len(set(evidence_ids)) == 3  # evidence ids stay occurrence-unique
    # Every capture row stays individually addressable despite the duplicate ID:
    # the occurrence digest is derived from (source digest, captureId, absolute
    # ordinal) - no string-suffix markers, structurally collision-free.
    versions = evidence_repo(service).list_for_dataset(task.id, "contents")
    file_id = result.files[0].id
    assert len({row.evidence_version_id for row in versions}) == 3
    assert len({row.evidence_id for row in versions}) == 3
    assert versions[0].snapshot()["platformRecordId"] is None
    assert versions[1].snapshot()["platformRecordId"] == "dup"
    assert versions[1].evidence_id == evidence_id_of("xhs", "contents", "dup", task.id, 1, capture_id=file_id)
    assert versions[2].evidence_id == evidence_id_of("xhs", "contents", "dup", task.id, 2, capture_id=file_id)
    assert versions[1].evidence_id != versions[2].evidence_id


def test_identity_same_platform_id_across_tasks_and_engines_is_preserved(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task_a = make_task(repository, tmp_path, task_id="task-engine-a", platform="bili")
    task_b = make_task(repository, tmp_path, task_id="task-engine-b", platform="bili")
    path_a = engine_root / "data" / "bili" / "jsonl" / "search_videos_2026-09-21.jsonl"
    path_b = engine_root / "data" / "bili" / "jsonl" / "search_videos_2026-09-22.jsonl"
    raw = {"video_id": "BV-shared", "title": "Shared", "nickname": "Author"}
    capture_records(service, task_a, [raw], path_a)
    capture_records(service, task_b, [raw], path_b)

    versions = evidence_repo(service).list_for_dataset(task_a.id, "contents")
    other = evidence_repo(service).list_for_dataset(task_b.id, "contents")
    assert len(versions) == 1 and len(other) == 1
    # Same logical SOURCE identity across engines (digest has no engine or
    # task component); the OccurrenceIdentity stays capture-local (captureId
    # is part of it), so the evidence IDs differ across captures while the
    # source identity is shared.  Distinct immutable capture rows: nothing
    # merged away.
    assert versions[0].logical_identity == other[0].logical_identity
    assert versions[0].evidence_id != other[0].evidence_id
    assert versions[0].evidence_id == evidence_id_of(
        "bili", "contents", "BV-shared", task_a.id, 0, capture_id=versions[0].dataset_id
    )
    assert versions[0].evidence_version_id != other[0].evidence_version_id
    assert versions[0].task_id != other[0].task_id


def test_identity_different_platform_and_dataset_same_raw_id_do_not_merge(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-platform", platform="xhs")
    task_dy = make_task(repository, tmp_path, task_id="task-platform-dy", platform="dy")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-09-23.jsonl"
    path_dy = engine_root / "data" / "douyin" / "jsonl" / "search_contents_2026-09-24.jsonl"
    capture_records(service, task, [record("same-id")], path)
    capture_records(service, task_dy, [{"aweme_id": "same-id", "desc": "Dy"}], path_dy)

    xhs = evidence_repo(service).list_for_dataset(task.id, "contents")
    dy = evidence_repo(service).list_for_dataset(task_dy.id, "contents")
    assert xhs[0].evidence_id == evidence_id_of("xhs", "contents", "same-id", task.id, 0, capture_id=xhs[0].dataset_id)
    assert dy[0].evidence_id == evidence_id_of("dy", "contents", "same-id", task_dy.id, 0, capture_id=dy[0].dataset_id)


def test_identity_comment_dataset_shares_platform_record_id_space(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-comments")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_comments_2026-09-25.jsonl"
    capture_records(service, task, [{"comment_id": "same-id", "content": "comment"}], path)

    rows = evidence_repo(service).list_for_dataset(task.id, "comments")
    assert rows[0].evidence_id == evidence_id_of("xhs", "comments", "same-id", task.id, 0, capture_id=rows[0].dataset_id)


# --------------------------------------------------- time / metrics / relations

def test_time_published_collected_raw_timezone_and_precision(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-time")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-09-26.jsonl"
    records = [
        {"note_id": "epoch", "desc": "e", "create_time": 1750000000},
        {"note_id": "day", "desc": "d", "create_time": "2026-08-23"},
        {"note_id": "second", "desc": "s", "create_time": "2026-08-23 12:34:56"},
        {"note_id": "zoned", "desc": "z", "create_time": "2026-08-23T12:34:56+08:00"},
        {"note_id": "odd", "desc": "o", "create_time": "3天前"},
        {"note_id": "none", "desc": "n"},
    ]
    capture_records(service, task, records, path)

    snapshots = [row.snapshot() for row in evidence_repo(service).list_for_dataset(task.id, "contents")]
    by_id = {snapshot["platformRecordId"]: snapshot for snapshot in snapshots}
    epoch = by_id["epoch"]
    assert epoch["timePrecision"] == "second" and epoch["timezone"] == "UTC"
    assert epoch["publishedAt"].startswith("2025-06-15T") and epoch["publishedAtRaw"] == "1750000000"
    assert epoch["collectedAt"] if "collectedAt" in epoch else epoch["capturedAt"] != epoch["publishedAt"]
    day = by_id["day"]
    assert day["timePrecision"] == "day" and day["timezone"] is None
    assert day["publishedAt"] == "2026-08-23T00:00:00"
    assert by_id["second"]["timePrecision"] == "second"
    assert by_id["zoned"]["timezone"] == "+08:00"
    odd = by_id["odd"]
    assert odd["publishedAt"] is None and odd["publishedAtRaw"] == "3天前"
    assert odd["timePrecision"] == "unknown"
    assert by_id["none"]["publishedAt"] is None and by_id["none"]["publishedAtRaw"] is None
    # collectedAt is the capture time, never the publish time.
    for snapshot in snapshots:
        assert snapshot["capturedAt"] != snapshot["publishedAt"]


def test_parse_published_time_epoch_millis_and_unparseable():
    assert parse_published_time(1750000000000)["publishedAt"] is not None
    assert parse_published_time(1750000000000)["timePrecision"] == "second"
    assert parse_published_time(42)["publishedAt"] is None
    assert parse_published_time(True)["publishedAt"] is None
    assert parse_published_time("昨天下午") == {
        "publishedAt": None, "publishedAtRaw": "昨天下午", "timezone": None, "timePrecision": "unknown",
    }


def test_metrics_zero_missing_raw_and_parsed_are_distinct(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-metrics")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-09-27.jsonl"
    records = [
        {"note_id": "zero", "desc": "z", "liked_count": 0},
        {"note_id": "missing", "desc": "m"},
        {"note_id": "wan", "desc": "w", "liked_count": "1.2万"},
        {"note_id": "plain", "desc": "p", "liked_count": "1234"},
        {"note_id": "vague", "desc": "v", "liked_count": "一万多"},
    ]
    capture_records(service, task, records, path)

    snapshots = [row.snapshot() for row in evidence_repo(service).list_for_dataset(task.id, "contents")]
    by_id = {snapshot["platformRecordId"]: snapshot for snapshot in snapshots}

    def metric(snapshot_id, name):
        return next(item for item in by_id[snapshot_id]["metrics"] if item["name"] == name)

    zero = metric("zero", "likes")
    assert zero["value"] == 0 and zero["missing"] is False
    assert metric("missing", "likes")["missing"] is True and metric("missing", "likes")["value"] is None
    wan = metric("wan", "likes")
    assert wan["value"] == 12000 and wan["raw"] == "1.2万" and wan["missing"] is False
    plain = metric("plain", "likes")
    assert plain["value"] == 1234 and plain["raw"] == "1234"
    vague = metric("vague", "likes")
    assert vague["value"] is None and vague["raw"] == "一万多"
    for snapshot in snapshots:
        for item in snapshot["metrics"]:
            assert set(item) == {"name", "value", "raw", "unit", "missing", "observedAt"}
            assert item["observedAt"] == snapshot["capturedAt"]


def test_relations_preserved_and_source_url_sanitized(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-relations")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_comments_2026-09-28.jsonl"
    raw = {
        "comment_id": "comment-1",
        "note_id": "content-9",
        "parent_comment_id": "comment-0",
        "user_id": "creator-4",
        "content": "A comment",
        "note_url": "https://example.test/note?xsec_token=secret-token&public=kept",
    }
    capture_records(service, task, [raw], path)

    snapshot = evidence_repo(service).list_for_dataset(task.id, "comments")[0].snapshot()
    assert snapshot["relations"]["contentId"] == "content-9"
    assert snapshot["relations"]["parentId"] == "comment-0"
    assert snapshot["relations"]["creatorId"] == "creator-4"
    assert snapshot["relations"]["sourceUrl"] == "https://example.test/note?xsec_token=***&public=kept"
    assert snapshot["relations"]["sourceUrl"] is not None and "secret-token" not in json.dumps(snapshot)


# ----------------------------------------------------- idempotent capture

def test_idempotent_recapture_does_not_multiply_versions(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-idempotent")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-09-29.jsonl"
    capture_records(service, task, [record("A")], path)
    service.begin_capture(task)
    service.finish_capture(task)

    rows = evidence_repo(service).list_for_dataset(task.id, "contents")
    assert len(rows) == 1
    assert rows[0].integrity_status == EvidenceIntegrityStatus.VERIFIED.value


# ------------------------------------------------------------ security/bounds

def test_snapshot_is_sanitized_and_bounded(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-sanitized")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-09-30.jsonl"
    secret = "evidence-secret-must-not-persist"
    capture_records(service, task, [{
        "note_id": "safe", "desc": "safe body",
        "xsec_token": secret, "Cookie": secret, "web_session": secret,
        "note_url": f"https://example.test/note?access_token={secret}&public=kept",
    }], path)

    row = evidence_repo(service).list_for_dataset(task.id, "contents")[0]
    persisted = json.dumps(row.snapshot())
    assert secret not in persisted
    assert row.snapshot()["rawSanitized"]["xsec_token"] == "***"


def test_oversized_record_is_unverifiable_without_oom(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-oversized")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-01.jsonl"
    huge = {"note_id": "huge", "desc": "x" * (MAX_EVIDENCE_RECORD_BYTES + 1024)}
    result = capture_records(service, task, [huge], path)

    row = evidence_repo(service).list_for_dataset(task.id, "contents")[0]
    assert row.content_hash is None
    assert row.integrity_status == EvidenceIntegrityStatus.UNVERIFIABLE.value
    assert row.snapshot()["snapshotTruncated"] is True
    rows, total = service.get_records(task.id, result.files[0].id)
    assert total == 1
    assert rows[0].evidence.integrity_status == EvidenceIntegrityStatus.UNVERIFIABLE.value


def test_xlsx_dataset_is_unverifiable_not_legacy(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-xlsx", save="excel")
    service.begin_capture(task)
    workbook = engine_root / "data" / "xhs" / "xhs_search_20260901_120000.xlsx"
    workbook.parent.mkdir(parents=True)
    workbook.write_bytes(b"fake workbook")
    service.finish_capture(task)

    assert evidence_repo(service).dataset_status(task.id, "workbook") == (
        EvidenceIntegrityStatus.UNVERIFIABLE.value, 0,
    )
    task_service = TaskService(repository, FakeEngine(), tmp_path / "data", result_service=service)
    with TestClient(create_app(task_service, TOKEN)) as client:
        summary = client.get("/api/tasks/" + task.id + "/results", headers=AUTH).json()
        assert summary["datasets"][0]["evidenceStatus"] == EvidenceIntegrityStatus.UNVERIFIABLE.value


# --------------------------------------------------- Result Center compatibility

def test_result_center_preview_search_pagination_and_export_still_work(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-compat")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-02.jsonl"
    result = capture_records(service, task, [record(str(index)) for index in range(3)], path)

    page, total = service.get_records(task.id, result.files[0].id, offset=1, limit=1)
    assert total == 3 and page[0].normalized["id"] == "1"
    assert page[0].evidence.provenance.record_ordinal == 1
    searched, total = service.get_records(task.id, result.files[0].id, query="title 2")
    assert total == 1 and searched[0].normalized["id"] == "2"
    export, count = service.export(task.id, result.files[0].id, "jsonl")
    assert count == 3 and "Body 1" in export.read_text(encoding="utf-8")


def test_evidence_api_projection_through_authenticated_endpoints(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-api")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-03.jsonl"
    result = capture_records(service, task, [record("A")], path)
    task_service = TaskService(repository, FakeEngine(), tmp_path / "data", result_service=service)

    with TestClient(create_app(task_service, TOKEN)) as client:
        summaries = client.get("/api/results", headers=AUTH).json()
        dataset = summaries[0]["datasets"][0]
        assert dataset["evidenceStatus"] == EvidenceIntegrityStatus.VERIFIED.value
        assert dataset["evidenceVersions"] == 1
        page = client.get(
            f"/api/tasks/{task.id}/results/{result.files[0].id}/records", headers=AUTH
        ).json()
        item = page["items"][0]
        assert item["evidence"]["evidenceId"] == evidence_id_of("xhs", "contents", "A", capture_id=result.files[0].id)
        assert item["evidence"]["integrityStatus"] == EvidenceIntegrityStatus.VERIFIED.value
        assert item["evidence"]["provenance"]["taskId"] == task.id
        assert item["evidence"]["provenance"]["recordOrdinal"] == 0


# ------------------------------------------------------- analysis SourceRef

def test_analysis_sources_anchor_evidence_and_fix_identity_collisions(tmp_path):
    from backend.analysis_service import AnalysisService, AnalysisRequest

    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-analysis")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-04.jsonl"
    records = [
        {"note_id": "record-1", "title": "Real record-1", "desc": "first"},
        {"note_id": "dup", "title": "Dup one", "desc": "second"},
        {"note_id": "dup", "title": "Dup two", "desc": "third"},
    ]
    result = capture_records(service, task, records, path)
    # Capture happens before the FakeModel is built: the occurrence
    # identities depend on the actual capture id (result file id).
    file_id = result.files[0].id
    record_one = evidence_id_of("xhs", "contents", "record-1", task.id, 0, capture_id=file_id)
    dup_base = evidence_id_of("xhs", "contents", "dup", task.id, 1, capture_id=file_id)
    dup_second = evidence_id_of("xhs", "contents", "dup", task.id, 2, capture_id=file_id)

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
                        "sourceRecordIds": [record_one, dup_base, dup_second],
                    }], "warnings": [],
                }), finish_reason="stop", usage=ModelUsage(),
            )

    result = asyncio.run(AnalysisService(FakeModel(), service).analyze(
        AnalysisRequest(taskId=task.id, datasetId=file_id, analysisGoal="check identity"),
    ))
    sources = {source.record_id: source for source in result.sources}
    assert len(sources) == 3
    # Analysis cites the Evidence evidence ID directly; duplicates are
    # already unique at capture, so no temporary collision repair is needed.
    assert sources[record_one].evidence_version_id is not None
    assert dup_base in sources and dup_second in sources
    for source in result.sources:
        assert source.integrity_status == EvidenceIntegrityStatus.VERIFIED.value
        assert source.evidence_id is not None


def test_analysis_legacy_records_get_internal_fallback_ids(tmp_path):
    from backend.analysis_service import AnalysisService, AnalysisRequest

    class FakeModel:
        def __init__(self, record_ids):
            self.record_ids = record_ids

        async def complete(self, request):
            from backend.model_adapter import ModelProvider, ModelResponse, ModelUsage
            return ModelResponse(
                provider=ModelProvider.OPENAI, model="fake", text=json.dumps({
                    "summary": "ok", "findings": [{
                        "observation": "seen", "inference": None,
                        "sourceRecordIds": self.record_ids,
                    }], "warnings": [],
                }), finish_reason="stop", usage=ModelUsage(),
            )

    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-legacy-analysis")
    # A pre-N09 legacy row (evidence_mode='legacy' in the database); the
    # legacy reader serves source records with NO evidence anchoring.
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-05.jsonl"
    file = save_legacy_result_file(service, task, path, [
        {"title": "missing id", "desc": "first"},
        {"note_id": "record-0", "title": "collides with fallback style", "desc": "second"},
    ])
    expected = [
        f"internal:{task.id}:{file.id}:0",
        "record-0",
    ]

    analyzed = asyncio.run(AnalysisService(FakeModel(expected), service).analyze(
        AnalysisRequest(taskId=task.id, datasetId=file.id,
                        analysisGoal="check legacy ids"),
    ))
    ids = [source.record_id for source in analyzed.sources]
    assert len(ids) == len(set(ids)) == 2
    assert ids[0].startswith("internal:") and "record-0" in ids
    assert all(source.evidence_id is None for source in analyzed.sources)


def test_evidence_failures_never_break_result_center(tmp_path):
    from backend.result import EVIDENCE_MODE_LEGACY, ResultStatus

    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-resilient")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-06.jsonl"

    class BrokenEvidenceRepository:
        def list_for_dataset(self, *arguments):
            raise RuntimeError("evidence read failed")

        def get_managed_dataset(self, *arguments):
            raise RuntimeError("evidence read failed")

    # LEGACY datasets never touch the Evidence layer at all: a broken
    # evidence repository must not break their Result Center reads.
    # (A MANAGED dataset with a broken repository fails closed with
    # EvidenceUnavailable - covered by the N09-RF invariant suite.)
    file = save_legacy_result_file(service, task, path, [record("A")])
    service.evidence_repository = BrokenEvidenceRepository()

    rows, total = service.get_records(task.id, file.id)
    assert total == 1 and rows[0].evidence is None
    assert service.get_task_result(task.id).status == ResultStatus.AVAILABLE


def test_build_evidence_snapshot_field_contract():
    from backend.platforms import get_platform_adapter
    from datetime import datetime, timezone

    snapshot = build_evidence_snapshot(
        get_platform_adapter("xhs"), "contents", {"note_id": "n1", "desc": "body", "liked_count": "2.5万"},
        task_id="task-x", dataset_id="dataset-x", ordinal=4, engine_id=None,
        engine_version=None, operation="search",
        captured_at=datetime(2026, 10, 5, 12, 0, tzinfo=timezone.utc),
        content_hash="abc",
    )
    assert snapshot["schemaVersion"] == 1
    assert snapshot["logicalIdentity"] == logical_identity_of("xhs", "contents", "n1")
    assert snapshot["evidenceId"] == evidence_id_of("xhs", "contents", "n1", "task-x", 4)
    assert snapshot["recordOrdinal"] == 4
    assert snapshot["taskId"] == "task-x" and snapshot["datasetId"] == "dataset-x"
    assert snapshot["metrics"][0]["value"] == 25000
    assert snapshot["contentHash"] == "abc"
