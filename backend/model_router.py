from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from .model_adapter import ModelProvider
from .model_catalog import ModelRole, ProviderCatalog, ProviderPreset
from .model_settings_types import ModelProfileLike


class ModelRouterError(RuntimeError):
    def __init__(self, code: str):
        super().__init__("Model connection cannot be routed.")
        self.code = code


class ResolvedModel(BaseModel):
    model_config = ConfigDict(populate_by_name=True, frozen=True)

    connection_id: str = Field(alias="connectionId")
    provider: ModelProvider
    model: str
    endpoint: str
    protocol: str
    role: ModelRole
    catalog_version: str = Field(alias="catalogVersion")
    selection_reason: str = Field(alias="selectionReason")


class ModelRouter:
    def __init__(self, catalog: ProviderCatalog | None = None):
        self.catalog = catalog or ProviderCatalog()

    def resolve(self, profile: ModelProfileLike, role: ModelRole) -> ResolvedModel:
        return self.resolve_candidates(profile, role)[0]

    def resolve_candidates(self, profile: ModelProfileLike, role: ModelRole) -> list[ResolvedModel]:
        preset = self.catalog.match_profile(profile.provider, profile.base_url)
        if preset is None:
            if profile.provider is ModelProvider.CUSTOM and profile.base_url:
                return [ResolvedModel(
                    connectionId=profile.id,
                    provider=profile.provider,
                    model=profile.model,
                    endpoint=profile.base_url,
                    protocol="openai_chat_completions",
                    role=role,
                    catalogVersion="legacy",
                    selectionReason="Legacy custom compatibility connection.",
                )]
            raise ModelRouterError("AI_CONNECTION_UNSUPPORTED")
        candidates = [
            candidate for candidate in preset.candidate_models if role in candidate.roles
        ]
        candidates.sort(key=lambda candidate: candidate.model != profile.model)
        return [
            self._resolved(profile.id, preset, candidate.model, role)
            for candidate in candidates
        ]

    def _resolved(
        self, connection_id: str, preset: ProviderPreset, model: str, role: ModelRole
    ) -> ResolvedModel:
        endpoint = self.catalog.endpoint_for(preset, model)
        if not self.catalog.allowed_host(preset, endpoint):
            raise ModelRouterError("AI_CONNECTION_UNSUPPORTED")
        return ResolvedModel(
            connectionId=connection_id,
            provider=preset.provider,
            model=model,
            endpoint=endpoint,
            protocol=preset.protocol,
            role=role,
            catalogVersion=preset.catalog_version,
            selectionReason="Catalog candidate selected for role.",
        )
