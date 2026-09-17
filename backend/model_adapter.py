from __future__ import annotations

import asyncio
import base64
import json
import re
from enum import Enum
from ipaddress import ip_address
from typing import Any, AsyncIterator, Literal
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

from .contract import is_sensitive_key, redact_text, sanitize_recursive
from .model_capabilities import (
    DEFAULT_MODEL_RESOURCE_LIMITS,
    ModelFinish,
    ModelResourceLimits,
)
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


class ModelMediaType(str, Enum):
    IMAGE = "image"
    AUDIO = "audio"


_MEDIA_MIME_TYPES = {
    ModelMediaType.IMAGE: frozenset({"image/jpeg", "image/png", "image/webp"}),
    ModelMediaType.AUDIO: frozenset({"audio/mpeg", "audio/mp3", "audio/wav", "audio/x-wav"}),
}


def normalize_finish_reason(
    reason: str | None, *, has_tool_calls: bool = False, missing_is_unknown: bool = False
) -> ModelFinish:
    """Translate provider finish text into the product outcome contract."""
    if reason is None:
        # Direct adapter test doubles predate provider finish metadata. Real parsed responses
        # pass their provider value below, so an unknown string never becomes a completed answer.
        if missing_is_unknown:
            return ModelFinish.TOOL_CALL if has_tool_calls else ModelFinish.FAILED
        return ModelFinish.TOOL_CALL if has_tool_calls else ModelFinish.COMPLETE
    value = "_".join(reason.strip().casefold().replace("-", " ").split())
    if value in {"length", "max_tokens", "max_output_tokens", "max_token", "max_tokens_reached"}:
        return ModelFinish.TRUNCATED
    if value in {
        "content_filter", "content_filtered", "safety", "safety_blocked", "blocked",
        "refusal", "refused", "prohibited_content", "recitation", "blocklist",
        "spii", "image_safety", "language",
    }:
        return ModelFinish.CONTENT_FILTERED_OR_REFUSED
    if value in {"cancelled", "canceled", "cancel"}:
        return ModelFinish.CANCELLED
    # Gemini and compatible providers can return STOP alongside a function call. A valid,
    # non-terminal tool request is stronger evidence than that provider-specific spelling.
    if has_tool_calls:
        return ModelFinish.TOOL_CALL
    if value in {"stop", "end_turn", "end", "finished", "complete", "completed"}:
        return ModelFinish.COMPLETE
    if value in {"tool_calls", "tool_use", "function_call", "function_calls"}:
        return ModelFinish.TOOL_CALL
    return ModelFinish.FAILED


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


class ModelMediaInput(BaseModel):
    """Trusted, bounded bytes prepared by an internal media boundary; never a file path."""

    model_config = ConfigDict(
        populate_by_name=True, extra="forbid", frozen=True, hide_input_in_errors=True
    )

    media_type: ModelMediaType = Field(alias="mediaType")
    mime_type: str = Field(alias="mimeType", min_length=1, max_length=128)
    data: bytes = Field(
        min_length=1, max_length=DEFAULT_MODEL_RESOURCE_LIMITS.max_media_item_bytes, strict=True
    )
    display_name: str | None = Field(default=None, alias="displayName", max_length=256)
    artifact_id: str | None = Field(default=None, alias="artifactId", max_length=128)

    def __init__(self, **data):
        try:
            super().__init__(**data)
        except ValidationError:
            raise ModelAdapterError("MODEL_MEDIA_INVALID", "Model media input is invalid.") from None

    @field_validator("mime_type")
    @classmethod
    def validate_mime_type(cls, value: str) -> str:
        return value.strip().casefold()

    @model_validator(mode="after")
    def validate_media(self):
        if self.mime_type not in _MEDIA_MIME_TYPES[self.media_type]:
            raise ValueError("media MIME type is unsupported")
        if self.display_name and any(ord(character) < 32 for character in self.display_name):
            raise ValueError("media display metadata is invalid")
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
    model_config = ConfigDict(
        populate_by_name=True, extra="forbid", frozen=True, hide_input_in_errors=True
    )

    messages: list[ModelMessage] = Field(min_length=1, max_length=1000)
    max_tokens: int = Field(1024, ge=1, le=1_000_000)
    temperature: float | None = Field(default=None, ge=0, le=2)
    tools: list[ToolDefinition] = Field(default_factory=list, max_length=64)
    media: list[ModelMediaInput] = Field(
        default_factory=list,
        max_length=DEFAULT_MODEL_RESOURCE_LIMITS.max_media_items,
    )
    response_schema: dict[str, Any] | None = Field(default=None, alias="responseSchema")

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
        if sum(len(item.data) for item in self.media) > DEFAULT_MODEL_RESOURCE_LIMITS.max_media_total_bytes:
            raise ValueError("model media total is too large")
        if self.response_schema is not None:
            try:
                size = len(json.dumps(self.response_schema, separators=(",", ":")).encode("utf-8"))
            except (TypeError, ValueError):
                raise ValueError("structured response schema is invalid") from None
            if size > DEFAULT_MODEL_RESOURCE_LIMITS.max_structured_payload_bytes:
                raise ValueError("structured response schema is too large")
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
    finish: ModelFinish | None = None
    usage: ModelUsage = Field(default_factory=ModelUsage)
    tool_calls: list[ToolCall] = Field(default_factory=list)
    structured_output: dict[str, Any] | list[Any] | None = None

    @model_validator(mode="after")
    def normalize_finish(self):
        if self.finish is None:
            object.__setattr__(
                self,
                "finish",
                normalize_finish_reason(
                    self.finish_reason, has_tool_calls=bool(self.tool_calls), missing_is_unknown=True
                ),
            )
        return self


