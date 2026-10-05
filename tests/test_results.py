import asyncio
import csv
import json
import os
import shutil
import sqlite3
import subprocess
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from backend.api import create_app
from backend.contract import CrawlerRequest
from backend.result import ResultExportError, ResultFile, ResultFileMissingError, ResultParseError, ResultStatus, TaskResult
from backend.result_repository import SQLiteResultRepository
from backend.result_service import ResultService
from backend.task import CrawlerTask, TaskStatus, utc_now
from backend.task_repository import SQLiteTaskRepository
from backend.task_service import TaskService
from tests.test_tasks import FakeEngine, wait_for


TOKEN = "result-test-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def make_task(
    repository,
    tmp_path,
    task_id="task-result",
    save="jsonl",
    status=TaskStatus.COMPLETED,
    platform="xhs",
):
    now = utc_now()
    task = CrawlerTask(
        task_id,
        platform,
        "search",
        task_id,
        CrawlerRequest(platform=platform, crawlerType="search", input=task_id, saveOption=save).model_dump(by_alias=True),
        status,
        now,
        now,
        tmp_path / "data" / "tasks" / task_id,
        finished_at=now if status in {TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED} else None,
    )
    (task.output_directory / "logs").mkdir(parents=True)
    repository.create(task)
    return task


def make_result_service(tmp_path, opener=None):
    repository = SQLiteTaskRepository(tmp_path / "data" / "app.db")
    engine_root = tmp_path / "engine"
    engine_root.mkdir()
    service = ResultService(
        SQLiteResultRepository(repository.path), repository, engine_root, tmp_path / "data", opener
    )
    return service, repository, engine_root


class WritingEngine(FakeEngine):
    def __init__(self, output):
        super().__init__()
        self.output = output

    async def start(self, config, log_sink=None):
        self.output.parent.mkdir(parents=True, exist_ok=True)
        record = {
            "note_id": config.input,
            "title": f"Title {config.input}",
            "desc": f"Body {config.input}",
            "nickname": f"Author {config.input}",
            "note_url": f"https://example.test/{config.input}?xsec_token=secret-{config.input}",
            "xsec_token": f"secret-{config.input}",
            "Cookie": f"cookie-{config.input}",
        }
        with self.output.open("a", encoding="utf-8") as file:
            file.write(json.dumps(record) + "\n")
        return await super().start(config, log_sink)


def make_directory_link(link, target):
    try:
        link.symlink_to(target, target_is_directory=True)
        return
    except OSError as exc:
        if os.name != "nt":
            pytest.skip(f"directory links are unavailable: {exc}")
        completed = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            capture_output=True,
            text=True,
        )
        if completed.returncode:
            pytest.skip(f"directory links are unavailable: {exc}; {completed.stderr}")


def test_task_attribution_is_incremental_sanitized_and_persistent(tmp_path):
    result_service, repository, engine_root = make_result_service(tmp_path)
    output = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-08-23.jsonl"
    output.parent.mkdir(parents=True)
    output.write_text(json.dumps({"note_id": "legacy", "title": "old"}) + "\n", encoding="utf-8")
    engine = WritingEngine(output)
    task_service = TaskService(repository, engine, tmp_path / "data", result_service=result_service)

    async def scenario():
        tasks = []
        for index, value in enumerate(("A", "B")):
            task = await task_service.create_task(
                CrawlerRequest(platform="xhs", crawlerType="search", input=value), True
            )
            await wait_for(task_service, task.id, TaskStatus.RUNNING)
            engine.finish(index)
            await wait_for(task_service, task.id, TaskStatus.COMPLETED)
            for _ in range(100):
                try:
                    result_service.get_task_result(task.id)
                    break
                except Exception:
                    await asyncio.sleep(0.01)
            tasks.append(task)
        await task_service.shutdown()
        return tasks

    first, second = asyncio.run(scenario())
    first_result = result_service.get_task_result(first.id)
    second_result = result_service.get_task_result(second.id)
    assert first_result.files[0].start_record == 1 and first_result.record_count == 1
    assert second_result.files[0].start_record == 2 and second_result.record_count == 1
    first_records, total = result_service.get_records(first.id, first_result.files[0].id, query="title a")
    assert total == 1 and first_records[0].normalized["id"] == "A"
    assert "secret-A" not in json.dumps(first_records[0].raw)

    export, count = result_service.export(first.id, first_result.files[0].id, "csv")
    assert count == 1 and export.read_text(encoding="utf-8-sig").find("secret-A") == -1

    restarted = ResultService(
        SQLiteResultRepository(repository.path), SQLiteTaskRepository(repository.path), engine_root, tmp_path / "data"
    )
    records, total = restarted.get_records(second.id, second_result.files[0].id)
    assert total == 1 and records[0].normalized["id"] == "B"


