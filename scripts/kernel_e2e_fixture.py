"""Isolated OS-process fixture for the Research Kernel HTTP acceptance suite."""
from __future__ import annotations

import argparse
import asyncio
from contextvars import ContextVar
import json
import os
from pathlib import Path
import sys
import time
import types
import hashlib
import shutil
import sqlite3
import subprocess

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def control():
    path = os.environ.get("KERNEL_E2E_CONTROL")
    return json.loads(Path(path).read_text(encoding="utf-8")) if path else {}


def collect(platform, value, output, result_root, save_format="jsonl"):
    """A real subprocess writes conflicting same-ordinal source files."""
    from backend.platforms import get_platform_adapter
    adapter = get_platform_adapter(platform)
    directory = Path(result_root) / adapter.result_directory(save_format) / save_format
    directory.mkdir(parents=True, exist_ok=True)
    label = "R2" if "r2" in value else "R1"
    rows = []
    for body, stamp in ((label + " ALPHA river levels increased during the sampled season.", "2026-06-15T10:00:00Z"),
                        (label + " old observation outside the requested period.", "2024-01-01T00:00:00Z"),
                        (label + " observation with an unknown publication date.", None)):
        row = {"note_id": "same-external-id", "video_id": "same-external-id", "title": label + " seasonal comparison",
               "desc": body, "note_url": "https://example.test/river", "video_url": "https://example.test/river",
               "time": stamp, "create_time": stamp}
        rows.append(row)
    task_id = Path(output).name
    for index in (0, 1):
        selected = rows if index == 0 else [{**rows[0], "desc": label + " OMEGA river levels decreased during the sampled season."}]
        if control().get("phase2Rows"):
            selected = [{**rows[0], "desc": f"{label} FILE-{index} ROW-{ordinal:06d} ALPHA captured river history.",
                         "title": f"{label} FILE-{index} row {ordinal}"}
                        for ordinal in range(int(control()["phase2Rows"]))]
        path = directory / f"detail_contents_{task_id}_{index}.{save_format}"
        content = json.dumps(selected, ensure_ascii=False) if save_format == "json" else "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in selected)
        path.write_text(content, encoding="utf-8")
    print(adapter.output_markers[0], flush=True)
    time.sleep(float(control().get("taskDelay", 0.1)))
    raise SystemExit(9 if "partial" in value else 0)


