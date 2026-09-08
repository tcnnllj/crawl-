from __future__ import annotations

import asyncio
from typing import Any, Awaitable, Callable

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .contract import CrawlerRequest, sanitize_recursive
from .result import ResultError
from .task_service import TaskService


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
    keywords: str = Field(min_length=1, max_length=500)
    max_items: int | None = Field(default=None, ge=1, le=200, alias="maxItems")
    comments: bool = False
    sub_comments: bool = Field(False, alias="subComments")


class _PlatformDetailInput(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    platform: str
    content_id: str = Field(alias="contentId", min_length=1, max_length=8192)
    comments: bool = False
    sub_comments: bool = Field(False, alias="subComments")


class _PlatformCommentsInput(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    platform: str
    content_id: str = Field(alias="contentId", min_length=1, max_length=8192)
    sub_comments: bool = Field(False, alias="subComments")


class _QueryResultsInput(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    task_id: str = Field(alias="taskId", min_length=1, max_length=128)
    dataset_id: str = Field(alias="datasetId", min_length=1, max_length=128)
    offset: int = Field(0, ge=0)
    limit: int = Field(20, ge=1, le=50)
    query: str = Field("", max_length=200)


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

    def __init__(self, task_service: TaskService, result_service=None, analysis_service=None):
        self.task_service = task_service
        self.result_service = result_service or task_service.result_service
        self.analysis_service = analysis_service
        self._tools: dict[str, _RegisteredTool] = {}
        self.register(
            _definition("platform_search", "Create and queue a platform search task.", _PlatformSearchInput),
            _PlatformSearchInput,
            self._platform_search,
        )
        self.register(
            _definition("platform_detail", "Create and queue a platform detail task.", _PlatformDetailInput),
            _PlatformDetailInput,
            self._platform_detail,
        )
        self.register(
            _definition("platform_comments", "Create and queue a platform comment task.", _PlatformCommentsInput),
            _PlatformCommentsInput,
            self._platform_comments,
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
            return tool.input_model.model_validate(call.arguments)
        except ValidationError as exc:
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
        except Exception as exc:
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
        data = value.model_dump(by_alias=True, exclude_none=True)
        request_data = dict(
            platform=data["platform"],
            crawlerType="search",
            input=data["keywords"],
            comments=data["comments"],
            subComments=data["subComments"],
            saveOption="jsonl",
        )
        if "maxItems" in data:
            request_data["maxItems"] = data["maxItems"]
        request = CrawlerRequest(**request_data)
        return _task(await self.task_service.create_task(request, auto_start=True))

    async def _platform_detail(self, value: _PlatformDetailInput) -> dict:
        data = value.model_dump(by_alias=True)
        request = CrawlerRequest(
            platform=data["platform"],
            crawlerType="detail",
            input=data["contentId"],
            maxItems=1,
            comments=data["comments"],
            subComments=data["subComments"],
            saveOption="jsonl",
        )
        return _task(await self.task_service.create_task(request, auto_start=True))

    async def _platform_comments(self, value: _PlatformCommentsInput) -> dict:
        data = value.model_dump(by_alias=True)
        request = CrawlerRequest(
            platform=data["platform"],
            crawlerType="detail",
            input=data["contentId"],
            maxItems=1,
            comments=True,
            subComments=data["subComments"],
            saveOption="jsonl",
        )
        return _task(await self.task_service.create_task(request, auto_start=True))

    def _query_results(self, value: _QueryResultsInput) -> dict:
        if self.result_service is None:
            raise ToolRegistryError("TOOL_UNAVAILABLE", "Result service is unavailable.")
        records, total = self.result_service.get_records(
            value.task_id, value.dataset_id, value.offset, value.limit, value.query
        )
        return {
            "taskId": value.task_id,
            "datasetId": value.dataset_id,
            "offset": value.offset,
            "limit": value.limit,
            "total": total,
            "items": [
                {"normalized": record.normalized, "raw": record.raw}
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
    return ToolDefinition(
        name=name,
        description=description,
        inputSchema=model.model_json_schema(by_alias=True),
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


def _bounded(value: Any, max_chars: int) -> Any:
    safe = sanitize_recursive(value)
    text = str(safe)
    if len(text) <= max_chars:
        return safe
    return {"truncated": True, "maxChars": max_chars}
