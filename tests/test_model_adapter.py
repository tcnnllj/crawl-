import asyncio
import base64
import json

import httpx
import pytest
from pydantic import ValidationError

from backend.model_adapter import (
    ModelAdapter,
    ModelAdapterError,
    ModelConfig,
    ModelMediaInput,
    ModelMessage,
    ModelProvider,
    ModelRequest,
    normalize_finish_reason,
)
from backend.model_capabilities import ModelFinish, ModelResourceLimits
from backend.tool_registry import ToolCall, ToolDefinition, ToolResult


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


def test_provider_response_scrubs_the_configured_key_from_text_and_tool_arguments():
    async def scenario():
        secret = "adapter-exact-secret"

        async def handler(_request):
            return httpx.Response(200, json={
                "choices": [{
                    "message": {
                        "content": f"The key is {secret}",
                        "tool_calls": [{
                            "id": "call-1", "type": "function",
                            "function": {
                                "name": "platform_search",
                                "arguments": json.dumps({"platform": "xhs", "keywords": secret}),
                            },
                        }],
                    },
                }],
            })

        response = await ModelAdapter(
            ModelConfig(provider="openai", model="test", api_key=secret),
            httpx.MockTransport(handler),
        ).complete(ModelRequest(messages=[ModelMessage(role="user", content="Search")]))

        assert secret not in response.model_dump_json()
        assert response.text == "The key is ***"
        assert response.tool_calls[0].arguments == {"platform": "xhs", "keywords": "***"}

    asyncio.run(scenario())


def test_stream_redacts_a_configured_secret_split_across_sse_events():
    async def scenario():
        secret = "split-secret-must-never-escape"
        events = [
            {"choices": [{"delta": {"content": secret[:11]}, "finish_reason": None}]},
            {"choices": [{"delta": {"content": secret[11:]}, "finish_reason": "stop"}]},
        ]

        async def handler(_request):
            return httpx.Response(
                200,
                text="".join(f"data: {json.dumps(event)}\n\n" for event in events),
                headers={"content-type": "text/event-stream"},
            )

        adapter = ModelAdapter(
            ModelConfig(provider="openai", model="test", api_key=secret),
            httpx.MockTransport(handler),
        )
        emitted = "".join([chunk.text async for chunk in adapter.stream(request())])

        assert secret not in emitted

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("reason", "tool_calls", "expected"),
    [
        ("stop", False, ModelFinish.COMPLETE),
        ("end_turn", False, ModelFinish.COMPLETE),
        ("STOP", False, ModelFinish.COMPLETE),
        ("length", False, ModelFinish.TRUNCATED),
        ("max_tokens", False, ModelFinish.TRUNCATED),
        ("MAX_TOKENS", False, ModelFinish.TRUNCATED),
        ("content_filter", False, ModelFinish.CONTENT_FILTERED_OR_REFUSED),
        ("SAFETY", False, ModelFinish.CONTENT_FILTERED_OR_REFUSED),
        ("SPII", False, ModelFinish.CONTENT_FILTERED_OR_REFUSED),
        ("cancelled", False, ModelFinish.CANCELLED),
        ("tool_calls", True, ModelFinish.TOOL_CALL),
        ("STOP", True, ModelFinish.TOOL_CALL),
        ("unrecognized-provider-state", False, ModelFinish.FAILED),
    ],
)
def test_finish_reason_normalization_is_provider_independent(reason, tool_calls, expected):
    assert normalize_finish_reason(reason, has_tool_calls=tool_calls) is expected


def test_missing_provider_finish_is_failed_and_empty_filtered_response_is_preserved():
    async def scenario():
        async def handler(_request):
            return httpx.Response(200, json={
                "choices": [{"message": {"content": ""}, "finish_reason": "content_filter"}],
            })

        filtered = await ModelAdapter(
            ModelConfig(provider="openai", model="test", api_key="synthetic-secret"),
            httpx.MockTransport(handler),
        ).complete(request())
        assert filtered.text == ""
        assert filtered.finish is ModelFinish.CONTENT_FILTERED_OR_REFUSED

        async def missing_finish(_request):
            return httpx.Response(200, json={"choices": [{"message": {"content": "ambiguous"}}]})

        unknown = await ModelAdapter(
            ModelConfig(provider="openai", model="test", api_key="synthetic-secret"),
            httpx.MockTransport(missing_finish),
        ).complete(request())
        assert unknown.finish is ModelFinish.FAILED

    asyncio.run(scenario())


