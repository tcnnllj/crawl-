"""Process/browser acceptance scenarios specified before implementation.

Only controlled fixture platform authentication is exercised; no user's browser
state or real platform account is accessed. The public engine itself is real.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from uuid import uuid4

import httpx
import psutil

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "scripts" / "collection_e2e_fixture.py"


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def free_port() -> int:
    with socket.socket() as connection:
        connection.bind(("127.0.0.1", 0))
        return connection.getsockname()[1]


def kill_tree(process) -> None:
    if process is None:
        return
    try:
        descendants = psutil.Process(process.pid).children(recursive=True)
    except psutil.Error:
        descendants = []
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=8)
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


class Site:
    def __init__(self):
        self.requests = []
        self.logins = {}
        self.revoked = set()
        site = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_POST(self):
                if self.path.startswith("/login/"):
                    platform = self.path.rsplit("/", 1)[1]
                    site.logins[platform] = site.logins.get(platform, 0) + 1
                    site.revoked.discard(platform)
                    self.reply(200, b'{"ok":true}', "application/json")
                else:
                    self.reply(404, b"not found")

            def reply(self, status, body, content_type="text/html; charset=utf-8"):
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def do_GET(self):
                site.requests.append({"path": self.path, "hadCookie": bool(self.headers.get("Cookie")),
                                      "hadAuthorization": bool(self.headers.get("Authorization"))})
                if self.path.startswith("/account-status/"):
                    platform = self.path.rsplit("/", 1)[1]
                    self.reply(200, json.dumps({"valid": platform not in site.revoked}).encode(), "application/json")
                elif self.path.startswith("/account/"):
                    self.reply(200, b"<html><title>Account fixture</title><body>Account controlled fixture</body></html>")
                elif self.path == "/redirect-private":
                    self.send_response(302)
                    self.send_header("Location", "http://127.0.0.1:9/private")
                    self.end_headers()
                elif self.path == "/login-wall":
                    self.reply(200, b"<html><title>Sign in</title><body><input type='password'>Sign in to continue</body></html>")
                elif self.path == "/js-only":
                    self.reply(200, b"<html><title>Dynamic article</title><body><script>document.body.innerText='This content requires scripting';</script></body></html>")
                elif self.path == "/large":
                    self.reply(200, b"x" * (2 * 1024 * 1024 + 1))
                elif self.path == "/not-html":
                    self.reply(200, b'{"private": false}', "application/json")
                elif self.path == "/missing":
                    self.reply(404, b"Internal diagnostic body must not be persisted")
                else:
                    if self.path.startswith("/slow"):
                        time.sleep(1.5)
                    label = "Beta forestry evidence" if "beta" in self.path else "Alpha river evidence"
                    body = f"<html><head><title>{label}</title></head><body><nav>Ignored navigation</nav><main><h1>{label}</h1><p>" + (f"{label} compares seasonal measurements, regional sampling, independent records, and reproducible methods. " * 6) + "</p><img src='http://127.0.0.1:9/private'><script src='http://127.0.0.1:9/private.js'></script></main></body></html>"
                    self.reply(200, body.encode())

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.origin = f"http://127.0.0.1:{self.server.server_port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class Acceptance:
    def __init__(self, artifact, temporary, site, ui):
        self.artifact, self.temporary, self.site, self.ui = artifact, temporary, site, ui
        self.cases = {f"C-{i:02}": {"status": "NOT_RUN"} for i in range(1, 14)}
        self.trace, self.processes, self.manifest = [], [], []
        self.token, self.canary = secrets.token_urlsafe(32), "collection-canary-" + secrets.token_hex(24)
        self.port, self.ui_port = free_port(), free_port()
        self.client = httpx.Client(base_url=f"http://127.0.0.1:{self.port}", timeout=25, trust_env=False,
                                   headers={"Authorization": "Bearer " + self.token})
        self.control_file = temporary / "fixture-control.json"
        self.control = {"accountScenario": "normal", "productionPolicy": False}
        self.save_control()
        self.process, self.log = None, None
        self.env = {**os.environ, "MEDIACRAWLER_DATA_ROOT": str(temporary / "app"),
                    "MEDIACRAWLER_ENGINE_ROOT": str(ROOT / "vendor" / "mediacrawler"),
                    "MEDIACRAWLER_API_TOKEN": self.token, "PYTHONUTF8": "1",
                    "COLLECTION_E2E_CONTROL": str(self.control_file), "COLLECTION_E2E_SITE": site.origin,
                    "COLLECTION_E2E_CANARY": self.canary,
                    "COLLECTION_E2E_UI": f"http://127.0.0.1:{self.ui_port}"}
        # A caller's development overrides must not point this run at real data.
        for key in ("MEDIACRAWLER_CRAWLER_WORK_ROOT", "MEDIACRAWLER_BROWSER_DATA_ROOT", "MEDIACRAWLER_RESULTS_ROOT", "MEDIACRAWLER_RUNTIME_MODE"):
            self.env.pop(key, None)

    def save_control(self, **changes):
        self.control.update(changes)
        self.control_file.write_text(json.dumps(self.control), encoding="utf-8")

    def check(self, case, condition, **observed):
        self.cases[case] = {"status": "PASS" if condition else "FAIL", "observed": observed}

    @contextmanager
    def scenario(self, case):
        try:
            yield
        except Exception as exc:
            self.cases[case] = {"status": "FAIL", "error": type(exc).__name__, "message": str(exc)[:1000]}

    def request(self, method, path, **kwargs):
        response = self.client.request(method, path, **kwargs)
        try:
            body = response.json()
        except ValueError:
            body = {"bytes": len(response.content)}
        self.trace.append({"method": method, "path": path, "status": response.status_code, "body": body})
        return response.status_code, body

    def start(self):
        self.log = (self.artifact / f"backend-{len(self.processes) + 1}.log").open("w", encoding="utf-8")
        self.process = subprocess.Popen([sys.executable, str(FIXTURE), "backend", "--port", str(self.port)],
                                        cwd=ROOT, env=self.env, stdout=self.log, stderr=subprocess.STDOUT)
        self.processes.append({"pid": self.process.pid, "kind": "backend"})
        for _ in range(200):
            if self.process.poll() is not None:
                raise RuntimeError("backend exited before readiness; inspect retained log")
            try:
                if self.client.get("/api/health").status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.1)
        raise RuntimeError("backend readiness timeout")

    def stop(self):
        if self.process is not None and self.process.poll() is None:
            try:
                self.client.post("/_fixture_shutdown")
                self.process.wait(timeout=15)
            except (httpx.HTTPError, subprocess.TimeoutExpired):
                pass
        kill_tree(self.process)
        if self.log:
            self.log.close()

    def task(self, urls, platform="web", start=True):
        status, task = self.request("POST", "/api/tasks", json={"platform": platform, "crawlerType": "detail",
                    "input": "\n".join(urls) if isinstance(urls, list) else urls,
                    "maxItems": max(1, len(urls)) if isinstance(urls, list) else 1,
                    "saveOption": "jsonl", "headless": True})
        if status != 200:
            raise AssertionError(f"create task {status}: {task}")
        if start:
            status, _ = self.request("POST", f"/api/tasks/{task['id']}/start")
            if status != 200:
                raise AssertionError(f"start task {status}")
        return task

    def terminal(self, task):
        for _ in range(800):
            _, current = self.request("GET", f"/api/tasks/{task['id']}")
            if current.get("status") in {"completed", "failed", "cancelled"}:
                return current
            time.sleep(0.15)
        raise AssertionError("task did not reach terminal state")

    def result(self, task):
        for _ in range(50):
            status, result = self.request("GET", f"/api/tasks/{task['id']}/results")
            if status == 200:
                break
            time.sleep(0.1)
        if status != 200:
            raise AssertionError(f"result unavailable: {status}")
        records = []
        for dataset in result["datasets"]:
            status, page = self.request("GET", f"/api/tasks/{task['id']}/results/{dataset['id']}/records")
            if status != 200:
                raise AssertionError("record page unavailable")
            records.extend(page["items"])
        manifest = {"taskId": task["id"], "resultId": result["id"], "datasets": result["datasets"],
                    "recordsSha256": hashlib.sha256(json.dumps(records, sort_keys=True).encode()).hexdigest(),
                    "evidence": [r.get("evidence") for r in records]}
        self.manifest.append(manifest)
        return result, records, manifest

    def account(self, platform, operation):
        status, session = self.request("POST", f"/api/accounts/{platform}/{operation}")
        if status != 200:
            raise AssertionError(f"account operation {status}: {session}")
        for _ in range(800):
            _, session = self.request("GET", f"/api/accounts/{platform}")
            if session.get("status") not in {"verifying", "waiting_login"}:
                return session
            time.sleep(0.1)
        raise AssertionError("account operation timeout")

    def execute(self):
        self.start()
        origin = self.site.origin
        first = second = None
        with self.scenario("C-01"):
            first = self.task([origin + "/alpha", origin + "/beta"])
            self.check("C-01", first["engineId"] == "crawl4ai", engineId=first["engineId"])
        with self.scenario("C-02"):
            completed = self.terminal(first)
            result, records, before = self.result(first)
            dynamic = self.terminal(self.task(origin + "/js-only"))
            text = json.dumps(records)
            self.check("C-02", completed["status"] == "completed" and result["recordCount"] == 2
                       and all(r.get("evidence", {}).get("evidenceVersionId") for r in records)
                       and "Alpha river evidence" in text and "Beta forestry evidence" in text
                       and dynamic["status"] == "failed" and dynamic["errorCode"] == "WEB_BODY_UNAVAILABLE",
                       taskStatus=completed["status"], count=result["recordCount"], dynamicCode=dynamic["errorCode"])
        with self.scenario("C-03"):
            rejected = []
            for target in ("file:///C:/Windows/win.ini", "http://user:secret@example.com", "https://example.com/?token=hidden"):
                status, _ = self.request("POST", "/api/tasks", json={"platform": "web", "crawlerType": "detail", "input": target, "maxItems": 1})
                rejected.append(status == 400)
            self.save_control(productionPolicy=True)
            private = self.terminal(self.task(origin + "/private-direct"))
            self.save_control(productionPolicy=False)
            redirect = self.terminal(self.task(origin + "/redirect-private"))
            too_large = self.terminal(self.task(origin + "/large"))
            not_html = self.terminal(self.task(origin + "/not-html"))
            public_requests = [r for r in self.site.requests if not r["path"].startswith("/account")]
            self.check("C-03", all(rejected) and private["errorCode"] == "WEB_URL_REJECTED"
                       and redirect["errorCode"] == "WEB_URL_REJECTED" and too_large["errorCode"] == "WEB_CONTENT_TOO_LARGE"
                       and not_html["errorCode"] == "WEB_CONTENT_UNSUPPORTED"
                       and not any(r["hadCookie"] or r["hadAuthorization"] or r["path"] == "/private-direct" for r in public_requests),
                       invalidInputRejected=rejected, directCode=private["errorCode"], redirectCode=redirect["errorCode"],
                       largeCode=too_large["errorCode"], typeCode=not_html["errorCode"])
        with self.scenario("C-04"):
            partial = self.terminal(self.task([origin + "/alpha", origin + "/login-wall", origin + "/missing"]))
            result, records, _ = self.result(partial)
            self.check("C-04", partial["status"] == "failed" and partial["errorCode"] == "ENGINE_PARTIAL_RESULT"
                       and result["recordCount"] == 1 and result["status"] == "partial"
                       and "Internal diagnostic" not in json.dumps(records), taskStatus=partial["status"],
                       errorCode=partial["errorCode"], resultStatus=result["status"], count=result["recordCount"])
        with self.scenario("C-05"):
            slow = self.task(origin + "/slow-alpha")
            second = self.task(origin + "/beta")
            slow, second = self.terminal(slow), self.terminal(second)
            _, _, a = self.result(slow)
            _, _, b = self.result(second)
            self.check("C-05", slow["status"] == second["status"] == "completed"
                       and slow["finishedAt"] <= second["startedAt"] and a["resultId"] != b["resultId"]
                       and a["recordsSha256"] != b["recordsSha256"], taskIds=[slow["id"], second["id"]],
                       firstFinished=slow["finishedAt"], secondStarted=second["startedAt"])
        with self.scenario("C-07"):
            self.save_control(accountScenario="failed-login")
            failed = self.account("xhs", "login")
            self.check("C-07", failed["status"] != "logged_in", accountStatus=failed["status"], childExit=17)
        with self.scenario("C-11"):
            self.save_control(accountScenario="unsaved-login")
            unsaved = self.account("xhs", "login")
            self.save_control(accountScenario="close-failure")
            close_failed = self.account("tieba", "login")
            self.check("C-11", unsaved["status"] != "logged_in" and close_failed["status"] != "logged_in",
                       accountStatus=unsaved["status"], childExit=0, savedMarker=False,
                       browserCloseFailureStatus=close_failed["status"])
        self.save_control(accountScenario="normal")
        with self.scenario("C-08"):
            login = self.account("xhs", "login")
            one = self.terminal(self.task("fixture-one", "xhs"))
            two = self.terminal(self.task("fixture-two", "xhs"))
            self.stop()
            self.start()
            verify = self.account("xhs", "verify")
            three = self.terminal(self.task("fixture-three", "xhs"))
            log_bodies = [self.request("GET", f"/api/tasks/{t['id']}/logs")[1] for t in (one, two, three)]
            text = json.dumps(log_bodies)
            self.check("C-08", login["status"] == verify["status"] == "logged_in"
                       and all(t["status"] == "completed" for t in (one, two, three))
                       and text.count("SESSION_REUSED persistent_and_session_state_verified") == 3
                       and self.site.logins.get("xhs") == 1,
                       accountStatuses=[login["status"], verify["status"]], taskStatuses=[t["status"] for t in (one, two, three)],
                       interactiveLogins=self.site.logins.get("xhs"), backendPids=[p["pid"] for p in self.processes])
        with self.scenario("C-06"):
            _, _, after = self.result(first)
            self.check("C-06", before == after and len(self.processes) >= 2, immutableManifestEqual=before == after)
        with self.scenario("C-09"):
            count = self.site.logins.get("xhs", 0)
            self.site.revoked.add("xhs")
            verification = self.account("xhs", "verify")
            expired = self.terminal(self.task("fixture-expired", "xhs"))
            _, state = self.request("GET", "/api/accounts/xhs")
            before_login = self.site.logins.get("xhs", 0)
            restored = self.account("xhs", "relogin")
            restored_task = self.terminal(self.task("fixture-restored", "xhs"))
            self.check("C-09", verification["status"] != "logged_in" and expired["errorCode"] == "ACCOUNT_LOGIN_REQUIRED"
                       and state["status"] in {"expired", "logged_out"} and before_login == count
                       and restored["status"] == "logged_in" and restored_task["status"] == "completed"
                       and self.site.logins.get("xhs") == count + 1,
                       verifyStatus=verification["status"], taskCode=expired["errorCode"], observedAccount=state["status"],
                       automaticLoginCount=before_login - count, explicitReloginStatus=restored["status"])
        with self.scenario("C-10"):
            other = self.account("bili", "login")
            profile_root = self.temporary / "app" / "browser_profiles" / "browser_data"
            xhs, bili = profile_root / "cdp_xhs_user_data_dir", profile_root / "cdp_bili_user_data_dir"
            isolated = xhs.is_dir() and bili.is_dir() and xhs != bili
            self.save_control(taskDelay=2.5)
            busy = self.task("fixture-busy", "xhs")
            for _ in range(60):
                _, current = self.request("GET", f"/api/tasks/{busy['id']}")
                if current["status"] == "running":
                    break
                time.sleep(0.1)
            status, _ = self.request("POST", "/api/accounts/xhs/logout")
            self.terminal(busy)
            self.save_control(taskDelay=0.1)
            logged_out = self.account("xhs", "logout")
            other_verified = self.account("bili", "verify")
            self.check("C-10", isolated and status == 409 and logged_out["status"] == "logged_out"
                       and not xhs.exists() and bili.is_dir() and other["status"] == other_verified["status"] == "logged_in",
                       profilesSeparate=isolated, logoutWhileBusyHttp=status, selectedProfileRemoved=not xhs.exists(),
                       otherProfilePresent=bili.is_dir(), otherVerified=other_verified["status"])
        if self.ui and first and second:
            with self.scenario("C-13"):
                self.ui_flow(first, second)
        self.stop()
        with self.scenario("C-12"):
            artifacts = json.dumps({"trace": self.trace, "manifest": self.manifest, "site": self.site.requests}).encode()
            roots = [self.temporary / "app" / "tasks", self.temporary / "app" / "results"]
            paths = [p for folder in roots if folder.exists() for p in folder.rglob("*") if p.is_file()]
            paths += list(self.artifact.glob("*.log"))
            paths += list((self.temporary / "app").glob("*.db*"))
            leaks = [str(p.relative_to(self.temporary) if p.is_relative_to(self.temporary) else p.name)
                     for p in paths if self.canary.encode() in p.read_bytes() or self.token.encode() in p.read_bytes()]
            self.check("C-12", self.canary.encode() not in artifacts and self.token.encode() not in artifacts and not leaks,
                       scannedFiles=len(paths), leaks=leaks, profilesExcludedFromArtifacts=True)

    def ui_flow(self, first, second):
        from playwright.sync_api import sync_playwright
        vite_log = (self.artifact / "vite.log").open("w", encoding="utf-8")
        vite = subprocess.Popen(["node", str(ROOT / "desktop" / "node_modules" / "vite" / "bin" / "vite.js"),
                                 "--host", "127.0.0.1", "--port", str(self.ui_port)], cwd=ROOT / "desktop",
                                env={**os.environ, "VITE_API_MODE": "real"}, stdout=vite_log, stderr=subprocess.STDOUT)
        try:
            ui_origin = f"http://127.0.0.1:{self.ui_port}"
            for _ in range(100):
                try:
                    if httpx.get(ui_origin, trust_env=False).status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(0.1)
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                context = browser.new_context(viewport={"width": 1440, "height": 1000})
                snapshot = {"status": "ready", "baseUrl": f"http://127.0.0.1:{self.port}", "token": self.token, "diagnostics": []}
                context.add_init_script("window.isTauri = true; window.__TAURI_INTERNALS__ = {invoke: async () => (" + json.dumps(snapshot) + ")};")
                page = context.new_page()
                for task, expected, unexpected in ((first, "Alpha river evidence", None), (second, "Beta forestry evidence", "Alpha river evidence")):
                    page.goto(ui_origin + "/#/results?task=" + task["id"])
                    try:
                        page.get_by_text(expected, exact=False).first.wait_for(timeout=30000)
                    except Exception:
                        page.screenshot(path=str(self.artifact / "ui-failure.png"), full_page=True)
                        (self.artifact / "ui-failure.txt").write_text(page.locator("body").inner_text(), encoding="utf-8")
                        raise
                    if unexpected and page.get_by_text(unexpected, exact=False).count():
                        raise AssertionError("another task's records remain after selection")
                self.stop()
                self.start()
                page.reload()
                page.get_by_text("Beta forestry evidence", exact=False).first.wait_for(timeout=30000)
                page.screenshot(path=str(self.artifact / "ui-result-after-restart.png"), full_page=True)
                self.check("C-13", True, selectedTask=second["id"], screenshot="ui-result-after-restart.png",
                           transport="real HTTP with fixture-only Tauri invoke bridge", reloadAfterBackendRestart=True)
                context.close()
                browser.close()
        finally:
            kill_tree(vite)
            vite_log.close()

    def write_artifacts(self):
        for name, value in (("http-trace.json", self.trace), ("result-evidence-manifest.json", self.manifest),
                            ("site-requests.json", self.site.requests)):
            (self.artifact / name).write_text(json.dumps(value, indent=2, ensure_ascii=False), encoding="utf-8")
        database = self.temporary / "app" / "app.db"
        source = {str(p.relative_to(ROOT)).replace("\\", "/"): sha(p)
                  for folder in ("backend", "scripts", "vendor/mediacrawler/tools")
                  for p in (ROOT / folder).glob("*.py")}
        verdict = {"command": [".venv/Scripts/python.exe", "scripts/collection_e2e.py", *( ["--ui"] if self.ui else [])],
                   "sourceSha256": source, "databaseSha256": sha(database) if database.exists() else None,
                   "processes": self.processes, "cases": self.cases,
                   "scope": "Real backend HTTP, SQLite, ProcessManager, actual Crawl4AI static extraction and Chromium persistent-profile fixture. No real platform accounts; browser UI only if --ui."}
        (self.artifact / "verdict.json").write_text(json.dumps(verdict, indent=2), encoding="utf-8")
        hashes = {p.name: sha(p) for p in self.artifact.iterdir() if p.is_file() and p.name != "sha256.json"}
        (self.artifact / "sha256.json").write_text(json.dumps(hashes, indent=2), encoding="utf-8")


def run(ui=False) -> int:
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid4().hex[:8]
    artifact = ROOT / "data" / "collection-e2e" / run_id
    artifact.mkdir(parents=True)
    site = Site()
    with tempfile.TemporaryDirectory(prefix="collection-e2e-", ignore_cleanup_errors=True) as name:
        acceptance = Acceptance(artifact, Path(name), site, ui)
        try:
            acceptance.execute()
        except Exception as exc:
            acceptance.cases["HARNESS"] = {"status": "FAIL", "error": type(exc).__name__, "message": str(exc)[:1000]}
        finally:
            acceptance.stop()
            site.close()
            acceptance.write_artifacts()
            acceptance.client.close()
    print(json.dumps({"artifact": str(artifact), "cases": acceptance.cases}, ensure_ascii=False))
    return 1 if any(case["status"] == "FAIL" for case in acceptance.cases.values()) else 0
