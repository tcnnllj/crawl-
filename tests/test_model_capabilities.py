import asyncio

import pytest

from backend.capability_probe import CapabilityProbe
from backend.credential_store import FakeCredentialStore
from backend.model_adapter import ModelProvider, ModelResponse
from backend.model_capabilities import CapabilityStatus, ModelCapability
from backend.model_settings import (
    ConnectionCreateInput,
    ConnectionUpdateInput,
    ModelProfileInput,
    ModelSettingsService,
)
from backend.task_repository import SQLiteTaskRepository
from backend.tool_registry import ToolCall


@pytest.mark.parametrize("text,available", [
    ("OK", True), ("  OK.\n", True), ("OK!", True), ("OK。", True),
    ("", False), ("NOT OK", False), ("OK, but unavailable", False),
])
def test_text_probe_accepts_acknowledgment_punctuation_only(text, available):
    response = ModelResponse(
        provider=ModelProvider.CUSTOM, model="local-model", text=text, finish_reason="stop",
    )
    probe = CapabilityProbe(None)
    assert probe._validate(ModelCapability.TEXT, response).available is available


@pytest.mark.parametrize("capability,text", [
    (ModelCapability.VISION, "RED."), (ModelCapability.AUDIO_INPUT, "8000."),
])
def test_nontext_probe_keeps_exact_answer_requirement(capability, text):
    response = ModelResponse(
        provider=ModelProvider.CUSTOM, model="local-model", text=text, finish_reason="stop",
    )
    assert not CapabilityProbe(None)._validate(capability, response).available


class ProbeModel:
    def __init__(self, provider, tool_supported=True):
        self.provider = provider
        self.tool_supported = tool_supported
        self.requests = []

    async def complete(self, request):
        self.requests.append(request)
        if request.tools:
            calls = [ToolCall(id="probe-call", name="capability_probe", arguments={"ok": True})]
            if not self.tool_supported:
                calls = []
            return ModelResponse(
                provider=self.provider,
                model="probe-model",
                text="",
                finish_reason="tool_calls" if calls else "stop",
                tool_calls=calls,
            )
        if request.response_schema:
            return ModelResponse(
                provider=self.provider,
                model="probe-model",
                text='{"ok":true}',
                finish_reason="stop",
                structured_output={"ok": True},
            )
        if request.media:
            text = "RED" if request.media[0].media_type.value == "image" else "8000"
            return ModelResponse(
                provider=self.provider, model="probe-model", text=text, finish_reason="stop",
            )
        return ModelResponse(
            provider=self.provider, model="probe-model", text="OK", finish_reason="stop",
        )


class ProbeFactory:
    def __init__(self, tool_supported=True):
        self.tool_supported = tool_supported
        self.models = []

    def __call__(self, config):
        model = ProbeModel(config.provider, self.tool_supported)
        self.models.append(model)
        return model


def _service(tmp_path, factory):
    repository = SQLiteTaskRepository(tmp_path / "app.db")
    return ModelSettingsService(repository.path, FakeCredentialStore(), model_adapter_factory=factory)


def _by_capability(connection):
    return {item.capability: item for item in connection.capabilities}


def test_gemini_probe_verifies_only_bounded_internal_artifacts_and_invalidates(tmp_path):
    factory = ProbeFactory()
    service = _service(tmp_path, factory)
    connection = service.create_connection(ConnectionCreateInput(
        providerPresetId="gemini", credential="probe-secret", isDefault=True,
    ))

    result = asyncio.run(service.test_connection(connection.connection_id))
    verified = _by_capability(service.get_connection_response(connection.connection_id))

    assert result.success
    assert set(verified) == set(ModelCapability)
    assert all(item.status is CapabilityStatus.AVAILABLE for item in verified.values())
    assert all(item.catalog_declared and item.verified_at and item.error_code is None for item in verified.values())
    requests = factory.models[0].requests
    assert len(requests) == len(ModelCapability)
    assert all(request.max_tokens == CapabilityProbe.MAX_TOKENS for request in requests)
    assert all(not request.media or len(request.media[0].data) < 100 for request in requests)
    vision_request = next(request for request in requests if request.media and request.media[0].media_type.value == "image")
    audio_request = next(request for request in requests if request.media and request.media[0].media_type.value == "audio")
    assert "red" not in vision_request.messages[0].content.casefold()
    assert "8000" not in audio_request.messages[0].content

    service.set_credential(connection.connection_id, "rotated-probe-secret")
    invalidated = _by_capability(service.get_connection_response(connection.connection_id))
    assert all(item.status is CapabilityStatus.UNKNOWN and item.verified_at is None for item in invalidated.values())

    disabled = service.update_connection(connection.connection_id, ConnectionUpdateInput(enabled=False))
    assert all(item.status is CapabilityStatus.UNAVAILABLE for item in disabled.capabilities)


def test_optional_probe_failure_is_unknown_and_does_not_fail_text_connection(tmp_path):
    factory = ProbeFactory(tool_supported=False)
    service = _service(tmp_path, factory)
    connection = service.create_connection(ConnectionCreateInput(
        providerPresetId="openai", credential="probe-secret", isDefault=True,
    ))

    result = asyncio.run(service.test_connection(connection.connection_id))
    snapshots = _by_capability(service.get_connection_response(connection.connection_id))

    assert result.success
    assert snapshots[ModelCapability.TEXT].status is CapabilityStatus.AVAILABLE
    assert snapshots[ModelCapability.TOOL_CALLING].status is CapabilityStatus.UNKNOWN
    assert snapshots[ModelCapability.TOOL_CALLING].error_code == "MODEL_CAPABILITY_NOT_VERIFIED"
    assert snapshots[ModelCapability.VISION].status is CapabilityStatus.UNAVAILABLE
    assert snapshots[ModelCapability.VISION].catalog_declared is False


def test_legacy_custom_connection_always_has_conservative_snapshot_rows(tmp_path):
    service = _service(tmp_path, ProbeFactory())
    profile = service.create_profile(ModelProfileInput(
        name="Local compatibility model",
        provider="custom",
        model="local-model",
        baseUrl="http://127.0.0.1:8080/v1/chat/completions",
    ))

    legacy = service.get_connection_response(profile.id)
    disabled = service.update_connection(profile.id, ConnectionUpdateInput(enabled=False))

    assert legacy.legacy and legacy.provider_preset_id == "legacy-custom"
    assert len(legacy.capabilities) == len(ModelCapability)
    assert all(
        item.status is CapabilityStatus.UNKNOWN and not item.catalog_declared
        for item in legacy.capabilities
    )
    assert all(item.status is CapabilityStatus.UNAVAILABLE for item in disabled.capabilities)
