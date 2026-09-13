import asyncio
import ast
import json
import time

import pytest

from backend.result import ResultStatus
from backend.platforms import list_platforms
from backend.tool_registry import ToolCall, ToolRegistry, ToolRegistryError
from tests.test_results import make_result_service, make_task
from tests.test_tasks import FakeEngine, make_service, wait_for
from backend.task import TaskStatus
from backend.task_service import TaskService


def call(name, arguments=None, call_id="call-1"):
    return ToolCall(id=call_id, name=name, arguments=arguments or {})


def test_registered_tool_list_and_exact_allowlist(tmp_path):
    service, _ = make_service(tmp_path)
    registry = ToolRegistry(service)

    assert [tool.name for tool in registry.list()] == [
        "platform_search",
        "platform_detail",
        "platform_comments",
        "get_task_status",
        "query_results",
        "analyze_dataset",
        "generate_report",
    ]
    assert registry.get("platform_search").input_schema["additionalProperties"] is False
    with pytest.raises(ToolRegistryError) as error:
        registry.get("Platform_Search")
    assert error.value.code == "TOOL_NOT_FOUND"


def test_platform_tool_schemas_use_the_authoritative_platform_registry(tmp_path):
    service, _ = make_service(tmp_path)
    registry = ToolRegistry(service)

    for name, crawler_type, needs_comments in (
        ("platform_search", "search", False),
        ("platform_detail", "detail", False),
        ("platform_comments", "detail", True),
    ):
        expected = [
            definition for definition in list_platforms()
            if crawler_type in definition.crawler_types
            and (not needs_comments or definition.comments)
        ]
        platform = registry.get(name).input_schema["properties"]["platform"]
        assert platform["enum"] == [definition.id for definition in expected]
        assert all(definition.display_name in platform["description"] for definition in expected)
        assert "not a backend outage" in platform["description"]

    max_items = registry.get("platform_search").input_schema["properties"]["maxItems"]
    assert "Omit it" in max_items["description"]
    assert "bili >= 20" in max_items["description"]
    assert "xhs >= 1" in max_items["description"]
    task_id = registry.get("get_task_status").input_schema["properties"]["taskId"]
    assert "Do not invent IDs" in task_id["description"]


@pytest.mark.parametrize(
    "arguments",
    [
        {"platform": "xhs", "keywords": "ai", "extra": True},
        {"platform": "xhs"},
        {"platform": "xhs", "keywords": "ai", "maxItems": "many"},
        {"platform": "xhs", "keywords": "ai", "nested": {"bad": object()}},
        {"platform": "xhs", "keywords": "x" * 501},
    ],
)
def test_schema_validation_rejects_bad_arguments(tmp_path, arguments):
    service, _ = make_service(tmp_path)
    registry = ToolRegistry(service)

    result = asyncio.run(registry.execute(call("platform_search", arguments)))

    assert result.success is False
    assert result.error_code == "TOOL_INVALID_ARGUMENTS"


def test_unknown_tool_and_unavailable_capability_are_stable(tmp_path):
    service, _ = make_service(tmp_path)
    registry = ToolRegistry(service)

    unknown = asyncio.run(registry.execute(call("shell_exec")))
    invalid = asyncio.run(registry.execute(call("analyze_dataset")))

    assert unknown.error_code == "TOOL_NOT_FOUND"
    assert invalid.error_code == "TOOL_INVALID_ARGUMENTS"


def test_platform_search_success_uses_task_service_and_scheduler(tmp_path):
    engine = FakeEngine()
    service, _ = make_service(tmp_path, engine)
    registry = ToolRegistry(service)

    async def scenario():
        result = await registry.execute(call(
            "platform_search",
            {"platform": "xhs", "keywords": "AI", "maxItems": 1, "comments": True},
        ))
        assert result.success is True
        assert result.data["crawlerType"] == "search"
        task = await wait_for(service, result.data["taskId"], TaskStatus.RUNNING)
        assert task.configuration["input"] == "AI"
        assert engine.started == ["AI"]
        engine.finish(0)
        await wait_for(service, task.id, TaskStatus.COMPLETED)
        await service.shutdown()

    asyncio.run(scenario())


def test_platform_detail_and_comments_validate_platform_capabilities(tmp_path):
    service, _ = make_service(tmp_path)
    registry = ToolRegistry(service)

    detail = asyncio.run(registry.execute(call(
        "platform_detail",
        {"platform": "bili", "contentId": "BV1safe", "comments": True},
    )))
    comments = asyncio.run(registry.execute(call(
        "platform_comments",
        {"platform": "bili", "contentId": "BV1safe", "subComments": True},
    )))
    unsupported = asyncio.run(registry.execute(call(
        "platform_detail",
        {"platform": "missing", "contentId": "x"},
    )))

    assert detail.success is True
    assert comments.success is True
    assert unsupported.error_code == "TOOL_INVALID_ARGUMENTS"


