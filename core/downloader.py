"""Multithreaded, resumable, persistent HTTP download engine.

Implements blueprint sections 1.1, 1.2, 2.1, 3 and 4.4:

  * capability probe (HEAD/Range) with 206/200 validation
  * byte-range slices across a worker pool with **dynamic midpoint splitting**
  * SQLite-backed job/segment state with crash recovery
  * ETag / Last-Modified validator awareness
  * token-bucket rate limiting, category routing, queues and scheduling
  * graceful handling of 416, signed-URL refresh, disk-space checks
"""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import os
import queue
import random
import re
import shutil
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field
from datetime import time as clock_time
from email.utils import parsedate_to_datetime

from .categories import CategoryRouter
from .credentials import find_login
from .linkrefresh import decode_token, discover_links, fetch_page, fingerprint, rank_links
from .media import is_manifest_url
from .policy import threads_for_host
from .ratelimit import RateLimiter
from .state import StateStore, decode_headers, encode_headers
from .utils import (
    cleanup_metadata_sidecars,
    filename_from_url,
    format_size,
    now,
    normalize_headers,
    resolve_filename,
    unique_path,
)

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
CHUNK = 128 * 1024   # bounded in-flight read so pause never waits on a huge block
PROBE_LEN = 64 * 1024       # enough to sniff the file without delaying the worker pool
PROBE_TIMEOUT = 20
READ_TIMEOUT = 40
MIN_SPLIT_BYTES = 256 * 1024   # XDM-style: small tails can be split/raced instead of stalling
MIN_INITIAL_SEGMENT = 2 * 1024 * 1024
MAX_SEGMENTS = 64
PERSIST_INTERVAL = 1024 * 1024
MAX_ATTEMPTS = 6

# Common two-label public suffixes; used when deriving a parent-site Referer
# from a CDN subdomain such as vcdn.porndd.com.
_TWO_LABEL_SUFFIXES = {
    "co.uk", "org.uk", "ac.uk", "com.au", "net.au", "org.au",
    "co.nz", "co.jp", "co.kr", "com.br", "com.cn", "com.mx",
}


def dt_time_from_text(value: str) -> clock_time:
    """Parse the ``HH:MM`` values stored by the Scheduler dialog."""
    text = str(value or "").strip()
    parts = text.split(":")
    if len(parts) not in (2, 3):
        raise ValueError(f"invalid time: {value!r}")
    try:
        hour, minute = int(parts[0]), int(parts[1])
        second = int(parts[2]) if len(parts) == 3 else 0
        return clock_time(max(0, min(23, hour)), max(0, min(59, minute)),
                          max(0, min(59, second)))
    except ValueError as exc:
        raise ValueError(f"invalid time: {value!r}") from exc


@dataclass
class Segment:
    index: int
    start: int
    end: int                     # inclusive
    current: int = 0             # next byte to request
    downloaded: int = 0          # bytes written this run
    status: str = "pending"      # pending | active | done | error
    error: str = ""
    error_code: str = ""
    retries: int = 0
    worker_id: str = ""
    next_persist: int = PERSIST_INTERVAL

    def __post_init__(self):
        if not self.current:
            self.current = self.start

    @property
    def remaining(self) -> int:
        return max(0, self.end - self.current + 1)

    @property
    def length(self) -> int:
        return self.end - self.start + 1

    def to_dict(self) -> dict:
        return {
            "index": self.index, "start": self.start, "end": self.end,
            "current": self.current, "downloaded": self.downloaded,
            "status": self.status, "error": self.error,
            "error_code": self.error_code, "retries": self.retries,
        }


@dataclass
class Probe:
    size: int
    ranges: bool
    etag: str = ""
    last_modified: str = ""
    final_url: str = ""
    content_type: str = ""
    content_disposition: str = ""
    head_bytes: bytes = b""      # first PROBE_LEN bytes, already downloaded


