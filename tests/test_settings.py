import json
import sqlite3

from fastapi.testclient import TestClient

from backend.api import create_app
from backend.settings import SettingsService
from backend.task_repository import SQLiteTaskRepository
from backend.task_service import TaskService
from tests.test_tasks import FakeEngine


TOKEN = "settings-test-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def setup_settings(tmp_path):
    repository = SQLiteTaskRepository(tmp_path / "app.db")
    service = TaskService(repository, FakeEngine(), tmp_path / "data")
    service.data_root.mkdir()
    app = create_app(service, TOKEN)
    return TestClient(app), app.state.settings_service, repository, service


def update_payload(directory, **overrides):
    payload = {
        "general": {"language": "zh-CN", "theme": "dark", "startBehavior": "tasks"},
        "browser": {"mode": "existing"},
        "data": {"dataDirectory": str(directory)},
        "proxy": {"mode": "manual", "url": "http://proxy.example:8080"},
        "advanced": {"defaultMaxItems": 42, "commentsDefault": True, "debugLogLevel": "debug"},
    }
    payload.update(overrides)
    return payload


def test_settings_migrate_persist_and_apply_without_moving_history(tmp_path):
    client, _, repository, service = setup_settings(tmp_path)
    next_root = tmp_path / "next-data"
    next_root.mkdir()
    with client:
        assert client.get("/api/settings").status_code == 401
        saved = client.put("/api/settings", headers=AUTH, json=update_payload(next_root))
        assert saved.status_code == 200
        assert saved.json()["data"]["dataDirectory"] == str(next_root.resolve())
        assert saved.json()["advanced"]["backendPort"] == 8765
        assert service.data_root == next_root.resolve()
        task = client.post("/api/tasks", headers=AUTH, json={"platform": "xhs", "crawlerType": "search", "input": "defaults"}).json()
        persisted = repository.get(task["id"])
        assert persisted.output_directory.is_relative_to(next_root / "tasks")
        expected = {
            "maxItems": 42,
            "comments": True,
            "browserMode": "existing",
            "proxyMode": "manual",
            "proxyUrl": "http://proxy.example:8080",
        }
        assert {key: persisted.configuration[key] for key in expected} == expected
    with sqlite3.connect(repository.path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 4
        assert connection.execute("SELECT theme FROM application_settings WHERE id=1").fetchone()[0] == "dark"

    restarted = SettingsService(repository.path, service, client.app.state.account_service)
    assert restarted.get().advanced.default_max_items == 42
    assert restarted.get().proxy.url == "http://proxy.example:8080"


def test_settings_reject_invalid_directory_proxy_credentials_and_port(tmp_path):
    client, _, _, _ = setup_settings(tmp_path)
    with client:
        relative = client.put("/api/settings", headers=AUTH, json=update_payload("relative"))
        assert relative.status_code == 400
        assert relative.json()["error"]["code"] == "DIRECTORY_INVALID"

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
        assert not any(word in report.lower() for word in ("cookie", "password", "credential", "browser storage"))

        def denied(*_args, **_kwargs):
            raise PermissionError("denied")

        monkeypatch.setattr("backend.settings.tempfile.NamedTemporaryFile", denied)
        response = client.put("/api/settings", headers=AUTH, json=update_payload(tmp_path / "data"))
        assert response.status_code == 400
        assert response.json()["error"]["code"] == "DIRECTORY_NOT_WRITABLE"