def test_recursive_sanitize_covers_platform_credential_keys():
    value = {
        "sign": "secret",
        "signature": "secret",
        "cookies": "secret",
        "SESSDATA": "secret",
        "bili_jct": "secret",
        "dedeuserid_ckmd5": "secret",
        "STOKEN": "secret",
        "PTOKEN": "secret",
        "sessionid": "secret",
        "nested": {"web_session": "secret", "xsec_token": "secret"},
    }

    sanitized = ResultService._sanitize(value)

    assert sanitized["nested"] == {"web_session": "***", "xsec_token": "***"}
    assert all(
        item == "***" for key, item in sanitized.items() if key != "nested"
    )
    assert ResultService._sanitize({"design": "modern", "assignment": "homework"}) == {
        "design": "modern", "assignment": "homework"
    }


def test_preview_and_all_exports_have_zero_plaintext_secret_hits(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path)
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-09-02.jsonl"
    secret = "plaintext-hit-must-be-zero"
    raw = {
        "note_id": "secure-result",
        "title": "Sanitized",
        "desc": f"sessionid={secret}",
        "note_url": f"https://example.test/note?access_token={secret}&public=kept",
        "session_id": secret,
        "nested": {"web_session": secret, "items": [{"api_key": secret}]},
        "values": [f"authorization={secret}", {"refresh_token": secret}],
    }
    service.begin_capture(task)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(raw) + "\n", encoding="utf-8")
    result = service.finish_capture(task)

    records, total = service.get_records(task.id, result.files[0].id)
    preview = json.dumps(records[0].raw, ensure_ascii=False)
    normalized = json.dumps(records[0].normalized["raw_sanitized"], ensure_ascii=False)
    assert total == 1
    assert secret not in preview
    assert secret not in normalized
    assert records[0].raw["nested"]["items"][0]["api_key"] == "***"

    exported = []
    for output_format in ("json", "jsonl", "csv"):
        export, count = service.export(task.id, result.files[0].id, output_format)
        assert count == 1
        exported.append(export.read_text(encoding="utf-8-sig"))
    assert secret not in "".join(exported)


def test_csv_export_preserves_fields_added_after_the_first_record(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path)
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-08-30.jsonl"
    service.begin_capture(task)
    path.parent.mkdir(parents=True)
    path.write_text(
        "\n".join(json.dumps(record) for record in (
            {"note_id": "first", "title": "=HYPERLINK(\"https://example.com\")"},
            {"note_id": "second", "title": "Second", "optional": "kept", "+formula": "@unsafe"},
        )) + "\n",
        encoding="utf-8",
    )
    result = service.finish_capture(task)

    export, count = service.export(task.id, result.files[0].id, "csv")
    with export.open(encoding="utf-8-sig", newline="") as file:
        rows = list(csv.DictReader(file))

    assert count == 2
    assert rows[0]["optional"] == "" and rows[1]["optional"] == "kept"
    assert rows[0]["title"].startswith("'=")
    assert rows[1]["'+formula"] == "'@unsafe"


def test_export_rejects_exports_directory_junction_escape(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path)
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-09-13.jsonl"
    service.begin_capture(task)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"note_id": "safe"}) + "\n", encoding="utf-8")
    result = service.finish_capture(task)
    outside = tmp_path / "outside"
    outside.mkdir()
    make_directory_link(task.output_directory / "exports", outside)

    with pytest.raises(ResultExportError):
        service.export(task.id, result.files[0].id, "jsonl")

    assert list(outside.iterdir()) == []


