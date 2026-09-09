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
from .model_adapter import (
    ModelAdapter,
    ModelAdapterError,
    ModelConfig,
    ModelMessage,
    ModelProvider,
    ModelRequest,
    normalize_model_api_key,
)


class ModelSettingsError(RuntimeError):
    _MESSAGES = {
        "MODEL_PROFILE_NOT_FOUND": "Model profile was not found.",
        "MODEL_PROFILE_DISABLED": "Model profile is disabled.",
        "MODEL_PROFILE_INVALID": "Model profile is invalid.",
        "MODEL_PROFILE_CREDENTIAL_REQUIRES_RESET": "Delete and set a new credential after changing provider or endpoint.",
        "MODEL_PROFILE_READ_FAILED": "Model profiles could not be read.",
        "MODEL_PROFILE_SAVE_FAILED": "Model profile could not be saved.",
        "MODEL_PROFILE_DELETE_FAILED": "Model profile could not be deleted.",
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
        self._lock = threading.Lock()

    def _connect(self):
        connection = sqlite3.connect(self.database, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def list_profiles(self) -> list[ModelProfileResponse]:
        default_profile_id = self.default_profile_id()
        try:
            with self._connect() as connection:
                rows = connection.execute(
                    "SELECT * FROM model_profiles ORDER BY created_at, id"
                ).fetchall()
        except sqlite3.Error as exc:
            raise ModelSettingsError("MODEL_PROFILE_READ_FAILED") from exc
        return [self._response(self._profile(row), default_profile_id) for row in rows]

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
        if value.is_default:
            self._set_default_profile_id(profile.id)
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
        if old_default == profile_id and desired_default is None:
            self._set_default_profile_id(None)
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
        if desired_default != old_default and desired_default is not None:
            self._set_default_profile_id(desired_default)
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

    def set_credential(self, profile_id: str, value: str) -> bool:
        profile = self.get_profile(profile_id)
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
        return True

    def delete_credential(self, profile_id: str) -> bool:
        profile = self.get_profile(profile_id)
        try:
            return self.credential_store.delete_secret(profile.credential_ref)
        except CredentialStoreError as exc:
            if exc.code == "CREDENTIAL_NOT_FOUND":
                return False
            raise self._credential_error(exc) from None

    def resolve_model_config(self, profile_id: str) -> ModelConfig:
        profile = self.get_profile(profile_id)
        if not profile.enabled:
            raise ModelSettingsError("MODEL_PROFILE_DISABLED")
        secret: str | None = None
        try:
            secret = self.credential_store.get_secret(profile.credential_ref)
        except CredentialStoreError as exc:
            if exc.code != "CREDENTIAL_NOT_FOUND" or profile.provider is not ModelProvider.CUSTOM:
                raise self._credential_error(exc) from None
        try:
            return ModelConfig(
                provider=profile.provider,
                model=profile.model,
                endpoint=profile.base_url,
                api_key=secret,
                timeout_seconds=profile.timeout_seconds,
            )
        except ModelAdapterError:
            raise ModelSettingsError("MODEL_PROFILE_INVALID") from None
        finally:
            del secret

    def make_model_adapter(self, config: ModelConfig) -> Any:
        return self.model_adapter_factory(config)

    async def test_connection(self, profile_id: str) -> ModelConnectionResult:
        config = self.resolve_model_config(profile_id)
        started = perf_counter()
        try:
            model = self.make_model_adapter(config)
            await model.complete(ModelRequest(messages=[ModelMessage(role="user", content="Reply with OK.")]))
        except asyncio.CancelledError:
            raise
        except ModelAdapterError as exc:
            return ModelConnectionResult(
                provider=config.provider,
                model=config.model,
                success=False,
                latencyMs=int((perf_counter() - started) * 1000),
                errorCode=exc.code if exc.code in self._MODEL_ERROR_CODES else "MODEL_SERVICE_ERROR",
            )
        except Exception:
            return ModelConnectionResult(
                provider=config.provider,
                model=config.model,
                success=False,
                latencyMs=int((perf_counter() - started) * 1000),
                errorCode="MODEL_SERVICE_ERROR",
            )
        return ModelConnectionResult(
            provider=config.provider,
            model=config.model,
            success=True,
            latencyMs=int((perf_counter() - started) * 1000),
        )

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
        if self.settings_service is not None:
            try:
                self.settings_service.set_default_model_profile_id(profile_id)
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
        except sqlite3.Error as exc:
            raise ModelSettingsError("MODEL_PROFILE_SAVE_FAILED") from exc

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