class ModelChunk(BaseModel):
    model_config = ConfigDict(frozen=True)

    text: str = ""
    finish_reason: str | None = None
    finish: ModelFinish | None = None

    @model_validator(mode="after")
    def normalize_finish(self):
        if self.finish is None and self.finish_reason is not None:
            object.__setattr__(self, "finish", normalize_finish_reason(self.finish_reason))
        return self


class ModelAdapter:
    """Outbound model API boundary; tools are translated, never executed here."""

    def __init__(
        self,
        config: ModelConfig,
        transport: httpx.AsyncBaseTransport | None = None,
        limits: ModelResourceLimits = DEFAULT_MODEL_RESOURCE_LIMITS,
        redaction_secrets: tuple[str, ...] = (),
    ):
        self.config = config
        self._transport = transport
        self.limits = limits
        configured = config.api_key.get_secret_value() if config.api_key else ""
        self._redaction_secrets = tuple(
            sorted({secret for secret in (configured, *redaction_secrets) if secret}, key=len, reverse=True)
        )

    async def complete(self, request: ModelRequest) -> ModelResponse:
        try:
            self._validate_request_limits(request)
            async with asyncio.timeout(self.config.timeout_seconds):
                async with self._client() as client:
                    async with client.stream(
                        "POST",
                        self._endpoint(stream=False),
                        headers=self._headers(),
                        json=self._payload(request, stream=False),
                    ) as response:
                        self._raise_for_status(response)
                        body = await self._read_response_body(response)
                        return self._parse_response(self._json(body), request)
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
            self._validate_request_limits(request)
            redactor = _StreamingRedactor(
                self._redaction_secrets, self.limits.max_sse_event_bytes
            )
            terminal_finish: ModelFinish | None = None
            async with asyncio.timeout(self.config.timeout_seconds):
                async with self._client() as client:
                    async with client.stream(
                        "POST",
                        self._endpoint(stream=True),
                        headers=self._headers(),
                        json=self._payload(request, stream=True),
                    ) as response:
                        self._raise_for_status(response)
                        async for event in self._stream_events(response):
                            if event == "[DONE]":
                                break
                            chunk = self._parse_stream_event(event)
                            if not chunk or not (chunk.text or chunk.finish_reason):
                                continue
                            if chunk.finish is not None:
                                terminal_finish = chunk.finish
                            safe_text = redactor.feed(chunk.text)
                            if chunk.finish in {ModelFinish.COMPLETE, ModelFinish.TOOL_CALL}:
                                safe_text += redactor.finish()
                            if safe_text or chunk.finish_reason:
                                yield ModelChunk(
                                    text=safe_text,
                                    finish_reason=chunk.finish_reason,
                                    finish=chunk.finish,
                                )
                            if chunk.finish is not None:
                                break
                        if terminal_finish in {None, ModelFinish.COMPLETE, ModelFinish.TOOL_CALL}:
                            tail = redactor.finish()
                            if tail:
                                yield ModelChunk(text=tail)
        except ModelAdapterError:
            raise
        except (TimeoutError, httpx.TimeoutException):
            raise ModelAdapterError("MODEL_TIMEOUT", "Model request timed out.") from None
        except httpx.RequestError:
            raise ModelAdapterError(
                "MODEL_NETWORK_ERROR", "Model service is unreachable."
            ) from None

    def _validate_request_limits(self, request: ModelRequest) -> None:
        if len(request.media) > self.limits.max_media_items:
            raise ModelAdapterError("MODEL_MEDIA_COUNT_EXCEEDED", "Too many media items were supplied.")
        total = 0
        for item in request.media:
            if len(item.data) > self.limits.max_media_item_bytes:
                raise ModelAdapterError("MODEL_MEDIA_TOO_LARGE", "A media item is too large.")
            total += len(item.data)
        if total > self.limits.max_media_total_bytes:
            raise ModelAdapterError("MODEL_MEDIA_TOTAL_TOO_LARGE", "Media input is too large.")
        if request.response_schema is not None and _json_size(request.response_schema) > self.limits.max_structured_payload_bytes:
            raise ModelAdapterError("MODEL_STRUCTURED_PAYLOAD_TOO_LARGE", "Structured payload is too large.")

    async def _read_response_body(self, response: httpx.Response) -> bytes:
        body = bytearray()
        async for part in response.aiter_bytes(
            chunk_size=max(1, min(65_536, self.limits.max_response_bytes))
        ):
            if len(body) + len(part) > self.limits.max_response_bytes:
                raise ModelAdapterError("MODEL_RESPONSE_TOO_LARGE", "Model response is too large.")
            body.extend(part)
        return bytes(body)

    async def _stream_events(self, response: httpx.Response) -> AsyncIterator[dict | str]:
        total = 0
        line = bytearray()
        data_lines: list[bytes] = []
        data_size = 0
        max_line_bytes = self.limits.max_sse_event_bytes + len(b"data: \r\n")
        async for part in response.aiter_bytes():
            total += len(part)
            if total > self.limits.max_stream_bytes:
                raise ModelAdapterError("MODEL_STREAM_TOO_LARGE", "Model stream is too large.")
            start = 0
            while start < len(part):
                index = part.find(b"\n", start)
                end = len(part) if index < 0 else index + 1
                if len(line) + end - start > max_line_bytes:
                    raise ModelAdapterError("MODEL_STREAM_EVENT_TOO_LARGE", "Model stream event is too large.")
                line.extend(part[start:end])
                start = end
                if index < 0:
                    continue
                raw = bytes(line[:-1]).rstrip(b"\r")
                line.clear()
                if raw:
                    if raw.startswith(b"data:"):
                        data = raw[5:].strip()
                        if data:
                            data_lines.append(data)
                            data_size += len(data) + (1 if len(data_lines) > 1 else 0)
                        if data_size > self.limits.max_sse_event_bytes:
                            raise ModelAdapterError("MODEL_STREAM_EVENT_TOO_LARGE", "Model stream event is too large.")
                    continue
                if not data_lines:
                    continue
                payload = b"\n".join(data_lines)
                data_lines.clear()
                data_size = 0
                if payload == b"[DONE]":
                    yield "[DONE]"
                    return
                yield self._stream_event_json(payload)
        if line:
            if len(line) > max_line_bytes:
                raise ModelAdapterError("MODEL_STREAM_EVENT_TOO_LARGE", "Model stream event is too large.")
            if line.startswith(b"data:"):
                data = bytes(line[5:]).strip()
                if data:
                    data_lines.append(data)
                    data_size += len(data) + (1 if len(data_lines) > 1 else 0)
        if data_lines:
            payload = b"\n".join(data_lines)
            if data_size > self.limits.max_sse_event_bytes:
                raise ModelAdapterError("MODEL_STREAM_EVENT_TOO_LARGE", "Model stream event is too large.")
            if payload == b"[DONE]":
                return
            else:
                yield self._stream_event_json(payload)
        # A clean EOF is an allowed stream finalization even if the provider omitted [DONE].

    @staticmethod
    def _stream_event_json(payload: bytes) -> dict:
        try:
            event = json.loads(payload)
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ModelAdapterError("MODEL_RESPONSE_INVALID", "Model stream returned invalid JSON.") from None
        if not isinstance(event, dict):
            raise ModelAdapterError("MODEL_RESPONSE_INVALID", "Model stream returned an invalid event.")
        return event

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
        if (request.media or request.response_schema is not None) and self.config.provider is not ModelProvider.GEMINI:
            raise ModelAdapterError(
                "MODEL_CAPABILITY_UNSUPPORTED",
                "The configured model protocol does not support this request capability.",
            )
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
                "contents": _gemini_messages(request.messages, request.media),
                "generationConfig": {"maxOutputTokens": request.max_tokens},
            }
            system = "\n\n".join(
                message.content for message in request.messages if message.role == "system"
            )
            if system:
                payload["systemInstruction"] = {"parts": [{"text": system}]}
            if request.tools:
                payload["tools"] = [{"functionDeclarations": [_gemini_tool(tool) for tool in request.tools]}]
            if request.response_schema is not None:
                payload["generationConfig"].update({
                    "responseMimeType": "application/json",
                    "responseSchema": request.response_schema,
                })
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

    def _parse_response(self, data: dict, request: ModelRequest) -> ModelResponse:
        try:
            if self.config.provider is ModelProvider.CLAUDE:
                text = _content_text(data["content"])
                tool_calls = _claude_tool_calls(data["content"], self.limits.max_tool_argument_bytes)
                reason = data.get("stop_reason")
                usage = _usage(
                    data.get("usage", {}), "input_tokens", "output_tokens", None
                )
            elif self.config.provider is ModelProvider.GEMINI:
                candidate = data["candidates"][0]
                text = _content_text(candidate["content"]["parts"])
                tool_calls = _gemini_tool_calls(
                    candidate["content"]["parts"], self.limits.max_tool_argument_bytes
                )
                reason = candidate.get("finishReason")
                usage = _usage(
                    data.get("usageMetadata", {}),
                    "promptTokenCount", "candidatesTokenCount", "totalTokenCount",
                )
            else:
                choice = data["choices"][0]
                message = choice["message"]
                text = _content_text(message.get("content"))
                tool_calls = _openai_tool_calls(
                    message.get("tool_calls", []), self.limits.max_tool_argument_bytes
                )
                reason = choice.get("finish_reason")
                usage = _usage(
                    data.get("usage", {}), "prompt_tokens", "completion_tokens", "total_tokens"
                )
        except (AttributeError, IndexError, KeyError, TypeError, ValidationError, ValueError):
            raise ModelAdapterError(
                "MODEL_RESPONSE_INVALID", "Model service returned an invalid response."
            ) from None
        finish = normalize_finish_reason(
            reason if isinstance(reason, str) else None,
            has_tool_calls=bool(tool_calls),
            missing_is_unknown=True,
        )
        if not text and not tool_calls and finish is ModelFinish.COMPLETE:
            raise ModelAdapterError(
                "MODEL_RESPONSE_INVALID", "Model service returned no text content."
            )
        if finish is ModelFinish.TOOL_CALL and not tool_calls:
            raise ModelAdapterError(
                "MODEL_RESPONSE_INVALID", "Model service returned an invalid tool response."
            )
        secret = self.config.api_key.get_secret_value() if self.config.api_key else ""
        structured_output = (
            _structured_output(text, request.response_schema, self.limits.max_structured_payload_bytes)
            if finish is ModelFinish.COMPLETE else None
        )
        try:
            return ModelResponse(
                provider=self.config.provider,
                model=_redact_provider_value(
                    str(data.get("model") or data.get("modelVersion") or self.config.model), secret
                ),
                text=_redact_provider_value(text, secret),
                finish_reason=_redact_provider_value(reason, secret) if isinstance(reason, str) else None,
                finish=finish,
                usage=usage,
                tool_calls=[
                    ToolCall.model_validate(_redact_provider_value(call.model_dump(mode="json"), secret))
                    for call in tool_calls
                ],
                structured_output=_redact_provider_value(structured_output, secret),
            )
        except ValidationError:
            raise ModelAdapterError(
                "MODEL_RESPONSE_INVALID", "Model service returned an invalid response."
            ) from None

    def _parse_stream_event(self, event: dict) -> ModelChunk | None:
        try:
            secret = self.config.api_key.get_secret_value() if self.config.api_key else ""
            if self.config.provider is ModelProvider.CLAUDE:
                if event.get("type") == "content_block_delta":
                    text = event.get("delta", {}).get("text", "")
                    if not isinstance(text, str):
                        raise ValueError("stream delta text is invalid")
                    return ModelChunk(text=text)
                if event.get("type") == "message_delta":
                    reason = event.get("delta", {}).get("stop_reason")
                    return ModelChunk(
                        finish_reason=_redact_provider_value(reason, secret)
                        if isinstance(reason, str) else reason,
                        finish=normalize_finish_reason(reason) if isinstance(reason, str) else None,
                    )
                return None
            if self.config.provider is ModelProvider.GEMINI:
                candidate = event.get("candidates", [{}])[0]
                reason = candidate.get("finishReason")
                return ModelChunk(
                    text=_content_text(candidate.get("content", {}).get("parts", [])),
                    finish_reason=_redact_provider_value(reason, secret)
                    if isinstance(reason, str) else reason,
                    finish=normalize_finish_reason(reason) if isinstance(reason, str) else None,
                )
            choice = event.get("choices", [{}])[0]
            reason = choice.get("finish_reason")
            return ModelChunk(
                text=_content_text(choice.get("delta", {}).get("content")),
                finish_reason=_redact_provider_value(reason, secret)
                if isinstance(reason, str) else reason,
                finish=normalize_finish_reason(reason) if isinstance(reason, str) else None,
            )
        except (AttributeError, IndexError, TypeError, ValidationError, ValueError):
            raise ModelAdapterError(
                "MODEL_RESPONSE_INVALID", "Model stream returned an invalid event."
            ) from None

    @staticmethod
    def _json(body: bytes) -> dict:
        try:
            data = json.loads(body)
        except (UnicodeDecodeError, json.JSONDecodeError):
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


