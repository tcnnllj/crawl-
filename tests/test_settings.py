import json
import os
import sqlite3
import subprocess
import time
import tomllib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.api import create_app, create_default_task_service
from backend.path_safety import PathSafetyError
from backend.settings import SettingsError, SettingsService
from backend.task_repository import SQLiteTaskRepository
from backend.task_service import TaskService
from tests.test_tasks import FakeEngine


TOKEN = "settings-test-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def make_directory_link(link: Path, target: Path) -> None:
    if os.name == "nt":
        completed = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            capture_output=True,
            text=True,
        )
        if completed.returncode:
            pytest.skip(f"directory junctions are unavailable: {completed.stderr}")
        return
    link.symlink_to(target, target_is_directory=True)


def setup_settings(tmp_path):
    repository = SQLiteTaskRepository(tmp_path / "app.db")
    service = TaskService(repository, FakeEngine(), tmp_path / "data")
    service.data_root.mkdir()
    app = create_app(service, TOKEN)
    return TestClient(app), app.state.settings_service, repository, service


def update_payload(directory, results_directory=None, **overrides):
    payload = {
        "general": {"language": "zh-CN", "theme": "dark", "startBehavior": "tasks"},
        "browser": {"mode": "existing"},
        "data": {
            "dataDirectory": str(directory),
            "resultsDirectory": str(results_directory or directory),
        },
        "proxy": {"mode": "manual", "url": "http://proxy.example:8080"},
        "advanced": {"defaultMaxItems": 42, "commentsDefault": True, "debugLogLevel": "debug"},
    }
    payload.update(overrides)
    return payload


