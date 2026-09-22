import asyncio
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.api import create_app
from backend.credential_store import FakeCredentialStore
from backend.model_adapter import ModelProvider, ModelResponse
from backend.research import (
    ResearchBudget,
    ResearchBudgetExceeded,
    ResearchPhase,
    ResearchState,
    SQLiteResearchRepository,
    default_budget,
)
from backend.contract import CrawlerRequest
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

        def unavailable(*_args):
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
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 10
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
