"""Failure-first Research Kernel OS process/HTTP acceptance.

Contract: docs/RESEARCH_MVP_ACCEPTANCE_MATRIX.md. This initial baseline must
fail explicit creation before product implementation. Unexecuted cases never
count as passed. Controlled model/engine fixtures are added for full execution.
"""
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

ROOT = Path(__file__).resolve().parents[1]
CASES = [*(f"CF-{i:02}" for i in range(1, 7)), "A-01", "B-01", "C-01", "D-01", "D-02", "E-01", "F-01", "G-01", "G-02", "G-03"]


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--baseline", action="store_true")
    parser.add_argument("--ui", action="store_true")
    parser.add_argument("--phase2", action="store_true")
    parser.add_argument("--startup-recovery", action="store_true")
    args = parser.parse_args()
    if args.phase2:
        from kernel_phase2_acceptance import run
        return run()
    if not args.baseline:
        from kernel_acceptance import run
        return run(ui=args.ui, startup_recovery=args.startup_recovery)
    artifact = ROOT / "data" / "research-mvp-e2e" / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid4().hex[:8])
    artifact.mkdir(parents=True)
    cases = {case: {"status": "NOT_RUN"} for case in CASES}
    trace, processes = [], []
    token = secrets.token_urlsafe(32)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    with tempfile.TemporaryDirectory(prefix="kernel-e2e-") as temporary:
        data = Path(temporary)
        env = {**os.environ, "MEDIACRAWLER_DATA_ROOT": str(data), "MEDIACRAWLER_ENGINE_ROOT": str(ROOT / "vendor" / "mediacrawler"), "MEDIACRAWLER_API_TOKEN": token, "PYTHONUTF8": "1"}
        for key in ("MEDIACRAWLER_CRAWLER_WORK_ROOT", "MEDIACRAWLER_BROWSER_DATA_ROOT", "MEDIACRAWLER_RESULTS_ROOT", "MEDIACRAWLER_RUNTIME_MODE"):
            env.pop(key, None)
        with (artifact / "backend.log").open("w", encoding="utf-8") as log, httpx.Client(base_url=f"http://127.0.0.1:{port}", headers={"Authorization": "Bearer " + token}, trust_env=False, timeout=20) as client:
            process = subprocess.Popen([sys.executable, str(ROOT / "scripts" / "kernel_e2e_fixture.py"), "--port", str(port)], cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
            processes.append({"pid": process.pid, "database": "isolated/app.db"})
            try:
                for _ in range(200):
                    if process.poll() is not None:
                        raise RuntimeError("backend exited before readiness")
                    try:
                        if client.get("/api/health").status_code == 200:
                            break
                    except httpx.HTTPError:
                        pass
                    time.sleep(0.1)
                else:
                    raise RuntimeError("backend readiness timeout")
                payload = {"mode": "explicit", "question": "Compare competing seasonal water evidence without conflating sources.", "depth": "standard", "connectionId": "0" * 32, "idempotencyKey": "kernel-baseline-explicit", "allowedEngineIds": ["mediacrawler"]}
                response = client.post("/api/research", json=payload)
                body = response.json()
                trace.append({"method": "POST", "path": "/api/research", "payload": payload, "status": response.status_code, "body": body})
                cases["CF-01"] = {"status": "PASS" if response.status_code == 202 and body.get("researchId") else "FAIL", "observed": {"httpStatus": response.status_code, "body": body}}
            except Exception as exc:
                cases["HARNESS"] = {"status": "FAIL", "error": type(exc).__name__, "message": str(exc)[:500]}
            finally:
                try:
                    client.post("/_fixture_shutdown")
                    process.wait(timeout=15)
                except (httpx.HTTPError, subprocess.TimeoutExpired):
                    process.terminate()
                    process.wait(timeout=5)
        database_hash = sha(data / "app.db") if (data / "app.db").exists() else None
    (artifact / "http-trace.json").write_text(json.dumps(trace, indent=2), encoding="utf-8")
    verdict = {"mode": "baseline", "command": [".venv/Scripts/python.exe", "scripts/kernel_e2e.py", "--baseline"], "sourceSha256": {str(p.relative_to(ROOT)).replace("\\", "/"): sha(p) for folder in ("backend", "scripts") for p in (ROOT / folder).glob("*.py")}, "matrixSha256": sha(ROOT / "docs" / "RESEARCH_MVP_ACCEPTANCE_MATRIX.md"), "processes": processes, "databaseSha256": database_hash, "cases": cases, "scope": "Red baseline only: real HTTP and separate backend process with isolated SQLite. Remaining full matrix NOT_RUN."}
    (artifact / "verdict.json").write_text(json.dumps(verdict, indent=2), encoding="utf-8")
    (artifact / "sha256.json").write_text(json.dumps({p.name: sha(p) for p in artifact.iterdir() if p.is_file()}, indent=2), encoding="utf-8")
    print(json.dumps({"artifact": str(artifact), "cases": cases}))
    return int(any(case["status"] == "FAIL" for case in cases.values()))


if __name__ == "__main__":
    raise SystemExit(main())