_PARTIAL_KEY_PATTERN = re.compile(
    r"(?i)(?<![\w-])(?P<key>[a-z][\w-]*(?:\[(?:\])?)?)[ \t]*$"
)
_PLAIN_ASSIGNMENT_PATTERN = re.compile(
    r"(?i)(?<![\w-])(?P<key>[a-z][\w-]*(?:\[\])?)(?P<separator>\s*[:=]\s*)(?P<value>[^\s,&{}\[\]]*)$"
)
_PLAIN_ASSIGNMENT_PREFIX_PATTERN = re.compile(
    r"(?i)(?<![\w-])(?P<key>[a-z][\w-]*(?:\[\])?)(?P<separator>\s*[:=]\s*)$"
)
_QUOTED_VALUE_START_PATTERN = re.compile(
    r"(?is)(?P<start>[\"'](?P<key>[a-z][\w-]*(?:\[\])?)[\"']\s*[:=]\s*)(?P<quote>[\"'])"
)
_QUOTED_KEY_ASSIGNMENT_PATTERN = re.compile(
    r"(?is)(?P<start>[\"'](?P<key>[a-z][\w-]*(?:\[\])?)[\"']\s*[:=]\s*)$"
)
_QUOTED_KEY_TAIL_PATTERN = re.compile(
    r"(?is)(?P<quote>[\"'])(?P<key>[a-z][\w-]*(?:\[\])?)(?P=quote)[ \t]*$"
)
_HEADER_ASSIGNMENT_PATTERN = re.compile(
    r"(?i)(?<![\w-])(?P<key>authorization|cookie|cookies)(?:\[\])?(?P<separator>\s*:\s*)(?P<value>[^\r\n]*)$"
)
_VALUE_TERMINATOR_PATTERN = re.compile(r"[\s,&{}\[\]\r\n]")
_URL_TAIL_PATTERN = re.compile(r"(?i)https?://[^\s\"'<>]*$")
_URL_PREFIXES = ("http://", "https://")


