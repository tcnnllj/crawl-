import asyncio
import json

import httpx
import pytest
from pydantic import ValidationError

from backend.model_adapter import (
    ModelAdapter,
    ModelAdapterError,
    ModelConfig,
    ModelMessage,
    ModelProvider,
    ModelRequest,
)
from backend.tool_registry import ToolDefinition


def request():
    return ModelRequest(messages=[
        ModelMessage(role="system", content="Be concise."),
        ModelMessage(role="user", content="Hello"),
    ])


def tool_definition():
    return ToolDefinition(
        name="platform_search",
        description="Search a platform.",
        input_schema={
            "type": "object",
            "properties": {"platform": {"type": "string"}},
            "required": ["platform"],
            "additionalProperties": False,
        },
    )


class TrackingStream(httpx.AsyncByteStream):
    def __init__(self, chunks, *, delay=0, error=None):
        self.chunks = chunks
        self.delay = delay
        self.error = error
        self.closed = False

    async def __aiter__(self):
        for chunk in self.chunks:
            if self.delay:
                await asyncio.sleep(self.delay)
            yield chunk
        if self.error:
            raise self.error

    async def aclose(self):
        self.closed = True


class BlockingStream(httpx.AsyncByteStream):
    def __init__(self, started):
        self.started = started
        self.closed = False

    async def __aiter__(self):
        self.started.set()
        await asyncio.Event().wait()
        yield b""

    async def aclose(self):
        self.closed = True


def assert_invalid_config(**data):
    with pytest.raises(ModelAdapterError) as error:
        ModelConfig(**data)
    assert error.value.code == "MODEL_INVALID_CONFIG"
    assert error.value.__cause__ is None
    return error.value


def test_configuration_requires_safe_provider_credentials_and_endpoint():
    assert_invalid_config(provider="openai", model="test")
    assert_invalid_config(provider="openai", model="test", api_key="   ")
    key_error = assert_invalid_config(
        provider="openai", model="test", api_key="synthetic-secret\r\ninjected"
    )
    assert "synthetic-secret" not in repr(key_error)
    assert_invalid_config(provider="custom", model="test")
    endpoint_error = assert_invalid_config(
        provider="custom",
        model="test",
        api_key="synthetic-secret",
        endpoint="http://example.com/v1/chat/completions",
    )
    assert "synthetic-secret" not in repr(endpoint_error)
    query_error = assert_invalid_config(
        provider="custom",
        model="test",
        endpoint="https://example.com/v1/chat/completions?api_key=secret",
    )
    assert "api_key=secret" not in repr(query_error)

    config = ModelConfig(
        provider="custom",
        model="test",
        api_key="synthetic-secret",
        endpoint="http://127.0.0.1:8080/v1/chat/completions",
    )
    assert "synthetic-secret" not in repr(config)
    assert "synthetic-secret" not in str(config)
    with pytest.raises(ValidationError, match="frozen"):
        config.endpoint = "http://example.com/unsafe"

    private_prompt = "private-prompt-not-for-errors"
    with pytest.raises(ModelAdapterError) as error:
        ModelRequest(messages=[ModelMessage(role="system", content=private_prompt)])
    assert error.value.code == "MODEL_REQUEST_INVALID"
    assert private_prompt not in str(error.value)
    assert error.value.__cause__ is None


def test_validation_errors_hide_input_values():
    private_value = "private-value-not-for-errors"

    config_error = assert_invalid_config(
        provider="custom",
        model="test",
        endpoint="https://example.com/chat/completions",
        unexpected=private_value,
    )
    with pytest.raises(ModelAdapterError) as message_error:
        ModelMessage(role="user", content="safe", unexpected=private_value)

    assert private_value not in str(config_error)
    assert message_error.value.code == "MODEL_REQUEST_INVALID"
    assert private_value not in str(message_error.value)
    assert message_error.value.__cause__ is None


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://localhost:8080/chat/completions",
        "http://127.0.0.1:8080/chat/completions",
        "http://[::1]:8080/chat/completions",
        "https://example.com/chat/completions",
    ],
)
def test_endpoint_allows_https_and_loopback_http_with_key(endpoint):
    config = ModelConfig(
        provider="custom", model="test", api_key="synthetic-secret", endpoint=endpoint
    )
    assert config.endpoint == endpoint


