import json
import os
import socket
import subprocess
import time
from pathlib import Path

import httpx
import pytest
from websockets.sync.client import connect


SIDECAR = os.environ.get("MEDIACRAWLER_SIDECAR_EXE")
TOKEN = "sidecar-smoke-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.mark.skipif(not SIDECAR, reason="set MEDIACRAWLER_SIDECAR_EXE after building the sidecar")
def test_backend_sidecar_health_auth_websocket_and_shutdown(tmp_path):
    executable = Path(SIDECAR).resolve()
    assert executable.is_file()
    with socket.socket() as probe:
        assert probe.connect_ex(("127.0.0.1", 8765)) != 0

    env = os.environ.copy()
    env.update({
        "MEDIACRAWLER_API_HOST": "127.0.0.1",
        "MEDIACRAWLER_API_PORT": "8765",
        "MEDIACRAWLER_API_TOKEN": TOKEN,
        "MEDIACRAWLER_DATA_ROOT": str(tmp_path),
    })
    process = subprocess.Popen(
        [str(executable)],
        cwd=executable.parent,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    client = httpx.Client(base_url="http://127.0.0.1:8765", timeout=2)
    try:
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if process.poll() is not None:
                stdout, stderr = process.communicate()
                raise AssertionError(f"sidecar exited early ({process.returncode})\n{stdout}\n{stderr}")
            try:
                health = client.get("/api/health")
                if health.status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(0.05)
        else:
            raise AssertionError("sidecar did not become ready")

        assert health.json()["service"] == "mediacrawler-desktop"
        assert client.get("/api/tasks").status_code == 401
        task = client.post(
            "/api/tasks",
            headers=AUTH,
            json={"platform": "xhs", "crawlerType": "search", "input": "sidecar-smoke"},
        ).json()
        events_url = f"ws://127.0.0.1:8765/api/tasks/{task['id']}/events"
        with connect(events_url, subprotocols=["mediacrawler", TOKEN]) as websocket:
            snapshot = json.loads(websocket.recv(timeout=3))
            assert snapshot["type"] == "TASK_SNAPSHOT"
            assert snapshot["data"]["status"] == "pending"

        assert client.post("/api/shutdown", headers=AUTH).status_code == 202
        assert process.wait(10) == 0
        with socket.socket() as probe:
            assert probe.connect_ex(("127.0.0.1", 8765)) != 0
    finally:
        client.close()
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(3)
