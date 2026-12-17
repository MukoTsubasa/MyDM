"""Ordered category rules that route completed files into folders."""

from __future__ import annotations

import os
import re
from urllib.parse import urlparse

DEFAULT_RULES = [
    {"name": "Video", "folder": "Video",
     "extensions": "mp4 mkv webm avi mov flv wmv m4v ts m3u8 mpd"},
    {"name": "Music", "folder": "Music",
     "extensions": "mp3 flac wav ogg m4a aac opus"},
    {"name": "Archives", "folder": "Compressed",
     "extensions": "zip rar 7z tar gz bz2 xz zst iso"},
    {"name": "Programs", "folder": "Programs",
     "extensions": "exe msi apk deb rpm dmg appimage"},
    {"name": "Documents", "folder": "Documents",
     "extensions": "pdf doc docx xls xlsx ppt pptx csv txt odt rtf epub"},
    {"name": "Images", "folder": "Images",
     "extensions": "jpg jpeg png gif webp bmp svg tiff"},
]


class CategoryRouter:
    def __init__(self, base_dir: str, rules: list[dict] | None = None):
        self.base_dir = base_dir
        self.rules = rules if rules is not None else DEFAULT_RULES

    def route(self, filename: str, url: str = "", content_type: str = "",
              size: int = 0) -> tuple[str, str | None]:
        """Return ``(category_name, destination_folder)`` for a completed file."""
        ext = os.path.splitext(filename)[1].lower().lstrip(".")
        mime = (content_type or "").split(";", 1)[0].strip().lower()
        try:
            host = (urlparse(url).hostname or "").lower()
        except Exception:
            host = ""
        for rule in self.rules:
            if not _matches(rule, ext, mime, host, size):
                continue
            name = rule.get("name", "General")
            folder = rule.get("folder")
            if not folder:
                return name, None
            folder = folder.replace("{category}", name)
            if not os.path.isabs(folder):
                folder = os.path.join(self.base_dir, folder)
            return name, folder
        return "General", None


def _matches(rule: dict, ext: str, mime: str, host: str, size: int) -> bool:
    # A category without matching criteria is available for manual selection,
    # but must not capture every download during automatic routing.
    if not any(rule.get(key) for key in
               ("extensions", "mime", "domains", "min_size", "max_size")):
        return False
    extensions = rule.get("extensions")
    if extensions:
        allowed = {e.lower().lstrip(".") for e in str(extensions).split()}
        if ext not in allowed:
            return False
    mimes = rule.get("mime")
    if mimes:
        patterns = str(mimes).split()
        if not any(mime.startswith(p.rstrip("*")) for p in patterns):
            return False
    domains = rule.get("domains")
    if domains:
        patterns = str(domains).split()
        if not any(host == p or host.endswith("." + p.lstrip("*.")) for p in patterns):
            return False
    minimum = rule.get("min_size")
    if minimum and size < int(minimum):
        return False
    maximum = rule.get("max_size")
    if maximum and size > int(maximum):
        return False
    return True