def test_settings_migrate_persist_and_apply_without_moving_history(tmp_path):
    client, _, repository, service = setup_settings(tmp_path)
    next_root = tmp_path / "next-data"
    results_root = tmp_path / "next-results"
    next_root.mkdir()
    results_root.mkdir()
    with client:
        assert client.get("/api/settings").status_code == 401
        saved = client.put(
            "/api/settings", headers=AUTH, json=update_payload(next_root, results_root)
        )
        assert saved.status_code == 200
        assert saved.json()["data"]["dataDirectory"] == str(next_root.resolve())
        assert saved.json()["data"]["resultsDirectory"] == str(results_root.resolve())
        assert saved.json()["advanced"]["backendPort"] == 8765
        assert service.data_root == next_root.resolve() / "MediaCrawlerDesktop"
        assert client.app.state.settings_service.resolver.result_root == results_root.resolve() / "MediaCrawlerDesktop"
        task = client.post("/api/tasks", headers=AUTH, json={"platform": "xhs", "crawlerType": "search", "input": "defaults"}).json()
        persisted = repository.get(task["id"])
        assert persisted.output_directory.is_relative_to(next_root / "MediaCrawlerDesktop" / "tasks")
        expected = {
            "maxItems": 42,
            "comments": True,
            "browserMode": "existing",
            "proxyMode": "manual",
            "proxyUrl": "http://proxy.example:8080",
        }
        assert {key: persisted.configuration[key] for key in expected} == expected
    with sqlite3.connect(repository.path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == SQLiteTaskRepository.SCHEMA_VERSION
        assert connection.execute("SELECT theme FROM application_settings WHERE id=1").fetchone()[0] == "dark"

    restarted = SettingsService(repository.path, service, client.app.state.account_service)
    assert restarted.get().advanced.default_max_items == 42
    assert restarted.get().proxy.url == "http://proxy.example:8080"


def test_result_directory_change_waits_for_non_terminal_tasks(tmp_path):
    client, settings, _, _ = setup_settings(tmp_path)
    current_root = tmp_path / "current-results"
    next_root = tmp_path / "next-results"
    current_root.mkdir()
    next_root.mkdir()
    with client:
        assert client.put(
            "/api/settings", headers=AUTH, json=update_payload(tmp_path / "data", current_root)
        ).status_code == 200
        task = client.post(
            "/api/tasks",
            headers=AUTH,
            json={"platform": "xhs", "crawlerType": "search", "input": "active"},
        ).json()
        client.post(f"/api/tasks/{task['id']}/start", headers=AUTH)
        for _ in range(100):
            task = client.get(f"/api/tasks/{task['id']}", headers=AUTH).json()
            if task["status"] in {"starting", "waiting_login", "running"}:
                break
            time.sleep(0.01)
        blocked = client.put(
            "/api/settings", headers=AUTH, json=update_payload(tmp_path / "data", next_root)
        )
        assert blocked.status_code == 409
        assert blocked.json()["error"]["code"] == "DATA_BUSY"
        assert settings.resolver.result_root == current_root.resolve() / "MediaCrawlerDesktop"
        client.post(f"/api/tasks/{task['id']}/stop", headers=AUTH)
        for _ in range(100):
            task = client.get(f"/api/tasks/{task['id']}", headers=AUTH).json()
            if task["status"] == "cancelled":
                break
            time.sleep(0.01)
        saved = client.put(
            "/api/settings", headers=AUTH, json=update_payload(tmp_path / "data", next_root)
        )
        assert saved.status_code == 200
        assert settings.resolver.result_root == next_root.resolve() / "MediaCrawlerDesktop"


def test_settings_reject_invalid_directory_proxy_credentials_and_port(tmp_path):
    client, _, _, _ = setup_settings(tmp_path)
    with client:
        relative = client.put("/api/settings", headers=AUTH, json=update_payload("relative"))
        assert relative.status_code == 400
        assert relative.json()["error"]["code"] == "DIRECTORY_INVALID"

        root = client.put(
            "/api/settings", headers=AUTH, json=update_payload(Path(tmp_path.anchor))
        )
        assert root.status_code == 400
        assert root.json()["error"]["code"] == "DIRECTORY_INVALID"

        home = client.put(
            "/api/settings", headers=AUTH, json=update_payload(Path.home())
        )
        assert home.status_code == 400
        assert home.json()["error"]["code"] == "DIRECTORY_INVALID"

        traversal = client.put(
            "/api/settings",
            headers=AUTH,
            json=update_payload(str(tmp_path / "data" / ".." / "data")),
        )
        assert traversal.status_code == 400
        assert traversal.json()["error"]["code"] == "DIRECTORY_INVALID"

        with pytest.raises(SettingsError):
            SettingsService._validate_directory("\0malformed")
        for unsafe_root in ("C:/", "D:/", r"\\server\share"):
            with pytest.raises(SettingsError):
                SettingsService._validate_directory(unsafe_root)
        protected = [
            Path(__file__).resolve().parents[1],
            Path(__file__).resolve().parents[2] / "MediaCrawler-main",
            Path(os.environ["APPDATA"]).resolve().parent,
            Path(os.environ["PROGRAMFILES"]).resolve(),
        ]
        for unsafe_root in protected:
            with pytest.raises(SettingsError):
                SettingsService._validate_directory(str(unsafe_root))

        credentials = update_payload(tmp_path / "data", proxy={"mode": "manual", "url": "http://user:password@proxy.example:8080"})
        assert client.put("/api/settings", headers=AUTH, json=credentials).json()["error"]["code"] == "INVALID_INPUT"

        bad_port = update_payload(tmp_path / "data", proxy={"mode": "manual", "url": "http://proxy.example:70000"})
        assert client.put("/api/settings", headers=AUTH, json=bad_port).json()["error"]["code"] == "INVALID_INPUT"


def test_settings_report_is_allowlisted_and_directory_permission_failure_is_stable(tmp_path, monkeypatch):
    client, settings, _, _ = setup_settings(tmp_path)
    with client:
        assert client.get("/api/diagnostics").status_code == 401
        assert client.post("/api/diagnostics/report").status_code == 401
        assert client.put("/api/settings").status_code == 401
        assert client.put("/api/settings", headers=AUTH, json=update_payload(tmp_path / "data")).status_code == 200

        report = client.post("/api/diagnostics/report", headers=AUTH).json()["content"]
        parsed = json.loads(report)
        assert parsed["configuration"]["proxyMode"] == "manual"
        assert "proxy.example" not in report
        assert TOKEN not in report
        assert not any(word in report.lower() for word in ("cookie", "password", "browser storage"))
        assert any(check["id"] == "credential-store" for check in parsed["checks"])

        def denied(*_args, **_kwargs):
            raise PermissionError("denied")

        monkeypatch.setattr("backend.settings.tempfile.NamedTemporaryFile", denied)
        response = client.put("/api/settings", headers=AUTH, json=update_payload(tmp_path / "data"))
        assert response.status_code == 400
        assert response.json()["error"]["code"] == "DIRECTORY_NOT_WRITABLE"


def test_clear_data_removes_tasks_logs_exports_and_results_but_keeps_settings(tmp_path, monkeypatch):
    profiles_root = tmp_path / "profiles"
    profiles_root.mkdir()
    monkeypatch.setenv("MEDIACRAWLER_CRAWLER_WORK_ROOT", str(profiles_root))
    client, _, repository, _ = setup_settings(tmp_path)
    task_root = tmp_path / "task-data"
    results_root = tmp_path / "crawler-results"
    old_results_root = tmp_path / "old-results"
    task_root.mkdir()
    results_root.mkdir()
    old_results_root.mkdir()
    with client:
        assert client.post("/api/data/clear").status_code == 401
        assert client.put(
            "/api/settings", headers=AUTH, json=update_payload(task_root, old_results_root)
        ).status_code == 200
        assert client.put(
            "/api/settings", headers=AUTH, json=update_payload(task_root, results_root)
        ).status_code == 200
        task = client.post(
            "/api/tasks",
            headers=AUTH,
            json={"platform": "ks", "crawlerType": "search", "input": "cleanup"},
        ).json()
        output = repository.get(task["id"]).output_directory
        (output / "exports").mkdir()
        (output / "exports" / "data.jsonl").write_text("{}\n", encoding="utf-8")
        profile = profiles_root / "cdp_ks_user_data_dir" / "Local State"
        profile.parent.mkdir(parents=True)
        profile.write_text("keep", encoding="utf-8")
        raw = results_root / "MediaCrawlerDesktop" / "kuaishou" / "jsonl" / "search_contents.jsonl"
        raw.parent.mkdir(parents=True)
        raw.write_text("{}\n", encoding="utf-8")
        old_raw = old_results_root / "kuaishou" / "jsonl" / "old.jsonl"
        old_raw.parent.mkdir(parents=True)
        old_raw.write_text("{}\n", encoding="utf-8")
        with sqlite3.connect(repository.path) as connection:
            connection.execute(
                "INSERT INTO account_sessions VALUES (?, ?, ?, ?, ?, ?)",
                ("ks", "logged_in", task["createdAt"], task["createdAt"], None, None),
            )
            connection.execute(
                "INSERT INTO task_results VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                ("result-clean", task["id"], "ks", "search", "pending", "available", task["createdAt"], None),
            )
            connection.execute(
                "INSERT INTO result_files VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    "dataset-clean", "result-clean", task["id"], "contents", "jsonl",
                    str(old_raw), old_raw.stat().st_size, task["createdAt"], 0, 1, 0, "legacy",
                ),
            )
            connection.execute(
                "INSERT OR IGNORE INTO storage_roots (kind, path, trusted) VALUES ('results', ?, 0)",
                (str(old_results_root.resolve()),),
            )

        cleared = client.post("/api/data/clear", headers=AUTH)
        assert cleared.status_code == 200, cleared.json()
        assert cleared.json()["tasks"] == 1
        assert cleared.json()["preserved"] == 1
        assert not output.exists() and not (results_root / "MediaCrawlerDesktop" / "kuaishou").exists()
        assert (tmp_path / "old-results" / "kuaishou").exists()
        assert profile.read_text(encoding="utf-8") == "keep"
        assert client.get("/api/tasks", headers=AUTH).json() == []
        assert client.get("/api/settings", headers=AUTH).json()["data"]["resultsDirectory"] == str(results_root)
    with sqlite3.connect(repository.path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM crawler_tasks").fetchone()[0] == 0
        assert connection.execute("SELECT COUNT(*) FROM task_results").fetchone()[0] == 0
        assert connection.execute("SELECT COUNT(*) FROM result_files").fetchone()[0] == 0
        assert connection.execute("SELECT COUNT(*) FROM account_sessions").fetchone()[0] == 1


def test_clear_data_preserves_unowned_platform_directory_with_zero_tasks(tmp_path):
    client, _, _, _ = setup_settings(tmp_path)
    task_root = tmp_path / "task-data"
    results_root = tmp_path / "crawler-results"
    task_root.mkdir()
    results_root.mkdir()
    manual = results_root / "xhs" / "user.txt"
    manual.parent.mkdir()
    manual.write_text("keep", encoding="utf-8")

    with client:
        assert client.put(
            "/api/settings", headers=AUTH, json=update_payload(task_root, results_root)
        ).status_code == 200
        cleared = client.post("/api/data/clear", headers=AUTH)

    assert cleared.status_code == 200
    assert manual.read_text(encoding="utf-8") == "keep"


def test_existing_same_name_root_is_not_claimed_or_deleted(tmp_path):
    client, settings, _, _ = setup_settings(tmp_path)
    task_parent = tmp_path / "task-parent"
    results_parent = tmp_path / "results-parent"
    task_parent.mkdir()
    results_parent.mkdir()
    existing = results_parent / "MediaCrawlerDesktop"
    (existing / "xhs").mkdir(parents=True)
    root_file = existing / "user-original.txt"
    platform_file = existing / "xhs" / "user.txt"
    root_file.write_text("root", encoding="utf-8")
    platform_file.write_text("platform", encoding="utf-8")

    with client:
        configured = client.put(
            "/api/settings", headers=AUTH, json=update_payload(task_parent, results_parent)
        )
        assert configured.status_code == 200, configured.json()
        assert not (existing / ".mediacrawler-owner.json").exists()
        assert settings.resolver.result_root != existing

        cleared = client.post("/api/data/clear", headers=AUTH)
        assert cleared.status_code == 200, cleared.json()

    assert root_file.read_text(encoding="utf-8") == "root"
    assert platform_file.read_text(encoding="utf-8") == "platform"


@pytest.mark.parametrize(
    "marker",
    [
        "{not-json",
        json.dumps({"productId": "another-product", "formatVersion": 1, "rootId": "f" * 32}),
    ],
)
def test_unregistered_malformed_or_foreign_root_is_preserved(tmp_path, marker):
    client, settings, _, _ = setup_settings(tmp_path)
    task_parent = tmp_path / "task-parent"
    results_parent = tmp_path / "results-parent"
    task_parent.mkdir()
    existing = results_parent / "MediaCrawlerDesktop"
    (existing / "xhs").mkdir(parents=True)
    sentinel = existing / "xhs" / "user.txt"
    sentinel.write_text("keep", encoding="utf-8")
    original_marker = existing / ".mediacrawler-owner.json"
    original_marker.write_text(marker, encoding="utf-8")

    with client:
        configured = client.put(
            "/api/settings", headers=AUTH, json=update_payload(task_parent, results_parent)
        )
        assert configured.status_code == 200, configured.json()
        assert settings.resolver.result_root != existing
        assert original_marker.read_text(encoding="utf-8") == marker
        assert client.post("/api/data/clear", headers=AUTH).status_code == 200

    assert sentinel.read_text(encoding="utf-8") == "keep"


def test_registered_root_rejects_replaced_marker_and_registration_mismatch(tmp_path):
    client, settings, repository, _ = setup_settings(tmp_path)
    parent = tmp_path / "owned-parent"
    parent.mkdir()

    with client:
        configured = client.put(
            "/api/settings", headers=AUTH, json=update_payload(parent)
        )
        assert configured.status_code == 200, configured.json()
        root = settings.resolver.result_root
        sentinel = root / "xhs" / "owned.txt"
        sentinel.parent.mkdir(parents=True)
        sentinel.write_text("keep", encoding="utf-8")
        marker = root / ".mediacrawler-owner.json"
        original = json.loads(marker.read_text(encoding="utf-8"))

        marker.write_text(
            json.dumps({**original, "rootId": "0" * 32}), encoding="utf-8"
        )
        replaced = client.post("/api/data/clear", headers=AUTH)
        assert replaced.status_code == 500
        assert replaced.json()["error"]["code"] == "DATA_CLEAR_UNSAFE"
        assert sentinel.is_file()

        marker.write_text(json.dumps(original), encoding="utf-8")
        with sqlite3.connect(repository.path) as connection:
            columns = {row[1] for row in connection.execute("PRAGMA table_info(storage_roots)")}
            assert "owner_id" in columns
            connection.execute(
                "UPDATE storage_roots SET owner_id=? WHERE path=?",
                ("1" * 32, str(root)),
            )
        mismatched = client.post("/api/data/clear", headers=AUTH)
        assert mismatched.status_code == 500
        assert mismatched.json()["error"]["code"] == "DATA_CLEAR_UNSAFE"
        assert sentinel.is_file()


def test_restart_does_not_adopt_existing_unowned_same_name_root(tmp_path):
    client, _, repository, _ = setup_settings(tmp_path)
    task_parent = tmp_path / "task-parent"
    results_parent = tmp_path / "results-parent"
    task_parent.mkdir()
    existing = results_parent / "MediaCrawlerDesktop"
    (existing / "xhs").mkdir(parents=True)
    sentinel = existing / "xhs" / "user.txt"
    sentinel.write_text("keep", encoding="utf-8")

    with client:
        assert client.put(
            "/api/settings", headers=AUTH, json=update_payload(task_parent, results_parent)
        ).status_code == 200
    assert not (existing / ".mediacrawler-owner.json").exists()

    restarted_repository = SQLiteTaskRepository(repository.path)
    restarted_service = TaskService(restarted_repository, FakeEngine(), tmp_path / "restart-data")
    restarted_service.data_root.mkdir()
    restarted = TestClient(create_app(restarted_service, TOKEN))
    with restarted:
        assert restarted.post("/api/data/clear", headers=AUTH).status_code == 200

    assert not (existing / ".mediacrawler-owner.json").exists()
    assert sentinel.read_text(encoding="utf-8") == "keep"


def test_settings_apply_failure_rolls_back_api_sqlite_and_runtime(tmp_path, monkeypatch):
    client, settings, repository, service = setup_settings(tmp_path)
    next_parent = tmp_path / "next-parent"
    next_parent.mkdir()

    with client:
        before = settings.get()
        before_runtime_root = service.data_root
        before_result_root = settings.resolver.result_root

        def fail_after_partial_apply(_value):
            service.data_root = next_parent / "partial-runtime-root"
            raise RuntimeError("injected apply failure")

        monkeypatch.setattr(settings, "_apply", fail_after_partial_apply)
        response = client.put(
            "/api/settings",
            headers=AUTH,
            json=update_payload(next_parent),
        )

        assert response.status_code == 500
        assert response.json()["error"]["code"] == "SETTINGS_APPLY_FAILED"
        assert settings.get() == before
        assert service.data_root == before_runtime_root
        assert settings.resolver.result_root == before_result_root

    restarted = SettingsService(repository.path, service, client.app.state.account_service)
    assert restarted.get() == before


def test_settings_post_save_failure_rolls_back_sqlite_and_runtime(tmp_path, monkeypatch):
    client, settings, repository, service = setup_settings(tmp_path)
    current_parent = tmp_path / "current-parent"
    next_parent = tmp_path / "next-parent"
    current_parent.mkdir()
    next_parent.mkdir()

    with client:
        assert client.put(
            "/api/settings", headers=AUTH, json=update_payload(current_parent)
        ).status_code == 200
        before = settings.get()
        before_runtime_root = service.data_root
        before_result_root = settings.resolver.result_root
        original_save = settings._save

        def save_then_fail(value):
            original_save(value)
            raise SettingsError("SETTINGS_SAVE_FAILED", "injected persistence failure", 500)

        monkeypatch.setattr(settings, "_save", save_then_fail)
        response = client.put(
            "/api/settings", headers=AUTH, json=update_payload(next_parent)
        )

        assert response.status_code == 500
        assert response.json()["error"]["code"] == "SETTINGS_SAVE_FAILED"
        assert settings.get() == before
        assert service.data_root == before_runtime_root
        assert settings.resolver.result_root == before_result_root

    with sqlite3.connect(repository.path) as connection:
        stored = connection.execute(
            "SELECT data_directory, results_directory FROM application_settings WHERE id=1"
        ).fetchone()
    assert stored == (before.data.data_directory, before.data.results_directory)
    restarted = SettingsService(repository.path, service, client.app.state.account_service)
    assert restarted.get() == before


def test_settings_rollback_failure_is_reported_as_an_explicit_error(tmp_path, monkeypatch):
    client, settings, _, service = setup_settings(tmp_path)
    current_parent = tmp_path / "current-parent"
    next_parent = tmp_path / "next-parent"
    current_parent.mkdir()
    next_parent.mkdir()
    rollback_attempted = False

    with client:
        assert client.put(
            "/api/settings", headers=AUTH, json=update_payload(current_parent)
        ).status_code == 200
        before_runtime_root = service.data_root
        before_result_root = settings.resolver.result_root

        def fail_after_partial_apply(_value):
            service.data_root = next_parent / "partial-runtime-root"
            raise RuntimeError("injected apply failure")

        def fail_database_restore(_state):
            nonlocal rollback_attempted
            rollback_attempted = True
            raise sqlite3.OperationalError("injected rollback failure")

        monkeypatch.setattr(settings, "_apply", fail_after_partial_apply)
        monkeypatch.setattr(settings, "_restore_database_state", fail_database_restore)
        response = client.put(
            "/api/settings", headers=AUTH, json=update_payload(next_parent)
        )

        assert response.status_code == 500
        assert response.json()["error"]["code"] == "SETTINGS_APPLY_FAILED"
        assert "rollback was incomplete" in response.json()["error"]["message"]
        assert rollback_attempted is True
        assert service.data_root == before_runtime_root
        assert settings.resolver.result_root == before_result_root


def test_settings_owned_root_cleanup_failure_reports_incomplete_rollback(tmp_path, monkeypatch):
    client, settings, _, _ = setup_settings(tmp_path)
    next_parent = tmp_path / "next-parent"
    next_parent.mkdir()
    cleanup_attempted = False
    original_set_result_root = settings.resolver.set_result_root
    set_result_root_calls = 0

    def fail_apply_once(path):
        nonlocal set_result_root_calls
        set_result_root_calls += 1
        if set_result_root_calls == 1:
            raise RuntimeError("injected runtime apply failure")
        original_set_result_root(path)

    def fail_owned_root_cleanup(_root, _root_id):
        nonlocal cleanup_attempted
        cleanup_attempted = True
        raise OSError("injected owned-root cleanup failure")

    monkeypatch.setattr(settings.resolver, "set_result_root", fail_apply_once)
    monkeypatch.setattr(settings, "_discard_new_owned_root", fail_owned_root_cleanup)
    with client:
        response = client.put(
            "/api/settings", headers=AUTH, json=update_payload(next_parent)
        )

    assert response.status_code == 500
    assert response.json()["error"]["code"] == "SETTINGS_APPLY_FAILED"
    assert "rollback was incomplete" in response.json()["error"]["message"]
    assert cleanup_attempted is True
    assert any(
        (child / SettingsService.OWNER_MARKER).is_file()
        for child in next_parent.iterdir()
    )


def test_settings_apply_failure_removes_new_unregistered_owned_roots(tmp_path, monkeypatch):
    client, settings, repository, service = setup_settings(tmp_path)
    data_parent = tmp_path / "next-data"
    results_parent = tmp_path / "next-results"
    data_parent.mkdir()
    results_parent.mkdir()

    with client:
        before = settings.get()
        before_runtime_root = service.data_root
        original_set_result_root = settings.resolver.set_result_root
        calls = 0

        def fail_once(path):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise RuntimeError("injected runtime apply failure")
            original_set_result_root(path)

        monkeypatch.setattr(settings.resolver, "set_result_root", fail_once)
        response = client.put(
            "/api/settings",
            headers=AUTH,
            json=update_payload(data_parent, results_parent),
        )

        assert response.status_code == 500
        assert response.json()["error"]["code"] == "SETTINGS_APPLY_FAILED"
        assert settings.get() == before
        assert service.data_root == before_runtime_root

    owner_marked_roots = [
        child
        for parent in (data_parent, results_parent)
        for child in parent.iterdir()
        if (child / SettingsService.OWNER_MARKER).is_file()
    ]
    with sqlite3.connect(repository.path) as connection:
        registered = {
            Path(row[0])
            for row in connection.execute("SELECT path FROM storage_roots")
        }

    assert [root for root in owner_marked_roots if root not in registered] == []


def test_clear_data_rejects_malformed_owned_marker(tmp_path):
    client, settings, _, _ = setup_settings(tmp_path)
    task_root = tmp_path / "task-data"
    results_root = tmp_path / "crawler-results"
    task_root.mkdir()
    results_root.mkdir()

    with client:
        assert client.put(
            "/api/settings", headers=AUTH, json=update_payload(task_root, results_root)
        ).status_code == 200
        (settings.resolver.result_root / ".mediacrawler-owner.json").write_text(
            "{not-json", encoding="utf-8"
        )
        response = client.post("/api/data/clear", headers=AUTH)

    assert response.status_code == 500
    assert response.json()["error"]["code"] == "DATA_CLEAR_UNSAFE"


def test_clear_data_remembers_historical_roots_after_restart(tmp_path):
    client, _, repository, _ = setup_settings(tmp_path)
    old_tasks = tmp_path / "old-tasks"
    old_results = tmp_path / "old-results"
    current_tasks = tmp_path / "current-tasks"
    current_results = tmp_path / "current-results"
    for directory in (old_tasks, old_results, current_tasks, current_results):
        directory.mkdir()

    with client:
        assert client.put(
            "/api/settings", headers=AUTH, json=update_payload(old_tasks, old_results)
        ).status_code == 200
        task = client.post(
            "/api/tasks",
            headers=AUTH,
            json={"platform": "ks", "crawlerType": "search", "input": "restart-cleanup"},
        ).json()
        assert client.post(f"/api/tasks/{task['id']}/stop", headers=AUTH).status_code == 200
        raw = old_results / "kuaishou" / "jsonl" / "search_contents.jsonl"
        raw.parent.mkdir(parents=True)
        raw.write_text("{}\n", encoding="utf-8")
        with sqlite3.connect(repository.path) as connection:
            connection.execute(
                "INSERT INTO task_results VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    "result-restart", task["id"], "ks", "search", "cancelled",
                    "partial", task["createdAt"], None,
                ),
            )
            connection.execute(
                "INSERT INTO result_files VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    "dataset-restart", "result-restart", task["id"], "contents", "jsonl",
                    str(raw), raw.stat().st_size, task["createdAt"], 0, 1, 0, "legacy",
                ),
            )
        assert client.put(
            "/api/settings", headers=AUTH, json=update_payload(current_tasks, current_results)
        ).status_code == 200

    with sqlite3.connect(repository.path) as connection:
        connection.execute("DROP TABLE storage_roots")
        connection.execute("PRAGMA user_version = 5")
    restarted_repository = SQLiteTaskRepository(repository.path)
    restarted_service = TaskService(restarted_repository, FakeEngine(), tmp_path / "data")
    restarted = TestClient(create_app(restarted_service, TOKEN))
    with restarted:
        with sqlite3.connect(repository.path) as connection:
            inferred = set(connection.execute(
                "SELECT kind, path, trusted FROM storage_roots WHERE trusted=0"
            ))
        assert ("data", str((old_tasks / "MediaCrawlerDesktop").resolve()), 0) in inferred
        assert ("results", str(old_results.resolve()), 0) in inferred

        blocked = restarted.post("/api/data/clear", headers=AUTH)
        assert blocked.status_code == 200
        assert blocked.json()["preserved"] >= 1
        assert Path(task["outputDirectory"]).exists() and raw.is_file()

        assert restarted.put(
            "/api/settings", headers=AUTH, json=update_payload(old_tasks, old_results)
        ).status_code == 200
        assert restarted.put(
            "/api/settings", headers=AUTH, json=update_payload(current_tasks, current_results)
        ).status_code == 200
        cleared = restarted.post("/api/data/clear", headers=AUTH)
        assert cleared.status_code == 200, cleared.json()
        unrelated = old_results / "xhs" / "unrelated.txt"
        unrelated.parent.mkdir(parents=True)
        unrelated.write_text("keep", encoding="utf-8")
        assert restarted.post("/api/data/clear", headers=AUTH).status_code == 200
        assert unrelated.is_file()

    assert Path(task["outputDirectory"]).exists()
    assert raw.parent.exists()
    with sqlite3.connect(repository.path) as connection:
        rows = connection.execute(
            "SELECT kind, path, trusted, owner_id FROM storage_roots"
        ).fetchall()
    assert {row[0] for row in rows} == {"data", "results"}
    for kind, raw_path, trusted, owner_id in rows:
        root = Path(raw_path)
        parent = current_tasks if kind == "data" else current_results
        assert root.parent == parent.resolve()
        assert root.name.startswith("MediaCrawlerDesktop-")
        assert trusted == 1
        assert len(owner_id) == 32


