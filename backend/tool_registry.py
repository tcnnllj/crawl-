from __future__ import annotations

import asyncio
import json
from typing import Any, Awaitable, Callable

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .contract import CrawlerRequest
from .engine import EngineHealth, InstallationStatus
from .safe_serializer import SafePolicy, project
from .model_capabilities import DEFAULT_MODEL_RESOURCE_LIMITS
from .platforms import list_platforms
from .result import ResultError, ResultNotFoundError
from .task import TERMINAL_STATUSES
from .task_service import TaskBusyError, TaskService


class ToolDefinition(BaseModel):
    model_config = ConfigDict(
        populate_by_name=True, extra="forbid", frozen=True, hide_input_in_errors=True
    )

    name: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")
    description: str = Field(min_length=1, max_length=2000)
    input_schema: dict[str, Any] = Field(alias="inputSchema")


class ToolCall(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    id: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=64)
    arguments: dict[str, Any] = Field(default_factory=dict)


class ToolResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    call_id: str = Field(alias="callId")
    tool_name: str = Field(alias="toolName")
    success: bool
    data: Any = None
    error_code: str | None = Field(default=None, alias="errorCode")
    error_message: str | None = Field(default=None, alias="errorMessage")


class ToolRegistryError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


ToolHandler = Callable[[BaseModel], Awaitable[Any] | Any]


