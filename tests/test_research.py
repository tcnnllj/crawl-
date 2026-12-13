import asyncio
import json
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from backend.api import create_app
from backend.credential_store import FakeCredentialStore
from backend.engine import (
    EngineCapability, EngineCatalogEntry, EngineHealth, EngineOutcome, EngineRegistry,
    InstallationStatus,
)
from backend.model_adapter import ModelProvider, ModelResponse
from backend.research import (
    ResearchError,
    ResearchBudget,
    ResearchBudgetExceeded,
    ResearchPhase,
    ResearchState,
    SQLiteResearchRepository,
    default_budget,
)
from backend.contract import CrawlerRequest
from backend.runtime import ProcessResult
from backend.task_repository import SQLiteTaskRepository
from backend.task_service import TaskService
from backend.tool_registry import ToolCall, ToolRegistry
from tests.test_tasks import FakeEngine


TOKEN = "research-test-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
SECRET = "research-fake-api-secret"


def response(text="done", calls=(), finish_reason=None):
    return ModelResponse(
        provider=ModelProvider.OPENAI,
        model="gpt-test",
        text=text,
        finish_reason=finish_reason or ("tool_calls" if calls else "stop"),
        tool_calls=list(calls),
    )


class SequenceModel:
    def __init__(self, responses, requests):
        self.responses = list(responses)
        self.requests = requests

    async def complete(self, request):
        self.requests.append(request)
        return self.responses.pop(0)


class SequenceFactory:
    def __init__(self, *runs):
        self.runs = [list(run) for run in runs]
        self.requests = []

    def __call__(self, _config):
        return SequenceModel(self.runs.pop(0), self.requests)


class BlockingModel:
    def __init__(self, started, release):
        self.started = started
        self.release = release

    async def complete(self, _request):
        self.started.set()
        await asyncio.to_thread(self.release.wait)
        return response("released")


def profile(client):
    created = client.post("/api/ai/models", headers=AUTH, json={
        "name": "Research model", "provider": "openai", "model": "gpt-test",
        "timeoutSeconds": 30, "enabled": True, "isDefault": True,
    })
    assert created.status_code == 200
    model_id = created.json()["id"]
    stored = client.put(
        f"/api/ai/models/{model_id}/credential", headers=AUTH, json={"credential": SECRET}
    )
    assert stored.status_code == 200
    return model_id


def setup(tmp_path, factory):
    repository = SQLiteTaskRepository(tmp_path / "app.db")
    service = TaskService(repository, FakeEngine(), tmp_path / "data")
    service.data_root.mkdir()
    return TestClient(create_app(
        service, TOKEN, credential_store=FakeCredentialStore(), model_adapter_factory=factory,
    )), repository


def wait_for(client, research_id, *states):
    end = time.monotonic() + 3
    while time.monotonic() < end:
        current = client.get(f"/api/research/{research_id}", headers=AUTH)
        assert current.status_code == 200
        if current.json()["state"] in states:
            return current.json()
        time.sleep(0.02)
    raise AssertionError(f"Research {research_id} did not reach {states}.")


def test_research_post_returns_immediately_and_persists_safe_projection(tmp_path):
    started = threading.Event()
    release = threading.Event()
    client, repository = setup(tmp_path, lambda _config: BlockingModel(started, release))
    with client:
        profile(client)
        created = client.post("/api/research", headers=AUTH, json={
            "question": "Compare public discussion.", "depth": "standard", "idempotencyKey": "first",
        })
        assert created.status_code == 202
        research_id = created.json()["researchId"]
        assert created.json()["state"] == "queued"
        assert started.wait(1)
        active = wait_for(client, research_id, "running")
        assert active["question"] == "Compare public discussion."
        assert active["budget"] == {
            "maxModelCalls": 4, "maxToolCalls": 12, "maxCollectionTasks": 4, "deadlineSeconds": 180,
        }
        assert SECRET not in active["question"]
        release.set()
        finished = wait_for(client, research_id, "completed")
        assert finished["resultText"] == "released"
        listed = client.get("/api/research?limit=1&offset=0", headers=AUTH)
        assert listed.status_code == 200
        assert listed.json()["items"][0]["researchId"] == research_id
        assert SECRET.encode() not in repository.path.read_bytes()