class _StreamingRedactor:
    """Emit ordinary chunks immediately while holding only redaction-sensitive suffixes."""

    def __init__(self, secrets: tuple[str, ...], max_pending_chars: int = 65_536):
        self._secrets = tuple(sorted((secret for secret in secrets if secret), key=len, reverse=True))
        self._pending = ""
        self._drop_mode: Literal["await", "plain", "quoted", "header"] | None = None
        self._drop_quote = ""
        self._drop_quote_escaped = False
        self._max_pending_chars = max(1, max_pending_chars)

    def feed(self, text: str) -> str:
        raw = self._pending + text
        self._pending = ""
        if self._drop_mode is not None:
            return self._consume_dropped_value(raw)
        return self._emit(raw, final=False)

    def finish(self) -> str:
        if self._drop_mode is not None:
            self._clear_drop()
            self._pending = ""
            return ""
        raw, self._pending = self._pending, ""
        safe = self._emit(raw, final=True)
        self._clear_drop()
        return safe

    def _consume_dropped_value(self, raw: str) -> str:
        if self._drop_mode == "await":
            raw = raw.lstrip()
            if not raw:
                return ""
            if raw[0] in {"\"", "'"}:
                self._drop_mode = "quoted"
                self._drop_quote = raw[0]
                self._drop_quote_escaped = False
                raw = raw[1:]
            else:
                self._drop_mode = "plain"
        if self._drop_mode == "header":
            terminator = re.search(r"[\r\n]", raw)
            if terminator is None:
                return ""
            self._clear_drop()
            return self._emit(raw[terminator.start():], final=False)
        if self._drop_mode == "quoted":
            closing = _unescaped_quote_index(raw, self._drop_quote, self._drop_quote_escaped)
            if closing is None:
                self._drop_quote_escaped = _ends_escaped(raw, self._drop_quote_escaped)
                return ""
            self._clear_drop()
            return self._emit(raw[closing + 1:], final=False)
        terminator = _VALUE_TERMINATOR_PATTERN.search(raw)
        if terminator is None:
            return ""
        self._clear_drop()
        return self._emit(raw[terminator.start():], final=False)

    def _clear_drop(self) -> None:
        self._drop_mode = None
        self._drop_quote = ""
        self._drop_quote_escaped = False

    def _emit(self, raw: str, *, final: bool) -> str:
        if not raw:
            return ""
        assignment = _sensitive_assignment_at_end(raw)
        if assignment is not None:
            start, separator_end, quote, header = assignment
            tail = raw[separator_end:]
            if quote is None and tail[:1] in {"\"", "'"} and not header:
                quote = tail[0]
            if header:
                self._drop_mode = "header"
            elif quote is not None:
                self._drop_mode = "quoted"
                self._drop_quote = quote
                self._drop_quote_escaped = _ends_escaped(
                    tail[1:] if tail[:1] == quote else tail, False
                )
            else:
                self._drop_mode = "plain" if tail else "await"
            return self._redact(raw[:start]) + raw[start:separator_end] + "***"
        if not final:
            trimmed = raw.rstrip(" \t")
            if (
                trimmed
                and trimmed[-1] in {"\"", "'"}
                and _completed_quoted_sensitive_value_ends_at(trimmed)
            ):
                return self._redact(raw)
            url_start = _incomplete_url_start(raw)
            partial_start = _partial_sensitive_key_start(raw)
            overlap = self._secret_prefix_overlap(raw, strict=True)
            candidates = []
            if url_start is not None:
                candidates.append((len(raw) - url_start, "url", url_start))
            if partial_start is not None:
                candidates.append((len(raw) - partial_start, "key", partial_start))
            if overlap:
                candidates.append((overlap, "secret", len(raw) - overlap))
            if raw[-1] in {"\"", "'"}:
                candidates.append((1, "quote", len(raw) - 1))
            if candidates:
                _, kind, start = max(candidates, key=lambda candidate: candidate[0])
                if kind == "key" and _sensitive_plain_separator_at_end(raw[:start]):
                    terminator = _VALUE_TERMINATOR_PATTERN.search(raw[start:])
                    if terminator is not None:
                        return self._redact(raw[:start]) + "***" + raw[start + terminator.start():]
                if kind == "url" and len(raw) - start > self._max_pending_chars:
                    self._drop_mode = "plain"
                    return self._redact(raw[:start]) + self._redact(raw[start:])
                if kind == "key" and len(raw) - start > self._max_pending_chars:
                    self._drop_mode = "plain"
                    return self._redact(raw[:start]) + "***"
                self._pending = raw[start:]
                return self._redact(raw[:start])
        return self._redact(raw)

    def _secret_prefix_overlap(self, raw: str, *, strict: bool) -> int:
        maximum = 0
        for secret in self._secrets:
            upper = min(len(raw), len(secret) - (1 if strict else 0))
            for size in range(upper, 0, -1):
                if raw.endswith(secret[:size]):
                    maximum = max(maximum, size)
                    break
        return maximum

    def _redact(self, value: str) -> str:
        safe = redact_text(_redact_quoted_sensitive_values(value))
        for secret in self._secrets:
            safe = safe.replace(secret, "***")
        return safe


