from __future__ import annotations

import asyncio
import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .contract import redact_text, sanitize_recursive
from .model_adapter import ModelAdapter, ModelAdapterError, ModelMessage, ModelRequest
from .model_capabilities import ModelFinish
from .tool_registry import ToolCall, ToolRegistry, ToolResult


class AgentRuntimeError(RuntimeError):
    def __init__(self, code: str):
        super().__init__("Agent request or runtime limit is invalid.")
        self.code = code


class AgentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    prompt: str = Field(min_length=1, max_length=1_000_000, repr=False)
    max_steps: int = Field(8, ge=1, le=20, strict=True)
    system_instruction: str | None = Field(
        default=None, min_length=1, max_length=1_000_000, repr=False
    )
    timeout_seconds: float = Field(300, gt=0, le=600)

    def __init__(self, **data):
        try:
            super().__init__(**data)
        except ValidationError:
            raise AgentRuntimeError("AGENT_REQUEST_INVALID") from None


class AgentResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    text: str = ""
    status: Literal["completed", "incomplete", "error"]
    steps: int
    tool_calls_count: int
    error_code: str | None = None
    model_error_code: str | None = None


_MODEL_ERROR_CODES = frozenset({
    "MODEL_INVALID_CONFIG", "MODEL_REQUEST_INVALID", "MODEL_TIMEOUT",
    "MODEL_NETWORK_ERROR", "MODEL_RESPONSE_INVALID", "MODEL_AUTH_FAILED",
    "MODEL_RATE_LIMITED", "MODEL_SERVICE_ERROR", "MODEL_REQUEST_REJECTED",
    "MODEL_RESPONSE_TOO_LARGE", "MODEL_STREAM_TOO_LARGE", "MODEL_STREAM_EVENT_TOO_LARGE",
    "MODEL_MEDIA_INVALID", "MODEL_MEDIA_COUNT_EXCEEDED", "MODEL_MEDIA_TOO_LARGE",
    "MODEL_MEDIA_TOTAL_TOO_LARGE", "MODEL_STRUCTURED_PAYLOAD_TOO_LARGE",
    "MODEL_STRUCTURED_OUTPUT_INVALID", "MODEL_TOOL_ARGUMENT_TOO_LARGE",
    "MODEL_CAPABILITY_UNSUPPORTED", "MODEL_FINISH_UNKNOWN", "MODEL_OUTPUT_REFUSED",
    "MODEL_OUTPUT_CANCELLED",
})
_TOOL_ERROR_CODES = frozenset({
    "TOOL_NOT_FOUND", "TOOL_INVALID_ARGUMENTS", "TOOL_UNAVAILABLE",
    "TOOL_EXECUTION_FAILED", "TOOL_FORBIDDEN", "TOOL_BUSY",
})


def _safe_tool_error_message(call: ToolCall, error_code: str | None) -> str:
    if error_code == "TOOL_INVALID_ARGUMENTS":
        if call.name in {"platform_search", "platform_detail", "platform_comments"}:
            return "Use only the platform IDs and input constraints in this tool's schema."
        if call.name == "get_task_status":
            return "Use a taskId returned by a platform tool or explicitly supplied by the user; this is not a health check."
    return "Tool call failed."


async def _checkpoint(deadline: float) -> None:
    await asyncio.sleep(0)
    if asyncio.get_running_loop().time() >= deadline:
        raise TimeoutError