class _PlatformSearchInput(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    platform: str
    engine_id: str | None = Field(default=None, alias="engineId", max_length=128)
    keywords: str = Field(min_length=1, max_length=500)
    max_items: int | None = Field(default=None, ge=1, le=200, alias="maxItems")
    comments: bool = False
    sub_comments: bool = Field(False, alias="subComments")


class _PlatformDetailInput(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    platform: str
    engine_id: str | None = Field(default=None, alias="engineId", max_length=128)
    content_id: str = Field(alias="contentId", min_length=1, max_length=8192)
    comments: bool = False
    sub_comments: bool = Field(False, alias="subComments")


class _PlatformCommentsInput(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    platform: str
    engine_id: str | None = Field(default=None, alias="engineId", max_length=128)
    content_id: str = Field(alias="contentId", min_length=1, max_length=8192)
    sub_comments: bool = Field(False, alias="subComments")


class _QueryResultsInput(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    task_id: str = Field(alias="taskId", min_length=1, max_length=128)
    dataset_id: str = Field(alias="datasetId", min_length=1, max_length=128)
    offset: int = Field(0, ge=0)
    limit: int = Field(20, ge=1, le=50)
    query: str = Field("", max_length=200)


class _TaskStatusInput(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    task_id: str = Field(
        alias="taskId", min_length=1, max_length=128,
        description=(
            "Use a taskId returned by a platform tool or explicitly supplied by the user. "
            "Do not invent IDs or use this tool as a backend health check."
        ),
    )
    wait_seconds: float = Field(30, alias="waitSeconds", ge=0, le=120)


class _AnalyzeDatasetInput(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    task_id: str = Field(alias="taskId", min_length=1, max_length=128)
    dataset_id: str = Field(alias="datasetId", min_length=1, max_length=128)
    analysis_goal: str = Field(alias="analysisGoal", min_length=1, max_length=2_000)
    max_records: int = Field(200, alias="maxRecords", ge=1, le=200)
    timeout_seconds: float = Field(120, alias="timeoutSeconds", gt=0, le=600)


class _GenerateReportInput(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    analysis: dict[str, Any]
    timeout_seconds: float = Field(120, alias="timeoutSeconds", gt=0, le=600)


class _RegisteredTool:
    def __init__(
        self,
        definition: ToolDefinition,
        input_model: type[BaseModel],
        handler: ToolHandler | None = None,
    ) -> None:
        self.definition = definition
        self.input_model = input_model
        self.handler = handler


class ToolRegistry:
    MAX_DATA_CHARS = 50_000
    MAX_ARGUMENT_BYTES = DEFAULT_MODEL_RESOURCE_LIMITS.max_tool_argument_bytes
    TASK_STATUS_POLL_SECONDS = 1

    def __init__(
        self, task_service: TaskService, result_service=None, analysis_service=None, research_context=None
    ):
        self.task_service = task_service
        self.result_service = result_service or task_service.result_service
        self.analysis_service = analysis_service
        # This is server-owned execution context.  It is deliberately absent
        # from every model-visible input schema.
        self.research_context = research_context
        self._tools: dict[str, _RegisteredTool] = {}
        self.register(
            _definition(
                "platform_search",
                "Create and queue a search on a supported platform. The platform schema lists the only "
                "valid IDs; this product does not search arbitrary external sites. Returns taskId, which "
                "can be passed to get_task_status to wait for results. A request outside that list is an "
                "unsupported scope, not a backend outage.",
                _PlatformSearchInput,
            ),
            _PlatformSearchInput,
            self._platform_search,
        )
        self.register(
            _definition(
                "platform_detail",
                "Create and queue a detail task on a supported platform. Use only the platform IDs in "
                "the schema. Returns taskId, which can be passed to get_task_status.",
                _PlatformDetailInput,
            ),
            _PlatformDetailInput,
            self._platform_detail,
        )
        self.register(
            _definition(
                "platform_comments",
                "Create and queue a comment task on a supported platform. Use only the platform IDs in "
                "the schema. Returns taskId, which can be passed to get_task_status.",
                _PlatformCommentsInput,
            ),
            _PlatformCommentsInput,
            self._platform_comments,
        )
        engine_registry = getattr(task_service, "engine_registry", None)
        engines = engine_registry.definitions() if engine_registry is not None else []
        allowed_engine_ids = (
            research_context.repository.get(research_context.research_id).allowed_engine_ids or ()
            if research_context is not None else None
        )
        for name in ("platform_search", "platform_detail", "platform_comments"):
            operation = "search" if name == "platform_search" else "detail"
            candidates = [
                engine for engine in engines
                if engine.enabled and engine.installation_status is InstallationStatus.INSTALLED
                and engine.health is not EngineHealth.UNHEALTHY
                and (allowed_engine_ids is None or engine.engine_id in allowed_engine_ids)
                and any(capability.operation == operation for capability in engine.capabilities)
            ]
            choices = "; ".join(
                f"{engine.engine_id} ({', '.join(sorted({capability.platform for capability in engine.capabilities if capability.operation == operation}))})"
                for engine in candidates
            )
            self.get(name).input_schema["properties"]["engineId"].update(
                enum=[engine.engine_id for engine in candidates] + [None],
                description=(
                    "Optional. Select an installed engine ID, or omit for automatic selection. "
                    f"Available engines and platforms: {choices or 'none'}."
                ),
            )
        self.register(
            _definition(
                "get_task_status",
                "Wait a bounded time for one task created by a platform tool (or explicitly supplied by "
                "the user) and discover its sanitized result datasets. It is not a backend health check.",
                _TaskStatusInput,
            ),
            _TaskStatusInput,
            self._get_task_status,
        )
        self.register(
            _definition("query_results", "Read one sanitized, paginated Result Center dataset.", _QueryResultsInput),
            _QueryResultsInput,
            self._query_results,
        )
        self.register(
            _definition("analyze_dataset", "Analyze one bounded, sanitized Result Center dataset.", _AnalyzeDatasetInput),
            _AnalyzeDatasetInput,
            self._analyze_dataset,
        )
        self.register(
            _definition("generate_report", "Generate a sourced Markdown report from a prior analysis.", _GenerateReportInput),
            _GenerateReportInput,
            self._generate_report,
        )
        from .research_tools import register_tools
        register_tools(self)

    def bind_model(self, model) -> None:
        """Lazily bind AI-4 to the Runtime model without adding a second Agent loop."""
        if self.analysis_service is None and self.result_service is not None:
            from .analysis_service import AnalysisService
            self.analysis_service = AnalysisService(model, self.result_service)

    def register(
        self,
        definition: ToolDefinition,
        input_model: type[BaseModel],
        handler: ToolHandler | None = None,
    ) -> None:
        if definition.name in self._tools:
            raise ToolRegistryError("TOOL_FORBIDDEN", "Tool is already registered.")
        self._tools[definition.name] = _RegisteredTool(definition, input_model, handler)

    def list(self) -> list[ToolDefinition]:
        return [tool.definition for tool in self._tools.values()]

    def get(self, name: str) -> ToolDefinition:
        return self._tool(name).definition

    def validate_call(self, call: ToolCall) -> BaseModel:
        tool = self._tool(call.name)
        try:
            if len(json.dumps(call.arguments, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) > self.MAX_ARGUMENT_BYTES:
                raise ToolRegistryError("TOOL_INVALID_ARGUMENTS", "Tool arguments are invalid.")
            return tool.input_model.model_validate(call.arguments)
        except (TypeError, ValueError, ValidationError) as exc:
            raise ToolRegistryError("TOOL_INVALID_ARGUMENTS", "Tool arguments are invalid.") from exc

    async def execute(self, call: ToolCall) -> ToolResult:
        try:
            tool = self._tool(call.name)
            arguments = self.validate_call(call)
            if tool.handler is None:
                raise ToolRegistryError("TOOL_UNAVAILABLE", "Tool is unavailable in this phase.")
            data = tool.handler(arguments)
            if hasattr(data, "__await__"):
                data = await data
            return ToolResult(callId=call.id, toolName=call.name, success=True, data=_bounded(data, self.MAX_DATA_CHARS))
        except asyncio.CancelledError:
            raise
        except ToolRegistryError as exc:
            return ToolResult(
                callId=call.id,
                toolName=call.name,
                success=False,
                errorCode=exc.code,
                errorMessage=str(exc),
            )
        except ValidationError as exc:
            unsupported = any(error.get("type") == "unsupported_capability" for error in exc.errors())
            code = "TOOL_UNAVAILABLE" if unsupported else "TOOL_INVALID_ARGUMENTS"
            message = "Tool capability is unavailable." if unsupported else "Tool arguments are invalid."
            return ToolResult(
                callId=call.id,
                toolName=call.name,
                success=False,
                errorCode=code,
                errorMessage=message,
            )
        except (KeyError, ResultError):
            return ToolResult(
                callId=call.id,
                toolName=call.name,
                success=False,
                errorCode="TOOL_EXECUTION_FAILED",
                errorMessage="Tool execution failed.",
            )
        except TaskBusyError:
            return ToolResult(
                callId=call.id,
                toolName=call.name,
                success=False,
                errorCode="TOOL_BUSY",
                errorMessage="Crawler is currently busy.",
            )
        except Exception as exc:
            if getattr(exc, "code", None) == "RESEARCH_BUDGET_REACHED":
                return ToolResult(
                    callId=call.id, toolName=call.name, success=False,
                    errorCode="RESEARCH_BUDGET_REACHED", errorMessage="Research budget was reached.",
                )
            if getattr(exc, "code", None) in {
                "ANALYSIS_INVALID_INPUT", "ANALYSIS_DATA_TOO_LARGE", "ANALYSIS_MODEL_ERROR",
                "ANALYSIS_RESPONSE_INVALID", "REPORT_INVALID_INPUT", "REPORT_MODEL_ERROR",
                "REPORT_RESPONSE_INVALID", "REPORT_SOURCE_INVALID",
            }:
                return ToolResult(
                    callId=call.id, toolName=call.name, success=False,
                    errorCode=exc.code, errorMessage="Analysis or report processing failed.",
                )
            return ToolResult(
                callId=call.id,
                toolName=call.name,
                success=False,
                errorCode="TOOL_EXECUTION_FAILED",
                errorMessage="Tool execution failed.",
            )

    def _tool(self, name: str) -> _RegisteredTool:
        try:
            return self._tools[name]
        except KeyError as exc:
            raise ToolRegistryError("TOOL_NOT_FOUND", "Tool is not registered.") from exc

    async def _platform_search(self, value: _PlatformSearchInput) -> dict:
        request_data = dict(
            platform=value.platform,
            crawlerType="search",
            input=value.keywords,
            saveOption="jsonl",
        )
        if "max_items" in value.model_fields_set:
            request_data["maxItems"] = value.max_items
        if "comments" in value.model_fields_set:
            request_data["comments"] = value.comments
        if "sub_comments" in value.model_fields_set:
            request_data["subComments"] = value.sub_comments
        request = CrawlerRequest(**request_data)
        return _task(await self._create_collection_task("platform_search", value, request))

    async def _platform_detail(self, value: _PlatformDetailInput) -> dict:
        request_data = dict(
            platform=value.platform,
            crawlerType="detail",
            input=value.content_id,
            maxItems=1,
            saveOption="jsonl",
        )
        if "comments" in value.model_fields_set:
            request_data["comments"] = value.comments
        if "sub_comments" in value.model_fields_set:
            request_data["subComments"] = value.sub_comments
        request = CrawlerRequest(**request_data)
        return _task(await self._create_collection_task("platform_detail", value, request))

    async def _platform_comments(self, value: _PlatformCommentsInput) -> dict:
        request = CrawlerRequest(
            platform=value.platform,
            crawlerType="detail",
            input=value.content_id,
            maxItems=1,
            comments=True,
            subComments=value.sub_comments,
            saveOption="jsonl",
        )
        return _task(await self._create_collection_task("platform_comments", value, request))

    async def _create_collection_task(self, tool_name: str, value: BaseModel, request: CrawlerRequest):
        if self.research_context is not None:
            return await self.research_context.create_collection_task(
                self.task_service, tool_name, value, request
            )
        engine_id = value.engine_id
        return await self.task_service.create_task(
            request, auto_start=True, allowed_engine_ids=[engine_id] if engine_id else None,
        )

    async def _get_task_status(self, value: _TaskStatusInput) -> dict:
        if self.result_service is None:
            raise ToolRegistryError("TOOL_UNAVAILABLE", "Result service is unavailable.")
        deadline = asyncio.get_running_loop().time() + value.wait_seconds
        while True:
            try:
                task = await self.task_service.get_task(value.task_id)
            except KeyError:
                raise ToolRegistryError(
                    "TOOL_INVALID_ARGUMENTS", "Task ID must come from a platform tool or the user."
                ) from None
            result = None
            if task.status in TERMINAL_STATUSES:
                try:
                    result = await asyncio.to_thread(self.result_service.get_task_result, task.id)
                except ResultNotFoundError:
                    pass
            if result is not None or asyncio.get_running_loop().time() >= deadline:
                return _task_status(task, result)
            await asyncio.sleep(min(
                self.TASK_STATUS_POLL_SECONDS,
                deadline - asyncio.get_running_loop().time(),
            ))

    async def _query_results(self, value: _QueryResultsInput) -> dict:
        if self.result_service is None:
            raise ToolRegistryError("TOOL_UNAVAILABLE", "Result service is unavailable.")
        records, total = await asyncio.to_thread(
            self.result_service.get_records,
            value.task_id, value.dataset_id, value.offset, value.limit, value.query,
        )
        return {
            "taskId": value.task_id,
            "datasetId": value.dataset_id,
            "offset": value.offset,
            "limit": value.limit,
            "total": total,
            "items": [
                {
                    "normalized": record.normalized,
                    "raw": record.raw,
                    "evidence": (
                        evidence.as_dict()
                        if (evidence := getattr(record, "evidence", None)) else None
                    ),
                }
                for record in records
            ],
        }

    async def _analyze_dataset(self, value: _AnalyzeDatasetInput) -> dict:
        if self.analysis_service is None:
            raise ToolRegistryError("TOOL_UNAVAILABLE", "Analysis service is unavailable.")
        from .analysis_service import AnalysisRequest
        result = await self.analysis_service.analyze(AnalysisRequest(**value.model_dump(by_alias=True)))
        return result.model_dump(by_alias=True, exclude_none=True)

    async def _generate_report(self, value: _GenerateReportInput) -> dict:
        if self.analysis_service is None:
            raise ToolRegistryError("TOOL_UNAVAILABLE", "Analysis service is unavailable.")
        from .analysis_service import AnalysisResult
        try:
            analysis = AnalysisResult.model_validate(value.analysis)
        except ValidationError:
            from .analysis_service import AnalysisServiceError
            raise AnalysisServiceError("REPORT_INVALID_INPUT") from None
        result = await self.analysis_service.generate_report(analysis, value.timeout_seconds)
        return result.model_dump(by_alias=True, exclude_none=True)


def _definition(name: str, description: str, model: type[BaseModel]) -> ToolDefinition:
    schema = model.model_json_schema(by_alias=True)
    if name in {"platform_search", "platform_detail", "platform_comments"}:
        crawler_type = "search" if name == "platform_search" else "detail"
        platforms = [
            definition
            for definition in list_platforms()
            if crawler_type in definition.crawler_types
            and (name != "platform_comments" or definition.comments)
        ]
        platform_names = ", ".join(
            f"{definition.id} ({definition.display_name})" for definition in platforms
        )
        schema["properties"]["platform"].update(
            enum=[definition.id for definition in platforms],
            description=(
                f"Use only one supported platform ID: {platform_names}. Requests outside this list are "
                "unsupported, not a backend outage."
            ),
        )
        if name == "platform_search":
            minimums = "; ".join(
                f"{definition.id} >= {definition.search_min_items}" for definition in platforms
            )
            schema["properties"]["maxItems"]["description"] = (
                "Optional. Omit it to use the selected platform default. If supplied, use 1..200 and "
                f"respect these platform minimums: {minimums}."
            )
    return ToolDefinition(
        name=name,
        description=description,
        inputSchema=schema,
    )


def _task(task) -> dict:
    return {
        "taskId": task.id,
        "platform": task.platform,
        "crawlerType": task.crawler_type,
        "status": task.status.value,
        "errorCode": task.error_code,
        "errorMessage": task.error_message,
    }


def _task_status(task, result=None) -> dict:
    data = _task(task)
    data["resultReady"] = result is not None
    if result is not None:
        data["resultStatus"] = result.status.value
        data["datasets"] = [
            {
                "datasetId": dataset.id,
                "type": dataset.dataset_type,
                "format": dataset.format,
                "recordCount": dataset.record_count,
            }
            for dataset in result.files
        ]
    return data


def _bounded(value: Any, max_chars: int) -> Any:
    """Sanitize through the single SafeSerializer boundary, then enforce the
    tool-result char budget (a truncated walk degrades to the honest marker)."""
    projection = project(
        value,
        policy=SafePolicy(
            max_string_bytes=max_chars,
            max_total_bytes=max_chars,
        ),
    )
    safe = projection.value
    text = str(safe)
    if projection.truncated or len(text) > max_chars:
        return {"truncated": True, "maxChars": max_chars}
    return safe