def test_research_persists_nested_analysis_and_report_calls_within_total_budget(tmp_path):
    from tests.test_analysis_service import (
        FakeModel, analysis_payload, dataset, record_id_of, report_payload,
        response as analysis_response,
    )

    results, task, dataset_id = dataset(tmp_path)
    record_id = record_id_of(results, dataset_id)
    analyze = ToolCall(id="analysis", name="analyze_dataset", arguments={
        "taskId": task.id, "datasetId": dataset_id, "analysisGoal": "Find patterns.",
    })

    def report_request(request):
        return response(calls=[ToolCall(id="report", name="generate_report", arguments={
            "analysis": request.messages[-1].tool_result.data,
        })])

    model = FakeModel(
        response(calls=[analyze]), analysis_response(analysis_payload(record_id)),
        report_request, analysis_response(report_payload(record_id)), response("Over budget."),
    )
    tasks = TaskService(results.task_repository, FakeEngine(), tmp_path / "data", result_service=results)
    with TestClient(create_app(
        tasks, TOKEN, credential_store=FakeCredentialStore(), model_adapter_factory=lambda _config: model,
    )) as client:
        profile(client)
        created = client.post("/api/research", headers=AUTH, json={
            "question": "Analyze selected data and create a report.", "depth": "standard",
            "idempotencyKey": "nested-model-budget",
        })
        assert created.status_code == 202
        final = wait_for(client, created.json()["researchId"], "partial")
        assert final["errorCode"] == "RESEARCH_BUDGET_REACHED"
        assert final["usage"]["modelCalls"] == final["attempts"][0]["modelCalls"] == len(model.requests) == 4
        assert final["usage"]["toolCalls"] == 2
        assert len(model.responses) == 1


def test_research_idempotency_reuses_only_the_same_canonical_request(tmp_path):
    client, _repository = setup(tmp_path, SequenceFactory([response("first")]))
    with client:
        profile(client)
        payload = {"question": "Same question.", "depth": "standard", "idempotencyKey": "same-key"}
        first = client.post("/api/research", headers=AUTH, json=payload)
        second = client.post("/api/research", headers=AUTH, json=payload)
        assert first.status_code == second.status_code == 202
        assert first.json()["researchId"] == second.json()["researchId"]
        conflict = client.post("/api/research", headers=AUTH, json={**payload, "question": "Different."})
        assert (conflict.status_code, conflict.json()["error"]["code"]) == (409, "RESEARCH_IDEMPOTENCY_CONFLICT")


def test_resume_keeps_attempt_history_and_reuses_collection_task(tmp_path):
    call = ToolCall(id="call-1", name="platform_search", arguments={"platform": "xhs", "keywords": "AI"})
    replay = ToolCall(id="call-2", name="platform_search", arguments={"platform": "xhs", "keywords": "AI"})
    factory = SequenceFactory(
        [response(calls=[call]), response("partial", finish_reason="length")],
        [response(calls=[replay]), response("completed after resume")],
    )
    client, repository = setup(tmp_path, factory)
    with client:
        profile(client)
        created = client.post("/api/research", headers=AUTH, json={
            "question": "Collect AI feedback.", "depth": "standard", "idempotencyKey": "resume-key",
        })
        research_id = created.json()["researchId"]
        partial = wait_for(client, research_id, "partial")
        assert partial["errorCode"] == "AGENT_MODEL_TRUNCATED"
        assert partial["taskSummary"]["tasksCreated"] == 1
        assert partial["ownedTasks"][0]["taskId"].startswith("task_")
        assert partial["attempts"][0]["modelCalls"] == 2
        assert partial["attempts"][0]["toolCalls"] == 1
        assert partial["attempts"][0]["collectionTasks"] == 1
        resumed = client.post(f"/api/research/{research_id}/resume", headers=AUTH)
        assert resumed.status_code == 200
        completed = wait_for(client, research_id, "completed")
        assert completed["taskSummary"]["tasksCreated"] == 1
        assert len(completed["attempts"]) == 2
        assert completed["usage"] == {"modelCalls": 4, "toolCalls": 2, "collectionTasks": 1}
        assert completed["attempts"][1]["modelCalls"] == 2
        assert completed["attempts"][1]["toolCalls"] == 1
        assert completed["attempts"][1]["collectionTasks"] == 0
        assert len(repository.list_by_research_id(research_id)) == 1
        resume_contexts = [
            message.content for request in factory.requests for message in request.messages
            if message.role == "system" and message.content
        ]
        assert len(resume_contexts) == 2
        assert "operationFingerprint" in resume_contexts[0]
        assert partial["ownedTasks"][0]["taskId"] in resume_contexts[0]


def test_refused_output_is_failed_even_after_collection_work(tmp_path):
    call = ToolCall(id="collect", name="platform_search", arguments={"platform": "xhs", "keywords": "AI"})
    client, _repository = setup(tmp_path, SequenceFactory(
        [response(calls=[call]), response("", finish_reason="content_filter")],
    ))
    with client:
        profile(client)
        created = client.post("/api/research", headers=AUTH, json={
            "question": "Collect then refuse.", "depth": "standard", "idempotencyKey": "refused",
        })
        failed = wait_for(client, created.json()["researchId"], "failed")
        assert failed["errorCode"] == "MODEL_OUTPUT_REFUSED"
        assert failed["resumable"] is False
        assert failed["taskSummary"]["tasksCreated"] == 1
        assert failed["attempts"][0]["status"] == "failed"


