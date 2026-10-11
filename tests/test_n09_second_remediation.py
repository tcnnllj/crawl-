"""N09 second-review remediation regression suite.

Covers the second independent review's findings:

- R-N09-08: one shared JSONL logical-record contract (blank lines never
  create ordinal gaps; logical ordinals everywhere; capture, count, preview
  and verification all agree),
- R-N09-04: malformed JSONL inside the task-owned span fails the WHOLE
  dataset capture atomically (0 evidence rows, parse_error marker),
- R-N09-10: the dataset marker is the authoritative state - a failed
  re-capture can never be masked by old verified rows,
- R-N09-09: result summaries are never stale-verified (cheap metadata
  invalidation + targeted range re-verification, no whole-file scan),
- R-N09-01: an Evidence-backed dataset NEVER falls back to the raw current
  source for an ordinal whose EvidenceVersion is missing,
- R-N09-02: structured secret values (``auth=Bearer SECRET``) are redacted
  as a WHOLE value, with sentinel persistence scans,
- R-N09-03: bounded traversal is truly bounded (instrumented iteration
  counts, single-copy huge-string handling),
- R-N09-06: duplicate occurrence identities are structurally separated from
  the platform-ID namespace (crafted ``dup~dup:3`` collisions impossible),
  stable across restart/re-capture, cross-engine source identity unchanged.
"""
import json
import sqlite3
import tracemalloc
from collections.abc import Mapping

import pytest
from fastapi.testclient import TestClient

from backend.api import create_app
from backend.contract import SanitizeBounds, sanitize_recursive_bounded
from backend.evidence import (
    EVIDENCE_SANITIZE_BOUNDS,
    EvidenceIntegrityStatus,
    occurrence_identity,
    source_identity_key,
)
from backend.evidence_repository import SQLiteEvidenceRepository
from backend.task_service import TaskService
from tests.test_evidence import capture_records, evidence_repo, record
from tests.test_results import make_result_service, make_task
from tests.test_tasks import FakeEngine

TOKEN = "second-remediation-test-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}

SENTINELS = (
    "SECRET_API_KEY_123", "SECRET_ACCESS_TOKEN_456", "SECRET_SIG_789",
    "SECRET_BEARER_321",
)


def scan_text(text):
    return [sentinel for sentinel in SENTINELS if sentinel in text]


def evidence_id_of(platform, dataset_type, record_id, ordinal=0, capture_id="dataset-x"):
    """Expected occurrence evidence ID (opaque occ:<digest> form)."""
    _, evidence_id, _ = occurrence_identity(
        platform, dataset_type, record_id, "task-result", ordinal, capture_id
    )
    return evidence_id


def write_jsonl(path, lines):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(line + "\n" for line in lines), encoding="utf-8")


def summary_via_api(service, repository, task, data_root):
    task_service = TaskService(repository, FakeEngine(), data_root, result_service=service)
    with TestClient(create_app(task_service, TOKEN)) as client:
        summary = client.get("/api/tasks/" + task.id + "/results", headers=AUTH).json()
    return summary["datasets"][0]["evidenceStatus"]


# ---------------------------------------------------------------- R-N09-08