@pytest.mark.parametrize(
    "endpoint",
    [
        "ftp://example.com/chat/completions",
        "http://example.com/chat/completions",
        "https://user:password@example.com/chat/completions",
        "https://example.com/chat/completions?key=value",
        "https://example.com/chat/completions#fragment",
    ],
)
def test_endpoint_rejects_unsafe_values(endpoint):
    error = assert_invalid_config(
        provider="custom",
        model="test",
        api_key="synthetic-secret",
        endpoint=endpoint,
    )
    assert "synthetic-secret" not in repr(error)


@pytest.mark.parametrize(
    ("provider", "expected_host"),
    [
        (ModelProvider.OPENAI, "api.openai.com"),
        (ModelProvider.QWEN, "dashscope.aliyuncs.com"),
        (ModelProvider.DEEPSEEK, "api.deepseek.com"),
    ],
)
def test_openai_compatible_completion(provider, expected_host):
    async def scenario():
        async def handler(http_request):
            body = json.loads(http_request.content)
            assert http_request.url.host == expected_host
            assert http_request.url.path.endswith("/chat/completions")
            assert http_request.headers["Authorization"] == "Bearer synthetic-secret"
            assert body == {
                "model": "test-model",
                "messages": [
                    {"role": "system", "content": "Be concise."},
                    {"role": "user", "content": "Hello"},
                ],
                "max_tokens": 1024,
                "stream": False,
            }
            return httpx.Response(200, json={
                "model": "resolved-model",
                "choices": [{
                    "message": {"content": "Hi"},
                    "finish_reason": "stop",
                }],
                "usage": {"prompt_tokens": 2, "completion_tokens": 1, "total_tokens": 3},
            })

        adapter = ModelAdapter(
            ModelConfig(provider=provider, model="test-model", api_key="synthetic-secret"),
            httpx.MockTransport(handler),
        )
        response = await adapter.complete(request())
        assert response.text == "Hi"
        assert response.model == "resolved-model"
        assert response.usage.total_tokens == 3

    asyncio.run(scenario())


@pytest.mark.parametrize("provider", [ModelProvider.OPENAI, ModelProvider.QWEN, ModelProvider.DEEPSEEK, ModelProvider.CUSTOM])
def test_openai_compatible_tool_definition_mapping_and_call_parsing(provider):
    async def scenario():
        async def handler(http_request):
            body = json.loads(http_request.content)
            assert body["tools"] == [{
                "type": "function",
                "function": {
                    "name": "platform_search",
                    "description": "Search a platform.",
                    "parameters": tool_definition().input_schema,
                },
            }]
            return httpx.Response(200, json={
                "choices": [{
                    "message": {
                        "content": "",
                        "tool_calls": [{
                            "id": "call-1",
                            "type": "function",
                            "function": {
                                "name": "platform_search",
                                "arguments": "{\"platform\":\"xhs\"}",
                            },
                        }],
                    },
                    "finish_reason": "tool_calls",
                }]
            })

        config = (
            ModelConfig(
                provider=provider,
                model="test",
                endpoint="http://localhost:8080/chat/completions",
            )
            if provider is ModelProvider.CUSTOM
            else ModelConfig(provider=provider, model="test", api_key="synthetic-secret")
        )
        response = await ModelAdapter(config, httpx.MockTransport(handler)).complete(
            ModelRequest(messages=[ModelMessage(role="user", content="Search")], tools=[tool_definition()])
        )
        assert response.text == ""
        assert response.tool_calls[0].id == "call-1"
        assert response.tool_calls[0].name == "platform_search"
        assert response.tool_calls[0].arguments == {"platform": "xhs"}

    asyncio.run(scenario())