def _partial_sensitive_key_start(value: str) -> int | None:
    quoted = _QUOTED_KEY_TAIL_PATTERN.search(value)
    if quoted is not None:
        return quoted.start()
    match = _PARTIAL_KEY_PATTERN.search(value)
    if match is None:
        return None
    start = match.start("key")
    return start - 1 if start and value[start - 1] in {"\"", "'"} else start


def _incomplete_url_start(value: str) -> int | None:
    match = _URL_TAIL_PATTERN.search(value)
    if match is not None:
        return match.start()
    lowered = value.casefold()
    for prefix in _URL_PREFIXES:
        upper = min(len(prefix) - 1, len(lowered))
        for size in range(upper, 0, -1):
            if lowered.endswith(prefix[:size]):
                return len(value) - size
    return None


def _sensitive_assignment_at_end(value: str) -> tuple[int, int, str | None, bool] | None:
    header = _HEADER_ASSIGNMENT_PATTERN.search(value)
    if header is not None:
        return header.start(), header.end("separator"), None, True
    for quoted in reversed(list(_QUOTED_VALUE_START_PATTERN.finditer(value))):
        if not is_sensitive_key(quoted.group("key")):
            continue
        if _unescaped_quote_index(value[quoted.end():], quoted.group("quote"), False) is None:
            return quoted.start(), quoted.end("start"), quoted.group("quote"), False
    quoted_key = _QUOTED_KEY_ASSIGNMENT_PATTERN.search(value)
    if quoted_key is not None and is_sensitive_key(quoted_key.group("key")):
        return quoted_key.start(), quoted_key.end("start"), None, False
    plain = _PLAIN_ASSIGNMENT_PATTERN.search(value)
    if plain is not None and is_sensitive_key(plain.group("key")):
        return plain.start(), plain.end("separator"), None, False
    return None


