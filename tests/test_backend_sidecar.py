import json
import os
import socket
import sqlite3
import subprocess
import time
from contextlib import suppress
from pathlib import Path

import httpx
import psutil
import pytest
from websockets.sync.client import connect

from backend.credential_store import CredentialStoreError, WindowsCredentialStore
from backend.model_settings import credential_target


SIDECAR = os.environ.get("MEDIACRAWLER_SIDECAR_EXE")
TOKEN = "sidecar-smoke-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.mark.skipif(not SIDECAR, reason="set MEDIACRAWLER_SIDECAR_EXE after building the sidecar")
def test_backend_sidecar_health_auth_websocket_and_shutdown(tmp_path):
    executable = Path(SIDECAR).resolve()
    credential_secret = "sidecar-ai5-secret-value"
    profile_id = None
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
    client = httpx.Client(base_url="http://127.0.0.1:8765", timeout=2, trust_env=False)
    try:
        # PyInstaller cold start can exceed the development-sidecar budget on slower disks.
        deadline = time.monotonic() + 45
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
        assert (tmp_path / "app.db").is_file()
        assert client.get("/api/tasks").status_code == 401
        checks = {
            check["id"]: check
            for check in client.get("/api/diagnostics", headers=AUTH).json()["checks"]
        }
        assert checks["desktop"]["message"] == "1.0.0"
        assert checks["development"]["code"] == "PACKAGED"
        assert checks["sidecar"]["code"] == "SIDECAR_READY"
        assert checks["engine"]["code"] == "ENGINE_OK"
        assert checks["runtime"]["message"] == "Bundled crawler runtime available."
        assert checks["credential-store"]["code"] == "CREDENTIAL_AVAILABLE"
        profile = client.post(
            "/api/ai/models",
            headers=AUTH,
            json={"name": "sidecar test", "provider": "openai", "model": "test-model"},
        )
        assert profile.status_code == 200
        profile_id = profile.json()["id"]
        credential = client.put(
            f"/api/ai/models/{profile_id}/credential",
            headers=AUTH,
            json={"credential": credential_secret},
        )
        assert credential.json() == {"credentialPresent": True}
        assert credential_secret not in json.dumps(
            client.get(f"/api/ai/models/{profile_id}", headers=AUTH).json()
        )
        assert credential_secret.encode() not in (tmp_path / "app.db").read_bytes()
        assert client.delete(f"/api/ai/models/{profile_id}", headers=AUTH).status_code == 204
        profile_id = None
        task = client.post(
            "/api/tasks",
            headers=AUTH,
            json={"platform": "xhs", "crawlerType": "search", "input": "sidecar-smoke"},
        ).json()
        assert task["id"]
        with sqlite3.connect(tmp_path / "app.db") as connection:
            count = connection.execute(
                "SELECT COUNT(*) FROM crawler_tasks WHERE id=?", (task["id"],)
            ).fetchone()[0]
            assert count == 1
        events_url = f"ws://127.0.0.1:8765/api/tasks/{task['id']}/events"
        with connect(events_url, subprotocols=["mediacrawler", TOKEN]) as websocket:
            snapshot = json.loads(websocket.recv(timeout=3))
            assert snapshot["type"] == "TASK_SNAPSHOT"
            assert snapshot["data"]["status"] == "pending"

        owned_children = {
            child.pid for child in psutil.Process(process.pid).children(recursive=True)
        }
        assert client.post("/api/shutdown", headers=AUTH).status_code == 202
        assert process.wait(10) == 0
        stdout, stderr = process.communicate()
        assert credential_secret not in stdout + stderr
        assert not any(psutil.pid_exists(pid) for pid in owned_children)
        with socket.socket() as probe:
            assert probe.connect_ex(("127.0.0.1", 8765)) != 0
    finally:
        if profile_id and process.poll() is None:
            try:
                client.delete(f"/api/ai/models/{profile_id}", headers=AUTH)
            except httpx.HTTPError:
                pass
        if profile_id:
            with suppress(CredentialStoreError):
                WindowsCredentialStore().delete_secret(credential_target(profile_id))
        client.close()
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(3)
