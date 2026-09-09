from __future__ import annotations

import ctypes
import os
import re
from ctypes import wintypes
from typing import Protocol


MAX_CREDENTIAL_BLOB_BYTES = 2_560


class CredentialStoreError(RuntimeError):
    """A stable credential-store failure that never carries a secret."""

    def __init__(self, code: str):
        super().__init__("Model credential storage is unavailable.")
        self.code = code


class CredentialStore(Protocol):
    backend_name: str

    def is_available(self) -> bool: ...
    def set_secret(self, ref: str, secret: str) -> None: ...
    def get_secret(self, ref: str) -> str: ...
    def delete_secret(self, ref: str) -> bool: ...
    def has_secret(self, ref: str) -> bool: ...


class FakeCredentialStore:
    """In-memory test double; production code uses Windows Credential Manager."""

    backend_name = "Fake Credential Store"

    def __init__(self) -> None:
        self._secrets: dict[str, str] = {}

    def is_available(self) -> bool:
        return True

    def set_secret(self, ref: str, secret: str) -> None:
        self._secrets[ref] = secret

    def get_secret(self, ref: str) -> str:
        try:
            return self._secrets[ref]
        except KeyError:
            raise CredentialStoreError("CREDENTIAL_NOT_FOUND") from None

    def delete_secret(self, ref: str) -> bool:
        return self._secrets.pop(ref, None) is not None

    def has_secret(self, ref: str) -> bool:
        return ref in self._secrets


class UnavailableCredentialStore:
    backend_name = "Unavailable"

    def is_available(self) -> bool:
        return False

    @staticmethod
    def _unavailable() -> None:
        raise CredentialStoreError("CREDENTIAL_UNAVAILABLE")

    def set_secret(self, ref: str, secret: str) -> None:
        self._unavailable()

    def get_secret(self, ref: str) -> str:
        self._unavailable()

    def delete_secret(self, ref: str) -> bool:
        self._unavailable()

    def has_secret(self, ref: str) -> bool:
        self._unavailable()


class _CredentialAttribute(ctypes.Structure):
    _fields_ = [
        ("Keyword", wintypes.LPWSTR),
        ("Flags", wintypes.DWORD),
        ("ValueSize", wintypes.DWORD),
        ("Value", ctypes.POINTER(ctypes.c_byte)),
    ]


class _Credential(ctypes.Structure):
    _fields_ = [
        ("Flags", wintypes.DWORD),
        ("Type", wintypes.DWORD),
        ("TargetName", wintypes.LPWSTR),
        ("Comment", wintypes.LPWSTR),
        ("LastWritten", wintypes.FILETIME),
        ("CredentialBlobSize", wintypes.DWORD),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_byte)),
        ("Persist", wintypes.DWORD),
        ("AttributeCount", wintypes.DWORD),
        ("Attributes", ctypes.POINTER(_CredentialAttribute)),
        ("TargetAlias", wintypes.LPWSTR),
        ("UserName", wintypes.LPWSTR),
    ]


