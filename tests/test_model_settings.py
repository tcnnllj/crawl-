import sqlite3

import pytest

from backend.credential_store import CredentialStoreError, FakeCredentialStore
from backend.model_adapter import ModelProvider
from backend.model_settings import (
    ConnectionCreateInput,
    ConnectionUpdateInput,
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

    assert not created.is_default and not created.credential_present
    assert set(created.model_dump(by_alias=True)) == {
        "id", "name", "provider", "model", "baseUrl", "timeoutSeconds", "enabled",
        "credentialPresent", "isDefault", "createdAt", "updatedAt",
    }
    assert service.default_profile_id() is None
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
        assert connection.execute("PRAGMA user_version").fetchone()[0] == SQLiteTaskRepository.SCHEMA_VERSION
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
        provider="custom", model="local-model", baseUrl="http://127.0.0.1:8080/v1/chat/completions",
        isDefault=True,
    ))

    assert created.is_default
    config = service.resolve_model_config(created.id)
    assert config.provider is ModelProvider.CUSTOM and config.api_key is None


def test_profile_with_credential_cannot_be_retargeted(tmp_path):
    service, _, _ = setup_service(tmp_path)
    created = service.create_profile(profile(baseUrl="https://api.openai.com/v1/chat/completions"))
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


def test_failed_new_default_connection_preserves_previous_default_and_credential(tmp_path):
    class SecondCredentialWriteFails(FakeCredentialStore):
        writes = 0

        def set_secret(self, ref, secret):
            self.writes += 1
            if self.writes == 2:
                raise CredentialStoreError("CREDENTIAL_WRITE_FAILED")
            super().set_secret(ref, secret)

    repository = SQLiteTaskRepository(tmp_path / "app.db")
    store = SecondCredentialWriteFails()
    service = ModelSettingsService(repository.path, store)
    first = service.create_connection(ConnectionCreateInput(
        providerPresetId="openai", credential="first-secret", isDefault=True
    ))

    with pytest.raises(ModelSettingsError) as error:
        service.create_connection(ConnectionCreateInput(
            providerPresetId="qwen", credential="second-secret", isDefault=True
        ))

    assert error.value.code == "CREDENTIAL_WRITE_FAILED"
    assert service.default_profile_id() == first.connection_id
    assert store.get_secret(credential_target(first.connection_id)) == "first-secret"
    connections = service.list_connections()
    assert [item.connection_id for item in connections] == [first.connection_id]
    assert connections[0].is_default and connections[0].credential_present


def test_failed_default_transition_compensates_new_connection(tmp_path, monkeypatch):
    service, _, store = setup_service(tmp_path)
    first = service.create_connection(ConnectionCreateInput(
        providerPresetId="openai", credential="first-secret", isDefault=True
    ))
    original_set_default = service._set_default_profile_id

    def fail_new_default(profile_id):
        if profile_id != first.connection_id:
            raise ModelSettingsError("MODEL_PROFILE_SAVE_FAILED")
        original_set_default(profile_id)

    monkeypatch.setattr(service, "_set_default_profile_id", fail_new_default)
    with pytest.raises(ModelSettingsError) as error:
        service.create_connection(ConnectionCreateInput(
            providerPresetId="qwen", credential="second-secret", isDefault=True
        ))

    assert error.value.code == "MODEL_PROFILE_SAVE_FAILED"
    assert service.default_profile_id() == first.connection_id
    assert store.get_secret(credential_target(first.connection_id)) == "first-secret"
    assert [item.connection_id for item in service.list_connections()] == [first.connection_id]


def test_profile_update_cannot_promote_uncredentialed_profile_over_working_default(tmp_path):
    service, _, store = setup_service(tmp_path)
    first = service.create_connection(ConnectionCreateInput(
        providerPresetId="openai", credential="first-secret", isDefault=True
    ))
    second = service.create_profile(profile(name="Second"))

    try:
        service.update_profile(second.id, profile(name="Second", isDefault=True))
    except ModelSettingsError as error:
        assert error.code == "CREDENTIAL_NOT_FOUND"

    assert service.default_profile_id() == first.connection_id
    assert store.get_secret(credential_target(first.connection_id)) == "first-secret"
    assert store.has_secret(credential_target(second.id)) is False


def test_connection_update_cannot_promote_uncredentialed_profile_over_working_default(tmp_path):
    service, _, store = setup_service(tmp_path)
    first = service.create_connection(ConnectionCreateInput(
        providerPresetId="openai", credential="first-secret", isDefault=True
    ))
    second = service.create_profile(profile(name="Second"))

    try:
        service.update_connection(second.id, ConnectionUpdateInput(isDefault=True))
    except ModelSettingsError as error:
        assert error.code == "CREDENTIAL_NOT_FOUND"

    assert service.default_profile_id() == first.connection_id
    assert store.get_secret(credential_target(first.connection_id)) == "first-secret"
    assert store.has_secret(credential_target(second.id)) is False


def test_cancelled_pending_legacy_default_cannot_later_replace_working_default(tmp_path):
    service, _, store = setup_service(tmp_path)
    first = service.create_connection(ConnectionCreateInput(
        providerPresetId="openai", credential="first-secret", isDefault=True
    ))
    second = service.create_profile(profile(name="Second", isDefault=True))

    service.update_connection(
        second.id, ConnectionUpdateInput(enabled=False, isDefault=False)
    )
    service.set_credential(second.id, "second-secret")

    assert service.default_profile_id() == first.connection_id
    assert service.get_profile(second.id).enabled is False
    assert service.get_connection_response(second.id).is_default is False
    assert store.get_secret(credential_target(first.connection_id)) == "first-secret"