def test_media_contract_rejects_paths_unknown_mimes_and_empty_payloads():
    for value in (
        {"mediaType": "image", "mimeType": "video/mp4", "data": b"not-video"},
        {"mediaType": "image", "mimeType": "image/png", "data": b""},
        {"mediaType": "image", "mimeType": "image/png", "data": r"E:\\user\\secret.png"},
    ):
        with pytest.raises(ModelAdapterError) as error:
            ModelMediaInput(**value)
        assert error.value.code == "MODEL_MEDIA_INVALID"


def test_stream_redacts_a_sensitive_assignment_split_across_sse_events():
    async def scenario():
        events = [
            {"choices": [{"delta": {"content": "api_key=not-for-"}, "finish_reason": None}]},
            {"choices": [{"delta": {"content": "output done"}, "finish_reason": "stop"}]},
        ]

        async def handler(_request):
            return httpx.Response(
                200,
                text="".join(f"data: {json.dumps(event)}\n\n" for event in events),
                headers={"content-type": "text/event-stream"},
            )

        adapter = ModelAdapter(
            ModelConfig(provider="openai", model="test", api_key="synthetic-secret"),
            httpx.MockTransport(handler),
        )
        emitted = "".join([chunk.text async for chunk in adapter.stream(request())])

        assert "not-for-output" not in emitted
        assert "api_key=***" in emitted

    asyncio.run(scenario())


def test_stream_does_not_flush_held_text_after_a_non_normal_finish():
    async def scenario():
        secret = "secret-prefix-that-must-not-flush"
        events = [
            {"choices": [{"delta": {"content": secret[:12]}, "finish_reason": None}]},
            {"choices": [{"delta": {}, "finish_reason": "length"}]},
        ]

        async def handler(_request):
            return httpx.Response(
                200,
                text="".join(f"data: {json.dumps(event)}\n\n" for event in events) + "data: [DONE]\n\n",
                headers={"content-type": "text/event-stream"},
            )

        adapter = ModelAdapter(
            ModelConfig(provider="openai", model="test", api_key=secret),
            httpx.MockTransport(handler),
        )
        chunks = [chunk async for chunk in adapter.stream(request())]

        assert "".join(chunk.text for chunk in chunks) == ""
        assert chunks[-1].finish is ModelFinish.TRUNCATED

    asyncio.run(scenario())


def test_stream_normal_end_flushes_safe_held_text():
    async def scenario():
        events = [
            {"choices": [{"delta": {"content": "safe http:"}, "finish_reason": None}]},
            {"choices": [{"delta": {}, "finish_reason": "stop"}]},
        ]

        async def handler(_request):
            return httpx.Response(
                200,
                text="".join(f"data: {json.dumps(event)}\n\n" for event in events) + "data: [DONE]\n\n",
                headers={"content-type": "text/event-stream"},
            )

        adapter = ModelAdapter(
            ModelConfig(provider="openai", model="test", api_key="configured-secret"),
            httpx.MockTransport(handler),
        )
        assert "".join([chunk.text async for chunk in adapter.stream(request())]) == "safe http:"

    asyncio.run(scenario())


def test_stream_redaction_covers_every_exact_secret_split_and_overlapping_secrets():
    async def emitted(chunks, primary, extra=()):
        events = [
            {"choices": [{"delta": {"content": chunk}, "finish_reason": "stop" if index == len(chunks) - 1 else None}]}
            for index, chunk in enumerate(chunks)
        ]

        async def handler(_request):
            return httpx.Response(
                200,
                text="".join(f"data: {json.dumps(event)}\n\n" for event in events) + "data: [DONE]\n\n",
                headers={"content-type": "text/event-stream"},
            )

        adapter = ModelAdapter(
            ModelConfig(provider="openai", model="test", api_key=primary),
            httpx.MockTransport(handler),
            redaction_secrets=extra,
        )
        return "".join([chunk.text async for chunk in adapter.stream(request())])

    async def scenario():
        primary = "N04-exact-secret"
        for split in range(1, len(primary)):
            assert primary not in await emitted([primary[:split], primary[split:]], primary)
        assert primary not in await emitted(list(primary), primary)

        shorter = "shared-secret"
        longer = "shared-secret-with-suffix"
        for split in range(1, len(longer)):
            output = await emitted([longer[:split], longer[split:]], primary, (shorter, longer))
            assert shorter not in output
            assert longer not in output
        output = await emitted(
            [f"{longer} {shorter} {longer}"], primary, (shorter, longer)
        )
        assert primary not in output
        assert shorter not in output
        assert longer not in output
        assert output.count("***") >= 3

    asyncio.run(scenario())