def test_export_rejects_task_directory_junction_escape(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path)
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-09-14.jsonl"
    service.begin_capture(task)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"note_id": "safe"}) + "\n", encoding="utf-8")
    result = service.finish_capture(task)
    outside = tmp_path / "outside-task"
    outside.mkdir()
    shutil.rmtree(task.output_directory)
    make_directory_link(task.output_directory, outside)

    with pytest.raises(ResultExportError):
        service.export(task.id, result.files[0].id, "json")

    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("link_at_root", [True, False], ids=["root", "ancestor"])
def test_export_rejects_configured_data_root_reparse(tmp_path, link_at_root):
    repository = SQLiteTaskRepository(tmp_path / "app.db")
    engine_root = tmp_path / "engine"
    engine_root.mkdir()
    actual_parent = tmp_path / "actual-parent"
    actual_root = actual_parent / "data"
    actual_root.mkdir(parents=True)
    if link_at_root:
        configured_root = tmp_path / "configured-data"
        make_directory_link(configured_root, actual_root)
    else:
        configured_parent = tmp_path / "configured-parent"
        make_directory_link(configured_parent, actual_parent)
        configured_root = configured_parent / "data"
    service = ResultService(
        SQLiteResultRepository(repository.path), repository, engine_root, configured_root
    )
    task = make_task(repository, actual_parent)
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-09-14.jsonl"
    service.begin_capture(task)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"note_id": "safe"}) + "\n", encoding="utf-8")
    result = service.finish_capture(task)

    failure = None
    try:
        service.export(task.id, result.files[0].id, "jsonl")
    except ResultExportError as exc:
        failure = exc

    outside_exports = actual_root / "tasks" / task.id / "exports"
    assert failure is not None and not outside_exports.exists()


def test_export_revalidates_directory_immediately_before_write(tmp_path, monkeypatch):
    service, repository, engine_root = make_result_service(tmp_path)
    # Legacy dataset (no evidence rows): export iterates the source through
    # _task_records, which is the boundary this test revalidates.  The
    # Evidence-backed export path has its own snapshot-content regression
    # tests in tests/test_evidence.py / tests/test_evidence_remediation.py.
    service.evidence_repository = None
    task = make_task(repository, tmp_path)
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-09-14.jsonl"
    service.begin_capture(task)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"note_id": "safe", "title": "Safe"}) + "\n", encoding="utf-8")
    result = service.finish_capture(task)
    exports = task.output_directory / "exports"
    outside = tmp_path / "outside-replacement"
    outside.mkdir()
    original_records = service._task_records
    original_write = ResultService._write_export
    replaced = False
    outside_writes = []

    def replace_before_write(file):
        nonlocal replaced
        if not replaced:
            replaced = True
            shutil.rmtree(exports)
            make_directory_link(exports, outside)
        yield from original_records(file)

    def observe_write(target, values, output_format, fieldnames=None):
        count = original_write(target, values, output_format, fieldnames)
        outside_writes.extend(outside.iterdir())
        return count

    monkeypatch.setattr(service, "_task_records", replace_before_write)
    monkeypatch.setattr(ResultService, "_write_export", staticmethod(observe_write))

    with pytest.raises(ResultExportError):
        service.export(task.id, result.files[0].id, "csv")

    assert outside_writes == []
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("save", ["json", "csv"])
def test_json_and_csv_adapters_attribute_only_new_records(tmp_path, save):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, save=save)
    path = engine_root / "data" / "xhs" / save / f"search_contents_2026-08-23.{save}"
    path.parent.mkdir(parents=True)
    old = {"note_id": "old", "title": "Old"}
    new = {"note_id": "new", "title": "New"}
    if save == "json":
        path.write_text(json.dumps([old]), encoding="utf-8")
    else:
        with path.open("w", encoding="utf-8-sig", newline="") as file:
            writer = csv.DictWriter(file, fieldnames=old)
            writer.writeheader()
            writer.writerow(old)
    service.begin_capture(task)
    if save == "json":
        path.write_text(json.dumps([old, new]), encoding="utf-8")
    else:
        with path.open("a", encoding="utf-8-sig", newline="") as file:
            csv.DictWriter(file, fieldnames=old).writerow(new)
    result = service.finish_capture(task)
    records, total = service.get_records(task.id, result.files[0].id)
    assert total == 1 and records[0].normalized["id"] == "new"


