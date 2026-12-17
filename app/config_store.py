"""Validated, atomic persistence for MyDM's user-interface preferences.

Queue definitions and download membership live in SQLite (see
:mod:`core.state`).  This file intentionally contains only preferences that
describe the application shell: Options values, column layout, toolbar layout,
window geometry, sort order, and category metadata.  Keeping the two stores
separate means a damaged UI config never makes resumable downloads disappear.
"""

from __future__ import annotations

import copy
import json
import os
import shutil
import tempfile
import threading
import time
from typing import Any


DEFAULTS: dict[str, Any] = {
    "schema_version": 1,
    "download_dir": "",
    "threads": 8,
    "max_concurrent": 3,
    "port": 20260,
    "global_speed": 0,
    "temp_dir": "",
    "show_completion_notification": True,
    "show_file_info": True,
    "progress_view": "normal",
    "show_queue_panel": False,
    "clipboard_monitor": True,
    "launch_on_startup": False,
    "force_key": "ctrl",
    "prevent_key": "alt",
    "allowed_extensions": "",
    "blocked_sites": "",
    "blocked_urls": "",
    "host_threads": {},
    "remember_category": True,
    "server_file_date": False,
    "ignore_last_modified": False,
    "manual_user_agent": "",
    "proxy_url": "",
    "proxy_bypass": "",
    "site_logins": [],
    "sounds": {},
    "queues": {},
    "categories": {},
    "sort_column": "added",
    "sort_ascending": True,
    "show_categories": True,
    "theme": "dark",
    "column_order": [],
    "column_visible": [],
    "column_widths": {},
    "pinned_name_width": 210,
    "pinned_desc_width": 180,
    "toolbar_scale": 1.0,
    "toolbar_buttons": [],
    "toolbar_order": [],
    "show_details": False,
    "window_geometry": "",
    "selected_queue": "Default",
    "speed_limiter_on": False,
    "show_drop_target": False,
    "double_click_action": "properties",
    "update_feed": "",
    "update_channel": "beta",
    "auto_check_updates": False,
    "last_update_check": 0.0,
    "skipped_version": "",
}


class ConfigError(RuntimeError):
    """Raised when a configuration file exists but cannot be used safely."""


def _merge_defaults(defaults: dict, loaded: dict) -> dict:
    merged = copy.deepcopy(defaults)
    for key, value in loaded.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _merge_defaults(merged[key], value)
        else:
            merged[key] = value
    return merged


def _as_int(value, fallback: int, minimum: int, maximum: int) -> int:
    try:
        return max(minimum, min(maximum, int(value)))
    except (TypeError, ValueError):
        return fallback


def validate(config: dict) -> dict:
    """Return a copy with every value constrained to a usable shape.

    Unknown keys are retained: they may have been written by a newer build or
    by a user who is hand-editing the file.  Known keys get stable types so a
    malformed value cannot take down startup.
    """
    result = copy.deepcopy(config)
    result["threads"] = _as_int(result.get("threads"), 8, 1, 32)
    result["max_concurrent"] = _as_int(result.get("max_concurrent"), 3, 1, 16)
    result["port"] = _as_int(result.get("port"), 20260, 1, 65535)
    try:
        result["global_speed"] = max(0.0, float(result.get("global_speed") or 0))
    except (TypeError, ValueError):
        result["global_speed"] = 0.0
    for key in ("show_categories", "show_completion_notification", "show_file_info",
                "show_queue_panel", "remember_category", "server_file_date",
                "ignore_last_modified", "sort_ascending", "speed_limiter_on",
                "auto_check_updates"):
        result[key] = bool(result.get(key, DEFAULTS.get(key, False)))
    if result.get("progress_view") not in ("normal", "minimized", "none"):
        result["progress_view"] = "normal"
    if result.get("theme") not in ("dark", "light"):
        result["theme"] = "dark"
    for key in ("host_threads", "sounds", "categories", "column_widths"):
        if not isinstance(result.get(key), dict):
            result[key] = {}
    for key in ("site_logins", "toolbar_buttons", "toolbar_order",
                "column_order", "column_visible"):
        if not isinstance(result.get(key), list):
            result[key] = list(DEFAULTS.get(key, []))
    try:
        result["toolbar_scale"] = min(2.0, max(0.5, float(result.get("toolbar_scale") or 1)))
    except (TypeError, ValueError):
        result["toolbar_scale"] = 1.0
    for key, default in (("pinned_name_width", 210), ("pinned_desc_width", 180)):
        result[key] = _as_int(result.get(key), default, 80, 1200)
    if not isinstance(result.get("queues"), dict):
        result["queues"] = {}
    result["queues"] = {
        str(name): _as_int(limit, 1, 1, 16)
        for name, limit in result["queues"].items() if str(name).strip()
    }
    if not isinstance(result.get("window_geometry"), str):
        result["window_geometry"] = ""
    return result


class ConfigStore:
    """Load and save ``config.json`` without ever truncating a good file."""

    _write_lock = threading.RLock()

    def __init__(self, path: str, defaults: dict | None = None):
        self.path = path
        self.defaults = _merge_defaults(DEFAULTS, defaults or {})
        self.last_error = ""

    def load(self, *, strict: bool = False) -> dict:
        merged = copy.deepcopy(self.defaults)
        if not os.path.isfile(self.path):
            return merged
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                loaded = json.load(fh)
            if not isinstance(loaded, dict):
                raise ValueError("the root JSON value is not an object")
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            self.last_error = str(exc)
            self._backup_broken_file()
            if strict:
                raise ConfigError(str(exc)) from exc
            return merged
        return validate(_merge_defaults(merged, loaded))

    def _backup_broken_file(self) -> None:
        try:
            stamp = time.strftime("%Y%m%d-%H%M%S")
            shutil.copy2(self.path, f"{self.path}.corrupt-{stamp}")
        except OSError:
            pass

    def save(self, config: dict, *, strict: bool = False) -> bool:
        """Atomically replace the file, flushing data before the rename."""
        directory = os.path.dirname(os.path.abspath(self.path))
        payload = validate(config)
        temporary = None
        with self._write_lock:
            try:
                os.makedirs(directory, exist_ok=True)
                descriptor, temporary = tempfile.mkstemp(
                    prefix=".config-", suffix=".tmp", dir=directory
                )
                with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as fh:
                    json.dump(payload, fh, indent=2, ensure_ascii=False)
                    fh.write("\n")
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(temporary, self.path)
                self.last_error = ""
                return True
            except OSError as exc:
                self.last_error = str(exc)
                if strict:
                    raise ConfigError(str(exc)) from exc
                return False
            finally:
                if temporary and os.path.exists(temporary):
                    try:
                        os.remove(temporary)
                    except OSError:
                        pass
