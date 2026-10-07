"""N09-RF architecture invariant suite.

Organized by INVARIANT, not by bug number.  These tests encode the ten
irreversible architecture invariants of the Evidence refactor (see
docs/N09_EVIDENCE_ARCHITECTURE_REFACTOR.md); a regression in any of them is
an architecture break, not an isolated bug.

Invariants:

1. MANAGED_EVIDENCE_NEVER_RETURNS_RAW_SOURCE
2. LEGACY_CLASSIFICATION_IS_IRREVERSIBLE
3. HISTORICAL_PAYLOAD_IS_IMMUTABLE
4. VERIFICATION_NEVER_CHANGES_HISTORY
5. SUMMARY_NEVER_CLAIMS_FALSE_VERIFIED
6. SOURCE_APPEND_DOES_NOT_REQUIRE_TAIL_SCAN
7. DISTINCT_FULL_SOURCE_IDS_NEVER_COLLIDE
8. CROSS_ENGINE_SOURCE_IDENTITY_STABLE
9. ALL_UNTRUSTED_PROJECTIONS_USE_ONE_SAFE_SERIALIZER
10. BOUND_IS_ON_WORK_PERFORMED_NOT_ONLY_OUTPUT_SIZE
11. SECRET_DOES_NOT_PERSIST
"""
import json
import sqlite3
from collections.abc import Mapping
from datetime import datetime, timezone

import pytest

from backend.evidence import (
    EVIDENCE_POLICY,
    EvidenceIntegrityStatus,
    EvidenceUnavailable,
    content_fingerprint,
    sanitize_record,
)
from backend.evidence_identity import (
    MAX_DISPLAY_RECORD_ID_BYTES,
    display_record_id,
    full_record_id,
    occurrence_identity,
    source_identity_key,
)
from backend.evidence_repository import SQLiteEvidenceRepository
from backend.redactor import redact_text
from backend.safe_serializer import SafePolicy, project
from backend.task_repository import SQLiteTaskRepository
from tests.test_evidence import capture_records, evidence_repo, record, save_legacy_result_file
from tests.test_results import make_result_service, make_task


class CountingMapping(Mapping):
    """A Mapping that counts every entry its items() iterator yields."""

    def __init__(self, size):
        self.size = size
        self.accessed = 0

    def __getitem__(self, key):
        self.accessed += 1
        index = int(key[1:])
        if index >= self.size:
            raise KeyError(key)
        return index

    def __iter__(self):
        return (f"k{index}" for index in range(self.size))

    def __len__(self):
        return self.size

    def items(self):
        for index in range(self.size):
            self.accessed += 1
            yield f"k{index}", index


# ------------------------------------------------------------- invariant 1

