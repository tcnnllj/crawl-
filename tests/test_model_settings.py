import sqlite3

import pytest

from backend.credential_store import CredentialStoreError, FakeCredentialStore
from backend.model_adapter import ModelProvider
from backend.model_settings import (
    ModelProfileInput,
    ModelSettingsError,
    ModelSettingsService,
    credential_target,
)
from backend.task_repository import SQLiteTaskRepository


SECRET = "ai5-secret-test-value"


def profile(**overrides):
    value = {
        "name": "Primary model",
        "provider": "openai",
        "model": "gpt-test",
        "timeoutSeconds": 45,
        "enabled": True,
    }
    value.update(overrides)
    return ModelProfileInput(**value)


def setup_service(tmp_path):
    repository = SQLiteTaskRepository(tmp_path / "app.db")
    store = FakeCredentialStore()
    return ModelSettingsService(repository.path, store), repository, store


def test_model_profiles_persist_only_non_secret_fields_and_default(tmp_path):
    service, repository, store = setup_service(tmp_path)
    created = service.create_profile(profile(isDefault=True))

    assert created.is_default and not created.credential_present
    assert set(created.model_dump(by_alias=True)) == {
        "id", "name", "provider", "model", "baseUrl", "timeoutSeconds", "enabled",
        "credentialPresent", "isDefault", "createdAt", "updatedAt",
    }
    assert service.default_profile_id() == created.id
    assert store.has_secret(credential_target(created.id)) is False

    service.set_credential(created.id, SECRET)
    listed = service.list_profiles()
    assert listed[0].credential_present and listed[0].is_default
    config = service.resolve_model_config(created.id)
    assert config.provider is ModelProvider.OPENAI
    assert config.api_key.get_secret_value() == SECRET

    raw = repository.path.read_bytes()
    assert SECRET.encode() not in raw
    with sqlite3.connect(repository.path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 8
        row = connection.execute("SELECT credential_ref FROM model_profiles").fetchone()
        assert row[0] == credential_target(created.id)


def test_profile_default_never_references_disabled_or_deleted_profile(tmp_path):
    service, _, store = setup_service(tmp_path)
    with pytest.raises(ModelSettingsError) as invalid_default:
        service.create_profile(profile(name="Invalid", enabled=False, isDefault=True))
    assert invalid_default.value.code == "MODEL_PROFILE_INVALID"
    first = service.create_profile(profile(name="First", isDefault=True))
    second = service.create_profile(profile(name="Second"))
    store.set_secret(credential_target(first.id), "first-secret")
    store.set_secret(credential_target(second.id), "second-secret")

    disabled = service.update_profile(first.id, profile(name="First", enabled=False))
    assert not disabled.enabled and not disabled.is_default
    assert service.default_profile_id() is None

    promoted = service.update_profile(second.id, profile(name="Second", isDefault=True))
    assert promoted.is_default
    service.delete_profile(second.id)
    assert service.default_profile_id() is None
    assert not store.has_secret(credential_target(second.id))
    assert store.has_secret(credential_target(first.id))


def test_custom_profile_can_be_resolved_without_a_credential(tmp_path):
    service, _, _ = setup_service(tmp_path)
    created = service.create_profile(profile(
        provider="custom", model="local-model", baseUrl="http://127.0.0.1:8080/v1/chat/completions"
    ))

    config = service.resolve_model_config(created.id)
    assert config.provider is ModelProvider.CUSTOM and config.api_key is None


def test_profile_with_credential_cannot_be_retargeted(tmp_path):
    service, _, _ = setup_service(tmp_path)
    created = service.create_profile(profile(baseUrl="https://api.example.test/v1/chat/completions"))
    service.set_credential(created.id, SECRET)

    with pytest.raises(ModelSettingsError) as error:
        service.update_profile(created.id, profile(
            baseUrl="https://attacker.example.test/v1/chat/completions"
        ))
    assert error.value.code == "MODEL_PROFILE_CREDENTIAL_REQUIRES_RESET"
    assert service.resolve_model_config(created.id).api_key.get_secret_value() == SECRET


def test_invalid_credential_and_tampered_reference_are_safe(tmp_path):
    service, repository, store = setup_service(tmp_path)
    created = service.create_profile(profile())

    with pytest.raises(ModelSettingsError) as invalid:
        service.set_credential(created.id, "bad\r\nheader")
    assert invalid.value.code == "MODEL_CREDENTIAL_INVALID"
    assert SECRET not in str(invalid.value)
    with pytest.raises(ModelSettingsError) as oversized:
        service.set_credential(created.id, "x" * 2_561)
    assert oversized.value.code == "MODEL_CREDENTIAL_INVALID"

    with sqlite3.connect(repository.path) as connection:
        connection.execute(
            "UPDATE model_profiles SET credential_ref='mediacrawler-desktop:model:ffffffffffffffffffffffffffffffff' WHERE id=?",
            (created.id,),
        )
    with pytest.raises(ModelSettingsError) as tampered:
        service.get_profile(created.id)
    assert tampered.value.code == "MODEL_PROFILE_READ_FAILED"
    assert not store.has_secret(credential_target(created.id))


def test_delete_keeps_profile_traceable_when_credential_store_fails(tmp_path):
    class DeleteFails(FakeCredentialStore):
        def delete_secret(self, ref):
            raise CredentialStoreError("CREDENTIAL_DELETE_FAILED")

    repository = SQLiteTaskRepository(tmp_path / "app.db")
    service = ModelSettingsService(repository.path, DeleteFails())
    created = service.create_profile(profile())

    with pytest.raises(ModelSettingsError) as error:
        service.delete_profile(created.id)
    assert error.value.code == "CREDENTIAL_DELETE_FAILED"
    assert service.get_profile(created.id).id == created.id


def test_profile_response_does_not_misreport_credential_read_failure_as_absent(tmp_path):
    class ReadFails(FakeCredentialStore):
        def has_secret(self, ref):
            raise CredentialStoreError("CREDENTIAL_READ_FAILED")

    service, _, _ = setup_service(tmp_path)
    created = service.create_profile(profile())
    service.credential_store = ReadFails()

    with pytest.raises(ModelSettingsError) as error:
        service.get_profile_response(created.id)
    assert error.value.code == "CREDENTIAL_READ_FAILED"
