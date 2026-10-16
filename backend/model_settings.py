from __future__ import annotations

import asyncio
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter
from typing import Any, Callable
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from .credential_store import (
    MAX_CREDENTIAL_BLOB_BYTES,
    CredentialStore,
    CredentialStoreError,
)
from .capability_probe import CapabilityProbe, CapabilityProbeResult
from .model_capabilities import CapabilitySnapshot, CapabilityStatus, ModelCapability
from .model_catalog import ModelRole, ProviderCatalog, ProviderPreset, ProviderPresetResponse
from .model_adapter import (
    ModelAdapter,
    ModelAdapterError,
    ModelConfig,
    ModelProvider,
    normalize_model_api_key,
)
from .model_router import ModelRouter, ModelRouterError, ResolvedModel


class ModelSettingsError(RuntimeError):
    _MESSAGES = {
        "MODEL_PROFILE_NOT_FOUND": "Model profile was not found.",
        "MODEL_PROFILE_DISABLED": "Model profile is disabled.",
        "MODEL_PROFILE_INVALID": "Model profile is invalid.",
        "MODEL_PROFILE_CREDENTIAL_REQUIRES_RESET": "Delete and set a new credential after changing provider or endpoint.",
        "MODEL_PROFILE_READ_FAILED": "Model profiles could not be read.",
        "MODEL_PROFILE_SAVE_FAILED": "Model profile could not be saved.",
        "MODEL_PROFILE_DELETE_FAILED": "Model profile could not be deleted.",
        "AI_CONNECTION_REQUIRED": "AI connection is required.",
        "AI_CONNECTION_UNSUPPORTED": "AI connection is not supported by the current provider catalog.",
        "MODEL_CREDENTIAL_INVALID": "Model credential is invalid.",
        "CREDENTIAL_NOT_FOUND": "Model credential is not configured.",
        "CREDENTIAL_READ_FAILED": "Model credential could not be read.",
        "CREDENTIAL_WRITE_FAILED": "Model credential could not be saved.",
        "CREDENTIAL_DELETE_FAILED": "Model credential could not be deleted.",
        "CREDENTIAL_UNAVAILABLE": "Secure credential storage is unavailable.",
    }

    def __init__(self, code: str, status_code: int | None = None):
        super().__init__(self._MESSAGES.get(code, "Model settings operation failed."))
        self.code = code
        self.status_code = status_code or {
            "MODEL_PROFILE_NOT_FOUND": 404,
            "MODEL_PROFILE_DISABLED": 409,
            "MODEL_PROFILE_INVALID": 400,
            "MODEL_PROFILE_CREDENTIAL_REQUIRES_RESET": 409,
            "AI_CONNECTION_REQUIRED": 409,
            "AI_CONNECTION_UNSUPPORTED": 409,
            "MODEL_CREDENTIAL_INVALID": 400,
            "CREDENTIAL_NOT_FOUND": 409,
            "CREDENTIAL_UNAVAILABLE": 503,
        }.get(code, 500)