class WindowsCredentialStore:
    """Current-user generic credentials backed by the Windows Credential Manager."""

    backend_name = "Windows Credential Manager"
    _CRED_TYPE_GENERIC = 1
    _CRED_PERSIST_LOCAL_MACHINE = 2
    _ERROR_NOT_FOUND = 1168
    _MAX_BLOB_BYTES = MAX_CREDENTIAL_BLOB_BYTES

    def __init__(self) -> None:
        if os.name != "nt":
            raise CredentialStoreError("CREDENTIAL_UNAVAILABLE")
        try:
            library = ctypes.WinDLL("Advapi32.dll", use_last_error=True)
            library.CredWriteW.argtypes = (ctypes.POINTER(_Credential), wintypes.DWORD)
            library.CredWriteW.restype = wintypes.BOOL
            library.CredReadW.argtypes = (
                wintypes.LPCWSTR,
                wintypes.DWORD,
                wintypes.DWORD,
                ctypes.POINTER(ctypes.POINTER(_Credential)),
            )
            library.CredReadW.restype = wintypes.BOOL
            library.CredDeleteW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD)
            library.CredDeleteW.restype = wintypes.BOOL
            library.CredFree.argtypes = (ctypes.c_void_p,)
            library.CredFree.restype = None
        except (AttributeError, OSError):
            raise CredentialStoreError("CREDENTIAL_UNAVAILABLE") from None
        self._library = library

    def is_available(self) -> bool:
        return True

    def set_secret(self, ref: str, secret: str) -> None:
        self._validate_ref(ref)
        try:
            blob = secret.encode("utf-8")
        except UnicodeEncodeError:
            raise CredentialStoreError("CREDENTIAL_WRITE_FAILED") from None
        if not blob or len(blob) > self._MAX_BLOB_BYTES:
            raise CredentialStoreError("CREDENTIAL_WRITE_FAILED")
        buffer = ctypes.create_string_buffer(blob)
        credential = _Credential(
            Flags=0,
            Type=self._CRED_TYPE_GENERIC,
            TargetName=ref,
            Comment=None,
            LastWritten=wintypes.FILETIME(),
            CredentialBlobSize=len(blob),
            CredentialBlob=ctypes.cast(buffer, ctypes.POINTER(ctypes.c_byte)),
            Persist=self._CRED_PERSIST_LOCAL_MACHINE,
            AttributeCount=0,
            Attributes=None,
            TargetAlias=None,
            UserName=None,
        )
        if not self._library.CredWriteW(ctypes.byref(credential), 0):
            raise CredentialStoreError("CREDENTIAL_WRITE_FAILED")

    def get_secret(self, ref: str) -> str:
        self._validate_ref(ref)
        credential = ctypes.POINTER(_Credential)()
        if not self._library.CredReadW(ref, self._CRED_TYPE_GENERIC, 0, ctypes.byref(credential)):
            if ctypes.get_last_error() == self._ERROR_NOT_FOUND:
                raise CredentialStoreError("CREDENTIAL_NOT_FOUND")
            raise CredentialStoreError("CREDENTIAL_READ_FAILED")
        try:
            size = credential.contents.CredentialBlobSize
            blob_pointer = credential.contents.CredentialBlob
            if not size or size > self._MAX_BLOB_BYTES or not blob_pointer:
                raise CredentialStoreError("CREDENTIAL_READ_FAILED")
            try:
                return ctypes.string_at(blob_pointer, size).decode("utf-8")
            except UnicodeDecodeError:
                raise CredentialStoreError("CREDENTIAL_READ_FAILED") from None
        finally:
            self._library.CredFree(credential)

    def delete_secret(self, ref: str) -> bool:
        self._validate_ref(ref)
        if self._library.CredDeleteW(ref, self._CRED_TYPE_GENERIC, 0):
            return True
        if ctypes.get_last_error() == self._ERROR_NOT_FOUND:
            return False
        raise CredentialStoreError("CREDENTIAL_DELETE_FAILED")

    def has_secret(self, ref: str) -> bool:
        self._validate_ref(ref)
        credential = ctypes.POINTER(_Credential)()
        try:
            if self._library.CredReadW(ref, self._CRED_TYPE_GENERIC, 0, ctypes.byref(credential)):
                return True
            if ctypes.get_last_error() == self._ERROR_NOT_FOUND:
                return False
            raise CredentialStoreError("CREDENTIAL_READ_FAILED")
        finally:
            if credential:
                self._library.CredFree(credential)

    @staticmethod
    def _validate_ref(ref: str) -> None:
        if not isinstance(ref, str) or not re.fullmatch(
            r"mediacrawler-desktop:(?:model:[0-9a-f]{32}|test:[0-9a-f-]{36})", ref
        ):
            raise CredentialStoreError("CREDENTIAL_UNAVAILABLE")


def create_credential_store() -> CredentialStore:
    try:
        return WindowsCredentialStore()
    except CredentialStoreError:
        return UnavailableCredentialStore()