def test_budget_and_deadline_are_persisted_without_resume_reset(tmp_path):
    calls = [ToolCall(
        id=f"call-{index}", name="platform_search",
        arguments={"platform": "xhs", "keywords": f"AI {index}"},
    ) for index in range(4)]
    client, repository = setup(tmp_path, SequenceFactory([response(calls=[call]) for call in calls]))
    with client:
        profile(client)
        created = client.post("/api/research", headers=AUTH, json={
            "question": "Use the full standard budget.", "depth": "standard", "idempotencyKey": "budget",
        })
        research_id = created.json()["researchId"]
        partial = wait_for(client, research_id, "partial")
        assert partial["phase"] == "budget_reached"
        assert partial["usage"] == {"modelCalls": 4, "toolCalls": 4, "collectionTasks": 4}
        resumed = client.post(f"/api/research/{research_id}/resume", headers=AUTH)
        assert (resumed.status_code, resumed.json()["error"]["code"]) == (
            409, "RESEARCH_INVALID_STATE",
        )

        runs = SQLiteResearchRepository(repository.path)
        expired = runs.get(research_id).model_copy(update={
            "state": ResearchState.PAUSED, "resumable": True,
            "deadline_at": datetime.now(timezone.utc) - timedelta(seconds=1),
        })
        runs.save(expired)
        deadline = client.post(f"/api/research/{research_id}/resume", headers=AUTH)
        assert deadline.status_code == 200
        assert deadline.json()["state"] == "partial"
        assert deadline.json()["phase"] == "budget_reached"
        assert deadline.json()["usage"] == partial["usage"]
    assert default_budget("deep") == ResearchBudget(
        maxModelCalls=8, maxToolCalls=24, maxCollectionTasks=8, deadlineSeconds=300,
    )


def test_resume_reports_a_missing_connection_as_recoverable(tmp_path):
    client, _repository = setup(tmp_path, SequenceFactory([response("partial", finish_reason="length")]))
    with client:
        model_id = profile(client)
        created = client.post("/api/research", headers=AUTH, json={
            "question": "Pause before credential removal.", "connectionId": model_id,
            "idempotencyKey": "missing-credential",
        })
        research_id = created.json()["researchId"]
        wait_for(client, research_id, "partial")
        removed = client.delete(f"/api/ai/models/{model_id}/credential", headers=AUTH)
        assert removed.status_code == 200
        resumed = client.post(f"/api/research/{research_id}/resume", headers=AUTH)
        assert (resumed.status_code, resumed.json()["error"]["code"]) == (
            409, "RESEARCH_CONNECTION_UNAVAILABLE",
        )


def test_research_repository_failure_degrades_new_submissions(tmp_path):
    client, _repository = setup(tmp_path, SequenceFactory([response("unused")]))
    with client:
        profile(client)
        research = client.app.state.research_service

        def unavailable(*_args, **_kwargs):
            raise sqlite3.OperationalError("database unavailable")

        research.repository.create_or_get = unavailable
        rejected = client.post("/api/research", headers=AUTH, json={
            "question": "Cannot persist.", "idempotencyKey": "repository-failure",
        })
        assert (rejected.status_code, rejected.json()["error"]["code"]) == (
            503, "RESEARCH_WORKER_DEGRADED",
        )
        assert client.get("/api/health").json()["researchWorkerHealth"]["status"] == "degraded"


def test_budget_boundaries_reject_model_tool_and_collection_work_before_effect(tmp_path):
    repository = SQLiteTaskRepository(tmp_path / "app.db")
    tasks = TaskService(repository, FakeEngine(), tmp_path / "data")
    tasks.data_root.mkdir()
    runs = SQLiteResearchRepository(repository.path)
    run, _ = runs.create_or_get("Budget boundaries.", "standard", "0" * 32, "boundary")
    runs.create_attempt(run)

    for _ in range(default_budget("standard").max_model_calls):
        runs.reserve_usage(run.id, "model_calls")
    with pytest.raises(ResearchBudgetExceeded):
        runs.reserve_usage(run.id, "model_calls")
    for _ in range(default_budget("standard").max_tool_calls):
        runs.reserve_usage(run.id, "tool_calls")
    with pytest.raises(ResearchBudgetExceeded):
        runs.reserve_usage(run.id, "tool_calls")

    async def create_owned_tasks():
        first = await tasks.create_task(
            CrawlerRequest(platform="xhs", crawlerType="search", input="first", saveOption="jsonl"),
            research_id=run.id, operation_fingerprint="first", max_collection_tasks=1,
        )
        assert first.research_id == run.id
        with pytest.raises(RuntimeError, match="RESEARCH_COLLECTION_BUDGET_REACHED"):
            await tasks.create_task(
                CrawlerRequest(platform="xhs", crawlerType="search", input="second", saveOption="jsonl"),
                research_id=run.id, operation_fingerprint="second", max_collection_tasks=1,
            )

    asyncio.run(create_owned_tasks())
    assert len(repository.list_by_research_id(run.id)) == 1