class AgentRuntime:
    """One in-memory run; the bound adapter and registry own all external actions."""

    MAX_TOOL_CALLS_PER_STEP = 8
    MAX_CONTEXT_CHARS = 200_000
    MAX_OUTPUT_TOKENS = 4_096

    def __init__(self, model: ModelAdapter, registry: ToolRegistry):
        self.model = model
        self.registry = registry
        self.registry.bind_model(model)

    def _check_context(self, messages, tools) -> None:
        # ponytail: JSON character budget, not a token estimate; no tokenizer needed in AI-3.
        size = len(json.dumps({
            "messages": [message.model_dump(mode="json", exclude_none=True) for message in messages],
            "tools": [tool.model_dump(mode="json") for tool in tools],
        }, ensure_ascii=False, separators=(",", ":")))
        if size > self.MAX_CONTEXT_CHARS:
            raise AgentRuntimeError("AGENT_CONTEXT_LIMIT")

    async def run(self, request: AgentRequest) -> AgentResponse:
        steps = tool_calls_count = 0
        model_error_code = None
        try:
            deadline = asyncio.get_running_loop().time() + request.timeout_seconds
            async with asyncio.timeout_at(deadline):
                messages = []
                if request.system_instruction:
                    messages.append(ModelMessage(
                        role="system", content=redact_text(request.system_instruction)
                    ))
                messages.append(ModelMessage(role="user", content=redact_text(request.prompt)))
                for _ in range(request.max_steps):
                    # A checkpoint also honors cancellation/deadlines for immediately-ready handlers.
                    await _checkpoint(deadline)
                    tools = self.registry.list()
                    self._check_context(messages, tools)
                    model_request = ModelRequest(
                        messages=list(messages), tools=tools, max_tokens=self.MAX_OUTPUT_TOKENS
                    )
                    await _checkpoint(deadline)
                    steps += 1
                    response = await self.model.complete(model_request)
                    await _checkpoint(deadline)
                    if len(response.text) > self.MAX_CONTEXT_CHARS:
                        raise AgentRuntimeError("AGENT_CONTEXT_LIMIT")
                    if response.finish is ModelFinish.TRUNCATED:
                        return AgentResponse(
                            text=redact_text(response.text), status="incomplete",
                            steps=steps, tool_calls_count=tool_calls_count,
                            error_code="AGENT_MODEL_TRUNCATED",
                            model_error_code="MODEL_OUTPUT_TRUNCATED",
                        )
                    if response.finish is ModelFinish.CONTENT_FILTERED_OR_REFUSED:
                        raise ModelAdapterError("MODEL_OUTPUT_REFUSED", "Model output was refused.")
                    if response.finish is ModelFinish.CANCELLED:
                        raise ModelAdapterError("MODEL_OUTPUT_CANCELLED", "Model output was cancelled.")
                    if response.finish is not ModelFinish.COMPLETE and response.finish is not ModelFinish.TOOL_CALL:
                        raise ModelAdapterError("MODEL_FINISH_UNKNOWN", "Model output did not finish safely.")
                    if not response.tool_calls:
                        if response.finish is not ModelFinish.COMPLETE:
                            raise ModelAdapterError("MODEL_RESPONSE_INVALID", "Model response cannot finish with tools.")
                        if not response.text:
                            raise ModelAdapterError("MODEL_RESPONSE_INVALID", "Model response is empty.")
                        text = redact_text(response.text)
                        await _checkpoint(deadline)
                        return AgentResponse(
                            text=text, status="completed",
                            steps=steps, tool_calls_count=tool_calls_count,
                        )
                    if response.finish is not ModelFinish.TOOL_CALL:
                        raise ModelAdapterError("MODEL_RESPONSE_INVALID", "Model response cannot execute tools.")
                    if len(response.tool_calls) > self.MAX_TOOL_CALLS_PER_STEP:
                        raise AgentRuntimeError("AGENT_TOOL_CALL_LIMIT")
                    safe_calls = [
                        ToolCall.model_validate(sanitize_recursive(call.model_dump(mode="json")))
                        for call in response.tool_calls
                    ]
                    if len({call.id for call in safe_calls}) != len(safe_calls):
                        raise ModelAdapterError("MODEL_RESPONSE_INVALID", "Tool call IDs are duplicated.")
                    messages.append(ModelMessage(
                        role="assistant", content=redact_text(response.text), tool_calls=safe_calls
                    ))
                    self._check_context(messages, tools)
                    for safe_call in safe_calls:
                        await _checkpoint(deadline)
                        tool_calls_count += 1
                        result = await self.registry.execute(safe_call)
                        await _checkpoint(deadline)
                        # Correlation comes from the call, never from handler output.
                        if result.success:
                            safe_result = ToolResult(
                                callId=safe_call.id, toolName=safe_call.name, success=True,
                                data=sanitize_recursive(result.data),
                            )
                        else:
                            safe_result = ToolResult(
                                callId=safe_call.id, toolName=safe_call.name, success=False,
                                errorCode=(result.error_code if result.error_code in _TOOL_ERROR_CODES
                                           else "TOOL_EXECUTION_FAILED"),
                                errorMessage=_safe_tool_error_message(safe_call, result.error_code),
                            )
                        messages.append(ModelMessage(role="tool", tool_result=safe_result))
                        self._check_context(messages, tools)
                await _checkpoint(deadline)
                raise AgentRuntimeError("AGENT_STEP_LIMIT")
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            error_code = "AGENT_TIMEOUT"
        except ModelAdapterError as exc:
            error_code = "AGENT_MODEL_ERROR"
            if exc.code in _MODEL_ERROR_CODES:
                model_error_code = exc.code
        except AgentRuntimeError as exc:
            error_code = exc.code
        except Exception:
            error_code = "AGENT_ERROR"
        return AgentResponse(
            status="error", steps=steps, tool_calls_count=tool_calls_count,
            error_code=error_code, model_error_code=model_error_code,
        )
