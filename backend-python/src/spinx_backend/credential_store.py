"""Read-only access to the API keys the desktop app keeps in Windows Credential Manager.

The Rust core owns these entries (crate ``keyring`` 3: generic credential with target
``<account>.com.spinxstock.app``, password stored as UTF-16LE). Developer entry points (the CLI
and ``--standalone``) read them only when asked with ``--stored-keys``, so they use the same keys
as the app without environment variables. Values are never logged, printed or written to disk.
"""

from __future__ import annotations

import os
import sys

from spinx_backend.contracts.system import ProviderSecrets, SecretAccount

SERVICE = "com.spinxstock.app"


def target_name(account: SecretAccount) -> str:
    return f"{account.value}.{SERVICE}"


def env_name(account: SecretAccount) -> str:
    """The environment fallback the Rust core also honours: ``SPINX_<ACCOUNT>``."""
    return f"SPINX_{account.value.upper()}"


def decode_blob(blob: bytes) -> str | None:
    """A keyring password blob (UTF-16LE); ``None`` for anything else (e.g. binary secrets)."""
    if not blob or len(blob) % 2:
        return None
    try:
        return blob.decode("utf-16-le")
    except UnicodeDecodeError:
        return None


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    class _FileTime(ctypes.Structure):
        _fields_ = (("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD))

    class _CredentialW(ctypes.Structure):
        _fields_ = (
            ("Flags", wintypes.DWORD),
            ("Type", wintypes.DWORD),
            ("TargetName", wintypes.LPWSTR),
            ("Comment", wintypes.LPWSTR),
            ("LastWritten", _FileTime),
            ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
            ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD),
            ("Attributes", ctypes.c_void_p),
            ("TargetAlias", wintypes.LPWSTR),
            ("UserName", wintypes.LPWSTR),
        )

    _CRED_TYPE_GENERIC = 1
    _advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    _cred_read = _advapi32.CredReadW
    _cred_read.argtypes = (
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.POINTER(_CredentialW)),
    )
    _cred_read.restype = wintypes.BOOL
    _cred_free = _advapi32.CredFree
    _cred_free.argtypes = (ctypes.c_void_p,)
    _cred_free.restype = None

    def _read_blob(target: str) -> bytes | None:
        pointer = ctypes.POINTER(_CredentialW)()
        if not _cred_read(target, _CRED_TYPE_GENERIC, 0, ctypes.byref(pointer)):
            return None  # ERROR_NOT_FOUND or no access: treated the same, as "not stored"
        try:
            credential = pointer.contents
            return ctypes.string_at(credential.CredentialBlob, credential.CredentialBlobSize)
        finally:
            _cred_free(pointer)

else:

    def _read_blob(target: str) -> bytes | None:
        return None


def read_secret(account: SecretAccount) -> str | None:
    """The stored value for ``account``, or ``None`` when absent (always ``None`` off Windows)."""
    blob = _read_blob(target_name(account))
    return decode_blob(blob) if blob is not None else None


def load_stored_secrets() -> ProviderSecrets:
    """Same precedence as the Rust core: Credential Manager first, then ``SPINX_<ACCOUNT>``."""
    values: dict[str, str | None] = {}
    for account in SecretAccount:
        values[account.value] = read_secret(account) or os.environ.get(env_name(account)) or None
    return ProviderSecrets.model_validate(values)