def test_stream_redaction_handles_split_headers_and_proxy_urls_without_corrupting_normal_words():
    async def scenario():
        events = [
            {"choices": [{"delta": {"content": "Authorization: Bearer provider-"}, "finish_reason": None}]},
            {"choices": [{"delta": {"content": "secret\nhttp:"}, "finish_reason": None}]},
            {"choices": [{"delta": {"content": "//proxy-user:proxy-pass@example.test/a?token=url-token design assignment"}, "finish_reason": "stop"}]},
        ]

        async def handler(_request):
            return httpx.Response(
                200,
                text="".join(f"data: {json.dumps(event)}\n\n" for event in events) + "data: [DONE]\n\n",
                headers={"content-type": "text/event-stream"},
            )

        adapter = ModelAdapter(
            ModelConfig(provider="openai", model="test", api_key="configured-secret"),
            httpx.MockTransport(handler),
        )
        output = "".join([chunk.text async for chunk in adapter.stream(request())])

        assert "provider-secret" not in output
        assert "proxy-user" not in output
        assert "proxy-pass" not in output
        assert "url-token" not in output
        assert "design assignment" in output

    asyncio.run(scenario())


def test_stream_redaction_covers_every_sensitive_syntax_split():
    async def emitted(chunks):
        events = [
            {"choices": [{"delta": {"content": chunk}, "finish_reason": "stop" if index == len(chunks) - 1 else None}]}
            for index, chunk in enumerate(chunks)
        ]

        async def handler(_request):
            return httpx.Response(
                200,
                text="".join(f"data: {json.dumps(event)}\n\n" for event in events) + "data: [DONE]\n\n",
                headers={"content-type": "text/event-stream"},
            )

        adapter = ModelAdapter(
            ModelConfig(provider="openai", model="test", api_key="configured-secret"),
            httpx.MockTransport(handler),
        )
        return "".join([chunk.text async for chunk in adapter.stream(request())])

    async def scenario():
        cases = (
            ("token: token-value-must-not-escape done", "token-value-must-not-escape"),
            ("token = spaced-token-value-must-not-escape done", "spaced-token-value-must-not-escape"),
            ("token[] = bracket-token-value-must-not-escape done", "bracket-token-value-must-not-escape"),
            ("api-key = hyphen-key-value-must-not-escape done", "hyphen-key-value-must-not-escape"),
            ("my_token = underscore-key-value-must-not-escape done", "underscore-key-value-must-not-escape"),
            ("session-id = session-key-value-must-not-escape done", "session-key-value-must-not-escape"),
            ("Authorization: Bearer header-value-must-not-escape\nnext", "header-value-must-not-escape"),
            ("Cookie: cookie-value-must-not-escape\nnext", "cookie-value-must-not-escape"),
            ('{"api_key": "json-value-must-not-escape"}', "json-value-must-not-escape"),
            ('{"api_key":"json-value-before-space-must-not-escape"} done', "json-value-before-space-must-not-escape"),
            ('"api_key":"bare-json-value-before-space-must-not-escape" done', "bare-json-value-before-space-must-not-escape"),
            ('{"api_key" : "spaced-json-value-must-not-escape"}', "spaced-json-value-must-not-escape"),
        )
        for value, secret in cases:
            for split in range(1, len(value)):
                output = await emitted([value[:split], value[split:]])
                assert secret not in output, (value, split, output)
            assert secret not in await emitted(list(value))

        output = await emitted([
            'prefix {"api_key":"first-secret"} mid {"',
            'token":"second-secret"} tail',
        ])
        assert "first-secret" not in output
        assert "second-secret" not in output

    asyncio.run(scenario())


def test_stream_redaction_keeps_escaped_quoted_values_across_every_split():
    async def emitted(chunks):
        events = [
            {"choices": [{"delta": {"content": chunk}, "finish_reason": "stop" if index == len(chunks) - 1 else None}]}
            for index, chunk in enumerate(chunks)
        ]

        async def handler(_request):
            return httpx.Response(
                200,
                text="".join(f"data: {json.dumps(event)}\n\n" for event in events) + "data: [DONE]\n\n",
                headers={"content-type": "text/event-stream"},
            )

        adapter = ModelAdapter(
            ModelConfig(provider="openai", model="test", api_key="configured-secret"),
            httpx.MockTransport(handler),
        )
        return "".join([chunk.text async for chunk in adapter.stream(request())])

    async def scenario():
        value = r'{"token":"escaped-value-\"must-not-escape"}'
        for chunks in ([value[:split], value[split:]] for split in range(1, len(value))):
            output = await emitted(chunks)
            assert "escaped-value" not in output
            assert "must-not-escape" not in output
        output = await emitted([value])
        assert "escaped-value" not in output
        assert "must-not-escape" not in output
        output = await emitted(list(value))
        assert "escaped-value" not in output
        assert "must-not-escape" not in output

    asyncio.run(scenario())


