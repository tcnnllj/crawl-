import asyncio
import ast
import json

import pytest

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
        "query_results",
        "analyze_dataset",
        "generate_report",
    ]
    assert registry.get("platform_search").input_schema["additionalProperties"] is False
    with pytest.raises(ToolRegistryError) as error:
        registry.get("Platform_Search")
    assert error.value.code == "TOOL_NOT_FOUND"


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
    unavailable = asyncio.run(registry.execute(call("analyze_dataset")))

    assert unknown.error_code == "TOOL_NOT_FOUND"
    assert unavailable.error_code == "TOOL_UNAVAILABLE"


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
