"""Browser-capture policy: file types, excluded sites and URL exceptions."""

from __future__ import annotations

import fnmatch
import os
from urllib.parse import urlsplit

DEFAULT_EXTENSIONS = (
    "3gp 7z aac avi bz2 csv doc docx epub flac flv gif gz iso jpeg jpg m4a "
    "m4v mkv mov mp3 mp4 mpd mpeg mpg m3u8 ogg opus pdf png rar rtf tar tiff "
    "ts txt webm webp wmv xls xlsx xz zip"
)


def _tokens(value: str | list | tuple | set | None) -> list[str]:
    if isinstance(value, str):
        parts = value.replace(",", " ").replace("\n", " ").split()
    elif value:
        parts = [str(item) for item in value]
    else:
        parts = []
    return [part.strip().lower().lstrip(".") for part in parts if part.strip()]


def allowed(config: dict, url: str, filename: str = "") -> tuple[bool, str]:
    """Return ``(allowed, reason)`` for a browser-captured download."""
    if not str(url).lower().startswith(("http://", "https://")):
        return False, "Only HTTP(S) URLs are supported."
    host = (urlsplit(url).hostname or "").lower()
    for pattern in _tokens(config.get("blocked_sites")):
        if fnmatch.fnmatch(host, pattern):
            return False, f"Downloads from {host} are excluded."
    for pattern in _tokens(config.get("blocked_urls")):
        if fnmatch.fnmatch(url, pattern):
            return False, "This URL is on the exception list."
    extensions = _tokens(config.get("allowed_extensions"))
    if extensions:
        name = os.path.basename(filename or urlsplit(url).path).lower()
        ext = name.rsplit(".", 1)[-1] if "." in name else ""
        if ext and ext not in extensions:
            return False, f".{ext} files are not in the capture list."
    return True, ""


def threads_for_host(config: dict, url: str, default: int) -> int:
    """Per-host connection limit (IDM Connection-tab exceptions)."""
    host = (urlsplit(url).hostname or "").lower()
    for name, limit in (config.get("host_threads") or {}).items():
        pattern = str(name).strip().lower()
        if fnmatch.fnmatch(host, pattern):
            try:
                return max(1, min(32, int(limit)))
            except (TypeError, ValueError):
                return default
    return default