def test_bilibili_result_alias_and_normalization(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, platform="bili")
    service.begin_capture(task)
    path = engine_root / "data" / "bili" / "jsonl" / "search_videos_2026-08-23.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps({"video_id": "BV1safe", "title": "Public title", "nickname": "Public author"}) + "\n",
        encoding="utf-8",
    )

    result = service.finish_capture(task)
    records, total = service.get_records(task.id, result.files[0].id)

    assert result.files[0].dataset_type == "contents"
    assert total == 1
    assert records[0].normalized["platform"] == "bili"
    assert records[0].normalized["id"] == "BV1safe"
    assert records[0].normalized["title"] == "Public title"


def test_bilibili_excel_uses_upstream_directory_name(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, save="excel", platform="bili")
    service.begin_capture(task)
    workbook = engine_root / "data" / "bilibili" / "bilibili_search_20260823_120000.xlsx"
    workbook.parent.mkdir(parents=True)
    workbook.write_bytes(b"fake workbook")

    result = service.finish_capture(task)

    assert result.files[0].dataset_type == "workbook"


@pytest.mark.parametrize(
    ("platform", "directory", "raw", "expected"),
    [
        ("dy", "douyin", {"aweme_id": "dy1", "desc": "D", "nickname": "A", "liked_count": "1"}, "dy1"),
        ("ks", "kuaishou", {"video_id": "ks1", "desc": "K", "nickname": "A", "liked_count": "2"}, "ks1"),
        ("wb", "weibo", {"note_id": "wb1", "content": "W", "nickname": "A", "liked_count": "3"}, "wb1"),
        ("tieba", "tieba", {"note_id": "tb1", "desc": "T", "user_nickname": "A", "total_replay_num": 4}, "tb1"),
        ("zhihu", "zhihu", {"content_id": "zh1", "content_text": "Z", "user_nickname": "A", "voteup_count": 5}, "zh1"),
    ],
)
def test_new_platform_result_directory_and_normalized_record(tmp_path, platform, directory, raw, expected):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, platform=platform)
    service.begin_capture(task)
    path = engine_root / "data" / directory / "jsonl" / "search_contents_2026-08-25.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(raw) + "\n", encoding="utf-8")

    result = service.finish_capture(task)
    records, total = service.get_records(task.id, result.files[0].id)

    assert total == 1
    assert records[0].normalized["id"] == expected
    assert records[0].normalized["platform"] == platform
    assert records[0].normalized["dataset"] == "contents"
    assert records[0].normalized["raw_sanitized"] == records[0].raw


