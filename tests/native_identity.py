"""Stamp/inspect the embedded RT_RCDATA 4200 identity on disposable PE copies.

Tests use this on temporary copies only. Never point it at a production file.
"""
import ctypes
from ctypes import wintypes as W
import json
import pathlib

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.BeginUpdateResourceW.argtypes = [W.LPCWSTR, W.BOOL]
kernel32.BeginUpdateResourceW.restype = W.HANDLE
kernel32.UpdateResourceW.argtypes = [W.HANDLE, W.LPVOID, W.LPVOID, W.WORD,
                                     W.LPVOID, W.DWORD]
kernel32.UpdateResourceW.restype = W.BOOL
kernel32.EndUpdateResourceW.argtypes = [W.HANDLE, W.BOOL]
kernel32.EndUpdateResourceW.restype = W.BOOL
kernel32.LoadLibraryExW.argtypes = [W.LPCWSTR, W.HANDLE, W.DWORD]
kernel32.LoadLibraryExW.restype = W.HANDLE
kernel32.FindResourceW.argtypes = [W.HANDLE, W.LPCWSTR, W.LPCWSTR]
kernel32.FindResourceW.restype = W.HANDLE
kernel32.LoadResource.argtypes = [W.HANDLE, W.HANDLE]
kernel32.LoadResource.restype = W.HANDLE
kernel32.LockResource.argtypes = [W.HANDLE]
kernel32.LockResource.restype = W.LPVOID
kernel32.SizeofResource.argtypes = [W.HANDLE, W.HANDLE]
kernel32.SizeofResource.restype = W.DWORD
kernel32.FreeLibrary.argtypes = [W.HANDLE]

RT_RCDATA = 10
RESOURCE_ID = 4200
DEFAULT_EXTENSION_ID = "nihibmlkjbinhokgdnchoennmdihbije"


def _makeintresource(value):
    return ctypes.cast(ctypes.c_void_p(value), W.LPCWSTR)


def identity(version, extension_id=DEFAULT_EXTENSION_ID, **changes):
    data = {"product": "MyDM", "version": version, "channel": "beta",
            "edition": "native-preview", "extension_id": extension_id}
    data.update(changes)
    return data


def stamp(path, data):
    """Write (or delete, when data is None) the identity resource."""
    path = pathlib.Path(path)
    handle = kernel32.BeginUpdateResourceW(str(path), False)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    ok = False
    try:
        if data is None:
            ok = kernel32.UpdateResourceW(handle, ctypes.c_void_p(RT_RCDATA),
                                          ctypes.c_void_p(RESOURCE_ID), 0, None, 0)
        else:
            raw = json.dumps(data, separators=(",", ":")).encode()
            buffer = ctypes.create_string_buffer(raw)
            ok = kernel32.UpdateResourceW(handle, ctypes.c_void_p(RT_RCDATA),
                                          ctypes.c_void_p(RESOURCE_ID), 0,
                                          buffer, len(raw))
        if not ok:
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        if not kernel32.EndUpdateResourceW(handle, not ok):
            if ok:
                raise ctypes.WinError(ctypes.get_last_error())


def read(path):
    module = kernel32.LoadLibraryExW(str(path), None, 0x00000002 | 0x00000020)
    if not module:
        return None
    try:
        resource = kernel32.FindResourceW(module, _makeintresource(RESOURCE_ID),
                                          _makeintresource(RT_RCDATA))
        if not resource:
            return None
        loaded = kernel32.LoadResource(module, resource)
        pointer = kernel32.LockResource(loaded)
        size = kernel32.SizeofResource(module, resource)
        return json.loads(ctypes.string_at(pointer, size).decode("utf-8"))
    finally:
        kernel32.FreeLibrary(module)