def test_stream_error_and_cancellation_discard_held_redaction_tail():
    class PartialThenBlock(httpx.AsyncByteStream):
        def __init__(self):
            self.started = asyncio.Event()
            self.closed = False

        async def __aiter__(self):
            yield b'data: {"choices":[{"delta":{"content":"held-secret"}}]}\n\n'
            self.started.set()
            await asyncio.Event().wait()

        async def aclose(self):
            self.closed = True

    async def scenario():
        secret = "held-secret-suffix"
        error_source = TrackingStream(
            [b'data: {"choices":[{"delta":{"content":"held-secret"}}]}\n\n'],
            error=httpx.ReadError("provider disconnected", request=httpx.Request("POST", "https://example.test")),
        )

        async def errored(_request):
            return httpx.Response(200, stream=error_source)

        adapter = ModelAdapter(
            ModelConfig(provider="openai", model="test", api_key=secret),
            httpx.MockTransport(errored),
        )
        output = []
        with pytest.raises(ModelAdapterError) as error:
            async for chunk in adapter.stream(request()):
                output.append(chunk.text)
        assert error.value.code == "MODEL_NETWORK_ERROR"
        assert "held-secret" not in "".join(output)
        assert error_source.closed

        cancelled_source = PartialThenBlock()

        async def blocked(_request):
            return httpx.Response(200, stream=cancelled_source)

        adapter = ModelAdapter(
            ModelConfig(provider="openai", model="test", api_key=secret),
            httpx.MockTransport(blocked),
        )
        stream = adapter.stream(request())
        task = asyncio.create_task(anext(stream))
        await cancelled_source.started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert cancelled_source.closed

    asyncio.run(scenario())


def test_gemini_uses_only_internal_bytes_for_media_and_validates_structured_output():
    async def scenario():
        image = b"\x89PNG\r\n\x1a\ntrusted-artifact"
        schema = {
            "type": "object",
            "properties": {"ok": {"type": "boolean"}},
            "required": ["ok"],
            "additionalProperties": False,
        }

        async def handler(http_request):
            body = json.loads(http_request.content)
            assert body["contents"] == [{"role": "user", "parts": [
                {"text": "Inspect this internal artifact."},
                {"inlineData": {"mimeType": "image/png", "data": base64.b64encode(image).decode("ascii")}},
            ]}]
            assert body["generationConfig"] == {
                "maxOutputTokens": 1024,
                "responseMimeType": "application/json",
                "responseSchema": schema,
            }
            return httpx.Response(200, json={
                "candidates": [{
                    "content": {"parts": [{"text": '{"ok":true}'}]},
                    "finishReason": "STOP",
                }],
            })

        response = await ModelAdapter(
            ModelConfig(provider="gemini", model="gemini-test", api_key="synthetic-secret"),
            httpx.MockTransport(handler),
        ).complete(ModelRequest(
            messages=[ModelMessage(role="user", content="Inspect this internal artifact.")],
            media=[ModelMediaInput(mediaType="image", mimeType="image/png", data=image)],
            responseSchema=schema,
        ))

        assert response.finish is ModelFinish.COMPLETE
        assert response.structured_output == {"ok": True}

    asyncio.run(scenario())


def test_media_and_structured_requests_are_rejected_for_non_gemini_protocols():
    async def scenario():
        adapter = ModelAdapter(
            ModelConfig(provider="openai", model="test", api_key="synthetic-secret"),
            httpx.MockTransport(lambda _request: httpx.Response(200, json={})),
        )
        with pytest.raises(ModelAdapterError) as error:
            await adapter.complete(ModelRequest(
                messages=[ModelMessage(role="user", content="Inspect")],
                media=[ModelMediaInput(mediaType="image", mimeType="image/png", data=b"trusted")],
            ))
        assert error.value.code == "MODEL_CAPABILITY_UNSUPPORTED"

    asyncio.run(scenario())


def test_model_response_and_tool_arguments_have_bounded_byte_reads():
    async def scenario():
        async def oversized_body(_request):
            return httpx.Response(200, content=b"{" + b"x" * 128 + b"}")

        adapter = ModelAdapter(
            ModelConfig(provider="openai", model="test", api_key="synthetic-secret"),
            httpx.MockTransport(oversized_body),
            limits=ModelResourceLimits(max_response_bytes=64),
        )
        with pytest.raises(ModelAdapterError) as error:
            await adapter.complete(request())
        assert error.value.code == "MODEL_RESPONSE_TOO_LARGE"

        async def oversized_arguments(_request):
            return httpx.Response(200, json={"choices": [{"message": {"tool_calls": [{
                "id": "call-1", "function": {
                    "name": "platform_search", "arguments": json.dumps({"value": "x" * 128}),
                },
            }]}, "finish_reason": "tool_calls"}]})

        adapter = ModelAdapter(
            ModelConfig(provider="openai", model="test", api_key="synthetic-secret"),
            httpx.MockTransport(oversized_arguments),
            limits=ModelResourceLimits(max_tool_argument_bytes=64),
        )
        with pytest.raises(ModelAdapterError) as error:
            await adapter.complete(request())
        assert error.value.code == "MODEL_TOOL_ARGUMENT_TOO_LARGE"

    asyncio.run(scenario())