def test_excel_metadata_missing_file_and_schema_migration(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path, save="excel")
    service.begin_capture(task)
    workbook = engine_root / "data" / "xhs" / "xhs_search_20260823_120000.xlsx"
    workbook.parent.mkdir(parents=True)
    workbook.write_bytes(b"fake workbook")
    result = service.finish_capture(task)
    assert result.status == ResultStatus.AVAILABLE and result.files[0].dataset_type == "workbook"
    with pytest.raises(ResultParseError):
        service.get_records(task.id, result.files[0].id)
    workbook.unlink()
    assert service.get_task_result(task.id).status == ResultStatus.MISSING
    with pytest.raises(ResultFileMissingError):
        service.get_records(task.id, result.files[0].id)

    with sqlite3.connect(repository.path) as connection:
        connection.execute("DROP TABLE result_files")
        connection.execute("DROP TABLE task_results")
        connection.execute("PRAGMA user_version = 1")
    migrated = SQLiteTaskRepository(repository.path)
    assert migrated.get(task.id).id == task.id
    with sqlite3.connect(repository.path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == SQLiteTaskRepository.SCHEMA_VERSION


def test_partial_malformed_and_discovery_failure_do_not_change_task_status(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    partial = make_task(repository, tmp_path, "task-partial", status=TaskStatus.FAILED)
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-08-23.jsonl"
    path.parent.mkdir(parents=True)
    service.begin_capture(partial)
    path.write_text('{"note_id":"valid"}\n{not-json}\n', encoding="utf-8")
    result = service.finish_capture(partial)
    assert result.status == ResultStatus.PARTIAL
    assert result.record_count == 1 and result.files[0].parse_errors == 1

    completed = make_task(repository, tmp_path, "task-discovery")
    service._captures[completed.id] = RuntimeError("Cookie: never-store-this")
    failed_discovery = service.finish_capture(completed)
    assert failed_discovery.status == ResultStatus.DISCOVERY_FAILED
    assert repository.get(completed.id).status == TaskStatus.COMPLETED
    assert "never-store-this" not in (failed_discovery.error_message or "")


def test_result_api_is_authenticated_paginated_and_opens_only_indexed_folder(tmp_path):
    opened = []
    result_service, repository, engine_root = make_result_service(tmp_path, opened.append)
    task = make_task(repository, tmp_path)
    result_service.begin_capture(task)
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-08-23.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text(
        "\n".join(json.dumps({"note_id": str(index), "title": f"Needle {index}"}) for index in range(3)) + "\n",
        encoding="utf-8",
    )
    result = result_service.finish_capture(task)
    new_root = tmp_path / "new-results"
    new_root.mkdir()
    result_service.result_root = new_root
    task_service = TaskService(repository, FakeEngine(), tmp_path / "data", result_service=result_service)
    client = TestClient(create_app(task_service, TOKEN))

    with client:
        assert client.get("/api/results").status_code == 401
        summaries = client.get("/api/results", headers=AUTH).json()
        assert summaries[0]["recordCount"] == 3
        dataset = summaries[0]["datasets"][0]
        page = client.get(
            f"/api/tasks/{task.id}/results/{dataset['id']}/records?offset=1&limit=1&q=needle",
            headers=AUTH,
        ).json()
        assert page["total"] == 3 and page["items"][0]["normalized"]["id"] == "1"
        assert client.get(
            f"/api/tasks/{task.id}/results/..%2F..%2Fsecret/records", headers=AUTH
        ).status_code == 404
        assert client.post(f"/api/tasks/{task.id}/results/open-folder", headers=AUTH).status_code == 200
        assert opened == [path.parent.resolve()]
        exported = client.post(
            f"/api/tasks/{task.id}/results/{dataset['id']}/export",
            headers=AUTH,
            json={"format": "jsonl"},
        ).json()
        assert exported["recordCount"] == 3


def test_result_discovery_rejects_directory_link_escape(tmp_path):
    service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    search_root = engine_root / "data" / "xhs" / "jsonl"
    search_root.parent.mkdir(parents=True)
    try:
        search_root.symlink_to(outside, target_is_directory=True)
    except OSError as exc:
        if os.name != "nt":
            pytest.skip(f"directory links are unavailable: {exc}")
        completed = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(search_root), str(outside)],
            capture_output=True,
            text=True,
        )
        if completed.returncode:
            pytest.skip(f"directory links are unavailable: {exc}; {completed.stderr}")
    (outside / "search_contents_2026-09-02.jsonl").write_text(
        json.dumps({"note_id": "outside"}) + "\n", encoding="utf-8"
    )

    service.begin_capture(task)
    result = service.finish_capture(task)

    assert result.status == ResultStatus.DISCOVERY_FAILED
    assert result.files == []


def test_indexed_result_operations_reject_paths_outside_trusted_roots(tmp_path):
    opened = []
    service, repository, _ = make_result_service(tmp_path, opened.append)
    task = make_task(repository, tmp_path)
    outside = tmp_path / "outside.jsonl"
    outside.write_text(json.dumps({"note_id": "outside"}) + "\n", encoding="utf-8")
    now = datetime.now(timezone.utc)
    file = ResultFile(
        "dataset-outside", "result-outside", task.id, "contents", "jsonl",
        outside, outside.stat().st_size, now, record_count=1,
    )
    service.repository.save(TaskResult(
        "result-outside", task.id, task.platform, task.crawler_type, task.status.value,
        ResultStatus.AVAILABLE, now, files=[file],
    ))

    with pytest.raises(ResultFileMissingError):
        service.get_records(task.id, file.id)
    with pytest.raises(ResultFileMissingError):
        service.export(task.id, file.id, "json")
    with pytest.raises(ResultFileMissingError):
        service.open_result_folder(task.id)
    assert opened == []
