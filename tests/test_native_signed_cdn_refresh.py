"""Signed-CDN progressive video on a local two-origin fixture, up to 6 MB.

Models the shape such pages have in the wild, without contacting any real
site: a durable pre-redirect link on the page host answers 403 without a
Referer and 302-redirects (with one) to a signed CDN link; the CDN link
also requires a Referer, expires (403), and serves a progressive MP4 whose
Content-Disposition and URL carry only opaque storage tokens. The human
name comes from the source page's heading.

Covers, against the real native executable:
  - transfer redirect handling: the redirect-target reprobe must replay
    the filtered captured headers instead of failing headerless;
  - preparation naming: an opaque server name loses to the page title;
  - the File Info size probe across the cross-origin redirect hop;
  - expired signed-link refresh: the fresh candidate is in a different
    URL form (its fingerprint does not match the expired link's token
    identity), so it must be found by probing and matched by known size.

Loopback origins are manual provenance (user-entered URLs), so the
standard build is used. No real site is contacted and no site is named.
"""

import base64
import hashlib
import os
import pathlib
import re
import sqlite3
import subprocess
import tempfile
import threading
import time
import unittest
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

ROOT = pathlib.Path(__file__).resolve().parents[1]
EXE = pathlib.Path(os.environ.get("MYDM_NATIVE_TEST_EXE",
                                 ROOT / "native" / "out" / "MyDMNative.exe"))
SIX_MB = 6 * 1024 * 1024
ETAG = '"fixture-signed-6mb"'
LM = "Wed, 18 Nov 2026 23:41:52 GMT"
TITLE = "Fixture Title | Extra"
EXPECTED_NAME = "Fixture Title - Extra.mp4"
DURABLE_TOKEN = (
    "o6KMsAlshbYnyG1j1I6nhzhNO3W_NhiKINmNd2WBoOh8XespWbENTA3soKaFNwCLerFjry"
    "H6mD5yGvuGAlSaUiXKlcYq8iHTXoLVVicyTQgvx_MtaUY4AfsYU5kEIfA")
CDN_FILE = (
    "lJnLXOgzcoqsxmvYGb4Xy90x_7cS6M7xTChOUR-KTfBZUB6vFBhpsD8tyqyiHp9I8cYiDuy"
    "wtFEVRaomjc62xJ4CbFsjZfpk2xeVWdb3sXN2KPb1J3kWqUOXFIyxLZ5X8rkIG0kcCLkCNwp")
IDENTITY = "1562c64d7683cde45e184d37701758a3c0119"
CD_NAME = IDENTITY + ".mp4"


def acctoken(expires):
    raw = f"{IDENTITY}|{expires}|145500|fixture.test|1||deadbeef"
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def _send(self, code, body=b"", headers=None):
        self.send_response(code)
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_GET(self):
        server = self.server
        parsed = urlparse(self.path)
        port = server.server_port
        if parsed.path == "/watch":
            server.page_hits += 1
            durable = (f"http://127.0.0.1:{port}/get_file/0/{DURABLE_TOKEN}"
                       ".mp4/?v-acctoken=abc")
            body = (
                f"<html><head><title>{TITLE}</title></head><body>"
                f"<h1>{TITLE}</h1>"
                f"<script>var flashvars = {{ video_url: '{durable}', "
                f"postfix: '.mp4' }};</script></body></html>"
            ).encode()
            self._send(200, body, {"Content-Type": "text/html"})
            return
        if parsed.path.startswith("/get_file/"):
            # Durable link: hotlink-protected, needs the source Referer.
            if not self.headers.get("Referer"):
                server.durable_no_referer += 1
                self._send(403)
                return
            server.durable_hits += 1
            location = (
                f"http://localhost:{port}/remote_control.php"
                f"?file={CDN_FILE}.mp4&acctoken={acctoken(int(time.time()) + 3600)}")
            self._send(302, b"", {"Location": location})
            return
        if parsed.path == "/remote_control.php":
            if not self.headers.get("Referer"):
                server.cdn_no_referer += 1
                self._send(403)
                return
            token = parse_qs(parsed.query).get("acctoken", [""])[0]
            try:
                raw = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
                expires = int(raw.decode().split("|")[1])
            except Exception:
                expires = 0
            if expires <= int(time.time()):
                server.cdn_expired += 1
                self._send(403, b"", {"X-Edge-Auth-Status": "expired"})
                return
            data = server.body
            total = len(data)
            start, end = 0, total - 1
            match = re.match(r"bytes=(\d+)-(\d*)", self.headers.get("Range") or "")
            if match:
                start = int(match.group(1))
                if match.group(2):
                    end = min(int(match.group(2)), total - 1)
                chunk = data[start:end + 1]
                self._send(206, chunk, {
                    "Content-Type": "video/mp4",
                    "Content-Range": f"bytes {start}-{end}/{total}",
                    "ETag": ETAG,
                    "Last-Modified": LM,
                    "Content-Disposition": f'inline; filename="{CD_NAME}"',
                })
                return
            self._send(200, data, {
                "Content-Type": "video/mp4",
                "ETag": ETAG,
                "Last-Modified": LM,
                "Content-Disposition": f'inline; filename="{CD_NAME}"',
            })
            return
        self._send(404)


@unittest.skipUnless(os.name == "nt" and EXE.is_file(),
                     "needs Windows and a native build")