def test_custom_endpoint_uses_openai_protocol_without_required_key():
    async def scenario():
        async def handler(http_request):
            assert str(http_request.url) == "http://localhost:8080/chat/completions"
            assert "Authorization" not in http_request.headers
            return httpx.Response(200, json={
                "choices": [{"message": {"content": "custom"}, "finish_reason": "stop"}]
            })

        adapter = ModelAdapter(
            ModelConfig(
                provider="custom",
                model="local-compatible",
                endpoint="http://localhost:8080/chat/completions",
            ),
            httpx.MockTransport(handler),
        )
        response = await adapter.complete(request())
        assert response.text == "custom"
        assert response.usage.total_tokens is None

    asyncio.run(scenario())


def test_claude_completion_maps_system_message_and_usage():
    async def scenario():
        async def handler(http_request):
            body = json.loads(http_request.content)
            assert str(http_request.url) == "https://api.anthropic.com/v1/messages"
            assert http_request.headers["x-api-key"] == "synthetic-secret"
            assert http_request.headers["anthropic-version"] == "2023-06-01"
            assert body["system"] == "Be concise."
            assert body["messages"] == [{"role": "user", "content": "Hello"}]
            return httpx.Response(200, json={
                "model": "claude-resolved",
                "content": [{"type": "text", "text": "Hi"}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 2, "output_tokens": 1},
            })

        adapter = ModelAdapter(
            ModelConfig(provider="claude", model="claude-test", api_key="synthetic-secret"),
            httpx.MockTransport(handler),
        )
        response = await adapter.complete(request())
        assert response.text == "Hi"
        assert response.finish_reason == "end_turn"
        assert response.usage.total_tokens == 3

    asyncio.run(scenario())


def test_claude_tool_definition_mapping_and_tool_use_parsing():
    async def scenario():
        async def handler(http_request):
            body = json.loads(http_request.content)
            assert body["tools"] == [{
                "name": "platform_search",
                "description": "Search a platform.",
                "input_schema": tool_definition().input_schema,
            }]
            return httpx.Response(200, json={
                "model": "claude-resolved",
                "content": [
                    {"type": "text", "text": "Use this."},
                    {
                        "type": "tool_use",
                        "id": "call-claude",
                        "name": "platform_search",
                        "input": {"platform": "xhs"},
                    },
                ],
                "stop_reason": "tool_use",
                "usage": {"input_tokens": 1, "output_tokens": 1},
            })

        adapter = ModelAdapter(
            ModelConfig(provider="claude", model="claude-test", api_key="synthetic-secret"),
            httpx.MockTransport(handler),
        )
        response = await adapter.complete(
            ModelRequest(messages=[ModelMessage(role="user", content="Search")], tools=[tool_definition()])
        )
        assert response.text == "Use this."
        assert response.tool_calls[0].id == "call-claude"
        assert response.tool_calls[0].arguments == {"platform": "xhs"}

    asyncio.run(scenario())


def test_gemini_completion_maps_roles_endpoint_and_usage():
    async def scenario():
        async def handler(http_request):
            body = json.loads(http_request.content)
            assert str(http_request.url).endswith("/models/gemini-test:generateContent")
            assert http_request.headers["x-goog-api-key"] == "synthetic-secret"
            assert body["systemInstruction"] == {"parts": [{"text": "Be concise."}]}
            assert body["contents"] == [{"role": "user", "parts": [{"text": "Hello"}]}]
            return httpx.Response(200, json={
                "modelVersion": "gemini-resolved",
                "candidates": [{
                    "content": {"parts": [{"text": "Hi"}]},
                    "finishReason": "STOP",
                }],
                "usageMetadata": {
                    "promptTokenCount": 2,
                    "candidatesTokenCount": 1,
                    "totalTokenCount": 3,
                },
            })

        adapter = ModelAdapter(
            ModelConfig(provider="gemini", model="gemini-test", api_key="synthetic-secret"),
            httpx.MockTransport(handler),
        )
        response = await adapter.complete(request())
        assert response.text == "Hi"
        assert response.model == "gemini-resolved"
        assert response.usage.total_tokens == 3

    asyncio.run(scenario())