def test_connection_disable_rolls_back_when_clearing_default_fails(tmp_path, monkeypatch):
    service, _, store = setup_service(tmp_path)
    first = service.create_connection(ConnectionCreateInput(
        providerPresetId="openai", credential="first-secret", isDefault=True
    ))
    original_set_default = service._set_default_profile_id

    def fail_default_clear(profile_id):
        if profile_id is None:
            raise ModelSettingsError("MODEL_PROFILE_SAVE_FAILED")
        original_set_default(profile_id)

    monkeypatch.setattr(service, "_set_default_profile_id", fail_default_clear)
    with pytest.raises(ModelSettingsError) as error:
        service.update_connection(first.connection_id, ConnectionUpdateInput(enabled=False))

    assert error.value.code == "MODEL_PROFILE_SAVE_FAILED"
    assert service.get_profile(first.connection_id).enabled is True
    assert service.default_profile_id() == first.connection_id
    assert store.get_secret(credential_target(first.connection_id)) == "first-secret"


def test_profile_save_failure_does_not_clear_existing_default(tmp_path, monkeypatch):
    service, _, store = setup_service(tmp_path)
    first = service.create_connection(ConnectionCreateInput(
        providerPresetId="openai", credential="first-secret", isDefault=True
    ))
    original_connect = service._connect

    class SaveFailingConnection:
        def __init__(self, connection):
            self.connection = connection

        def __enter__(self):
            self.connection.__enter__()
            return self

        def __exit__(self, *args):
            return self.connection.__exit__(*args)

        def execute(self, sql, *args):
            if sql.lstrip().startswith("UPDATE model_profiles"):
                raise sqlite3.OperationalError("write failed")
            return self.connection.execute(sql, *args)

        def __getattr__(self, name):
            return getattr(self.connection, name)

    monkeypatch.setattr(service, "_connect", lambda: SaveFailingConnection(original_connect()))
    current = service.get_profile(first.connection_id)
    with pytest.raises(ModelSettingsError) as error:
        service.update_profile(first.connection_id, ModelProfileInput(
            name="First", provider=current.provider.value, model=current.model,
            baseUrl=current.base_url, timeoutSeconds=current.timeout_seconds, enabled=False,
        ))

    assert error.value.code == "MODEL_PROFILE_SAVE_FAILED"
    assert service.get_profile(first.connection_id).enabled is True
    assert service.default_profile_id() == first.connection_id
    assert store.get_secret(credential_target(first.connection_id)) == "first-secret"


def test_profile_default_transition_failure_restores_profile_payload(tmp_path, monkeypatch):
    service, _, store = setup_service(tmp_path)
    first = service.create_connection(ConnectionCreateInput(
        providerPresetId="openai", credential="first-secret", isDefault=True
    ))
    second = service.create_connection(ConnectionCreateInput(
        providerPresetId="qwen", credential="second-secret", isDefault=False
    ))
    original_set_default = service._set_default_profile_id

    def fail_second_default(profile_id):
        if profile_id == second.connection_id:
            raise ModelSettingsError("MODEL_PROFILE_SAVE_FAILED")
        original_set_default(profile_id)

    monkeypatch.setattr(service, "_set_default_profile_id", fail_second_default)
    current = service.get_profile(second.connection_id)
    with pytest.raises(ModelSettingsError) as error:
        service.update_profile(second.connection_id, ModelProfileInput(
            name="Edited second", provider=current.provider.value, model=current.model,
            baseUrl=current.base_url, timeoutSeconds=current.timeout_seconds,
            enabled=True, isDefault=True,
        ))

    assert error.value.code == "MODEL_PROFILE_SAVE_FAILED"
    assert service.get_profile(second.connection_id).name != "Edited second"
    assert service.default_profile_id() == first.connection_id
    assert store.get_secret(credential_target(first.connection_id)) == "first-secret"


def test_failed_default_connection_cleanup_keeps_partial_profile_disabled(tmp_path, monkeypatch):
    class CleanupFails(FakeCredentialStore):
        def delete_secret(self, ref):
            raise CredentialStoreError("CREDENTIAL_DELETE_FAILED")

    repository = SQLiteTaskRepository(tmp_path / "app.db")
    store = CleanupFails()
    service = ModelSettingsService(repository.path, store)
    first = service.create_connection(ConnectionCreateInput(
        providerPresetId="openai", credential="first-secret", isDefault=True
    ))
    original_set_default = service._set_default_profile_id

    def fail_new_default(profile_id):
        if profile_id != first.connection_id:
            raise ModelSettingsError("MODEL_PROFILE_SAVE_FAILED")
        original_set_default(profile_id)

    monkeypatch.setattr(service, "_set_default_profile_id", fail_new_default)
    with pytest.raises(ModelSettingsError) as error:
        service.create_connection(ConnectionCreateInput(
            providerPresetId="qwen", credential="second-secret", isDefault=True
        ))

    assert error.value.code == "MODEL_PROFILE_SAVE_FAILED"
    assert service.default_profile_id() == first.connection_id
    assert store.get_secret(credential_target(first.connection_id)) == "first-secret"
    partial = next(item for item in service.list_connections() if item.connection_id != first.connection_id)
    assert partial.enabled is False
    assert partial.is_default is False
