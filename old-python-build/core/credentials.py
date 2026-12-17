"""URL-scoped site logins protected with Windows DPAPI.

Credentials are never stored as plain text: the config keeps only an opaque
base64 blob that can be decrypted by the same Windows user account.
"""

from __future__ import annotations

import base64
import ctypes
import sys
from ctypes import wintypes
from urllib.parse import urlsplit


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD),
                ("pbData", ctypes.POINTER(ctypes.c_ubyte))]


def _crypt(data: bytes, protect: bool) -> bytes | None:
    if sys.platform != "win32" or not data:
        return None
    try:
        crypt32 = ctypes.windll.crypt32
        api = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
        api.argtypes = [ctypes.POINTER(_Blob), wintypes.LPCWSTR,
                        ctypes.POINTER(_Blob), wintypes.LPVOID, wintypes.LPVOID,
                        wintypes.DWORD, ctypes.POINTER(_Blob)]
        api.restype = wintypes.BOOL
        buffer = ctypes.create_string_buffer(data)
        source = (_Blob * 1)(_Blob(
            len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte))))
        result = _Blob()
        try:
            if not api(source, None, None, None, None, 0, ctypes.byref(result)):
                return None
            return ctypes.string_at(result.pbData, result.cbData)
        finally:
            if result.pbData:
                ctypes.windll.kernel32.LocalFree(result.pbData)
    except (AttributeError, OSError, ValueError):
        return None


def encrypt(text: str) -> str | None:
    """Encrypt a secret for this Windows account; return base64 or None."""
    value = _crypt(text.encode("utf-8"), True)
    return base64.b64encode(value).decode("ascii") if value else None


def decrypt(blob: str) -> str | None:
    """Decrypt a blob produced by :func:`encrypt`."""
    try:
        value = _crypt(base64.b64decode(blob), False)
    except (ValueError, TypeError):
        return None
    return value.decode("utf-8", "replace") if value else None


def find_login(logins, url: str) -> tuple[str, str] | None:
    """Find the most specific stored login for a URL (host + path prefix)."""
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        path = parts.path or "/"
    except ValueError:
        return None
    best: tuple[int, str, str] | None = None
    for entry in logins or []:
        if not isinstance(entry, dict):
            continue
        try:
            saved = urlsplit(str(entry.get("url", "")))
        except ValueError:
            continue
        if (saved.scheme.lower() != parts.scheme.lower() or
                (saved.hostname or "").lower() != host):
            continue
        try:
            if saved.port != parts.port:
                continue
        except ValueError:
            continue
        saved_path = saved.path or "/"
        if not (path == saved_path or path.startswith(saved_path.rstrip("/") + "/")):
            continue
        user, password = decrypt(str(entry.get("blob", ""))), None
        # One blob stores ``user\npassword`` for a single entry.
        if user and "\n" in user:
            user, password = user.split("\n", 1)
        if user is None or password is None:
            continue
        if best is None or len(saved_path) > best[0]:
            best = (len(saved_path), user, password)
    return (best[1], best[2]) if best else None


def make_blob(user: str, password: str) -> str | None:
    return encrypt(f"{user}\n{password}")