def _sensitive_plain_separator_at_end(value: str) -> bool:
    match = _PLAIN_ASSIGNMENT_PREFIX_PATTERN.search(value)
    return match is not None and is_sensitive_key(match.group("key"))


def _redact_quoted_sensitive_values(value: str) -> str:
    """Redact completed JSON-like sensitive fields, including escaped value quotes."""
    output: list[str] = []
    cursor = 0
    for match in _QUOTED_VALUE_START_PATTERN.finditer(value):
        if match.start() < cursor or not is_sensitive_key(match.group("key")):
            continue
        closing = _unescaped_quote_index(value[match.end():], match.group("quote"), False)
        if closing is None:
            continue
        end = match.end() + closing + 1
        output.append(value[cursor:match.start()])
        output.append(value[match.start():match.end("start")] + "***")
        cursor = end
    return "".join(output) + value[cursor:]


def _completed_quoted_sensitive_value_ends_at(value: str) -> bool:
    for match in reversed(list(_QUOTED_VALUE_START_PATTERN.finditer(value))):
        if not is_sensitive_key(match.group("key")):
            continue
        closing = _unescaped_quote_index(value[match.end():], match.group("quote"), False)
        if closing is not None and match.end() + closing + 1 == len(value):
            return True
    return False


def _json_size(value: Any) -> int:
    try:
        return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    except (TypeError, ValueError):
        raise ModelAdapterError("MODEL_REQUEST_INVALID", "Model request is invalid.") from None