def test_resource_limits_accept_exact_boundaries_and_reject_every_overage():
    async def scenario():
        response_payload = json.dumps({
            "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
        }).encode()

        async def exact_response(_request):
            return httpx.Response(200, content=response_payload)

        exact = ModelAdapter(
            ModelConfig(provider="openai", model="test", api_key="synthetic-secret"),
            httpx.MockTransport(exact_response),
            limits=ModelResourceLimits(max_response_bytes=len(response_payload)),
        )
        assert (await exact.complete(request())).text == "ok"

        async def too_large_response(_request):
            return httpx.Response(200, content=response_payload)

        oversized = ModelAdapter(
            ModelConfig(provider="openai", model="test", api_key="synthetic-secret"),
            httpx.MockTransport(too_large_response),
            limits=ModelResourceLimits(max_response_bytes=len(response_payload) - 1),
        )
        with pytest.raises(ModelAdapterError, match="too large") as error:
            await oversized.complete(request())
        assert error.value.code == "MODEL_RESPONSE_TOO_LARGE"

        event = json.dumps({"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}]}).encode()
        stream_payload = b"data: " + event + b"\n\ndata: [DONE]\n\n"

        async def stream_handler(_request):
            return httpx.Response(200, content=stream_payload)

        exact_stream = ModelAdapter(
            ModelConfig(provider="openai", model="test", api_key="synthetic-secret"),
            httpx.MockTransport(stream_handler),
            limits=ModelResourceLimits(max_sse_event_bytes=len(event)),
        )
        assert "".join([chunk.text async for chunk in exact_stream.stream(request())]) == "ok"

        too_large_event = ModelAdapter(
            ModelConfig(provider="openai", model="test", api_key="synthetic-secret"),
            httpx.MockTransport(stream_handler),
            limits=ModelResourceLimits(max_sse_event_bytes=len(event) - 1),
        )
        with pytest.raises(ModelAdapterError) as error:
            async for _ in too_large_event.stream(request()):
                pass
        assert error.value.code == "MODEL_STREAM_EVENT_TOO_LARGE"

        too_large_stream = ModelAdapter(
            ModelConfig(provider="openai", model="test", api_key="synthetic-secret"),
            httpx.MockTransport(stream_handler),
            limits=ModelResourceLimits(
                max_sse_event_bytes=len(event), max_stream_bytes=len(stream_payload) - 1,
            ),
        )
        with pytest.raises(ModelAdapterError) as error:
            async for _ in too_large_stream.stream(request()):
                pass
        assert error.value.code == "MODEL_STREAM_TOO_LARGE"

        schema = {"type": "object"}
        schema_bytes = len(json.dumps(schema, ensure_ascii=False, separators=(",", ":")).encode())
        media = ModelMediaInput(mediaType="image", mimeType="image/png", data=b"1234")

        async def gemini_handler(_request):
            return httpx.Response(200, json={
                "candidates": [{"content": {"parts": [{"text": "{}"}]}, "finishReason": "STOP"}],
            })

        exact_media = ModelAdapter(
            ModelConfig(provider="gemini", model="test", api_key="synthetic-secret"),
            httpx.MockTransport(gemini_handler),
            limits=ModelResourceLimits(
                max_media_items=1,
                max_media_item_bytes=4,
                max_media_total_bytes=4,
                max_structured_payload_bytes=schema_bytes,
            ),
        )
        assert (await exact_media.complete(ModelRequest(
            messages=[ModelMessage(role="user", content="Inspect")], media=[media], responseSchema=schema,
        ))).structured_output == {}

        for media_items, limits, expected in (
            ([ModelMediaInput(mediaType="image", mimeType="image/png", data=b"12345")],
             ModelResourceLimits(max_media_item_bytes=4), "MODEL_MEDIA_TOO_LARGE"),
            ([media, media], ModelResourceLimits(max_media_items=1), "MODEL_MEDIA_COUNT_EXCEEDED"),
            ([ModelMediaInput(mediaType="image", mimeType="image/png", data=b"12"),
              ModelMediaInput(mediaType="image", mimeType="image/png", data=b"34")],
             ModelResourceLimits(max_media_items=2, max_media_total_bytes=3), "MODEL_MEDIA_TOTAL_TOO_LARGE"),
        ):
            adapter = ModelAdapter(
                ModelConfig(provider="gemini", model="test", api_key="synthetic-secret"),
                httpx.MockTransport(gemini_handler), limits=limits,
            )
            with pytest.raises(ModelAdapterError) as error:
                await adapter.complete(ModelRequest(
                    messages=[ModelMessage(role="user", content="Inspect")], media=media_items,
                ))
            assert error.value.code == expected

        structured_overage = ModelAdapter(
            ModelConfig(provider="gemini", model="test", api_key="synthetic-secret"),
            httpx.MockTransport(gemini_handler),
            limits=ModelResourceLimits(max_structured_payload_bytes=schema_bytes - 1),
        )
        with pytest.raises(ModelAdapterError) as error:
            await structured_overage.complete(ModelRequest(
                messages=[ModelMessage(role="user", content="Inspect")], responseSchema=schema,
            ))
        assert error.value.code == "MODEL_STRUCTURED_PAYLOAD_TOO_LARGE"

    asyncio.run(scenario())


def test_sse_parser_accepts_many_individually_bounded_events_in_one_transport_chunk():
    async def scenario():
        first = json.dumps({"choices": [{"delta": {"content": "a"}, "finish_reason": None}]}).encode()
        second = json.dumps({"choices": [{"delta": {"content": "b"}, "finish_reason": "stop"}]}).encode()
        content = b"data: " + first + b"\n\ndata: " + second + b"\n\ndata: [DONE]\n\n"

        async def handler(_request):
            return httpx.Response(200, content=content)

        adapter = ModelAdapter(
            ModelConfig(provider="openai", model="test", api_key="synthetic-secret"),
            httpx.MockTransport(handler),
            limits=ModelResourceLimits(max_sse_event_bytes=max(len(first), len(second))),
        )
        assert "".join([chunk.text async for chunk in adapter.stream(request())]) == "ab"

    asyncio.run(scenario())


def test_sse_parser_tracks_multiline_and_unterminated_event_sizes():
    async def scenario():
        lines = [b'{"padding":['] + [b"null,"] * 128 + [
            b'null],"choices":[{"delta":{"content":"x"},"finish_reason":"stop"}]}'
        ]
        payload = b"\n".join(lines)
        content = b"".join(b"data: " + line + b"\n" for line in lines) + b"\n"

        async def multiline_handler(_request):
            return httpx.Response(200, content=content)

        adapter = ModelAdapter(
            ModelConfig(provider="openai", model="test", api_key="synthetic-secret"),
            httpx.MockTransport(multiline_handler),
            limits=ModelResourceLimits(max_sse_event_bytes=len(payload)),
        )
        assert "".join([chunk.text async for chunk in adapter.stream(request())]) == "x"

        event = json.dumps({
            "choices": [{"delta": {"content": "x"}, "finish_reason": "stop"}],
        }).encode()

        async def unterminated_handler(_request):
            return httpx.Response(200, content=b"data: " + event)

        adapter = ModelAdapter(
            ModelConfig(provider="openai", model="test", api_key="synthetic-secret"),
            httpx.MockTransport(unterminated_handler),
            limits=ModelResourceLimits(max_sse_event_bytes=len(event) - 1),
        )
        with pytest.raises(ModelAdapterError) as error:
            async for _ in adapter.stream(request()):
                pass
        assert error.value.code == "MODEL_STREAM_EVENT_TOO_LARGE"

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
            [("Hello", "stop")],
            "/chat/completions",
        ),
        (
            "claude",
            [
                {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Hi"}},
                {"type": "message_delta", "delta": {"stop_reason": "end_turn"}},
            ],
            [("Hi", "end_turn")],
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
            [b'data: {"choices":[{"delta":{"content":"Hi."}}]}\n\n'],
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
        assert chunks == ["Hi."]
        assert error.value.code == "MODEL_NETWORK_ERROR"
        assert "synthetic-secret" not in str(error.value)
        assert error.value.__cause__ is None
        assert source.closed

    asyncio.run(scenario())


def test_stream_timeout_is_total_and_closes_resource():
    async def scenario():
        event = b'data: {"choices":[{"delta":{"content":"x."}}]}\n\n'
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


@pytest.mark.parametrize("provider", list(ModelProvider))
@pytest.mark.parametrize("assistant_text", ["", "Checking."])
def test_tool_conversation_round_trip_maps_calls_and_success_and_failure_results(provider, assistant_text):
    async def scenario():
        calls = [
            ToolCall(id="call-1", name="platform_search", arguments={"platform": "xhs"}),
            ToolCall(id="call-2", name="platform_search", arguments={"platform": "dy"}),
        ]
        results = [
            ToolResult(callId="call-1", toolName="platform_search", success=True, data={"taskId": "task-1"}),
            ToolResult(
                callId="call-2", toolName="platform_search", success=False,
                errorCode="TOOL_EXECUTION_FAILED", errorMessage="Tool execution failed.",
            ),
        ]
        requests = []

        async def handler(http_request):
            body = json.loads(http_request.content)
            requests.append(body)
            first = len(requests) == 1
            if provider is ModelProvider.CLAUDE:
                content = [
                    {"type": "thinking", "thinking": "private-reasoning", "signature": "private-signature"},
                    *([{"type": "text", "text": assistant_text}] if assistant_text else []),
                    *[{"type": "tool_use", "id": call.id, "name": call.name, "input": call.arguments} for call in calls],
                ] if first else [{"type": "text", "text": "Finished."}]
                return httpx.Response(200, json={"content": content})
            if provider is ModelProvider.GEMINI:
                parts = [
                    {"thought": True, "text": "private-reasoning"},
                    *([{"text": assistant_text}] if assistant_text else []),
                    *[{"functionCall": {"id": call.id, "name": call.name, "args": call.arguments}} for call in calls],
                ] if first else [{"text": "Finished."}]
                return httpx.Response(200, json={"candidates": [{"content": {"parts": parts}}]})
            message = {
                "content": assistant_text or None,
                "reasoning_content": "private-reasoning",
                "tool_calls": [{
                    "id": call.id, "type": "function",
                    "function": {"name": call.name, "arguments": json.dumps(call.arguments)},
                } for call in calls],
            } if first else {"content": "Finished."}
            return httpx.Response(200, json={"choices": [{"message": message}]})

        config = {"provider": provider, "model": "test", "api_key": "synthetic-secret"}
        if provider is ModelProvider.CUSTOM:
            config["endpoint"] = "https://example.com/v1/chat/completions"
        adapter = ModelAdapter(ModelConfig(**config), httpx.MockTransport(handler))
        messages = request().messages
        response = await adapter.complete(ModelRequest(messages=messages, tools=[tool_definition()]))
        assert response.text == assistant_text
        assert response.tool_calls == calls
        assert "private-" not in response.model_dump_json()
        messages = [
            *messages,
            ModelMessage(role="assistant", content=response.text, tool_calls=response.tool_calls),
            *[ModelMessage(role="tool", tool_result=result) for result in results],
        ]
        final = await adapter.complete(ModelRequest(messages=messages, tools=[tool_definition()]))
        assert final.text == "Finished."
        body = requests[-1]
        assert "private-" not in json.dumps(body)
        if provider is ModelProvider.CLAUDE:
            assert len(body["messages"]) == 3
            assistant, tool = body["messages"][-2:]
            assert assistant["role"] == "assistant"
            if assistant_text:
                assert assistant["content"][0] == {"type": "text", "text": assistant_text}
            assert assistant["content"][bool(assistant_text):] == [
                {"type": "tool_use", "id": call.id, "name": call.name, "input": call.arguments}
                for call in calls
            ]
            assert tool["role"] == "user"
            for block, result in zip(tool["content"], results, strict=True):
                assert block["type"] == "tool_result"
                assert block["tool_use_id"] == result.call_id
                assert block["is_error"] is not result.success
                assert json.loads(block["content"]) == result.model_dump(by_alias=True, exclude_none=True)
        elif provider is ModelProvider.GEMINI:
            assert len(body["contents"]) == 3
            assistant, tool = body["contents"][-2:]
            assert assistant["role"] == "model"
            if assistant_text:
                assert assistant["parts"][0] == {"text": assistant_text}
            assert assistant["parts"][bool(assistant_text):] == [
                {"functionCall": {"id": call.id, "name": call.name, "args": call.arguments}}
                for call in calls
            ]
            assert tool["role"] == "user"
            assert tool["parts"] == [{"functionResponse": {
                "id": result.call_id, "name": result.tool_name,
                "response": result.model_dump(by_alias=True, exclude_none=True),
            }} for result in results]
        else:
            assert len(body["messages"]) == 5
            assistant = body["messages"][2]
            assert assistant["role"] == "assistant"
            assert assistant["content"] == assistant_text
            for item, call in zip(assistant["tool_calls"], calls, strict=True):
                assert item["id"] == call.id
                assert item["type"] == "function"
                assert item["function"]["name"] == call.name
                assert json.loads(item["function"]["arguments"]) == call.arguments
            for item, result in zip(body["messages"][3:], results, strict=True):
                assert item["role"] == "tool"
                assert item["tool_call_id"] == result.call_id
                assert json.loads(item["content"]) == result.model_dump(by_alias=True, exclude_none=True)

    asyncio.run(scenario())


@pytest.mark.parametrize("role", ["system", "user", "assistant", "tool"])
def test_message_rejects_empty_or_misplaced_tool_content(role):
    call = ToolCall(id="call-1", name="platform_search")
    result = ToolResult(callId=call.id, toolName=call.name, success=True)
    invalid = [{"role": role}]
    if role != "assistant":
        invalid.append({"role": role, "content": "Hello", "tool_calls": [call]})
    invalid.append({"role": role, "content": "Hello", "tool_result": result})
    for data in invalid:
        with pytest.raises(ModelAdapterError) as error:
            ModelMessage(**data)
        assert error.value.code == "MODEL_REQUEST_INVALID"


@pytest.mark.parametrize("flow", [
    "orphan", "missing", "interrupted", "duplicate-call", "duplicate-result",
    "wrong-id", "wrong-name", "partial", "second-call-before-results",
])
def test_request_rejects_malformed_tool_flow(flow):
    call = ToolCall(id="call-1", name="platform_search")
    assistant = ModelMessage(role="assistant", tool_calls=[call])
    result = ModelMessage(role="tool", tool_result=ToolResult(
        callId=call.id, toolName=call.name, success=True,
    ))
    user = ModelMessage(role="user", content="Hello")
    flows = {
        "orphan": [user, result],
        "missing": [user, assistant],
        "interrupted": [user, assistant, user, result],
        "duplicate-call": [user, ModelMessage(role="assistant", tool_calls=[call, call]), result],
        "duplicate-result": [user, assistant, result, result],
        "wrong-id": [user, assistant, ModelMessage(role="tool", tool_result=ToolResult(
            callId="other", toolName=call.name, success=True,
        ))],
        "wrong-name": [user, assistant, ModelMessage(role="tool", tool_result=ToolResult(
            callId=call.id, toolName="other", success=True,
        ))],
        "partial": [user, ModelMessage(role="assistant", tool_calls=[
            call, ToolCall(id="call-2", name=call.name),
        ]), result],
        "second-call-before-results": [user, assistant, assistant, result],
    }
    with pytest.raises(ModelAdapterError) as error:
        ModelRequest(messages=flows[flow])
    assert error.value.code == "MODEL_REQUEST_INVALID"
    assert error.value.__cause__ is None


def test_request_accepts_reused_call_ids_after_complete_tool_rounds():
    calls = [ToolCall(id=f"gemini-tool-{index}", name="platform_search") for index in range(2)]
    assistant = ModelMessage(role="assistant", tool_calls=calls)
    results = [ModelMessage(role="tool", tool_result=ToolResult(
        callId=call.id, toolName=call.name, success=True,
    )) for call in reversed(calls)]
    value = ModelRequest(messages=[
        ModelMessage(role="user", content="Hello"),
        assistant, *results, assistant, *results,
    ])
    assert len(value.messages) == 7


@pytest.mark.parametrize("signature_on_call", [True, False])
def test_gemini_signed_tool_response_is_rejected_before_returning_calls(signature_on_call):
    async def scenario():
        parts = [
            {"thought": True, "text": "private-reasoning"},
            {"functionCall": {"name": "platform_search", "args": {}}},
        ]
        parts[1 if signature_on_call else 0]["thoughtSignature"] = "private-signature"

        async def handler(_request):
            return httpx.Response(200, json={"candidates": [{"content": {"parts": parts}}]})

        adapter = ModelAdapter(
            ModelConfig(provider="gemini", model="test", api_key="synthetic-secret"),
            httpx.MockTransport(handler),
        )
        with pytest.raises(ModelAdapterError) as error:
            await adapter.complete(request())
        assert error.value.code == "MODEL_RESPONSE_INVALID"
        assert "private-" not in str(error.value)
        assert error.value.__cause__ is None

    asyncio.run(scenario())


def test_gemini_stream_discards_thought_text():
    async def scenario():
        async def handler(_request):
            event = {"candidates": [{"content": {"parts": [
                {"thought": True, "text": "private-reasoning", "thoughtSignature": "private-signature"},
                {"text": "Answer."},
            ]}}]}
            return httpx.Response(200, text=f"data: {json.dumps(event)}\n\n")

        adapter = ModelAdapter(
            ModelConfig(provider="gemini", model="test", api_key="synthetic-secret"),
            httpx.MockTransport(handler),
        )
        chunks = [chunk.text async for chunk in adapter.stream(request())]
        assert chunks == ["Answer."]

    asyncio.run(scenario())
