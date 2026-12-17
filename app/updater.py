"""Local beta update feed: discovery, verification and staging.

The desktop app itself never builds or patches code.  It only reads a small
JSON manifest, verifies the package, and starts the self-contained updater
executable.  Everything here is standard library only so it works in a frozen
build on a machine without Python installed.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from typing import Any

from app.version import (APP_DIR, APP_VERSION, CHANNEL, LATEST_PATH, UPDATES_DIR,
                         UPDATER_EXE, UPDATE_LOG, is_newer, parse_version)


class UpdateError(RuntimeError):
    """Raised when an update feed or package is malformed or unusable."""


def default_feed_path(config: dict | None = None) -> str:
    """Return the configured manifest path, or the per-user beta feed."""
    if config:
        configured = str(config.get("update_feed") or "").strip()
        if configured:
            return configured
    return LATEST_PATH


def _read_manifest(path: str) -> dict[str, Any]:
    try:
        with open(path, encoding="utf-8") as source:
            data = json.load(source)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise UpdateError(f"Could not read {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise UpdateError("The update manifest is not a JSON object.")
    return data


def _validate(manifest: dict[str, Any], channel: str, current: str) -> dict[str, Any] | None:
    if int(manifest.get("schema", 1)) != 1:
        raise UpdateError("Unsupported update manifest schema.")
    if str(manifest.get("channel", CHANNEL)) != str(channel):
        return None
    version = str(manifest.get("version") or "").strip()
    if not version or not is_newer(version, current):
        return None
    minimum = str(manifest.get("min_version") or "0.0.0")
    if parse_version(current) < parse_version(minimum):
        return None
    package = str(manifest.get("package") or "").strip()
    if not package:
        raise UpdateError("The update manifest has no package name.")
    digest = str(manifest.get("sha256") or "").strip().lower()
    if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
        raise UpdateError("The update manifest has an invalid SHA-256 value.")
    try:
        size = int(manifest.get("size", 0))
    except (TypeError, ValueError) as exc:
        raise UpdateError("The update manifest has an invalid package size.") from exc
    if size <= 0:
        raise UpdateError("The update manifest has an invalid package size.")
    return {
        "version": version,
        "channel": str(channel),
        "package": package,
        "sha256": digest,
        "size": size,
        "notes": str(manifest.get("notes") or ""),
        "published": str(manifest.get("published") or ""),
    }


def check(feed_path: str | None = None, channel: str = CHANNEL,
          current: str = APP_VERSION, config: dict | None = None) -> dict[str, Any] | None:
    """Return a validated update description, or ``None`` if up to date."""
    path = feed_path or default_feed_path(config)
    return _validate(_read_manifest(path), channel, current)


def package_path(manifest: dict[str, Any], feed_path: str | None = None,
                 config: dict | None = None) -> str:
    """Resolve a manifest package path without allowing directory traversal."""
    feed = feed_path or default_feed_path(config)
    name = os.path.basename(str(manifest["package"]).replace("\\", "/"))
    if not name:
        raise UpdateError("The update package name is invalid.")
    return os.path.join(os.path.dirname(os.path.abspath(feed)), name)


def _sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_package(path: str, manifest: dict[str, Any]) -> None:
    if not os.path.isfile(path):
        raise UpdateError(f"Update package not found: {path}")
    actual_size = os.path.getsize(path)
    if actual_size != int(manifest["size"]):
        raise UpdateError(
            f"Update package size mismatch: expected {manifest['size']}, got {actual_size}.")
    actual_hash = _sha256(path)
    if actual_hash != manifest["sha256"]:
        raise UpdateError("Update package SHA-256 mismatch.")


def stage_package(manifest: dict[str, Any], feed_path: str | None = None,
                  config: dict | None = None) -> str:
    """Copy the package to a versioned staging folder and verify it."""
    source = package_path(manifest, feed_path, config)
    verify_package(source, manifest)
    version = "".join(ch if ch.isalnum() or ch in ".-_" else "_"
                      for ch in str(manifest["version"]))
    folder = os.path.join(UPDATES_DIR, version)
    os.makedirs(folder, exist_ok=True)
    destination = os.path.join(folder, os.path.basename(source))
    if not os.path.isfile(destination) or _sha256(destination) != manifest["sha256"]:
        shutil.copy2(source, destination)
    verify_package(destination, manifest)
    return destination


def find_updater() -> str:
    bundled = os.path.join(APP_DIR, "MyDMUpdater.exe")
    if os.path.isfile(bundled):
        os.makedirs(os.path.dirname(UPDATER_EXE), exist_ok=True)
        # Stage the helper before launching it: a process running from the
        # install directory would lock that directory during the folder swap.
        if (not os.path.isfile(UPDATER_EXE) or
                _sha256(bundled) != _sha256(UPDATER_EXE)):
            shutil.copy2(bundled, UPDATER_EXE)
    if not os.path.isfile(UPDATER_EXE):
        raise UpdateError(
            f"Updater not found. Re-run the beta installer so {bundled} exists.")
    return UPDATER_EXE


def launch(manifest: dict[str, Any], package: str, install_dir: str, pid: int,
           updater_exe: str | None = None):
    """Start the detached updater; it waits for this process to exit."""
    executable = updater_exe or find_updater()
    arguments = [
        executable,
        "--install-dir", install_dir,
        "--package", package,
        "--version", str(manifest["version"]),
        "--old-version", str(manifest.get("old_version", APP_VERSION)),
        "--pid", str(int(pid)),
        "--sha256", str(manifest["sha256"]),
        "--size", str(int(manifest["size"])),
        "--log", UPDATE_LOG,
        "--restart",
    ]
    if sys.platform == "win32":
        # Program Files is protected. Request UAC before closing MyDM, so a
        # canceled elevation leaves the current app and downloads intact.
        import ctypes
        from ctypes import wintypes

        class ShellExecuteInfo(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD), ("fMask", wintypes.ULONG),
                ("hwnd", wintypes.HWND), ("lpVerb", wintypes.LPCWSTR),
                ("lpFile", wintypes.LPCWSTR), ("lpParameters", wintypes.LPCWSTR),
                ("lpDirectory", wintypes.LPCWSTR), ("nShow", ctypes.c_int),
                ("hInstApp", wintypes.HINSTANCE), ("lpIDList", ctypes.c_void_p),
                ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY),
                ("dwHotKey", wintypes.DWORD), ("hIcon", wintypes.HANDLE),
                ("hProcess", wintypes.HANDLE)]

        info = ShellExecuteInfo()
        info.cbSize = ctypes.sizeof(info)
        info.fMask = 0x00000040  # SEE_MASK_NOCLOSEPROCESS
        info.lpVerb = "runas"
        info.lpFile = executable
        info.lpParameters = subprocess.list2cmdline(arguments[1:])
        info.nShow = 0
        shell = ctypes.windll.shell32.ShellExecuteExW
        shell.argtypes = [ctypes.POINTER(ShellExecuteInfo)]
        shell.restype = wintypes.BOOL
        if not shell(ctypes.byref(info)):
            raise ctypes.WinError()

        class ElevatedProcess:
            def __init__(self, handle):
                self.handle = handle

            def poll(self):
                code = wintypes.DWORD()
                ctypes.windll.kernel32.GetExitCodeProcess.argtypes = [
                    wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
                if ctypes.windll.kernel32.GetExitCodeProcess(
                        self.handle, ctypes.byref(code)) and code.value != 259:
                    return code.value
                return None

            def __del__(self):
                if self.handle:
                    ctypes.windll.kernel32.CloseHandle(self.handle)

        return ElevatedProcess(info.hProcess)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.Popen(arguments, creationflags=flags, close_fds=True)