def test_gemini_tool_definition_mapping_and_function_call_parsing():
    async def scenario():
        async def handler(http_request):
            body = json.loads(http_request.content)
            assert body["tools"] == [{
                "functionDeclarations": [{
                    "name": "platform_search",
                    "description": "Search a platform.",
                    "parameters": tool_definition().input_schema,
                }]
            }]
            return httpx.Response(200, json={
                "modelVersion": "gemini-resolved",
                "candidates": [{
                    "content": {"parts": [{
                        "functionCall": {
                            "name": "platform_search",
                            "args": {"platform": "xhs"},
                        }
                    }]},
                    "finishReason": "STOP",
                }],
                "usageMetadata": {"promptTokenCount": 1, "candidatesTokenCount": 1},
            })

        adapter = ModelAdapter(
            ModelConfig(provider="gemini", model="gemini-test", api_key="synthetic-secret"),
            httpx.MockTransport(handler),
        )
        response = await adapter.complete(
            ModelRequest(messages=[ModelMessage(role="user", content="Search")], tools=[tool_definition()])
        )
        assert response.text == ""
        assert response.tool_calls[0].id == "gemini-tool-0"
        assert response.tool_calls[0].name == "platform_search"

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("provider", "events", "expected", "endpoint_suffix"),
    [
        (
            "openai",
            [
                {"choices": [{"delta": {"content": "Hel"}, "finish_reason": None}]},
                {"choices": [{"delta": {"content": "lo"}, "finish_reason": "stop"}]},
            ],
            [("Hel", None), ("lo", "stop")],
            "/chat/completions",
        ),
        (
            "claude",
            [
                {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Hi"}},
                {"type": "message_delta", "delta": {"stop_reason": "end_turn"}},
            ],
            [("Hi", None), ("", "end_turn")],
            "/messages",
        ),
        (
            "gemini",
            [{
                "candidates": [{
                    "content": {"parts": [{"text": "Hi"}]},
                    "finishReason": "STOP",
                }]
            }],
            [("Hi", "STOP")],
            ":streamGenerateContent",
        ),
    ],
)
def test_streaming_protocols(provider, events, expected, endpoint_suffix):
    async def scenario():
        async def handler(http_request):
            assert endpoint_suffix in str(http_request.url)
            content = "".join(f"data: {json.dumps(event)}\n\n" for event in events)
            return httpx.Response(200, text=content, headers={"content-type": "text/event-stream"})

        adapter = ModelAdapter(
            ModelConfig(provider=provider, model="test-model", api_key="synthetic-secret"),
            httpx.MockTransport(handler),
        )
        chunks = [(chunk.text, chunk.finish_reason) async for chunk in adapter.stream(request())]
        assert chunks == expected

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("status", "expected_code"),
    [
        (400, "MODEL_REQUEST_REJECTED"),
        (401, "MODEL_AUTH_FAILED"),
        (403, "MODEL_AUTH_FAILED"),
        (404, "MODEL_REQUEST_REJECTED"),
        (408, "MODEL_TIMEOUT"),
        (429, "MODEL_RATE_LIMITED"),
        (500, "MODEL_SERVICE_ERROR"),
        (502, "MODEL_SERVICE_ERROR"),
        (503, "MODEL_SERVICE_ERROR"),
    ],
)
def test_http_errors_are_stable_and_do_not_echo_remote_body(status, expected_code):
    async def scenario():
        async def rejected(_request):
            return httpx.Response(
                status,
                json={"error": "synthetic-secret private-prompt remote detail"},
            )

        adapter = ModelAdapter(
            ModelConfig(provider="openai", model="test", api_key="synthetic-secret"),
            httpx.MockTransport(rejected),
        )
        with pytest.raises(ModelAdapterError) as error:
            await adapter.complete(request())
        assert error.value.code == expected_code
        assert error.value.status_code == status
        assert "synthetic-secret" not in str(error.value)
        assert "private-prompt" not in str(error.value)

    asyncio.run(scenario())


def test_complete_total_timeout_is_stable():
    async def scenario():
        async def slow(_request):
            await asyncio.sleep(0.05)
            return httpx.Response(200, json={})

        adapter = ModelAdapter(
            ModelConfig(
                provider="openai", model="test", api_key="synthetic-secret", timeout_seconds=0.01
            ),
            httpx.MockTransport(slow),
        )
        with pytest.raises(ModelAdapterError) as error:
            await adapter.complete(request())
        assert error.value.code == "MODEL_TIMEOUT"

    asyncio.run(scenario())


