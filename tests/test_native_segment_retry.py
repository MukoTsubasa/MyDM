"""Segmented transfers must retry transient 503s instead of failing the job.

Some CDNs accept only a limited number of concurrent connections and answer
the excess segment requests with 503 (observed in the wild). The Python
engine retries those workers with backoff; the native segmented path must do
the same rather than marking the whole job error on the first refusal.
"""

import os
import pathlib
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


EXE = pathlib.Path(os.environ.get("MYDM_NATIVE_TEST_EXE") or
                   pathlib.Path(__file__).resolve().parents[1] /
                   "native" / "out" / "MyDMNative.exe")
BODY = (b"segment-retry-body" * 120000)[:2_000_000]
ETAG = '"retry-v1"'


class FlakyRangeHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        range_header = self.headers.get("Range", "")
        if range_header == "bytes=0-0":
            self.send_response(206)
            self.send_header("Content-Range", f"bytes 0-0/{len(BODY)}")
            self.send_header("Content-Length", "1")
            self.send_header("ETag", ETAG)
            self.end_headers()
            self.wfile.write(BODY[:1])
            return
        start = int(range_header.split("=")[1].split("-")[0])
        with self.server.lock:
            attempt = self.server.attempts.get(start, 0) + 1
            self.server.attempts[start] = attempt
        if attempt == 1:
            self.send_response(503)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        # Subsequent attempts serve the real slice.
        bounds = range_header.split("=")[1].split("-")
        end = int(bounds[1]) if bounds[1] else len(BODY) - 1
        data = BODY[start:end + 1]
        self.send_response(206)
        self.send_header("Content-Range", f"bytes {start}-{end}/{len(BODY)}")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("ETag", ETAG)
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_args):
        pass


@unittest.skipUnless(os.name == "nt" and EXE.exists(), "native preview unavailable")
class NativeSegmentRetryTests(unittest.TestCase):
    def test_first_attempt_503_per_segment_still_completes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = pathlib.Path(temporary)
            server = ThreadingHTTPServer(("127.0.0.1", 0), FlakyRangeHandler)
            server.attempts = {}
            server.lock = threading.Lock()
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            target = root / "flaky.bin"
            db = root / "state.sqlite3"
            url = f"http://127.0.0.1:{server.server_port}/flaky.bin"
            fixture_env = dict(os.environ, MYDM_NATIVE_ALLOW_PRIVATE_HOSTS="1")
            result = subprocess.run(
                (str(EXE), "--download", url, str(target), str(db)),
                timeout=60, check=False, env=fixture_env)
            self.assertEqual(result.returncode, 0)
            self.assertEqual(target.read_bytes(), BODY)
            # Every segment start really was refused once before succeeding.
            self.assertTrue(server.attempts)
            self.assertTrue(all(count >= 2 for count in server.attempts.values()))