class TestInvariant1NeverRawFallback:
    """MANAGED_EVIDENCE_NEVER_RETURNS_RAW_SOURCE: under every metadata
    failure a managed dataset projects snapshots or fails closed - raw
    content B can never masquerade as history."""

    def _captured(self, tmp_path):
        service, repository, engine_root = make_result_service(tmp_path)
        task = make_task(repository, tmp_path, task_id="inv1")
        path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-01.jsonl"
        result = capture_records(service, task, [record("A")], path)
        return service, repository, engine_root, task, path, result.files[0]

    def test_source_mutated_never_projects_raw_b(self, tmp_path):
        service, _, _, task, path, file = self._captured(tmp_path)
        path.write_text(json.dumps(record("B")) + "\n", encoding="utf-8")
        rows, total = service.get_records(task.id, file.id)
        assert total == 1
        assert rows[0].normalized["content"] == "Body A"  # snapshot, never B
        assert rows[0].raw.get("note_id") == "A"
        assert rows[0].evidence.integrity_status == EvidenceIntegrityStatus.CHANGED.value

    @pytest.mark.parametrize(
        "tamper",
        [
            "delete_marker",
            "delete_verifications",
            "delete_manifest",
            "corrupt_snapshot_json",
            "delete_version_row",
        ],
    )
    def test_metadata_failures_never_fall_back_to_raw(self, tmp_path, tamper):
        service, _, engine_root, task, path, file = self._captured(tmp_path)
        path.write_text(json.dumps(record("B")) + "\n", encoding="utf-8")
        repo = evidence_repo(service)
        with sqlite3.connect(repo.path) as connection:
            if tamper == "delete_marker":
                connection.execute(
                    "DELETE FROM evidence_datasets WHERE task_id=?", (task.id,)
                )
            elif tamper == "delete_verifications":
                connection.execute(
                    "DELETE FROM evidence_verifications WHERE evidence_version_id IN "
                    "(SELECT evidence_version_id FROM evidence_versions WHERE task_id=?)",
                    (task.id,),
                )
            elif tamper == "delete_manifest":
                connection.execute(
                    "DELETE FROM evidence_captures WHERE task_id=?", (task.id,)
                )
            elif tamper == "corrupt_snapshot_json":
                connection.execute(
                    "UPDATE evidence_versions SET snapshot_json='{corrupt' WHERE task_id=?",
                    (task.id,),
                )
            elif tamper == "delete_version_row":
                connection.execute(
                    "DELETE FROM evidence_versions WHERE task_id=?", (task.id,)
                )
        rows, total = service.get_records(task.id, file.id)
        assert total >= 1
        for row in rows:
            raw_text = json.dumps(row.raw, ensure_ascii=False)
            assert "Body B" not in raw_text and '"B"' not in raw_text
            # The projection is either the snapshot or a fail-closed empty
            # integrity record - never the raw source.
            if row.evidence is not None:
                assert row.normalized["content"] in (None, "Body A")

    def test_repository_exception_fails_closed(self, tmp_path):
        service, _, _, task, _, file = self._captured(tmp_path)

        class BrokenRepository:
            def get_managed_dataset(self, *arguments):
                raise sqlite3.OperationalError("simulated repository failure")

            def get_dataset_marker(self, *arguments):
                raise sqlite3.OperationalError("simulated repository failure")

        service.evidence_repository = BrokenRepository()
        with pytest.raises(EvidenceUnavailable):
            service.get_records(task.id, file.id)

    def test_missing_source_serves_snapshots_not_raw(self, tmp_path):
        service, _, _, task, path, file = self._captured(tmp_path)
        path.unlink()
        rows, total = service.get_records(task.id, file.id)
        assert total == 1
        assert rows[0].normalized["content"] == "Body A"
        assert rows[0].evidence.integrity_status == EvidenceIntegrityStatus.MISSING.value


# ------------------------------------------------------------- invariant 2