def test_clear_data_rejects_result_symlink_escape(tmp_path):
    client, settings, _, _ = setup_settings(tmp_path)
    task_root = tmp_path / "task-data"
    results_root = tmp_path / "crawler-results"
    outside = tmp_path / "outside"
    for directory in (task_root, results_root, outside):
        directory.mkdir()
    sentinel = outside / "keep.txt"
    sentinel.write_text("keep", encoding="utf-8")
    with client:
        assert client.put(
            "/api/settings", headers=AUTH, json=update_payload(task_root, results_root)
        ).status_code == 200
        owned = settings.resolver.result_root
        try:
            (owned / "kuaishou").symlink_to(outside, target_is_directory=True)
        except OSError as exc:
            completed = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(owned / "kuaishou"), str(outside)],
                capture_output=True,
                text=True,
            )
            if completed.returncode:
                pytest.skip(f"directory links are unavailable: {exc}; {completed.stderr}")
        response = client.post("/api/data/clear", headers=AUTH)

    assert response.status_code == 500
    assert response.json()["error"]["code"] == "DATA_CLEAR_UNSAFE"
    assert sentinel.is_file()


def test_clear_data_rejects_owned_platform_junction_to_owned_root(tmp_path):
    client, settings, _, _ = setup_settings(tmp_path)
    parent = tmp_path / "owned-parent"
    parent.mkdir()

    with client:
        assert client.put(
            "/api/settings", headers=AUTH, json=update_payload(parent)
        ).status_code == 200
        root = settings.resolver.result_root
        sentinel = root / "keep-root.txt"
        sentinel.write_text("keep", encoding="utf-8")
        make_directory_link(root / "xhs", root)

        response = client.post("/api/data/clear", headers=AUTH)

    assert sentinel.is_file(), response.text
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "DATA_CLEAR_UNSAFE"


