"""Track a Windows file across a native Explorer drag without guessing its target.

Explorer owns the file operation (including collision prompts). A handle with
FILE_SHARE_DELETE lets us resolve same-volume moves after the drop; a copy
leaves the source untouched. Cross-volume moves cannot be tracked by this
handle and must not silently rewrite the database to an invented location.
"""

from __future__ import annotations

import ctypes
import os
from ctypes import wintypes


class FileLocation:
    def __init__(self, path: str):
        self.path = os.path.abspath(path)
        self.handle = None
        if os.name != "nt":
            return
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateFileW.argtypes = (
            wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
            wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
        kernel.CreateFileW.restype = wintypes.HANDLE
        self.handle = kernel.CreateFileW(
            self.path, 0, 0x01 | 0x02 | 0x04, None, 3, 0, None)
        if self.handle == wintypes.HANDLE(-1).value:
            self.handle = None

    def current_path(self) -> str | None:
        if self.handle is None or os.name != "nt":
            return None
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetFinalPathNameByHandleW.argtypes = (
            wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD)
        kernel.GetFinalPathNameByHandleW.restype = wintypes.DWORD
        buffer = ctypes.create_unicode_buffer(32768)
        size = kernel.GetFinalPathNameByHandleW(
            self.handle, buffer, len(buffer), 0)
        if not size or size >= len(buffer):
            return None
        path = buffer.value
        if path.startswith("\\\\?\\UNC\\"):
            path = "\\\\" + path[8:]
        elif path.startswith("\\\\?\\"):
            path = path[4:]
        return path if os.path.isfile(path) else None

    def close(self) -> None:
        if self.handle is not None:
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
            kernel.CloseHandle(wintypes.HANDLE(self.handle))
            self.handle = None


def relocated_path(source: str, current: str | None) -> str | None:
    """Only a vanished source and a different, existing handle path prove a move."""
    if os.path.exists(source) or not current or not os.path.isfile(current):
        return None
    if os.path.normcase(os.path.abspath(source)) == os.path.normcase(
            os.path.abspath(current)):
        return None
    return os.path.abspath(current)