def test_connection_error_is_stable_and_hides_transport_details():
    async def scenario():
        async def disconnected(http_request):
            raise httpx.ConnectError(
                "synthetic-secret transport detail", request=http_request
            )

        adapter = ModelAdapter(
            ModelConfig(provider="openai", model="test", api_key="synthetic-secret"),
            httpx.MockTransport(disconnected),
        )
        with pytest.raises(ModelAdapterError) as error:
            await adapter.complete(request())
        assert error.value.code == "MODEL_NETWORK_ERROR"
        assert "synthetic-secret" not in str(error.value)
        assert error.value.__cause__ is None

    asyncio.run(scenario())


def test_redirect_is_not_followed():
    async def scenario():
        calls = []

        async def redirected(http_request):
            calls.append(str(http_request.url))
            return httpx.Response(
                302, headers={"location": "https://other.example/chat/completions"}
            )

        adapter = ModelAdapter(
            ModelConfig(provider="openai", model="test", api_key="synthetic-secret"),
            httpx.MockTransport(redirected),
        )
        with pytest.raises(ModelAdapterError) as error:
            await adapter.complete(request())
        assert error.value.code == "MODEL_REQUEST_REJECTED"
        assert error.value.status_code == 302
        assert calls == ["https://api.openai.com/v1/chat/completions"]

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "response_kind",
    ["invalid-json", "non-object", "missing-fields", "bad-usage", "bad-choice"],
)
def test_malformed_completion_responses_are_stable(response_kind):
    async def scenario():
        async def malformed(_request):
            if response_kind == "invalid-json":
                return httpx.Response(200, content=b"{")
            if response_kind == "non-object":
                return httpx.Response(200, json=[])
            if response_kind == "missing-fields":
                return httpx.Response(200, json={"choices": []})
            if response_kind == "bad-usage":
                return httpx.Response(
                    200,
                    json={
                        "choices": [{"message": {"content": "ok"}}],
                        "usage": None,
                    },
                )
            if response_kind == "bad-choice":
                return httpx.Response(200, json={"choices": ["private-remote-value"]})
            raise AssertionError(response_kind)

        adapter = ModelAdapter(
            ModelConfig(provider="openai", model="test", api_key="synthetic-secret"),
            httpx.MockTransport(malformed),
        )
        with pytest.raises(ModelAdapterError) as error:
            await adapter.complete(request())
        assert error.value.code == "MODEL_RESPONSE_INVALID"
        assert "private-remote-value" not in str(error.value)
        assert error.value.__cause__ is None

    asyncio.run(scenario())


def test_tool_only_response_is_valid_and_malformed_arguments_are_rejected():
    async def valid_tool_only():
        async def handler(_request):
            return httpx.Response(200, json={
                "choices": [{
                    "message": {
                        "tool_calls": [{
                            "id": "call-1",
                            "function": {
                                "name": "platform_search",
                                "arguments": "{\"platform\":\"xhs\"}",
                            },
                        }]
                    }
                }]
            })

        response = await ModelAdapter(
            ModelConfig(provider="openai", model="test", api_key="synthetic-secret"),
            httpx.MockTransport(handler),
        ).complete(request())
        assert response.text == ""
        assert response.tool_calls[0].name == "platform_search"

    async def malformed_arguments():
        async def handler(_request):
            return httpx.Response(200, json={
                "choices": [{
                    "message": {
                        "tool_calls": [{
                            "id": "call-1",
                            "function": {
                                "name": "platform_search",
                                "arguments": "{not-json}",
                            },
                        }]
                    }
                }]
            })

        with pytest.raises(ModelAdapterError) as error:
            await ModelAdapter(
                ModelConfig(provider="openai", model="test", api_key="synthetic-secret"),
                httpx.MockTransport(handler),
            ).complete(request())
        assert error.value.code == "MODEL_RESPONSE_INVALID"

    asyncio.run(valid_tool_only())
    asyncio.run(malformed_arguments())