class ModelProfileInput(BaseModel):
    """Only non-secret model settings accepted from the local API."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid", hide_input_in_errors=True)

    name: str = Field(min_length=1, max_length=128)
    provider: ModelProvider
    model: str = Field(min_length=1, max_length=256)
    base_url: str | None = Field(default=None, alias="baseUrl", max_length=2_048)
    timeout_seconds: float = Field(60, alias="timeoutSeconds", gt=0, le=600)
    enabled: bool = True
    is_default: bool | None = Field(default=None, alias="isDefault")

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        value = value.strip()
        if not value or any(ord(character) < 32 for character in value):
            raise ValueError("name is invalid")
        return value

    @field_validator("base_url")
    @classmethod
    def normalize_base_url(cls, value: str | None) -> str | None:
        return value.strip() if value is not None else None


class ModelProfile(BaseModel):
    """Persisted profile. credential_ref is internal and is never an API projection."""

    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)

    id: str = Field(pattern=r"^[0-9a-f]{32}$")
    name: str
    provider: ModelProvider
    model: str
    base_url: str | None = None
    timeout_seconds: float
    enabled: bool
    credential_ref: str = Field(repr=False)
    created_at: datetime
    updated_at: datetime


class ModelProfileResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True, frozen=True)

    id: str
    name: str
    provider: ModelProvider
    model: str
    base_url: str | None = Field(alias="baseUrl")
    timeout_seconds: float = Field(alias="timeoutSeconds")
    enabled: bool
    credential_present: bool = Field(alias="credentialPresent")
    is_default: bool = Field(alias="isDefault")
    created_at: datetime = Field(alias="createdAt")
    updated_at: datetime = Field(alias="updatedAt")

    @classmethod
    def from_profile(
        cls, profile: ModelProfile, credential_present: bool, default_profile_id: str | None
    ) -> ModelProfileResponse:
        return cls(
            id=profile.id,
            name=profile.name,
            provider=profile.provider,
            model=profile.model,
            baseUrl=profile.base_url,
            timeoutSeconds=profile.timeout_seconds,
            enabled=profile.enabled,
            credentialPresent=credential_present,
            isDefault=profile.id == default_profile_id,
            createdAt=profile.created_at,
            updatedAt=profile.updated_at,
        )


class ModelConnectionResult(BaseModel):
    model_config = ConfigDict(populate_by_name=True, frozen=True)

    provider: ModelProvider
    model: str
    success: bool
    latency_ms: int | None = Field(default=None, alias="latencyMs")
    error_code: str | None = Field(default=None, alias="errorCode")


class ConnectionCreateInput(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid", hide_input_in_errors=True)

    provider_preset_id: str = Field(alias="providerPresetId", min_length=1, max_length=64)
    credential: str = Field(min_length=1, max_length=16_384, repr=False)
    enabled: bool = True
    is_default: bool | None = Field(default=True, alias="isDefault")


class ConnectionUpdateInput(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    enabled: bool | None = None
    is_default: bool | None = Field(default=None, alias="isDefault")


class ConnectionCredentialInput(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    credential: str = Field(min_length=1, max_length=16_384, repr=False)


class ModelConnectionResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True, frozen=True)

    connection_id: str = Field(alias="connectionId")
    provider_preset_id: str = Field(alias="providerPresetId")
    display_name: str = Field(alias="displayName")
    enabled: bool
    is_default: bool = Field(alias="isDefault")
    credential_present: bool = Field(alias="credentialPresent")
    connection_status: str = Field(alias="connectionStatus")
    text_capability_status: str = Field(alias="textCapabilityStatus")
    capabilities: list[CapabilitySnapshot]
    catalog_version: str | None = Field(default=None, alias="catalogVersion")
    actual_model: str | None = Field(default=None, alias="actualModel")
    legacy: bool = False


def credential_target(profile_id: str) -> str:
    if len(profile_id) != 32 or any(character not in "0123456789abcdef" for character in profile_id):
        raise ModelSettingsError("MODEL_PROFILE_INVALID")
    return f"mediacrawler-desktop:model:{profile_id}"


class ModelSettingsService:
    """Non-secret SQLite profiles plus one product-owned credential-store boundary."""

    _MODEL_ERROR_CODES = frozenset({
        "MODEL_INVALID_CONFIG", "MODEL_REQUEST_INVALID", "MODEL_TIMEOUT",
        "MODEL_NETWORK_ERROR", "MODEL_RESPONSE_INVALID", "MODEL_AUTH_FAILED",
        "MODEL_RATE_LIMITED", "MODEL_SERVICE_ERROR", "MODEL_REQUEST_REJECTED",
        "MODEL_CAPABILITY_UNSUPPORTED", "MODEL_CAPABILITY_NOT_VERIFIED",
        "MODEL_FINISH_UNKNOWN", "MODEL_OUTPUT_REFUSED", "MODEL_OUTPUT_CANCELLED",
        "MODEL_OUTPUT_TRUNCATED", "MODEL_MEDIA_INVALID", "MODEL_MEDIA_COUNT_EXCEEDED",
        "MODEL_MEDIA_TOO_LARGE", "MODEL_MEDIA_TOTAL_TOO_LARGE", "MODEL_RESPONSE_TOO_LARGE",
        "MODEL_STREAM_TOO_LARGE", "MODEL_STREAM_EVENT_TOO_LARGE",
        "MODEL_STRUCTURED_PAYLOAD_TOO_LARGE", "MODEL_STRUCTURED_OUTPUT_INVALID",
        "MODEL_TOOL_ARGUMENT_TOO_LARGE",
    })

    def __init__(
        self,
        database: Path,
        credential_store: CredentialStore,
        settings_service: Any | None = None,
        model_adapter_factory: Callable[[ModelConfig], Any] = ModelAdapter,
    ) -> None:
        self.database = Path(database).resolve()
        self.credential_store = credential_store
        self.settings_service = settings_service
        self.model_adapter_factory = model_adapter_factory
        self.catalog = ProviderCatalog()
        self.router = ModelRouter(self.catalog)
        self._lock = threading.Lock()
        self._pending_default_profiles: set[str] = set()
        self._capability_snapshots: dict[str, dict[ModelCapability, CapabilitySnapshot]] = {}

    def list_provider_presets(self) -> list[ProviderPresetResponse]:
        return [ProviderPresetResponse.from_preset(preset) for preset in self.catalog.list_presets()]

    def list_connections(self) -> list[ModelConnectionResponse]:
        return [self._connection_response(profile) for profile in self._profiles()]

    def get_connection_response(self, profile_id: str) -> ModelConnectionResponse:
        return self._connection_response(self.get_profile(profile_id))

    def create_connection(self, value: ConnectionCreateInput) -> ModelConnectionResponse:
        if value.is_default and not value.enabled:
            raise ModelSettingsError("MODEL_PROFILE_INVALID")
        try:
            preset = self.catalog.get(value.provider_preset_id)
        except KeyError:
            raise ModelSettingsError("MODEL_PROFILE_INVALID") from None
        candidate = next(
            (candidate for candidate in preset.candidate_models if "TEXT_RESEARCH" in candidate.roles),
            preset.candidate_models[0],
        )
        previous_default = self.default_profile_id()
        created = self.create_profile(ModelProfileInput(
            name=preset.display_name,
            provider=preset.provider,
            model=candidate.model,
            baseUrl=self.catalog.endpoint_for(preset, candidate.model),
            timeoutSeconds=float(preset.safe_defaults["timeoutSeconds"]),
            enabled=value.enabled,
            isDefault=False,
        ))
        try:
            self.set_credential(created.id, value.credential)
            if value.is_default:
                self._set_default_profile_id(created.id)
            return self.get_connection_response(created.id)
        except Exception as exc:
            compensation_failed = self._compensate_connection_creation(
                created.id, previous_default, bool(value.is_default)
            )
            if compensation_failed:
                raise ModelSettingsError("MODEL_PROFILE_SAVE_FAILED") from exc
            raise

    def _compensate_connection_creation(
        self, profile_id: str, previous_default: str | None, promoted: bool
    ) -> bool:
        failed = False
        if promoted:
            try:
                self._set_default_profile_id(previous_default)
            except Exception:
                failed = True
        try:
            self.delete_profile(profile_id)
        except Exception:
            failed = True
            try:
                with self._lock, self._connect() as connection:
                    connection.execute(
                        "UPDATE model_profiles SET enabled=0, updated_at=? WHERE id=?",
                        (datetime.now(timezone.utc).isoformat(), profile_id),
                    )
            except sqlite3.Error:
                pass
        if promoted:
            try:
                self._set_default_profile_id(previous_default)
            except Exception:
                failed = True
        return failed

    def update_connection(self, profile_id: str, value: ConnectionUpdateInput) -> ModelConnectionResponse:
        current = self.get_profile(profile_id)
        current_default = self.default_profile_id()
        desired_default = current_default
        enabled = current.enabled if value.enabled is None else value.enabled
        if value.is_default is True:
            if not enabled:
                raise ModelSettingsError("MODEL_PROFILE_INVALID")
            desired_default = profile_id
        elif current_default == profile_id and (value.is_default is False or not enabled):
            desired_default = None
        profile = current
        if current.enabled != enabled:
            profile = ModelProfile(
                id=current.id,
                name=current.name,
                provider=current.provider,
                model=current.model,
                base_url=current.base_url,
                timeout_seconds=current.timeout_seconds,
                enabled=enabled,
                credential_ref=current.credential_ref,
                created_at=current.created_at,
                updated_at=datetime.now(timezone.utc),
            )
        if desired_default != current_default and desired_default == profile_id:
            self._assert_default_candidate(profile)
        was_pending_default = profile_id in self._pending_default_profiles
        try:
            if profile is not current:
                self._save_profile(profile)
            if desired_default != current_default:
                self._set_default_profile_id(desired_default)
        except Exception as exc:
            compensation_failed = False
            if profile is not current:
                try:
                    self._save_profile(current)
                except ModelSettingsError:
                    compensation_failed = True
            try:
                if desired_default != current_default:
                    self._set_default_profile_id(current_default)
            except ModelSettingsError:
                compensation_failed = True
            if was_pending_default:
                self._pending_default_profiles.add(profile_id)
            else:
                self._pending_default_profiles.discard(profile_id)
            if compensation_failed:
                raise ModelSettingsError("MODEL_PROFILE_SAVE_FAILED") from exc
            raise
        if value.is_default is False or not enabled:
            self._pending_default_profiles.discard(profile_id)
        if profile is not current:
            self._invalidate_capabilities(profile_id)
        return self._connection_response(profile)

    def _connect(self):
        connection = sqlite3.connect(self.database, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def _save_profile(self, profile: ModelProfile) -> None:
        try:
            with self._lock, self._connect() as connection:
                cursor = connection.execute(
                    """UPDATE model_profiles SET name=?, provider=?, model=?, base_url=?,
                    timeout_seconds=?, enabled=?, credential_ref=?, updated_at=? WHERE id=?""",
                    (
                        profile.name, profile.provider.value, profile.model, profile.base_url,
                        profile.timeout_seconds, int(profile.enabled), profile.credential_ref,
                        profile.updated_at.isoformat(), profile.id,
                    ),
                )
                if cursor.rowcount != 1:
                    raise ModelSettingsError("MODEL_PROFILE_NOT_FOUND")
        except ModelSettingsError:
            raise
        except sqlite3.Error as exc:
            raise ModelSettingsError("MODEL_PROFILE_SAVE_FAILED") from exc

    def list_profiles(self) -> list[ModelProfileResponse]:
        default_profile_id = self.default_profile_id()
        return [self._response(profile, default_profile_id) for profile in self._profiles()]

    def _profiles(self) -> list[ModelProfile]:
        try:
            with self._connect() as connection:
                rows = connection.execute(
                    "SELECT * FROM model_profiles ORDER BY created_at, id"
                ).fetchall()
        except sqlite3.Error as exc:
            raise ModelSettingsError("MODEL_PROFILE_READ_FAILED") from exc
        return [self._profile(row) for row in rows]

    def get_profile(self, profile_id: str) -> ModelProfile:
        try:
            with self._connect() as connection:
                row = connection.execute(
                    "SELECT * FROM model_profiles WHERE id=?", (profile_id,)
                ).fetchone()
        except sqlite3.Error as exc:
            raise ModelSettingsError("MODEL_PROFILE_READ_FAILED") from exc
        if row is None:
            raise ModelSettingsError("MODEL_PROFILE_NOT_FOUND")
        return self._profile(row)

    def get_profile_response(self, profile_id: str) -> ModelProfileResponse:
        return self._response(self.get_profile(profile_id), self.default_profile_id())

    def create_profile(self, value: ModelProfileInput) -> ModelProfileResponse:
        if value.is_default and not value.enabled:
            raise ModelSettingsError("MODEL_PROFILE_INVALID")
        profile = self._new_profile(value)
        try:
            with self._lock, self._connect() as connection:
                connection.execute(
                    """INSERT INTO model_profiles (
                    id, name, provider, model, base_url, timeout_seconds, enabled,
                    credential_ref, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    self._values(profile),
                )
        except sqlite3.Error as exc:
            raise ModelSettingsError("MODEL_PROFILE_SAVE_FAILED") from exc
        if value.is_default and profile.provider is ModelProvider.CUSTOM:
            self._set_default_profile_id(profile.id)
        elif value.is_default:
            # Legacy profile creation stores the credential in a second request. Keep the
            # working default until that credential write has actually succeeded.
            self._pending_default_profiles.add(profile.id)
        return self._response(profile, self.default_profile_id())

    def update_profile(self, profile_id: str, value: ModelProfileInput) -> ModelProfileResponse:
        current = self.get_profile(profile_id)
        profile = self._new_profile(value, profile_id, current.credential_ref, current.created_at)
        if profile.provider is not current.provider or profile.base_url != current.base_url:
            try:
                has_credential = self.credential_store.has_secret(current.credential_ref)
            except CredentialStoreError as exc:
                raise self._credential_error(exc) from None
            if has_credential:
                raise ModelSettingsError("MODEL_PROFILE_CREDENTIAL_REQUIRES_RESET")
        old_default = self.default_profile_id()
        desired_default = old_default
        if value.is_default is True:
            if not value.enabled:
                raise ModelSettingsError("MODEL_PROFILE_INVALID")
            desired_default = profile_id
        elif old_default == profile_id and (value.is_default is False or not value.enabled):
            desired_default = None
        if desired_default != old_default and desired_default == profile_id:
            self._assert_default_candidate(profile)
        was_pending_default = profile_id in self._pending_default_profiles
        try:
            self._save_profile(profile)
            if desired_default != old_default:
                self._set_default_profile_id(desired_default)
        except Exception as exc:
            compensation_failed = False
            try:
                self._save_profile(current)
            except ModelSettingsError:
                compensation_failed = True
            try:
                if desired_default != old_default:
                    self._set_default_profile_id(old_default)
            except ModelSettingsError:
                compensation_failed = True
            if was_pending_default:
                self._pending_default_profiles.add(profile_id)
            else:
                self._pending_default_profiles.discard(profile_id)
            if compensation_failed:
                raise ModelSettingsError("MODEL_PROFILE_SAVE_FAILED") from exc
            raise
        if value.is_default is not None or not value.enabled:
            self._pending_default_profiles.discard(profile_id)
        self._invalidate_capabilities(profile_id)
        return self._response(profile, self.default_profile_id())

    def delete_profile(self, profile_id: str) -> None:
        profile = self.get_profile(profile_id)
        try:
            self.credential_store.delete_secret(profile.credential_ref)
        except CredentialStoreError as exc:
            if exc.code != "CREDENTIAL_NOT_FOUND":
                raise self._credential_error(exc) from None
        if self.default_profile_id() == profile_id:
            self._set_default_profile_id(None)
        try:
            with self._lock, self._connect() as connection:
                cursor = connection.execute("DELETE FROM model_profiles WHERE id=?", (profile_id,))
                if cursor.rowcount != 1:
                    raise ModelSettingsError("MODEL_PROFILE_NOT_FOUND")
        except ModelSettingsError:
            raise
        except sqlite3.Error as exc:
            # The profile remains traceable (without a credential) and deletion can be retried.
            raise ModelSettingsError("MODEL_PROFILE_DELETE_FAILED") from exc
        self._pending_default_profiles.discard(profile_id)
        self._invalidate_capabilities(profile_id)

    def set_credential(self, profile_id: str, value: str) -> bool:
        profile = self.get_profile(profile_id)
        self._assert_credential_target_is_safe(profile)
        try:
            secret = normalize_model_api_key(value)
        except (AttributeError, ValueError):
            raise ModelSettingsError("MODEL_CREDENTIAL_INVALID") from None
        if not secret:
            raise ModelSettingsError("MODEL_CREDENTIAL_INVALID")
        if len(secret.encode("utf-8")) > MAX_CREDENTIAL_BLOB_BYTES:
            raise ModelSettingsError("MODEL_CREDENTIAL_INVALID")
        try:
            ModelConfig(
                provider=profile.provider,
                model=profile.model,
                endpoint=profile.base_url,
                api_key=secret,
                timeout_seconds=profile.timeout_seconds,
            )
            self.credential_store.set_secret(profile.credential_ref, secret)
        except ModelAdapterError:
            raise ModelSettingsError("MODEL_CREDENTIAL_INVALID") from None
        except CredentialStoreError as exc:
            raise self._credential_error(exc) from None
        finally:
            del secret
        self._invalidate_capabilities(profile_id)
        if profile_id in self._pending_default_profiles:
            self._set_default_profile_id(profile_id)
            self._pending_default_profiles.discard(profile_id)
        return True

    def delete_credential(self, profile_id: str) -> bool:
        profile = self.get_profile(profile_id)
        try:
            deleted = self.credential_store.delete_secret(profile.credential_ref)
        except CredentialStoreError as exc:
            if exc.code == "CREDENTIAL_NOT_FOUND":
                deleted = False
            else:
                raise self._credential_error(exc) from None
        self._invalidate_capabilities(profile_id)
        return deleted

    def resolve_model_config(self, profile_id: str, role: ModelRole = "TOOL_AGENT") -> ModelConfig:
        profile = self.get_profile(profile_id)
        if not profile.enabled:
            raise ModelSettingsError("MODEL_PROFILE_DISABLED")
        resolved = self.resolve_model(profile_id, role)
        secret = self._secret_for(profile)
        try:
            return ModelConfig(
                provider=resolved.provider,
                model=resolved.model,
                endpoint=resolved.endpoint,
                api_key=secret,
                timeout_seconds=profile.timeout_seconds,
            )
        except ModelAdapterError:
            raise ModelSettingsError("MODEL_PROFILE_INVALID") from None
        finally:
            del secret

    def resolve_default_model_config(self) -> ModelConfig:
        profile_id = self.default_profile_id()
        if not profile_id:
            raise ModelSettingsError("AI_CONNECTION_REQUIRED")
        return self.resolve_model_config(profile_id)

    def resolve_model(self, profile_id: str, role: ModelRole = "TEXT_RESEARCH") -> ResolvedModel:
        profile = self.get_profile(profile_id)
        if not profile.enabled:
            raise ModelSettingsError("MODEL_PROFILE_DISABLED")
        try:
            return self.router.resolve(profile, role)
        except ModelRouterError as exc:
            raise ModelSettingsError(exc.code) from None

    def _secret_for(self, profile: ModelProfile) -> str | None:
        secret: str | None = None
        try:
            secret = self.credential_store.get_secret(profile.credential_ref)
        except CredentialStoreError as exc:
            if exc.code != "CREDENTIAL_NOT_FOUND" or profile.provider is not ModelProvider.CUSTOM:
                raise self._credential_error(exc) from None
        return secret

    def _assert_credential_target_is_safe(self, profile: ModelProfile) -> None:
        if profile.provider is ModelProvider.CUSTOM:
            return
        try:
            self.router.resolve(profile, "TEXT_RESEARCH")
        except ModelRouterError as exc:
            raise ModelSettingsError(exc.code) from None

    def make_model_adapter(self, config: ModelConfig) -> Any:
        return self.model_adapter_factory(config)

    async def test_connection(self, profile_id: str) -> ModelConnectionResult:
        profile = self.get_profile(profile_id)
        if not profile.enabled:
            raise ModelSettingsError("MODEL_PROFILE_DISABLED")
        secret = self._secret_for(profile)
        started = perf_counter()
        last_error_code = "MODEL_SERVICE_ERROR"
        try:
            resolved_candidates = self.router.resolve_candidates(profile, "TOOL_AGENT")
        except ModelRouterError as exc:
            raise ModelSettingsError(exc.code) from None
        self._invalidate_capabilities(profile.id)
        try:
            for resolved in resolved_candidates:
                config = ModelConfig(
                    provider=resolved.provider,
                    model=resolved.model,
                    endpoint=resolved.endpoint,
                    api_key=secret,
                    timeout_seconds=profile.timeout_seconds,
                )
                try:
                    model = self.make_model_adapter(config)
                    probe = CapabilityProbe(model)
                    text_result = await probe.verify(ModelCapability.TEXT)
                    if not text_result.available:
                        last_error_code = self._safe_model_error(text_result.error_code)
                        if last_error_code not in {
                            "MODEL_REQUEST_REJECTED", "MODEL_RESPONSE_INVALID",
                            "MODEL_CAPABILITY_NOT_VERIFIED",
                        }:
                            break
                        continue
                    self._remember_route(profile, resolved)
                    results = {ModelCapability.TEXT: text_result}
                    preset = self.catalog.match_profile(profile.provider, resolved.endpoint)
                    for capability in self._declared_capabilities(preset):
                        if capability is not ModelCapability.TEXT:
                            results[capability] = await probe.verify(capability)
                    self._record_capability_results(profile, resolved, preset, results)
                    return ModelConnectionResult(
                        provider=config.provider,
                        model=config.model,
                        success=True,
                        latencyMs=int((perf_counter() - started) * 1000),
                    )
                except ModelAdapterError as exc:
                    last_error_code = self._safe_model_error(exc.code)
                    if last_error_code not in {"MODEL_REQUEST_REJECTED", "MODEL_RESPONSE_INVALID"}:
                        break
        except asyncio.CancelledError:
            raise
        except Exception:
            last_error_code = "MODEL_SERVICE_ERROR"
        finally:
            del secret
        self._invalidate_capabilities(profile.id)
        first = resolved_candidates[0]
        return ModelConnectionResult(
            provider=first.provider,
            model=first.model,
            success=False,
            latencyMs=int((perf_counter() - started) * 1000),
            errorCode=last_error_code,
        )

    def _declared_capabilities(self, preset: ProviderPreset | None) -> tuple[ModelCapability, ...]:
        return preset.capabilities if preset is not None else ()

    def _record_capability_results(
        self,
        profile: ModelProfile,
        resolved: ResolvedModel,
        preset: ProviderPreset | None,
        results: dict[ModelCapability, CapabilityProbeResult],
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        declared = frozenset(self._declared_capabilities(preset))
        snapshots: dict[ModelCapability, CapabilitySnapshot] = {}
        for capability in ModelCapability:
            result = results.get(capability)
            if result is not None:
                status = CapabilityStatus.AVAILABLE if result.available else CapabilityStatus.UNKNOWN
                verified_at = now if result.available else None
                error_code = None if result.available else self._safe_model_error(result.error_code)
            elif capability in declared:
                status = CapabilityStatus.UNKNOWN
                verified_at = None
                error_code = None
            else:
                status = CapabilityStatus.UNKNOWN if preset is None else CapabilityStatus.UNAVAILABLE
                verified_at = None
                error_code = None
            snapshots[capability] = CapabilitySnapshot(
                connectionId=profile.id,
                provider=resolved.provider.value,
                actualModel=resolved.model,
                catalogVersion=resolved.catalog_version,
                capability=capability,
                status=status,
                catalogDeclared=capability in declared,
                verifiedAt=verified_at,
                errorCode=error_code,
            )
        self._capability_snapshots[profile.id] = snapshots

    @classmethod
    def _safe_model_error(cls, code: str | None) -> str:
        return code if code in cls._MODEL_ERROR_CODES else "MODEL_SERVICE_ERROR"

    def _invalidate_capabilities(self, profile_id: str) -> None:
        self._capability_snapshots.pop(profile_id, None)

    def _remember_route(self, profile: ModelProfile, resolved: ResolvedModel) -> None:
        if profile.model == resolved.model and profile.base_url == resolved.endpoint:
            return
        try:
            with self._lock, self._connect() as connection:
                cursor = connection.execute(
                    "UPDATE model_profiles SET model=?, base_url=?, updated_at=? WHERE id=?",
                    (
                        resolved.model,
                        resolved.endpoint,
                        datetime.now(timezone.utc).isoformat(),
                        profile.id,
                    ),
                )
                if cursor.rowcount != 1:
                    raise ModelSettingsError("MODEL_PROFILE_NOT_FOUND")
        except ModelSettingsError:
            raise
        except sqlite3.Error as exc:
            raise ModelSettingsError("MODEL_PROFILE_SAVE_FAILED") from exc
        self._invalidate_capabilities(profile.id)

    def default_profile_id(self) -> str | None:
        if self.settings_service is not None:
            try:
                return self.settings_service.get_default_model_profile_id()
            except Exception:
                raise ModelSettingsError("MODEL_PROFILE_READ_FAILED") from None
        try:
            with self._connect() as connection:
                row = connection.execute(
                    "SELECT default_model_profile_id FROM application_settings WHERE id=1"
                ).fetchone()
        except sqlite3.Error as exc:
            raise ModelSettingsError("MODEL_PROFILE_READ_FAILED") from exc
        return str(row["default_model_profile_id"]) if row and row["default_model_profile_id"] else None

    def _set_default_profile_id(self, profile_id: str | None) -> None:
        if profile_id is not None:
            self._assert_default_candidate(self.get_profile(profile_id))
        if self.settings_service is not None:
            try:
                self.settings_service.set_default_model_profile_id(profile_id)
                self._pending_default_profiles.clear()
                return
            except Exception:
                raise ModelSettingsError("MODEL_PROFILE_SAVE_FAILED") from None
        try:
            with self._lock, self._connect() as connection:
                connection.execute(
                    """INSERT INTO application_settings (
                    id, language, theme, start_behavior, browser_mode, data_directory,
                    results_directory, proxy_mode, proxy_url, default_max_items,
                    comments_default, debug_log_level, default_model_profile_id, updated_at
                    ) VALUES (1, 'zh-CN', 'light', 'dashboard', 'managed', ?, ?,
                    'none', '', 3, 0, 'info', ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                    default_model_profile_id=excluded.default_model_profile_id,
                    updated_at=excluded.updated_at""",
                    (
                        str(self.database.parent), str(self.database.parent), profile_id,
                        datetime.now(timezone.utc).isoformat(),
                    ),
                )
            self._pending_default_profiles.clear()
        except sqlite3.Error as exc:
            raise ModelSettingsError("MODEL_PROFILE_SAVE_FAILED") from exc

    def _assert_default_candidate(self, profile: ModelProfile) -> None:
        if not profile.enabled:
            raise ModelSettingsError("MODEL_PROFILE_INVALID")
        if profile.provider is ModelProvider.CUSTOM:
            return
        try:
            credential_present = self.credential_store.has_secret(profile.credential_ref)
        except CredentialStoreError as exc:
            raise self._credential_error(exc) from None
        if not credential_present:
            raise ModelSettingsError("CREDENTIAL_NOT_FOUND")

    def _new_profile(
        self,
        value: ModelProfileInput,
        profile_id: str | None = None,
        credential_ref: str | None = None,
        created_at: datetime | None = None,
    ) -> ModelProfile:
        try:
            # A synthetic printable key only validates non-secret profile fields with ModelConfig.
            # CUSTOM may run without a credential, so it is checked without one here.
            validation = ModelConfig(
                provider=value.provider,
                model=value.model,
                endpoint=value.base_url,
                api_key="profile-validation" if value.provider is not ModelProvider.CUSTOM else None,
                timeout_seconds=value.timeout_seconds,
            )
        except ModelAdapterError:
            raise ModelSettingsError("MODEL_PROFILE_INVALID") from None
        identifier = profile_id or uuid4().hex
        reference = credential_ref or credential_target(identifier)
        if reference != credential_target(identifier):
            raise ModelSettingsError("MODEL_PROFILE_INVALID")
        now = datetime.now(timezone.utc)
        return ModelProfile(
            id=identifier,
            name=value.name,
            provider=validation.provider,
            model=validation.model,
            base_url=validation.endpoint,
            timeout_seconds=validation.timeout_seconds,
            enabled=value.enabled,
            credential_ref=reference,
            created_at=created_at or now,
            updated_at=now,
        )

    @staticmethod
    def _values(profile: ModelProfile) -> tuple:
        return (
            profile.id, profile.name, profile.provider.value, profile.model, profile.base_url,
            profile.timeout_seconds, int(profile.enabled), profile.credential_ref,
            profile.created_at.isoformat(), profile.updated_at.isoformat(),
        )

    @staticmethod
    def _credential_error(exc: CredentialStoreError) -> ModelSettingsError:
        return ModelSettingsError(exc.code if exc.code in ModelSettingsError._MESSAGES else "CREDENTIAL_UNAVAILABLE")

    def _profile(self, row: sqlite3.Row) -> ModelProfile:
        try:
            profile = ModelProfile(
                id=row["id"],
                name=row["name"],
                provider=row["provider"],
                model=row["model"],
                base_url=row["base_url"],
                timeout_seconds=row["timeout_seconds"],
                enabled=bool(row["enabled"]),
                credential_ref=row["credential_ref"],
                created_at=datetime.fromisoformat(row["created_at"]),
                updated_at=datetime.fromisoformat(row["updated_at"]),
            )
        except (KeyError, TypeError, ValueError, ValidationError):
            raise ModelSettingsError("MODEL_PROFILE_READ_FAILED") from None
        if profile.credential_ref != credential_target(profile.id):
            raise ModelSettingsError("MODEL_PROFILE_READ_FAILED")
        return profile

    def _response(self, profile: ModelProfile, default_profile_id: str | None) -> ModelProfileResponse:
        try:
            present = self.credential_store.has_secret(profile.credential_ref)
        except CredentialStoreError as exc:
            raise self._credential_error(exc) from None
        return ModelProfileResponse.from_profile(profile, present, default_profile_id)

    def _connection_response(self, profile: ModelProfile) -> ModelConnectionResponse:
        default_profile_id = self.default_profile_id()
        try:
            present = self.credential_store.has_secret(profile.credential_ref)
        except CredentialStoreError as exc:
            raise self._credential_error(exc) from None
        preset = self.catalog.match_profile(profile.provider, profile.base_url)
        try:
            resolved = self.router.resolve(profile, "TOOL_AGENT")
        except ModelRouterError:
            resolved = None
        capabilities = self._connection_capabilities(profile, preset, resolved)
        text_capability_status = next(
            snapshot.status.value
            for snapshot in capabilities
            if snapshot.capability is ModelCapability.TEXT
        )
        if preset is None:
            return ModelConnectionResponse(
                connectionId=profile.id,
                providerPresetId="legacy-custom" if profile.provider is ModelProvider.CUSTOM else "legacy-unsupported",
                displayName=f"Legacy / Compatibility Connection: {profile.name}",
                enabled=profile.enabled,
                isDefault=profile.id == default_profile_id,
                credentialPresent=present,
                connectionStatus="legacy",
                textCapabilityStatus=text_capability_status,
                capabilities=capabilities,
                catalogVersion=resolved.catalog_version if resolved else None,
                actualModel=resolved.model if resolved else profile.model,
                legacy=True,
            )
        return ModelConnectionResponse(
            connectionId=profile.id,
            providerPresetId=preset.provider_preset_id,
            displayName=preset.display_name,
            enabled=profile.enabled,
            isDefault=profile.id == default_profile_id,
            credentialPresent=present,
            connectionStatus=("disabled" if not profile.enabled else "configured" if present else "missing_credential"),
            textCapabilityStatus=text_capability_status,
            capabilities=capabilities,
            catalogVersion=resolved.catalog_version if resolved else preset.catalog_version,
            actualModel=resolved.model if resolved else None,
            legacy=False,
        )

    def _connection_capabilities(
        self,
        profile: ModelProfile,
        preset: ProviderPreset | None,
        resolved: ResolvedModel | None,
    ) -> list[CapabilitySnapshot]:
        declared = frozenset(self._declared_capabilities(preset))
        actual_model = resolved.model if resolved else profile.model
        catalog_version = (
            resolved.catalog_version if resolved else preset.catalog_version if preset is not None else "legacy"
        )
        provider = (resolved.provider if resolved else profile.provider).value
        cached = self._capability_snapshots.get(profile.id, {})
        snapshots: list[CapabilitySnapshot] = []
        for capability in ModelCapability:
            snapshot = cached.get(capability)
            if not profile.enabled:
                status = CapabilityStatus.UNAVAILABLE
                snapshot = None
            if snapshot and (
                snapshot.provider == provider
                and snapshot.actual_model == actual_model
                and snapshot.catalog_version == catalog_version
            ):
                snapshots.append(snapshot)
                continue
            if profile.enabled and preset is None:
                status = (
                    CapabilityStatus.UNKNOWN
                    if profile.provider is ModelProvider.CUSTOM
                    else CapabilityStatus.UNAVAILABLE
                )
            elif profile.enabled:
                status = CapabilityStatus.UNKNOWN if capability in declared else CapabilityStatus.UNAVAILABLE
            snapshots.append(CapabilitySnapshot(
                connectionId=profile.id,
                provider=provider,
                actualModel=actual_model,
                catalogVersion=catalog_version,
                capability=capability,
                status=status,
                catalogDeclared=capability in declared,
            ))
        return snapshots
