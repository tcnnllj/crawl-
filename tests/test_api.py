import asyncio
import json
import time

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from backend.api import _serve_with_readiness, create_app, main
from backend.events import TaskEvent, TaskEventBroker, TaskEventType
from backend.task import CrawlerTask, TaskStatus, utc_now
from backend.task_repository import SQLiteTaskRepository
from backend.task_service import TaskService
from tests.test_tasks import FakeEngine


TOKEN = "test-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def payload(value="query"):
    return {"platform": "xhs", "crawlerType": "search", "input": value}


def setup_api(tmp_path, repository=None, engine=None):
    repository = repository or SQLiteTaskRepository(tmp_path / "app.db")
    engine = engine or FakeEngine()
    service = TaskService(repository, engine, tmp_path / "data")
    return TestClient(create_app(service, TOKEN)), engine, service


def wait_for_status(client, task_id, status):
    for _ in range(200):
        response = client.get(f"/api/tasks/{task_id}", headers=AUTH)
        if response.json()["status"] == status:
            return response.json()
        time.sleep(0.01)
    raise AssertionError(f"task {task_id} did not reach {status}")


def test_health_auth_validation_and_not_found(tmp_path):
    client, _, _ = setup_api(tmp_path)
    with client:
        health = client.get("/api/health").json()
        assert health["scheduler"] == "running"
        assert health["service"] == "mediacrawler-desktop" and health["apiVersion"] == "1"

        unauthorized = client.get("/api/tasks")
        assert unauthorized.status_code == 401
        assert unauthorized.json()["error"]["code"] == "UNAUTHORIZED"
        assert client.post("/api/shutdown").status_code == 401

        preflight = client.options(
            "/api/tasks",
            headers={
                "Origin": "http://tauri.localhost",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "authorization",
            },
        )
        assert preflight.status_code == 200
        assert preflight.headers["access-control-allow-origin"] == "http://tauri.localhost"

        invalid = client.post("/api/tasks", headers=AUTH, json={})
        assert invalid.status_code == 400
        assert invalid.json()["error"]["code"] == "INVALID_INPUT"

        missing = client.get("/api/tasks/not-a-task", headers=AUTH)
        assert missing.status_code == 404
        assert missing.json()["error"]["code"] == "TASK_NOT_FOUND"


@pytest.mark.parametrize(
    "invalid_payload",
    [
        payload("x" * 8193),
        payload("bad\0input"),
        payload() | {"command": "calc.exe"},
    ],
)
def test_api_rejects_oversized_malformed_and_unknown_task_fields(tmp_path, invalid_payload):
    client, _, _ = setup_api(tmp_path)
    with client:
        response = client.post("/api/tasks", headers=AUTH, json=invalid_payload)

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "INVALID_INPUT"


def test_platform_registry_is_authenticated_and_explicit(tmp_path):
    client, _, _ = setup_api(tmp_path)
    with client:
        assert client.get("/api/platforms").status_code == 401
        platforms = client.get("/api/platforms", headers=AUTH).json()

    assert [platform["id"] for platform in platforms] == [
        "web", "xhs", "bili", "dy", "ks", "wb", "tieba", "zhihu"
    ]
    bili = next(platform for platform in platforms if platform["id"] == "bili")
    assert bili["crawlerTypes"] == ["search", "detail"]
    assert bili["loginMethods"] == ["qrcode"]
    assert bili["browserModes"] == ["managed", "existing"]
    assert bili["defaults"]["maxItems"] == bili["limits"]["minItems"] == 20
    by_id = {platform["id"]: platform for platform in platforms}
    assert "creators" in by_id["xhs"]["result"]["datasets"]
    assert "creators" in by_id["tieba"]["result"]["datasets"]
    assert "creators" not in by_id["dy"]["result"]["datasets"]


def test_engine_registry_api_is_authenticated_and_projects_the_catalog(tmp_path):
    client, _, _ = setup_api(tmp_path)
    with client:
        assert client.get("/api/engines").status_code == 401
        engines = client.get("/api/engines", headers=AUTH).json()

    assert [engine["engineId"] for engine in engines] == ["mediacrawler"]
    engine = engines[0]
    assert engine["installationStatus"] == "installed"
    assert engine["enabled"] is True
    assert engine["health"] == "healthy"
    assert {"platform", "operation"} <= engine["capabilities"][0].keys()

    unsupported = client.post(
        "/api/tasks",
        headers=AUTH,
        json={"platform": "dy", "crawlerType": "creator", "input": "creator"},
    )
    assert unsupported.status_code == 400
    assert unsupported.json()["error"]["code"] == "UNSUPPORTED_CAPABILITY"

    unsupported_output = client.post(
        "/api/tasks",
        headers=AUTH,
        json=payload() | {"saveOption": "mongodb"},
    )
    assert unsupported_output.status_code == 400
    assert unsupported_output.json()["error"]["code"] == "UNSUPPORTED_CAPABILITY"


def test_runner_rejects_non_loopback(monkeypatch):
    monkeypatch.setenv("MEDIACRAWLER_API_HOST", "0.0.0.0")
    with pytest.raises(RuntimeError, match="loopback"):
        main()


def test_runner_emits_readiness_only_after_the_server_starts(capsys):
    async def run():
        entered = asyncio.Event()
        allow_start = asyncio.Event()
        started = asyncio.Event()
        release = asyncio.Event()

        class Server:
            started = False

            async def serve(self):
                entered.set()
                await allow_start.wait()
                self.started = True
                started.set()
                await release.wait()

        server = Server()
        task = asyncio.create_task(_serve_with_readiness(server, "ready-secret"))
        await entered.wait()
        await asyncio.sleep(0.02)
        assert capsys.readouterr().out == ""
        allow_start.set()
        await started.wait()
        await asyncio.sleep(0.02)
        assert capsys.readouterr().out == "MEDIACRAWLER_READY:ready-secret\n"
        release.set()
        await task

    asyncio.run(run())


