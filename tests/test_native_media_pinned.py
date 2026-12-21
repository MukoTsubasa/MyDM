"""End-to-end media transport checks against an isolated native preview.

The TLS identity-before-request fixture lives in test_native_download_pinned_hop:
it uses an in-memory, test-only root (never a Windows trust-store change).
"""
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
TEMP = Path(os.environ.get("LOCALAPPDATA", tempfile.gettempdir())) / "Temp" / "opencode"
if not TEMP.is_dir():
    TEMP = Path(tempfile.gettempdir()) / "opencode"


class MediaOrigin(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.seen.append((self.path, self.headers.get("Host"),
                                 self.client_address[0], self.headers.get("Referer"),
                                 self.headers.get("Range")))
        path = self.path
        if path == "/hls.m3u8":
            body = b'#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="key"\nseg.ts\n#EXT-X-ENDLIST\n'
            # The key is deliberately invalid (short); other tests use a clear variant.
        elif path == "/clear.m3u8":
            body = b"#EXTM3U\nseg.ts\n#EXT-X-ENDLIST\n"
        elif path == "/seg.ts":
            body = b"HLS"
        elif path == "/dash.mpd":
            body = (b'<MPD><Period><AdaptationSet><Representation bandwidth="50">'
                    b'<SegmentList><Initialization sourceURL="init.mp4"/>'
                    b'<SegmentURL media="piece.m4s" mediaRange="2-4"/>'
                    b'</SegmentList></Representation></AdaptationSet></Period></MPD>')
        elif path == "/init.mp4":
            body = b"INIT"
        elif path == "/piece.m4s":
            if self.headers.get("Range") and self.server.refuse_range:
                self.send_response(416)
                self.send_header("Content-Range", "bytes */8")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if self.server.redirect_to:
                self.send_response(302)
                self.send_header("Location", self.server.redirect_to)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            body = b"01SEG567"
            if self.headers.get("Range") == "bytes=2-4" and not self.server.ignore_range:
                self.send_response(206)
                self.send_header("Content-Range",
                                 "bytes 0-2/8" if self.server.bad_range else "bytes 2-4/8")
                body = b"SEG"
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, *_args):
        pass


@unittest.skipUnless(os.name == "nt" and EXE.is_file(),
                     "set MYDM_NATIVE_TEST_EXE to a disposable Windows preview")
class NativeMediaPinnedTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(
            prefix="mydm-ap-media-", dir=TEMP if TEMP.is_dir() else None)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.env = os.environ.copy()
        self.env.pop("MYDM_NATIVE_ALLOW_PRIVATE_HOSTS", None)
        for name in ("APPDATA", "LOCALAPPDATA", "USERPROFILE"):
            folder = self.root / name
            folder.mkdir()
            self.env[name] = str(folder)
        self.db = self.root / "state.sqlite3"
        proc = subprocess.run((str(EXE), "--recover", str(self.db)),
                              env=self.env, capture_output=True, timeout=20)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def origin(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), MediaOrigin)
        server.seen = []
        server.redirect_to = None
        server.ignore_range = False
        server.bad_range = False
        server.refuse_range = False
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def resume(self, url, filename, origin="manual", headers=""):
        target = self.root / filename
        with closing(sqlite3.connect(self.db)) as db:
            with db:
                job = db.execute(
                    "INSERT INTO native_jobs(url,filename,path,status,origin,headers) "
                    "VALUES(?,?,?,'paused',?,?)",
                    (url, filename, str(target), origin, headers)).lastrowid
        proc = subprocess.run((str(EXE), "--resume", str(job), str(self.db)),
                              env=self.env, capture_output=True, timeout=35)
        return proc, target

    def test_clear_hls_and_dash_use_literal_peer(self):
        server = self.origin()
        for path, filename, expected in (
                ("/clear.m3u8", "clear.ts", b"HLS"),
                ("/dash.mpd", "dash.mp4", b"INITSEG")):
            with self.subTest(path=path):
                url = f"http://127.0.0.1:{server.server_port}{path}"
                proc, target = self.resume(url, filename)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(target.read_bytes(), expected)
        self.assertTrue(any(r[4] == "bytes=2-4" for r in server.seen))
        self.assertTrue(all(r[1] == f"127.0.0.1:{server.server_port}" and
                            r[2] == "127.0.0.1" for r in server.seen), server.seen)

    def test_private_captured_even_without_capture_id_is_refused_before_network(self):
        server = self.origin()
        proc, target = self.resume(
            f"http://127.0.0.1:{server.server_port}/clear.m3u8",
            "captured.ts", origin="captured")
        self.assertNotEqual(proc.returncode, 0)
        self.assertFalse(target.exists())
        self.assertEqual(server.seen, [])

    def test_cross_origin_segment_redirect_keeps_range_but_not_capture_header(self):
        first, second = self.origin(), self.origin()
        first.redirect_to = f"http://127.0.0.1:{second.server_port}/piece.m4s"
        url = f"http://127.0.0.1:{first.server_port}/dash.mpd"
        proc, target = self.resume(url, "redirect.mp4",
                                   headers="Referer: https://private.example/secret\r\n")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(target.read_bytes(), b"INITSEG")
        self.assertTrue(any(r[0] == "/piece.m4s" and r[3] and
                            r[4] == "bytes=2-4" for r in first.seen))
        self.assertEqual(len(second.seen), 1)
        self.assertEqual(second.seen[0][3:], (None, "bytes=2-4"))
        self.assertEqual(second.seen[0][2], "127.0.0.1")

    def test_wrong_range_or_ignored_range_cannot_assemble_dash(self):
        for mode in ("bad_range", "ignore_range"):
            with self.subTest(mode=mode):
                server = self.origin()
                setattr(server, mode, True)
                proc, target = self.resume(
                    f"http://127.0.0.1:{server.server_port}/dash.mpd",
                    mode + ".mp4")
                self.assertNotEqual(proc.returncode, 0)
                self.assertFalse(target.exists())
                self.assertTrue(any(r[4] == "bytes=2-4" for r in server.seen))

    def test_range_refusing_segment_server_falls_back_from_start(self):
        # A CDN that answers the Range with 416 may still serve the whole
        # segment; the wanted slice is cut locally, never a truncated body.
        server = self.origin()
        server.refuse_range = True
        proc, target = self.resume(
            f"http://127.0.0.1:{server.server_port}/dash.mpd", "norange.mp4")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(target.read_bytes(), b"INITSEG")
        self.assertTrue(any(r[4] == "bytes=2-4" for r in server.seen))
        self.assertTrue(any(r[0] == "/piece.m4s" and r[4] is None
                            for r in server.seen))


if __name__ == "__main__":
    unittest.main()