def migration_check(directory):
    """Actual historical v15 writer, failed upgrade, backup restore and re-upgrade."""
    from backend import schema_manager
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    database = directory / "historical.db"
    source = subprocess.check_output(["git", "show", "87facfb:backend/schema_manager.py"], cwd=ROOT)
    namespace = {"__name__": "backend._historical_e2e_schema", "__package__": "backend"}
    exec(compile(source, "historical-schema-87facfb.py", "exec"), namespace)
    namespace["migrate"](database)
    with sqlite3.connect(database) as connection:
        connection.execute("INSERT INTO research_runs(id,question,depth,state,phase,created_at,updated_at,budget_json,usage_json,idempotency_key,request_fingerprint) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                           ("research_" + "a" * 32, "historical river report", "standard", "completed", "reporting", "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00", "{}", "{}", "historical", "fixture"))
    backup = directory / "offline-backup.db"
    shutil.copyfile(database, backup)
    digest = lambda path: hashlib.sha256(path.read_bytes()).hexdigest()
    before = digest(database)
    connection = sqlite3.connect(database)
    denied = []
    def authorizer(action, arg1, _arg2, _db, _trigger):
        if action == sqlite3.SQLITE_CREATE_TABLE and arg1 == "model_runs":
            denied.append(arg1)
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK
    connection.set_authorizer(authorizer)
    try:
        schema_manager._migrate(connection)
        failed = False
    except sqlite3.DatabaseError:
        connection.rollback()
        failed = True
    finally:
        connection.close()
    rollback_hash = digest(database)
    schema_manager.migrate(database)
    with sqlite3.connect(database) as connection:
        first = connection.execute("SELECT id, question, mode FROM research_runs").fetchall()
        first_version = connection.execute("PRAGMA user_version").fetchone()[0]
        first_fk = connection.execute("PRAGMA foreign_key_check").fetchall()
    schema_manager.migrate(database)
    shutil.copyfile(backup, database)
    restored = digest(database)
    schema_manager.migrate(database)
    with sqlite3.connect(database) as connection:
        second = connection.execute("SELECT id, question, mode FROM research_runs").fetchall()
    result = {"historicalSourceSha256": hashlib.sha256(source).hexdigest(), "originalSha256": before,
              "backupSha256": digest(backup), "rollbackSha256": rollback_hash, "restoredSha256": restored,
              "interruptedAfterPriorDDL": failed and bool(denied), "upgradedVersion": first_version,
              "legacyRowPreserved": first == second == [("research_" + "a" * 32, "historical river report", "legacy")],
              "foreignKeyViolations": first_fk}
    result["passed"] = failed and bool(denied) and before == rollback_hash == restored == digest(backup) and result["legacyRowPreserved"] and first_version == 16 and not first_fk
    print(json.dumps(result))
    return


def main():
    import uvicorn
    from backend.api import create_app, create_default_task_service
    from backend.credential_store import FakeCredentialStore
    from backend.runtime import ProcessSpec

    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--migration-check")
    parser.add_argument("--collect", action="store_true")
    parser.add_argument("--platform")
    parser.add_argument("--input")
    parser.add_argument("--output")
    parser.add_argument("--result-root")
    parser.add_argument("--save-format", choices=("jsonl", "json"), default="jsonl")
    args = parser.parse_args()
    if args.migration_check:
        return migration_check(args.migration_check)
    if args.collect:
        collect(args.platform, args.input, args.output, args.result_root, args.save_format)
    service = create_default_task_service()
    evidence = service.result_service.evidence_repository
    original_connect = evidence._connect
    fault_log = Path(os.environ["KERNEL_E2E_CONTROL"]).parent / "observation-faults.jsonl"

    def record_fault(event):
        with fault_log.open("a", encoding="utf-8") as ledger:
            ledger.write(json.dumps(event) + "\n")

    def observation_connect():
        connection = original_connect()
        if control().get("failObservationPersistence"):
            def authorizer(action, table, _column, _database, _trigger):
                # Fail after per-version UPDATEs, forcing the real transaction to roll back.
                if action == sqlite3.SQLITE_INSERT and table == "evidence_datasets":
                    record_fault({"event": "marker-write-denied"})
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK
            connection.set_authorizer(authorizer)
        return connection

    evidence._connect = observation_connect
    verifier = service.result_service.verification_service
    original_verify = verifier.verify
    original_persist = verifier.persist
    verifying = ContextVar("fixture_verifying", default=False)
    guarded_sources = ContextVar("fixture_guarded_sources", default=frozenset())

    def audit_source_open(event, args):
        if event != "open" or not isinstance(args[0], (str, bytes, os.PathLike)):
            return
        path = os.path.normcase(os.path.abspath(os.fsdecode(args[0])))
        if path in guarded_sources.get():
            record_fault({"event": "source-open", "path": path, "duringVerification": verifying.get()})
            if not verifying.get():
                raise AssertionError("managed history attempted a raw-source fallback")

    sys.addaudithook(audit_source_open)

    def observation_verify(file, path, dataset):
        token = verifying.set(True)
        try:
            return original_verify(file, path, dataset)
        finally:
            verifying.reset(token)

    verifier.verify = observation_verify

    def observation_persist(file, path, dataset, outcome):
        if control().get("failObservationPersistence"):
            record_fault({"event": "verification-succeeded", "datasetId": file.id,
                          "status": outcome.status, "changes": outcome.changes,
                          "sourceState": outcome.source_state, "bounded": outcome.bounded})
        try:
            return original_persist(file, path, dataset, outcome)
        except sqlite3.DatabaseError as exc:
            record_fault({"event": "observation-persistence-failed", "datasetId": file.id,
                          "error": type(exc).__name__, "message": str(exc)})
            raise

    verifier.persist = observation_persist
    adapter = service.engine_registry.adapter("mediacrawler")
    original_start = adapter.start
    gateway = service.engine.gateway
    async def media_start(self, config, log_sink=None, *, output_directory=None):
        gateway.fixture_output = output_directory
        return await original_start(config, log_sink, output_directory=output_directory)
    async def gateway_start(self, config, log_sink=None):
        runtime = self.resolver.resolve()
        with (Path(os.environ["KERNEL_E2E_CONTROL"]).parent / "launches.jsonl").open("a", encoding="utf-8") as ledger:
            ledger.write(json.dumps({"taskId": Path(self.fixture_output).name, "platform": config.platform}) + "\n")
        return await self.manager.start(ProcessSpec(
            argv=[sys.executable, str(Path(__file__).resolve()), "--port", "0", "--collect", "--platform", config.platform,
                  "--input", config.input, "--output", str(self.fixture_output), "--result-root", str(self.resolver.result_root),
                  "--save-format", config.save_option],
            cwd=ROOT, log_sink=log_sink, env=runtime.env))
    adapter.start = types.MethodType(media_start, adapter)
    gateway.start = types.MethodType(gateway_start, gateway)
    original_task_start = service.start_task
    async def task_start(task_id):
        if control().get("pauseBeforeTaskStart"):
            raise RuntimeError("fixture pause after durable pending task creation")
        return await original_task_start(task_id)
    service.start_task = task_start
    app = create_app(task_service=service, credential_store=FakeCredentialStore())
    from kernel_phase2_fixture import install as install_phase2
    install_phase2(app, service)

    @app.middleware("http")
    async def guard_source_reads(request, call_next):
        paths = frozenset(os.path.normcase(os.path.abspath(value)) for value in control().get("guardRawSources", []))
        token = guarded_sources.set(paths)
        try:
            return await call_next(request)
        finally:
            guarded_sources.reset(token)

    settings = app.state.settings_service
    clear_plan = settings._clear_data_plan
    def observed_clear_plan():
        if control().get("clearDelay"):
            marker = Path(os.environ["KERNEL_E2E_CONTROL"]).parent / "clear-entered.json"
            marker.write_text(json.dumps({"entered": time.monotonic()}), encoding="utf-8")
            time.sleep(float(control()["clearDelay"]))
        return clear_plan()
    settings._clear_data_plan = observed_clear_plan
    from fastapi.middleware.cors import CORSMiddleware
    if os.environ.get("KERNEL_E2E_UI"):
        app.add_middleware(CORSMiddleware, allow_origins=[os.environ["KERNEL_E2E_UI"]],
                           allow_methods=["*"], allow_headers=["*"])
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=args.port, access_log=False))

    @app.post("/_fixture_shutdown")
    async def fixture_shutdown():
        server.should_exit = True
        return {"stopping": True}

    @app.post("/_fixture_result_resave/{task_id}")
    async def fixture_result_resave(task_id: str):
        from dataclasses import replace
        repository = service.result_service.repository
        result = repository.get_for_task(task_id)
        repository.save(result)
        rejected = []
        for changed in (replace(result, files=[]), replace(result, files=[replace(result.files[0], size=result.files[0].size + 1), *result.files[1:]])):
            try:
                repository.save(changed)
                rejected.append(False)
            except Exception:
                rejected.append(True)
        return {"unchangedAccepted": True, "changedRejected": rejected, "sameAfter": repository.get_for_task(task_id) == result}

    @app.post("/_fixture_settings_rollback")
    async def fixture_settings_rollback():
        old = settings.get()
        prior_roots = (service.result_service.data_root, service.result_service.result_root, gateway.resolver.result_root)
        changed = old.model_copy(deep=True)
        changed.data.results_directory = str(Path(os.environ["KERNEL_E2E_CONTROL"]).parent / "alternate-results")
        original_apply = settings._apply
        def failing_apply(value):
            original_apply(value)
            raise RuntimeError("fixture failure after applying settings")
        settings._apply = failing_apply
        try:
            settings.update(changed)
            rejected = False
        except Exception:
            rejected = True
        finally:
            settings._apply = original_apply
        return {"failureSurfaced": rejected, "settingsRestored": settings.get() == old,
                "rootsRestored": prior_roots == (service.result_service.data_root, service.result_service.result_root, gateway.resolver.result_root),
                "discoverySynchronized": service.result_service.discovery.result_root == service.result_service.result_root}

    server.run()


if __name__ == "__main__":
    main()