def test_cancel_is_research_scoped_and_restart_marks_unknown_model_outcome_paused(tmp_path):
    started = threading.Event()
    release = threading.Event()
    client, repository = setup(tmp_path, lambda _config: BlockingModel(started, release))
    with client:
        model_id = profile(client)
        created = client.post("/api/research", headers=AUTH, json={
            "question": "Cancel this.", "connectionId": model_id, "idempotencyKey": "cancel-key",
        })
        research_id = created.json()["researchId"]
        assert started.wait(1)
        cancelled = client.post(f"/api/research/{research_id}/cancel", headers=AUTH)
        assert cancelled.status_code == 200
        assert cancelled.json()["state"] == "cancelled"
        release.set()

    # Recreate a durable in-flight state: startup must pause it instead of replaying it.
    runs = SQLiteResearchRepository(repository.path)
    run, _ = runs.create_or_get("Interrupted.", "standard", model_id, "interrupted-key")
    attempt = runs.create_attempt(run)
    active = runs.get(run.id).model_copy(update={
        "state": ResearchState.RUNNING, "phase": ResearchPhase.PLANNING,
    })
    runs.save(active)
    runs.save_attempt(attempt.model_copy(update={"status": "running"}))
    restarted = TestClient(create_app(
        TaskService(SQLiteTaskRepository(repository.path), FakeEngine(), tmp_path / "next-data"),
        TOKEN, credential_store=FakeCredentialStore(), model_adapter_factory=SequenceFactory([response("unused")]),
    ))
    with restarted:
        paused = restarted.get(f"/api/research/{run.id}", headers=AUTH)
        assert paused.status_code == 200
        assert paused.json()["state"] == "paused"
        assert paused.json()["errorCode"] == "RESEARCH_INTERRUPTED"
        assert paused.json()["attempts"][0]["outcomeUnknown"] is True

    cancelling, _ = runs.create_or_get("Finish cancellation.", "standard", model_id, "cancelling-key")
    cancelling_attempt = runs.create_attempt(cancelling)
    runs.save(runs.get(cancelling.id).model_copy(update={
        "state": ResearchState.CANCELLING, "resumable": False,
        "stop_reason": "CANCELLED_BY_USER",
    }))
    runs.save_attempt(cancelling_attempt.model_copy(update={"status": "running"}))
    restarted_cancellation = TestClient(create_app(
        TaskService(SQLiteTaskRepository(repository.path), FakeEngine(), tmp_path / "cancel-data"),
        TOKEN, credential_store=FakeCredentialStore(), model_adapter_factory=SequenceFactory([response("unused")]),
    ))
    with restarted_cancellation:
        cancelled = restarted_cancellation.get(f"/api/research/{cancelling.id}", headers=AUTH)
        assert cancelled.json()["state"] == "cancelled"
        assert cancelled.json()["resumable"] is False
        assert cancelled.json()["attempts"][0]["status"] == "cancelled"


def test_schema_v9_migrates_research_tables_without_adopting_legacy_tasks(tmp_path):
    path = tmp_path / "legacy.db"
    now = datetime.now(timezone.utc).isoformat()
    with sqlite3.connect(path) as connection:
        connection.execute("""CREATE TABLE crawler_tasks (
            id TEXT PRIMARY KEY, platform TEXT NOT NULL, crawler_type TEXT NOT NULL, input TEXT NOT NULL,
            configuration_json TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL,
            started_at TEXT, finished_at TEXT, updated_at TEXT NOT NULL, output_directory TEXT NOT NULL,
            run_id TEXT, pid INTEGER, exit_code INTEGER, error_code TEXT, error_message TEXT
        )""")
        connection.execute(
            "INSERT INTO crawler_tasks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("task_legacy", "xhs", "search", "legacy", "{}", "completed", now, now, now,
             now, str(tmp_path / "data" / "tasks" / "task_legacy"), None, None, 0, None, None),
        )
        connection.execute("PRAGMA user_version = 9")
    repository = SQLiteTaskRepository(path)
    assert repository.get("task_legacy").research_id is None
    with repository._connect() as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == SQLiteTaskRepository.SCHEMA_VERSION
        assert connection.execute("SELECT COUNT(*) FROM research_runs").fetchone()[0] == 0
        assert connection.execute("SELECT COUNT(*) FROM research_attempts").fetchone()[0] == 0
        columns = {row[1] for row in connection.execute("PRAGMA table_info(crawler_tasks)")}
        assert {"research_id", "operation_fingerprint"}.issubset(columns)