class TestInvariant2ClassificationIrreversible:
    """LEGACY_CLASSIFICATION_IS_IRREVERSIBLE."""

    def test_pre_n09_rows_are_legacy(self, tmp_path):
        service, repository, engine_root = make_result_service(tmp_path)
        task = make_task(repository, tmp_path)
        path = engine_root / "data" / "xhs" / "jsonl" / "search_legacy_inv2.jsonl"
        file = save_legacy_result_file(service, task, path, [record("A")])
        assert file.evidence_mode == "legacy"
        rows, total = service.get_records(task.id, file.id)
        assert rows[0].evidence is None
        assert service.evidence_dataset_summary(task.id, file)[0] == (
            EvidenceIntegrityStatus.LEGACY_UNVERIFIABLE.value
        )

    @pytest.mark.parametrize(
        "tamper",
        ["delete_marker", "delete_manifest", "delete_versions", "corrupt_mode_value"],
    )
    def test_managed_never_becomes_legacy_on_failure(self, tmp_path, tamper):
        service, repository, engine_root = make_result_service(tmp_path)
        task = make_task(repository, tmp_path, task_id="inv2")
        path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-02.jsonl"
        result = capture_records(service, task, [record("A")], path)
        file_id = result.files[0].id
        with sqlite3.connect(repository.path) as connection:
            if tamper == "delete_marker":
                connection.execute("DELETE FROM evidence_datasets WHERE task_id=?", (task.id,))
            elif tamper == "delete_manifest":
                connection.execute("DELETE FROM evidence_captures WHERE task_id=?", (task.id,))
            elif tamper == "delete_versions":
                connection.execute("DELETE FROM evidence_versions WHERE task_id=?", (task.id,))
            elif tamper == "corrupt_mode_value":
                connection.execute(
                    "UPDATE result_files SET evidence_mode='bogus' WHERE id=?", (file_id,)
                )
        stored = service.repository.get_for_task(task.id).files[0]
        assert stored.evidence_mode != "legacy"  # never demoted by metadata failure

    def test_v14_migration_backfills_managed_from_evidence_rows(self, tmp_path):
        """A v13-era database with evidence rows classifies those ResultFiles
        managed even when the marker is gone."""
        repository = SQLiteTaskRepository(tmp_path / "app.db")
        task = make_task(repository, tmp_path, task_id="inv2-backfill")
        path = tmp_path / "engine" / "data" / "xhs" / "jsonl" / "search_contents_2026-10-03.jsonl"
        service, _, engine_root = make_result_service(tmp_path)
        # Capture via a fresh service on the same DB, then delete the marker
        # and simulate a pre-v14 schema (drop evidence_mode column) before
        # re-migrating.
        from backend.result_service import ResultService
        from backend.result_repository import SQLiteResultRepository

        service2 = ResultService(
            SQLiteResultRepository(repository.path), repository, engine_root, tmp_path / "data"
        )
        result = capture_records(service2, task, [record("A")], path)
        with sqlite3.connect(repository.path) as connection:
            connection.execute("DELETE FROM evidence_datasets WHERE task_id=?", (task.id,))
            connection.execute(
                "ALTER TABLE result_files DROP COLUMN evidence_mode"
            )
            connection.execute("PRAGMA user_version = 13")
        migrated = SQLiteTaskRepository(repository.path)
        with sqlite3.connect(repository.path) as connection:
            row = connection.execute(
                "SELECT evidence_mode FROM result_files WHERE id=?", (result.files[0].id,)
            ).fetchone()
        assert row[0] == "managed"
        assert migrated.SCHEMA_VERSION == 14


# ------------------------------------------------------------- invariants 3+4