@pytest.mark.parametrize("change", ["remove", "replace"])
def test_clear_data_revalidates_owner_marker_before_delete(tmp_path, monkeypatch, change):
    client, settings, _, _ = setup_settings(tmp_path)
    parent = tmp_path / "owned-parent"
    parent.mkdir()

    with client:
        assert client.put(
            "/api/settings", headers=AUTH, json=update_payload(parent)
        ).status_code == 200
        root = settings.resolver.result_root
        sentinel = root / "xhs" / "owned.txt"
        sentinel.parent.mkdir()
        sentinel.write_text("keep", encoding="utf-8")
        marker = root / SettingsService.OWNER_MARKER
        original_plan = settings._clear_data_plan

        def change_marker_after_plan():
            plan = original_plan()
            if change == "remove":
                marker.unlink()
            else:
                marker.write_text(
                    json.dumps(
                        {
                            "productId": SettingsService.PRODUCT_ID,
                            "formatVersion": 1,
                            "rootId": "0" * 32,
                        }
                    ),
                    encoding="utf-8",
                )
            return plan

        monkeypatch.setattr(settings, "_clear_data_plan", change_marker_after_plan)
        response = client.post("/api/data/clear", headers=AUTH)

    assert sentinel.is_file(), response.text
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "DATA_CLEAR_UNSAFE"