def test_server_context_owns_tasks_and_cannot_cancel_another_research(tmp_path):
    repository = SQLiteTaskRepository(tmp_path / "app.db")
    tasks = TaskService(repository, FakeEngine(), tmp_path / "data")
    tasks.data_root.mkdir()
    runs = SQLiteResearchRepository(repository.path)
    run_a, _ = runs.create_or_get("A", "standard", "0" * 32, "a")
    run_b, _ = runs.create_or_get("B", "standard", "0" * 32, "b")

    async def scenario():
        model_supplied_owner = await ToolRegistry(tasks).execute(ToolCall(
            id="bad-owner", name="platform_search",
            arguments={"platform": "xhs", "keywords": "owned", "researchId": run_a.id},
        ))
        assert model_supplied_owner.success is False
        assert model_supplied_owner.error_code == "TOOL_INVALID_ARGUMENTS"
        child = await tasks.create_task(
            CrawlerRequest(platform="xhs", crawlerType="search", input="owned", saveOption="jsonl"),
            research_id=run_a.id, operation_fingerprint="fingerprint-a", max_collection_tasks=4,
        )
        assert child.research_id == run_a.id
        research = create_app(
            tasks, TOKEN, credential_store=FakeCredentialStore(), model_adapter_factory=SequenceFactory([response("unused")]),
        ).state.research_service
        cancelled = await research.cancel(run_b.id)
        assert cancelled.state is ResearchState.CANCELLED
        assert repository.get(child.id).status.value == "pending"
        assert repository.get(child.id).research_id == run_a.id
        cancelled_a = await research.cancel(run_a.id)
        assert cancelled_a.state is ResearchState.CANCELLED
        assert repository.get(child.id).status.value == "cancelled"

    asyncio.run(scenario())


# Failure modes were recorded before these API E2E regressions and production edits.
class ResearchEngineFixture:
    """External-engine fixture; all Research/Task/Registry/SQLite code stays real."""

    adapter_version = "fixture"
    engine_version = "fixture-v1"

    def __init__(self, engine_id, *, health=EngineHealth.HEALTHY, operation="search"):
        self.engine_id = engine_id
        self.health = health
        self.operation = operation
        self.started = []
        self.catalog = EngineCatalogEntry(
            engine_id, engine_id, "Synthetic E2E engine", "fixture://research",
            installation_type="external",
        )

    def supports(self, platform, operation):
        return platform == "xhs" and operation == self.operation

    def health_check(self):
        return self.health

    async def start(self, config, log_sink=None, *, output_directory=None):
        self.started.append(config.input)
        return SimpleNamespace(id=f"fixture_{uuid4().hex}", pid=12345)

    async def wait(self, run_id):
        await asyncio.sleep(0.01)
        now = datetime.now(timezone.utc)
        return ProcessResult(12345, 0, now, now, 0.01, False, False)

    async def stop(self, run_id):
        now = datetime.now(timezone.utc)
        return ProcessResult(12345, -15, now, now, 0.01, True, False)

    def map_outcome(self, run_id, config, parser, result):
        return EngineOutcome()


def engine_research_setup(tmp_path, factory, store=None):
    repository = SQLiteTaskRepository(tmp_path / "app.db")
    registry = EngineRegistry([
        ResearchEngineFixture("engine-a"), ResearchEngineFixture("engine-z"),
        ResearchEngineFixture("engine-unhealthy", health=EngineHealth.UNHEALTHY),
        ResearchEngineFixture("engine-account-only", operation="account"),
    ], state_path=repository.path)
    registry.register_catalog(
        EngineCatalogEntry("engine-not-installed", "Not installed", "Fixture", "fixture://catalog"),
        [EngineCapability("xhs", "search")], enabled=True,
    )
    # Seed once; restarting reloads the persisted state, including later enables.
    with sqlite3.connect(repository.path) as connection:
        if connection.execute("SELECT COUNT(*) FROM research_runs").fetchone()[0] == 0:
            registry.set_enabled("engine-a", False)
    service = TaskService(
        repository, registry.adapter("engine-z"), tmp_path / "data", registry=registry,
    )
    client = TestClient(create_app(
        service, TOKEN, credential_store=store or FakeCredentialStore(),
        model_adapter_factory=factory,
    ))
    return client, repository, registry


def collection_call(call_id, keywords):
    return ToolCall(
        id=call_id, name="platform_search", arguments={"platform": "xhs", "keywords": keywords},
    )


