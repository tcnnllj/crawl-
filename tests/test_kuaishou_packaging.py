import importlib.util
import hashlib
import json
import os
import shutil
import socket
import subprocess
import time
from pathlib import Path

import httpx
import pytest


ENGINE_ROOT = Path(__file__).resolve().parents[1] / "vendor" / "mediacrawler"
GRAPHQL_FILES = {
    "search_query.graphql",
    "video_detail.graphql",
    "comment_list.graphql",
    "vision_profile.graphql",
    "vision_profile_photo_list.graphql",
    "vision_profile_user_list.graphql",
    "vision_sub_comment_list.graphql",
}


@pytest.mark.skipif(os.name != "nt", reason="packaging gate is a Windows PowerShell script")
def test_packaging_gate_verifies_the_audited_source_tree():
    script = Path(__file__).resolve().parents[1] / "scripts" / "build_backend_sidecar.ps1"
    powershell = shutil.which("pwsh") or shutil.which("powershell")
    assert powershell
    completed = subprocess.run(
        [powershell, "-NoProfile", "-File", str(script), "-VerifyOnly"],
        capture_output=True,
        text=True,
        timeout=30,
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "7df226ac3688e857e34f35d9986ef4c4797c9897cce352206205e0a4d9af2c3e"


def test_packaging_uses_a_clean_locked_environment_and_allowlisted_resets():
    root = Path(__file__).resolve().parents[1]
    backend_script = (root / "scripts" / "build_backend_sidecar.ps1").read_text(encoding="utf-8")
    portable_script = (root / "scripts" / "build_tauri_portable.ps1").read_text(encoding="utf-8")

    assert ".venv\\Lib\\site-packages" not in backend_script
    assert "uv sync --frozen --project $packagingProject --no-install-local" in backend_script
    assert "Reset-BuildDirectory" in backend_script
    assert "Reset-PortableDirectory" in portable_script


@pytest.mark.skipif(
    not os.environ.get("MEDIACRAWLER_SIDECAR_EXE"),
    reason="set MEDIACRAWLER_SIDECAR_EXE after building the sidecar",
)
def test_packaged_runtime_manifest_is_complete_and_verifiable():
    executable = Path(os.environ["MEDIACRAWLER_SIDECAR_EXE"]).resolve()
    manifest = json.loads(
        (executable.parent / "engine" / "runtime-manifest.json").read_text(encoding="utf-8-sig")
    )

    assert manifest["schemaVersion"] == 2
    assert manifest["pythonVersion"].startswith("3.12.")
    assert manifest["pyinstallerVersion"] == "6.22.2"
    assert len(manifest["sourceTreeSha256"]) == 64
    assert len(manifest["productSourceTreeSha256"]) == 64
    assert len(manifest["dependencyLockSha256"]) == 64
    assert {item["name"]: item["version"] for item in manifest["packages"]}["pyinstaller"] == "6.22.2"
    assert manifest["approvedFiles"]

    for resource in manifest["resources"]:
        path = executable.parent / Path(resource["path"])
        assert path.is_file(), resource["path"]
        assert hashlib.sha256(path.read_bytes()).hexdigest() == resource["sha256"]


def test_kuaishou_graphql_loads_outside_engine_working_directory(tmp_path, monkeypatch):
    module_path = ENGINE_ROOT / "media_platform" / "kuaishou" / "graphql.py"
    spec = importlib.util.spec_from_file_location("kuaishou_graphql", module_path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    monkeypatch.chdir(tmp_path)
    spec.loader.exec_module(module)

    graphql = module.KuaiShouGraphQL()
    assert set(graphql.graphql_files) == GRAPHQL_FILES
    assert set(graphql.graphql_queries) == {Path(name).stem for name in GRAPHQL_FILES}
    assert all(query.strip() for query in graphql.graphql_queries.values())


@pytest.mark.skipif(
    not os.environ.get("MEDIACRAWLER_SIDECAR_EXE"),
    reason="set MEDIACRAWLER_SIDECAR_EXE after building the sidecar",
)
def test_packaged_sidecar_contains_kuaishou_graphql_resources():
    executable = Path(os.environ["MEDIACRAWLER_SIDECAR_EXE"]).resolve()
    resource_dir = executable.parent / "_internal" / "media_platform" / "kuaishou" / "graphql"
    resources = list(resource_dir.glob("*.graphql"))
    assert {path.name for path in resources} == GRAPHQL_FILES
    assert all(path.stat().st_size for path in resources)


@pytest.mark.skipif(
    not os.environ.get("MEDIACRAWLER_LIVE_KS_SMOKE")
    or not os.environ.get("MEDIACRAWLER_SIDECAR_EXE"),
    reason="set MEDIACRAWLER_LIVE_KS_SMOKE=1 to start a packaged Kuaishou client",
)
def test_packaged_kuaishou_client_and_configurable_data_paths(tmp_path):
    executable = Path(os.environ["MEDIACRAWLER_SIDECAR_EXE"]).resolve()
    task_root = tmp_path / "task-data"
    result_root = tmp_path / "crawler-results"
    task_root.mkdir()
    result_root.mkdir()
    token = "packaged-kuaishou-smoke-token"
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env = os.environ.copy()
    env.update({
        "MEDIACRAWLER_API_HOST": "127.0.0.1",
        "MEDIACRAWLER_API_PORT": str(port),
        "MEDIACRAWLER_API_TOKEN": token,
        "MEDIACRAWLER_RUNTIME_MODE": "packaged",
        "MEDIACRAWLER_DATA_ROOT": str(tmp_path / "app-data"),
        "MEDIACRAWLER_RESULTS_ROOT": str(result_root),
        "MEDIACRAWLER_CRAWLER_WORK_ROOT": str(tmp_path / "browser"),
        "MEDIACRAWLER_ENGINE_ROOT": str(executable.parent / "engine"),
        "MEDIACRAWLER_CRAWLER_EXECUTABLE": str(executable),
    })
    process = subprocess.Popen(
        [str(executable)], cwd=executable.parent, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    headers = {"Authorization": f"Bearer {token}"}
    client = httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=3)
    task_id = None
    try:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if process.poll() is not None:
                pytest.fail(f"packaged backend exited with code {process.returncode}")
            try:
                if client.get("/api/health").status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(0.2)
        else:
            pytest.fail("packaged backend did not become ready")

        settings = {
            "general": {"language": "zh-CN", "theme": "light", "startBehavior": "dashboard"},
            "browser": {"mode": "managed"},
            "data": {"dataDirectory": str(task_root), "resultsDirectory": str(result_root)},
            "proxy": {"mode": "none", "url": ""},
            "advanced": {"defaultMaxItems": 20, "commentsDefault": False, "debugLogLevel": "info"},
        }
        assert client.put("/api/settings", headers=headers, json=settings).status_code == 200
        task = client.post(
            "/api/tasks", headers=headers,
            json={
                "platform": "ks", "crawlerType": "search", "input": "packaged-kuaishou-smoke",
                "maxItems": 20, "comments": False, "headless": True,
            },
        ).json()
        task_id = task["id"]
        assert Path(task["outputDirectory"]).is_relative_to(task_root)
        assert client.post(f"/api/tasks/{task_id}/start", headers=headers).status_code == 200

        deadline = time.monotonic() + 60
        initialized = False
        while time.monotonic() < deadline:
            task = client.get(f"/api/tasks/{task_id}", headers=headers).json()
            log = "\n".join(client.get(f"/api/tasks/{task_id}/logs", headers=headers).json()["lines"])
            assert "FileNotFoundError" not in log and "search_query.graphql" not in log
            initialized = any(marker in log for marker in (
                "Pong kuaishou failed", "waiting for scan code login", "Login state result", "Login successful",
            ))
            if initialized or task["status"] == "failed":
                break
            time.sleep(0.3)
        assert initialized, f"Kuaishou client did not initialize: {task['status']} {log}"

        if task["status"] not in {"completed", "failed", "cancelled"}:
            assert client.post(f"/api/tasks/{task_id}/stop", headers=headers).status_code == 200
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            health = client.get("/api/health").json()
            if health["activeTaskId"] is None:
                break
            time.sleep(0.2)
        cleared = client.post("/api/data/clear", headers=headers)
        assert cleared.status_code == 200 and cleared.json()["tasks"] == 1
        assert client.get("/api/tasks", headers=headers).json() == []
    finally:
        if task_id:
            try:
                client.post(f"/api/tasks/{task_id}/stop", headers=headers)
            except httpx.HTTPError:
                pass
        try:
            client.post("/api/shutdown", headers=headers)
        except httpx.HTTPError:
            pass
        client.close()
        try:
            process.wait(10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(5)