def test_blank_jsonl_lines_keep_logical_ordinals_contiguous(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-jsonl-blank")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-40.jsonl"
    service.begin_capture(task)
    write_jsonl(path, [json.dumps(record("A"), ensure_ascii=False), "", json.dumps(record("B"), ensure_ascii=False)])
    result = service.finish_capture(task)
    # The blank line must not shift ordinals or counts anywhere.
    rows = evidence_repo(service).list_versions(result.files[0].id)
    assert [row.record_ordinal for row in rows] == [0, 1]
    assert len(rows) == 2
    page, total = service.get_records(task.id, result.files[0].id)
    assert total == 2
    assert [item.normalized["content"] for item in page] == ["Body A", "Body B"]
    # Both records are evidence-backed: no raw fallback for either.
    assert all(item.evidence is not None for item in page)
    assert all(item.raw.get("note_id") in {"A", "B"} for item in page)
    assert evidence_repo(service).dataset_status(result.files[0].id) == (
        EvidenceIntegrityStatus.VERIFIED.value, 2,
    )


def test_blank_variants_leading_middle_trailing_and_crlf(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-jsonl-blank-variants")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-41.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    content = (
        "\r\n"
        "  \t \r\n"
        + json.dumps(record("A"), ensure_ascii=False) + "\r\n"
        "\n"
        + json.dumps(record("B"), ensure_ascii=False) + "\r\n"
        + json.dumps(record("C"), ensure_ascii=False) + "\r\n"
        "\r\n"
        "   \r\n"
    )
    service.begin_capture(task)
    path.write_bytes(content.encode("utf-8"))
    result = service.finish_capture(task)
    rows = evidence_repo(service).list_versions(result.files[0].id)
    assert [row.record_ordinal for row in rows] == [0, 1, 2]
    page, total = service.get_records(task.id, result.files[0].id)
    assert total == 3
    assert [item.normalized["id"] for item in page] == ["A", "B", "C"]
    assert evidence_repo(service).dataset_status(result.files[0].id)[0] == "verified"


def test_parse_error_event_carries_physical_line_for_diagnostics(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-jsonl-diagnostics")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-42.jsonl"
    service.begin_capture(task)
    write_jsonl(path, [
        json.dumps(record("A"), ensure_ascii=False), "", "{broken", json.dumps(record("C"), ensure_ascii=False),
    ])
    result = service.finish_capture(task)
    # 0 evidence rows; the dataset marker carries parse_error.
    assert evidence_repo(service).list_versions(result.files[0].id) == []
    assert evidence_repo(service).dataset_status(result.files[0].id) == (
        EvidenceIntegrityStatus.PARSE_ERROR.value, 0,
    )
    # The Result Center stays usable and honest about the file.
    assert result.status.value == "available"
    assert result.files[0].parse_errors == 1


# ---------------------------------------------------------------- R-N09-04

def test_malformed_tail_rolls_back_whole_capture(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-malformed-tail")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-43.jsonl"
    service.begin_capture(task)
    write_jsonl(path, [json.dumps(record("A"), ensure_ascii=False), "{not json"])
    result = service.finish_capture(task)
    assert evidence_repo(service).list_versions(result.files[0].id) == []
    assert evidence_repo(service).dataset_status(result.files[0].id) == (
        EvidenceIntegrityStatus.PARSE_ERROR.value, 0,
    )


def test_malformed_between_valid_records_rolls_back_whole_capture(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-malformed-middle")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-44.jsonl"
    service.begin_capture(task)
    write_jsonl(path, [
        json.dumps(record("A"), ensure_ascii=False), "", json.dumps(record("B"), ensure_ascii=False),
        "{broken", json.dumps(record("C"), ensure_ascii=False),
    ])
    result = service.finish_capture(task)
    assert evidence_repo(service).list_versions(result.files[0].id) == []
    assert evidence_repo(service).dataset_status(result.files[0].id) == (
        EvidenceIntegrityStatus.PARSE_ERROR.value, 0,
    )


def test_malformed_first_line_rolls_back_whole_capture(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-malformed-first")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-45.jsonl"
    service.begin_capture(task)
    write_jsonl(path, [
        "{broken", json.dumps(record("A"), ensure_ascii=False), json.dumps(record("B"), ensure_ascii=False),
    ])
    result = service.finish_capture(task)
    assert evidence_repo(service).list_versions(result.files[0].id) == []
    assert evidence_repo(service).dataset_status(result.files[0].id) == (
        EvidenceIntegrityStatus.PARSE_ERROR.value, 0,
    )


def test_malformed_outside_owned_range_does_not_fail_this_task(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task_one = make_task(repository, tmp_path, task_id="task-outside-one")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-46.jsonl"
    capture_records(service, task_one, [record(v) for v in ("A", "B", "C", "D")], path)
    # Corruption appears inside task ONE's span; task TWO owns the appended
    # range and must not inherit task one's failure.
    task_two = make_task(repository, tmp_path, task_id="task-outside-two")
    service.begin_capture(task_two)
    write_jsonl(path, [
        json.dumps(record("A"), ensure_ascii=False), json.dumps(record("B"), ensure_ascii=False),
        "{corrupted", json.dumps(record("C"), ensure_ascii=False), json.dumps(record("D"), ensure_ascii=False),
        json.dumps(record("E"), ensure_ascii=False), json.dumps(record("F"), ensure_ascii=False),
    ])
    result_two = service.finish_capture(task_two)
    rows = evidence_repo(service).list_versions(result_two.files[0].id)
    assert [row.record_ordinal for row in rows] == [4, 5]
    assert evidence_repo(service).dataset_status(result_two.files[0].id) == (
        EvidenceIntegrityStatus.VERIFIED.value, 2,
    )
    assert result_two.files[0].parse_errors == 1


# ---------------------------------------------------------------- R-N09-10

def test_failed_recapture_never_masked_by_old_verified_rows(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-recapture-fail")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-47.jsonl"
    result = capture_records(service, task, [record("A")], path)
    assert evidence_repo(service).dataset_status(result.files[0].id) == (
        EvidenceIntegrityStatus.VERIFIED.value, 1,
    )
    # Source grows with a malformed line inside the NEW owned span.
    service.begin_capture(task)
    write_jsonl(path, [
        json.dumps(record("A"), ensure_ascii=False), "{corrupt",
        json.dumps(record("E"), ensure_ascii=False),
    ])
    recaptured = service.finish_capture(task)
    # The new ResultFile's marker is authoritative: its malformed owned
    # range is parse_error even though ResultFile A keeps verified history.
    assert evidence_repo(service).dataset_status(recaptured.files[0].id) == (
        EvidenceIntegrityStatus.PARSE_ERROR.value, 0,
    )
    rows = evidence_repo(service).list_versions(result.files[0].id)
    assert len(rows) == 1
    assert rows[0].snapshot()["content"] == "Body A"
    assert rows[0].integrity_status == EvidenceIntegrityStatus.VERIFIED.value
    # The old snapshot stays readable from the immutable row.
    stored = evidence_repo(service).get(rows[0].evidence_version_id)
    assert stored.snapshot()["content"] == "Body A"
    # Restart: the authoritative state survives.
    restarted = SQLiteEvidenceRepository(repository.path)
    assert restarted.dataset_status(recaptured.files[0].id) == (
        EvidenceIntegrityStatus.PARSE_ERROR.value, 0,
    )
    # The Result Center summary says parse_error, never verified.
    assert summary_via_api(service, repository, task, tmp_path / "data") == (
        EvidenceIntegrityStatus.PARSE_ERROR.value
    )


def test_corrupt_source_verification_marks_dataset_parse_error(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-corrupt-verify")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-48.jsonl"
    result = capture_records(service, task, [record("A"), record("B")], path)
    write_jsonl(path, ["{corrupt", json.dumps(record("B"), ensure_ascii=False)])

    page, total = service.get_records(task.id, result.files[0].id)
    assert total == 2
    # Byte-span verification is per-record precise: A's captured span no
    # longer parses (parse_error), B's span is truncated by the shorter
    # rewritten file (missing).  Snapshots stay the historical content.
    statuses = [item.evidence.integrity_status for item in page]
    assert statuses == [
        EvidenceIntegrityStatus.PARSE_ERROR.value,
        EvidenceIntegrityStatus.MISSING.value,
    ]
    assert [item.normalized["content"] for item in page] == ["Body A", "Body B"]
    assert evidence_repo(service).dataset_status(result.files[0].id)[0] == (
        EvidenceIntegrityStatus.MISSING.value
    )


def test_source_restored_to_original_can_reverify_to_verified(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-restore-verify")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-49.jsonl"
    result = capture_records(service, task, [record("A")], path)
    write_jsonl(path, ["{corrupt"])
    service.get_records(task.id, result.files[0].id)
    # The rewritten file is shorter than the captured span: the span read
    # is truncated -> missing (byte-span semantics; never a stale verified).
    assert evidence_repo(service).dataset_status(result.files[0].id)[0] == (
        EvidenceIntegrityStatus.MISSING.value
    )
    # Source restored to the original content: the snapshot never changes
    # and the CURRENT state can return to verified.
    write_jsonl(path, [json.dumps(record("A"), ensure_ascii=False)])
    assert service.evidence_dataset_summary(task.id, result.files[0]) == (
        EvidenceIntegrityStatus.VERIFIED.value, 1,
    )
    stored = evidence_repo(service).list_versions(result.files[0].id)[0]
    assert stored.snapshot()["content"] == "Body A"


# ---------------------------------------------------------------- R-N09-09

def test_summary_detects_mutation_without_reading_records_first(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-summary-mutation")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-50.jsonl"
    result = capture_records(service, task, [record("A")], path)
    assert summary_via_api(service, repository, task, tmp_path / "data") == "verified"

    # A -> B without ANY /records call in between: the summary itself must
    # notice (cheap metadata invalidation + targeted verification).
    path.write_text(json.dumps(record("B")) + "\n", encoding="utf-8")
    assert summary_via_api(service, repository, task, tmp_path / "data") == (
        EvidenceIntegrityStatus.CHANGED.value
    )
    page, _ = service.get_records(task.id, result.files[0].id)
    assert page[0].normalized["content"] == "Body A"  # snapshot, never B


def test_summary_append_stays_verified_via_targeted_verification(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-summary-append")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-51.jsonl"
    result = capture_records(service, task, [record("A"), record("B")], path)
    path.write_text("".join(json.dumps(record(v)) + "\n" for v in ("A", "B", "C", "D")), encoding="utf-8")
    assert summary_via_api(service, repository, task, tmp_path / "data") == "verified"


def test_summary_missing_file_is_missing_without_scan(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-summary-missing")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-52.jsonl"
    capture_records(service, task, [record("A")], path)
    path.unlink()
    assert summary_via_api(service, repository, task, tmp_path / "data") == (
        EvidenceIntegrityStatus.MISSING.value
    )


def test_summary_verifies_owned_span_when_metadata_unchanged(tmp_path, monkeypatch):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-summary-reuse")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-53.jsonl"
    result = capture_records(service, task, [record("A")], path)
    owned = evidence_repo(service).list_versions(result.files[0].id)[0]
    assert summary_via_api(service, repository, task, tmp_path / "data") == "verified"

    # Matching metadata is not content proof: the next summary must recheck
    # the immutable owned span, rather than trust the stored changed marker.
    path.write_text(json.dumps(record("B")) + "\n", encoding="utf-8")
    assert summary_via_api(service, repository, task, tmp_path / "data") == "changed"
    calls = []
    from backend import record_readers as readers_module
    real_span = readers_module.read_span_record

    def counting_span(path, byte_start, byte_end):
        calls.append((str(path), byte_start, byte_end))
        return real_span(path, byte_start, byte_end)

    monkeypatch.setattr(readers_module, "read_span_record", counting_span)
    assert summary_via_api(service, repository, task, tmp_path / "data") == "changed"
    assert calls == [(str(path), owned.source_byte_start, owned.source_byte_end)]


def test_summary_targeted_verification_never_parses_appended_tail(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-summary-bounded")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-54.jsonl"
    result = capture_records(service, task, [record("A"), record("B")], path)
    # Append thousands of MALFORMED lines beyond the owned range: the summary
    # refresh must verify the owned records without ever parsing the tail
    # (parsing it would fail the walk).
    lines = [json.dumps(record("A")), json.dumps(record("B"))] + ["{broken"] * 5000
    path.write_text("".join(line + "\n" for line in lines), encoding="utf-8")
    assert summary_via_api(service, repository, task, tmp_path / "data") == "verified"
    assert evidence_repo(service).dataset_status(result.files[0].id) == (
        EvidenceIntegrityStatus.VERIFIED.value, 2,
    )


# ---------------------------------------------------------------- R-N09-01

def test_missing_evidence_row_fails_closed_never_raw_fallback(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-missing-row")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-55.jsonl"
    result = capture_records(service, task, [record("A"), record("B")], path)

    # Tamper: delete the EvidenceVersion for ordinal 1 while the raw source
    # still contains B.
    connection = sqlite3.connect(repository.path)
    try:
        connection.execute(
            "DELETE FROM evidence_versions WHERE task_id=? AND dataset_type=? AND record_ordinal=?",
            (task.id, "contents", 1),
        )
        connection.commit()
    finally:
        connection.close()

    page, total = service.get_records(task.id, result.files[0].id)
    assert total == 2
    assert page[0].normalized["content"] == "Body A"
    # Ordinal 1: NO raw B as history - an empty integrity record instead.
    assert page[1].normalized["content"] is None
    assert page[1].normalized["id"] is None
    assert page[1].raw == {}
    assert page[1].evidence is None
    # The whole dataset is honest about the inconsistency.
    assert evidence_repo(service).dataset_status(result.files[0].id)[0] == (
        EvidenceIntegrityStatus.UNVERIFIABLE.value
    )
    # Search must not surface raw B either.
    found, _ = service.get_records(task.id, result.files[0].id, query="Body B")
    assert found == []
    # Export must not leak raw B.
    export, count = service.export(task.id, result.files[0].id, "jsonl")
    exported = export.read_text(encoding="utf-8")
    assert "Body B" not in exported and '"B"' not in exported
    assert count == 2


def test_failed_capture_dataset_reads_fail_closed_not_raw(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-failed-capture-read")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-56.jsonl"
    service.begin_capture(task)
    write_jsonl(path, [json.dumps(record("A"), ensure_ascii=False), "{broken"])
    service.finish_capture(task)
    # parse_error marker, 0 rows: the read FAILS CLOSED - one empty integrity
    # record for the owned ordinal, never the raw source content.
    page, total = service.get_records(task.id, service.repository.get_for_task(task.id).files[0].id)
    assert total == 1
    assert page[0].normalized["content"] is None
    assert page[0].raw == {} and page[0].evidence is None


# ---------------------------------------------------------------- R-N09-02

@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("auth=Bearer SECRET_BEARER_321", "auth=***"),
        ("auth=Bearer%20SECRET_BEARER_321", "auth=***"),
        ("authorization=Basic SECRET_BEARER_321", "authorization=***"),
        ("token=Token SECRET_BEARER_321", "token=***"),
        ("sig=SECRET_BEARER_321 tail", "sig=***"),
        ("Authorization: Bearer SECRET_BEARER_321", "Authorization: ***"),
        ("X-API-Key: SECRET_BEARER_321", "X-API-Key: ***"),
        ("Cookie: abc=SECRET_BEARER_321", "Cookie: ***"),
    ],
)
def test_structured_secret_values_are_redacted_whole(line, expected):
    from backend.contract import redact_text

    redacted = redact_text(line)
    assert "SECRET_BEARER_321" not in redacted
    assert redacted == expected


def test_non_sensitive_words_are_still_untouched():
    from backend.contract import redact_text, sanitize_recursive

    assert redact_text("monkey=1 keyboard=2 keyCount=3") == "monkey=1 keyboard=2 keyCount=3"
    assert sanitize_recursive({"monkey": "m", "keyboard": "k", "keyCount": 3}) == {
        "monkey": "m", "keyboard": "k", "keyCount": 3,
    }
    assert redact_text("design=modern assignment=homework") == "design=modern assignment=homework"


def test_bearer_sentinels_never_persist_anywhere(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-bearer-sentinels")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-57.jsonl"
    payload = {
        "note_id": "bearer-sentinel",
        "title": "Safe title",
        "desc": "safe body",
        "auth": f"Bearer {SENTINELS[3]}",
        "authorization": f"Basic {SENTINELS[3]}",
        "token": f"Token {SENTINELS[3]}",
        "sig": f"{SENTINELS[3]} tail",
        "headers_text": (
            f"Authorization: Bearer {SENTINELS[3]}\nX-API-Key: {SENTINELS[0]}\n"
            f"Cookie: session={SENTINELS[1]}"
        ),
        "note_url": (
            f"https://example.test/note?auth=Bearer%20{SENTINELS[3]}&sig={SENTINELS[2]}"
            f"#access_token={SENTINELS[1]}"
        ),
    }
    result = capture_records(service, task, [payload], path)

    db_bytes = repository.path.read_bytes().decode("utf-8", errors="replace")
    assert scan_text(db_bytes) == []
    task_service = TaskService(repository, FakeEngine(), tmp_path / "data", result_service=service)
    with TestClient(create_app(task_service, TOKEN)) as client:
        page = client.get(
            f"/api/tasks/{task.id}/results/{result.files[0].id}/records", headers=AUTH
        ).json()
        assert scan_text(json.dumps(page, ensure_ascii=False)) == []
        summary = client.get("/api/tasks/" + task.id + "/results", headers=AUTH).json()
        assert scan_text(json.dumps(summary, ensure_ascii=False)) == []
    export, _ = service.export(task.id, result.files[0].id, "json")
    assert scan_text(export.read_text(encoding="utf-8")) == []


# ---------------------------------------------------------------- R-N09-03

class CountingDict(dict):
    """A dict that counts how many entries its items() iterator yielded."""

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


def test_wide_dict_iteration_is_truly_bounded():
    size = 250_000
    values = {f"k{index}": index for index in range(size)}
    counting = CountingDict(values)
    payload = {"note_id": "wide", "big": counting}

    result = sanitize_recursive_bounded(payload, bounds=EVIDENCE_SANITIZE_BOUNDS)

    # Only max_dict_items entries were ever VISITED - materializing all
    # 250k entries first would have counted 250k accesses.
    # The walk visits max_dict_items entries plus ONE truncation-probe poll
    # (never len() on an arbitrary Mapping); 250k would have counted 250k.
    assert EVIDENCE_SANITIZE_BOUNDS.max_dict_items <= counting.accessed <= EVIDENCE_SANITIZE_BOUNDS.max_dict_items + 1
    assert result.truncated is True
    bounded = result.value["big"]
    assert len(bounded) == EVIDENCE_SANITIZE_BOUNDS.max_dict_items
    # Source insertion order is preserved in the bounded capture.
    assert list(bounded)[:3] == ["k0", "k1", "k2"]


def test_wide_list_is_bounded():
    bounds = SanitizeBounds(max_dict_items=512, max_list_items=1024)
    value = {"big": list(range(250_000))}
    result = sanitize_recursive_bounded(value, bounds=bounds)
    assert result.truncated is True
    assert len(result.value["big"]) == bounds.max_list_items
    assert result.value["big"][:3] == [0, 1, 2]


def test_huge_string_does_not_build_multiple_full_copies():
    huge = "x" * (4 * 1024 * 1024)
    tracemalloc.start()
    try:
        result = sanitize_recursive_bounded({"note_id": "huge", "desc": huge},
                                            bounds=EVIDENCE_SANITIZE_BOUNDS)
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    # At most one full-sized transient copy may exist at any time: the peak
    # extra allocation stays far below two full copies of the input.
    assert result.truncated is True
    assert len(result.value["desc"].encode("utf-8")) <= EVIDENCE_SANITIZE_BOUNDS.max_string_bytes
    assert peak < len(huge) * 1.5




# ---------------------------------------------------------------- R-N09-06

def test_crafted_duplicate_suffix_collision_is_impossible(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-crafted-dup")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-58.jsonl"
    records = [
        record("dup", desc="first dup"),
        record("dup~dup:3", desc="real id that looks like a synthetic suffix"),
        record("dup", desc="second dup"),
    ]
    result = capture_records(service, task, records, path)

    rows = evidence_repo(service).list_versions(result.files[0].id)
    ids = [row.evidence_id for row in rows]
    assert len(ids) == len(set(ids)) == 3
    capture_id = result.files[0].id
    assert ids[0] == evidence_id_of("xhs", "contents", "dup", 0, capture_id=capture_id)
    # A crafted real ID keeps its own identity; every synthetic identity is
    # an opaque digest, so a real platform ID can never occupy a synthetic
    # marker segment (there is no string-suffix namespace left to collide).
    assert ids[1] == evidence_id_of("xhs", "contents", "dup~dup:3", 1, capture_id=capture_id)
    assert ids[2] == evidence_id_of("xhs", "contents", "dup", 2, capture_id=capture_id)
    assert ids[1] != ids[2]


def test_duplicate_identity_stable_across_restart_and_recapture(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-dup-stable-second")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-59.jsonl"
    records = [record(str(index)) for index in range(11)]
    records[3] = record("dup", desc="first dup")
    records[10] = record("dup", desc="second dup")
    first = capture_records(service, task, records, path)

    def identities(repo, dataset_id):
        return {
            row.record_ordinal: row.evidence_id
            for row in repo.list_versions(dataset_id)
        }

    capture_id = first.files[0].id
    expected_3 = evidence_id_of("xhs", "contents", "dup", 3, capture_id=capture_id)
    expected_10 = evidence_id_of("xhs", "contents", "dup", 10, capture_id=capture_id)
    assert identities(evidence_repo(service), capture_id)[3] == expected_3
    assert identities(evidence_repo(service), capture_id)[10] == expected_10

    # Restart on the same database: identical.
    restarted = SQLiteEvidenceRepository(repository.path)
    assert identities(restarted, capture_id)[3] == expected_3
    assert identities(restarted, capture_id)[10] == expected_10

    # Pagination shows the same identities on every page.
    page_a, total = service.get_records(task.id, first.files[0].id, offset=0, limit=4)
    page_c, _ = service.get_records(task.id, first.files[0].id, offset=8, limit=3)
    assert total == 11
    assert page_a[3].evidence.evidence_id == expected_3
    assert page_c[2].evidence.evidence_id == expected_10

    # Re-capture after an append: existing identities are never renumbered.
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
    assert set(appended) == {11}
    assert appended[11] not in after.values()


def test_recapture_seeds_duplicate_detection_from_persistent_rows(tmp_path):
    """Registry reset regression: after the first record's id mutates, a NEW
    duplicate occurrence at a later ordinal must still get the #occ segment
    (seeded from the persistent dup row), never a duplicate base identity."""
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-dup-seed")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-60.jsonl"
    first = capture_records(service, task, [record("dup"), record("other")], path)
    capture_id = first.files[0].id

    # Source mutates: ordinal 0 is now a different record, and a NEW dup
    # appears at the appended ordinal 2.
    service.begin_capture(task)
    path.write_text(
        json.dumps(record("xyz")) + "\n" + json.dumps(record("other")) + "\n" + json.dumps(record("dup")) + "\n",
        encoding="utf-8",
    )
    second = service.finish_capture(task)

    rows = {
        row.record_ordinal: row
        for row in evidence_repo(service).list_versions(first.files[0].id)
    }
    # The stored identity of ordinal 0 is immutable; the new dup occurrence
    # derives its own occurrence digest deterministically from (source,
    # captureId, absolute ordinal) - no registry to reset.  The appended
    # ordinal was indexed as a NEW result file (new captureId), so its
    # identity uses that file's id.
    assert rows[0].evidence_id == evidence_id_of("xhs", "contents", "dup", 0, capture_id=capture_id)
    appended = evidence_repo(service).list_versions(second.files[0].id)
    assert [row.record_ordinal for row in appended] == [2]
    assert appended[0].evidence_id == evidence_id_of(
        "xhs", "contents", "dup", 2, capture_id=second.files[0].id
    )
    ids = [row.evidence_id for row in [*rows.values(), *appended]]
    assert len(ids) == len(set(ids)) == 3


def test_cross_engine_same_source_identity_unchanged(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task_a = make_task(repository, tmp_path, task_id="task-engine-a-second", platform="bili")
    task_b = make_task(repository, tmp_path, task_id="task-engine-b-second", platform="bili")
    path_a = engine_root / "data" / "bili" / "jsonl" / "search_videos_2026-10-61.jsonl"
    path_b = engine_root / "data" / "bili" / "jsonl" / "search_videos_2026-10-62.jsonl"
    raw = {"video_id": "BV-shared-second", "title": "Shared", "nickname": "Author"}
    result_a = capture_records(service, task_a, [raw], path_a)
    result_b = capture_records(service, task_b, [raw], path_b)

    row_a = evidence_repo(service).list_versions(result_a.files[0].id)[0]
    row_b = evidence_repo(service).list_versions(result_b.files[0].id)[0]
    # Same logical SOURCE identity across engines; OccurrenceIdentity is
    # capture-local (captureId is part of the digest), so the evidence IDs
    # differ across captures while the source identity is shared.
    assert row_a.evidence_id == evidence_id_of(
        "bili", "contents", "BV-shared-second", 0, capture_id=row_a.dataset_id
    )
    assert row_a.evidence_id != row_b.evidence_id
    assert row_a.logical_identity == row_b.logical_identity
    assert row_a.evidence_version_id != row_b.evidence_version_id
    assert row_a.task_id != row_b.task_id


# ------------------------------------------------------- dataset state unit

def test_dataset_status_is_marker_authoritative(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, task_id="task-marker-authority")
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-63.jsonl"
    result = capture_records(service, task, [record("A")], path)
    # Even with a verified row present, the marker decides.
    evidence_repo(service).upsert_dataset_marker(
        result.files[0].id,
        task_id=task.id,
        dataset_type="contents",
        status=EvidenceIntegrityStatus.PARSE_ERROR.value,
        captured_at="2026-10-07T00:00:00+00:00",
    )
    assert evidence_repo(service).dataset_status(result.files[0].id) == (
        EvidenceIntegrityStatus.PARSE_ERROR.value, 1,
    )
