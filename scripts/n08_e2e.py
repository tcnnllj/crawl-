"""Repeatable N08 Research/Engine contract proof using existing runtime services.

Run from the repository root: uv run python scripts/n08_e2e.py
Failure modes were recorded first in docs/N08_REMEDIATION.md. External model
and engine adapters are synthetic; API, Research/Task services, Registry,
Scheduler and SQLite are real. No provider/platform/installed-app claim.
"""
from __future__ import annotations

import asyncio
import gc
import json
import sys
import time
from datetime import datetime, timezone
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from uuid import uuid4

REPOSITORY = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPOSITORY))

from fastapi.testclient import TestClient

from backend.api import create_app
from backend.credential_store import FakeCredentialStore
from backend.engine import EngineCatalogEntry, EngineHealth, EngineOutcome, EngineRegistry
from backend.model_adapter import ModelProvider, ModelResponse
from backend.runtime import ProcessResult
from backend.task_repository import SQLiteTaskRepository
from backend.task_service import TaskService
from backend.tool_registry import ToolCall


class SyntheticEngine:
    adapter_version = "n08-proof"
    engine_version = "fixture-v1"

    def __init__(self, engine_id):
        self.engine_id = engine_id
        self.catalog = EngineCatalogEntry(
            engine_id, engine_id, "Synthetic N08 proof adapter", "fixture",
            installation_type="external",
        )

    def supports(self, platform, operation):
        return platform == "xhs" and operation == "search"

    def health_check(self):
        return EngineHealth.HEALTHY

    async def start(self, config, log_sink=None, *, output_directory=None):
        return SimpleNamespace(id="n08-run-" + uuid4().hex, pid=12345)

    async def wait(self, run_id):
        await asyncio.sleep(0.01)
        now = datetime.now(timezone.utc)
        return ProcessResult(12345, 0, now, now, 0.01, False, False)

    async def stop(self, run_id):
        now = datetime.now(timezone.utc)
        return ProcessResult(12345, -15, now, now, 0.01, True, False)

    def map_outcome(self, run_id, config, runtime_parser, result):
        return EngineOutcome()


class SyntheticModels:
    def __init__(self):
        self.runs = []
        self.model_calls = 0

    def queue(self, *responses):
        self.runs.append(list(responses))

    def __call__(self, config):
        responses = self.runs.pop(0)
        owner = self

        class Model:
            async def complete(self, request):
                owner.model_calls += 1
                return responses.pop(0)

        return Model()


def model_response(*, calls=(), partial=False):
    return ModelResponse(
        provider=ModelProvider.OPENAI, model="fixture-model", text="fixture output",
        tool_calls=list(calls),
        finish_reason="length" if partial else "tool_calls" if calls else "stop",
    )


def collection(call_id, operation):
    return ToolCall(
        id=call_id, name="platform_search",
        arguments={"platform": "xhs", "keywords": operation},
    )


def task_projection(service, research_id):
    return [
        {"taskId": task.id, "engineId": task.engine_id,
         "engineVersion": task.engine_version, "state": task.status.value}
        for task in service.repository.list_by_research_id(research_id)
    ]


def wait_for(client, auth, research_id, state):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        result = client.get("/api/research/" + research_id, headers=auth)
        assert result.status_code == 200
        body = result.json()
        if body["state"] == state:
            return body
        if body["state"] in {"failed", "cancelled"}:
            raise AssertionError("Research reached an unexpected terminal state")
        time.sleep(0.01)
    raise AssertionError("Research state deadline exceeded")