class DownloadTask:
    """A single file download with dynamically managed byte-range segments."""

    def __init__(
        self,
        url: str,
        dest_dir: str,
        filename: str | None = None,
        threads: int = 8,
        headers: dict | None = None,
        on_update=None,
        on_transition=None,
        *,
        store: StateStore | None = None,
        rate_limiter: RateLimiter | None = None,
        category_router: CategoryRouter | None = None,
        queue_name: str = "Default",
        queue_id: int | None = None,
        queue_position: int | None = None,
        speed_limit: float = 0.0,
        scheduled_start: float | None = None,
        scheduled_end: float | None = None,
        category: str = "General",
        checksum: dict | None = None,
        recover: dict | None = None,
        media: bool = False,
        source_url: str | None = None,
        description: str = "",
        capture_id: str = "",
        temp_dir: str | None = None,
        site_logins: list | None = None,
        host_threads: dict | None = None,
        ignore_last_modified: bool = False,
        use_server_date: bool = False,
    ):
        self.id = uuid.uuid4().hex
        self.url = url
        self.dest_dir = dest_dir
        self.temp_dir = temp_dir or os.path.join(dest_dir, ".mydm-parts")
        self.requested_filename = filename
        self.filename = filename or "download"
        self.thread_count = max(1, min(32, int(threads or 8)))
        self.headers = normalize_headers(headers)
        self.headers.setdefault("User-Agent", DEFAULT_UA)
        self.on_update = on_update
        self.on_transition = on_transition
        self.store = store
        self.rate_limiter = rate_limiter or RateLimiter()
        self.category_router = category_router
        self.queue_name = queue_name
        self.queue_id = queue_id
        self.queue_position = queue_position
        self.last_attempt_at: float | None = None
        self.speed_limit = float(speed_limit or 0)
        self.scheduled_start = scheduled_start
        self.scheduled_end = scheduled_end
        self.category = category
        self.checksum = checksum or {}
        self.checksum_result = ""
        self.media = media
        self.source_url = source_url or ""
        self.description = description or ""
        self.capture_id = str(capture_id or "")
        self.site_logins = site_logins or []
        self.host_threads = host_threads or {}
        self.ignore_last_modified = bool(ignore_last_modified)
        self.use_server_date = bool(use_server_date)
        self._refresh_attempted = False
        self._resume_at = 0.0
        self._last_data_at = 0.0
        self._speed_ema = 0.0
        self._segments_dirty = False
        self._last_seg_checkpoint = 0.0

        self.total_size: int = 0
        self.support_range: bool = False
        self.final_url: str = ""
        self.content_type: str = ""
        self.etag: str = ""
        self.last_modified: str = ""
        self.segments: list[Segment] = []
        self.status: str = "queued"
        self.error: str = ""
        self.speed: float = 0.0
        self.started_at: float | None = None
        self.completed_at: float | None = None
        self.final_path: str = ""
        self.created_at = now()

        self._paused = threading.Event()
        self._cancel = threading.Event()
        self._halt = threading.Event()
        self._running = threading.Event()
        self._done = threading.Event()
        self._range_ignored = threading.Event()
        self._seg_lock = threading.RLock()
        self._work: queue.Queue[Segment | None] = queue.Queue()
        self._active_count = 0
        self._workers: list[threading.Thread] = []
        self._resize_workers = False
        self._controller: threading.Thread | None = None
        self._monitor: threading.Thread | None = None
        self._speed_bytes = 0
        self._speed_lock = threading.Lock()
        self._last_notify = 0.0
        self._part_path = ""
        self._seg_dir = ""          # per-segment chunk files live here
        self._recover = recover
        self.error_code: str = ""
        self.retry_count: int = int((recover or {}).get("retry_count", 0) or 0)
        self._responses: set = set()
        self._response_lock = threading.Lock()
        self._persist_lock = threading.Lock()
        self._job_exists = bool(recover)
        self._removed = False
        self._keep_files_on_remove = False

    # ------------------------------------------------------------------ #
    # progress
    # ------------------------------------------------------------------ #
    @property
    def downloaded(self) -> int:
        return sum(max(0, s.current - s.start) for s in self.segments)

    @property
    def progress(self) -> float:
        if self.status == "completed":
            return 1.0
        if not self.total_size:
            return 0.0
        return min(1.0, sum(s.current - s.start for s in self.segments) / self.total_size)

    @property
    def eta(self) -> float:
        if not self.speed or not self.total_size:
            return float("inf")
        return max(0.0, (self.total_size - self.downloaded) / self.speed)

    def to_dict(self, *, segments: bool = True) -> dict:
        data = {
            "id": self.id, "url": self.url, "source_url": self.source_url,
            "description": self.description,
            "filename": self.filename,
            "path": self.final_path, "size": self.total_size,
            "downloaded": self.total_size if self.status == "completed" else self.downloaded,
            "progress": round(self.progress, 4),
            "speed": round(self.speed, 1), "eta": self.eta,
            "threads": self.thread_count, "ranges": self.support_range,
            "status": self.status, "error": self.error,
            "error_code": self.error_code,
            "started_at": self.started_at, "created_at": self.created_at,
            "queue": self.queue_name, "queue_id": self.queue_id,
            "queue_position": self.queue_position,
            "last_attempt_at": self.last_attempt_at,
            "category": self.category, "speed_limit": self.speed_limit,
            "etag": self.etag, "last_modified": self.last_modified,
            "referer": next((value for key, value in self.headers.items()
                             if key.lower() == "referer"), ""),
            "checksum_result": self.checksum_result,
        }
        if segments:
            data["segments"] = [s.to_dict() for s in self.segments]
        return data

    # ------------------------------------------------------------------ #
    # HTTP helpers
    # ------------------------------------------------------------------ #
    def _request(self, range_header: str | None = None,
                 *, if_range: bool = True) -> urllib.request.Request:
        headers = dict(self.headers)
        # Ranges apply to encoded bytes; ask for the raw representation.
        headers.setdefault("Accept-Encoding", "identity")
        if not any(key.lower() == "authorization" for key in headers):
            login = find_login(self.site_logins, self.url)
            if login:
                token = base64.b64encode(
                    f"{login[0]}:{login[1]}".encode("utf-8")).decode("ascii")
                headers["Authorization"] = "Basic " + token
        if range_header:
            headers["Range"] = range_header
            # XDM-style If-Range: if the file changed, the server replies with
            # the whole new representation (200) rather than a stale slice.
            validator = self.etag if not self.etag.startswith("W/") else self.last_modified
            if validator and if_range:
                headers["If-Range"] = validator
        return urllib.request.Request(self.url, headers=headers)

    def _ensure_referer(self) -> None:
        """Supply a parent-site Referer for CDN subdomains (hotlink protection).

        Many CDNs deny a direct request with 403 ``X-Edge-Auth-Status: denied``
        unless the Referer points at the site that issued the link.  When the
        browser extension captured the download it already supplied the real
        referer; for URLs added directly we derive ``https://<site>/`` from a
        subdomain such as ``vcdn.porndd.com``.
        """
        if any(key.lower() == "referer" for key in self.headers):
            return
        host = (urllib.parse.urlsplit(self.url).hostname or "").lower()
        try:
            ipaddress.ip_address(host)   # never derive a Referer for an IP host
            return
        except ValueError:
            pass
        labels = [part for part in host.split(".") if part]
        if len(labels) < 3:
            return
        suffix2 = ".".join(labels[-2:])
        count = 3 if suffix2 in _TWO_LABEL_SUFFIXES else 2
        site = ".".join(labels[-count:])
        self.headers["Referer"] = f"https://{site}/"

    def _probe(self, read_body: bool = True) -> Probe:
        """Fetch a small head sample without blocking on an entire large file."""
        last_error: Exception | None = None
        for use_range in (True, False):
            if (self._paused.is_set() or self._cancel.is_set()) and \
                    not self._wait_running():
                raise InterruptedError("download canceled during probe")
            try:
                request = self._request(
                    f"bytes=0-{PROBE_LEN - 1}" if use_range else None,
                    if_range=False)
                with urllib.request.urlopen(request, timeout=PROBE_TIMEOUT) as response:
                    with self._response_lock:
                        self._responses.add(response)
                    try:
                        headers = response.headers
                        info = Probe(
                            size=0, ranges=False,
                            etag=headers.get("ETag", ""),
                            last_modified=headers.get("Last-Modified", ""),
                            final_url=response.geturl(),
                            content_type=headers.get("Content-Type", ""),
                            content_disposition=headers.get("Content-Disposition", ""),
                        )
                        content_range = headers.get("Content-Range", "")
                        status = getattr(response, "status", 200)
                        if use_range and status == 206 and "/" in content_range:
                            total = int(content_range.rsplit("/", 1)[-1])
                            if total > 0:
                                info.size, info.ranges = total, True
                        else:
                            length = headers.get("Content-Length", "")
                            info.size = int(length) if length.isdigit() else 0
                        read = getattr(response, "read1", response.read)
                        info.head_bytes = read(PROBE_LEN if read_body else 1)
                        return info
                    finally:
                        with self._response_lock:
                            self._responses.discard(response)
            except urllib.error.HTTPError as exc:
                last_error = exc
                exc.close()
                if exc.code in (404, 403, 410):
                    raise
                if use_range:
                    continue
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                if use_range:
                    continue
        raise last_error or RuntimeError("could not probe URL")

    # ------------------------------------------------------------------ #
    # persistence helpers
    # ------------------------------------------------------------------ #
    def _persist_job(self, **extra) -> None:
        if not self.store:
            return
        with self._persist_lock:
            if not self._removed:
                self._write_job(**extra)

    def _write_job(self, **extra) -> None:
        fields = {
            "url": self.url, "effective_url": self.final_url,
            "source_url": self.source_url, "filename": self.filename, "dest_dir": self.dest_dir,
            "temp_path": self._part_path, "final_path": self.final_path,
            "chunk_dir": self._seg_dir,
            "description": self.description,
            "category": self.category,
            "queue_name": self.queue_name, "queue_id": self.queue_id,
            "queue_position": self.queue_position, "status": self.status,
            "scheduled_start": self.scheduled_start,
            "scheduled_end": self.scheduled_end,
            "last_attempt_at": self.last_attempt_at,
            "total_size": self.total_size,
            "supports_ranges": int(self.support_range),
            "etag": self.etag, "last_modified": self.last_modified,
            "headers_json": encode_headers(self.headers),
            "max_connections": self.thread_count,
            "bytes_downloaded": self.downloaded, "error_message": self.error,
            "error_code": self.error_code, "capture_id": self.capture_id,
            "retry_count": self.retry_count,
        }
        fields.update(extra)
        if self._job_exists:
            self.store.update_job(self.id, **fields)
        else:
            self.store.create_job({"id": self.id, **fields})
            self._job_exists = True

    def _persist_segments(self) -> None:
        if self.store:
            with self._persist_lock:
                if not self._removed:
                    self.store.replace_segments(
                        self.id, [s.to_dict() | {"current": s.current} for s in self.segments]
                    )

    # ------------------------------------------------------------------ #
    # notifications / speed
    # ------------------------------------------------------------------ #
    def _notify(self, force: bool = False) -> None:
        current = time.monotonic()
        if not force and current - self._last_notify < 0.2:
            return
        self._last_notify = current
        if self.on_update:
            try:
                self.on_update(self)
            except Exception:
                pass

    def _transition(self, status: str) -> None:
        if not self.on_transition:
            return
        try:
            self.on_transition(self, status)
        except Exception:
            pass

    def _record_speed(self, count: int) -> None:
        with self._speed_lock:
            self._speed_bytes += count

    def _monitor_loop(self) -> None:
        while not self._done.wait(0.5):
            with self._speed_lock:
                count = self._speed_bytes
                self._speed_bytes = 0
            if count > 0:
                instant = count / 0.5
                self.speed = 0.3 * instant + 0.7 * self._speed_ema
                self._speed_ema = self.speed
            else:
                # No bytes arrived: report zero so the UI holds its last value
                # instead of showing a decaying/ fluctuating estimate.
                self.speed = 0.0
            # Batch segment offsets off the hot read/write loop.
            if self._segments_dirty and \
                    time.time() - self._last_seg_checkpoint >= 2.0:
                self._persist_segments()
                self._segments_dirty = False
                self._last_seg_checkpoint = time.time()
            if not hasattr(self, "_last_job_checkpoint") or \
                    time.monotonic() - self._last_job_checkpoint >= 2.0:
                self._persist_job(status=self.status)
                self._last_job_checkpoint = time.monotonic()
            self._notify()

    # ------------------------------------------------------------------ #
    # preparation
    # ------------------------------------------------------------------ #
    def _segment_path(self, segment: Segment) -> str:
        """IDM-style: each connection owns a chunk file inside a temp folder."""
        return os.path.join(self._seg_dir, f"seg_{segment.index:05d}.part")

    def prepare(self) -> None:
        os.makedirs(self.dest_dir, exist_ok=True)
        self._ensure_referer()
        probe = self._probe()
        # If paused during metadata discovery, wait before choosing paths.
        # A Move/Rename during the pause must take effect on those paths.
        if self._paused.is_set() and not self._wait_running():
            raise InterruptedError("download canceled during probe")
        self.total_size = probe.size
        self.support_range = probe.ranges
        self.final_url = probe.final_url
        self.content_type = probe.content_type
        self.etag = probe.etag
        self.last_modified = probe.last_modified

        self.filename = resolve_filename(
            content_disposition=probe.content_disposition,
            final_url=probe.final_url,
            original_url=self.url,
            content_type=probe.content_type,
            preferred=self.requested_filename,
            first_bytes=probe.head_bytes,
        )

        # Validator awareness: if the upstream file changed while paused,
        # start cleanly instead of stitching two versions together.
        saved = self.store.get_job(self.id) if self.store else self._recover
        changed = False
        if saved:
            old_etag, old_lm = saved.get("etag"), saved.get("last_modified")
            if (old_etag and self.etag and old_etag != self.etag) or \
               (not self.ignore_last_modified and old_lm and self.last_modified and
                old_lm != self.last_modified):
                changed = True
            if saved.get("total_size") and self.total_size and \
               saved["total_size"] != self.total_size:
                changed = True
        if changed:
            old_part = saved.get("temp_path") if saved else None
            for path in (old_part,):
                try:
                    if path and os.path.exists(path):
                        os.remove(path)
                except Exception:
                    pass
            saved = None

        # Reuse persisted paths so recovered jobs continue the same file.
        saved_part = saved.get("temp_path") if saved else None
        if saved_part and saved_part.endswith(".part"):
            self.final_path = saved_part[:-5]
        else:
            self.final_path = unique_path(os.path.join(self.dest_dir, self.filename))
        self._part_path = self.final_path + ".part"      # merge target
        # Saved jobs keep their original chunk location, including legacy jobs
        # from before the separate temporary drive was configured.
        self._seg_dir = ((saved.get("chunk_dir") or
                          os.path.join(self.dest_dir, ".mydm-parts", self.id))
                         if saved and saved.get("temp_path")
                         else os.path.join(self.temp_dir, self.id))
        os.makedirs(self._seg_dir, exist_ok=True)

        self._ensure_space()

        # Restore segments from SQLite; the chunk file's size is the
        # authoritative progress record (crash-safe without fsync ordering).
        restored: list[Segment] = []
        if saved:
            try:
                rows = self.store.list_segments(self.id) if self.store else []
                for row in rows:
                    i = int(row["segment_index"])
                    start, end = int(row["start_byte"]), int(row["end_byte"])
                    current = max(start, min(int(row["current_byte"]), end + 1))
                    chunk = self._segment_path(Segment(i, start, end))
                    if os.path.exists(chunk):
                        current = min(start + os.path.getsize(chunk), end + 1)
                    else:
                        current = start
                    if current > end:
                        # Completed chunks are still needed when merging; do
                        # not drop them when rebuilding the segment list.
                        restored.append(Segment(i, start, end, current=end + 1,
                                                downloaded=end - start + 1,
                                                status="done"))
                        continue
                    restored.append(Segment(i, start, end, current=current,
                                            downloaded=current - start,
                                            status="pending"))
            except Exception:
                restored = []
        if not restored:
            end = self.total_size - 1 if self.total_size > 0 else None
            if self.total_size and self.support_range and self.thread_count > 1:
                count = min(self.thread_count,
                            max(1, self.total_size // MIN_INITIAL_SEGMENT))
                chunk = -(-self.total_size // count)
                restored = [
                    Segment(i, i * chunk, min((i + 1) * chunk - 1, self.total_size - 1))
                    for i in range(count)
                    if i * chunk < self.total_size
                ]
            else:
                restored = [Segment(0, 0, end if end is not None else 0)]
        elif self.support_range and self.total_size:
            # A saved chunk owns its downloaded prefix. Split only its
            # untouched suffix, so no existing chunk file needs rewriting.
            while len(restored) < min(self.thread_count, MAX_SEGMENTS):
                largest = max(restored, key=lambda segment: segment.remaining)
                if largest.remaining < 2:
                    break
                split_at = largest.current + largest.remaining // 2
                old_end = largest.end
                largest.end = split_at - 1
                restored.append(Segment(
                    max(segment.index for segment in restored) + 1,
                    split_at, old_end))
        fresh = not bool(saved and saved.get("temp_path"))
        if fresh:
            for entry in os.listdir(self._seg_dir):
                try:
                    os.remove(os.path.join(self._seg_dir, entry))
                except Exception:
                    pass
        self.segments = restored

        # Single-stream downloads have no known end; mark it open-ended.
        if not self.support_range:
            for segment in self.segments:
                segment.end = max(segment.start, self.total_size - 1) if self.total_size else segment.start

        # A non-range stream must be replayed from byte zero on retry/resume.
        if probe.head_bytes and fresh and self.segments and self.support_range:
            head = probe.head_bytes[:self.total_size] if self.total_size else probe.head_bytes
            if head:
                first = self.segments[0]
                claimed = min(len(head), first.end - first.start + 1)
                with open(self._segment_path(first), "wb") as fh:
                    fh.write(head[:claimed])
                first.current = first.start + claimed
                first.downloaded = claimed
                self._record_speed(claimed)

        if self.speed_limit > 0:
            self.rate_limiter.set_job(self.id, self.speed_limit)
        self._persist_job(status="paused" if self._paused.is_set()
                          else "downloading")
        self._persist_segments()

    def _ensure_space(self) -> None:
        if not self.total_size:
            return
        for path in (self._seg_dir, self.dest_dir):
            try:
                free = shutil.disk_usage(path).free
            except OSError:
                continue
            already = (sum(os.path.getsize(self._segment_path(segment))
                           for segment in self.segments
                           if os.path.isfile(self._segment_path(segment)))
                       if path == self._seg_dir else 0)
            needed = max(0, self.total_size - already)
            if free < needed * 1.05:
                raise IOError(
                    f"not enough disk space in {path} "
                    f"({format_size(free)} free, need {format_size(needed)})"
                )

    # ------------------------------------------------------------------ #
    # segmented workers
    # ------------------------------------------------------------------ #
    def _download_segment(self, segment: Segment) -> None:
        without_validator = False
        attempt = 0
        while attempt < MAX_ATTEMPTS:
            # Do not open a new connection while paused.
            if not self._wait_running():
                return
            if self._cancel.is_set() or segment.status == "done":
                return
            start = segment.current
            single_stream = not self.support_range
            if start > segment.end and not single_stream:
                segment.status = "done"
                return
            range_header = f"bytes={start}-{segment.end}"
            response = None
            try:
                response = urllib.request.urlopen(
                    self._request(None if single_stream else range_header,
                                  if_range=not without_validator),
                                                   timeout=READ_TIMEOUT)
                with self._response_lock:
                    self._responses.add(response)
                with response, open(self._segment_path(segment),
                                    "wb" if single_stream else "ab") as out:
                    status = getattr(response, "status", 200)
                    if single_stream:
                        if status != 200:
                            raise IOError(f"unexpected single-stream status {status}")
                        segment.current = segment.start
                        segment.downloaded = 0
                    elif status != 206:
                        if status == 416:
                            segment.error = "range not satisfiable"
                            segment.error_code = "RANGE_416"
                            segment.status = "error"
                            return
                        if (status == 200 and not without_validator and
                                self.etag and not self.etag.startswith("W/")):
                            # A CDN edge can reject If-Range even when ranges
                            # still work. Test a plain range before falling back.
                            without_validator = True
                            continue
                        # Server ignored Range -> fall back to one sequential stream.
                        segment.status = "done"
                        self._range_ignored.set()
                        return
                    else:
                        content_range = response.headers.get("Content-Range", "")
                        match = re.fullmatch(
                            r"bytes\s+(\d+)-(\d+)/(\d+)", content_range.strip())
                        response_etag = response.headers.get("ETag", "")
                        if (self.etag and response_etag and
                                response_etag != self.etag):
                            segment.error = "file changed during download (ETag mismatch)"
                            segment.error_code = "PROTOCOL"
                            segment.status = "error"
                            return
                        if (not match or int(match.group(1)) != start or
                                int(match.group(2)) < segment.end or
                                (self.total_size and
                                 int(match.group(3)) != self.total_size)):
                            segment.error = f"misaligned 206 response: {content_range!r}"
                            segment.error_code = "PROTOCOL"
                            attempt += 1
                            if attempt < MAX_ATTEMPTS:
                                time.sleep(self._backoff_delay(attempt - 1))
                                continue
                            segment.status = "error"
                            return
                    # Chunk files are written sequentially — no absolute seek.
                    while True:
                        if self._cancel.is_set() or self._paused.is_set():
                            return
                        limit = CHUNK if single_stream else segment.end - segment.current + 1
                        if limit <= 0:
                            break
                        read = getattr(response, "read1", response.read)
                        block = read(min(CHUNK, limit))
                        if not block:
                            break
                        # Commit bytes already received before honouring pause;
                        # discarding them would re-download up to CHUNK per worker.
                        self.rate_limiter.acquire(self.id, len(block), stop=self._halt)
                        with self._seg_lock:
                            if not single_stream:
                                block = block[:max(0, segment.end - segment.current + 1)]
                            if not block:
                                break
                            out.write(block)
                            segment.current += len(block)
                            segment.downloaded += len(block)
                        self._last_data_at = time.time()
                        self._record_speed(len(block))
                        if segment.downloaded >= segment.next_persist:
                            segment.next_persist += PERSIST_INTERVAL
                            self._segments_dirty = True
                        self._notify()
                        if self._paused.is_set() or self._cancel.is_set():
                            self._segments_dirty = True
                            return
                if self._paused.is_set() or self._cancel.is_set():
                    return
                if single_stream and not self.total_size:
                    self.total_size = segment.current
                    segment.end = segment.current - 1
                if segment.current <= segment.end or (
                        single_stream and self.total_size != segment.current):
                    segment.error = "short range response"
                    segment.error_code = "PROTOCOL"
                    attempt = 0 if segment.current > start else attempt + 1
                    if attempt < MAX_ATTEMPTS:
                        time.sleep(self._backoff_delay(max(0, attempt - 1)))
                        continue
                    segment.status = "error"
                    return
                segment.status = "done"
                segment.error = ""
                segment.error_code = ""
                self._persist_segments()
                self._notify(force=True)
                return
            except urllib.error.HTTPError as exc:
                if exc.code == 416:
                    exc.close()
                    segment.error = "range not satisfiable"
                    segment.error_code = "RANGE_416"
                    segment.status = "error"
                    return
                segment.error = str(exc)
                retry_after = exc.headers.get("Retry-After") if exc.headers else None
                exc.close()
                if self._cancel.is_set() or self._paused.is_set():
                    return
                if exc.code in (401, 407):
                    segment.error_code = "AUTH_REQUIRED"
                    segment.status = "error"
                    return
                if exc.code in (403, 410):
                    decision = self._classify_refusal()
                    segment.error_code = ("SERVER_BUSY" if decision == "busy"
                                          else "NEEDS_REFRESH")
                    if decision != "busy":
                        segment.status = "error"
                        return
                elif exc.code in (408, 425, 429, 503) or exc.code >= 500:
                    segment.error_code = "HTTP_RETRYABLE"
                else:
                    segment.error_code = "HTTP_FATAL"
                    segment.status = "error"
                    return
                attempt = 0 if segment.current > start else attempt + 1
                if attempt < MAX_ATTEMPTS:
                    delay = self._backoff_delay(max(0, attempt - 1))
                    if retry_after:
                        try:
                            delay = max(delay, min(60.0, float(retry_after)))
                        except ValueError:
                            pass
                    time.sleep(delay)
                    continue
            except Exception as exc:  # noqa: BLE001
                segment.error = str(exc)
                if self._cancel.is_set() or self._paused.is_set():
                    return
                attempt = 0 if segment.current > start else attempt + 1
                if attempt < MAX_ATTEMPTS:
                    time.sleep(self._backoff_delay(max(0, attempt - 1)))
                    continue
            finally:
                if response is not None:
                    with self._response_lock:
                        self._responses.discard(response)
            segment.status = "error"
            self.error = segment.error
            self._notify(force=True)
            return

    def _split_largest(self) -> Segment | None:
        """Split the largest active span at its midpoint (blueprint 4.4)."""
        if (self._paused.is_set() or self._cancel.is_set() or
                not self.support_range):
            return None
        if time.time() - self._resume_at < 3:
            return None   # let the restored worker pool settle first
        # XDM-style: revive failed chunks with a free slot before splitting.
        with self._seg_lock:
            failed = [s for s in self.segments
                      if s.status == "error" and s.retries < 3 and
                      s.error_code not in ("NEEDS_REFRESH", "AUTH_REQUIRED",
                                           "HTTP_FATAL", "RANGE_416", "PROTOCOL")]
            for seg in failed:
                seg.status = "pending"
                seg.error = ""
                seg.retries += 1
                self._work.put(seg)
        if failed:
            self._persist_segments()
            return None
        with self._seg_lock:
            if any(s.status == "error" and
                   s.error_code in ("NEEDS_REFRESH", "AUTH_REQUIRED",
                                    "HTTP_FATAL", "RANGE_416", "PROTOCOL")
                   for s in self.segments):
                return None
            resizing = len(self.segments) < self.thread_count and self._resize_workers
            dynamic_min = (1 if resizing else max(
                MIN_SPLIT_BYTES, int(self._speed_ema / max(1, self._active_count))))
            candidates = [s for s in self.segments
                          if s.status == "active" and s.remaining >= 2 * dynamic_min]
            if (not candidates or len(self.segments) >= MAX_SEGMENTS or
                    len(self.segments) >= self.thread_count or
                    self._active_count >= self.thread_count):
                return None
            largest = max(candidates, key=lambda s: s.remaining)
            midpoint = largest.current + largest.remaining // 2
            old_end = largest.end
            largest.end = midpoint
            remainder = Segment(
                index=max((s.index for s in self.segments), default=0) + 1,
                start=midpoint + 1, end=old_end, current=midpoint + 1,
            )
            stale = self._segment_path(remainder)
            try:
                if os.path.exists(stale):
                    os.remove(stale)
            except Exception:
                pass
            self.segments.append(remainder)
            self._segments_dirty = True
            self._notify(force=True)
            return remainder

    def _worker_loop(self, slot: int) -> None:
        while not self._cancel.is_set():
            if slot >= self.thread_count:
                return
            try:
                segment = self._work.get(timeout=0.2)
            except queue.Empty:
                remainder = self._split_largest()
                if remainder is not None:
                    self._work.put(remainder)
                with self._seg_lock:
                    if self._work.empty() and self._active_count == 0:
                        break
                continue
            if segment is None:
                self._work.task_done()
                break
            with self._seg_lock:
                segment.status = "active"
                segment.worker_id = threading.current_thread().name
                self._active_count += 1
            try:
                self._download_segment(segment)
            finally:
                with self._seg_lock:
                    self._active_count -= 1
                # A paused/interrupted segment must be picked up again on resume,
                # but wait here instead of re-queueing (which would trigger
                # repeated midpoint splits and DB churn while paused).
                self._wait_running()
                if segment.status not in ("done", "error") and not self._cancel.is_set():
                    self._work.put(segment)
                self._work.task_done()
            if slot >= self.thread_count:
                return
            remainder = self._split_largest()
            if remainder is not None:
                self._work.put(remainder)

    def _run_workers(self) -> None:
        self._workers = []
        self._resize_workers = False
        for i in range(self.thread_count):
            worker = threading.Thread(target=self._worker_loop, args=(i,), daemon=True,
                                       name=f"mydm-{self.id[:6]}-{i}")
            worker.start()
            self._workers.append(worker)
        self._monitor = threading.Thread(target=self._monitor_loop, daemon=True)
        self._monitor.start()
        for worker in self._workers:
            worker.join()
        self._done.set()
        if self._monitor:
            self._monitor.join(timeout=1)

    def _classify_refusal(self) -> str:
        """403/429 while peers still progress = server connection limit, not expiry."""
        others = sum(1 for s in self.segments if s.status == "active")
        recent = self._last_data_at > 0 and time.time() - self._last_data_at < 3
        reading = len(self._responses) > 1
        if (others > 0 and (reading or recent)) or (others == 0 and recent):
            return "busy"
        return "expired"

    @staticmethod
    def _backoff_delay(attempt: int) -> float:
        """Exponential backoff with full jitter (blueprint §4.3)."""
        return random.uniform(0, min(30.0, 0.5 * (2 ** attempt)))

    @staticmethod
    def _classify_error(exc: Exception) -> str:
        """Machine-readable reason codes (blueprint §4.5.1 / §5)."""
        if isinstance(exc, urllib.error.HTTPError):
            if exc.code in (403, 410):
                return "NEEDS_REFRESH"   # expired or forbidden link
            if exc.code in (401, 407):
                return "AUTH_REQUIRED"
            if exc.code == 404:
                return "HTTP_FATAL"
            if exc.code == 416:
                return "RANGE_416"
            if exc.code == 429 or 500 <= exc.code < 600:
                return "HTTP_RETRYABLE"
        message = str(exc).lower()
        if "range" in message or "206" in message:
            return "RANGE_IGNORED"
        if "disk space" in message:
            return "DISK_SPACE"
        if "checksum" in message:
            return "CHECKSUM"
        return "ERROR"

    # ------------------------------------------------------------------ #
    # media (HLS / DASH) path
    # ------------------------------------------------------------------ #
    def set_media_progress(self, done: int, total: int) -> None:
        self.total_size = max(self.total_size, total)
        current = min(done, total)
        self.segments = [Segment(0, 0, max(0, total - 1),
                                 current=current, downloaded=current,
                                 status="downloading")]
        self._notify()

    def _run_media(self) -> None:
        from .media import download_media

        self.status = "downloading"
        self.started_at = now()
        if self.speed_limit > 0:
            self.rate_limiter.set_job(self.id, self.speed_limit)
        self._notify(force=True)
        result = download_media(self.url, self.dest_dir, self.headers,
                                self.thread_count, task=self,
                                temp_dir=self.temp_dir)
        if not self._wait_running():
            if not self._keep_files_on_remove:
                try:
                    os.remove(result["path"])
                except OSError:
                    pass
            self.status = "canceled"
            if not self._keep_files_on_remove:
                self._cleanup_partial()
            return
        self.filename = result["filename"]
        self.final_path = result["path"]
        self.total_size = result["size"]
        self.segments = [Segment(0, 0, max(0, self.total_size - 1),
                                 current=self.total_size, downloaded=self.total_size,
                                 status="done")]
        self.category = "Video"
        self.status = "completed"
        self.completed_at = now()
        self.speed = 0.0
        self._transition("completed")
        self._persist_job(status="completed")

    # ------------------------------------------------------------------ #
    # lifecycle
    # ------------------------------------------------------------------ #
    def run(self) -> None:
        if not self._paused.is_set() and not self._cancel.is_set():
            self._running.set()
        self.error_code = ""
        self.last_attempt_at = now()
        try:
            if self.media or is_manifest_url(self.url):
                self._run_media()
                return
            self.prepare()
            # A user can pause during the initial HTTP probe.  Do not undo
            # their pause when prepare() returns; workers will park until
            # resume() clears the pause event.
            if not self._paused.is_set():
                self.status = "downloading"
            self.started_at = now()
            self._notify(force=True)

            for attempt in range(2):
                self._range_ignored.clear()
                self._work = queue.Queue()
                self._active_count = 0
                for segment in self.segments:
                    # Keep the 3 MiB probe credit (and any resumed watermark).
                    segment.status = "pending"
                    self._work.put(segment)
                self._persist_segments()
                self._run_workers()
                if self._cancel.is_set():
                    self.status = "canceled"
                    if not self._keep_files_on_remove:
                        self._cleanup_partial()
                    return
                if not self._range_ignored.is_set():
                    break
                # Server ignored Range: restart as one sequential stream.
                self.support_range = False
                self.segments = [Segment(0, 0, self.total_size - 1
                                         if self.total_size else 0)]
                for entry in os.listdir(self._seg_dir):
                    try:
                        os.remove(os.path.join(self._seg_dir, entry))
                    except Exception:
                        pass
                self._persist_job(status="downloading", supports_ranges=0)

            failed = [s for s in self.segments if s.status != "done"]
            if failed:
                self.error_code = failed[0].error_code or self._classify_error(
                    IOError(failed[0].error))
                raise IOError(f"{len(failed)} segment(s) failed: {failed[0].error}")
            self._merge_segments()
            self._finalize()
            self.status = "completed"
            self.completed_at = now()
            self.speed = 0.0
            self._transition("completed")
            self._persist_job(status="completed")
        except Exception as exc:  # noqa: BLE001
            if self._cancel.is_set():
                self.status = "canceled"
                if not self._keep_files_on_remove:
                    self._cleanup_partial()
                return
            self.error = str(exc)
            if not self.error_code:
                self.error_code = self._classify_error(exc)
            # IDM-style recovery: expired signed links are re-resolved from the
            # page they were captured from, then retried with the same segments.
            if (self.error_code in ("NEEDS_REFRESH", "AUTH_REQUIRED") and
                    self.source_url and not self._refresh_attempted):
                self._refresh_attempted = True
                new_url = self.refresh_from_source()
                if new_url:
                    self.status = "queued"
                    self._persist_job(status="queued")
                    self._notify(force=True)
                    self.run()      # retry in this same worker thread
                    return
            self.status = "error"
            self._transition("error")
            self._persist_job(status="error")
        finally:
            self._done.set()
            self.rate_limiter.remove_job(self.id)
            self._notify(force=True)

    def _merge_segments(self) -> None:
        """Concatenate per-connection chunk files into one temporary file."""
        with open(self._part_path, "wb") as merged:
            for segment in sorted(self.segments, key=lambda s: s.start):
                expected = segment.end - segment.start + 1
                remaining = expected
                source = self._segment_path(segment)
                if not os.path.exists(source):
                    raise IOError(f"missing chunk file for segment {segment.index}")
                with open(source, "rb") as fh:
                    while remaining > 0:
                        data = fh.read(min(8 * 1024 * 1024, remaining))
                        if not data:
                            break
                        merged.write(data)
                        remaining -= len(data)
                if remaining:
                    raise IOError(f"segment {segment.index} is short by {remaining} bytes")

    def _finalize(self) -> None:
        if not os.path.exists(self._part_path):
            raise IOError("temporary file disappeared")
        if self.total_size and os.path.getsize(self._part_path) != self.total_size:
            raise IOError("final size mismatch")
        if self.checksum:
            algorithm = next(iter(self.checksum))
            digest = hashlib.new(algorithm)
            with open(self._part_path, "rb") as fh:
                for block in iter(lambda: fh.read(1024 * 1024), b""):
                    digest.update(block)
            self.checksum_result = f"{algorithm}:{digest.hexdigest()}"
            if digest.hexdigest().lower() != str(self.checksum[algorithm]).lower():
                raise IOError(f"{algorithm} checksum mismatch")
        os.replace(self._part_path, self.final_path)

        if self.category_router and os.path.normcase(os.path.abspath(self.dest_dir)) == (
            os.path.normcase(os.path.abspath(self.category_router.base_dir))
        ):
            category, folder = self.category_router.route(
                self.filename, self.final_url or self.url,
                self.content_type, self.total_size,
            )
            self.category = "Compressed" if category == "Archives" else category
            if folder and os.path.isdir(folder) and (
                os.path.normcase(os.path.abspath(folder)) !=
                os.path.normcase(os.path.abspath(os.path.dirname(self.final_path)))
            ):
                os.makedirs(folder, exist_ok=True)
                target = unique_path(os.path.join(folder, os.path.basename(self.final_path)))
                shutil.move(self.final_path, target)
                self.final_path = target
        if self.use_server_date and self.last_modified:
            try:
                stamp = parsedate_to_datetime(self.last_modified).timestamp()
                os.utime(self.final_path, (stamp, stamp))
            except (OSError, TypeError, ValueError):
                pass
        shutil.rmtree(self._seg_dir, ignore_errors=True)

    def _cleanup_partial(self) -> None:
        for path in (self._part_path,):
            try:
                if path and os.path.exists(path):
                    os.remove(path)
            except Exception:
                pass
        if self._seg_dir:
            shutil.rmtree(self._seg_dir, ignore_errors=True)
        if self.store:
            self.store.delete_job(self.id)

    # public control --------------------------------------------------- #
    def _wait_running(self) -> bool:
        while not self._cancel.is_set():
            if self._running.wait(0.5):
                return not self._cancel.is_set()
        return False

    def _abort_all(self) -> None:
        with self._response_lock:
            responses = list(self._responses)
        for response in responses:
            try:
                # HTTPResponse.close() can wait on a worker's buffered-read
                # lock. Shutdown the underlying socket instead.
                response.fp.raw._sock.shutdown(socket.SHUT_RDWR)
            except (AttributeError, OSError):
                threading.Thread(target=self._close_response,
                                 args=(response,), daemon=True).start()

    @staticmethod
    def _close_response(response) -> None:
        try:
            response.close()
        except Exception:
            pass

    def start(self) -> None:
        if self.status in ("queued", "paused"):
            self._paused.clear()
            self._halt.clear()
            self._running.set()
            self.status = "downloading"
            if self._controller is None:
                self._controller = threading.Thread(target=self.run, daemon=True,
                                                    name=f"task-{self.id[:6]}")
                self._controller.start()
            else:
                self._notify(force=True)

    def pause(self) -> None:
        if self.status != "downloading":
            return
        # Phase 1: optimistic state transition first so the UI can react
        # immediately.  No DB work on this path.
        self._paused.set()
        self._halt.set()
        self._running.clear()
        self.rate_limiter.wake(self.id)
        self.status = "paused"
        self.speed = 0.0
        self._segments_dirty = True
        self._notify(force=True)
        # Never wait for a blocked read or SQLite on the calling (Tk) thread.
        self._abort_all()
        threading.Thread(target=self._persist_job, daemon=True).start()

    def resume(self) -> None:
        if self.status == "paused":
            old_pool_size = len(self._workers)
            changed = old_pool_size > 0 and old_pool_size != self.thread_count
            if changed:
                self._resize_workers = True
                # Start extra connections before waking the parked workers.
                for i in range(old_pool_size, self.thread_count):
                    worker = threading.Thread(
                        target=self._worker_loop, args=(i,), daemon=True,
                        name=f"mydm-{self.id[:6]}-{i}")
                    self._workers.append(worker)
                    worker.start()
            self._paused.clear()
            self._halt.clear()
            self._running.set()
            self._resume_at = 0 if changed else time.time()
            workers_alive = any(worker.is_alive() for worker in self._workers)
            if workers_alive or (self._controller and self._controller.is_alive()):
                # Existing worker pool is parked in the pause wait — just wake
                # it.  Never spawn another pool of `thread_count` workers here.
                self.status = "downloading"
                self._persist_job(status="downloading")
                self._notify(force=True)
            else:
                self._controller = None
                self._done.clear()
                self.start()

    def cancel(self) -> None:
        self._cancel.set()
        self._halt.set()
        self._running.set()
        self._paused.clear()
        self._abort_all()
        if self.status in ("queued", "downloading", "paused"):
            self.status = "canceled"
        self._notify(force=True)

    def remove(self, *, keep_files: bool = False) -> None:
        with self._persist_lock:
            self._removed = True
            self._keep_files_on_remove = keep_files
        self.cancel()
        if not keep_files:
            self._cleanup_partial()
        if self.store:
            self.store.delete_job(self.id)

    def refresh_url(self, new_url: str, headers: dict | None = None) -> None:
        """Update a signed/expiring URL without losing downloaded segments."""
        self.url = new_url
        if headers:
            self.headers = normalize_headers(headers)
            self.headers.setdefault("User-Agent", DEFAULT_UA)
        self._persist_job()
        self._notify(force=True)

    def adopt_moved_file(self, source: str, destination: str) -> None:
        """Record a completed file that Explorer already moved via drag/drop."""
        if self.status != "completed" or os.path.normcase(os.path.abspath(
                self.final_path)) != os.path.normcase(os.path.abspath(source)):
            raise ValueError("The completed download changed during the drag.")
        if os.path.exists(source) or not os.path.isfile(destination):
            raise ValueError("The moved file could not be verified.")
        self.final_path = os.path.abspath(destination)
        self._part_path = self.final_path + ".part"
        self.filename = os.path.basename(self.final_path)
        self.requested_filename = self.filename
        self.dest_dir = os.path.dirname(self.final_path)
        self._persist_job()
        self._notify(force=True)

    def move_to(self, destination: str) -> None:
        """Change a stopped job's destination, keeping downloaded chunks intact."""
        if self.status not in ("queued", "paused", "error", "canceled", "completed"):
            raise ValueError("Pause the download before moving or renaming it.")
        target = os.path.abspath(destination)
        source = os.path.abspath(self.final_path) if self.final_path else ""
        if not os.path.basename(target) or target == os.path.dirname(target):
            raise ValueError("Choose a file name.")
        if source and os.path.normcase(source) == os.path.normcase(target):
            return
        if os.path.exists(target) or os.path.exists(target + ".part"):
            raise FileExistsError("The destination file already exists.")
        os.makedirs(os.path.dirname(target), exist_ok=True)
        if self.status == "completed":
            if not source or not os.path.isfile(source):
                raise FileNotFoundError("The completed file is missing.")
            shutil.move(source, target)
        elif self._part_path and os.path.isfile(self._part_path):
            shutil.move(self._part_path, target + ".part")
        self.final_path = target
        self._part_path = target + ".part"
        self.filename = os.path.basename(target)
        self.requested_filename = self.filename
        self.dest_dir = os.path.dirname(target)
        # Segment files remain in _seg_dir; changing the merge destination
        # must not invalidate the saved byte ranges.
        self._persist_job()
        self._notify(force=True)

    def refresh_from_source(self, max_candidates: int = 6) -> str | None:
        """Revisit the captured web page and install a fresh working URL.

        Returns the new URL on success, ``None`` otherwise.  Segments and the
        ``.part`` file are preserved, so the download resumes from its offset.
        """
        if not self.source_url:
            return None
        headers = {"User-Agent": self.headers.get("User-Agent", DEFAULT_UA)}
        try:
            page = fetch_page(self.source_url, headers)
        except Exception:
            return None

        links = rank_links(discover_links(page, self.source_url), fingerprint(self.url))
        if not links:
            return None
        expected = fingerprint(self.url)
        old_url = self.url
        old_etag, old_lm, old_size = self.etag, self.last_modified, self.total_size
        best = None
        for candidate in links[:max_candidates]:
            url = candidate["url"]
            if url == self.url:
                continue
            self.url = url
            self.headers["Referer"] = self.source_url
            try:
                info = self._probe(read_body=False)
            except Exception:
                continue
            content_name = info.content_disposition or ""
            exact = bool(expected and (expected in content_name or
                                       fingerprint(url) == expected))
            size_ok = not (old_size and info.size and info.size != old_size)
            score = (0 if exact else 1, 0 if size_ok else 1,
                     candidate["quality"], url)
            if best is None or score < best[0]:
                best = (score, url, info)

        if best is None:
            self.url, self.etag, self.last_modified, self.total_size = (
                old_url, old_etag, old_lm, old_size,
            )
            return None

        _score, url, info = best
        self.url = url
        self.final_url = info.final_url
        self.etag, self.last_modified = info.etag, info.last_modified
        self.total_size = info.size or old_size
        self.error = ""
        self.error_code = ""
        self._refresh_attempted = True
        self._persist_job(status="queued")
        self._notify(force=True)
        return url


class DownloadEngine:
    """Queue + scheduler with a bounded pool and persistent state."""

    def __init__(
        self,
        dest_dir: str,
        threads: int = 8,
        max_concurrent: int = 3,
        on_update=None,
        state_path: str | None = None,
        global_speed_limit: float = 0.0,
        queue_limits: dict[str, int] | None = None,
        temp_dir: str | None = None,
        site_logins: list | None = None,
        host_threads: dict | None = None,
        ignore_last_modified: bool = False,
        use_server_date: bool = False,
    ):
        from .utils import APPDATA_DIR  # local import avoids circular import

        self.dest_dir = dest_dir
        self.temp_dir = temp_dir or os.path.join(dest_dir, ".mydm-parts")
        self.threads = threads
        self.max_concurrent = max_concurrent
        self.site_logins = site_logins or []
        self.host_threads = host_threads or {}
        self.ignore_last_modified = bool(ignore_last_modified)
        self.use_server_date = bool(use_server_date)
        self.on_update = on_update
        os.makedirs(dest_dir, exist_ok=True)
        cleanup_metadata_sidecars([dest_dir, self.temp_dir] +
                                  [os.path.join(dest_dir, name) for name in
                                   ("Video", "Music", "Compressed", "Documents",
                                    "Programs", "Images", "General")])
        state_path = state_path or os.path.join(APPDATA_DIR, "downloads.sqlite3")
        self.store = StateStore(state_path)
        self.store.mark_interrupted()
        self.rate_limiter = RateLimiter(global_speed_limit)
        self.category_router = CategoryRouter(dest_dir)
        self.tasks: list[DownloadTask] = []
        self._lock = threading.RLock()
        self._queue_schedules: dict[str, dict] = {}
        self._queue_running: dict[str, bool] = {}
        self._auto_running: set[str] = set()
        self._schedule_stopped: set[str] = set()
        self._sync_in_progress: set[str] = set()
        self._resume_override: set[str] = set()
        self._startup_schedule_checked = False
        self._load_queues(queue_limits)
        self._stop = threading.Event()
        self._scheduler = threading.Thread(target=self._scheduler_loop,
                                           daemon=True, name="mydm-scheduler")
        self._scheduler.start()
        self._restore()
        self._backfill_task_queues()

    def _restore(self) -> None:
        for row in self.store.list_jobs():
            task = DownloadTask(
                url=row["url"], dest_dir=row["dest_dir"] or self.dest_dir,
                filename=row["filename"], threads=row["max_connections"] or self.threads,
                headers=decode_headers(row["headers_json"]), on_update=self.on_update,
                on_transition=self._handle_transition,
                store=self.store, rate_limiter=self.rate_limiter,
                category_router=self.category_router,
                queue_name=row["queue_name"] or "",
                queue_id=row.get("queue_id"),
                queue_position=row.get("queue_position"),
                scheduled_start=row.get("scheduled_start"),
                scheduled_end=row.get("scheduled_end"),
                category=row["category"] or "General", recover=row,
                source_url=row.get("source_url") or "",
                description=row.get("description") or "",
                capture_id=row.get("capture_id") or "",
                temp_dir=self.temp_dir, site_logins=self.site_logins,
                host_threads=self.host_threads,
                ignore_last_modified=self.ignore_last_modified,
                use_server_date=self.use_server_date,
            )
            task.id = row["id"]
            task.total_size = row["total_size"] or 0
            task.support_range = bool(row["supports_ranges"])
            task.final_url = row["effective_url"] or ""
            task.etag = row["etag"] or ""
            task.last_modified = row["last_modified"] or ""
            task.error_code = row.get("error_code") or ""
            task.filename = row["filename"]
            task.created_at = row["created_at"]
            task.status = row["status"]
            task.last_attempt_at = row.get("last_attempt_at")
            task.error = row.get("error_message") or ""
            task._part_path = row.get("temp_path") or ""
            task._seg_dir = (row.get("chunk_dir") or
                             os.path.join(task.dest_dir, ".mydm-parts", task.id))
            task.final_path = (row.get("final_path") or
                               (task._part_path[:-5] if task._part_path.endswith(".part") else ""))
            if task.status == "completed" and not os.path.isfile(task.final_path):
                # Legacy rows predate final_path; routing may have moved the file.
                candidate = os.path.join(task.dest_dir, task.category, task.filename)
                if os.path.isfile(candidate):
                    task.final_path = candidate
            task.segments = []
            for seg in self.store.list_segments(task.id):
                index = int(seg["segment_index"])
                start, end = int(seg["start_byte"]), int(seg["end_byte"])
                current = int(seg["current_byte"])
                chunk = task._segment_path(Segment(index, start, end))
                if task.status != "completed" and os.path.isfile(chunk):
                    current = min(end + 1, start + os.path.getsize(chunk))
                elif task.status != "completed":
                    current = start
                task.segments.append(Segment(index, start, end, current=current,
                                             status=seg["status"]))
            with self._lock:
                self.tasks.append(task)

    # ------------------------------------------------------------------ #
    # queues and scheduling
    # ------------------------------------------------------------------ #
    def _load_queues(self, queue_limits: dict[str, int] | None = None) -> None:
        """Load queue definitions from SQLite and migrate config limits."""
        wanted = ({str(name).strip(): limit
                   for name, limit in dict(queue_limits or {}).items()
                   if str(name).strip()}
                  if not self.store.legacy_queues_imported() else {})
        # Older config files had no queues table.  The Main queue must keep the
        # global active-file limit instead of the historical hard-coded 3.
        existing = {queue["name"]: queue for queue in self.store.list_queues()}
        wanted.setdefault("Default", self.max_concurrent)
        for name, limit in wanted.items():
            name = str(name).strip()
            if not name:
                continue
            try:
                value = max(1, min(16, int(limit)))
            except (TypeError, ValueError):
                value = 1
            if name not in existing:
                queue = self.store.create_queue(name, value)
                if queue:
                    existing[name] = queue
            elif (name == "Default" and
                  existing[name].get("updated_at") == existing[name].get("created_at") and
                  int(existing[name].get("max_active", 1)) == 3 and
                  value != 3):
                # One-time migration of the old default limit. Once edited in
                # SQLite, a stale config must not overwrite the new value.
                self.store.update_queue(name, max_active=value)
                existing[name]["max_active"] = value
        if "Default" not in existing:
            self.store.create_queue("Default", self.max_concurrent)
            existing = {queue["name"]: queue for queue in self.store.list_queues()}
        self.queues = {name: int(queue.get("max_active", 1))
                       for name, queue in existing.items()}
        self._queue_schedules = {name: dict(queue.get("schedule") or {})
                                 for name, queue in existing.items()}
        self._queue_running = {name: bool(queue.get("running", True))
                               for name, queue in existing.items()}
        self.store.mark_legacy_queues_imported()
        self._manual_stop: set[str] = {
            name for name, queue in existing.items()
            if queue.get("manual_stopped")
        }

    def _backfill_task_queues(self) -> None:
        """Link restored jobs to their queue row after a schema migration."""
        with self._lock:
            tasks = list(self.tasks)
        for task in tasks:
            if not task.queue_name:
                # The user explicitly left this download unassigned.
                task.queue_id = None
                task.queue_position = None
                continue
            queue = self.store.get_queue(task.queue_name)
            if not queue:
                queue = self.store.create_queue(task.queue_name,
                                                self.max_concurrent)
                if queue:
                    self.queues[queue["name"]] = int(queue["max_active"])
                    self._queue_schedules[queue["name"]] = dict(queue.get("schedule") or {})
                    self._queue_running[queue["name"]] = bool(queue.get("running", False))
            if queue:
                task.queue_id = queue["id"]
                task.queue_name = queue["name"]

    def _sync_positions(self, queue_name: str) -> None:
        """Refresh in-memory positions after a DB-side reindex."""
        positions = {row["id"]: row.get("queue_position")
                     for row in self.store.list_queue_jobs(queue_name)}
        with self._lock:
            for task in self.tasks:
                if task.queue_name == queue_name and task.id in positions:
                    task.queue_position = positions[task.id]

    def _handle_transition(self, task: DownloadTask, status: str) -> None:
        """Apply queue membership rules when a task completes or fails."""
        if status == "completed":
            expected = task.queue_id
            queue = self.store.get_queue(expected) if expected is not None else None
            if queue and queue.get("kind") == "sync":
                schedule = queue.get("schedule") or {}
                try:
                    interval = max(60, int(schedule.get("sync_interval", 3600) or 3600))
                except (TypeError, ValueError):
                    interval = 3600
                self.store.finish_synced_job(task.id, expected, time.time() + interval)
                self._resume_override.discard(task.id)
                return
            if expected is not None:
                self.store.finish_queued_job(task.id, expected)
            else:
                self.store.detach_completed_jobs()
            with self._lock:
                task.queue_name = ""
                task.queue_id = None
                task.queue_position = None
            self._resume_override.discard(task.id)
        elif status == "error":
            expected = task.queue_id
            queue = self.store.get_queue(expected) if expected is not None else None
            limit = 0
            if queue:
                try:
                    limit = max(0, int((queue.get("schedule") or {}).get(
                        "max_retries", 0) or 0))
                except (TypeError, ValueError):
                    limit = 0
            retries = int(getattr(task, "retry_count", 0) or 0) + 1
            cancel_event = getattr(task, "_cancel", None)
            cancelled = bool(cancel_event and cancel_event.is_set())
            if limit and retries <= limit and not cancelled:
                delay = min(300.0, 30.0 * (2 ** min(retries - 1, 3)))
                task.retry_count = retries
                task.status = "queued"
                task.scheduled_start = time.time() + delay
                self.store.record_job_retry(task.id, retries, task.scheduled_start)
                self._resume_override.discard(task.id)
                self._notify_task(task)
                return
            if expected is not None:
                self.store.sink_failed_job(task.id, expected)
                self._sync_positions(task.queue_name)
            self._resume_override.discard(task.id)

    def _notify_task(self, task: "DownloadTask") -> None:
        if not self.on_update:
            return
        try:
            self.on_update(task.to_dict())
        except Exception:  # noqa: BLE001 - UI callbacks must not break the engine
            pass

    def list_grabber_projects(self) -> list[dict]:
        return self.store.list_grabber_projects()

    def get_grabber_project(self, name: str) -> dict | None:
        return self.store.get_grabber_project(name)

    def save_grabber_project(self, name: str, settings: dict, files: list,
                             visited: list, status: str = "idle") -> dict | None:
        return self.store.save_grabber_project(name, settings, files, visited, status)

    def delete_grabber_project(self, name: str) -> bool:
        return self.store.delete_grabber_project(name)

    def list_queues(self) -> list[dict]:
        return self.store.list_queues()

    def get_queue(self, name: str) -> dict | None:
        return self.store.get_queue(name)

    def queue_tasks(self, name: str) -> list[DownloadTask]:
        with self._lock:
            jobs = [task for task in self.tasks if task.queue_name == name]
        return sorted(jobs, key=lambda task: (
            task.status == "error",
            task.queue_position if task.queue_position is not None else 10**9,
            task.created_at))

    def create_queue(self, name: str, limit: int = 1, *, kind: str = "download",
                     schedule: dict | None = None) -> dict | None:
        name = str(name or "").strip()
        if not name:
            return None
        queue = self.store.create_queue(name, limit, kind=kind, schedule=schedule)
        if queue:
            self.queues[queue["name"]] = int(queue["max_active"])
            self._queue_schedules[queue["name"]] = dict(queue.get("schedule") or {})
            self._queue_running[queue["name"]] = bool(queue.get("running", True))
        return queue

    def rename_queue(self, old: str, new: str) -> bool:
        queue = self.store.get_queue(old)
        if not queue or old == "Default" or not str(new or "").strip():
            return False
        if not self.store.update_queue(queue["id"], name=str(new).strip()):
            return False
        with self._lock:
            for task in self.tasks:
                if task.queue_name == old:
                    task.queue_name = str(new).strip()
                    task.queue_id = queue["id"]
                    task._persist_job()
        self.queues.pop(old, None)
        self.queues[str(new).strip()] = int(queue["max_active"])
        self._queue_schedules[str(new).strip()] = self._queue_schedules.pop(old, {})
        self._queue_running[str(new).strip()] = self._queue_running.pop(old, True)
        return True

    def delete_queue(self, name: str, *, move_to: str | None = "Default") -> bool:
        """Delete a queue definition without deleting any downloads.

        Members either move to ``move_to`` or, when ``move_to`` is ``None``,
        stay on disk as paused, unassigned jobs.  Chunk files are untouched.
        """
        if name == "Default":
            return False
        queue = self.store.get_queue(name)
        if not queue:
            return False
        if not self.store.delete_queue(name, move_to=move_to):
            return False
        target = self.store.get_queue(move_to) if move_to else None
        with self._lock:
            for task in self.tasks:
                if task.queue_name != name:
                    continue
                if target:
                    task.queue_name = target["name"]
                    task.queue_id = target["id"]
                else:
                    task.queue_name = ""
                    task.queue_id = None
                    task.queue_position = None
                    if task.status in ("downloading", "probing"):
                        task.pause()
                    elif task.status == "queued":
                        task.status = "paused"
                task._persist_job()
        self.queues.pop(name, None)
        self._queue_schedules.pop(name, None)
        self._queue_running.pop(name, None)
        self._manual_stop.discard(name)
        self._auto_running.discard(name)
        return True

    def set_queue_limit(self, name: str, limit: int) -> bool:
        queue = self.store.get_queue(name)
        if not queue:
            return False
        if not self.store.update_queue(name, max_active=max(1, min(16, int(limit)))):
            return False
        self.queues[name] = max(1, min(16, int(limit)))
        return True

    def assign_jobs(self, task_ids: list[str], queue_name: str) -> bool:
        queue = self.store.get_queue(queue_name)
        if not queue or not task_ids:
            return False
        ids = [str(task_id) for task_id in task_ids]
        if not self.store.assign_jobs(ids, queue_name):
            return False
        positions = {row["id"]: row.get("queue_position")
                     for row in self.store.list_queue_jobs(queue["name"])}
        with self._lock:
            for task in self.tasks:
                if task.id in ids:
                    task.queue_name = queue["name"]
                    task.queue_id = queue["id"]
                    task.queue_position = positions.get(task.id, task.queue_position)
                    task._persist_job()
        return True

    def remove_jobs_from_queue(self, task_ids: list[str]) -> bool:
        ids = [str(task_id) for task_id in task_ids]
        if not ids or not self.store.remove_jobs_from_queue(ids):
            return False
        with self._lock:
            for task in self.tasks:
                if task.id in ids:
                    task.queue_name = ""
                    task.queue_id = None
                    task.queue_position = None
                    task._persist_job()
        return True

    def reorder_jobs(self, queue_name: str, task_ids: list[str]) -> bool:
        if not self.store.reorder_jobs(queue_name, list(task_ids)):
            return False
        self._sync_positions(queue_name)
        return True

    def set_queue_schedule(self, name: str, schedule: dict) -> bool:
        queue = self.store.get_queue(name)
        if not queue:
            return False
        clean = dict(schedule or {})
        if not self.store.update_queue(queue["id"], schedule=clean):
            return False
        self._queue_schedules[name] = clean
        self._schedule_stopped.discard(name)
        # Saving schedule fields does not change the running flag.  A real
        # stop time or an explicit Stop is a separate, deliberate action.
        return True

    def start_queue(self, name: str, *, manual: bool = True) -> bool:
        queue = self.store.get_queue(name)
        if not queue:
            return False
        if not self.store.update_queue(queue["id"], running=1,
                                       manual_stopped=0 if manual else
                                       int(name in self._manual_stop)):
            return False
        self._queue_running[name] = True
        if manual:
            self._manual_stop.discard(name)
            self._auto_running.discard(name)
            self._schedule_stopped.discard(name)
        with self._lock:
            jobs = [task for task in self.tasks if task.queue_name == name]
            for task in jobs:
                if task.status == "paused":
                    task.status = "queued"
                    task._persist_job(status="queued")
        return True

    def stop_queue(self, name: str, *, manual: bool = True) -> bool:
        queue = self.store.get_queue(name)
        if not queue:
            return False
        if not self.store.update_queue(queue["id"], running=0,
                                       manual_stopped=int(manual or
                                                          name in self._manual_stop)):
            return False
        self._queue_running[name] = False
        if manual:
            self._manual_stop.add(name)
            self._auto_running.discard(name)
        with self._lock:
            for task in self.tasks:
                if task.queue_name != name:
                    continue
                if task.status == "downloading":
                    task.pause()
                elif task.status == "queued":
                    task.status = "paused"
                    task._persist_job(status="paused")
        return True

    def request_resume(self, task_id: str) -> bool:
        """Resume one job through the queue scheduler instead of bypassing it.

        The job becomes queued; the scheduler starts it only when its queue is
        running and both the per-queue and global file limits have room.
        """
        with self._lock:
            task = next((item for item in self.tasks if item.id == task_id), None)
            if not task or task.status == "completed":
                return False
            was_error = task.status in ("error", "canceled")
            if was_error:
                task._cancel.clear()
                task._paused.clear()
                task._done.clear()
                task._refresh_attempted = False
                task.error = ""
                task.error_code = ""
                task._controller = None
            # An explicit Resume overrides a stale per-job start time.
            task.scheduled_start = None
            task.scheduled_end = None
            task.status = "queued"
            task._persist_job(status="queued")
            queue_name = task.queue_name
            expected_queue = task.queue_id
        if was_error and queue_name and expected_queue is not None:
            # A retry goes after the remaining pending files, above errors.
            self.store.move_to_pending_bottom(task_id, expected_queue)
            self._sync_positions(queue_name)
        if queue_name and not self._queue_running.get(queue_name, True):
            # Start only this file, not every paused member of a stopped queue.
            self._resume_override.add(task_id)
        return True

    def start_requested(self, task_id: str) -> bool:
        """Start only this requested job now, without releasing its queue."""
        with self._lock:
            task = next((item for item in self.tasks if item.id == task_id), None)
            if not task or task.status != "queued":
                return False
            if (not self._queue_running.get(task.queue_name, True) and
                    task_id not in self._resume_override):
                return False
            active = [item for item in self.tasks
                      if item.status in ("downloading", "probing")]
            in_queue = sum(item.queue_name == task.queue_name for item in active)
            if (len(active) >= max(1, self.max_concurrent) or
                    in_queue >= self.queues.get(task.queue_name, self.max_concurrent)):
                return False
            self._resume_override.discard(task_id)
            task.start()
            return True

    def _schedule_wants_running(self, name: str, now: float) -> bool:
        schedule = self._queue_schedules.get(name) or {}
        if not schedule or not schedule.get("enabled", True):
            return False
        mode = schedule.get("mode", "once")
        if mode == "once":
            start = schedule.get("start_at")
            try:
                start = float(start) if start not in (None, "") else None
            except (TypeError, ValueError):
                start = None
            if start is None or now < start:
                return False
            stop = schedule.get("stop_at")
            try:
                stop = float(stop) if stop not in (None, "") else None
            except (TypeError, ValueError):
                stop = None
            return not stop or now <= stop
        # Daily / selected weekdays use local wall-clock windows.
        try:
            start_time = dt_time_from_text(schedule.get("time") or "00:00")
        except ValueError:
            return False
        if not start_time:
            return False
        stop_text = schedule.get("stop_time") or ""
        try:
            stop_time = dt_time_from_text(stop_text) if stop_text else None
        except ValueError:
            stop_time = None
        current = time.localtime(now)
        minutes = current.tm_hour * 60 + current.tm_min
        start_minutes = start_time.hour * 60 + start_time.minute
        days = schedule.get("days")
        selected = set(days) if isinstance(days, list) and days else set(range(7))
        # Python's weekday(): Monday=0; IDM's checkboxes are also Mon..Sun.
        weekday = time.localtime(now).tm_wday
        if stop_time is None:
            return weekday in selected and minutes >= start_minutes
        stop_minutes = stop_time.hour * 60 + stop_time.minute
        if stop_minutes >= start_minutes:
            return weekday in selected and start_minutes <= minutes < stop_minutes
        # Window crosses midnight: today's tail or yesterday's spill-over.
        if minutes >= start_minutes:
            return weekday in selected
        previous = (weekday - 1) % 7
        return previous in selected and minutes < stop_minutes

    def _stop_due(self, name: str, schedule: dict, now: float) -> bool:
        """Whether a one-time scheduled stop time has been reached."""
        stop = schedule.get("stop_at")
        if stop in (None, ""):
            return False
        try:
            stop_at = float(stop)
        except (TypeError, ValueError):
            return False
        start = schedule.get("start_at")
        try:
            start_at = float(start) if start not in (None, "") else None
        except (TypeError, ValueError):
            start_at = None
        return now >= stop_at and (start_at is None or now >= start_at)

    def _apply_queue_schedules(self, now: float) -> None:
        for name in list(self._queue_schedules):
            schedule = self._queue_schedules.get(name) or {}
            if schedule.get("enabled") and self._stop_due(name, schedule, now):
                if self._queue_running.get(name, False) and name not in self._schedule_stopped:
                    self.stop_queue(name, manual=False)
                    self._schedule_stopped.add(name)
                continue
            if not schedule.get("enabled"):
                if name in self._auto_running:
                    self.stop_queue(name, manual=False)
                    self._auto_running.discard(name)
                continue
            if name in self._manual_stop:
                # A user's explicit Stop wins until they press Start.
                continue
            wants = self._schedule_wants_running(name, now)
            if not self._queue_running.get(name, True):
                if wants:
                    self.start_queue(name, manual=False)
                    self._auto_running.add(name)
            elif name in self._auto_running and not wants:
                # Stop only queues the schedule itself started.
                self.stop_queue(name, manual=False)
                self._auto_running.discard(name)

    def _reconcile_schedules_on_start(self, now: float) -> None:
        """Apply persisted schedule windows once, without duplicate firing."""
        for name, schedule in list(self._queue_schedules.items()):
            if not schedule.get("enabled"):
                continue
            if name in self._manual_stop:
                continue
            wants = self._schedule_wants_running(name, now)
            if schedule.get("start_on_startup") and (
                    not schedule.get("enabled") or wants):
                if not self._queue_running.get(name, True):
                    self.start_queue(name, manual=False)
                self._auto_running.add(name)
                if not schedule.get("enabled"):
                    continue
            if not wants and self._queue_running.get(name, True):
                # Queues are created running; a scheduled queue outside its
                # window must not download until the window opens.
                self.stop_queue(name, manual=False)
                self._auto_running.discard(name)

    def _start_queued(self, now: float) -> None:
        with self._lock:
            queued = [t for t in self.tasks if t.status == "queued"]
        queued.sort(key=lambda task: (
            task.queue_position if task.queue_position is not None else 10**9,
            task.created_at))
        active_total = sum(1 for task in self.tasks
                           if task.status in ("downloading", "probing"))
        for task in queued:
            if task.scheduled_start and task.scheduled_start > now:
                continue
            if task.scheduled_end and task.scheduled_end < now:
                task.status = "canceled"
                task._persist_job()
                continue
            if not task.queue_name:
                continue
            if (not self._queue_running.get(task.queue_name, True) and
                    task.id not in self._resume_override):
                continue
            limit = self.queues.get(task.queue_name, self.max_concurrent)
            active = sum(1 for item in self.tasks
                         if item.queue_name == task.queue_name and
                         item.status in ("downloading", "probing"))
            if active >= limit or active_total >= max(1, self.max_concurrent):
                continue
            self._resume_override.discard(task.id)
            task.start()
            active_total += 1

    def _detach_completed_members(self) -> None:
        """Reconcile completion membership after a crash or missed callback.

        Completed downloads never belong to a queue, in *any* queue type.  The
        completed row, its output and its chunks are left untouched.
        """
        self.store.detach_completed_jobs()
        with self._lock:
            for task in self.tasks:
                if task.status == "completed" and (
                        task.queue_name or task.queue_id is not None or
                        task.queue_position is not None):
                    task.queue_name = ""
                    task.queue_id = None
                    task.queue_position = None

    def _retire_completed_from_one_time_queues(self) -> None:
        """Legacy alias; completion now detaches members from every queue."""
        self._detach_completed_members()

    def set_queue_kind(self, name: str, kind: str) -> bool:
        queue = self.store.get_queue(name)
        if not queue:
            return False
        return self.store.update_queue(queue["id"], kind="sync" if kind == "sync" else "download")

    def _process_sync_checks(self, now: float) -> None:
        for row in self.store.list_sync_due(now)[:2]:
            if row["id"] in self._sync_in_progress:
                continue
            self._sync_in_progress.add(row["id"])
            threading.Thread(target=self._check_sync_task, args=(row,),
                              daemon=True, name="mydm-sync-check").start()

    def _check_sync_task(self, row: dict) -> None:
        task = self.get_task(row["id"])
        interval = 3600
        etag = last_modified = ""
        changed = False
        try:
            queue = self.store.get_queue(row.get("queue_id") or row.get("queue_name") or "")
            if queue:
                try:
                    interval = max(60, int((queue.get("schedule") or {}).get(
                        "sync_interval", 3600) or 3600))
                except (TypeError, ValueError):
                    interval = 3600
            headers = {"User-Agent": DEFAULT_UA, "Range": "bytes=0-0",
                       "Accept-Encoding": "identity"}
            if task and task.etag:
                headers["If-None-Match"] = task.etag
            if task and task.last_modified and not task.ignore_last_modified:
                headers["If-Modified-Since"] = task.last_modified
            request = urllib.request.Request(row["url"], headers=headers)
            with urllib.request.urlopen(request, timeout=20) as response:
                status = getattr(response, "status", 200)
                etag = response.headers.get("ETag", "")
                last_modified = response.headers.get("Last-Modified", "")
                content_range = response.headers.get("Content-Range", "")
                if content_range and "/" in content_range:
                    total = int(content_range.rsplit("/", 1)[-1])
                else:
                    total = int(response.headers.get("Content-Length", 0) or 0)
                response.read(1)
                if status != 304:
                    changed = bool((
                        (task and task.etag and etag and task.etag != etag) or
                        (task and not task.ignore_last_modified and
                         task.last_modified and last_modified and
                         task.last_modified != last_modified) or
                        (task and task.total_size and total and
                         task.total_size != total)))
        except Exception:  # noqa: BLE001 - a failed check keeps the old file
            changed = False
        finally:
            self._sync_in_progress.discard(row["id"])
        if not changed:
            self.store.update_sync_check(row["id"], time.time() + interval,
                                         etag, last_modified)
            return
        if task is not None:
            self._reset_sync_task(task)

    def _reset_sync_task(self, task: DownloadTask) -> None:
        """Replace a changed sync file from scratch, keeping a dated backup."""
        try:
            if task.final_path and os.path.isfile(task.final_path):
                backup = f"{task.final_path}.bak-{time.strftime('%Y%m%d-%H%M%S')}"
                shutil.copy2(task.final_path, backup)
            if task._seg_dir and os.path.isdir(task._seg_dir):
                for entry in os.listdir(task._seg_dir):
                    try:
                        os.remove(os.path.join(task._seg_dir, entry))
                    except OSError:
                        pass
            self.store.delete_segments(task.id)
        except OSError:
            pass
        with self._lock:
            task.segments = []
            task.status = "queued"
            task.error = ""
            task.error_code = ""
            task._refresh_attempted = False
            task._cancel.clear()
            task._paused.clear()
            task._done.clear()
            task._controller = None
        task._persist_job(status="queued")
        self._notify_task(task)

    def _scheduler_loop(self) -> None:
        while not self._stop.wait(0.5):
            current = time.time()
            if not self._startup_schedule_checked:
                self._startup_schedule_checked = True
                self._reconcile_schedules_on_start(current)
            self._apply_queue_schedules(current)
            self._detach_completed_members()
            self._process_sync_checks(current)
            self._start_queued(current)

    def add(
        self,
        url: str,
        filename: str | None = None,
        headers: dict | None = None,
        threads: int | None = None,
        dest_dir: str | None = None,
        *,
        queue_name: str = "Default",
        speed_limit: float = 0.0,
        scheduled_start: float | None = None,
        scheduled_end: float | None = None,
        category: str = "General",
        checksum: dict | None = None,
        media: bool = False,
        source_url: str | None = None,
        description: str = "",
        capture_id: str = "",
    ) -> DownloadTask:
        if capture_id:
            existing = self.store.find_job_by_capture_id(capture_id)
            if existing:
                with self._lock:
                    task = next((item for item in self.tasks
                                 if item.id == existing["id"]), None)
                if task:
                    return task
        if dest_dir is None:
            dest_dir, category = self.destination_for(filename or filename_from_url(url),
                                                      category, url)
        chosen_threads = (threads_for_host(self.host_threads, url, self.threads)
                          if threads is None else threads)
        queue_name = str(queue_name or "Default")
        queue = self.get_queue(queue_name)
        if not queue:
            queue = self.create_queue(queue_name,
                                      self.queues.get(queue_name, self.max_concurrent))
        position = None
        if queue:
            queue_name = queue["name"]
            position = len([task for task in self.tasks
                            if task.queue_name == queue_name])
        task = DownloadTask(
            url=url, dest_dir=dest_dir,
            filename=filename, threads=chosen_threads or self.threads,
            headers=headers, on_update=self.on_update,
            on_transition=self._handle_transition,
            store=self.store, rate_limiter=self.rate_limiter,
            category_router=self.category_router,
            queue_name=queue_name, queue_id=queue["id"] if queue else None,
            queue_position=position, speed_limit=speed_limit,
            scheduled_start=scheduled_start, scheduled_end=scheduled_end,
            category=category, checksum=checksum,
            media=media, source_url=source_url, description=description,
            capture_id=capture_id,
            temp_dir=self.temp_dir, site_logins=self.site_logins,
            host_threads=self.host_threads,
            ignore_last_modified=self.ignore_last_modified,
            use_server_date=self.use_server_date,
        )
        with self._lock:
            self.tasks.append(task)
        task._persist_job(status="queued")
        return task

    def destination_for(self, filename: str, category: str = "General",
                        url: str = "") -> tuple[str, str]:
        """Choose an existing Downloads category folder before writing chunks."""
        inferred, _ = self.category_router.route(filename, url)
        selected = category if category != "General" else inferred
        if selected == "Archives":
            selected = "Compressed"
        folders = {"Archives": "Compressed", "Compressed": "Compressed",
                    "Video": "Video", "Music": "Music", "Programs": "Programs",
                    "Documents": "Documents", "Images": "Images"}
        rule = next((r for r in self.category_router.rules
                     if r.get("name") == selected), None)
        folder = rule.get("folder") if rule else folders.get(selected)
        if folder:
            base = os.path.abspath(self.dest_dir)
            target = os.path.abspath(os.path.join(base, folder))
            # Category properties promise a folder beneath the download root.
            # Do not let a malformed config redirect an automatic download.
            try:
                if os.path.commonpath((base, target)) == base:
                    return target, selected
            except ValueError:  # different Windows drive
                pass
        return self.dest_dir, selected

    def get_task(self, task_id: str) -> DownloadTask | None:
        with self._lock:
            return next((t for t in self.tasks if t.id == task_id), None)

    def list_tasks(self, *, segments: bool = True) -> list[dict]:
        with self._lock:
            return [t.to_dict(segments=segments) for t in self.tasks]

    def control(self, task_id: str, action: str, **kwargs) -> bool:
        task = self.get_task(task_id)
        if not task:
            return False
        if action == "refresh_url" and "url" in kwargs:
            task.refresh_url(kwargs["url"], kwargs.get("headers"))
            return True
        if action == "speed" and "rate" in kwargs:
            task.speed_limit = float(kwargs["rate"])
            self.rate_limiter.set_job(task.id, task.speed_limit)
            return True
        if action == "refresh":
            return bool(task.refresh_from_source())
        {
            "pause": task.pause,
            "resume": lambda: self.request_resume(task.id),
            "cancel": task.cancel,
            "remove": lambda: task.remove(keep_files=kwargs.get("keep_files", False)),
        }.get(action, lambda: None)()
        if action == "remove":
            with self._lock:
                if task in self.tasks:
                    self.tasks.remove(task)
        return True

    def set_threads(self, count: int) -> int:
        """Apply a new connection count to the engine and every existing job."""
        value = max(1, min(32, int(count or 8)))
        self.threads = value
        for task in self.tasks:
            task.thread_count = value
            task._persist_job()
        return value

    def set_global_speed(self, rate: float) -> None:
        self.rate_limiter.set_global(rate)

    def shutdown(self) -> None:
        """Stop cleanly but keep every job resumable on the next launch."""
        self._stop.set()
        for task in self.tasks:
            if task.status == "downloading":
                task.pause()
            elif task.status == "queued" and not task.scheduled_start:
                task.status = "paused"
            # Workers may still be parked; the in-memory segment watermarks
            # plus chunk files are enough to resume.  Persist current state
            # explicitly so a closed app never forgets its downloads.
            if task._segments_dirty:
                task._persist_segments()
                task._segments_dirty = False
            if task.status not in ("completed", "error", "canceled"):
                task._persist_job()
        self.store.close()
