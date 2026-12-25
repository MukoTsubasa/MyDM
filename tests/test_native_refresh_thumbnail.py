"""A poster thumbnail must never satisfy a media link refresh.

The reported failure: an expired video link, a refresh from its source page,
and a much smaller download starting -- the video's thumbnail.  The page below
offers the thumbnail first (same stem, image MIME, small size); the real fresh
media link follows.  The refresh must keep the video, not install the poster.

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
BODY = bytes((i * 13) % 251 for i in range(256 * 1024))
THUMB = b"\x89PNG\r\n\x1a\n" + b"poster-thumbnail" * 8
ETAG = '"refresh-thumb-fixture"'


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        server = self.server
        parsed = urlparse(self.path)
        if parsed.path == "/page.html":
            server.page_hits += 1
            port = server.server_port
            body = (
                "<html><body>"
                f'<img src="http://127.0.0.1:{port}/thumbs/movie.mp4.png">'
                f'<a href="http://127.0.0.1:{port}/media/movie.mp4?fresh=1">'
                "download</a></body></html>").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if parsed.path == "/thumbs/movie.mp4.png":
            self._send(THUMB, "image/png")
            return
        if parsed.path != "/media/movie.mp4":
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if "fresh" not in parse_qs(parsed.query):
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
        self.send_header("Content-Disposition",
                         'attachment; filename="movie.mp4"')
        self.end_headers()
        self.wfile.write(chunk)

    def _send(self, data, mime):
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("ETag", '"thumb"')
        self.send_header("Accept-Ranges", "bytes")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_args):
        pass


@unittest.skipUnless(os.name == "nt" and EXE.is_file(),
                     "needs Windows and a native build")
class RefreshThumbnailTests(unittest.TestCase):
    def setUp(self):
        isolated = pathlib.Path(tempfile.gettempdir()) / "opencode"
        self.temp = tempfile.TemporaryDirectory(
            prefix="mydm-refresh-thumb-",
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
        self.server.body = BODY
        self.server.page_hits = 0
        self.server.expired_hits = 0
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def run_exe(self, *args):
        return subprocess.run([str(EXE), *map(str, args)], env=self.env,
                              capture_output=True, timeout=120)

    def job(self, job_id):
        with closing(sqlite3.connect(self.db)) as conn:
            conn.row_factory = sqlite3.Row
            return conn.execute("SELECT * FROM native_jobs WHERE id=?",
                                (job_id,)).fetchone()

    def test_thumbnail_is_not_installed_over_the_video(self):
        self.assertEqual(self.run_exe("--clear-completed", self.db).returncode, 0)
        port = self.server.server_port
        target = self.root / "movie.mp4"
        with closing(sqlite3.connect(self.db)) as conn:
            job_id = conn.execute(
                "INSERT INTO native_jobs(url,filename,path,status,source_url,"
                "origin) VALUES(?,?,?,'paused',?,'manual')",
                (f"http://127.0.0.1:{port}/media/movie.mp4", "movie.mp4",
                 str(target), f"http://127.0.0.1:{port}/page.html")).lastrowid
            conn.commit()
        result = self.run_exe("--resume", job_id, self.db)
        row = self.job(job_id)
        self.assertEqual(result.returncode, 0,
                         f"{result.stderr!r} row={dict(row)}")
        self.assertEqual(row["status"], "completed", dict(row))
        self.assertEqual(row["size"], len(BODY), dict(row))
        # The fresh link is the accepted display_url; the original durable URL
        # is preserved and never replaced by a thumbnail signed URL.
        self.assertIn("fresh=1", row["display_url"])
        self.assertNotIn("thumbs", row["display_url"])
        self.assertNotIn("fresh=1", row["url"])
        final = pathlib.Path(row["path"])
        self.assertEqual(final.stat().st_size, len(BODY))
        self.assertGreaterEqual(self.server.page_hits, 1)


if __name__ == "__main__":
    unittest.main()