@pytest.mark.parametrize("requested,allowed,expected", [
    ("engine-z", ["engine-a", "engine-z"], "engine-z"),
    (None, ["engine-a", "engine-z"], "engine-a"),
    ("engine-a", ["engine-z"], None),
])
def test_model_engine_choice_obeys_research_snapshot(tmp_path, requested, allowed, expected):
    arguments = {"platform": "xhs", "keywords": "engine choice"}
    if requested is not None:
        arguments["engineId"] = requested
    factory = SequenceFactory([
        response(calls=[ToolCall(id="choose-engine", name="platform_search", arguments=arguments)]),
        response("finished"),
    ])
    client, repository, registry = engine_research_setup(tmp_path, factory)
    registry.set_enabled("engine-a", True)
    with client:
        profile(client)
        created = client.post("/api/research", headers=AUTH, json={
            "question": "Collect with the requested engine.", "allowedEngineIds": allowed,
            "idempotencyKey": "model-engine-choice",
        })
        assert created.status_code == 202
        finished = wait_for(client, created.json()["researchId"], "completed")
        tool_result = factory.requests[1].messages[-1].tool_result
        assert tool_result.success is (expected is not None)
        tasks = repository.list_all()
        assert [task.engine_id for task in tasks] == ([expected] if expected else [])
        assert finished["usage"]["collectionTasks"] == len(tasks)
        schema = next(tool for tool in factory.requests[0].tools if tool.name == "platform_search")
        engines = schema.input_schema["properties"]["engineId"]
        assert set(engines["enum"]) == {*allowed, None}
        assert all(engine_id in engines["description"] for engine_id in allowed)
        assert "engine-unhealthy" not in engines["description"]


@pytest.mark.parametrize("allowed,code", [
    ([], "RESEARCH_ALLOWED_ENGINES_EMPTY"),
    (["engine-does-not-exist"], "RESEARCH_ENGINE_UNKNOWN"),
    ([""], "RESEARCH_ENGINE_UNKNOWN"),
    (["https://untrusted.example/engine"], "RESEARCH_ENGINE_UNKNOWN"),
])
def test_research_engine_rejections_have_no_effect_and_do_not_replay_default(tmp_path, allowed, code):
    factory = SequenceFactory([response("accepted")])
    client, repository, _registry = engine_research_setup(tmp_path, factory)
    payload = {"question": "Compare collection context.", "idempotencyKey": "rejected-then-default"}
    with client:
        profile(client)
        assert client.post("/api/research", json={**payload, "allowedEngineIds": allowed}).status_code == 401
        rejected = client.post("/api/research", headers=AUTH, json={
            **payload, "allowedEngineIds": allowed,
        })
        expected_message = (
            "Allowed engine selection cannot be empty." if code == "RESEARCH_ALLOWED_ENGINES_EMPTY"
            else "Selected engine is not in the trusted registry."
        )
        assert (rejected.status_code, rejected.json()) == (400, {"error": {
            "code": code, "message": expected_message,
        }})
        research = client.app.state.research_service
        assert research.repository.count() == 0
        assert repository.list_all() == []
        assert factory.requests == []
        assert research._scheduled == set()
        with pytest.raises(ResearchError) as direct_error:
            research.create("Direct caller.", "standard", "0" * 32, "direct-rejection", allowed)
        assert direct_error.value.code == code
        assert research.repository.count() == 0
        created = client.post("/api/research", headers=AUTH, json=payload)
        assert created.status_code == 202
        research_id = created.json()["researchId"]
        finished = wait_for(client, research_id, "completed")
        assert finished["allowedEngineIds"] == ["engine-z"]
        usage = finished["usage"]
        rejected_replay = client.post("/api/research", headers=AUTH, json={
            **payload, "allowedEngineIds": allowed,
        })
        assert rejected_replay.status_code == 400
        assert rejected_replay.json()["error"]["code"] == code
        assert research.repository.count() == 1
        assert repository.list_all() == []
        assert research.get(research_id).usage.model_dump(by_alias=True) == usage
        assert len(factory.requests) == 1