def test_owned_root_creation_revalidates_parent_before_mutation(tmp_path, monkeypatch):
    _, settings, _, _ = setup_settings(tmp_path)
    parent = tmp_path / "selected-parent"
    outside = tmp_path / "outside"
    parent.mkdir()
    outside.mkdir()
    original_lookup = settings._registered_owned_root

    def replace_parent_after_lookup(current: Path, kind: str):
        registered = original_lookup(current, kind)
        parent.rmdir()
        make_directory_link(parent, outside)
        return registered

    monkeypatch.setattr(settings, "_registered_owned_root", replace_parent_after_lookup)
    with pytest.raises((SettingsError, PathSafetyError)):
        settings._ensure_owned_root(parent, "data")

    external_root = outside / SettingsService.OWNED_DIRECTORY
    assert not external_root.exists()
    assert not (external_root / SettingsService.OWNER_MARKER).exists()


def test_owned_root_cleanup_rejects_substituted_root(tmp_path):
    _, settings, _, _ = setup_settings(tmp_path)
    root = tmp_path / "new-owned-root"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    root_id = "a" * 32
    marker_payload = json.dumps(
        {
            "productId": SettingsService.PRODUCT_ID,
            "formatVersion": 1,
            "rootId": root_id,
        }
    )
    marker = root / SettingsService.OWNER_MARKER
    marker.write_text(marker_payload, encoding="utf-8")
    marker.unlink()
    root.rmdir()
    outside_marker = outside / SettingsService.OWNER_MARKER
    outside_marker.write_text(marker_payload, encoding="utf-8")
    sentinel = outside / "keep.txt"
    sentinel.write_text("keep", encoding="utf-8")
    make_directory_link(root, outside)

    settings._discard_new_owned_root(root, root_id)

    assert outside_marker.read_text(encoding="utf-8") == marker_payload
    assert sentinel.read_text(encoding="utf-8") == "keep"