class TestInvariants3And4ImmutableHistory:
    """HISTORICAL_PAYLOAD_IS_IMMUTABLE + VERIFICATION_NEVER_CHANGES_HISTORY."""

    def test_snapshot_unchanged_across_changed_missing_verified_cycles(self, tmp_path):
        service, repository, engine_root = make_result_service(tmp_path)
        task = make_task(repository, tmp_path, task_id="inv34")
        path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-04.jsonl"
        result = capture_records(service, task, [record("A")], path)
        repo = evidence_repo(service)
        before = repo.list_for_dataset(task.id, "contents")[0]
        frozen = (
            before.snapshot_json, before.content_hash, before.dataset_id,
            before.captured_at, before.integrity_status, before.evidence_id,
            before.logical_identity, before.record_ordinal, before.provenance().as_dict(),
            before.physical_line, before.source_byte_start, before.source_byte_end,
        )

        # changed
        path.write_text(json.dumps(record("B")) + "\n", encoding="utf-8")
        service.get_records(task.id, result.files[0].id)
        self._assert_frozen(repo, before.evidence_version_id, frozen)
        assert repo.get_verification(before.evidence_version_id).integrity_status == "changed"
        # verified (restored)
        path.write_text(json.dumps(record("A")) + "\n", encoding="utf-8")
        service.get_records(task.id, result.files[0].id)
        self._assert_frozen(repo, before.evidence_version_id, frozen)
        assert repo.get_verification(before.evidence_version_id).integrity_status == "verified"
        # missing
        path.unlink()
        service.get_records(task.id, result.files[0].id)
        self._assert_frozen(repo, before.evidence_version_id, frozen)
        assert repo.get_verification(before.evidence_version_id).integrity_status == "missing"
        # verified again after restore
        path.write_text(json.dumps(record("A")) + "\n", encoding="utf-8")
        service.get_records(task.id, result.files[0].id)
        self._assert_frozen(repo, before.evidence_version_id, frozen)
        assert repo.get_verification(before.evidence_version_id).integrity_status == "verified"

    @staticmethod
    def _assert_frozen(repo, version_id, frozen):
        row = repo.get(version_id)
        current = (
            row.snapshot_json, row.content_hash, row.dataset_id,
            row.captured_at, row.integrity_status, row.evidence_id,
            row.logical_identity, row.record_ordinal, row.provenance().as_dict(),
            row.physical_line, row.source_byte_start, row.source_byte_end,
        )
        assert current == frozen

    def test_restart_and_recapture_never_mutate_snapshots(self, tmp_path):
        service, repository, engine_root = make_result_service(tmp_path)
        task = make_task(repository, tmp_path, task_id="inv34-restart")
        path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-05.jsonl"
        result = capture_records(service, task, [record("A")], path)
        before = evidence_repo(service).list_for_dataset(task.id, "contents")[0]
        frozen = (before.snapshot_json, before.content_hash, before.evidence_id)

        # Restart: a fresh service + repositories on the same database.
        from backend.result_repository import SQLiteResultRepository
        from backend.result_service import ResultService

        restarted = ResultService(
            SQLiteResultRepository(repository.path), SQLiteTaskRepository(repository.path),
            engine_root, tmp_path / "data",
        )
        after_restart = SQLiteEvidenceRepository(repository.path).get(before.evidence_version_id)
        assert (after_restart.snapshot_json, after_restart.content_hash, after_restart.evidence_id) == frozen

        # Re-capture of the same source: same fingerprint, no new row.
        capture_records(service, task, [record("A")], path)
        rows = evidence_repo(service).list_for_dataset(task.id, "contents")
        assert len(rows) == 1
        assert (rows[0].snapshot_json, rows[0].content_hash, rows[0].evidence_id) == frozen


# ------------------------------------------------------------- invariant 5

class TestInvariant5SummaryHonest:
    """SUMMARY_NEVER_CLAIMS_FALSE_VERIFIED."""

    def test_summary_detects_mutation_missing_and_parse_failure(self, tmp_path):
        service, repository, engine_root = make_result_service(tmp_path)
        task = make_task(repository, tmp_path, task_id="inv5")
        path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-06.jsonl"
        result = capture_records(service, task, [record("A"), record("B")], path)
        file = result.files[0]
        assert service.evidence_dataset_summary(task.id, file) == ("verified", 2)

        # Same-count mutation: both captured spans exist but their content
        # changed - the summary must never stay stale-verified.
        path.write_text(
            json.dumps(record("C")) + "\n" + json.dumps(record("D")) + "\n",
            encoding="utf-8",
        )
        status, count = service.evidence_dataset_summary(task.id, file)
        assert status == "changed" and count == 2

        path.write_text("{corrupt\n", encoding="utf-8")
        status, _ = service.evidence_dataset_summary(task.id, file)
        assert status in {"missing", "parse_error", "unverifiable", "verification_required"}

        path.unlink()
        status, _ = service.evidence_dataset_summary(task.id, file)
        assert status == "missing"

    def test_verification_required_when_no_byte_spans(self, tmp_path):
        service, repository, engine_root = make_result_service(tmp_path)
        task = make_task(repository, tmp_path, task_id="inv5-span")
        path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-07.jsonl"
        result = capture_records(service, task, [record("A")], path)
        # Simulate a migrated v13 row: byte spans stripped.
        with sqlite3.connect(repository.path) as connection:
            connection.execute(
                "UPDATE evidence_versions SET source_byte_start=NULL, source_byte_end=NULL, physical_line=NULL WHERE task_id=?",
                (task.id,),
            )
        # Force a metadata change, then ask: the honest answer is
        # verification_required (no bounded verification possible), never a
        # stale verified.
        path.write_text(json.dumps(record("B")) + "\n", encoding="utf-8")
        status, _ = service.evidence_dataset_summary(task.id, result.files[0])
        assert status == EvidenceIntegrityStatus.VERIFICATION_REQUIRED.value


