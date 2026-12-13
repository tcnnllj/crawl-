import json

import pytest
from fastapi.testclient import TestClient

from backend.api import create_app
from backend.credential_store import FakeCredentialStore
from backend.model_adapter import ModelProvider, ModelResponse
from backend.task_service import TaskService
from backend.tool_registry import ToolCall, ToolRegistry
from tests.test_analysis_service import dataset
from tests.test_research import AUTH, TOKEN, profile
from tests.test_tasks import FakeEngine


@pytest.mark.parametrize("location", [r"C:\private\notes.txt", "D:/private/notes.txt", "file:///private/notes.txt"])
def test_report_still_rejects_local_file_locations(location):
    from types import SimpleNamespace
    from backend.research import ResearchError
    from backend.research_kernel import ResearchKernelActions, _DatasetReport

    response = ModelResponse(provider=ModelProvider.OPENAI, model="test", finish_reason="stop", text=json.dumps({
        "title": "Local file", "summary": location,
        "findings": [{"text": "A record", "sourceIds": ["source_1"]}], "limitations": [],
    }))
    with pytest.raises(ResearchError) as failure:
        ResearchKernelActions._decode(response, _DatasetReport, SimpleNamespace(api_key=None))
    assert failure.value.code == "RESEARCH_MODEL_OUTPUT_UNSAFE"


class DatasetModel:
    def __init__(self, fenced=False):
        self.requests = []
        self.fenced = fenced

    async def complete(self, request):
        self.requests.append(request)
        text = json.dumps({
            "title": "Selected dataset", "summary": "A limited collected sample from https://example.com/.",
            "findings": [{"text": "The record contains a title.", "sourceIds": ["source_1"]}],
            "limitations": ["One dataset was selected."],
        })
        if self.fenced:
            text = f"```json\n{text}\n```"
        return ModelResponse(provider=ModelProvider.OPENAI, model="test", finish_reason="stop", text=text)


@pytest.mark.parametrize("fenced", [False, True])
def test_analyze_selected_legacy_dataset_without_version_binding_and_reload(tmp_path, fenced):
    results, task, dataset_id = dataset(tmp_path)
    model = DatasetModel(fenced=fenced)
    tasks = TaskService(results.task_repository, FakeEngine(), tmp_path / "data", result_service=results)
    app = create_app(tasks, TOKEN, credential_store=FakeCredentialStore(), model_adapter_factory=lambda _: model)
    with TestClient(app) as client:
        profile(client)
        created = client.post("/api/research", headers=AUTH, json={
            "question": "Describe the chosen data.", "mode": "explicit", "idempotencyKey": "datasets",
        })
        research_id = created.json()["researchId"]
        path = f"/api/research/{research_id}"
        payload = {"idempotencyKey": "analysis", "datasets": [{"taskId": task.id, "datasetId": dataset_id}]}
        response = client.post(path + "/analyze", headers=AUTH, json=payload)
        assert response.status_code == 200, response.text
        detail = response.json()
        assert detail["bindings"] == []
        assert detail["report"]["citations"] == [{
            "sourceId": "source_1", "taskId": task.id, "datasetId": dataset_id,
            "recordId": detail["modelRuns"][0]["manifest"]["records"][0]["recordId"],
        }]
        assert "Selected dataset" in detail["report"]["markdown"]
        assert "https://example.com/" in detail["report"]["markdown"]
        assert "https://example.test/0" in detail["report"]["markdown"]
        assert "dataset-secret" not in detail["report"]["markdown"]
        model_input = json.loads(model.requests[0].messages[-1].content)
        assert set(model_input) == {"question", "limitations", "records", "responseSchema"}
        assert model_input["question"] == "Describe the chosen data."
        assert model_input["records"] == [{
            "sourceId": record["sourceId"], "projection": record["projection"],
        } for record in detail["modelRuns"][0]["manifest"]["records"]]
        assert client.get(path, headers=AUTH).json()["usage"]["modelCalls"] == 1
        assert client.post(path + "/analyze", headers=AUTH, json=payload).json()["report"] == detail["report"]
        assert len(model.requests) == 1
    restarted = create_app(tasks, TOKEN, credential_store=FakeCredentialStore(), model_adapter_factory=lambda _: model)
    with TestClient(restarted) as client:
        assert client.get(path + "/kernel", headers=AUTH).json()["report"] == detail["report"]


def test_dataset_validation_and_example_tool_use_result_service(tmp_path):
    import asyncio

    results, task, dataset_id = dataset(tmp_path)
    tasks = TaskService(results.task_repository, FakeEngine(), tmp_path / "data", result_service=results)
    registry = ToolRegistry(tasks)
    output = asyncio.run(registry.execute(ToolCall(id="overview", name="dataset_overview", arguments={
        "taskId": task.id, "datasetId": dataset_id,
    })))
    assert output.success and output.data["recordCount"] > 0
    assert output.data["sampleCount"] == len(output.data["titles"])
    model = DatasetModel()
    with TestClient(create_app(tasks, TOKEN, credential_store=FakeCredentialStore(),
                               model_adapter_factory=lambda _: model)) as client:
        profile(client)
        research_id = client.post("/api/research", headers=AUTH, json={
            "question": "Describe data.", "mode": "explicit", "idempotencyKey": "bad-dataset",
        }).json()["researchId"]
        path = f"/api/research/{research_id}/analyze"
        assert client.post(path, headers=AUTH, json={"datasets": []}).status_code == 400
        duplicate = {"taskId": task.id, "datasetId": dataset_id}
        assert client.post(path, headers=AUTH, json={"datasets": [duplicate, duplicate]}).status_code == 400
        assert model.requests == []