def test_default_service_rejects_env_data_root_junction_before_database_write(
    tmp_path, monkeypatch
):
    outside = tmp_path / "outside"
    outside.mkdir()
    configured_root = tmp_path / "configured-data"
    make_directory_link(configured_root, outside)
    monkeypatch.setenv("MEDIACRAWLER_DATA_ROOT", str(configured_root))

    with pytest.raises(PathSafetyError):
        create_default_task_service()

    assert list(outside.iterdir()) == []


@pytest.mark.skipif(not Path("C:/").is_absolute(), reason="Windows drive-root migration")
def test_migrated_drive_root_is_untrusted_and_never_deleted(tmp_path):
    client, _, repository, _ = setup_settings(tmp_path)
    with client:
        task = client.post(
            "/api/tasks",
            headers=AUTH,
            json={"platform": "xhs", "crawlerType": "search", "input": "drive-root"},
        ).json()
    fake_result = r"C:\xhs\jsonl\search_contents.jsonl"
    with sqlite3.connect(repository.path) as connection:
        connection.execute(
            "INSERT INTO task_results VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            ("drive-result", task["id"], "xhs", "search", "pending", "available", task["createdAt"], None),
        )
        connection.execute(
            "INSERT INTO result_files VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "drive-file", "drive-result", task["id"], "contents", "jsonl",
                fake_result, 1, task["createdAt"], 0, 1, 0, "legacy",
            ),
        )
        connection.execute("DROP TABLE storage_roots")
        connection.execute("PRAGMA user_version = 5")

    restarted_repository = SQLiteTaskRepository(repository.path)
    with sqlite3.connect(repository.path) as connection:
        inferred = set(connection.execute(
            "SELECT kind, path, trusted FROM storage_roots WHERE trusted=0"
        ))
    assert ("results", str(Path("C:/").resolve()), 0) in inferred

    restarted_service = TaskService(restarted_repository, FakeEngine(), tmp_path / "data")
    restarted = TestClient(create_app(restarted_service, TOKEN))
    with restarted:
        response = restarted.post("/api/data/clear", headers=AUTH)
    assert response.status_code == 200
    assert response.json()["preserved"] >= 1


