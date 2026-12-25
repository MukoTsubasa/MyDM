"""Expired-link refresh end to end on a local server, up to 6 MB.

Simulates an IDM-style refresh: a job's signed link is expired (403), the
captured page is re-fetched, a fresh link is discovered and probed, and the
download completes. Uses a loopback server (origin ``manual`` so the private
host is allowed) and the real native executable, so it needs Windows.

No real site is contacted and no site is named here.
"""

import os
import pathlib
import re
import sqlite3
import subprocess
import tempfile
import threading
import unittest
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

ROOT = pathlib.Path(__file__).resolve().parents[1]
EXE = pathlib.Path(os.environ.get("MYDM_NATIVE_TEST_EXE",
                                 ROOT / "native" / "out" / "MyDMNative.exe"))
SIX_MB = 6 * 1024 * 1024
ETAG = '"kvs-fixture-1"'
SERVER_NAME = ("Claudy ASMR - 14 Nov 2026 - Massage You Need This - "
               "Olympian Tier.mp4")


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        server = self.server
        parsed = urlparse(self.path)
        if parsed.path.startswith("/page"):
            server.page_hits += 1
            port = server.server_port
            link = f"http://127.0.0.1:{port}/media.mp4?fresh=1"
            body = f"<html><body><a href=\"{link}\">download</a></body></html>".encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if parsed.path != "/media.mp4":
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        fresh = "fresh" in parse_qs(parsed.query)
        if not fresh:
            server.expired_hits += 1
            self.send_response(403)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        data = server.body
        total = len(data)
        start, end = 0, total - 1
        match = re.match(r"bytes=(\d+)-(\d*)", self.headers.get("Range") or "")
        if match:
            start = int(match.group(1))
            if match.group(2):
                end = min(int(match.group(2)), total - 1)
            if start > end or start >= total:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{total}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            chunk = data[start:end + 1]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
        else:
            chunk = data
            self.send_response(200)
        self.send_header("Content-Length", str(len(chunk)))
        self.send_header("Content-Type", "video/mp4")
        self.send_header("ETag", ETAG)
        self.send_header("Accept-Ranges", "bytes")
        # The server's own name must win over the URL/query guesses.
        self.send_header("Content-Disposition",
                         f'attachment; filename="{SERVER_NAME}"')
        self.end_headers()
        self.wfile.write(chunk)

    def log_message(self, *_args):
        pass


@unittest.skipUnless(os.name == "nt" and EXE.is_file(),
                     "needs Windows and a native build")
class RefreshSixMegabyteTests(unittest.TestCase):
    def setUp(self):
        isolated = pathlib.Path(tempfile.gettempdir()) / "opencode"
        self.temp = tempfile.TemporaryDirectory(
            prefix="mydm-refresh-6mb-",
            dir=str(isolated) if isolated.is_dir() else None)
        self.addCleanup(self.temp.cleanup)
        self.root = pathlib.Path(self.temp.name)
        self.env = os.environ.copy()
        for key in ("APPDATA", "LOCALAPPDATA", "USERPROFILE"):
            folder = self.root / key
            folder.mkdir()
            self.env[key] = str(folder)
        self.db = self.root / "state.sqlite3"
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.server.body = bytes((i * 7) % 251 for i in range(SIX_MB))
        self.server.page_hits = 0
        self.server.expired_hits = 0
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def run_exe(self, *args):
        return subprocess.run([str(EXE), *map(str, args)], env=self.env,
                              capture_output=True, timeout=120)

    def target(self):
        # Placeholder equal to filename_from_url(url) so preparation may rename.
        return self.root / "media.mp4"

    def insert_job(self):
        self.assertEqual(self.run_exe("--clear-completed", self.db).returncode, 0)
        port = self.server.server_port
        with closing(sqlite3.connect(self.db)) as conn:
            cursor = conn.execute(
                "INSERT INTO native_jobs(url,filename,path,status,source_url,origin) "
                "VALUES(?,?,?,?,?,?)",
                (f"http://127.0.0.1:{port}/media.mp4", "media.mp4",
                 str(self.target()), "paused",
                 f"http://127.0.0.1:{port}/page.html", "manual"))
            conn.commit()
            return cursor.lastrowid

    def job(self, job_id):
        with closing(sqlite3.connect(self.db)) as conn:
            conn.row_factory = sqlite3.Row
            return conn.execute("SELECT * FROM native_jobs WHERE id=?",
                                (job_id,)).fetchone()

    def test_expired_link_is_refreshed_and_six_mb_downloads(self):
        job_id = self.insert_job()
        result = self.run_exe("--resume", job_id, self.db)
        self.assertEqual(result.returncode, 0,
                         f"{result.stderr!r} row={dict(self.job(job_id))} "
                         f"page={self.server.page_hits} expired={self.server.expired_hits}")
        row = self.job(job_id)
        self.assertEqual(row["status"], "completed")
        self.assertEqual(row["size"], SIX_MB)
        self.assertEqual(row["done"], SIX_MB)
        # The original expired link stays the durable row URL; the accepted
        # fresh link is shown/stored as display_url.
        self.assertIn("fresh=1", row["display_url"])
        self.assertNotIn("fresh=1", row["url"])
        # The server's Content-Disposition name is captured, not media.mp4.
        self.assertEqual(row["filename"], SERVER_NAME)
        final = pathlib.Path(row["path"])
        self.assertEqual(final.name, SERVER_NAME)
        self.assertTrue(final.is_file())
        self.assertEqual(final.stat().st_size, SIX_MB)
        # The expired link was hit, then the page was consulted once.
        self.assertGreaterEqual(self.server.expired_hits, 1)
        self.assertEqual(self.server.page_hits, 1)


if __name__ == "__main__":
    unittest.main()