# ------------------------------------------------------------- invariant 6

class TestInvariant6AppendTailBounded:
    """SOURCE_APPEND_DOES_NOT_REQUIRE_TAIL_SCAN."""

    def test_append_100k_malformed_tail_never_parsed_by_verification(self, tmp_path, monkeypatch):
        service, repository, engine_root = make_result_service(tmp_path)
        task = make_task(repository, tmp_path, task_id="inv6")
        path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-08.jsonl"
        result = capture_records(service, task, [record("A"), record("B")], path)

        # Append a huge malformed tail.
        with path.open("a", encoding="utf-8") as stream:
            stream.write("\n".join(["{not-json"] * 100_000) + "\n")

        calls = []
        from backend import record_readers as readers_module
        real_span = readers_module.read_span_record

        def counting_span(target, byte_start, byte_end):
            calls.append(byte_start)
            return real_span(target, byte_start, byte_end)

        monkeypatch.setattr(readers_module, "read_span_record", counting_span)
        status, count = service.evidence_dataset_summary(task.id, result.files[0])
        assert status == EvidenceIntegrityStatus.VERIFIED.value
        assert count == 2
        # Byte-span verification: exactly the two captured spans, never a
        # walk over the 100k appended lines.
        assert len(calls) == 2


# ------------------------------------------------------------- invariant 7

class TestInvariant7DistinctIdsNeverCollide:
    """DISTINCT_FULL_SOURCE_IDS_NEVER_COLLIDE."""

    @pytest.mark.parametrize(
        "id_a,id_b",
        [
            ("x" * 10000 + "A", "x" * 10000 + "B"),
            ("x" * 256 + "A", "x" * 256 + "B"),
            ("前缀" + "A", "前缀" + "B"),
            ("a#occ:1", "a#occ:2"),
            ("a~dup:1", "a~dup:2"),
            ("internal:t:contents:0", "internal:t:contents:1"),
            ("a:b", "a:b:c"),
            ("emoji😀", "emoji😀😀"),
            ("/" * 300 + "A", "/" * 300 + "B"),
        ],
    )
    def test_distinct_full_ids_never_share_a_source_digest(self, id_a, id_b):
        digest_a = source_identity_key("xhs", "contents", id_a)
        digest_b = source_identity_key("xhs", "contents", id_b)
        assert digest_a != digest_b
        # Display truncation may collide; identity never does.
        assert full_record_id(id_a) == id_a  # full ID is never truncated

    def test_display_truncation_is_display_only(self):
        long_id = "x" * 10_000 + "A"
        assert len(display_record_id(long_id).encode("utf-8")) <= MAX_DISPLAY_RECORD_ID_BYTES
        # The identity input keeps the full ID.
        assert full_record_id(long_id) == long_id

    def test_identity_input_never_redacts(self):
        # Redaction before hashing would make two distinct IDs collide on
        # their shared secret-looking segment.
        id_a = "token=A"
        id_b = "token=B"
        assert full_record_id(id_a) == "token=A"
        assert source_identity_key("xhs", "contents", id_a) != source_identity_key("xhs", "contents", id_b)

    def test_oversized_ids_hashed_streaming_never_collide(self):
        id_a = "y" * 200_000 + "A"
        id_b = "y" * 200_000 + "B"
        assert source_identity_key("xhs", "contents", id_a) != source_identity_key("xhs", "contents", id_b)


# ------------------------------------------------------------- invariant 8