def _unescaped_quote_index(value: str, quote: str, escaped: bool) -> int | None:
    for index, character in enumerate(value):
        if character == quote and not escaped:
            return index
        escaped = not escaped if character == "\\" else False
    return None


def _ends_escaped(value: str, escaped: bool) -> bool:
    for character in value:
        escaped = not escaped if character == "\\" else False
    return escaped


def _structured_output(
    text: str, schema: dict[str, Any] | None, max_bytes: int
) -> dict[str, Any] | list[Any] | None:
    if schema is None:
        return None
    if len(text.encode("utf-8")) > max_bytes:
        raise ModelAdapterError("MODEL_STRUCTURED_PAYLOAD_TOO_LARGE", "Structured payload is too large.")
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        raise ModelAdapterError("MODEL_STRUCTURED_OUTPUT_INVALID", "Model returned invalid structured output.") from None
    if not isinstance(value, (dict, list)):
        raise ModelAdapterError("MODEL_STRUCTURED_OUTPUT_INVALID", "Model returned invalid structured output.")
    if not _matches_schema(value, schema):
        raise ModelAdapterError("MODEL_STRUCTURED_OUTPUT_INVALID", "Model returned invalid structured output.")
    return value


def _matches_schema(value: Any, schema: dict[str, Any]) -> bool:
    """Small, sufficient validator for the probe contract; providers enforce their full schema."""
    expected = str(schema.get("type", "")).casefold()
    if expected in {"object"}:
        if not isinstance(value, dict):
            return False
        properties = schema.get("properties", {})
        if not isinstance(properties, dict):
            return False
        required = schema.get("required", [])
        if not isinstance(required, list) or any(key not in value for key in required):
            return False
        if schema.get("additionalProperties") is False and any(key not in properties for key in value):
            return False
        return all(
            key not in properties or not isinstance(properties[key], dict)
            or _matches_schema(item, properties[key])
            for key, item in value.items()
        )
    if expected in {"array"}:
        if not isinstance(value, list):
            return False
        items = schema.get("items")
        return not isinstance(items, dict) or all(_matches_schema(item, items) for item in value)
    if expected in {"string"}:
        return isinstance(value, str)
    if expected in {"boolean"}:
        return isinstance(value, bool)
    if expected in {"integer"}:
        return isinstance(value, int) and not isinstance(value, bool)
    if expected in {"number"}:
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected in {"null"}:
        return value is None
    return True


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


