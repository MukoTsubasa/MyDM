"""Build version and frozen-path helpers for MyDM.

This module is intentionally small and import-safe: it is used by the GUI,
by the update checker, and by the build scripts.  Runtime code must not depend
on a Python installation, so everything here uses only the standard library.
"""

from __future__ import annotations

import json
import os
import sys
import time

APP_VERSION = "1.0.2"
CHANNEL = "beta"

IS_FROZEN = bool(getattr(sys, "frozen", False))
LOCAL_DATA = os.environ.get(
    "LOCALAPPDATA", os.path.join(os.path.expanduser("~"), "AppData", "Local"))
APP_DATA = os.path.join(
    os.environ.get("APPDATA", os.path.join(os.path.expanduser("~"), "AppData", "Roaming")),
    "MyDM")

# Installed root is the directory containing the running executable.  In a
# source checkout it is the project root.
APP_DIR = (os.path.dirname(os.path.abspath(sys.executable)) if IS_FROZEN
           else os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

UPDATER_DIR = os.path.join(LOCAL_DATA, "MyDM", "updater")
UPDATER_EXE = os.path.join(UPDATER_DIR, "MyDMUpdater.exe")
RELEASES_DIR = os.path.join(LOCAL_DATA, "MyDM", "releases")
LATEST_PATH = os.path.join(RELEASES_DIR, "latest.json")
UPDATES_DIR = os.path.join(LOCAL_DATA, "MyDM", "updates")
BACKUPS_DIR = os.path.join(LOCAL_DATA, "MyDM", "backups")
UPDATE_LOG = os.path.join(LOCAL_DATA, "MyDM", "update.log")
START_MARKER = os.path.join(APP_DATA, "last-start.json")


def parse_version(value: str) -> tuple[int, ...]:
    """Return a comparable tuple for a numeric dotted version string."""
    parts = []
    for piece in str(value).strip().split(".")[:3]:
        try:
            parts.append(int(piece))
        except ValueError:
            parts.append(0)
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts)


def is_newer(candidate: str, current: str) -> bool:
    return parse_version(candidate) > parse_version(current)


def resource_path(relative: str) -> str:
    """Resolve a bundled data file in both source and frozen builds."""
    base = getattr(sys, "_MEIPASS", None)
    if not base:
        base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, relative)


def write_start_marker(version: str = APP_VERSION) -> None:
    """Write the health marker used by the updater after a restart."""
    try:
        os.makedirs(APP_DATA, exist_ok=True)
        payload = {"version": version, "pid": os.getpid(), "at": time.time()}
        temporary = START_MARKER + ".tmp"
        with open(temporary, "w", encoding="utf-8") as output:
            json.dump(payload, output)
        os.replace(temporary, START_MARKER)
    except OSError:
        pass


def read_start_marker() -> dict:
    try:
        with open(START_MARKER, encoding="utf-8") as source:
            data = json.load(source)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}
