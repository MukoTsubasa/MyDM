"""Match extension captures to a single user-requested link refresh."""

from __future__ import annotations

import queue
import threading
from urllib.parse import urlsplit, urlunsplit


def _page_key(url: str) -> str:
    try:
        parts = urlsplit(url or "")
        if parts.scheme not in ("http", "https") or not parts.netloc:
            return ""
        return urlunsplit((parts.scheme.lower(), parts.netloc.lower(),
                           parts.path.rstrip("/"), parts.query, ""))
    except ValueError:
        return ""


class RefreshWait:
    def __init__(self, task):
        self.task = task
        self.offers: queue.Queue[tuple[dict, bool]] = queue.Queue()
        self._lock = threading.Lock()
        self.active = True

    def claim(self, capture: dict, manual: bool = False) -> bool:
        """Only captures from the original page can attach to this download."""
        with self._lock:
            page = _page_key(self.task.source_url)
            if not self.active or not page or not any(
                    _page_key(capture.get(key, "")) == page
                    for key in ("tabUrl", "sourceUrl", "referer")):
                return False
            self.offers.put((capture, manual))
            return True

    def exact(self, capture: dict) -> bool:
        name = (capture.get("filename") or "").casefold()
        expected = (self.task.filename or "").casefold()
        size = capture.get("fileSize")
        old_size = getattr(self.task, "total_size", 0) or 0
        return bool(name and expected and name == expected and old_size and
                    size is not None and int(size) == old_size)

    def stop(self) -> list[tuple[dict, bool]]:
        with self._lock:
            self.active = False
            result = []
            while not self.offers.empty():
                result.append(self.offers.get_nowait())
            return result