def test_research_default_engines_freeze_through_restart_resume_and_idempotency(tmp_path):
    factory = SequenceFactory(
        [response(calls=[collection_call("before", "before enable")]), response("partial", finish_reason="length")],
        [response(calls=[collection_call("replay", "before enable"), collection_call("after", "after enable")]), response("finished")],
    )
    store = FakeCredentialStore()
    client, repository, registry = engine_research_setup(tmp_path, factory, store)
    payload = {"question": "Compare two collection phases.", "idempotencyKey": "frozen-default"}
    with client:
        profile(client)
        created = client.post("/api/research", headers=AUTH, json=payload)
        assert created.status_code == 202
        research_id = created.json()["researchId"]
        partial = wait_for(client, research_id, "partial")
        assert partial["allowedEngineIds"] == ["engine-z"]
        first_task = repository.list_by_research_id(research_id)[0]
        old_provenance = (first_task.id, first_task.engine_id, first_task.engine_version, first_task.operation_fingerprint)
        assert first_task.engine_id == "engine-z"
        original = client.app.state.research_service.get(research_id)
        registry.set_enabled("engine-a", True)
    restarted, reopened, current_registry = engine_research_setup(tmp_path, factory, store)
    with restarted:
        assert current_registry.get("engine-a").enabled is True
        persisted = restarted.get(f"/api/research/{research_id}", headers=AUTH).json()
        assert persisted["allowedEngineIds"] == ["engine-z"]
        assert persisted["usage"] == partial["usage"]
        # Replay must not resolve a new default, even when none is currently eligible.
        current_registry.set_enabled("engine-z", False)
        current_registry.set_enabled("engine-a", False)
        replay = restarted.post("/api/research", headers=AUTH, json=payload)
        assert replay.status_code == 202
        assert replay.json()["researchId"] == research_id
        current_registry.set_enabled("engine-z", True)
        current_registry.set_enabled("engine-a", True)
        assert restarted.post(f"/api/research/{research_id}/resume", headers=AUTH).status_code == 200
        completed = wait_for(restarted, research_id, "completed")
        tasks = reopened.list_by_research_id(research_id)
        assert len(tasks) == 2
        assert {task.engine_id for task in tasks} == {"engine-z"}
        old_task = reopened.get(first_task.id)
        assert (old_task.id, old_task.engine_id, old_task.engine_version, old_task.operation_fingerprint) == old_provenance
        assert completed["allowedEngineIds"] == ["engine-z"]
        assert len(completed["attempts"]) == 2
        assert completed["usage"] == {"modelCalls": 4, "toolCalls": 3, "collectionTasks": 2}
        resumed_run = restarted.app.state.research_service.get(research_id)
        assert resumed_run.budget == original.budget
        assert resumed_run.deadline_at == original.deadline_at
        # Safe repeatable proof: no questions, tool arguments, model output or credentials.
        artifact = {
            "researchId": research_id, "allowedEngineIds": completed["allowedEngineIds"],
            "state": completed["state"], "usage": completed["usage"], "budget": completed["budget"],
            "attemptCount": len(completed["attempts"]),
            "tasks": [{"taskId": task.id, "engineId": task.engine_id, "engineVersion": task.engine_version} for task in tasks],
            "idempotentResearchId": replay.json()["researchId"],
        }
        serialized = json.dumps(artifact, indent=2)
        assert SECRET not in serialized and TOKEN not in serialized
        (tmp_path / "n08-api-artifact.json").write_text(serialized, encoding="utf-8")


def test_research_explicit_engine_sets_preserve_trusted_unavailable_ids_and_canonical_replay(tmp_path):
    client, _repository, registry = engine_research_setup(tmp_path, SequenceFactory([response("finished")]))
    with client:
        profile(client)
        payload = {
            "question": "Use exactly the chosen trusted set.", "idempotencyKey": "explicit-ids",
            "allowedEngineIds": ["engine-z", "engine-a", "engine-not-installed", "engine-z"],
        }
        created = client.post("/api/research", headers=AUTH, json=payload)
        assert created.status_code == 202
        research_id = created.json()["researchId"]
        detail = wait_for(client, research_id, "completed")
        assert detail["allowedEngineIds"] == ["engine-a", "engine-not-installed", "engine-z"]
        assert registry.get("engine-a").enabled is False
        assert registry.get("engine-not-installed").installation_status is InstallationStatus.NOT_INSTALLED
        reordered = client.post("/api/research", headers=AUTH, json={
            **payload, "allowedEngineIds": ["engine-not-installed", "engine-a", "engine-z"],
        })
        assert reordered.status_code == 202
        assert reordered.json()["researchId"] == research_id
        changed = client.post("/api/research", headers=AUTH, json={**payload, "allowedEngineIds": ["engine-z"]})
        assert changed.status_code == 409
        assert changed.json()["error"]["code"] == "RESEARCH_IDEMPOTENCY_CONFLICT"
        omitted = {key: value for key, value in payload.items() if key != "allowedEngineIds"}
        assert client.post("/api/research", headers=AUTH, json=omitted).status_code == 409