def main():
    artifact_root = REPOSITORY / "data" / "n08-e2e" / (
        datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid4().hex[:8]
    )
    artifact_root.mkdir(parents=True)
    token, credential = uuid4().hex, uuid4().hex
    auth = {"Authorization": "Bearer " + token}
    models, store = SyntheticModels(), FakeCredentialStore()
    evidence = {
        "schemaVersion": 1,
        "scope": "local authenticated API/SQLite/Research/Task/Registry/Scheduler; synthetic external adapters",
        "checks": {}, "research": [], "errors": [], "automatedPass": False,
    }

    def check(name, value):
        evidence["checks"][name] = bool(value)
        assert value, name

    def snapshot(label, detail, service):
        # Explicit allowlist: no questions, text, headers, credentials or raw tool arguments.
        evidence["research"].append({
            "stage": label, "researchId": detail["researchId"],
            "state": detail["state"], "phase": detail["phase"],
            "allowedEngineIds": detail["allowedEngineIds"],
            "budget": detail["budget"], "usage": detail["usage"],
            "currentAttempt": detail["currentAttempt"],
            "tasks": task_projection(service, detail["researchId"]),
        })

    def reject(client, service, payload, code):
        before_rows = client.get("/api/research", headers=auth).json()["total"]
        before_tasks = len(service.repository.list_all())
        before_calls = models.model_calls
        result = client.post("/api/research", headers=auth, json=payload)
        evidence["errors"].append({"status": result.status_code, "code": result.json().get("error", {}).get("code")})
        check(code + "_safe_4xx", 400 <= result.status_code < 500 and result.json()["error"]["code"] == code)
        check(code + "_no_side_effect", (
            client.get("/api/research", headers=auth).json()["total"] == before_rows
            and len(service.repository.list_all()) == before_tasks and models.model_calls == before_calls
        ))

    try:
        with TemporaryDirectory(prefix="n08-proof-") as temporary, ExitStack() as cleanup:
            # sqlite context managers finish transactions; GC closes their
            # unreferenced connections before Windows removes the owned DB.
            cleanup.callback(gc.collect)
            root = Path(temporary)

            def app_and_service():
                repository = SQLiteTaskRepository(root / "app.db")
                registry = EngineRegistry(
                    [SyntheticEngine("engine-a"), SyntheticEngine("engine-z")], state_path=repository.path,
                )
                service = TaskService(repository, registry.adapter("engine-z"), root / "data", registry=registry)
                return create_app(service, token, credential_store=store, model_adapter_factory=models), service

            app, service = app_and_service()
            service.engine_registry.set_enabled("engine-a", False)
            payload = {"question": "Compare two collection phases.", "depth": "standard", "idempotencyKey": "default-persist-resume"}
            with TestClient(app) as client:
                profile = client.post("/api/ai/models", headers=auth, json={
                    "name": "N08 fixture connection", "provider": "openai", "model": "fixture-model",
                    "timeoutSeconds": 30, "enabled": True, "isDefault": True,
                })
                assert profile.status_code == 200
                result = client.put("/api/ai/models/" + profile.json()["id"] + "/credential", headers=auth, json={"credential": credential})
                assert result.status_code == 200
                check("authentication_required", client.post("/api/research", json=payload).status_code == 401)
                reject(client, service, {**payload, "allowedEngineIds": []}, "RESEARCH_ALLOWED_ENGINES_EMPTY")
                reject(client, service, {**payload, "allowedEngineIds": ["untrusted-engine"]}, "RESEARCH_ENGINE_UNKNOWN")
                models.queue(model_response(calls=[collection("before", "first operation")]), model_response(partial=True))
                created = client.post("/api/research", headers=auth, json=payload)
                check("rejected_requests_did_not_reserve_key", created.status_code == 202)
                research_id = created.json()["researchId"]
                partial = wait_for(client, auth, research_id, "partial")
                old_tasks = task_projection(service, research_id)
                deadline = app.state.research_service.get(research_id).deadline_at
                check("creation_default_frozen", partial["allowedEngineIds"] == ["engine-z"])
                check("first_collection_uses_z", len(old_tasks) == 1 and old_tasks[0]["engineId"] == "engine-z")
                snapshot("before_restart", partial, service)
                # Fixture admin changes registry; models have no lifecycle tool.
                service.engine_registry.set_enabled("engine-a", True)
                reject(client, service, {**payload, "allowedEngineIds": []}, "RESEARCH_ALLOWED_ENGINES_EMPTY")
                reject(client, service, {**payload, "allowedEngineIds": ["untrusted-engine"]}, "RESEARCH_ENGINE_UNKNOWN")

            app, service = app_and_service()
            with TestClient(app) as client:
                persisted = client.get("/api/research/" + research_id, headers=auth).json()
                check("restart_retains_frozen_set", persisted["allowedEngineIds"] == ["engine-z"])
                replay = client.post("/api/research", headers=auth, json=payload)
                check("omitted_idempotency_survives_registry_change", replay.status_code == 202 and replay.json()["researchId"] == research_id)
                models.queue(model_response(calls=[collection("replay", "first operation"), collection("after", "second operation")]), model_response())
                check("resume_accepted", client.post("/api/research/" + research_id + "/resume", headers=auth).status_code == 200)
                completed = wait_for(client, auth, research_id, "completed")
                tasks = task_projection(service, research_id)
                snapshot("after_resume", completed, service)
                check("resume_never_broadens_frozen_set", completed["allowedEngineIds"] == ["engine-z"] and len(tasks) == 2 and all(t["engineId"] == "engine-z" for t in tasks))
                check("confirmed_operation_not_duplicated", len(tasks) == 2)
                check("old_task_provenance_unchanged", old_tasks[0] in tasks)
                check("budget_and_deadline_not_reset", completed["budget"] == partial["budget"] and app.state.research_service.get(research_id).deadline_at == deadline and completed["usage"] == {"modelCalls": 4, "toolCalls": 3, "collectionTasks": 2})

                models.queue(model_response(calls=[collection("explicit", "explicit operation")]), model_response())
                explicit = client.post("/api/research", headers=auth, json={**payload, "idempotencyKey": "explicit-z", "allowedEngineIds": ["engine-z"]})
                assert explicit.status_code == 202
                explicit_detail = wait_for(client, auth, explicit.json()["researchId"], "completed")
                snapshot("explicit_ids", explicit_detail, service)
                check("explicit_ids_persisted_and_respected", explicit_detail["allowedEngineIds"] == ["engine-z"] and all(t["engineId"] == "engine-z" for t in task_projection(service, explicit_detail["researchId"])))

                service.engine_registry.set_health("engine-z", EngineHealth.UNHEALTHY)
                models.queue(model_response(calls=[collection("blocked", "unhealthy operation")]), model_response())
                unavailable = client.post("/api/research", headers=auth, json={**payload, "idempotencyKey": "unhealthy-z", "allowedEngineIds": ["engine-z"]})
                assert unavailable.status_code == 202
                unavailable_detail = wait_for(client, auth, unavailable.json()["researchId"], "completed")
                snapshot("current_eligibility", unavailable_detail, service)
                check("frozen_ids_do_not_bypass_health_or_fallback", unavailable_detail["allowedEngineIds"] == ["engine-z"] and not task_projection(service, unavailable_detail["researchId"]))

                service.engine_registry.set_enabled("engine-a", False)
                reject(client, service, {**payload, "idempotencyKey": "no-default"}, "RESEARCH_ENGINES_UNAVAILABLE")
                original = client.post("/api/research", headers=auth, json=payload)
                check("old_idempotent_request_survives_no_current_default", original.status_code == 202 and original.json()["researchId"] == research_id)
        check("temporary_database_removed", not root.exists())
        evidence["automatedPass"] = True
    except Exception as exc:
        evidence["automatedPass"] = False
        evidence["errorCode"] = "N08_PROOF_FAILED"
        evidence["failureType"] = type(exc).__name__
    finally:
        raw = json.dumps(evidence, ensure_ascii=False, indent=2)
        if token in raw or credential in raw:
            evidence = {"schemaVersion": 1, "automatedPass": False, "errorCode": "N08_ARTIFACT_SECRET_REJECTED"}
            raw = json.dumps(evidence, indent=2)
        (artifact_root / "artifact.json").write_text(raw, encoding="utf-8")
        print(json.dumps({"artifact": str(artifact_root / "artifact.json"), "automatedPass": evidence["automatedPass"]}))
    return 0 if evidence["automatedPass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
