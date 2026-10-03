import json
import socket
import threading
import time

import httpx
import uvicorn
from websockets.sync.client import connect

from backend.api import create_app
from backend.task import TaskStatus
from backend.task_repository import SQLiteTaskRepository
from backend.task_service import TaskService
from tests.test_tasks import FakeEngine


TOKEN = "integration-test-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


class RunningBackend:
    def __init__(self, root):
        self.root = root
        self.repository = SQLiteTaskRepository(root / "app.db")
        self.engine = FakeEngine()
        self.service = TaskService(self.repository, self.engine, root / "data")
        self.port = free_port()
        holder = {}
        app = create_app(self.service, TOKEN, lambda: setattr(holder["server"], "should_exit", True))
        self.server = uvicorn.Server(
            uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="error", access_log=False)
        )
        holder["server"] = self.server
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.client = httpx.Client(
            base_url=f"http://127.0.0.1:{self.port}", timeout=3, trust_env=False
        )

    def start(self):
        self.thread.start()
        for _ in range(100):
            try:
                if self.client.get("/api/health").status_code == 200:
                    return self
            except httpx.HTTPError:
                pass
            time.sleep(0.02)
        raise AssertionError("test backend did not become ready")

    def shutdown(self):
        response = self.client.post("/api/shutdown", headers=AUTH)
        assert response.status_code == 202
        self.thread.join(10)
        self.client.close()
        assert not self.thread.is_alive()

    def wait_status(self, task_id, status):
        for _ in range(200):
            task = self.client.get(f"/api/tasks/{task_id}", headers=AUTH).json()
            if task["status"] == status:
                return task
            time.sleep(0.01)
        raise AssertionError(f"task {task_id} did not reach {status}")


def free_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def payload(value):
    return {"platform": "xhs", "crawlerType": "search", "input": value}


def test_real_uvicorn_http_websocket_shutdown_and_persistence(tmp_path):
    first = RunningBackend(tmp_path).start()
    health = first.client.get("/api/health").json()
    assert health["service"] == "mediacrawler-desktop" and health["apiVersion"] == "1"
    assert first.client.get("/api/tasks", headers={"Authorization": "Bearer wrong"}).status_code == 401

    task = first.client.post("/api/tasks", headers=AUTH, json=payload("network-task")).json()
    assert task["status"] == "pending"
    assert first.client.get(f"/api/tasks/{task['id']}", headers=AUTH).json() == task
    assert first.client.get("/api/tasks", headers=AUTH).json()[0]["id"] == task["id"]

    events_url = f"ws://127.0.0.1:{first.port}/api/tasks/{task['id']}/events"
    with connect(events_url, subprotocols=["mediacrawler", TOKEN]) as websocket:
        assert json.loads(websocket.recv(timeout=3))["type"] == "TASK_SNAPSHOT"
        first.client.post(f"/api/tasks/{task['id']}/start", headers=AUTH)
        events = []
        while not any(event["type"] == "COMPLETED" for event in events):
            event = json.loads(websocket.recv(timeout=3))
            events.append(event)
            if event["type"] == "STATUS_CHANGED" and event["data"]["status"] == "running":
                first.engine.finish()
        assert any(event["type"] == "LOG" and event["data"]["source"] == "STDERR" for event in events)
        assert "super-secret" not in json.dumps(events)

    assert first.wait_status(task["id"], "completed")["exitCode"] == 0
    logs = first.client.get(f"/api/tasks/{task['id']}/logs", headers=AUTH).json()["lines"]
    assert any("STDOUT" in line for line in logs) and any("STDERR" in line for line in logs)
    assert "super-secret" not in json.dumps(logs)

    with connect(events_url, subprotocols=["mediacrawler", TOKEN]) as websocket:
        snapshot = json.loads(websocket.recv(timeout=3))
        assert snapshot["type"] == "TASK_SNAPSHOT" and snapshot["data"]["status"] == "completed"

    stopped = first.client.post("/api/tasks", headers=AUTH, json=payload("stop-task")).json()
    first.client.post(f"/api/tasks/{stopped['id']}/start", headers=AUTH)
    first.wait_status(stopped["id"], "running")
    assert first.client.post(f"/api/tasks/{stopped['id']}/stop", headers=AUTH).json()["status"] == "cancelled"

    persisted = first.client.post("/api/tasks", headers=AUTH, json=payload("persisted-task")).json()
    active = first.client.post("/api/tasks", headers=AUTH, json=payload("shutdown-task")).json()
    first.client.post(f"/api/tasks/{active['id']}/start", headers=AUTH)
    first.wait_status(active["id"], "running")
    first.shutdown()
    assert first.repository.get(active["id"]).status == TaskStatus.CANCELLED

    second = RunningBackend(tmp_path).start()
    tasks = second.client.get("/api/tasks", headers=AUTH).json()
    assert any(item["id"] == persisted["id"] for item in tasks)
    second.shutdown()

    with socket.socket() as probe:
        assert probe.connect_ex(("127.0.0.1", second.port)) != 0
