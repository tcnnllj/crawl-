"""Research Kernel OS/HTTP/SQLite acceptance, from the prewritten failure matrix.

Controlled HTTP model and crawler subprocesses exercise application boundaries;
they are not evidence of live platform/provider or installer compatibility.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from uuid import uuid4

import httpx

from collection_acceptance import ROOT, free_port, kill_tree, sha

CASES = [*(f"CF-{i:02}" for i in range(1, 7)), "A-01", "B-01", "C-01", "D-01", "D-02", "E-01", "F-01", "G-01", "G-02", "G-03", "EP-01", "EP-01-EMPTY"]


class Provider:
    def __init__(self):
        self.calls = []
        self.scenario = "valid"
        self.delay = 0
        self.foreign = "ev_unknown"
        self.canary = "hidden-reasoning-" + secrets.token_hex(24)
        provider = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_POST(self):
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                messages = request.get("messages", [])
                user = messages[-1].get("content", "")
                try:
                    manifest = json.loads(user)
                except (TypeError, ValueError):
                    manifest = {"purpose": "legacy", "question": user}
                purpose = manifest.get("purpose", "legacy")
                scenario = provider.scenario
                provider.calls.append({"index": len(provider.calls) + 1, "scenario": scenario, "manifest": manifest,
                                       "toolCount": len(request.get("tools", [])), "receivedAt": time.monotonic()})
                time.sleep(provider.delay)
                question = manifest.get("question", "")
                label = "r2" if "R2" in question else "r1"
                if purpose == "planning":
                    result = {"operations": [{"platform": "xhs", "crawlerType": "detail", "input": label + "-river", "maxItems": 3},
                                               {"platform": "bili", "crawlerType": "detail", "input": label + "-partial", "maxItems": 3}],
                              "timeRange": {"start": "2026-01-01T00:00:00Z", "end": "2026-12-31T23:59:59Z", "timeZone": "Asia/Shanghai"}}
                else:
                    records = manifest.get("records", [])
                    result = {"title": "R2 seasonal report" if label == "r2" else "R1 seasonal report",
                              "summary": "The sampled sources conflict and do not establish full period coverage.",
                              "findings": [{"text": "Conflicting sampled observations remain separate.",
                                            "evidenceVersionIds": [r["evidenceVersionId"] for r in records]}],
                              "limitations": ["This report uses only sampled observations."]}
                content = json.dumps(result)
                if purpose == "legacy":
                    content = "Legacy fixture completed within its frozen budget."
                if scenario == "invalid-json":
                    content = "not a JSON document"
                elif scenario == "invalid-shape":
                    content = json.dumps({"wrong": True})
                elif scenario == "unknown-field":
                    result["command"] = "forbidden"
                    content = json.dumps(result)
                elif scenario == "out-of-range" and purpose == "planning":
                    result["operations"][0]["maxItems"] = 1000001
                    content = json.dumps(result)
                elif scenario == "unknown-platform" and purpose == "planning":
                    result["operations"][0]["platform"] = "untrusted-platform"
                    content = json.dumps(result)
                elif scenario == "unknown-filter" and purpose == "planning":
                    result["operations"][0]["filter"] = "forbidden"
                    content = json.dumps(result)
                elif scenario == "unsafe-path" and purpose == "planning":
                    result["operations"][0]["input"] = "C:\\private\\controlled-canary.txt"
                    content = json.dumps(result)
                elif scenario == "unknown-citation" and purpose == "analysis":
                    result["findings"][0]["evidenceVersionIds"].append(provider.foreign)
                    content = json.dumps(result)
                elif scenario == "oversized":
                    content = "Z" * 300000
                message = {"role": "assistant", "content": content, "reasoning_content": provider.canary}
                if scenario == "tools":
                    message["tool_calls"] = [{"id": "call_forbidden", "type": "function", "function": {"name": "crawl", "arguments": "{}"}}]
                body = {"id": "fixture-response", "model": "fixture-model", "choices": [{"index": 0, "message": message,
                        "finish_reason": "length" if scenario == "truncated" else "tool_calls" if scenario == "tools" else "stop"}],
                        "usage": {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30}}
                payload = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                try:
                    self.wfile.write(payload)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.endpoint = f"http://127.0.0.1:{self.server.server_port}/v1/chat/completions"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class Acceptance:
    def __init__(self, artifact, temporary, provider, ui, startup_recovery=False):
        self.artifact, self.temporary, self.provider, self.ui = artifact, temporary, provider, ui
        self.startup_recovery = startup_recovery
        self.data = temporary / "app"
        self.database = self.data / "app.db"
        self.cases = {case: {"status": "NOT_RUN"} for case in (["P3-P1"] if startup_recovery else CASES)}
        self.trace, self.processes, self.graph, self.source_mutations = [], [], {}, []
        self.branches = {}
        self.token = secrets.token_urlsafe(32)
        self.port, self.ui_port = free_port(), free_port()
        self.client = httpx.Client(base_url=f"http://127.0.0.1:{self.port}", headers={"Authorization": "Bearer " + self.token}, trust_env=False, timeout=30)
        self.process, self.log = None, None
        self.control = temporary / "control.json"
        self.control.write_text("{}", encoding="utf-8")
        self.env = {**os.environ, "MEDIACRAWLER_DATA_ROOT": str(self.data), "MEDIACRAWLER_ENGINE_ROOT": str(ROOT / "vendor" / "mediacrawler"),
                    "MEDIACRAWLER_API_TOKEN": self.token, "PYTHONUTF8": "1", "KERNEL_E2E_CONTROL": str(self.control),
                    "KERNEL_E2E_UI": f"http://127.0.0.1:{self.ui_port}", "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost"}
        for key in ("MEDIACRAWLER_CRAWLER_WORK_ROOT", "MEDIACRAWLER_BROWSER_DATA_ROOT", "MEDIACRAWLER_RESULTS_ROOT", "MEDIACRAWLER_RUNTIME_MODE"):
            self.env.pop(key, None)

    def check(self, case, condition, **observed):
        self.cases[case] = {"status": "PASS" if condition else "FAIL", "observed": observed}

    def branch(self, case, name, condition, **observed):
        self.branches.setdefault(case, {})[name] = {"status": "PASS" if condition else "FAIL", "observed": observed}

    def wait_call(self, count):
        for _ in range(150):
            if len(self.provider.calls) > count:
                return
            time.sleep(0.02)
        raise AssertionError("controlled provider never received request")

    def set_control(self, **values):
        self.control.write_text(json.dumps(values), encoding="utf-8")

    @contextmanager
    def scenario(self, case):
        try:
            yield
        except Exception as exc:
            self.cases[case] = {"status": "FAIL", "error": type(exc).__name__, "message": str(exc)[:1200]}
        finally:
            self.provider.delay = 0
            self.provider.scenario = "valid"

    def request(self, method, path, **kwargs):
        response = self.client.request(method, path, **kwargs)
        try:
            body = response.json()
        except ValueError:
            body = {"bytes": len(response.content)}
        self.trace.append({"method": method, "path": path, "status": response.status_code, "body": body})
        return response.status_code, body

    def ok(self, method, path, **kwargs):
        status, body = self.request(method, path, **kwargs)
        if status not in {200, 201, 202, 204}:
            raise AssertionError(f"{method} {path}: {status} {body}")
        return body

    def start(self):
        self.log = (self.artifact / f"backend-{len(self.processes) + 1}.log").open("w", encoding="utf-8")
        self.process = subprocess.Popen([sys.executable, str(ROOT / "scripts" / "kernel_e2e_fixture.py"), "--port", str(self.port)],
                                        cwd=ROOT, env=self.env, stdout=self.log, stderr=subprocess.STDOUT)
        self.processes.append({"pid": self.process.pid, "database": "isolated/app/app.db"})
        for _ in range(200):
            if self.process.poll() is not None:
                raise RuntimeError("backend exited before readiness")
            try:
                if self.client.get("/api/health").status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.1)
        raise RuntimeError("readiness timeout")

    def stop(self, crash=False):
        if self.process and self.process.poll() is None and not crash:
            try:
                self.client.post("/_fixture_shutdown")
                self.process.wait(timeout=15)
            except (httpx.HTTPError, subprocess.TimeoutExpired):
                pass
        kill_tree(self.process)
        if self.log:
            self.log.close()

    def create(self, label, key=None, mode="explicit"):
        payload = {"mode": mode, "question": label + " Compare seasonal river evidence using exact citations.", "depth": "deep",
                   "connectionId": self.connection, "idempotencyKey": key or uuid4().hex, "allowedEngineIds": ["mediacrawler"]}
        return self.ok("POST", "/api/research", json=payload)["researchId"], payload

    def detail(self, research):
        return self.ok("GET", f"/api/research/{research}/kernel")

    def action(self, research, name, **payload):
        return self.request("POST", f"/api/research/{research}/{name}", json=payload)

    def collect(self, research):
        status, body = self.action(research, "collect")
        if status != 200:
            raise AssertionError(f"collect {status}: {body}")
        for _ in range(500):
            run = self.ok("GET", f"/api/research/{research}")
            tasks = run["ownedTasks"]
            if tasks and all(t["status"] in {"completed", "failed", "cancelled"} for t in tasks):
                time.sleep(0.3)
                self.action(research, "collect")
                for task in tasks:
                    self.request("GET", f"/api/tasks/{task['taskId']}/results")
                return self.detail(research), tasks
            time.sleep(0.1)
        raise AssertionError("collection did not terminate")

    def scalar(self, query, values=()):
        with sqlite3.connect(self.database) as connection:
            return connection.execute(query, values).fetchone()[0]

    def ordinary_task(self, save_format="jsonl"):
        created = self.ok("POST", "/api/tasks", json={"platform": "xhs", "crawlerType": "detail", "input": "unowned-river", "maxItems": 3, "saveOption": save_format})
        task = created["id"]
        self.ok("POST", f"/api/tasks/{task}/start")
        for _ in range(300):
            current = self.ok("GET", f"/api/tasks/{task}")
            if current["status"] in {"completed", "failed"}:
                time.sleep(0.2)
                break
            time.sleep(0.05)
        with sqlite3.connect(self.database) as connection:
            versions = [row[0] for row in connection.execute("SELECT evidence_version_id FROM evidence_versions WHERE task_id=? ORDER BY evidence_version_id", (task,))]
        return task, versions

    def observation_persistence_failure(self):
        """Failure matrix: secondary exception; stale verified; B/raw replacing A;
        unknown rows mislabeled changed/missing; partial commit; mutated history;
        Research rejecting readable history; recovery leaving stale observations.
        """
        task, versions = self.ordinary_task()
        research, _ = self.create("Observation persistence failure")
        self.ok("POST", f"/api/research/{research}/bind", json={"evidenceVersionIds": versions})

        def stored():
            with sqlite3.connect(self.database) as connection:
                connection.row_factory = sqlite3.Row
                return {table: [dict(row) for row in connection.execute(query, (task,))]
                        for table, query in (
                            ("versions", "SELECT * FROM evidence_versions WHERE task_id=? ORDER BY evidence_version_id"),
                            ("observations", "SELECT * FROM evidence_verifications WHERE evidence_version_id IN (SELECT evidence_version_id FROM evidence_versions WHERE task_id=?) ORDER BY evidence_version_id"),
                            ("markers", "SELECT * FROM evidence_datasets WHERE task_id=? ORDER BY dataset_id"))}

        with sqlite3.connect(self.database) as connection:
            files = connection.execute("SELECT id,path,record_count FROM result_files WHERE task_id=? ORDER BY record_count DESC", (task,)).fetchall()
        assert len(files) == 2 and [row[2] for row in files] == [3, 1]
        routes = [f"/api/tasks/{task}/results/{dataset}/records" for dataset, _, _ in files]
        baseline = [self.ok("GET", route) for route in routes]
        before = stored()
        matches = list(self.data.rglob(Path(files[0][1]).name))
        assert len(matches) == 1
        source = matches[0]
        original, stamp = source.read_bytes(), source.stat()
        changed = original.replace(b"ALPHA", b"DELTA")
        assert changed != original and len(changed) == len(original)
        source.write_bytes(changed)
        os.utime(source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        proof = {"before": before, "baseline": baseline,
                 "sourceA": original.decode("utf-8"), "sourceB": changed.decode("utf-8"),
                 "sourceASha256": hashlib.sha256(original).hexdigest(), "sourceBSha256": sha(source),
                 "sameLength": source.stat().st_size == stamp.st_size,
                 "sameMtime": source.stat().st_mtime_ns == stamp.st_mtime_ns}

        def history(page):
            return [{**item, "evidence": {key: value for key, value in item["evidence"].items() if key != "integrityStatus"}}
                    for item in page.get("items", [])]

        def statuses(page):
            return [item["evidence"]["integrityStatus"] for item in page.get("items", [])]

        try:
            self.set_control(failObservationPersistence=True)
            previews = [self.request("GET", route) for route in routes]
            calls_before = len(self.provider.calls)
            analysis_status, analysis_body = self.action(research, "analyze", idempotencyKey="observation-fault")
            analysis_calls = self.provider.calls[calls_before:]
            manifest = analysis_calls[-1]["manifest"] if analysis_calls else {}
            after_fault = stored()
            events = [json.loads(line) for line in (self.temporary / "observation-faults.jsonl").read_text(encoding="utf-8").splitlines()]
            proof.update(previews=previews, analysisHttp=analysis_status, analysisResponse=analysis_body,
                         analysisManifest=manifest, afterFault=after_fault, faultEvents=events)
            self.branch("EP-01", "real-verification-then-transaction-failure",
                        any(event.get("status") == "changed" and len(event.get("changes", [])) == 3
                            and all(len(change) == 3 for change in event["changes"]) for event in events)
                        and sum(event["event"] == "marker-write-denied" for event in events) >= 2,
                        events=events)
            self.branch("EP-01", "preview-history-and-honest-status",
                        all(status == 200 and history(page) == history(old) and page.get("evidenceStatus") == "verification_required"
                            for (status, page), old in zip(previews, baseline))
                        and statuses(previews[0][1]) == ["changed", "verification_required", "verification_required"]
                        and statuses(previews[1][1]) == ["verification_required"],
                        httpStatuses=[status for status, _ in previews], rowStatuses=[statuses(page) for _, page in previews])
            expected = {item["evidence"]["evidenceVersionId"]: item["normalized"]["content"] for page in baseline for item in page["items"]}
            records = manifest.get("records", [])
            self.branch("EP-01", "research-reads-A-during-write-failure",
                        analysis_status == 200 and bool(analysis_body.get("report"))
                        and len(analysis_calls) == 1 and len(records) == len(expected)
                        and {record["evidenceVersionId"] for record in records} == set(expected)
                        and all(record["projection"]["content"] == expected.get(record["evidenceVersionId"]) for record in records)
                        and sorted(record["observation"]["integrityStatus"] for record in records)
                        == ["changed", "verification_required", "verification_required", "verification_required"],
                        httpStatus=analysis_status, modelCalls=len(analysis_calls), recordCount=len(records))
            self.branch("EP-01", "history-immutable-and-observation-transaction-rolled-back", before == after_fault,
                        versionsUnchanged=before["versions"] == after_fault["versions"],
                        observationsUnchanged=before["observations"] == after_fault["observations"],
                        markersUnchanged=before["markers"] == after_fault["markers"])
            self.set_control()
            changed_pages = [self.ok("GET", route) for route in routes]
            persisted_changed = stored()
            source.unlink()
            missing_page = self.ok("GET", routes[0])
            persisted_missing = stored()
            source.write_bytes(original)
            restored_pages = [self.ok("GET", route) for route in routes]
            restored = stored()
            proof.update(changedPages=changed_pages, persistedChanged=persisted_changed,
                         missingPage=missing_page, persistedMissing=persisted_missing,
                         restoredPages=restored_pages, restored=restored)
            changed_ids = {row["evidence_version_id"] for row in before["versions"] if row["dataset_id"] == files[0][0]}
            self.branch("EP-01", "normal-paths-and-durable-recovery",
                        all(statuses(page) == ["verified"] * len(page["items"]) for page in baseline + restored_pages)
                        and statuses(changed_pages[0]) == ["changed", "verified", "verified"]
                        and statuses(changed_pages[1]) == ["verified"]
                        and changed_pages[0]["evidenceStatus"] == "changed"
                        and statuses(missing_page) == ["missing"] * 3 and missing_page["evidenceStatus"] == "missing"
                        and all(history(page) == history(baseline[0]) for page in (changed_pages[0], missing_page, restored_pages[0]))
                        and all(row["integrity_status"] == "missing" for row in persisted_missing["observations"] if row["evidence_version_id"] in changed_ids)
                        and sorted(row["integrity_status"] for row in persisted_changed["observations"]) == ["changed", "verified", "verified", "verified"]
                        and all(row["integrity_status"] == "verified" for row in restored["observations"])
                        and before["versions"] == persisted_changed["versions"] == persisted_missing["versions"] == restored["versions"],
                        changedStatuses=[statuses(page) for page in changed_pages], missingStatuses=statuses(missing_page),
                        restoredStatuses=[statuses(page) for page in restored_pages])
            self.check("EP-01", all(branch["status"] == "PASS" for branch in self.branches["EP-01"].values()),
                       artifact="observation-persistence.json")
        finally:
            self.set_control()
            source.write_bytes(original)
            (self.artifact / "observation-persistence.json").write_text(json.dumps(proof, indent=2, ensure_ascii=False), encoding="utf-8")

    def empty_observation_persistence_failure(self):
        """Failure matrix: empty changes bypassing persist; secondary exception;
        stale verified rows; raw fallback (even caught); mutated history/hash/
        provenance; lost pagination/Research records; non-durable recovery.
        """
        case = "EP-01-EMPTY"
        task, versions = self.ordinary_task("json")
        assert len(versions) == 4
        research, _ = self.create("Empty observation persistence failure")
        self.ok("POST", f"/api/research/{research}/bind", json={"evidenceVersionIds": versions})

        def stored():
            with sqlite3.connect(self.database) as connection:
                connection.row_factory = sqlite3.Row
                return {table: [dict(row) for row in connection.execute(query, (task,))]
                        for table, query in (
                            ("versions", "SELECT * FROM evidence_versions WHERE task_id=? ORDER BY evidence_version_id"),
                            ("observations", "SELECT * FROM evidence_verifications WHERE evidence_version_id IN (SELECT evidence_version_id FROM evidence_versions WHERE task_id=?) ORDER BY evidence_version_id"),
                            ("markers", "SELECT * FROM evidence_datasets WHERE task_id=? ORDER BY dataset_id"),
                            ("captures", "SELECT * FROM evidence_captures WHERE task_id=? ORDER BY dataset_id"),
                            ("files", "SELECT * FROM result_files WHERE task_id=? ORDER BY id"))}

        def history(page):
            return [{**item, "evidence": {key: value for key, value in item["evidence"].items() if key != "integrityStatus"}}
                    for item in page.get("items", [])]

        def statuses(page):
            return [item["evidence"]["integrityStatus"] for item in page.get("items", [])]

        with sqlite3.connect(self.database) as connection:
            files = connection.execute("SELECT id,path,record_count FROM result_files WHERE task_id=? ORDER BY record_count DESC", (task,)).fetchall()
        assert len(files) == 2 and [row[2] for row in files] == [3, 1]
        routes = [f"/api/tasks/{task}/results/{dataset}/records" for dataset, _, _ in files]
        baseline = [self.ok("GET", route) for route in routes]
        before = stored()
        sources = []
        for _, locator, _ in files:
            matches = list(self.data.rglob(Path(locator).name))
            assert len(matches) == 1 and matches[0].suffix == ".json"
            source = matches[0]
            original, stamp = source.read_bytes(), source.stat()
            assert original.startswith(b"[")
            sources.append((source, original, stamp))
        proof = {"before": before, "baseline": baseline, "sourceMutations": []}
        ledger = self.temporary / "observation-faults.jsonl"
        prior_events = len(ledger.read_text(encoding="utf-8").splitlines()) if ledger.exists() else 0
        try:
            for source, original, stamp in sources:
                source.write_bytes(b"!" + original[1:])
                os.utime(source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
                proof["sourceMutations"].append({"source": source.name,
                    "beforeSha256": hashlib.sha256(original).hexdigest(), "afterSha256": sha(source),
                    "sameLength": source.stat().st_size == stamp.st_size,
                    "sameMtime": source.stat().st_mtime_ns == stamp.st_mtime_ns})
            self.set_control(failObservationPersistence=True, guardRawSources=[str(source) for source, _, _ in sources])
            previews = [self.request("GET", route) for route in routes]
            page_status, page = self.request("GET", routes[0], params={"offset": 1, "limit": 1})
            calls_before = len(self.provider.calls)
            analysis_status, analysis_body = self.action(research, "analyze", idempotencyKey="empty-observation-fault")
            analysis_calls = self.provider.calls[calls_before:]
            manifest = analysis_calls[-1]["manifest"] if analysis_calls else {}
            after_fault = stored()
            events = [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines()[prior_events:]]
            outcomes = [event for event in events if event["event"] == "verification-succeeded"]
            failures = [event for event in events if event["event"] == "observation-persistence-failed"]
            opens = [event for event in events if event["event"] == "source-open"]
            proof.update(previews=previews, paginatedPreview=[page_status, page], analysisHttp=analysis_status,
                         analysisResponse=analysis_body, analysisManifest=manifest, afterFault=after_fault, faultEvents=events)
            self.branch(case, "real-empty-outcomes-and-sqlite-failures",
                        len(outcomes) >= 5 and len(failures) == len(outcomes)
                        and all(item["sameLength"] and item["sameMtime"] and item["beforeSha256"] != item["afterSha256"]
                                for item in proof["sourceMutations"])
                        and {event["datasetId"] for event in outcomes} == {row[0] for row in files}
                        and all(event["changes"] == [] and event["status"] == "parse_error"
                                and event["sourceState"] == "unreadable" and event["bounded"] for event in outcomes)
                        and all(event["error"] == "DatabaseError" and event["message"] == "not authorized" for event in failures)
                        and sum(event["event"] == "marker-write-denied" for event in events) == len(outcomes),
                        outcomeCount=len(outcomes), sqliteFailureCount=len(failures))
            self.branch(case, "http-history-pagination-and-honest-status",
                        [len(old["items"]) for old in baseline] == [3, 1]
                        and all(statuses(old) == ["verified"] * len(old["items"]) for old in baseline)
                        and all(status == 200 and history(current) == history(old)
                                and current.get("evidenceStatus") == "verification_required"
                                and statuses(current) == ["verification_required"] * len(old["items"])
                                for (status, current), old in zip(previews, baseline))
                        and page_status == 200 and history(page) == history(baseline[0])[1:2]
                        and page.get("evidenceStatus") == "verification_required" and statuses(page) == ["verification_required"],
                        httpStatuses=[status for status, _ in previews] + [page_status],
                        rowStatuses=[statuses(current) for _, current in previews])
            expected = {item["evidence"]["evidenceVersionId"]: item["normalized"]["content"] for old in baseline for item in old["items"]}
            expected_projections = {item["evidence"]["evidenceVersionId"]:
                {key: item["normalized"][key] for key in ("id", "platform", "dataset", "title", "content", "author", "timestamp", "metrics", "source_url")
                 if key in item["normalized"]} for old in baseline for item in old["items"]}
            expected_versions = {row["evidence_version_id"]: row for row in before["versions"]}
            records = manifest.get("records", [])
            self.branch(case, "research-history-and-honest-status",
                        analysis_status == 200 and bool(analysis_body.get("report")) and len(analysis_calls) == 1
                        and len(records) == 4 and {record["evidenceVersionId"] for record in records} == set(expected)
                        and all(record["projection"] == expected_projections[record["evidenceVersionId"]]
                                and record["contentHash"] == expected_versions[record["evidenceVersionId"]]["content_hash"]
                                and record["datasetId"] == expected_versions[record["evidenceVersionId"]]["dataset_id"]
                                and record["taskId"] == task
                                and record["observation"]["integrityStatus"] == "verification_required" for record in records),
                        httpStatus=analysis_status, modelCalls=len(analysis_calls), recordCount=len(records))
            self.branch(case, "history-hash-provenance-and-observations-unchanged", before == after_fault,
                        **{table + "Unchanged": before[table] == after_fault[table] for table in before})
            self.branch(case, "no-raw-source-fallback", len(opens) == len(outcomes)
                        and all(event["duringVerification"] for event in opens),
                        verificationSourceOpens=sum(event["duringVerification"] for event in opens),
                        fallbackSourceOpens=sum(not event["duringVerification"] for event in opens))
            self.set_control()
            for source, original, stamp in sources:
                source.write_bytes(original)
                os.utime(source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            recovered_pages = [self.ok("GET", route) for route in routes]
            recovered = stored()
            proof.update(recoveredPages=recovered_pages, recovered=recovered)
            self.branch(case, "durable-recovery",
                        all(history(current) == history(old) and current.get("evidenceStatus") == "verified"
                            and statuses(current) == ["verified"] * len(old["items"])
                            for current, old in zip(recovered_pages, baseline))
                        and all(row["integrity_status"] == "verified" for row in recovered["observations"])
                        and all(row["status"] == "verified" for row in recovered["markers"])
                        and all(before[table] == recovered[table] for table in ("versions", "captures", "files")))
            self.check(case, all(branch["status"] == "PASS" for branch in self.branches[case].values()),
                       artifact="empty-observation-persistence.json")
        finally:
            self.set_control()
            for source, original, stamp in sources:
                source.write_bytes(original)
                os.utime(source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            (self.artifact / "empty-observation-persistence.json").write_text(json.dumps(proof, indent=2, ensure_ascii=False), encoding="utf-8")

    def execute_startup_recovery(self):
        """Exercise the prewritten Phase 3 P1 failure matrix across two restarts."""
        self.start()
        profile = self.ok("POST", "/api/ai/models", json={"name": "Recovery controlled HTTP", "provider": "custom", "model": "fixture-model",
                          "baseUrl": self.provider.endpoint, "timeoutSeconds": 1.5, "isDefault": True})
        self.connection = profile["id"]
        template_id, _ = self.create("Recovery template")
        self.stop()
        old = "2020-01-01T00:00:00+00:00"
        newer = "2021-01-01T00:00:00+00:00"
        targets = {}
        with sqlite3.connect(self.database) as connection:
            connection.row_factory = sqlite3.Row
            template = dict(connection.execute("SELECT * FROM research_runs WHERE id=?", (template_id,)).fetchone())

            def seed(label, mode, state, created_at=old, attempt=False):
                identifier = "research_" + uuid4().hex
                row = {**template, "id": identifier, "question": label, "mode": mode, "state": state,
                       "created_at": created_at, "updated_at": created_at, "current_attempt": int(attempt),
                       "idempotency_key": identifier, "request_fingerprint": identifier}
                connection.execute(f"INSERT INTO research_runs ({','.join(row)}) VALUES ({','.join('?' for _ in row)})", tuple(row.values()))
                if attempt:
                    connection.execute(
                        """INSERT INTO research_attempts
                           (id,research_id,ordinal,status,checkpoint_fingerprint)
                           VALUES (?,?,1,'running',?)""",
                        ("research_attempt_" + uuid4().hex, identifier, identifier))
                return identifier

            for mode in ("legacy", "explicit"):
                for state in ("queued", "running", "cancelling", "paused"):
                    label = mode + "-" + state
                    targets[label] = seed(label, mode, state, attempt=mode == "legacy" and state in {"running", "cancelling"})
            targets["legacy-queued-later-rowid"] = seed("legacy-queued-later-rowid", "legacy", "queued")
            cancellations = [targets["legacy-cancelling"], targets["explicit-cancelling"]]
            cancellations += [seed(f"bulk-cancel-{i}", "legacy" if i % 2 else "explicit", "cancelling") for i in range(999)]
            for i in range(1005):
                seed(f"terminal-{i}", "legacy" if i % 2 else "explicit",
                     ("completed", "partial", "failed", "cancelled")[i % 4], newer)
            latest = {row["id"] for row in connection.execute(
                "SELECT id FROM research_runs ORDER BY created_at DESC,rowid DESC LIMIT 1000")}
            assert not latest.intersection([*targets.values(), *cancellations])
            assert len(cancellations) + 2 > 1000
            untouched_ids = [row["id"] for row in connection.execute(
                "SELECT id FROM research_runs WHERE state IN ('paused','completed','partial','failed','cancelled')")]

        def snapshot():
            with sqlite3.connect(self.database) as connection:
                connection.row_factory = sqlite3.Row
                return {row["id"]: dict(row) for row in connection.execute("SELECT * FROM research_runs")}

        before = snapshot()
        shutil.copyfile(self.database, self.artifact / "recovery-seed.db")
        self.graph = {"targets": targets, "cancellingIds": cancellations, "newerTerminalCount": 1005,
                      "recoverableCount": len(cancellations) + 2, "excludedFromLatest1000": True}
        self.start()
        queued = [targets["legacy-queued"], targets["legacy-queued-later-rowid"]]
        deadline = time.monotonic() + 15
        while True:
            details = {label: self.ok("GET", f"/api/research/{identifier}") for label, identifier in targets.items()}
            if all(details[label]["state"] == "completed" for label in ("legacy-queued", "legacy-queued-later-rowid")):
                break
            if time.monotonic() >= deadline:
                break
            time.sleep(0.1)
        recovered = snapshot()
        queued_details = [details[label] for label in ("legacy-queued", "legacy-queued-later-rowid")]
        call_questions = [call["manifest"].get("question") for call in self.provider.calls]
        self.branch("P3-P1", "old-queued-and-order",
                    all(run["state"] == "completed" and len(run["attempts"]) == 1
                        and run["attempts"][0]["status"] == "completed" for run in queued_details)
                    and call_questions == ["legacy-queued-later-rowid", "legacy-queued"],
                    researchIds=queued, states=[run["state"] for run in queued_details], callQuestions=call_questions)
        cancelled_count = sum(recovered[identifier]["state"] == "cancelled" for identifier in cancellations)
        attempt = details["legacy-cancelling"]["attempts"][0]
        self.branch("P3-P1", "all-cancelling-beyond-1000",
                    cancelled_count == len(cancellations)
                    and all(recovered[identifier]["finished_at"] and not recovered[identifier]["resumable"]
                            and recovered[identifier]["stop_reason"] == "CANCELLED_BY_USER" for identifier in cancellations)
                    and attempt["status"] == "cancelled" and attempt["errorCode"] == "RESEARCH_CANCELLED",
                    expected=len(cancellations), cancelled=cancelled_count,
                    legacyState=details["legacy-cancelling"]["state"], explicitState=details["explicit-cancelling"]["state"],
                    legacyAttempt=attempt)
        interrupted = details["legacy-running"]
        self.branch("P3-P1", "interrupted-and-explicit-no-replay",
                    interrupted["state"] == "paused" and interrupted["resumable"]
                    and interrupted["errorCode"] == "RESEARCH_INTERRUPTED"
                    and interrupted["attempts"][0]["status"] == "interrupted"
                    and interrupted["attempts"][0]["outcomeUnknown"]
                    and all(details[label]["state"] == "paused" and not details[label]["resumable"]
                            and details[label]["errorCode"] == "RESEARCH_INTERRUPTED" and not details[label]["attempts"]
                            for label in ("explicit-queued", "explicit-running"))
                    and len(self.provider.calls) <= 2
                    and self.scalar("SELECT count(*) FROM model_runs") == 0,
                    legacy=interrupted, explicit=[details["explicit-queued"], details["explicit-running"]])
        self.branch("P3-P1", "terminal-and-paused-unchanged",
                    all(before[identifier] == recovered[identifier] for identifier in untouched_ids),
                    checked=len(untouched_ids))
        calls_before_restart = len(self.provider.calls)
        with sqlite3.connect(self.database) as connection:
            attempts_before = connection.execute("SELECT * FROM research_attempts ORDER BY id").fetchall()
        self.stop()
        self.start()
        restarted = {label: self.ok("GET", f"/api/research/{identifier}") for label, identifier in targets.items()}
        with sqlite3.connect(self.database) as connection:
            attempts_after = connection.execute("SELECT * FROM research_attempts ORDER BY id").fetchall()
        self.branch("P3-P1", "second-restart-no-replay",
                    restarted == details and snapshot() == recovered and attempts_after == attempts_before
                    and len(self.provider.calls) == calls_before_restart,
                    providerCallsBefore=calls_before_restart, providerCallsAfter=len(self.provider.calls),
                    attemptsBefore=len(attempts_before), attemptsAfter=len(attempts_after))
        self.check("P3-P1", all(branch["status"] == "PASS" for branch in self.branches["P3-P1"].values()),
                   branches=self.branches["P3-P1"], fixture=self.graph)

    def execute(self):
        self.start()
        profile = self.ok("POST", "/api/ai/models", json={"name": "Kernel E2E controlled HTTP", "provider": "custom", "model": "fixture-model",
                          "baseUrl": self.provider.endpoint, "timeoutSeconds": 1.5, "isDefault": True})
        self.connection = profile["id"]
        r1 = r2 = None
        with self.scenario("CF-01"):
            r1, payload = self.create("R1", "main-r1")
            replay = self.ok("POST", "/api/research", json=payload)
            conflict, _ = self.request("POST", "/api/research", json={**payload, "question": "changed question"})
            run = self.ok("GET", f"/api/research/{r1}")
            self.check("CF-01", replay["researchId"] == r1 and conflict == 409 and run["mode"] == "explicit" and not run["attempts"] and not self.provider.calls,
                       researchId=r1, repeatedId=replay["researchId"], conflictStatus=conflict, modelCalls=len(self.provider.calls), mode=run["mode"])
        with self.scenario("CF-02"):
            defaults = self.ok("GET", "/api/settings")
            defaults["browser"] = {"mode": defaults["browser"]["mode"]}
            defaults["data"].pop("exportDirectory", None)
            defaults["advanced"].pop("backendPort", None)
            self.provider.delay = 0.6
            with ThreadPoolExecutor(2) as pool:
                pending = pool.submit(self.action, r1, "plan", idempotencyKey="same-plan")
                self.wait_call(0)
                changed = json.loads(json.dumps(defaults))
                changed["advanced"]["commentsDefault"] = True
                self.ok("PUT", "/api/settings", json=changed)
                replies = [self.action(r1, "plan", idempotencyKey="same-plan"), pending.result()]
            self.provider.delay = 0
            d1 = self.detail(r1)
            self.check("CF-02", bool(d1["plan"]) and len(self.provider.calls) == 1 and len(d1["modelRuns"]) == 1,
                       statuses=[r[0] for r in replies], callCount=len(self.provider.calls), plan=d1["plan"])
            self.branch("CF-02", "defaults-frozen-before-model-await", all(not op["request"]["comments"] for op in d1["plan"]["operations"]),
                        defaultsChangedDuringCall=True)
            self.ok("PUT", "/api/settings", json=defaults)
        with self.scenario("CF-03"):
            rollback = self.ok("POST", "/_fixture_settings_rollback")
            self.branch("CF-03", "settings-rollback-keeps-result-discovery-root", all(rollback.values()), **rollback)
            with ThreadPoolExecutor(2) as pool:
                list(pool.map(lambda _: self.action(r1, "collect"), range(2)))
            d1, tasks1 = self.collect(r1)
            again, _ = self.collect(r1)
            self.check("CF-03", len(tasks1) == 2 and {t["status"] for t in tasks1} == {"completed", "failed"}
                       and len(self.ok("GET", f"/api/research/{r1}")["ownedTasks"]) == 2 and len(d1["bindings"]) == 8,
                       tasks=tasks1, bindingCount=len(d1["bindings"]))
        with self.scenario("CF-04"):
            versions1 = [b["evidenceVersionId"] for b in d1["bindings"]]
            status, _ = self.action(r1, "bind", evidenceVersionIds=versions1)
            self.check("CF-04", status == 200 and len(self.detail(r1)["bindings"]) == len(versions1) and bool(versions1),
                       bindingCount=len(versions1), replayStatus=status)
            resave = self.ok("POST", f"/_fixture_result_resave/{tasks1[0]['taskId']}")
            self.branch("CF-04", "bound-result-resave", resave["sameAfter"] and all(resave["changedRejected"]), **resave)
        with self.scenario("A-01"):
            r2, _ = self.create("R2")
            self.action(r2, "plan", idempotencyKey="r2-plan")
            d2, tasks2 = self.collect(r2)
            versions2 = [b["evidenceVersionId"] for b in d2["bindings"]]
            count = len(d1["bindings"])
            status, _ = self.action(r1, "bind", evidenceVersionIds=[versions1[0], versions2[0]])
            self.check("A-01", status >= 400 and len(self.detail(r1)["bindings"]) == count,
                       mixedBatchStatus=status, linksBefore=count, linksAfter=len(self.detail(r1)["bindings"]), foreignVersion=versions2[0])
            historical_task, historical_versions = self.ordinary_task()
            left, _ = self.create("Historical left")
            right, _ = self.create("Historical right")
            with ThreadPoolExecutor(2) as pool:
                claims = list(pool.map(lambda run: self.action(run, "bind", evidenceVersionIds=historical_versions), (left, right)))
            self.branch("A-01", "first-historical-binding-race", sorted(s for s, _ in claims) == [200, 409]
                        and sum(len(self.detail(run)["bindings"]) for run in (left, right)) == len(historical_versions),
                        statuses=[s for s, _ in claims], historicalTask=historical_task, versions=historical_versions)
        with self.scenario("EP-01"):
            self.observation_persistence_failure()
        with self.scenario("EP-01-EMPTY"):
            self.empty_observation_persistence_failure()
        with self.scenario("C-01"):
            with sqlite3.connect(self.database) as connection:
                paths = connection.execute("SELECT path FROM result_files WHERE task_id IN (?,?) ORDER BY task_id,id", tuple(t["taskId"] for t in tasks1)).fetchall()
            for index, (raw_path,) in enumerate(paths):
                matches = list(self.data.rglob(Path(raw_path).name))
                if len(matches) != 1:
                    raise AssertionError("fixture source locator does not resolve uniquely within isolated data")
                path = matches[0]
                old = path.read_bytes()
                stamp = path.stat()
                new = old.replace(b"ALPHA", b"DELTA").replace(b"OMEGA", b"GAMMA") if index < 2 else b"{" if index == 3 else None
                if new is None:
                    path.unlink()
                else:
                    path.write_bytes(new)
                    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
                self.source_mutations.append({"datasetIndex": index, "beforeSha256": hashlib.sha256(old).hexdigest(), "afterSha256": sha(path) if path.exists() else None,
                                              "kind": "same-metadata-change" if index < 2 else "truncated" if index == 3 else "missing",
                                              "sameLength": new is not None and len(old) == len(new), "sameMtime": path.exists() and path.stat().st_mtime_ns == stamp.st_mtime_ns})
            self.check("C-01", len(paths) == 4 and all(v["sameLength"] and v["sameMtime"] and v["beforeSha256"] != v["afterSha256"] for v in self.source_mutations[:2]),
                       mutations=self.source_mutations, analysisVerification="checked in CF-05")
        with self.scenario("CF-05"):
            before_calls = len(self.provider.calls)
            statuses = [self.action(r1, "analyze", idempotencyKey="r1-analysis")[0]]
            report1 = self.detail(r1)
            analysis = self.provider.calls[-1]["manifest"]
            text = json.dumps(analysis)
            self.check("CF-05", statuses == [200] and len(self.provider.calls) == before_calls + 1 and bool(report1["report"])
                       and "DELTA" not in text and "GAMMA" not in text and "ALPHA" in text and "OMEGA" in text
                       and self.provider.calls[-1]["toolCount"] == 0,
                       statuses=statuses, records=len(analysis.get("records", [])), toolCount=self.provider.calls[-1]["toolCount"], sourceAUsed="ALPHA" in text)
            observations = [record["observation"]["integrityStatus"] for record in analysis["records"]]
            self.branch("C-01", "historical-A-with-current-observations", all(s != "verified" for s in observations)
                        and "ALPHA" in text and "OMEGA" in text and "DELTA" not in text and "GAMMA" not in text,
                        observations=observations)
        with self.scenario("CF-06"):
            before_calls = len(self.provider.calls)
            before = self.detail(r1)
            self.action(r1, "analyze", idempotencyKey="r1-analysis")
            self.stop()
            self.start()
            after = self.detail(r1)
            run = self.ok("GET", f"/api/research/{r1}")
            self.check("CF-06", before == after and len(self.provider.calls) == before_calls and run["state"] == "completed",
                       stableAssets=before == after, newModelCalls=len(self.provider.calls) - before_calls, state=run["state"])
            self.graph["R1"] = after
        with self.scenario("B-01"):
            records = analysis.get("records", [])
            ids = [r["evidenceVersionId"] for r in records]
            datasets = [r["datasetId"] for r in records]
            self.check("B-01", len(ids) == len(set(ids)) and len(set(datasets)) >= 2 and "ALPHA" in json.dumps(records) and "OMEGA" in json.dumps(records),
                       exactVersionIds=ids, datasetIds=datasets)
            references = self.detail(r1)["report"]["citations"]
            with sqlite3.connect(self.database) as connection:
                exact = [connection.execute("SELECT dataset_id,task_id,content_hash,record_ordinal,platform_record_id FROM evidence_versions WHERE evidence_version_id=?", (c["evidenceVersionId"],)).fetchone() for c in references]
            self.branch("B-01", "citations-match-exact-capture-and-file", len(references) == len(records)
                        and all(row[:3] == (c["datasetId"], c["taskId"], c["contentHash"]) for c, row in zip(references, exact))
                        and all(row[3] == 0 for row in exact) and len({row[4] for row in exact}) == 1,
                        citations=references, ordinals=[r[3] for r in exact])
        with self.scenario("D-02"):
            branches = []
            for scenario in ("invalid-json", "invalid-shape", "unknown-field", "out-of-range", "unknown-platform", "unknown-filter", "unsafe-path", "tools", "truncated", "oversized"):
                target, _ = self.create("Invalid " + scenario)
                self.provider.scenario = scenario
                before = len(self.provider.calls)
                status, body = self.action(target, "plan", idempotencyKey=scenario)
                state = self.detail(target)
                branches.append({"branch": scenario, "httpStatus": status, "planAbsent": state["plan"] is None,
                                 "calls": len(self.provider.calls) - before, "publicResponseSha256": hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()})
            self.provider.scenario = "unknown-citation"
            self.provider.foreign = versions1[0]
            before = len(self.provider.calls)
            status, _ = self.action(r2, "analyze", idempotencyKey="foreign-citation")
            branches.append({"branch": "foreign-citation", "httpStatus": status, "planAbsent": self.detail(r2)["report"] is None, "calls": len(self.provider.calls) - before})
            self.provider.scenario = "valid"
            invalid_analysis, _ = self.create("Invalid analysis branches")
            self.action(invalid_analysis, "plan", idempotencyKey="analysis-fixture-plan")
            self.collect(invalid_analysis)
            for scenario in ("invalid-json", "invalid-shape", "unknown-field", "tools", "truncated", "oversized"):
                self.provider.scenario = scenario
                before = len(self.provider.calls)
                status, _ = self.action(invalid_analysis, "analyze", idempotencyKey="analysis-" + scenario)
                branches.append({"branch": "analysis-" + scenario, "httpStatus": status,
                                 "planAbsent": self.detail(invalid_analysis)["report"] is None, "calls": len(self.provider.calls) - before})
            last_manifest = self.provider.calls[-1]["manifest"]
            self.provider.scenario = "unknown-citation"
            self.provider.foreign = last_manifest["excluded"][0]["evidenceVersionId"]
            before = len(self.provider.calls)
            status, _ = self.action(invalid_analysis, "analyze", idempotencyKey="excluded-citation")
            branches.append({"branch": "excluded-own-citation", "httpStatus": status,
                             "planAbsent": self.detail(invalid_analysis)["report"] is None, "calls": len(self.provider.calls) - before})
            self.provider.scenario = "valid"
            self.check("D-02", all(b["planAbsent"] and b["calls"] == 1 for b in branches), branches=branches)
            before = len(self.provider.calls)
            budget_status, _ = self.action(invalid_analysis, "analyze", idempotencyKey="beyond-frozen-budget")
            self.branch("G-02", "model-budget-enforced", budget_status == 409 and len(self.provider.calls) == before,
                        httpStatus=budget_status, extraCalls=len(self.provider.calls) - before)
        with self.scenario("D-01"):
            target, _ = self.create("Timeout")
            self.provider.delay = 3
            before_calls = len(self.provider.calls)
            status, _ = self.action(target, "plan", idempotencyKey="timeout")
            failed = self.detail(target)
            self.stop()
            self.start()
            self.action(target, "plan", idempotencyKey="timeout")
            replay_count = len(self.provider.calls) - before_calls
            self.provider.delay = 0
            self.action(target, "plan", idempotencyKey="retry")
            retried = self.detail(target)
            self.check("D-01", failed["plan"] is None and replay_count == 1 and retried["plan"] is not None and len(retried["modelRuns"]) == 2,
                       timeoutHttp=status, callCountBeforeExplicitRetry=replay_count,
                       modelRunStatuses=[r["status"] for r in retried["modelRuns"]])
            self.provider.delay = 3
            before = len(self.provider.calls)
            self.action(r2, "analyze", idempotencyKey="analysis-timeout")
            timed_out = self.detail(r2)
            self.stop()
            self.start()
            self.action(r2, "analyze", idempotencyKey="analysis-timeout")
            self.branch("D-01", "analysis-timeout-no-replay", len(self.provider.calls) == before + 1 and timed_out["report"] is None
                        and timed_out["modelRuns"][-1]["status"] == "failed", calls=len(self.provider.calls) - before)
            self.provider.delay = 0
            for purpose, target_run in (("plan", self.create("Killed planning")[0]), ("analyze", r2)):
                self.provider.delay = 3
                before = len(self.provider.calls)
                with ThreadPoolExecutor(1) as pool:
                    pending = pool.submit(self.action, target_run, purpose, idempotencyKey="kill-" + purpose)
                    self.wait_call(before)
                    self.stop(crash=True)
                    try:
                        pending.result()
                    except httpx.HTTPError:
                        pass
                self.provider.delay = 0
                self.start()
                recovered = self.detail(target_run)
                self.action(target_run, purpose, idempotencyKey="kill-" + purpose)
                self.branch("D-01", "killed-after-received-" + purpose, len(self.provider.calls) == before + 1
                            and recovered["modelRuns"][-1]["status"] == "interrupted" and recovered["report"] is None,
                            receivedCalls=len(self.provider.calls) - before, status=recovered["modelRuns"][-1]["status"])
        with self.scenario("F-01"):
            legacy, _ = self.create("Legacy", mode="legacy")
            for _ in range(100):
                old = self.ok("GET", f"/api/research/{legacy}")
                if old["state"] in {"completed", "failed", "partial"}:
                    break
                time.sleep(0.1)
            self.check("F-01", old["mode"] == "legacy" and old["state"] == "completed" and len(old["attempts"]) == 1
                       and self.scalar("SELECT count(*) FROM research_attempts WHERE research_id=?", (r1,)) == 0,
                       legacyResearchId=legacy, mode=old["mode"], state=old["state"], explicitAttempts=0)
            self.provider.delay = 3
            before = len(self.provider.calls)
            cancelled, cancel_payload = self.create("Legacy cancelled", mode="legacy")
            self.wait_call(before)
            cancelled_response = self.ok("POST", f"/api/research/{cancelled}/cancel")
            self.provider.delay = 0
            for _ in range(100):
                cancellation = self.ok("GET", f"/api/research/{cancelled}")
                if cancellation["state"] == "cancelled":
                    break
                time.sleep(0.05)
            replay = self.ok("POST", "/api/research", json=cancel_payload)
            self.branch("F-01", "legacy-cancel-and-idempotency", cancellation["state"] == "cancelled"
                        and replay["researchId"] == cancelled and len(self.provider.calls) == before + 1,
                        state=cancellation["state"], attempts=len(cancellation["attempts"]), repeatedId=replay["researchId"])
            self.provider.delay = 3
            before = len(self.provider.calls)
            interrupted_legacy, _ = self.create("Legacy interrupted", mode="legacy")
            self.wait_call(before)
            self.stop(crash=True)
            self.provider.delay = 0
            self.start()
            recovered_legacy = self.ok("GET", f"/api/research/{interrupted_legacy}")
            calls_before_resume = len(self.provider.calls)
            self.ok("POST", f"/api/research/{interrupted_legacy}/resume")
            for _ in range(150):
                resumed = self.ok("GET", f"/api/research/{interrupted_legacy}")
                if resumed["state"] in {"completed", "failed", "partial"}:
                    break
                time.sleep(0.05)
            self.branch("F-01", "legacy-interrupted-explicit-resume", recovered_legacy["state"] == "paused"
                        and calls_before_resume == before + 1 and resumed["state"] == "completed" and len(resumed["attempts"]) == 2,
                        recoveredState=recovered_legacy["state"], finalState=resumed["state"], attempts=len(resumed["attempts"]))
        with self.scenario("G-02"):
            self.provider.scenario = "valid"
            self.provider.delay = 0.6
            before = len(self.provider.calls)
            with ThreadPoolExecutor(1) as pool:
                pending = pool.submit(self.action, r2, "analyze", idempotencyKey="r2-valid-analysis")
                self.wait_call(before)
                concurrent_status, _ = self.action(r2, "analyze", idempotencyKey="r2-valid-analysis")
                bind_status, _ = self.action(r2, "bind", evidenceVersionIds=versions2)
                clear_status, _ = self.request("POST", "/api/data/clear")
                pending.result()
            self.provider.delay = 0
            d2 = self.detail(r2)
            self.graph["R2"] = d2
            status, _ = self.action(r2, "bind", evidenceVersionIds=versions2)
            text = json.dumps(d2["report"])
            self.check("G-02", d2["report"] is not None and status >= 400 and "limitations" in text,
                       bindingFrozenHttp=status, limitationsPresent="limitations" in text)
            manifest = self.provider.calls[-1]["manifest"]
            reasons = {x["reason"] for x in manifest["excluded"]}
            self.branch("G-02", "analysis-race-binding-freeze-and-local-range", len(self.provider.calls) == before + 1 and bind_status == 409
                        and {"OUTSIDE_TIME_RANGE", "PUBLICATION_TIME_UNKNOWN"} <= reasons,
                        concurrentAnalyzeHttp=concurrent_status, concurrentBindHttp=bind_status, excludedReasons=sorted(reasons), calls=len(self.provider.calls) - before)
            self.branch("G-01", "cleanup-while-model-active", clear_status == 409, httpStatus=clear_status)
        with self.scenario("E-01"):
            before = {r: self.detail(r) for r in (r1, r2)}
            calls = len(self.provider.calls)
            self.stop()
            self.start()
            after = {r: self.detail(r) for r in (r1, r2)}
            self.check("E-01", before == after and calls == len(self.provider.calls), stableAssets=before == after,
                       callsBefore=calls, callsAfter=len(self.provider.calls), processIds=[p["pid"] for p in self.processes])
        with self.scenario("E-01-WINDOWS"):
            target, _ = self.create("Pending window")
            self.action(target, "plan", idempotencyKey="pending-plan")
            self.set_control(pauseBeforeTaskStart=True)
            self.action(target, "collect")
            pending = self.ok("GET", f"/api/research/{target}")["ownedTasks"]
            self.stop()
            self.start()
            after_restart = self.ok("GET", f"/api/research/{target}")["ownedTasks"]
            self.set_control(taskDelay=3)
            self.action(target, "collect")
            for _ in range(100):
                active = self.ok("GET", f"/api/research/{target}")["ownedTasks"]
                if any(t["status"] == "running" for t in active):
                    break
                time.sleep(0.05)
            clear_status, _ = self.request("POST", "/api/data/clear")
            analyze_status, _ = self.action(target, "analyze", idempotencyKey="capture-incomplete")
            self.stop(crash=True)
            self.set_control(taskDelay=0.1)
            launches_before = (self.temporary / "launches.jsonl").read_text(encoding="utf-8").splitlines()
            self.start()
            time.sleep(0.3)
            launches_after = (self.temporary / "launches.jsonl").read_text(encoding="utf-8").splitlines()
            interrupted = self.ok("GET", f"/api/research/{target}")["ownedTasks"]
            terminal, final_tasks = self.collect(target)
            former_active = {t["taskId"] for t in active if t["status"] == "running"}
            self.branch("E-01", "pending-resume-and-active-no-replay", len(pending) == 1 and pending == after_restart
                        and all(t["status"] == "failed" for t in final_tasks if t["taskId"] in former_active)
                        and len(final_tasks) == 2, pending=pending, afterRestart=after_restart, afterCrash=interrupted, final=final_tasks)
            before_unknown = [json.loads(row) for row in launches_before if json.loads(row)["taskId"] in former_active]
            after_unknown = [json.loads(row) for row in launches_after if json.loads(row)["taskId"] in former_active]
            self.branch("E-01", "startup-does-not-replay-unknown-crawls", before_unknown == after_unknown,
                        unknownLaunchesBefore=before_unknown, unknownLaunchesAfter=after_unknown,
                        knownQueuedMayContinue=True, totalLaunchesBefore=len(launches_before), totalLaunchesAfter=len(launches_after))
            self.branch("E-01", "capture-window-blocks-analysis", analyze_status == 409, httpStatus=analyze_status)
            self.branch("G-01", "cleanup-while-collection-active", clear_status == 409, httpStatus=clear_status)
            cancelling, _ = self.create("Persisted cancellation window")
            self.action(cancelling, "plan", idempotencyKey="cancel-plan")
            self.set_control(taskDelay=3)
            self.action(cancelling, "collect")
            for _ in range(100):
                cancel_tasks = self.ok("GET", f"/api/research/{cancelling}")["ownedTasks"]
                if len(cancel_tasks) == 2 and any(task["status"] == "running" for task in cancel_tasks):
                    break
                time.sleep(0.05)
            self.stop(crash=True)
            with sqlite3.connect(self.database) as connection:
                connection.execute("UPDATE research_runs SET state='cancelling',stop_reason='CANCELLED_BY_USER',resumable=0 WHERE id=?", (cancelling,))
            prior_launches = (self.temporary / "launches.jsonl").read_text(encoding="utf-8").splitlines()
            self.set_control(taskDelay=0.1)
            self.start()
            cancelled_run = self.ok("GET", f"/api/research/{cancelling}")
            after_launches = (self.temporary / "launches.jsonl").read_text(encoding="utf-8").splitlines()
            self.branch("E-01", "persisted-cancellation-stops-queued-children", cancelled_run["state"] == "cancelled"
                        and all(t["status"] in {"cancelled", "failed"} for t in cancelled_run["ownedTasks"]) and prior_launches == after_launches,
                        state=cancelled_run["state"], tasks=cancelled_run["ownedTasks"], extraLaunches=len(after_launches)-len(prior_launches))
        if self.ui:
            with self.scenario("G-03"):
                self.ui_flow(r1, r2)
        with self.scenario("AUTHENTICATION"):
            public_url = str(self.client.base_url).rstrip("/") + f"/api/research/{r1}/kernel"
            responses = [httpx.get(public_url, trust_env=False), httpx.get(public_url, headers={"Authorization": "Bearer incorrect-fixture-token"}, trust_env=False)]
            protected = all(response.status_code == 401 and "ALPHA" not in response.text and "R1 seasonal report" not in response.text for response in responses)
            self.check("AUTHENTICATION", protected, httpStatuses=[r.status_code for r in responses])
            self.branch("G-03", "reports-require-local-token", protected, httpStatuses=[r.status_code for r in responses])
        with self.scenario("G-01"):
            migration = subprocess.run([sys.executable, str(ROOT / "scripts/kernel_e2e_fixture.py"), "--migration-check", str(self.artifact / "migration")],
                                       cwd=ROOT, capture_output=True, text=True, timeout=30, check=True)
            migration_result = json.loads(migration.stdout)
            (self.artifact / "migration.json").write_text(json.dumps(migration_result, indent=2), encoding="utf-8")
            race_target, _ = self.create("Cleanup admission race")
            self.set_control(clearDelay=0.6)
            calls_before = len(self.provider.calls)
            with ThreadPoolExecutor(2) as pool:
                clearing = pool.submit(self.request, "POST", "/api/data/clear")
                for _ in range(100):
                    if (self.temporary / "clear-entered.json").exists():
                        break
                    time.sleep(0.01)
                racing = pool.submit(self.action, race_target, "plan", idempotencyKey="during-cleanup")
                clear_status, clear_response = clearing.result()
                race_status, _ = racing.result()
            self.branch("G-01", "cleanup-admission-window", race_status in {404, 409} and len(self.provider.calls) == calls_before,
                        clearHttp=clear_status, racingActionHttp=race_status, newModelCalls=len(self.provider.calls)-calls_before)
            with sqlite3.connect(self.database) as connection:
                violations = connection.execute("PRAGMA foreign_key_check").fetchall()
                version = connection.execute("PRAGMA user_version").fetchone()[0]
                remaining = {table: connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                             for table in ("research_runs", "research_reports", "research_plans", "model_runs", "research_evidence_bindings", "crawler_tasks", "result_files", "evidence_versions")}
            self.check("G-01", not violations and version == 16 and migration_result["passed"] and clear_status == 200 and not any(remaining.values()),
                       schemaVersion=version, foreignKeyViolations=violations, migration=migration_result, clearHttp=clear_status, clearResponse=clear_response, remainingRows=remaining)
        self.stop()
        surfaces = json.dumps({"trace": self.trace, "graph": self.graph}).encode()
        persisted = b"".join(path.read_bytes() for path in self.artifact.glob("*.log")) + self.database.read_bytes()
        leaks = [name for name, value in (("api-token", self.token), ("hidden-reasoning", self.provider.canary)) if value.encode() in surfaces or value.encode() in persisted]
        self.cases["SECURITY"] = {"status": "FAIL" if leaks else "PASS", "leaks": leaks}
        for parent, branches in self.branches.items():
            self.cases[parent]["branches"] = branches
            if any(branch["status"] != "PASS" for branch in branches.values()):
                self.cases[parent]["status"] = "FAIL"

    def ui_flow(self, r1, r2):
        from playwright.sync_api import sync_playwright
        log = (self.artifact / "vite.log").open("w", encoding="utf-8")
        vite = subprocess.Popen(["node", str(ROOT / "desktop/node_modules/vite/bin/vite.js"), "--host", "127.0.0.1", "--port", str(self.ui_port)],
                                cwd=ROOT / "desktop", env={**os.environ, "VITE_API_MODE": "real"}, stdout=log, stderr=subprocess.STDOUT)
        try:
            origin = f"http://127.0.0.1:{self.ui_port}"
            for _ in range(100):
                try:
                    if httpx.get(origin, trust_env=False).status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(0.1)
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                context = browser.new_context(viewport={"width": 1440, "height": 1100})
                snapshot = {"status": "ready", "baseUrl": f"http://127.0.0.1:{self.port}", "token": self.token, "diagnostics": []}
                context.add_init_script("window.isTauri = true; window.__TAURI_INTERNALS__ = {invoke: async () => (" + json.dumps(snapshot) + ")};")
                page = context.new_page()
                try:
                    for research, title in ((r1, "R1 seasonal report"), (r2, "R2 seasonal report")):
                        page.goto(origin + "/#/research?research=" + research)
                        page.get_by_label("报告正文").filter(has_text=title).wait_for(timeout=30000)
                    for research in (r1, r2, r1, r2):
                        # R1/R2 can fall outside the most-recent page after fault cases;
                        # use the product's explicit history ID loader.
                        page.get_by_label("Research ID", exact=True).fill(research)
                        page.get_by_role("button", name="加载 Research", exact=True).click()
                    page.get_by_label("报告正文").filter(has_text="R2 seasonal report").wait_for(timeout=30000)
                    if "R1 seasonal report" in page.get_by_label("报告正文").inner_text():
                        raise AssertionError("stale report survives rapid research switching")
                    self.stop()
                    self.start()
                    page.reload()
                    page.get_by_label("报告正文").filter(has_text="R2 seasonal report").wait_for(timeout=30000)
                    for citation in self.graph["R2"]["report"]["citations"]:
                        if citation["evidenceVersionId"] not in page.get_by_label("报告正文").inner_text():
                            raise AssertionError("exact citation missing after browser/backend reload")
                    page.screenshot(path=str(self.artifact / "research-ui-after-restart.png"), full_page=True)
                    page.get_by_label("报告正文").screenshot(path=str(self.artifact / "research-report-after-restart.png"))
                    self.check("G-03", True, selectedResearch=r2, screenshot="research-ui-after-restart.png",
                               reportScreenshot="research-report-after-restart.png", backendRestart=True)
                except Exception:
                    page.screenshot(path=str(self.artifact / "research-ui-failure.png"), full_page=True)
                    (self.artifact / "research-ui-failure.txt").write_text(page.locator("body").inner_text(), encoding="utf-8")
                    raise
                finally:
                    context.close()
                    browser.close()
        finally:
            kill_tree(vite)
            log.close()

    def artifacts(self):
        if self.database.exists():
            shutil.copyfile(self.database, self.artifact / "fixture.db")
        if (self.temporary / "launches.jsonl").exists():
            shutil.copyfile(self.temporary / "launches.jsonl", self.artifact / "crawler-launches.jsonl")
        for filename, content in (("http-trace.json", self.trace), ("relation-manifest.json", self.graph), ("provider-calls.json", self.provider.calls), ("source-mutations.json", self.source_mutations)):
            (self.artifact / filename).write_text(json.dumps(content, indent=2, ensure_ascii=False), encoding="utf-8")
        verdict = {"command": [".venv/Scripts/python.exe", "scripts/kernel_e2e.py",
                               *(["--startup-recovery"] if self.startup_recovery else ["--ui"] if self.ui else [])],
                   "sourceSha256": {str(p.relative_to(ROOT)).replace("\\", "/"): sha(p) for folder in ("backend", "scripts") for p in (ROOT / folder).glob("*.py")},
                   "matrixSha256": sha(ROOT / "docs/RESEARCH_MVP_ACCEPTANCE_MATRIX.md"), "databaseSha256": sha(self.database) if self.database.exists() else None,
                   "cases": self.cases, "processes": self.processes, "scope": "Real OS backend, HTTP, SQLite, actual model adapter with controlled HTTP responses, crawler subprocess fixture; UI when --ui. Not live platform/provider/installer proof."}
        if self.startup_recovery:
            verdict["matrixSha256"] = sha(ROOT / "scripts/PHASE3_P1_FAILURE_MATRIX.md")
            shutil.copyfile(ROOT / "scripts/PHASE3_P1_FAILURE_MATRIX.md", self.artifact / "failure-matrix.md")
            verdict["scope"] = "Real OS startup, HTTP and SQLite with a controlled HTTP model; offline isolated seeds, two restarts, no report or crawler actions."
        (self.artifact / "verdict.json").write_text(json.dumps(verdict, indent=2), encoding="utf-8")
        (self.artifact / "sha256.json").write_text(json.dumps({p.relative_to(self.artifact).as_posix(): sha(p) for p in self.artifact.rglob("*") if p.is_file() and p.name != "sha256.json"}, indent=2), encoding="utf-8")


def run(ui=False, startup_recovery=False):
    artifact = ROOT / "data/research-mvp-e2e" / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid4().hex[:8])
    artifact.mkdir(parents=True)
    provider = Provider()
    with tempfile.TemporaryDirectory(prefix="kernel-e2e-", ignore_cleanup_errors=True) as name:
        acceptance = Acceptance(artifact, Path(name), provider, ui, startup_recovery=startup_recovery)
        try:
            if startup_recovery:
                acceptance.execute_startup_recovery()
            else:
                acceptance.execute()
        except Exception as exc:
            acceptance.cases["HARNESS"] = {"status": "FAIL", "error": type(exc).__name__, "message": str(exc)[:1200]}
        finally:
            acceptance.stop()
            provider.close()
            acceptance.artifacts()
            acceptance.client.close()
    print(json.dumps({"artifact": str(artifact), "cases": acceptance.cases}, ensure_ascii=False))
    return int(any(c["status"] != "PASS" if startup_recovery else c["status"] == "FAIL" for c in acceptance.cases.values()))
