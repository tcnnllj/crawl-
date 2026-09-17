from __future__ import annotations

from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field

from .model_adapter import ModelProvider
from .model_capabilities import ModelCapability


ModelRole = Literal["TEXT_RESEARCH", "TOOL_AGENT"]


@dataclass(frozen=True)
class CandidateModel:
    model: str
    roles: tuple[ModelRole, ...]


@dataclass(frozen=True)
class ProviderPreset:
    provider_preset_id: str
    provider: ModelProvider
    display_name: str
    allowed_hosts: tuple[str, ...]
    protocol: str
    candidate_models: tuple[CandidateModel, ...]
    known_capabilities: tuple[str, ...]
    capabilities: tuple[ModelCapability, ...]
    safe_defaults: dict[str, int | float | str]
    catalog_version: str
    verified_at: str
    endpoint: str
    region_preset: str | None = None


class ProviderPresetResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True, frozen=True)

    provider_preset_id: str = Field(alias="providerPresetId")
    provider: ModelProvider
    display_name: str = Field(alias="displayName")
    region_preset: str | None = Field(alias="regionPreset")
    known_capabilities: list[str] = Field(alias="knownCapabilities")
    capabilities: list[ModelCapability]
    catalog_version: str = Field(alias="catalogVersion")
    verified_at: str = Field(alias="verifiedAt")

    @classmethod
    def from_preset(cls, preset: ProviderPreset) -> "ProviderPresetResponse":
        return cls(
            providerPresetId=preset.provider_preset_id,
            provider=preset.provider,
            displayName=preset.display_name,
            regionPreset=preset.region_preset,
            knownCapabilities=list(preset.known_capabilities),
            capabilities=list(preset.capabilities),
            catalogVersion=preset.catalog_version,
            verifiedAt=preset.verified_at,
        )


CATALOG_VERSION = "2026-09-16"
VERIFIED_AT = "2026-09-16"


PRESETS: tuple[ProviderPreset, ...] = (
    ProviderPreset(
        provider_preset_id="openai",
        provider=ModelProvider.OPENAI,
        display_name="OpenAI",
        allowed_hosts=("api.openai.com",),
        protocol="openai_chat_completions",
        candidate_models=(
            CandidateModel("gpt-4.1-mini", ("TEXT_RESEARCH", "TOOL_AGENT")),
            CandidateModel("gpt-4.1", ("TEXT_RESEARCH", "TOOL_AGENT")),
        ),
        known_capabilities=("text_research", "tool_agent"),
        capabilities=(ModelCapability.TEXT, ModelCapability.TOOL_CALLING),
        safe_defaults={"timeoutSeconds": 60, "maxTokens": 1024},
        catalog_version=CATALOG_VERSION,
        verified_at=VERIFIED_AT,
        endpoint="https://api.openai.com/v1/chat/completions",
    ),
    ProviderPreset(
        provider_preset_id="qwen",
        provider=ModelProvider.QWEN,
        display_name="通义千问",
        allowed_hosts=("dashscope.aliyuncs.com",),
        protocol="openai_chat_completions",
        candidate_models=(
            CandidateModel("qwen-plus", ("TEXT_RESEARCH", "TOOL_AGENT")),
            CandidateModel("qwen-max", ("TEXT_RESEARCH", "TOOL_AGENT")),
        ),
        known_capabilities=("text_research", "tool_agent"),
        capabilities=(ModelCapability.TEXT, ModelCapability.TOOL_CALLING),
        safe_defaults={"timeoutSeconds": 60, "maxTokens": 1024},
        catalog_version=CATALOG_VERSION,
        verified_at=VERIFIED_AT,
        endpoint="https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",
    ),
    ProviderPreset(
        provider_preset_id="deepseek",
        provider=ModelProvider.DEEPSEEK,
        display_name="DeepSeek",
        allowed_hosts=("api.deepseek.com",),
        protocol="openai_chat_completions",
        candidate_models=(
            CandidateModel("deepseek-chat", ("TEXT_RESEARCH", "TOOL_AGENT")),
            CandidateModel("deepseek-reasoner", ("TEXT_RESEARCH",)),
        ),
        known_capabilities=("text_research", "tool_agent"),
        capabilities=(ModelCapability.TEXT, ModelCapability.TOOL_CALLING),
        safe_defaults={"timeoutSeconds": 60, "maxTokens": 1024},
        catalog_version=CATALOG_VERSION,
        verified_at=VERIFIED_AT,
        endpoint="https://api.deepseek.com/chat/completions",
    ),
    ProviderPreset(
        provider_preset_id="claude",
        provider=ModelProvider.CLAUDE,
        display_name="Claude",
        allowed_hosts=("api.anthropic.com",),
        protocol="anthropic_messages",
        candidate_models=(
            CandidateModel("claude-sonnet-4-5-20250929", ("TEXT_RESEARCH", "TOOL_AGENT")),
            CandidateModel("claude-haiku-4-5-20251001", ("TEXT_RESEARCH", "TOOL_AGENT")),
        ),
        known_capabilities=("text_research", "tool_agent"),
        capabilities=(ModelCapability.TEXT, ModelCapability.TOOL_CALLING),
        safe_defaults={"timeoutSeconds": 60, "maxTokens": 1024},
        catalog_version=CATALOG_VERSION,
        verified_at=VERIFIED_AT,
        endpoint="https://api.anthropic.com/v1/messages",
    ),
    ProviderPreset(
        provider_preset_id="gemini",
        provider=ModelProvider.GEMINI,
        display_name="Gemini",
        allowed_hosts=("generativelanguage.googleapis.com",),
        protocol="gemini_generate_content",
        candidate_models=(
            CandidateModel("gemini-2.5-flash", ("TEXT_RESEARCH", "TOOL_AGENT")),
            CandidateModel("gemini-2.5-pro", ("TEXT_RESEARCH", "TOOL_AGENT")),
        ),
        known_capabilities=("text_research", "tool_agent"),
        capabilities=(
            ModelCapability.TEXT,
            ModelCapability.TOOL_CALLING,
            ModelCapability.STRUCTURED_OUTPUT,
            ModelCapability.VISION,
            ModelCapability.AUDIO_INPUT,
        ),
        safe_defaults={"timeoutSeconds": 60, "maxTokens": 1024},
        catalog_version=CATALOG_VERSION,
        verified_at=VERIFIED_AT,
        endpoint="https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
    ),
)


class ProviderCatalog:
    def __init__(self, presets: tuple[ProviderPreset, ...] = PRESETS):
        self._presets = {preset.provider_preset_id: preset for preset in presets}

    def list_presets(self) -> list[ProviderPreset]:
        return list(self._presets.values())

    def get(self, provider_preset_id: str) -> ProviderPreset:
        try:
            return self._presets[provider_preset_id]
        except KeyError:
            raise KeyError("unknown provider preset") from None

    def match_profile(self, provider: ModelProvider, endpoint: str | None) -> ProviderPreset | None:
        if provider is ModelProvider.CUSTOM:
            return None
        matches = [preset for preset in self._presets.values() if preset.provider is provider]
        if not endpoint:
            return matches[0] if matches else None
        host = _host(endpoint)
        for preset in matches:
            if host in preset.allowed_hosts:
                return preset
        return None

    def endpoint_for(self, preset: ProviderPreset, model: str) -> str:
        return preset.endpoint.format(model=model)

    def allowed_host(self, preset: ProviderPreset, endpoint: str) -> bool:
        return _host(endpoint) in preset.allowed_hosts


def _host(endpoint: str) -> str:
    parsed = urlsplit(endpoint)
    return parsed.hostname.casefold() if parsed.hostname else ""