@pytest.mark.parametrize("unavailable", ["disabled", "unhealthy", "not_installed", "unsupported"])
def test_research_frozen_ids_still_require_current_eligibility_and_never_fallback(tmp_path, unavailable):
    factory = SequenceFactory(
        [response("partial", finish_reason="length")],
        [response(calls=[collection_call("blocked", "new operation")]), response("finished")],
    )
    client, repository, registry = engine_research_setup(tmp_path, factory)
    with client:
        profile(client)
        created = client.post("/api/research", headers=AUTH, json={
            "question": "Keep the creation engine boundary.", "idempotencyKey": "eligibility",
        })
        research_id = created.json()["researchId"]
        assert wait_for(client, research_id, "partial")["allowedEngineIds"] == ["engine-z"]
        registry.set_enabled("engine-a", True)
        if unavailable == "disabled":
            registry.set_enabled("engine-z", False)
        elif unavailable == "unhealthy":
            registry.set_health("engine-z", EngineHealth.UNHEALTHY)
        elif unavailable == "not_installed":
            registry.set_installation("engine-z", InstallationStatus.NOT_INSTALLED)
        else:
            registry.get("engine-z").capabilities = ()
        assert client.post(f"/api/research/{research_id}/resume", headers=AUTH).status_code == 200
        detail = wait_for(client, research_id, "completed")
        assert detail["allowedEngineIds"] == ["engine-z"]
        assert repository.list_by_research_id(research_id) == []
        assert registry.adapter("engine-a").started == []
        assert registry.adapter("engine-z").started == []
        tool_results = [message.tool_result for request in factory.requests for message in request.messages if message.role == "tool"]
        assert any(result is not None and result.success is False for result in tool_results)


def test_research_missing_default_rejects_without_occupying_idempotency_key(tmp_path):
    factory = SequenceFactory([response("finished")])
    client, _repository, registry = engine_research_setup(tmp_path, factory)
    with client:
        profile(client)
        registry.set_health("engine-z", EngineHealth.UNHEALTHY)
        payload = {"question": "Require an eligible default.", "idempotencyKey": "no-default"}
        rejected = client.post("/api/research", headers=AUTH, json=payload)
        assert rejected.status_code == 409
        assert rejected.json()["error"]["code"] == "RESEARCH_ENGINES_UNAVAILABLE"
        assert client.app.state.research_service.repository.count() == 0
        assert factory.requests == []
        registry.set_health("engine-z", EngineHealth.HEALTHY)
        created = client.post("/api/research", headers=AUTH, json=payload)
        assert created.status_code == 202
        detail = wait_for(client, created.json()["researchId"], "completed")
        assert detail["allowedEngineIds"] == ["engine-z"]


def test_research_legacy_null_history_replays_without_fabrication_but_resume_fails_closed(tmp_path):
    factory = SequenceFactory()
    store = FakeCredentialStore()
    client, repository, _registry = engine_research_setup(tmp_path, factory, store)
    payload = {"question": "Legacy history.", "idempotencyKey": "legacy-null"}
    with client:
        model_id = profile(client)
        runs = client.app.state.research_service.repository
        legacy, _ = runs.create_or_get(payload["question"], "standard", model_id, payload["idempotencyKey"])
        runs.save(legacy.model_copy(update={"state": ResearchState.PARTIAL, "resumable": True}))
    restarted, _reopened, registry = engine_research_setup(tmp_path, factory, store)
    with restarted:
        registry.set_enabled("engine-a", True)
        replay = restarted.post("/api/research", headers=AUTH, json=payload)
        assert replay.status_code == 202
        assert replay.json()["researchId"] == legacy.id
        historical = restarted.get(f"/api/research/{legacy.id}", headers=AUTH).json()
        assert historical["allowedEngineIds"] is None
        assert historical["resumable"] is False
        resumed = restarted.post(f"/api/research/{legacy.id}/resume", headers=AUTH)
        assert resumed.status_code == 409
        assert resumed.json()["error"]["code"] == "RESEARCH_ENGINE_SNAPSHOT_MISSING"
        assert runs.get(legacy.id).allowed_engine_ids is None
        assert runs.get(legacy.id).usage == legacy.usage
        assert runs.list_attempts(legacy.id) == []
        assert repository.list_all() == []
        assert factory.requests == []


def test_research_queued_legacy_null_cannot_create_new_collection(tmp_path):
    factory = SequenceFactory([
        response(calls=[collection_call("legacy-new", "new legacy operation")]), response("finished"),
    ])
    store = FakeCredentialStore()
    client, repository, _registry = engine_research_setup(tmp_path, factory, store)
    with client:
        model_id = profile(client)
    runs = SQLiteResearchRepository(repository.path)
    legacy, _ = runs.create_or_get("Legacy queued.", "standard", model_id, "queued-legacy")
    restarted, _repository, _registry = engine_research_setup(tmp_path, factory, store)
    with restarted:
        detail = wait_for(restarted, legacy.id, "completed")
        assert detail["allowedEngineIds"] is None
        assert detail["taskSummary"]["tasksCreated"] == 0
        assert repository.list_all() == []
        tool_results = [message.tool_result for request in factory.requests for message in request.messages if message.role == "tool"]
        assert any(result is not None and result.success is False for result in tool_results)
