"""Register the MyDM native messaging host for Chromium and Firefox.

Usage (development machine):
    python native_host/install.py <EXTENSION_ID> [--host-exe PATH]

On a packaged, Python-free target, use installer\\register_host.ps1 instead;
that script performs the same registry writes without needing Python.

The manifest always points at a single executable.  A frozen installation
uses MyDMHost.exe; the old ``pythonw.exe host.py`` form is only a development
fallback and is not suitable for a machine without Python.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

HOST = "com.mydm.host"
HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(HERE)
CONFIG_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")),
                          "MyDM")
MANIFEST_PATH = os.path.join(CONFIG_DIR, HOST + ".json")
DEFAULT_HOST_EXE = os.path.join(PROJECT, "dist", "MyDMHost.exe")
FIREFOX_ADDON_ID = "mydm@example.com"


def host_executable(explicit: str | None = None) -> str:
    """Resolve the self-contained native host executable."""
    if explicit:
        return os.path.abspath(explicit)
    if getattr(sys, "frozen", False):
        return os.path.abspath(sys.executable)
    if os.path.isfile(DEFAULT_HOST_EXE):
        return DEFAULT_HOST_EXE
    windowed = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    return windowed if os.path.exists(windowed) else sys.executable


def write_manifest(extension_id: str, host_exe: str,
                   *, firefox: bool = True) -> None:
    """Write one manifest understood by both Chromium and Firefox."""
    manifest = {
        "name": HOST,
        "description": "MyDM native messaging host",
        "path": os.path.abspath(host_exe),
        "type": "stdio",
        "allowed_origins": [f"chrome-extension://{extension_id.lower()}/"],
        "allowed_extensions": [FIREFOX_ADDON_ID] if firefox else [],
    }
    os.makedirs(CONFIG_DIR, exist_ok=True)
    with open(MANIFEST_PATH, "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, indent=2)
    print("Wrote", MANIFEST_PATH)
    print("Host executable:", manifest["path"])


def register() -> None:
    try:
        import winreg  # noqa: PLC0415 - Windows only
    except ImportError:
        print("Native host registration is Windows-only.")
        return
    keys = [
        r"Software\Google\Chrome\NativeMessagingHosts",
        r"Software\Microsoft\Edge\NativeMessagingHosts",
        r"Software\Mozilla\NativeMessagingHosts",
    ]
    for base in keys:
        try:
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, base + "\\" + HOST) as key:
                winreg.SetValue(key, "", winreg.REG_SZ, MANIFEST_PATH)
            print("Registered:", base + "\\" + HOST)
        except OSError as exc:
            print("Could not register", base, "-", exc)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("extension_id",
                        help="32-character Chromium extension ID")
    parser.add_argument("--host-exe", default=None,
                        help="path to MyDMHost.exe (default: dist/MyDMHost.exe)")
    parser.add_argument("--no-firefox", action="store_true",
                        help="do not allow the Firefox add-on")
    args = parser.parse_args()
    extension_id = args.extension_id.strip()
    if len(extension_id) != 32 or any(c not in "abcdefghijklmnop"
                                      for c in extension_id.lower()):
        parser.error("Extension IDs are 32 characters using a-p only.")
    host_exe = host_executable(args.host_exe)
    if not os.path.isfile(host_exe):
        parser.error(f"Native host executable not found: {host_exe}")
    write_manifest(extension_id, host_exe, firefox=not args.no_firefox)
    register()
    print("\nRestart Edge/Chrome, then reload the extension.")


if __name__ == "__main__":
    main()
