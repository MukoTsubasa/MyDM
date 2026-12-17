"""Installed-build identity shared by the setup and uninstaller."""

from __future__ import annotations

import json
import os
import re
import sys
import ctypes
from ctypes import wintypes

UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\MyDMBeta"
IDENTITY_FILE = "mydm-install.json"


def version_parts(value: str) -> tuple[int, int, int]:
    if not re.fullmatch(r"\d+\.\d+\.\d+", str(value)):
        return (0, 0, 0)
    return tuple(int(part) for part in value.split("."))


def _legacy_exe_version(path: str) -> str:
    """Read VERSIONINFO from older installs that predate mydm-install.json."""
    if sys.platform != "win32":
        return "unknown"
    try:
        library = ctypes.windll.version
        library.GetFileVersionInfoSizeW.argtypes = [wintypes.LPCWSTR,
                                                    ctypes.POINTER(wintypes.DWORD)]
        length = library.GetFileVersionInfoSizeW(path, None)
        if not length:
            return "unknown"
        buffer = ctypes.create_string_buffer(length)
        library.GetFileVersionInfoW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD,
                                                wintypes.DWORD, ctypes.c_void_p]
        if not library.GetFileVersionInfoW(path, 0, length, buffer):
            return "unknown"
        value = ctypes.c_void_p()
        count = wintypes.UINT()
        library.VerQueryValueW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR,
                                           ctypes.POINTER(ctypes.c_void_p),
                                           ctypes.POINTER(wintypes.UINT)]
        if library.VerQueryValueW(buffer, r"\StringFileInfo\040904b0\ProductVersion",
                                  ctypes.byref(value), ctypes.byref(count)):
            result = ctypes.wstring_at(value, count.value).strip("\x00")
            return result if version_parts(result) != (0, 0, 0) else "unknown"
    except (AttributeError, OSError, ValueError):
        pass
    return "unknown"


def inspect(path: str) -> dict | None:
    """Identify an installed MyDM directory, including older unregistered builds."""
    path = os.path.abspath(path)
    if not os.path.isfile(os.path.join(path, "MyDM.exe")):
        return None
    try:
        with open(os.path.join(path, IDENTITY_FILE), encoding="utf-8") as source:
            data = json.load(source)
        if data.get("product") == "MyDM" and isinstance(data.get("version"), str):
            return {"path": path, "version": data["version"]}
    except (OSError, ValueError, TypeError):
        pass
    return {"path": path, "version": _legacy_exe_version(os.path.join(path, "MyDM.exe"))}


def registered() -> dict | None:
    if sys.platform != "win32":
        return None
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, UNINSTALL_KEY) as key:
            path = winreg.QueryValueEx(key, "InstallLocation")[0]
            version = winreg.QueryValueEx(key, "DisplayVersion")[0]
        found = inspect(path)
        if found and found["version"] == "unknown":
            found["version"] = str(version)
        return found
    except OSError:
        return None


def write(path: str, version: str, uninstaller: str) -> None:
    """Persist both a local marker and a Windows Apps/Uninstall entry."""
    marker = os.path.join(path, IDENTITY_FILE)
    temporary = marker + ".tmp"
    with open(temporary, "w", encoding="utf-8") as output:
        json.dump({"product": "MyDM", "version": version, "channel": "beta"}, output)
    os.replace(temporary, marker)
    if sys.platform != "win32":
        return
    import winreg
    with winreg.CreateKey(winreg.HKEY_LOCAL_MACHINE, UNINSTALL_KEY) as key:
        for name, value in (
            ("DisplayName", "MyDM Beta"), ("DisplayVersion", version),
            ("Publisher", "MyDM"), ("InstallLocation", path),
            ("DisplayIcon", os.path.join(path, "MyDM.exe")),
            ("UninstallString", f'"{uninstaller}"'),
        ):
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)
        winreg.SetValueEx(key, "NoModify", 0, winreg.REG_DWORD, 1)


def remove(path: str) -> None:
    if sys.platform != "win32":
        return
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, UNINSTALL_KEY) as key:
            registered_path = winreg.QueryValueEx(key, "InstallLocation")[0]
        if os.path.normcase(os.path.abspath(registered_path)) == os.path.normcase(
                os.path.abspath(path)):
            winreg.DeleteKey(winreg.HKEY_LOCAL_MACHINE, UNINSTALL_KEY)
    except OSError:
        pass