def test_stream_ignores_keepalive_and_stops_at_done_with_resource_closed():
    async def scenario():
        source = TrackingStream(
            [
                b": keepalive\n\ndata:\n\n",
                b'data: {"choices":[{"delta":{"content":"Hi"}}]}\n\n',
                b"data: [DONE]\n\n",
                b'data: {"choices":[{"delta":{"content":"ignored"}}]}\n\n',
            ]
        )

        async def streamed(_request):
            return httpx.Response(
                200, stream=source, headers={"content-type": "text/event-stream"}
            )

        adapter = ModelAdapter(
            ModelConfig(provider="openai", model="test", api_key="synthetic-secret"),
            httpx.MockTransport(streamed),
        )
        chunks = [chunk.text async for chunk in adapter.stream(request())]
        assert chunks == ["Hi"]
        assert source.closed

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "event",
    [b"data: not-json\n\n", b'data: {"choices":["private-remote-value"]}\n\n'],
)
def test_malformed_stream_events_are_stable_and_close_resource(event):
    async def scenario():
        source = TrackingStream([event])

        async def streamed(_request):
            return httpx.Response(200, stream=source)

        adapter = ModelAdapter(
            ModelConfig(provider="openai", model="test", api_key="synthetic-secret"),
            httpx.MockTransport(streamed),
        )
        with pytest.raises(ModelAdapterError) as error:
            async for _ in adapter.stream(request()):
                pass
        assert error.value.code == "MODEL_RESPONSE_INVALID"
        assert "private-remote-value" not in str(error.value)
        assert error.value.__cause__ is None
        assert source.closed

    asyncio.run(scenario())


def test_midstream_connection_error_is_stable_and_closes_resource():
    async def scenario():
        source = TrackingStream(
            [b'data: {"choices":[{"delta":{"content":"Hi"}}]}\n\n'],
            error=httpx.ReadError(
                "synthetic-secret stream detail",
                request=httpx.Request("POST", "https://api.openai.com"),
            ),
        )

        async def streamed(_request):
            return httpx.Response(200, stream=source)

        adapter = ModelAdapter(
            ModelConfig(provider="openai", model="test", api_key="synthetic-secret"),
            httpx.MockTransport(streamed),
        )
        chunks = []
        with pytest.raises(ModelAdapterError) as error:
            async for chunk in adapter.stream(request()):
                chunks.append(chunk.text)
        assert chunks == ["Hi"]
        assert error.value.code == "MODEL_NETWORK_ERROR"
        assert "synthetic-secret" not in str(error.value)
        assert error.value.__cause__ is None
        assert source.closed

    asyncio.run(scenario())


def test_stream_timeout_is_total_and_closes_resource():
    async def scenario():
        event = b'data: {"choices":[{"delta":{"content":"x"}}]}\n\n'
        source = TrackingStream([event, event, event], delay=0.03)

        async def streamed(_request):
            return httpx.Response(200, stream=source)

        adapter = ModelAdapter(
            ModelConfig(
                provider="openai",
                model="test",
                api_key="synthetic-secret",
                timeout_seconds=0.07,
            ),
            httpx.MockTransport(streamed),
        )
        chunks = []
        with pytest.raises(ModelAdapterError) as error:
            async for chunk in adapter.stream(request()):
                chunks.append(chunk.text)
        assert 0 < len(chunks) < 3
        assert error.value.code == "MODEL_TIMEOUT"
        assert source.closed

    asyncio.run(scenario())


def test_stream_cancellation_propagates_and_closes_resource():
    async def scenario():
        started = asyncio.Event()
        source = BlockingStream(started)

        async def streamed(_request):
            return httpx.Response(200, stream=source)

        adapter = ModelAdapter(
            ModelConfig(provider="openai", model="test", api_key="synthetic-secret"),
            httpx.MockTransport(streamed),
        )
        stream = adapter.stream(request())
        task = asyncio.create_task(anext(stream))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert source.closed

    asyncio.run(scenario())


def test_cancellation_propagates_without_becoming_a_model_error():
    async def scenario():
        started = asyncio.Event()

        async def blocked(_request):
            started.set()
            await asyncio.Event().wait()

        adapter = ModelAdapter(
            ModelConfig(provider="openai", model="test", api_key="synthetic-secret"),
            httpx.MockTransport(blocked),
        )
        task = asyncio.create_task(adapter.complete(request()))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
