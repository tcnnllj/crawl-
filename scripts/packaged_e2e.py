"""Exercise the actual packaged exe; failure cases: docs/PACKAGED_E2E_CASES.md."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import sqlite3
import subprocess
import tempfile
import threading
import time
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
import psutil

ROOT = Path(__file__).resolve().parents[1]


def sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def encode(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2)


def port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


class PackagedAcceptance:
    def __init__(self, executable: Path, public_url: str, temporary: Path, artifact: Path):
        self.executable, self.public_url = executable, public_url
        self.temporary, self.artifact = temporary, artifact
        self.cases = {f"P-{number:02}": {"status": "NOT_RUN"} for number in range(1, 8)}
        self.trace, self.processes, self.manifests = [], [], []
        self.private_requests = 0
        self.imports_only = False
        self.token, self.api_port = secrets.token_urlsafe(32), port()
        self.process, self.log = None, None
        self.owned_processes = []
        self.data = temporary / "app"
        # Ignore development overrides so the exe must find its own packaged resources.
        self.env = {key: value for key, value in os.environ.items()
                    if not key.upper().startswith(("MEDIACRAWLER_", "PYTHON", "COLLECTION_E2E_", "KERNEL_E2E_"))}
        self.env.update({
            "MEDIACRAWLER_DATA_ROOT": str(self.data),
            "MEDIACRAWLER_RESULTS_ROOT": str(self.data / "results"),
            "MEDIACRAWLER_CRAWLER_WORK_ROOT": str(self.data / "browser_profiles"),
            "MEDIACRAWLER_API_TOKEN": self.token, "MEDIACRAWLER_API_PORT": str(self.api_port),
            "MEDIACRAWLER_API_HOST": "127.0.0.1", "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8",
        })
        for key in ("HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "TEMP", "TMP", "XDG_CACHE_HOME"):
            isolated = temporary / key.lower()
            isolated.mkdir()
            self.env[key] = str(isolated)
        self.client = httpx.Client(base_url=f"http://127.0.0.1:{self.api_port}", timeout=20,
                                  trust_env=False, headers={"Authorization": "Bearer " + self.token})
        acceptance = self

        class PrivateSink(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_GET(self):
                acceptance.private_requests += 1
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"Private sink must never be fetched")

        self.sink = ThreadingHTTPServer(("127.0.0.1", 0), PrivateSink)
        self.sink_thread = threading.Thread(target=self.sink.serve_forever, daemon=True)
        self.sink_thread.start()

    def check(self, case, condition, **observed):
        self.cases[case] = {"status": "PASS" if condition else "FAIL", "observed": observed}

    @contextmanager
    def scenario(self, case):
        try:
            yield
        except Exception as exc:
            # Exception bodies can contain request headers; retain class and a fixed failure label.
            self.cases[case] = {"status": "FAIL", "error": type(exc).__name__}

    def request(self, method, path, **kwargs):
        response = self.client.request(method, path, **kwargs)
        try:
            body = response.json()
        except ValueError:
            body = {"nonJsonBytes": len(response.content)}
        self.trace.append({"method": method, "path": path, "status": response.status_code, "body": body})
        return response.status_code, body

    def start(self):
        self.log = (self.artifact / f"backend-{len(self.processes) + 1}.log").open("w", encoding="utf-8")
        self.process = subprocess.Popen([str(self.executable)], cwd=self.temporary, env=self.env,
                                        stdout=self.log, stderr=subprocess.STDOUT,
                                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.owned_processes.append(psutil.Process(self.process.pid))
        self.processes.append({"pid": self.process.pid, "kind": "packaged-backend", "dataRoot": "isolated/app"})
        for _ in range(450):
            if self.process.poll() is not None:
                raise RuntimeError("packaged backend exited before readiness")
            try:
                if self.client.get("/api/health").status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.2)
        raise TimeoutError("packaged backend readiness")

    def stop(self):
        if self.process is not None and self.process.poll() is None:
            try:
                self.owned_processes.extend(psutil.Process(self.process.pid).children(recursive=True))
            except psutil.Error:
                pass
            try:
                self.request("POST", "/api/shutdown")
                self.process.wait(timeout=15)
            except (httpx.HTTPError, subprocess.TimeoutExpired):
                self.process.terminate()
                try:
                    self.process.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait(timeout=5)
        for child in self.owned_processes:
            try:
                if child.is_running():
                    child.terminate()
            except psutil.Error:
                pass
        _, remaining = psutil.wait_procs(self.owned_processes, timeout=5)
        for child in remaining:
            try:
                child.kill()
            except psutil.Error:
                pass
        if self.log:
            self.log.close()
            self.log = None

    def result(self, task_id):
        for _ in range(100):
            status, result = self.request("GET", f"/api/tasks/{task_id}/results")
            if status == 200:
                break
            time.sleep(0.1)
        if status != 200:
            raise AssertionError("result unavailable")
        records = []
        for dataset in result["datasets"]:
            status, page = self.request("GET", f"/api/tasks/{task_id}/results/{dataset['id']}/records")
            if status != 200:
                raise AssertionError("record page unavailable")
            records.extend(page["items"])
        # Read-only independent verification: no fixture writes or product imports.
        with sqlite3.connect((self.data / "app.db").as_uri() + "?mode=ro", uri=True) as connection:
            rows = connection.execute(
                "SELECT evidence_version_id,dataset_id,record_ordinal,content_hash,snapshot_json,captured_at "
                "FROM evidence_versions WHERE task_id=? ORDER BY evidence_version_id", (task_id,)
            ).fetchall()
            foreign_keys = connection.execute("PRAGMA foreign_key_check").fetchall()
        manifest = {"taskId": task_id, "resultId": result["id"], "datasets": result["datasets"],
                    "recordsSha256": hashlib.sha256(encode(records).encode()).hexdigest(),
                    "evidence": [{"versionId": row[0], "datasetId": row[1], "ordinal": row[2],
                                  "contentHash": row[3], "snapshotSha256": hashlib.sha256(row[4].encode()).hexdigest(),
                                  "capturedAt": row[5]} for row in rows], "foreignKeyErrors": foreign_keys}
        self.manifests.append(manifest)
        return result, records, manifest

    def execute(self, imports_only=False):
        self.imports_only = imports_only
        with self.scenario("P-06"):
            # CrawlerGateway stages these packaged JS resources in its owned cwd before every launch.
            help_work = self.temporary / "crawler-help"
            shutil.copytree(self.executable.parent / "engine" / "libs", help_work / "libs")
            completed = subprocess.run([str(self.executable), "crawler", "--help"], cwd=help_work,
                                       env=self.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                       timeout=90, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            help_text = completed.stdout.decode("utf-8", errors="replace")
            (self.artifact / "crawler-help.log").write_text(help_text, encoding="utf-8")
            platforms = [name for name in ("xhs", "dy", "ks", "bili", "wb", "tieba", "zhihu") if name in help_text]
            self.check("P-06", completed.returncode == 0 and len(platforms) == 7,
                       exitCode=completed.returncode, platforms=platforms, resources="packaged engine/libs copied to isolated cwd")
        if imports_only:
            return
        with self.scenario("P-01"):
            self.start()
            _, health = self.request("GET", "/api/health")
            self.check("P-01", health.get("status") == "ok" and health.get("scheduler") == "running"
                       and health.get("researchWorkerHealth", {}).get("status") == "running", health=health)
        if self.cases["P-01"]["status"] != "PASS":
            return
        with self.scenario("P-02"):
            _, engines = self.request("GET", "/api/engines")
            _, platforms = self.request("GET", "/api/platforms")
            bundled = [item for item in engines if item["engineId"] in {"mediacrawler", "crawl4ai"}]
            self.check("P-02", len(bundled) == 2 and all(item["health"] == "healthy" and item["enabled"]
                       and item["installationStatus"] == "installed"
                       and item["installedVersion"] not in {None, "", "unknown"} for item in bundled)
                       and any(item["id"] == "web" for item in platforms), engines=bundled)
        with self.scenario("P-03"):
            _, before = self.request("GET", "/api/tasks")
            denied = []
            for auth in (None, "Bearer deliberately-invalid"):
                with httpx.Client(base_url=str(self.client.base_url), trust_env=False, timeout=15) as guest:
                    headers = {} if auth is None else {"Authorization": auth}
                    denied.extend([guest.get("/api/tasks", headers=headers).status_code,
                                   guest.post("/api/tasks", headers=headers, json={"platform": "web", "crawlerType": "detail",
                                              "input": self.public_url, "maxItems": 1}).status_code])
            _, after = self.request("GET", "/api/tasks")
            self.check("P-03", denied == [401] * 4 and before == after, httpStatuses=denied, tasksUnchanged=before == after)
        task = before_manifest = None
        with self.scenario("P-04"):
            private_url = f"http://127.0.0.1:{self.sink.server_port}/private"
            status, task = self.request("POST", "/api/tasks", json={"platform": "web", "crawlerType": "detail",
                "input": self.public_url + "\n" + private_url, "maxItems": 2, "headless": True, "saveOption": "jsonl"})
            if status != 200 or task.get("engineId") != "crawl4ai":
                raise AssertionError("web creation")
            status, _ = self.request("POST", f"/api/tasks/{task['id']}/start")
            if status != 200:
                raise AssertionError("web start")
            for _ in range(900):
                _, current = self.request("GET", f"/api/tasks/{task['id']}")
                if current.get("status") in {"completed", "failed", "cancelled"}:
                    break
                time.sleep(0.2)
            result, records, before_manifest = self.result(task["id"])
            _, logs = self.request("GET", f"/api/tasks/{task['id']}/logs")
            evidence = records[0].get("evidence", {}) if records else {}
            captured = before_manifest["evidence"][0] if before_manifest["evidence"] else {}
            provenance = evidence.get("provenance", {})
            self.check("P-04", current.get("status") == "failed" and current.get("errorCode") == "ENGINE_PARTIAL_RESULT"
                       and result["status"] == "partial" and result["recordCount"] == len(records) == 1
                       and bool(records[0].get("normalized", {}).get("content"))
                       and bool(evidence.get("evidenceVersionId"))
                       and evidence.get("evidenceVersionId") == captured.get("versionId")
                       and provenance.get("taskId") == task["id"] and provenance.get("engineId") == "crawl4ai"
                       and provenance.get("datasetId") == captured.get("datasetId")
                       and len(before_manifest["evidence"]) == 1 and bool(before_manifest["evidence"][0]["contentHash"])
                       and not before_manifest["foreignKeyErrors"] and "WEB_URL_REJECTED" in encode(logs)
                       and self.private_requests == 0,
                       taskStatus=current.get("status"), errorCode=current.get("errorCode"),
                       resultStatus=result["status"], recordCount=len(records), privateRequests=self.private_requests)
        if task and before_manifest and self.cases["P-04"]["status"] == "PASS":
            with self.scenario("P-05"):
                _, tasks_before = self.request("GET", "/api/tasks")
                self.stop()
                self.start()
                _, _, after_manifest = self.result(task["id"])
                _, tasks_after = self.request("GET", "/api/tasks")
                self.check("P-05", before_manifest == after_manifest and tasks_before == tasks_after
                           and len({item["pid"] for item in self.processes}) == 2,
                           identicalEvidence=before_manifest == after_manifest,
                           tasksUnchanged=tasks_before == tasks_after, processes=self.processes)

    def finish(self):
        self.stop()
        self.sink.shutdown()
        self.sink.server_close()
        leaked = []
        for path in self.artifact.glob("*.log"):
            content = path.read_text(encoding="utf-8", errors="replace")
            if self.token in content:
                leaked.append(path.name)
                path.write_text(content.replace(self.token, "[REDACTED]"), encoding="utf-8")
        runtime_files = [path for path in self.data.rglob("*") if path.is_file()]
        for path in runtime_files:
            if self.token.encode() in path.read_bytes():
                leaked.append("runtime/" + str(path.relative_to(self.data)).replace("\\", "/"))
        public = {"trace": self.trace, "manifest": self.manifests}
        if self.token in encode(public):
            leaked.append("public-trace")
            public = json.loads(encode(public).replace(self.token, "[REDACTED]"))
        survivors = []
        for process in self.owned_processes:
            try:
                if process.is_running():
                    survivors.append(process.pid)
            except psutil.Error:
                pass
        profile_dirs = list((self.data / "browser_profiles").glob("browser_data/*"))
        self.check("P-07", not leaked and not survivors and not profile_dirs,
                   leakedSurfaces=leaked, survivingPids=survivors, accountProfilesCreated=len(profile_dirs),
                   scannedRuntimeFiles=len(runtime_files))
        (self.artifact / "http-trace.json").write_text(encode(public["trace"]), encoding="utf-8")
        (self.artifact / "evidence-manifest.json").write_text(encode(public["manifest"]), encoding="utf-8")
        verdict = {"command": ["uv", "run", "python", "scripts/packaged_e2e.py", "--executable", str(self.executable),
                               "--public-url", self.public_url, *(["--imports-only"] if self.imports_only else [])],
                   "executableSha256": sha(self.executable) if self.executable.is_file() else None,
                   "harnessSha256": sha(Path(__file__)), "casesSha256": sha(ROOT / "docs/PACKAGED_E2E_CASES.md"),
                   "processes": self.processes, "privateRequests": self.private_requests, "cases": self.cases,
                   "importsOnly": self.imports_only,
                   "scope": "Actual packaged backend and crawler imports; real public network, no real login/model/installer."}
        (self.artifact / "verdict.json").write_text(encode(verdict), encoding="utf-8")
        (self.artifact / "sha256.json").write_text(encode({p.name: sha(p) for p in self.artifact.iterdir()
                                                        if p.is_file() and p.name != "sha256.json"}), encoding="utf-8")
        self.client.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--executable", type=Path, default=ROOT / "dist/backend/backend.exe")
    parser.add_argument("--public-url", default="https://example.com/")
    parser.add_argument("--imports-only", action="store_true", help="diagnose crawler imports only; full acceptance stays NOT_RUN")
    args = parser.parse_args()
    parsed = urlsplit(args.public_url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password or parsed.query:
        parser.error("public URL must be HTTP(S) without credentials or query parameters")
    executable = args.executable.resolve()
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid4().hex[:8]
    artifact = ROOT / "data/packaged-e2e" / run_id
    artifact.mkdir(parents=True)
    with tempfile.TemporaryDirectory(prefix="packaged-e2e-", ignore_cleanup_errors=True) as temporary:
        acceptance = PackagedAcceptance(executable, args.public_url, Path(temporary), artifact)
        try:
            acceptance.execute(imports_only=args.imports_only)
        except Exception as exc:
            acceptance.cases["HARNESS"] = {"status": "FAIL", "error": type(exc).__name__}
        finally:
            acceptance.finish()
    print(encode({"artifact": str(artifact), "cases": acceptance.cases}))
    return 0 if all(case["status"] == "PASS" for case in acceptance.cases.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