def test_task_crud_order_and_secret_omission(tmp_path):
    client, _, _ = setup_api(tmp_path)
    with client:
        request = payload("first") | {
            "loginType": "cookie",
            "cookies": "session=never-return-this",
        }
        first = client.post("/api/tasks", headers=AUTH, json=request).json()
        second = client.post("/api/tasks", headers=AUTH, json=payload("second")).json()
        detail = client.get(f"/api/tasks/{first['id']}", headers=AUTH).json()
        tasks = client.get("/api/tasks", headers=AUTH).json()

        assert first["status"] == "pending"
        assert [task["id"] for task in tasks[:2]] == [second["id"], first["id"]]
        assert "cookies" not in detail and "configuration" not in detail
        assert "never-return-this" not in json.dumps(detail)


def test_websocket_lifecycle_logs_and_completion(tmp_path):
    client, engine, service = setup_api(tmp_path)
    with client:
        task = client.post("/api/tasks", headers=AUTH, json=payload()).json()
        with client.websocket_connect(
            f"/api/tasks/{task['id']}/events",
            subprotocols=["mediacrawler", TOKEN],
        ) as websocket:
            assert websocket.receive_json()["type"] == "TASK_SNAPSHOT"
            assert client.post(f"/api/tasks/{task['id']}/start", headers=AUTH).status_code == 200

            events = []
            while not any(event["type"] == "COMPLETED" for event in events):
                event = websocket.receive_json()
                events.append(event)
                if event["type"] == "STATUS_CHANGED" and event["data"]["status"] == "running":
                    engine.finish()

            assert any(event["type"] == "LOG" for event in events)
            assert any(event["data"].get("source") == "STDERR" for event in events)
            assert "super-secret" not in json.dumps(events)
            assert wait_for_status(client, task["id"], "completed")["exitCode"] == 0

            logs = client.get(f"/api/tasks/{task['id']}/logs?limit=1", headers=AUTH).json()
            assert len(logs["lines"]) == 1
            assert "STDERR" in logs["lines"][0] and "super-secret" not in logs["lines"][0]
            assert client.get(f"/api/tasks/{task['id']}/logs?limit=0", headers=AUTH).status_code == 400

        assert service.scheduler.active_task_id is None
        assert client.app.state.event_broker.subscriber_count(task["id"]) == 0


def test_stop_failure_and_invalid_state(tmp_path):
    client, engine, _ = setup_api(tmp_path)
    with client:
        stopped = client.post("/api/tasks", headers=AUTH, json=payload("stop")).json()
        client.post(f"/api/tasks/{stopped['id']}/start", headers=AUTH)
        wait_for_status(client, stopped["id"], "running")
        response = client.post(f"/api/tasks/{stopped['id']}/stop", headers=AUTH)
        assert response.status_code == 200 and response.json()["status"] == "cancelled"

        failed = client.post("/api/tasks", headers=AUTH, json=payload("fail")).json()
        client.post(f"/api/tasks/{failed['id']}/start", headers=AUTH)
        wait_for_status(client, failed["id"], "running")
        engine.finish(1, 2)
        assert wait_for_status(client, failed["id"], "failed")["errorCode"] == "PROCESS_CRASH"

        conflict = client.post(f"/api/tasks/{failed['id']}/start", headers=AUTH)
        assert conflict.status_code == 409
        assert conflict.json()["error"]["code"] == "INVALID_TASK_STATE"


def test_websocket_auth_not_found_and_bounded_queue(tmp_path):
    client, _, _ = setup_api(tmp_path)
    with client:
        task = client.post("/api/tasks", headers=AUTH, json=payload()).json()
        for protocols, code in ((["mediacrawler", "wrong"], 4401), (["mediacrawler", TOKEN], 4404)):
            path = task["id"] if code == 4401 else "missing"
            try:
                with client.websocket_connect(f"/api/tasks/{path}/events", subprotocols=protocols):
                    raise AssertionError("WebSocket should have been rejected")
            except WebSocketDisconnect as exc:
                assert exc.code == code

    async def overflow():
        broker = TaskEventBroker(queue_size=1)
        queue = broker.subscribe("task")
        now = utc_now()
        broker.publish(TaskEvent(TaskEventType.LOG, "task", now, {"message": "one"}))
        broker.publish(TaskEvent(TaskEventType.LOG, "task", now, {"message": "two"}))
        assert await queue.get() is None
        assert broker.subscriber_count("task") == 0

    asyncio.run(overflow())


def test_lifespan_recovers_interrupted_task_and_stops_active_task(tmp_path):
    repository = SQLiteTaskRepository(tmp_path / "app.db")
    now = utc_now()
    output = tmp_path / "interrupted"
    (output / "logs").mkdir(parents=True)
    repository.create(
        CrawlerTask(
            "interrupted",
            "xhs",
            "search",
            "x",
            payload("x"),
            TaskStatus.RUNNING,
            now,
            now,
            output,
        )
    )
    client, _, _ = setup_api(tmp_path, repository)
    active_id = None
    with client:
        recovered = client.get("/api/tasks/interrupted", headers=AUTH).json()
        assert recovered["status"] == "failed" and recovered["errorCode"] == "APP_INTERRUPTED"

        active = client.post("/api/tasks", headers=AUTH, json=payload("active")).json()
        active_id = active["id"]
        client.post(f"/api/tasks/{active_id}/start", headers=AUTH)
        wait_for_status(client, active_id, "running")

    assert repository.get(active_id).status == TaskStatus.CANCELLED
