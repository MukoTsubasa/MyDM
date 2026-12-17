"""Move completed Windows download files to the Recycle Bin."""

from __future__ import annotations

import ctypes
import os
import sys
from ctypes import wintypes


def recycle_file(path: str) -> None:
    """Recycle one file, failing without deleting its list entry on error."""
    if sys.platform != "win32":
        raise OSError("Recycling downloads is only supported on Windows.")
    if not os.path.isfile(path):
        return

    class SHFILEOPSTRUCT(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT),
            ("pFrom", wintypes.LPCWSTR), ("pTo", wintypes.LPCWSTR),
            ("fFlags", wintypes.WORD), ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", ctypes.c_void_p),
            ("lpszProgressTitle", wintypes.LPCWSTR),
        ]

    source = ctypes.create_unicode_buffer(os.path.abspath(path) + "\0\0")
    operation = SHFILEOPSTRUCT()
    operation.wFunc = 3  # FO_DELETE
    operation.pFrom = ctypes.cast(source, wintypes.LPCWSTR)
    operation.fFlags = 0x40 | 0x10 | 0x04 | 0x400  # ALLOWUNDO, NOCONFIRMATION, SILENT, NOERRORUI
    shell = ctypes.windll.shell32.SHFileOperationW
    shell.argtypes = [ctypes.POINTER(SHFILEOPSTRUCT)]
    shell.restype = ctypes.c_int
    code = shell(ctypes.byref(operation))
    if code or operation.fAnyOperationsAborted or os.path.exists(path):
        raise OSError(f"Windows could not recycle {path} (error {code}).")