def test_query_results_is_paginated_sanitized_and_bounded(tmp_path):
    result_service, repository, engine_root = make_result_service(tmp_path)
    task = make_task(repository, tmp_path)
    result_service.begin_capture(task)
    path = engine_root / "data" / "xhs" / "jsonl" / "search_contents_2026-09-07.jsonl"
    secret = "plaintext-hit-must-be-zero"
    path.parent.mkdir(parents=True)
    path.write_text(
        "\n".join(json.dumps({"note_id": str(i), "title": f"Needle {i}", "token": secret}) for i in range(3)) + "\n",
        encoding="utf-8",
    )
    result = result_service.finish_capture(task)
    service, _ = make_service(tmp_path)
    registry = ToolRegistry(service, result_service)

    page = asyncio.run(registry.execute(call(
        "query_results",
        {"taskId": task.id, "datasetId": result.files[0].id, "offset": 1, "limit": 1, "query": "needle"},
    )))

    assert page.success is True
    assert page.data["total"] == 3
    assert page.data["items"][0]["normalized"]["id"] == "1"
    assert secret not in json.dumps(page.data, ensure_ascii=False)
    assert ToolRegistry.MAX_DATA_CHARS


def test_task_status_wait_is_bounded_and_reveals_only_result_metadata():
    class ResultService:
        def get_task_result(self, task_id):
            assert task_id == "task-safe"
            return type("Result", (), {
                "status": ResultStatus.AVAILABLE,
                "files": [type("Dataset", (), {
                    "id": "dataset-safe", "dataset_type": "contents",
                    "format": "jsonl", "record_count": 1,
                })()],
            })()

    class Service:
        result_service = ResultService()

        def __init__(self):
            self.calls = 0

        async def get_task(self, task_id):
            self.calls += 1
            return type("Task", (), {
                "id": task_id,
                "platform": "xhs",
                "crawler_type": "search",
                "status": TaskStatus.RUNNING if self.calls == 1 else TaskStatus.COMPLETED,
                "error_code": None,
                "error_message": None,
            })()

    service = Service()
    result = asyncio.run(ToolRegistry(service).execute(call(
        "get_task_status", {"taskId": "task-safe", "waitSeconds": 0.01}
    )))

    assert result.success is True
    assert service.calls == 2
    assert result.data == {
        "taskId": "task-safe", "platform": "xhs", "crawlerType": "search",
        "status": "completed", "errorCode": None, "errorMessage": None,
        "resultReady": True, "resultStatus": "available",
        "datasets": [{
            "datasetId": "dataset-safe", "type": "contents", "format": "jsonl",
            "recordCount": 1,
        }],
    }


def test_task_status_result_lookup_does_not_block_cancellation():
    class ResultService:
        def get_task_result(self, _task_id):
            time.sleep(0.2)
            return None

    class Service:
        result_service = ResultService()

        async def get_task(self, task_id):
            return type("Task", (), {
                "id": task_id,
                "platform": "xhs",
                "crawler_type": "search",
                "status": TaskStatus.COMPLETED,
                "error_code": None,
                "error_message": None,
            })()

    async def scenario():
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(
                ToolRegistry(Service()).execute(call("get_task_status", {"taskId": "task-safe"})),
                timeout=0.05,
            )

    asyncio.run(scenario())


def test_unknown_task_status_id_is_invalid_arguments_not_a_service_failure():
    class Service:
        result_service = object()

        async def get_task(self, _task_id):
            raise KeyError("not exposed")

    result = asyncio.run(ToolRegistry(Service()).execute(call(
        "get_task_status", {"taskId": "guessed-id", "waitSeconds": 0}
    )))

    assert (result.success, result.error_code, result.error_message) == (
        False, "TOOL_INVALID_ARGUMENTS", "Task ID must come from a platform tool or the user."
    )


def test_handler_error_is_safe_and_cancelled_error_propagates(tmp_path):
    result_service, repository, _ = make_result_service(tmp_path)
    service = TaskService(repository, FakeEngine(), tmp_path / "data", result_service=result_service)
    registry = ToolRegistry(service, result_service)

    result = asyncio.run(registry.execute(call(
        "query_results",
        {"taskId": "missing", "datasetId": "missing"},
    )))
    assert result.error_code == "TOOL_EXECUTION_FAILED"
    assert "missing" not in (result.error_message or "")

    async def cancelled(_arguments):
        raise asyncio.CancelledError()

    registry.register(registry.get("platform_search").model_copy(update={"name": "cancel_test"}), type("EmptyInput", (__import__("pydantic").BaseModel,), {}), cancelled)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(registry.execute(call("cancel_test")))


def test_secret_redaction_and_oversized_result_protection(tmp_path):
    service, _ = make_service(tmp_path)
    registry = ToolRegistry(service)

    class EmptyInput(__import__("pydantic").BaseModel):
        pass

    def secret_result(_arguments):
        return {"api_key": "secret", "body": "x" * (ToolRegistry.MAX_DATA_CHARS + 1)}

    registry.register(
        registry.get("platform_search").model_copy(update={"name": "large_result"}),
        EmptyInput,
        secret_result,
    )
    result = asyncio.run(registry.execute(call("large_result")))

    assert result.success is True
    assert result.data == {"truncated": True, "maxChars": ToolRegistry.MAX_DATA_CHARS}


def test_tool_registry_architecture_does_not_import_forbidden_boundaries():
    tree = ast.parse(open("backend/tool_registry.py", encoding="utf-8").read())
    imported = {
        alias.name
        for node in ast.walk(tree)
        for alias in getattr(node, "names", [])
        if isinstance(node, (ast.Import, ast.ImportFrom))
    }
    assert not imported.intersection({
        "subprocess",
        "sqlite3",
        "pathlib",
        "backend.engine",
        ".engine",
        "backend.runtime",
        ".runtime",
    })