class SignedCdnRefreshTests(unittest.TestCase):
    def setUp(self):
        isolated = pathlib.Path(tempfile.gettempdir()) / "opencode"
        self.temp = tempfile.TemporaryDirectory(
            prefix="mydm-signed-cdn-",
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
        self.server.durable_hits = 0
        self.server.durable_no_referer = 0
        self.server.cdn_no_referer = 0
        self.server.cdn_expired = 0
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.port = self.server.server_port
        self.watch = f"http://127.0.0.1:{self.port}/watch"
        self.durable = (f"http://127.0.0.1:{self.port}/get_file/0/"
                        f"{DURABLE_TOKEN}.mp4/?v-acctoken=abc")
        self.expired = (
            f"http://localhost:{self.port}/remote_control.php"
            f"?file={CDN_FILE}.mp4&acctoken={acctoken(int(time.time()) - 10)}")

    def run_exe(self, *args):
        return subprocess.run([str(EXE), *map(str, args)], env=self.env,
                              capture_output=True, timeout=180)

    def insert_job(self, url, filename, *, size=0, validator="", threads=1):
        self.assertEqual(self.run_exe("--clear-completed", self.db).returncode, 0)
        path = self.root / "downloads" / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.db)) as conn:
            cursor = conn.execute(
                "INSERT INTO native_jobs(url,filename,path,status,source_url,"
                "origin,headers,size,validator,threads) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (url, filename, str(path), "paused", self.watch, "manual",
                 f"Referer: {self.watch}\r\n", size, validator, threads))
            conn.commit()
            return cursor.lastrowid

    def job(self, job_id):
        with closing(sqlite3.connect(self.db)) as conn:
            conn.row_factory = sqlite3.Row
            return conn.execute("SELECT * FROM native_jobs WHERE id=?",
                                (job_id,)).fetchone()

    def test_file_info_probe_follows_signed_redirect(self):
        job_id = self.insert_job(self.durable, DURABLE_TOKEN + ".mp4")
        result = self.run_exe("--file-info-probe", job_id, self.db)
        self.assertEqual(result.returncode, 0, f"{result.stderr!r}")
        self.assertEqual(result.stdout.decode().strip(), str(SIX_MB))
        self.assertEqual(self.server.cdn_no_referer, 0)

    def test_durable_download_completes_with_page_title_name(self):
        # Placeholder name (the URL's own token): preparation must rename
        # it to the page title, and the transfer's redirect reprobe must
        # replay the filtered Referer instead of failing headerless.
        job_id = self.insert_job(self.durable, DURABLE_TOKEN + ".mp4")
        result = self.run_exe("--resume", job_id, self.db)
        row = self.job(job_id)
        self.assertEqual(result.returncode, 0,
                         f"{result.stderr!r} row={dict(row)}")
        self.assertEqual(row["status"], "completed", dict(row))
        self.assertEqual(row["size"], SIX_MB)
        self.assertEqual(row["done"], SIX_MB)
        self.assertEqual(row["filename"], EXPECTED_NAME)
        final = pathlib.Path(row["path"])
        self.assertEqual(final.name, EXPECTED_NAME)
        self.assertEqual(final.stat().st_size, SIX_MB)
        self.assertEqual(
            hashlib.sha256(final.read_bytes()).hexdigest(),
            hashlib.sha256(self.server.body).hexdigest())
        self.assertEqual(self.server.cdn_no_referer, 0)
        self.assertEqual(self.server.durable_no_referer, 0)

    def test_segmented_download_completes_with_page_title_name(self):
        # The multi-worker path reprobes the redirect target from every
        # worker; it must replay the filtered headers just like the
        # single-stream path.
        job_id = self.insert_job(self.durable, DURABLE_TOKEN + ".mp4",
                                 threads=8)
        result = self.run_exe("--resume", job_id, self.db)
        row = self.job(job_id)
        self.assertEqual(result.returncode, 0,
                         f"{result.stderr!r} row={dict(row)}")
        self.assertEqual(row["status"], "completed", dict(row))
        self.assertEqual(row["size"], SIX_MB)
        self.assertEqual(row["filename"], EXPECTED_NAME)
        final = pathlib.Path(row["path"])
        self.assertEqual(
            hashlib.sha256(final.read_bytes()).hexdigest(),
            hashlib.sha256(self.server.body).hexdigest())
        self.assertEqual(self.server.cdn_no_referer, 0)
        self.assertEqual(self.server.durable_no_referer, 0)

    def test_expired_signed_link_refreshes_from_source_page(self):
        # The job URL is the expired signed form; the page only offers the
        # durable form, whose fingerprint shares nothing with the expired
        # link's token identity. Refresh must probe and match by size.
        job_id = self.insert_job(self.expired, EXPECTED_NAME,
                                 size=SIX_MB, validator=ETAG)
        result = self.run_exe("--resume", job_id, self.db)
        row = self.job(job_id)
        self.assertEqual(result.returncode, 0,
                         f"{result.stderr!r} row={dict(row)}")
        self.assertEqual(row["status"], "completed", dict(row))
        self.assertEqual(row["size"], SIX_MB)
        self.assertEqual(row["done"], SIX_MB)
        self.assertEqual(row["filename"], EXPECTED_NAME)
        self.assertEqual(row["url"], self.durable)
        final = pathlib.Path(row["path"])
        self.assertEqual(final.stat().st_size, SIX_MB)
        self.assertEqual(
            hashlib.sha256(final.read_bytes()).hexdigest(),
            hashlib.sha256(self.server.body).hexdigest())
        self.assertGreaterEqual(self.server.cdn_expired, 1)
        self.assertGreaterEqual(self.server.page_hits, 1)
        self.assertEqual(self.server.cdn_no_referer, 0)


if __name__ == "__main__":
    unittest.main()
