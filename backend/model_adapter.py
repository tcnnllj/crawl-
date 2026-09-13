from __future__ import annotations

import asyncio
import json
from enum import Enum
from ipaddress import ip_address
from typing import AsyncIterator, Literal
from urllib.parse import quote, urlsplit

import httpx
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    ValidationError,
    field_validator,
    model_validator,
)

from .contract import redact_text, sanitize_recursive
from .tool_registry import ToolCall, ToolDefinition, ToolResult


class ModelAdapterError(RuntimeError):
    def __init__(self, code: str, message: str, status_code: int | None = None):
        super().__init__(message)
        self.code = code
        self.status_code = status_code


class ModelProvider(str, Enum):
    OPENAI = "openai"
    QWEN = "qwen"
    DEEPSEEK = "deepseek"
    CLAUDE = "claude"
    GEMINI = "gemini"
    CUSTOM = "custom"


def normalize_model_api_key(value: str) -> str:
    """Keep credential input rules shared by the adapter and model settings."""
    value = value.strip()
    if len(value) > 16_384 or any(
        ord(character) < 33 or ord(character) > 126 for character in value
    ):
        raise ValueError("API key is invalid")
    return value


class ModelConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    provider: ModelProvider
    model: str = Field(min_length=1, max_length=256)
    api_key: SecretStr | None = Field(default=None, repr=False)
    endpoint: str | None = Field(default=None, max_length=2048)
    timeout_seconds: float = Field(60, gt=0, le=600)

    def __init__(self, **data):
        try:
            super().__init__(**data)
        except ValidationError:
            raise ModelAdapterError(
                "MODEL_INVALID_CONFIG", "Model configuration is invalid."
            ) from None

    @field_validator("model")
    @classmethod
    def validate_model(cls, value: str) -> str:
        value = value.strip()
        if not value or any(ord(character) < 32 for character in value):
            raise ValueError("model is invalid")
        return value

    @field_validator("api_key")
    @classmethod
    def validate_api_key(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return None
        secret = normalize_model_api_key(value.get_secret_value())
        if not secret:
            return None
        return SecretStr(secret)

    @field_validator("endpoint")
    @classmethod
    def validate_endpoint(cls, value: str | None) -> str | None:
        return _validate_endpoint(value, False) if value is not None else None

    @model_validator(mode="after")
    def validate_configuration(self):
        if self.provider is ModelProvider.CUSTOM and not self.endpoint:
            raise ValueError("custom provider requires an endpoint")
        if self.provider is not ModelProvider.CUSTOM and not self.api_key:
            raise ValueError("provider requires an API key")
        if self.endpoint:
            _validate_endpoint(self.endpoint, bool(self.api_key))
        return self


class ModelMessage(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    role: Literal["system", "user", "assistant", "tool"]
    content: str = Field(default="", max_length=1_000_000)
    tool_calls: list[ToolCall] = Field(default_factory=list)
    tool_result: ToolResult | None = None

    def __init__(self, **data):
        try:
            super().__init__(**data)
        except ValidationError:
            raise ModelAdapterError(
                "MODEL_REQUEST_INVALID", "Model request is invalid."
            ) from None

    @model_validator(mode="after")
    def validate_message(self):
        if self.tool_calls and self.role != "assistant":
            raise ValueError("only assistant messages can contain tool calls")
        if self.role == "tool":
            if self.tool_result is None or self.content:
                raise ValueError("tool messages require only a tool result")
        elif self.tool_result is not None or not (self.content or self.tool_calls):
            raise ValueError("message content is invalid")
        return self


class ModelRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    messages: list[ModelMessage] = Field(min_length=1, max_length=1000)
    max_tokens: int = Field(1024, ge=1, le=1_000_000)
    temperature: float | None = Field(default=None, ge=0, le=2)
    tools: list[ToolDefinition] = Field(default_factory=list, max_length=64)

    def __init__(self, **data):
        try:
            super().__init__(**data)
        except ValidationError:
            raise ModelAdapterError(
                "MODEL_REQUEST_INVALID", "Model request is invalid."
            ) from None

    @model_validator(mode="after")
    def require_conversation_turn(self):
        if not any(message.role != "system" for message in self.messages):
            raise ValueError("model request requires a user or assistant message")
        pending: dict[str, str] = {}
        for message in self.messages:
            if message.role == "tool":
                result = message.tool_result
                if pending.pop(result.call_id, None) != result.tool_name:
                    raise ValueError("tool result does not match a pending call")
            else:
                if pending:
                    raise ValueError("tool results must immediately follow their calls")
                pending = {call.id: call.name for call in message.tool_calls}
                if len(pending) != len(message.tool_calls):
                    raise ValueError("tool call ids must be unique within a turn")
        if pending:
            raise ValueError("tool calls require results before the next model request")
        return self


class ModelUsage(BaseModel):
    model_config = ConfigDict(frozen=True)

    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None


class ModelResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    provider: ModelProvider
    model: str
    text: str
    finish_reason: str | None = None
    usage: ModelUsage = Field(default_factory=ModelUsage)
    tool_calls: list[ToolCall] = Field(default_factory=list)


class ModelChunk(BaseModel):
    model_config = ConfigDict(frozen=True)

    text: str = ""
    finish_reason: str | None = None


class ModelAdapter:
    """Outbound model API boundary; tools are translated, never executed here."""

    def __init__(self, config: ModelConfig, transport: httpx.AsyncBaseTransport | None = None):
        self.config = config
        self._transport = transport

    async def complete(self, request: ModelRequest) -> ModelResponse:
        try:
            async with asyncio.timeout(self.config.timeout_seconds):
                async with self._client() as client:
                    response = await client.post(
                        self._endpoint(stream=False),
                        headers=self._headers(),
                        json=self._payload(request, stream=False),
                    )
            self._raise_for_status(response)
            return self._parse_response(self._json(response))
        except ModelAdapterError:
            raise
        except (TimeoutError, httpx.TimeoutException):
            raise ModelAdapterError("MODEL_TIMEOUT", "Model request timed out.") from None
        except httpx.RequestError:
            raise ModelAdapterError(
                "MODEL_NETWORK_ERROR", "Model service is unreachable."
            ) from None

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelChunk]:
        try:
            async with asyncio.timeout(self.config.timeout_seconds):
                async with self._client() as client:
                    async with client.stream(
                        "POST",
                        self._endpoint(stream=True),
                        headers=self._headers(),
                        json=self._payload(request, stream=True),
                    ) as response:
                        self._raise_for_status(response)
                        async for line in response.aiter_lines():
                            if not line.startswith("data:"):
                                continue
                            data = line[5:].strip()
                            if not data:
                                continue
                            if data == "[DONE]":
                                break
                            try:
                                event = json.loads(data)
                            except json.JSONDecodeError:
                                raise ModelAdapterError(
                                    "MODEL_RESPONSE_INVALID", "Model stream returned invalid JSON."
                                ) from None
                            if not isinstance(event, dict):
                                raise ModelAdapterError(
                                    "MODEL_RESPONSE_INVALID", "Model stream returned an invalid event."
                                )
                            chunk = self._parse_stream_event(event)
                            if chunk and (chunk.text or chunk.finish_reason):
                                yield chunk
        except ModelAdapterError:
            raise
        except (TimeoutError, httpx.TimeoutException):
            raise ModelAdapterError("MODEL_TIMEOUT", "Model request timed out.") from None
        except httpx.RequestError:
            raise ModelAdapterError(
                "MODEL_NETWORK_ERROR", "Model service is unreachable."
            ) from None

    def _client(self) -> httpx.AsyncClient:
        # ponytail: one client per call; add pooling only if measured agent throughput needs it.
        return httpx.AsyncClient(
            timeout=self.config.timeout_seconds,
            transport=self._transport,
            follow_redirects=False,
        )

    def _endpoint(self, stream: bool) -> str:
        if self.config.endpoint:
            endpoint = self.config.endpoint
            if self.config.provider is ModelProvider.GEMINI and stream:
                endpoint = endpoint.replace(":generateContent", ":streamGenerateContent")
                return f"{endpoint}{'&' if '?' in endpoint else '?'}alt=sse"
            return endpoint
        if self.config.provider is ModelProvider.OPENAI:
            return "https://api.openai.com/v1/chat/completions"
        if self.config.provider is ModelProvider.QWEN:
            return "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"
        if self.config.provider is ModelProvider.DEEPSEEK:
            return "https://api.deepseek.com/chat/completions"
        if self.config.provider is ModelProvider.CLAUDE:
            return "https://api.anthropic.com/v1/messages"
        model = quote(self.config.model.removeprefix("models/"), safe="")
        method = "streamGenerateContent" if stream else "generateContent"
        suffix = "?alt=sse" if stream else ""
        return f"https://generativelanguage.googleapis.com/v1beta/models/{model}:{method}{suffix}"

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        key = self.config.api_key.get_secret_value() if self.config.api_key else None
        if self.config.provider is ModelProvider.CLAUDE:
            headers.update({"x-api-key": key or "", "anthropic-version": "2023-06-01"})
        elif self.config.provider is ModelProvider.GEMINI:
            headers["x-goog-api-key"] = key or ""
        elif key:
            headers["Authorization"] = f"Bearer {key}"
        return headers

    def _payload(self, request: ModelRequest, stream: bool) -> dict:
        if self.config.provider is ModelProvider.CLAUDE:
            payload = {
                "model": self.config.model,
                "messages": _claude_messages(request.messages),
                "max_tokens": request.max_tokens,
                "stream": stream,
            }
            system = "\n\n".join(
                message.content for message in request.messages if message.role == "system"
            )
            if system:
                payload["system"] = system
            if request.tools:
                payload["tools"] = [_claude_tool(tool) for tool in request.tools]
        elif self.config.provider is ModelProvider.GEMINI:
            payload = {
                "contents": _gemini_messages(request.messages),
                "generationConfig": {"maxOutputTokens": request.max_tokens},
            }
            system = "\n\n".join(
                message.content for message in request.messages if message.role == "system"
            )
            if system:
                payload["systemInstruction"] = {"parts": [{"text": system}]}
            if request.tools:
                payload["tools"] = [{"functionDeclarations": [_gemini_tool(tool) for tool in request.tools]}]
        else:
            payload = {
                "model": self.config.model,
                "messages": [_openai_message(message) for message in request.messages],
                "max_tokens": request.max_tokens,
                "stream": stream,
            }
            if request.tools:
                payload["tools"] = [_openai_tool(tool) for tool in request.tools]
        if request.temperature is not None:
            if self.config.provider is ModelProvider.GEMINI:
                payload["generationConfig"]["temperature"] = request.temperature
            else:
                payload["temperature"] = request.temperature
        return payload

    def _parse_response(self, data: dict) -> ModelResponse:
        try:
            if self.config.provider is ModelProvider.CLAUDE:
                text = _content_text(data["content"])
                tool_calls = _claude_tool_calls(data["content"])
                reason = data.get("stop_reason")
                usage = _usage(
                    data.get("usage", {}), "input_tokens", "output_tokens", None
                )
            elif self.config.provider is ModelProvider.GEMINI:
                candidate = data["candidates"][0]
                text = _content_text(candidate["content"]["parts"])
                tool_calls = _gemini_tool_calls(candidate["content"]["parts"])
                reason = candidate.get("finishReason")
                usage = _usage(
                    data.get("usageMetadata", {}),
                    "promptTokenCount", "candidatesTokenCount", "totalTokenCount",
                )
            else:
                choice = data["choices"][0]
                message = choice["message"]
                text = _content_text(message.get("content"))
                tool_calls = _openai_tool_calls(message.get("tool_calls", []))
                reason = choice.get("finish_reason")
                usage = _usage(
                    data.get("usage", {}), "prompt_tokens", "completion_tokens", "total_tokens"
                )
        except (AttributeError, IndexError, KeyError, TypeError, ValidationError, ValueError):
            raise ModelAdapterError(
                "MODEL_RESPONSE_INVALID", "Model service returned an invalid response."
            ) from None
        if not text and not tool_calls:
            raise ModelAdapterError(
                "MODEL_RESPONSE_INVALID", "Model service returned no text content."
            )
        secret = self.config.api_key.get_secret_value() if self.config.api_key else ""
        return ModelResponse(
            provider=self.config.provider,
            model=_redact_provider_value(
                str(data.get("model") or data.get("modelVersion") or self.config.model), secret
            ),
            text=_redact_provider_value(text, secret),
            finish_reason=_redact_provider_value(reason, secret) if isinstance(reason, str) else reason,
            usage=usage,
            tool_calls=[
                ToolCall.model_validate(_redact_provider_value(call.model_dump(mode="json"), secret))
                for call in tool_calls
            ],
        )

    def _parse_stream_event(self, event: dict) -> ModelChunk | None:
        try:
            secret = self.config.api_key.get_secret_value() if self.config.api_key else ""
            if self.config.provider is ModelProvider.CLAUDE:
                if event.get("type") == "content_block_delta":
                    return ModelChunk(text=_redact_provider_value(event.get("delta", {}).get("text", ""), secret))
                if event.get("type") == "message_delta":
                    reason = event.get("delta", {}).get("stop_reason")
                    return ModelChunk(
                        finish_reason=_redact_provider_value(reason, secret)
                        if isinstance(reason, str) else reason
                    )
                return None
            if self.config.provider is ModelProvider.GEMINI:
                candidate = event.get("candidates", [{}])[0]
                reason = candidate.get("finishReason")
                return ModelChunk(
                    text=_redact_provider_value(
                        _content_text(candidate.get("content", {}).get("parts", [])), secret
                    ),
                    finish_reason=_redact_provider_value(reason, secret)
                    if isinstance(reason, str) else reason,
                )
            choice = event.get("choices", [{}])[0]
            reason = choice.get("finish_reason")
            return ModelChunk(
                text=_redact_provider_value(
                    _content_text(choice.get("delta", {}).get("content")), secret
                ),
                finish_reason=_redact_provider_value(reason, secret)
                if isinstance(reason, str) else reason,
            )
        except (AttributeError, IndexError, TypeError, ValidationError, ValueError):
            raise ModelAdapterError(
                "MODEL_RESPONSE_INVALID", "Model stream returned an invalid event."
            ) from None

    @staticmethod
    def _json(response: httpx.Response) -> dict:
        try:
            data = response.json()
        except ValueError:
            raise ModelAdapterError(
                "MODEL_RESPONSE_INVALID", "Model service returned invalid JSON."
            ) from None
        if not isinstance(data, dict):
            raise ModelAdapterError(
                "MODEL_RESPONSE_INVALID", "Model service returned an invalid response."
            )
        return data

    @staticmethod
    def _raise_for_status(response: httpx.Response) -> None:
        if 200 <= response.status_code < 300:
            return
        if response.status_code in {401, 403}:
            code, message = "MODEL_AUTH_FAILED", "Model authentication failed."
        elif response.status_code == 429:
            code, message = "MODEL_RATE_LIMITED", "Model service rate limit reached."
        elif response.status_code in {408, 504}:
            code, message = "MODEL_TIMEOUT", "Model request timed out."
        elif response.status_code >= 500:
            code, message = "MODEL_SERVICE_ERROR", "Model service is unavailable."
        else:
            code, message = "MODEL_REQUEST_REJECTED", "Model service rejected the request."
        raise ModelAdapterError(code, message, response.status_code)


def _validate_endpoint(value: str, has_api_key: bool) -> str:
    value = value.strip()
    if any(ord(character) < 32 or ord(character) == 127 for character in value):
        raise ValueError("model endpoint is invalid")
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError as exc:
        raise ValueError("model endpoint is invalid") from exc
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("model endpoint must be HTTP(S)")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("model endpoint cannot contain credentials, a query, or a fragment")
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("model endpoint port is invalid")
    if parsed.scheme == "http" and has_api_key and not _is_loopback(parsed.hostname):
        raise ValueError("API keys require HTTPS except on loopback endpoints")
    return value.rstrip("/")


def _is_loopback(host: str) -> bool:
    if host.casefold() == "localhost":
        return True
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False


def _content_text(content) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "".join(
        part.get("text", "")
        for part in content
        if isinstance(part, dict)
        and isinstance(part.get("text"), str)
        and not part.get("thought")
        and part.get("type", "text") == "text"
    )


def _redact_provider_value(value, secret: str):
    """Keep a configured credential out of provider-controlled text and tool data."""
    if isinstance(value, str):
        safe = redact_text(value)
        return safe.replace(secret, "***") if secret else safe
    if isinstance(value, dict):
        return {
            _redact_provider_value(str(key), secret): _redact_provider_value(item, secret)
            for key, item in sanitize_recursive(value).items()
        }
    if isinstance(value, list):
        return [_redact_provider_value(item, secret) for item in sanitize_recursive(value)]
    return value


def _openai_message(message: ModelMessage) -> dict:
    if message.role == "tool":
        return {
            "role": "tool",
            "tool_call_id": message.tool_result.call_id,
            "content": message.tool_result.model_dump_json(by_alias=True, exclude_none=True),
        }
    value = {"role": message.role, "content": message.content}
    if message.tool_calls:
        value["tool_calls"] = [
            {
                "id": call.id,
                "type": "function",
                "function": {"name": call.name, "arguments": json.dumps(call.arguments)},
            }
            for call in message.tool_calls
        ]
    return value


def _claude_messages(messages: list[ModelMessage]) -> list[dict]:
    values = []
    for index, message in enumerate(messages):
        if message.role == "system":
            continue
        if message.role == "tool":
            result = message.tool_result
            block = {
                "type": "tool_result",
                "tool_use_id": result.call_id,
                "content": result.model_dump_json(by_alias=True, exclude_none=True),
                "is_error": not result.success,
            }
            if index and messages[index - 1].role == "tool":
                values[-1]["content"].append(block)
            else:
                values.append({"role": "user", "content": [block]})
        elif message.tool_calls:
            content = [{"type": "text", "text": message.content}] if message.content else []
            content.extend(
                {"type": "tool_use", "id": call.id, "name": call.name, "input": call.arguments}
                for call in message.tool_calls
            )
            values.append({"role": "assistant", "content": content})
        else:
            values.append({"role": message.role, "content": message.content})
    return values


def _gemini_messages(messages: list[ModelMessage]) -> list[dict]:
    # ponytail: plain tool rounds only; signed thinking rounds need opaque signature replay.
    values = []
    for index, message in enumerate(messages):
        if message.role == "system":
            continue
        if message.role == "tool":
            result = message.tool_result
            part = {"functionResponse": {
                "id": result.call_id,
                "name": result.tool_name,
                "response": result.model_dump(mode="json", by_alias=True, exclude_none=True),
            }}
            if index and messages[index - 1].role == "tool":
                values[-1]["parts"].append(part)
            else:
                values.append({"role": "user", "parts": [part]})
        else:
            parts = [{"text": message.content}] if message.content else []
            parts.extend(
                {"functionCall": {"id": call.id, "name": call.name, "args": call.arguments}}
                for call in message.tool_calls
            )
            values.append({
                "role": "model" if message.role == "assistant" else "user", "parts": parts,
            })
    return values


def _usage(data: dict, input_key: str, output_key: str, total_key: str | None) -> ModelUsage:
    if not isinstance(data, dict):
        raise ValueError("usage is invalid")
    input_tokens = data.get(input_key)
    output_tokens = data.get(output_key)
    total_tokens = data.get(total_key) if total_key else None
    if total_tokens is None and isinstance(input_tokens, int) and isinstance(output_tokens, int):
        total_tokens = input_tokens + output_tokens
    return ModelUsage(
        input_tokens=input_tokens if isinstance(input_tokens, int) else None,
        output_tokens=output_tokens if isinstance(output_tokens, int) else None,
        total_tokens=total_tokens if isinstance(total_tokens, int) else None,
    )


def _openai_tool(tool: ToolDefinition) -> dict:
    return {
        "type": "function",
        "function": {
            "name": tool.name,
            "description": tool.description,
            "parameters": tool.input_schema,
        },
    }


def _claude_tool(tool: ToolDefinition) -> dict:
    return {
        "name": tool.name,
        "description": tool.description,
        "input_schema": tool.input_schema,
    }


def _gemini_tool(tool: ToolDefinition) -> dict:
    return {
        "name": tool.name,
        "description": tool.description,
        "parameters": tool.input_schema,
    }


def _openai_tool_calls(value) -> list[ToolCall]:
    if value in (None, []):
        return []
    if not isinstance(value, list):
        raise ValueError("tool_calls are invalid")
    calls = []
    for item in value:
        if not isinstance(item, dict) or item.get("type", "function") != "function":
            raise ValueError("tool call is invalid")
        function = item.get("function")
        if not isinstance(function, dict):
            raise ValueError("tool function is invalid")
        calls.append(ToolCall(
            id=str(item["id"]),
            name=str(function["name"]),
            arguments=_tool_arguments(function.get("arguments", {})),
        ))
    return calls


def _claude_tool_calls(content) -> list[ToolCall]:
    if not isinstance(content, list):
        raise ValueError("content is invalid")
    return [
        ToolCall(id=str(part["id"]), name=str(part["name"]), arguments=_tool_arguments(part.get("input", {})))
        for part in content
        if isinstance(part, dict) and part.get("type") == "tool_use"
    ]


def _gemini_tool_calls(parts) -> list[ToolCall]:
    if not isinstance(parts, list):
        raise ValueError("parts are invalid")
    if any(isinstance(part, dict) and "functionCall" in part for part in parts) and any(
        isinstance(part, dict) and "thoughtSignature" in part for part in parts
    ):
        raise ValueError("signed tool rounds are unsupported")
    calls = []
    for index, part in enumerate(parts):
        if not isinstance(part, dict) or part.get("thought") or "functionCall" not in part:
            continue
        function = part["functionCall"]
        if not isinstance(function, dict):
            raise ValueError("function call is invalid")
        calls.append(ToolCall(
            id=str(function.get("id") or f"gemini-tool-{index}"),
            name=str(function["name"]),
            arguments=_tool_arguments(function.get("args", {})),
        ))
    return calls


def _tool_arguments(value) -> dict:
    if isinstance(value, str):
        try:
            value = json.loads(value or "{}")
        except json.JSONDecodeError:
            raise ValueError("tool arguments are invalid") from None
    if not isinstance(value, dict):
        raise ValueError("tool arguments are invalid")
    return value