class TestInvariant8CrossEngineStable:
    """CROSS_ENGINE_SOURCE_IDENTITY_STABLE."""

    def test_same_record_across_engines_keeps_source_identity(self, tmp_path):
        service, repository, engine_root = make_result_service(tmp_path)
        task_a = make_task(repository, tmp_path, task_id="inv8-a", platform="bili")
        task_b = make_task(repository, tmp_path, task_id="inv8-b", platform="bili")
        path_a = engine_root / "data" / "bili" / "jsonl" / "search_videos_inv8a.jsonl"
        path_b = engine_root / "data" / "bili" / "jsonl" / "search_videos_inv8b.jsonl"
        raw = {"video_id": "BV-inv8", "title": "Shared", "nickname": "Author"}
        capture_records(service, task_a, [raw], path_a)
        capture_records(service, task_b, [raw], path_b)

        row_a = evidence_repo(service).list_for_dataset(task_a.id, "contents")[0]
        row_b = evidence_repo(service).list_for_dataset(task_b.id, "contents")[0]
        # SourceIdentity is shared (engine/task/dataset UUID are not part of
        # it); OccurrenceIdentity and provenance are capture-local.
        assert row_a.logical_identity == row_b.logical_identity
        assert row_a.evidence_id != row_b.evidence_id
        assert row_a.evidence_version_id != row_b.evidence_version_id
        assert row_a.dataset_id != row_b.dataset_id
        assert row_a.provenance().task_id != row_b.provenance().task_id


# ------------------------------------------------------------- invariant 9

class TestInvariant9OneSafeSerializer:
    """ALL_UNTRUSTED_PROJECTIONS_USE_ONE_SAFE_SERIALIZER."""

    def test_no_second_recursive_compactor_exists(self):
        # The old second recursive policy in AnalysisService is gone.
        from backend import analysis_service

        assert not hasattr(analysis_service, "_compact")
        # The sanitize entry points delegate to the one serializer.
        from backend.contract import sanitize_recursive, sanitize_recursive_bounded

        bounded = sanitize_recursive_bounded({"a": "b"})
        assert bounded.value == {"a": "b"} and bounded.truncated is False

    def test_evidence_analysis_and_legacy_reads_share_the_serializer(self, tmp_path):
        service, repository, engine_root = make_result_service(tmp_path)
        task = make_task(repository, tmp_path, task_id="inv9")
        path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-09.jsonl"
        raw = {"note_id": "A", "desc": "Body", "xsec_token": "SECRET_INV9"}
        result = capture_records(service, task, [raw], path)
        rows, _ = service.get_records(task.id, result.files[0].id)
        assert "SECRET_INV9" not in json.dumps(rows[0].raw, ensure_ascii=False)
        assert "SECRET_INV9" not in json.dumps(rows[0].normalized, ensure_ascii=False)
        snapshot = evidence_repo(service).list_for_dataset(task.id, "contents")[0].snapshot()
        assert "SECRET_INV9" not in json.dumps(snapshot, ensure_ascii=False)
        # The bounded capture serializer IS the one serializer.
        projection = sanitize_record({"big": CountingMapping(250_000)})
        assert projection.truncated is True
        assert projection.visited_nodes <= EVIDENCE_POLICY.max_nodes


# ------------------------------------------------------------- invariant 10

class TestInvariant10WorkBounded:
    """BOUND_IS_ON_WORK_PERFORMED_NOT_ONLY_OUTPUT_SIZE."""

    def test_generic_mapping_of_1m_entries_visits_at_most_budget(self):
        mapping = CountingMapping(1_000_000)
        projection = project({"note_id": "wide", "big": mapping}, policy=EVIDENCE_POLICY)
        assert projection.truncated is True
        assert mapping.accessed <= EVIDENCE_POLICY.max_mapping_items + 1
        assert len(projection.value["big"]) == EVIDENCE_POLICY.max_mapping_items

    def test_deeply_nested_value_is_iterative_not_recursive(self):
        nested = current = {}
        for _ in range(10_000):
            deeper = {"x": current}
            current = deeper
        projection = project(current, policy=EVIDENCE_POLICY)
        assert projection.truncated is True

    def test_analysis_pipeline_bounded_on_custom_mapping(self, tmp_path):
        # A custom Mapping reaches the Analysis boundary through the
        # SafeSerializer with a bounded number of visits.
        mapping = CountingMapping(250_000)
        projection = project({"note_id": "wide", "big": mapping}, policy=SafePolicy())
        assert mapping.accessed <= SafePolicy().max_mapping_items + 1


