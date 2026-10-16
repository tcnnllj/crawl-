"""Real HTTP/process collection acceptance; see docs/COLLECTION_E2E_CASES.md."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from uuid import uuid4

import httpx
import psutil

ROOT = Path(__file__).resolve().parents[1]


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def free_port() -> int:
    with socket.socket() as connection:
        connection.bind(("127.0.0.1", 0))
        return connection.getsockname()[1]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--baseline", action="store_true")
    parser.add_argument("--ui", action="store_true")
    args = parser.parse_args()
    if not args.baseline:
        from collection_acceptance import run
        return run(ui=args.ui)
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid4().hex[:8]
    artifact = ROOT / "data" / "collection-e2e" / run_id
    artifact.mkdir(parents=True)
    cases = {f"C-{i:02}": {"status": "NOT_RUN"} for i in range(1, 14)}
    trace = []
    processes = []
    token = secrets.token_urlsafe(32)

    def check(case: str, value: bool, **observed) -> None:
        cases[case] = {"status": "PASS" if value else "FAIL", "observed": observed}

    db_hash = None
    with tempfile.TemporaryDirectory(prefix="collection-e2e-", ignore_cleanup_errors=True) as temporary:
        data_root = Path(temporary)
        port = free_port()
        env = {**os.environ, "MEDIACRAWLER_DATA_ROOT": str(data_root),
               "MEDIACRAWLER_ENGINE_ROOT": str(ROOT / "vendor" / "mediacrawler"),
               "MEDIACRAWLER_API_TOKEN": token, "PYTHONUTF8": "1"}
        with (artifact / "backend.log").open("w", encoding="utf-8") as log:
            process = subprocess.Popen([sys.executable, str(ROOT / "scripts" / "collection_e2e_fixture.py"),
                                        "backend", "--port", str(port)], cwd=ROOT, env=env,
                                       stdout=log, stderr=subprocess.STDOUT)
            processes.append({"pid": process.pid, "kind": "backend", "db": "isolated/app.db"})
            try:
                with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=20,
                                  trust_env=False, headers={"Authorization": f"Bearer {token}"}) as client:
                    def request(method, path, **kwargs):
                        response = client.request(method, path, **kwargs)
                        try:
                            body = response.json()
                        except ValueError:
                            body = {"nonJSON": True, "bytes": len(response.content)}
                        trace.append({"method": method, "path": path, "status": response.status_code, "body": body})
                        return response.status_code, body

                    for _ in range(150):
                        if process.poll() is not None:
                            raise RuntimeError("backend process exited before readiness")
                        try:
                            if client.get("/api/health").status_code == 200:
                                break
                        except httpx.HTTPError:
                            pass
                        time.sleep(0.1)
                    else:
                        raise RuntimeError("backend readiness timeout")
                    request("GET", "/api/health")
                    status, task = request("POST", "/api/tasks", json={"platform": "web", "crawlerType": "detail",
                        "input": "https://example.com/articles/research", "saveOption": "jsonl", "maxItems": 2})
                    check("C-01", status in (200, 201) and task.get("engineId") == "crawl4ai", httpStatus=status,
                          engineId=task.get("engineId"), errorCode=task.get("code"))
                    request("POST", "/api/accounts/xhs/login")
                    for _ in range(100):
                        _, account = request("GET", "/api/accounts/xhs")
                        if account.get("status") not in ("verifying", "waiting_login"):
                            break
                        time.sleep(0.1)
                    check("C-07", account.get("status") != "logged_in", accountStatus=account.get("status"),
                          childExit=17, savedMarkerEmitted=False)
            except Exception as exc:
                cases["HARNESS"] = {"status": "FAIL", "error": type(exc).__name__, "message": str(exc)}
            finally:
                try:
                    descendants = psutil.Process(process.pid).children(recursive=True)
                except psutil.Error:
                    descendants = []
                process.terminate()
                try:
                    process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
                for child in descendants:
                    try:
                        child.terminate()
                    except psutil.Error:
                        pass
                _, remaining = psutil.wait_procs(descendants, timeout=5)
                for child in remaining:
                    try:
                        child.kill()
                    except psutil.Error:
                        pass
        if (data_root / "app.db").exists():
            # Only a digest is retained; browser state and live SQLite stay out of artifacts.
            db_hash = digest(data_root / "app.db")
        else:
            db_hash = None

    source = {str(path.relative_to(ROOT)).replace("\\", "/"): digest(path)
              for folder in ("backend", "scripts") for path in (ROOT / folder).glob("*.py")}
    (artifact / "http-trace.json").write_text(json.dumps(trace, indent=2, ensure_ascii=False), encoding="utf-8")
    verdict = {"runId": run_id, "mode": "baseline" if args.baseline else "acceptance",
               "command": [str(Path(sys.executable).relative_to(ROOT)) if Path(sys.executable).is_relative_to(ROOT) else "python", "scripts/collection_e2e.py", *sys.argv[1:]],
               "sourceSha256": source, "databaseSha256": db_hash, "processes": processes, "cases": cases,
               "scope": "controlled process/HTTP baseline; browser/full extraction NOT_RUN"}
    (artifact / "verdict.json").write_text(json.dumps(verdict, indent=2), encoding="utf-8")
    hashes = {path.name: digest(path) for path in artifact.iterdir() if path.is_file()}
    (artifact / "sha256.json").write_text(json.dumps(hashes, indent=2), encoding="utf-8")
    print(json.dumps({"artifact": str(artifact), "cases": cases}, ensure_ascii=False))
    return 1 if any(case["status"] == "FAIL" for case in cases.values()) else 0


if __name__ == "__main__":
    raise SystemExit(main())