def _gemini_messages(
    messages: list[ModelMessage], media: list[ModelMediaInput] | None = None
) -> list[dict]:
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
    if media:
        target = next((item for item in reversed(values) if item["role"] == "user"), None)
        if target is None:
            target = {"role": "user", "parts": []}
            values.append(target)
        target["parts"].extend({
            "inlineData": {
                "mimeType": item.mime_type,
                "data": base64.b64encode(item.data).decode("ascii"),
            }
        } for item in media)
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


def _openai_tool_calls(value, max_argument_bytes: int) -> list[ToolCall]:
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
            arguments=_tool_arguments(function.get("arguments", {}), max_argument_bytes),
        ))
    return calls


def _claude_tool_calls(content, max_argument_bytes: int) -> list[ToolCall]:
    if not isinstance(content, list):
        raise ValueError("content is invalid")
    return [
        ToolCall(
            id=str(part["id"]), name=str(part["name"]),
            arguments=_tool_arguments(part.get("input", {}), max_argument_bytes),
        )
        for part in content
        if isinstance(part, dict) and part.get("type") == "tool_use"
    ]


def _gemini_tool_calls(parts, max_argument_bytes: int) -> list[ToolCall]:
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
            arguments=_tool_arguments(function.get("args", {}), max_argument_bytes),
        ))
    return calls


def _tool_arguments(value, max_argument_bytes: int) -> dict:
    if isinstance(value, str):
        if len(value.encode("utf-8")) > max_argument_bytes:
            raise ModelAdapterError("MODEL_TOOL_ARGUMENT_TOO_LARGE", "Model tool arguments are too large.")
        try:
            value = json.loads(value or "{}")
        except json.JSONDecodeError:
            raise ValueError("tool arguments are invalid") from None
    if not isinstance(value, dict):
        raise ValueError("tool arguments are invalid")
    if _json_size(value) > max_argument_bytes:
        raise ModelAdapterError("MODEL_TOOL_ARGUMENT_TOO_LARGE", "Model tool arguments are too large.")
    return value