def test_malformed_historical_paths_do_not_break_schema_migration(tmp_path):
    repository = SQLiteTaskRepository(tmp_path / "app.db")
    now = "2026-09-03T00:00:00+00:00"
    with sqlite3.connect(repository.path) as connection:
        connection.execute(
            """INSERT INTO crawler_tasks VALUES (
            'malformed', 'xhs', 'search', 'x', '{}', 'pending', ?, NULL, NULL, ?,
            ?, NULL, NULL, NULL, NULL, NULL, NULL, NULL
            )""",
            (now, now, "bad\0task-path"),
        )
        connection.execute("DROP TABLE storage_roots")
        connection.execute("PRAGMA user_version = 5")

    SQLiteTaskRepository(repository.path)

    with sqlite3.connect(repository.path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == SQLiteTaskRepository.SCHEMA_VERSION
        assert connection.execute("SELECT COUNT(*) FROM storage_roots").fetchone()[0] == 0


def test_clear_data_rejects_busy_unsafe_and_failed_deletions(tmp_path, monkeypatch):
    client, _, repository, _ = setup_settings(tmp_path)
    task_root = tmp_path / "task-data"
    results_root = tmp_path / "crawler-results"
    task_root.mkdir()
    results_root.mkdir()
    with client:
        assert client.put(
            "/api/settings", headers=AUTH, json=update_payload(task_root, results_root)
        ).status_code == 200
        task = client.post(
            "/api/tasks",
            headers=AUTH,
            json={"platform": "ks", "crawlerType": "search", "input": "safety"},
        ).json()

        client.app.state.account_service._busy = True
        busy = client.post("/api/data/clear", headers=AUTH)
        client.app.state.account_service._busy = False
        assert busy.status_code == 409 and busy.json()["error"]["code"] == "DATA_BUSY"

        outside = tmp_path / "outside"
        outside.mkdir()
        sentinel = outside / "keep.txt"
        sentinel.write_text("keep", encoding="utf-8")
        with sqlite3.connect(repository.path) as connection:
            connection.execute(
                "UPDATE crawler_tasks SET output_directory=? WHERE id=?",
                (str(outside), task["id"]),
            )
        unsafe = client.post("/api/data/clear", headers=AUTH)
        assert unsafe.status_code == 500 and unsafe.json()["error"]["code"] == "DATA_CLEAR_UNSAFE"
        assert sentinel.is_file()

        with sqlite3.connect(repository.path) as connection:
            connection.execute(
                "UPDATE crawler_tasks SET output_directory=? WHERE id=?",
                (task["outputDirectory"], task["id"]),
            )
            connection.execute(
                "INSERT INTO task_results VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                ("unsafe-result", task["id"], "ks", "search", "pending", "available", task["createdAt"], None),
            )
            connection.execute(
                "INSERT INTO result_files VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    "unsafe-file", "unsafe-result", task["id"], "contents", "jsonl",
                    str(sentinel), sentinel.stat().st_size, task["createdAt"], 0, 1, 0, "legacy",
                ),
            )
        unsafe_result = client.post("/api/data/clear", headers=AUTH)
        assert unsafe_result.status_code == 500
        assert unsafe_result.json()["error"]["code"] == "DATA_CLEAR_UNSAFE"
        assert sentinel.is_file()

        with sqlite3.connect(repository.path) as connection:
            connection.execute("DELETE FROM result_files WHERE id='unsafe-file'")
            connection.execute("DELETE FROM task_results WHERE id='unsafe-result'")
        monkeypatch.setattr("backend.settings.shutil.rmtree", lambda _path: (_ for _ in ()).throw(PermissionError("locked")))
        failed = client.post("/api/data/clear", headers=AUTH)
        assert failed.status_code == 500 and failed.json()["error"]["code"] == "DATA_CLEAR_FAILED"
        assert repository.get(task["id"]).id == task["id"]


def test_release_versions_are_consistent(tmp_path):
    root = Path(__file__).resolve().parents[1]
    versions = {
        tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"],
        json.loads((root / "desktop" / "package.json").read_text(encoding="utf-8"))["version"],
        json.loads((root / "desktop" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))["version"],
        tomllib.loads((root / "desktop" / "src-tauri" / "Cargo.toml").read_text(encoding="utf-8"))["package"]["version"],
    }
    client, settings, _, _ = setup_settings(tmp_path)
    assert versions == {"1.0.0"}
    assert client.app.version == settings._version() == "1.0.0"
