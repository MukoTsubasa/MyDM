"""Bounded local reproductions of transport regressions."""

import os
import re
import sys
import tempfile
import threading
import time
import types
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from core import DownloadEngine, Segment
from core.downloader import MAX_SEGMENTS, DownloadTask
from core.media import _decrypt, download_media, parse_m3u8, parse_mpd
from core.ratelimit import TokenBucket
from tiny_http_server import PAYLOAD as RANGE_PAYLOAD, TinyServer


PAYLOAD = (b"no-length payload" * 8192)


class StreamHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    length_header = False

    def log_message(self, *_args):
        pass

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        if self.length_header:
            self.send_header("Content-Length", str(len(PAYLOAD)))
        self.end_headers()
        self.wfile.write(PAYLOAD)


class ExpiringHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    refused = 0

    def log_message(self, *_args):
        pass

    def do_GET(self):
        if self.headers.get("Range") == "bytes=0-65535":
            self.send_response(206)
            self.send_header("Content-Range", "bytes 0-65535/4194304")
            self.send_header("Content-Length", "65536")
            self.end_headers()
            self.wfile.write(b"x" * 65536)
        else:
            type(self).refused += 1
            self.send_response(403)
            self.send_header("Content-Length", "0")
            self.end_headers()


class EdgeValidatorHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    if_range_requests = 0

    def log_message(self, *_args):
        pass

    def do_GET(self):
        if self.headers.get("If-Range"):
            type(self).if_range_requests += 1
            self.send_response(200)
            self.send_header("ETag", '"v1"')
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        match = re.match(r"bytes=(\d+)-(\d+)", self.headers.get("Range", ""))
        start = int(match[1]) if match else 0
        end = min(int(match[2]) if match else len(PAYLOAD) - 1,
                  len(PAYLOAD) - 1)
        body = PAYLOAD[start:end + 1]
        self.send_response(206)
        self.send_header("ETag", '"v1"')
        self.send_header("Content-Range",
                         f"bytes {start}-{end}/{len(PAYLOAD)}")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class PartialRangeHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    payload = PAYLOAD * 3

    def log_message(self, *_args):
        pass

    def do_GET(self):
        match = re.match(r"bytes=(\d+)-(\d+)", self.headers.get("Range", ""))
        start = int(match[1]) if match else 0
        end = min(int(match[2]) if match else len(self.payload) - 1,
                  len(self.payload) - 1)
        size = 65536 if start == 0 else 16384
        body = self.payload[start:min(end + 1, start + size)]
        self.send_response(206)
        self.send_header("Content-Range",
                         f"bytes {start}-{end}/{len(self.payload)}")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class RuntimeFixTests(unittest.TestCase):
    def test_limit_below_read_size_eventually_allows_a_read(self):
        bucket = TokenBucket(100_000)
        done = threading.Event()
        worker = threading.Thread(target=lambda: (bucket.acquire(128 * 1024),
                                                   done.set()), daemon=True)
        worker.start()
        try:
            self.assertTrue(done.wait(2.5), "small rate must not freeze forever")
        finally:
            bucket.set_rate(300_000)
            bucket.wake()
            worker.join(2)

    def test_stream_without_ranges_preserves_every_byte(self):
        for length_header in (False, True):
            with self.subTest(length_header=length_header):
                handler = type("Handler", (StreamHandler,),
                               {"length_header": length_header})
                server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    with tempfile.TemporaryDirectory(prefix="mydm-stream-") as folder:
                        task = DownloadTask(
                            f"http://127.0.0.1:{server.server_port}/stream.bin",
                            folder, threads=2)
                        task.run()
                        self.assertEqual(task.status, "completed", task.error)
                        with open(task.final_path, "rb") as output:
                            self.assertEqual(output.read(), PAYLOAD)
                finally:
                    server.shutdown()
                    server.server_close()
                    thread.join(2)

    def test_restored_partial_byte_count_matches_progress(self):
        with tempfile.TemporaryDirectory(prefix="mydm-restore-") as folder:
            state = os.path.join(folder, "jobs.sqlite3")
            engine = DownloadEngine(folder, state_path=state)
            try:
                task = engine.add("https://example.test/partial.bin",
                                  filename="partial.bin")
                task.status = "paused"
                task.total_size = 100
                task.segments = [Segment(0, 0, 99, current=25)]
                task._seg_dir = os.path.join(folder, "chunks")
                task._part_path = os.path.join(folder, "partial.bin.part")
                task.final_path = os.path.join(folder, "partial.bin")
                os.makedirs(task._seg_dir)
                with open(task._segment_path(task.segments[0]), "wb") as chunk:
                    chunk.write(b"x" * 25)
                task._persist_job()
                task._persist_segments()
                task_id = task.id
            finally:
                engine.shutdown()
            restored_engine = DownloadEngine(folder, state_path=state)
            try:
                restored = restored_engine.get_task(task_id)
                self.assertEqual(restored.downloaded, 25)
                self.assertEqual(restored.progress, .25)
                self.assertNotIn("segments", restored.to_dict(segments=False))
                self.assertIn("segments", restored.to_dict())
            finally:
                restored_engine.shutdown()

    def test_split_and_completed_chunks_merge_byte_identically_after_restart(self):
        with tempfile.TemporaryDirectory(prefix="mydm-split-") as folder:
            with TinyServer() as server:
                state = os.path.join(folder, "jobs.sqlite3")
                engine = DownloadEngine(folder, threads=3, state_path=state)
                try:
                    task = engine.add(server.url, filename="sample.bin")
                    task.status = "paused"
                    task.total_size = len(RANGE_PAYLOAD)
                    task.support_range = True
                    task._part_path = os.path.join(folder, "sample.bin.part")
                    task.final_path = os.path.join(folder, "sample.bin")
                    task._seg_dir = os.path.join(folder, ".mydm-parts", task.id)
                    os.makedirs(task._seg_dir)
                    task.segments = [
                        Segment(0, 0, 299999, current=65000),
                        Segment(1, 600000, len(RANGE_PAYLOAD) - 1,
                                current=len(RANGE_PAYLOAD), status="done"),
                        Segment(2, 300000, 599999, current=340000),
                    ]
                    for segment in task.segments:
                        with open(task._segment_path(segment), "wb") as chunk:
                            chunk.write(RANGE_PAYLOAD[segment.start:segment.current])
                    task._persist_job()
                    task._persist_segments()
                    task_id = task.id
                finally:
                    engine.shutdown()
                restarted = DownloadEngine(folder, threads=3, state_path=state)
                try:
                    restarted.start_queue("Default")
                    restored = restarted.get_task(task_id)
                    self.assertEqual(restored.downloaded, 65000 + 40000 +
                                     len(RANGE_PAYLOAD) - 600000)
                    restored.resume()
                    deadline = time.monotonic() + 12
                    while restored.status not in ("completed", "error") and \
                            time.monotonic() < deadline:
                        time.sleep(.05)
                    self.assertEqual(restored.status, "completed", restored.error)
                    with open(restored.final_path, "rb") as result:
                        self.assertEqual(result.read(), RANGE_PAYLOAD)
                finally:
                    restarted.shutdown()

    def test_missing_chunk_is_refetched_instead_of_trusting_saved_offset(self):
        with tempfile.TemporaryDirectory(prefix="mydm-lost-chunk-") as folder:
            with TinyServer() as server:
                state = os.path.join(folder, "jobs.sqlite3")
                engine = DownloadEngine(folder, state_path=state)
                try:
                    task = engine.add(server.url, filename="sample.bin")
                    task.status = "paused"
                    task.total_size = len(RANGE_PAYLOAD)
                    task.support_range = True
                    task._part_path = os.path.join(folder, "sample.bin.part")
                    task.final_path = os.path.join(folder, "sample.bin")
                    task._seg_dir = os.path.join(folder, ".mydm-parts", task.id)
                    os.makedirs(task._seg_dir)
                    task.segments = [Segment(0, 0, task.total_size - 1,
                                             current=task.total_size,
                                             status="done")]
                    task._persist_job()
                    task._persist_segments()
                    task_id = task.id
                finally:
                    engine.shutdown()
                restarted = DownloadEngine(folder, state_path=state)
                try:
                    restored = restarted.get_task(task_id)
                    self.assertEqual(restored.downloaded, 0)
                    restarted.start_queue("Default")
                    restored.resume()
                    deadline = time.monotonic() + 12
                    while restored.status not in ("completed", "error") and \
                            time.monotonic() < deadline:
                        time.sleep(.05)
                    self.assertEqual(restored.status, "completed", restored.error)
                    with open(restored.final_path, "rb") as result:
                        self.assertEqual(result.read(), RANGE_PAYLOAD)
                finally:
                    restarted.shutdown()

    def test_pause_does_not_wait_for_slow_reader(self):
        with tempfile.TemporaryDirectory(prefix="mydm-pause-") as folder:
            with TinyServer(delay=.025) as server:
                engine = DownloadEngine(folder, threads=2,
                                        state_path=os.path.join(folder, "jobs.sqlite3"))
                try:
                    engine.start_queue("Default")
                    task = engine.add(server.url)
                    deadline = time.monotonic() + 12
                    while not task._responses and time.monotonic() < deadline:
                        time.sleep(.01)
                    self.assertTrue(task._responses)
                    started = time.monotonic()
                    task.pause()
                    self.assertLess(time.monotonic() - started, .5)
                    self.assertEqual(task.status, "paused")
                    task.resume()
                    deadline = time.monotonic() + 15
                    while task.status not in ("completed", "error") and \
                            time.monotonic() < deadline:
                        time.sleep(.05)
                    self.assertEqual(task.status, "completed", task.error)
                finally:
                    engine.shutdown()

    def test_media_workers_park_until_resumed(self):
        running = threading.Event()
        requested = []
        result = []

        class Task:
            def _wait_running(self):
                return running.wait(2)

            def set_media_progress(self, done, total):
                pass

        manifest = "#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:42\n#EXTINF:1,\nclip.ts\n"
        parsed = parse_m3u8(manifest, "https://example.test/media.m3u8")
        self.assertEqual(parsed["media_sequence"], 42)

        def fetch(url, headers):
            requested.append(url)
            return b"segment"

        with tempfile.TemporaryDirectory(prefix="mydm-media-") as folder:
            with patch("core.media.fetch_text", return_value=(
                    manifest, "https://example.test/media.m3u8")), \
                 patch("core.media.fetch_bytes", side_effect=fetch), \
                 patch("core.media.shutil.which", return_value=None):
                worker = threading.Thread(target=lambda: result.append(
                    download_media("https://example.test/media.m3u8", folder,
                                   threads=1, task=Task())), daemon=True)
                worker.start()
                try:
                    self.assertFalse(running.wait(.1))
                    self.assertEqual(requested, [])
                finally:
                    running.set()
                    worker.join(4)
                self.assertFalse(worker.is_alive())
                self.assertEqual(len(result), 1)
                self.assertEqual(len(requested), 1)

    def test_probe_omits_if_range_validator(self):
        with tempfile.TemporaryDirectory(prefix="mydm-validator-") as folder:
            task = DownloadTask("https://example.test/file.bin", folder)
            task.etag = '"old"'
            request = task._request("bytes=0-100", if_range=False)
            self.assertIsNone(request.get_header("If-range"))
            request = task._request("bytes=100-200")
            self.assertEqual(request.get_header("If-range"), '"old"')

    def test_dash_timeline_expands_time_and_base_url(self):
        manifest = """
        <MPD><Period><AdaptationSet>
          <Representation id="video" bandwidth="400000">
            <BaseURL>clips/</BaseURL>
            <SegmentTemplate media="$RepresentationID$-$Time$.m4s" startNumber="7">
              <SegmentTimeline><S t="900" d="100" r="1"/><S d="50"/></SegmentTimeline>
            </SegmentTemplate>
          </Representation>
        </AdaptationSet></Period></MPD>
        """
        self.assertEqual(parse_mpd(manifest, "https://example.test/live/manifest.mpd"),
                         ["https://example.test/live/clips/video-900.m4s",
                          "https://example.test/live/clips/video-1000.m4s",
                          "https://example.test/live/clips/video-1100.m4s"])

    def test_hls_default_iv_uses_playlist_sequence_not_filename(self):
        received = []
        aes = types.SimpleNamespace(
            MODE_CBC=2,
            new=lambda key, mode, iv: (
                received.append(iv) or types.SimpleNamespace(
                    decrypt=lambda data: data)))
        crypto = types.ModuleType("Crypto")
        crypto.__path__ = []
        cipher = types.ModuleType("Crypto.Cipher")
        cipher.AES = aes
        with patch.dict(sys.modules, {"Crypto": crypto, "Crypto.Cipher": cipher}), \
             patch.dict(os.environ, {"MYDM_HLS_KEY": "00" * 16,
                                     "MYDM_HLS_IV": ""}):
            _decrypt(b"content", {"uri": "https://example.test/key", "iv": ""},
                     "https://example.test/clip999.ts", {}, 42)
        self.assertEqual(received, [(42).to_bytes(16, "big")])

    def test_expired_ranges_fail_without_runaway_retries(self):
        ExpiringHandler.refused = 0
        server = ThreadingHTTPServer(("127.0.0.1", 0), ExpiringHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory(prefix="mydm-expired-") as folder:
                task = DownloadTask(
                    f"http://127.0.0.1:{server.server_port}/expired.bin",
                    folder, threads=2)
                controller = threading.Thread(target=task.run, daemon=True)
                controller.start()
                controller.join(5)
                if controller.is_alive():
                    task.cancel()
                    controller.join(2)
                self.assertFalse(controller.is_alive(), "expired link must terminate")
                self.assertEqual(task.status, "error")
                self.assertEqual(task.error_code, "NEEDS_REFRESH")
                self.assertLessEqual(ExpiringHandler.refused, 20)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(2)

    def test_if_range_edge_reply_retries_plain_range(self):
        EdgeValidatorHandler.if_range_requests = 0
        server = ThreadingHTTPServer(("127.0.0.1", 0), EdgeValidatorHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory(prefix="mydm-edge-") as folder:
                task = DownloadTask(
                    f"http://127.0.0.1:{server.server_port}/file.bin",
                    folder, threads=1)
                task.run()
                self.assertEqual(task.status, "completed", task.error)
                self.assertTrue(task.support_range)
                self.assertGreater(EdgeValidatorHandler.if_range_requests, 0)
                with open(task.final_path, "rb") as output:
                    self.assertEqual(output.read(), PAYLOAD)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(2)

    def test_short_reads_that_make_progress_reset_retry_budget(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), PartialRangeHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory(prefix="mydm-short-") as folder:
                task = DownloadTask(
                    f"http://127.0.0.1:{server.server_port}/partial.bin",
                    folder, threads=1)
                task._backoff_delay = lambda _attempt: 0
                task.run()
                self.assertEqual(task.status, "completed", task.error)
                with open(task.final_path, "rb") as output:
                    self.assertEqual(output.read(), PartialRangeHandler.payload)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(2)

    def test_split_requires_ranges_and_respects_segment_cap(self):
        with tempfile.TemporaryDirectory(prefix="mydm-split-limit-") as folder:
            task = DownloadTask("https://example.test/file.bin", folder, threads=4)
            task.segments = [Segment(0, 0, 8_000_000, status="active")]
            task._active_count = 1
            self.assertIsNone(task._split_largest())
            task.support_range = True
            task.segments.extend(
                Segment(index, 8_000_001 + index, 8_000_001 + index,
                        status="done")
                for index in range(1, MAX_SEGMENTS))
            self.assertIsNone(task._split_largest())