# ------------------------------------------------------------- invariant 11

class TestInvariant11SecretDoesNotPersist:
    """SECRET_DOES_NOT_PERSIST across structured / URL / fragment / header /
    free-text delimiter variants and every persisted surface."""

    @pytest.mark.parametrize(
        "text",
        [
            "auth=Bearer SECRET_INV11}",
            "auth=Bearer SECRET_INV11]",
            "auth=Bearer SECRET_INV11)",
            "auth=Bearer SECRET_INV11;",
            "auth=Bearer SECRET_INV11,",
            "auth=Bearer SECRET_INV11&x=1",
            'auth="Bearer SECRET_INV11"',
            '{"auth":"Bearer SECRET_INV11"}',
            '{"nested": {"auth":"Bearer SECRET_INV11"}}',
            "https://example.test/?auth=SECRET_INV11&x=1",
            "https://example.test/#auth=SECRET_INV11",
            "Authorization: Bearer SECRET_INV11",
            "Cookie: abc=SECRET_INV11",
            "X-API-Key: SECRET_INV11",
            "token=SECRET_INV11",
            "token=SECRET_INV11\nnext=line",
        ],
    )
    def test_free_text_delimiter_variants_redact_whole_value(self, text):
        cleaned = redact_text(text)
        assert "SECRET_INV11" not in cleaned

    def test_structured_and_persisted_surfaces_hold_zero_sentinel(self, tmp_path):
        from fastapi.testclient import TestClient

        from backend.api import create_app
        from backend.task_service import TaskService
        from tests.test_tasks import FakeEngine

        TOKEN = "inv11-token"
        AUTH = {"Authorization": f"Bearer {TOKEN}"}
        service, repository, engine_root = make_result_service(tmp_path)
        task = make_task(repository, tmp_path, task_id="inv11")
        path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-10-11.jsonl"
        sentinel = "SECRET_INV11_XYZ"
        raw = {
            "note_id": "A",
            "desc": f"auth=Bearer {sentinel}",
            "nested": {"token": sentinel},
            "note_url": f"https://example.test/?auth={sentinel}#frag={sentinel}",
        }
        result = capture_records(service, task, [raw], path)
        task_service = TaskService(repository, FakeEngine(), tmp_path / "data", result_service=service)
        with TestClient(create_app(task_service, TOKEN)) as client:
            page = client.get(
                f"/api/tasks/{task.id}/results/{result.files[0].id}/records", headers=AUTH
            ).json()
            assert sentinel not in json.dumps(page)
            export = client.post(
                f"/api/tasks/{task.id}/results/{result.files[0].id}/export",
                headers=AUTH, json={"format": "jsonl"},
            ).json()
            exported = (task.output_directory / "exports" / export["fileName"]).read_text(
                encoding="utf-8"
            )
            assert sentinel not in exported
        # SQLite bytes scan: the sentinel never persisted anywhere.
        with sqlite3.connect(repository.path) as connection:
            for (blob,) in connection.execute(
                "SELECT snapshot_json FROM evidence_versions WHERE task_id=?", (task.id,)
            ).fetchall():
                assert blob is not None and sentinel not in blob
        # The snapshot itself is redacted.
        snapshot = evidence_repo(service).list_for_dataset(task.id, "contents")[0].snapshot()
        assert sentinel not in json.dumps(snapshot, ensure_ascii=False)
