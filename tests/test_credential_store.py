from __future__ import annotations

import os
import uuid

import pytest

from backend.credential_store import (
    CredentialStoreError,
    FakeCredentialStore,
    WindowsCredentialStore,
)


def test_fake_credential_store_contract():
    store = FakeCredentialStore()

    assert store.is_available()
    assert not store.has_secret("profile-a")
    store.set_secret("profile-a", "fake-secret-a")
    assert store.has_secret("profile-a")
    assert store.get_secret("profile-a") == "fake-secret-a"
    assert store.delete_secret("profile-a")
    assert not store.has_secret("profile-a")
    assert not store.delete_secret("profile-a")
    with pytest.raises(CredentialStoreError, match="Model credential storage is unavailable.") as error:
        store.get_secret("profile-a")
    assert error.value.code == "CREDENTIAL_NOT_FOUND"


def test_fake_credential_store_isolates_profile_credentials():
    store = FakeCredentialStore()
    profile_a = "mediacrawler-desktop:model:" + "a" * 32
    profile_b = "mediacrawler-desktop:model:" + "b" * 32
    store.set_secret(profile_a, "fake-secret-a")
    store.set_secret(profile_b, "fake-secret-b")

    assert store.get_secret(profile_a) == "fake-secret-a"
    assert store.get_secret(profile_b) == "fake-secret-b"
    assert store.delete_secret(profile_a)
    assert not store.has_secret(profile_a)
    assert store.has_secret(profile_b)
    assert store.get_secret(profile_b) == "fake-secret-b"


@pytest.mark.skipif(os.name != "nt", reason="requires Windows Credential Manager")
def test_windows_credential_store_round_trip_cleans_up_test_target():
    ref = f"mediacrawler-desktop:test:{uuid.uuid4()}"
    secret = f"test-secret-{uuid.uuid4().hex}"
    store = WindowsCredentialStore()

    try:
        assert store.is_available()
        assert not store.has_secret(ref)
        store.set_secret(ref, secret)
        assert store.has_secret(ref)
        assert store.get_secret(ref) == secret
        assert store.delete_secret(ref)
        assert not store.has_secret(ref)
    finally:
        store.delete_secret(ref)
