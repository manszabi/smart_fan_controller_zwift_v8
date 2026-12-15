"""Zwift password storage in the Windows Credential Manager.

Windows encrypts the entry with the user's own logon key. It shows up
under "Windows Credentials" as ``SmartFanController/Zwift/<username>``,
where it can be changed or removed by hand. One entry per username, so
settings files of different riders do not overwrite each other's password.

Reached through ``ctypes`` (no extra dependency). A package-root leaf
module: both the main app and the ``zwift_api`` helper process use it.
No function raises – without the store (other platforms, API failure) the
callers fall back to settings.json.
"""
from __future__ import annotations

import logging
import sys
from typing import Any

logger = logging.getLogger("zwift_fan_controller_new")

__all__ = ["read_password", "target_name", "write_password"]

# wincred.h / winerror.h constants
_CRED_TYPE_GENERIC = 1
_CRED_PERSIST_LOCAL_MACHINE = 2  # kept after logoff, not roamed
_ERROR_NOT_FOUND = 1168


def target_name(username: str) -> str:
    """Name of the Credential Manager entry belonging to *username*."""
    return f"SmartFanController/Zwift/{username.strip().lower()}"


def _api() -> tuple[Any, Any]:
    """Return (advapi32, CREDENTIALW) with the argument types declared."""
    import ctypes
    from ctypes import wintypes

    class CREDENTIALW(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD),
            ("Type", wintypes.DWORD),
            ("TargetName", wintypes.LPWSTR),
            ("Comment", wintypes.LPWSTR),
            ("LastWritten", wintypes.FILETIME),
            ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.c_void_p),
            ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD),
            ("Attributes", ctypes.c_void_p),
            ("TargetAlias", wintypes.LPWSTR),
            ("UserName", wintypes.LPWSTR),
        ]

    adv = ctypes.WinDLL("advapi32", use_last_error=True)  # type: ignore[attr-defined]
    adv.CredWriteW.argtypes = [ctypes.POINTER(CREDENTIALW), wintypes.DWORD]
    adv.CredWriteW.restype = wintypes.BOOL
    adv.CredReadW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
        ctypes.POINTER(ctypes.POINTER(CREDENTIALW)),
    ]
    adv.CredReadW.restype = wintypes.BOOL
    adv.CredFree.argtypes = [ctypes.c_void_p]
    adv.CredFree.restype = None
    return adv, CREDENTIALW


def read_password(username: str) -> str:
    """Return the stored password of *username*, or "" when there is none."""
    if sys.platform != "win32" or not username.strip():
        return ""
    try:
        import ctypes

        adv, credential_type = _api()
        ptr = ctypes.POINTER(credential_type)()
        if not adv.CredReadW(
            target_name(username), _CRED_TYPE_GENERIC, 0, ctypes.byref(ptr)
        ):
            error = ctypes.get_last_error()
            if error != _ERROR_NOT_FOUND:
                raise OSError(error, "CredReadW failed")
            return ""
        try:
            cred = ptr.contents
            if not cred.CredentialBlobSize:
                return ""
            blob = ctypes.string_at(cred.CredentialBlob, cred.CredentialBlobSize)
            return blob.decode("utf-16-le")
        finally:
            adv.CredFree(ptr)
    except Exception as exc:
        logger.warning("A Hitelesítőadat-kezelő nem olvasható: %s", exc)
        return ""


def write_password(username: str, password: str) -> bool:
    """Store the password of *username*, replacing a previous one.

    Returns:
        True only when the password reads back unchanged: the caller may
        then delete its own plaintext copy.
    """
    if sys.platform != "win32" or not username.strip() or not password:
        return False
    try:
        import ctypes

        adv, credential_type = _api()
        blob = password.encode("utf-16-le")
        buffer = ctypes.create_string_buffer(blob, len(blob))
        cred = credential_type()
        cred.Type = _CRED_TYPE_GENERIC
        cred.TargetName = target_name(username)
        cred.Comment = "Smart Fan Controller – Zwift"
        cred.CredentialBlobSize = len(blob)
        cred.CredentialBlob = ctypes.cast(buffer, ctypes.c_void_p)
        cred.Persist = _CRED_PERSIST_LOCAL_MACHINE
        cred.UserName = username.strip()
        if not adv.CredWriteW(ctypes.byref(cred), 0):
            raise OSError(ctypes.get_last_error(), "CredWriteW failed")
    except Exception as exc:
        logger.warning("A jelszó nem menthető a Hitelesítőadat-kezelőbe: %s", exc)
        return False
    return read_password(username) == password
