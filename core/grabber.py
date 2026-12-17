"""General page-link discovery for the site grabber.

This is deliberately separate from :mod:`core.linkrefresh`, which finds media
URLs for expired-link recovery.  The grabber needs to see *every* downloadable
link on a page (archives, documents, images, video, ...), not just media, and
it must never follow arbitrary links without an explicit page-depth limit.
"""

from __future__ import annotations

import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
MAX_PAGE_BYTES = 2 * 1024 * 1024
MAX_PROJECT_PAGES = 200
MAX_PROJECT_FILES = 5000
MEDIA_EXT = {
    "mp4", "webm", "mkv", "m3u8", "mpd", "mp3", "m4a", "aac", "flac",
    "avi", "mov", "wmv", "flv", "ts", "ogg", "opus",
}
PAGE_EXT = {"", "html", "htm", "shtml", "php", "asp", "aspx", "jsp"}


def _extension(url: str) -> str:
    path = urllib.parse.urlsplit(url).path
    name = os.path.basename(path)
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


def _is_public_http(url: str) -> bool:
    parts = urllib.parse.urlsplit(url)
    if parts.scheme.lower() not in ("http", "https"):
        return False
    host = (parts.hostname or "").lower()
    return bool(host) and host not in ("localhost", "127.0.0.1", "::1")


class _LinkParser(HTMLParser):
    def __init__(self, base_url: str):
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.files: list[dict] = []
        self.pages: list[str] = []
        self._seen_files: set[str] = set()
        self._seen_pages: set[str] = set()
        self._anchor_url: str | None = None
        self._anchor_text: list[str] = []

    def _absolute(self, value: str) -> str:
        value = value.strip()
        if not value or value.startswith(("#", "javascript:", "mailto:", "data:")):
            return ""
        return urllib.parse.urljoin(self.base_url, value).split("#", 1)[0]

    def _add(self, url: str, title: str = "") -> None:
        if not _is_public_http(url):
            return
        ext = _extension(url)
        if ext in PAGE_EXT:
            if url not in self._seen_pages:
                self._seen_pages.add(url)
                self.pages.append(url)
            return
        if url not in self._seen_files:
            self._seen_files.add(url)
            self.files.append({
                "url": url, "title": title.strip()[:200], "ext": ext,
                "source_page": self.base_url, "selected": False,
                "status": "discovered",
            })

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "a":
            self._anchor_url = self._absolute(values.get("href", ""))
            self._anchor_text = []
        for name in ("href", "src", "poster", "data"):
            url = self._absolute(values.get(name, ""))
            if url:
                self._add(url)
        for part in (values.get("srcset") or "").split(","):
            url = self._absolute(part.strip().split()[0] if part.strip() else "")
            if url:
                self._add(url)

    def handle_data(self, data):
        if self._anchor_url is not None:
            self._anchor_text.append(data)

    def handle_endtag(self, tag):
        if tag == "a":
            title = "".join(self._anchor_text).strip()[:200]
            if title and self._anchor_url:
                for item in self.files:
                    if item["url"] == self._anchor_url and not item.get("title"):
                        item["title"] = title
            self._anchor_url = None
            self._anchor_text = []


def discover_page_links(html: str, base_url: str) -> tuple[list[dict], list[str]]:
    """Return ``(files, child_pages)`` found on one HTML page."""
    parser = _LinkParser(base_url)
    parser.feed(html)
    return parser.files, parser.pages


def category_for(url: str, filename: str = "") -> str:
    """Infer a MyDM category from a URL or filename extension."""
    ext = _extension(filename or url)
    groups = {
        "Music": {"mp3", "m4a", "aac", "flac", "ogg", "opus", "wma"},
        "Video": (MEDIA_EXT - {"mp3", "m4a", "aac", "flac", "ogg", "opus"}) |
                 {"mpeg", "mpg", "m4v", "webm", "mkv"},
        "Compressed": {"zip", "rar", "7z", "gz", "bz2", "xz", "tar", "iso"},
        "Programs": {"exe", "msi", "appx", "msix", "apk", "deb", "rpm"},
        "Documents": {"pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "txt", "rtf", "epub", "csv"},
        "Images": {"jpg", "jpeg", "png", "gif", "webp", "bmp", "tiff", "svg"},
    }
    for name, extensions in groups.items():
        if ext in extensions:
            return name
    return "General"


def fetch_html(url: str, timeout: float = 15.0) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": DEFAULT_UA})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read(MAX_PAGE_BYTES).decode("utf-8", "replace")


class GrabberScanner(threading.Thread):
    """Bounded background scanner for one or more pages of a project."""

    def __init__(self, settings: dict, on_event):
        super().__init__(daemon=True, name="mydm-grabber")
        self.settings = dict(settings)
        self.on_event = on_event
        self._cancel = threading.Event()
        self.files: list[dict] = []
        self.visited: list[str] = []

    def cancel(self) -> None:
        self._cancel.set()

    def run(self) -> None:
        start_url = str(self.settings.get("url", "")).strip()
        depth = max(0, min(2, int(self.settings.get("depth", 0) or 0)))
        max_files = max(1, min(MAX_PROJECT_FILES, int(self.settings.get("max_files", 200) or 200)))
        allowed = {item.lower().lstrip(".") for item in
                   str(self.settings.get("allowed_extensions", "")).replace(",", " ").split()}
        site = urllib.parse.urlsplit(start_url).netloc.lower()
        queue: list[tuple[str, int]] = [(start_url, 0)]
        seen_pages: set[str] = set()
        seen_files: set[str] = set()
        started = time.monotonic()
        try:
            while queue and not self._cancel.is_set():
                url, level = queue.pop(0)
                if url in seen_pages or len(seen_pages) >= MAX_PROJECT_PAGES:
                    continue
                if time.monotonic() - started > 120:
                    self.on_event("error", "Scan time limit reached.")
                    return
                seen_pages.add(url)
                self.visited.append(url)
                self.on_event("page", url)
                try:
                    html = fetch_html(url)
                except (urllib.error.URLError, OSError, ValueError) as exc:
                    self.on_event("page_error", f"{url}: {exc}")
                    continue
                files, pages = discover_page_links(html, url)
                for item in files:
                    ext = item["ext"]
                    if allowed and ext and ext not in allowed:
                        continue
                    if item["url"] in seen_files:
                        continue
                    seen_files.add(item["url"])
                    item["category"] = category_for(item["url"], item["title"])
                    self.files.append(item)
                    self.on_event("file", item)
                    if len(self.files) >= max_files:
                        break
                if len(self.files) >= max_files:
                    break
                if level < depth:
                    for page in pages:
                        target = urllib.parse.urlsplit(page).netloc.lower()
                        same_site = not site or target == site
                        if same_site and page not in seen_pages:
                            queue.append((page, level + 1))
            self.on_event("done", {"files": self.files, "visited": self.visited})
        except Exception as exc:  # noqa: BLE001 - never kill the GUI thread
            self.on_event("error", str(exc))
