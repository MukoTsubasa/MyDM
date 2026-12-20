"""Live Stage AP eligibility probe against an isolated native preview/DB."""

import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import threading
import unittest
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


EXE = Path(os.environ.get("MYDM_NATIVE_TEST_EXE", "missing-native-preview"))
BODY = (bytes(range(256)) * 4096)  # 1 MiB: eligible for segmented transfer


class Origin(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.seen.append({
            "path": self.path, "range": self.headers.get("Range"),
            "referer": self.headers.get("Referer"),
            "host": self.headers.get("Host"), "peer": self.client_address[0],
        })
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", self.server.redirect_to)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        requested = self.headers.get("Range", "")
        if requested.startswith("bytes=") and not self.server.ignore_range:
            try:
                left, right = requested[6:].split("-", 1)
                start = int(left)
                end = int(right) if right else len(BODY) - 1
            except ValueError:
                self.send_error(416)
                return
            if start > end or end >= len(BODY):
                self.send_error(416)
                return
            data = BODY[start:end + 1]
            self.send_response(206)
            content_range = (f"bytes 1-1/{len(BODY)}"
                             if self.path == "/bad-range" and requested == "bytes=0-0"
                             else f"bytes {start}-{end}/{len(BODY)}")
            self.send_header("Content-Range", content_range)
        else:
            data = BODY
            self.send_response(200)
        self.send_header("ETag", '"ap-segment-v1"')
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass  # a refused 200 probe closes without downloading its body

    def log_message(self, *_args):
        pass


@unittest.skipUnless(os.name == "nt" and EXE.is_file(),
                     "set MYDM_NATIVE_TEST_EXE to an isolated Windows preview")
class PinnedSegmentProbeLiveTests(unittest.TestCase):
    def setUp(self):
        isolated = Path(tempfile.gettempdir()) / "opencode"
        self.temp = tempfile.TemporaryDirectory(
            prefix="mydm-ap-probe-", dir=isolated if isolated.is_dir() else None)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.env = os.environ.copy()
        self.env.pop("MYDM_NATIVE_ALLOW_PRIVATE_HOSTS", None)
        for name in ("APPDATA", "LOCALAPPDATA", "USERPROFILE"):
            folder = self.root / name
            folder.mkdir()
            self.env[name] = str(folder)
        self.db = self.root / "state.sqlite3"
        run = subprocess.run((str(EXE), "--recover", str(self.db)),
                             env=self.env, capture_output=True, timeout=20)
        self.assertEqual(run.returncode, 0, run.stderr)

    def origin(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Origin)
        server.seen = []
        server.ignore_range = False
        server.redirect_to = "/file"
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def resume(self, url, origin="manual", headers=""):
        target = self.root / "target.bin"
        with closing(sqlite3.connect(self.db)) as db:
            with db:
                row = db.execute(
                    "INSERT INTO native_jobs(url,filename,path,status,origin,headers) "
                    "VALUES(?,?,?,'paused',?,?)",
                    (url, target.name, str(target), origin, headers))
                job = row.lastrowid
        run = subprocess.run(
            (str(EXE), "--resume", str(job), str(self.db)),
            env=self.env, capture_output=True, timeout=45)
        with closing(sqlite3.connect(self.db)) as db:
            count = db.execute(
                "SELECT count(*) FROM native_segments WHERE job_id=?",
                (job,)).fetchone()[0]
        return run, target, count

    def test_manual_lan_probe_and_segmented_bytes_use_literal_peer(self):
        server = self.origin()
        run, target, count = self.resume(
            f"http://127.0.0.1:{server.server_port}/file")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(target.read_bytes(), BODY)
        self.assertGreaterEqual(count, 2)
        self.assertTrue(any(r["range"] == "bytes=0-0" for r in server.seen))
        self.assertTrue(all(r["host"] == f"127.0.0.1:{server.server_port}"
                            and r["peer"] == "127.0.0.1" for r in server.seen))

    def test_captured_private_job_never_reaches_probe_or_transfer(self):
        server = self.origin()
        run, target, count = self.resume(
            f"http://127.0.0.1:{server.server_port}/file",
            origin="captured")
        self.assertNotEqual(run.returncode, 0)
        self.assertFalse(target.exists())
        self.assertEqual(count, 0)
        self.assertEqual(server.seen, [])

    def test_captured_replay_redirect_reprobes_with_origin_only_referer(self):
        first, second = self.origin(), self.origin()
        first.redirect_to = f"http://127.0.0.1:{second.server_port}/file"
        run, target, count = self.resume(
            f"http://127.0.0.1:{first.server_port}/redirect",
            headers="Referer: https://secret.test/private\r\n")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(target.read_bytes(), BODY)
        self.assertGreaterEqual(count, 2)
        self.assertTrue(any(r["range"] == "bytes=0-0" and
                            r["referer"] == "https://secret.test/private"
                            for r in first.seen))
        self.assertTrue(any(r["range"] == "bytes=0-0" for r in second.seen))
        # Captured replay keeps browser-neutral headers, but the page path is
        # never forwarded: a cross-origin hop gets the origin only.
        self.assertTrue(all(r["referer"] == "https://secret.test/"
                            for r in second.seen), second.seen)

    def test_same_origin_redirect_keeps_header_on_one_byte_probe(self):
        server = self.origin()
        run, target, count = self.resume(
            f"http://127.0.0.1:{server.server_port}/redirect",
            headers="Referer: https://secret.test/private\r\n")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(target.read_bytes(), BODY)
        self.assertGreaterEqual(count, 2)
        for path in ("/redirect", "/file"):
            self.assertTrue(any(r["path"] == path and
                                r["range"] == "bytes=0-0" and
                                r["referer"] == "https://secret.test/private"
                                for r in server.seen), server.seen)

    def test_range_ignoring_200_cannot_enable_segments(self):
        server = self.origin()
        server.ignore_range = True
        run, target, count = self.resume(
            f"http://127.0.0.1:{server.server_port}/file")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(target.read_bytes(), BODY)
        self.assertEqual(count, 0)
        self.assertTrue(any(r["range"] == "bytes=0-0" for r in server.seen))

    def test_invalid_206_cannot_enable_segments(self):
        server = self.origin()
        run, target, count = self.resume(
            f"http://127.0.0.1:{server.server_port}/bad-range")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(target.read_bytes(), BODY)
        self.assertEqual(count, 0)
        self.assertTrue(any(r["range"] == "bytes=0-0" for r in server.seen))


if __name__ == "__main__":
    unittest.main()
