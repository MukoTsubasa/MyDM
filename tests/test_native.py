"""Optional native-preview smoke tests; do not touch the installed MyDM state."""

import hashlib
import ctypes
import json
import os
import pathlib
import re
import sqlite3
import struct
import subprocess
import tempfile
import threading
import time
import unittest
from contextlib import closing
from ctypes import wintypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

if __package__:
    from .native_capture_fixture import private_host_fixture
else:
    from native_capture_fixture import private_host_fixture


EXE = pathlib.Path(os.environ.get("MYDM_NATIVE_TEST_EXE") or
                   (pathlib.Path(__file__).resolve().parents[1] /
                    "native" / "out" / "MyDMNative.exe"))
DATA = b"native preview download body\n" * 4096
BIG_DATA = bytes(range(256)) * 8192


def find_preview_window(user32, process_id):
    """Find this test's main window even if another preview is already open."""
    user32.FindWindowExW.argtypes = (
        wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR)
    user32.FindWindowExW.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = (
        wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    previous = None
    while True:
        previous = user32.FindWindowExW(
            None, previous, "MyDMNativePreview", None)
        if not previous:
            return None
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(previous, ctypes.byref(pid))
        if pid.value == process_id:
            return previous


def read_bytes_shared(path):
    """Read a just-renamed download, tolerating a brief handle/antivirus lock."""
    deadline = time.monotonic() + 5
    while True:
        try:
            return pathlib.Path(path).read_bytes()
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(.05)


class DownloadHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = BIG_DATA if self.path.startswith("/big") else DATA
        etag = '"native-v2"' if self.path == "/big-changed" else '"native-v1"'
        header = self.headers.get("Range", "")
        self.server.seen_ranges.append(header)
        match = re.fullmatch(r"bytes=(\d+)-(\d*)", header)
        start = int(match[1]) if match else 0
        end = int(match[2]) if match and match[2] else len(body) - 1
        probe = header == "bytes=0-0"
        ranged = bool(match and self.path not in ("/ignore-range", "/big-no-range") and
                      (not self.headers.get("If-Range") or
                       self.headers.get("If-Range") == etag))
        if self.path in ("/bad-range", "/big-bad-range") and not probe:
            ranged = False
        if not ranged:
            start, end = 0, len(body) - 1
        if start >= len(body) or end >= len(body) or end < start:
            self.send_error(416)
            return
        self.send_response(206 if ranged else 200)
        self.send_header("Content-Length", str(end - start + 1))
        if self.path != "/no-validator":
            self.send_header("ETag", etag)
        if ranged:
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(body)}")
        self.end_headers()
        self.wfile.write(body[start:end + 1])

    def log_message(self, *_args):
        pass


class HeaderEchoHandler(BaseHTTPRequestHandler):
    seen = []

    def do_GET(self):
        type(self).seen.append(
            {key.lower(): value for key, value in self.headers.items()})
        if self.headers.get("Range"):
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = DATA
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


class SlowHandler(BaseHTTPRequestHandler):
    """Stream a small file slowly so a job can be paused mid-transfer."""

    chunk = b"s" * 16384
    chunks = 16  # leave time for live UI selection before the transfer ends
    seen = []

    def do_GET(self):
        type(self).seen.append({key.lower(): value
                                for key, value in self.headers.items()})
        if self.headers.get("Range"):
            # The segmented probe needs 206; answering 200 keeps this job on
            # the single-stream path.
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(self.chunk) * self.chunks))
        self.end_headers()
        try:
            for _ in range(self.chunks):
                self.wfile.write(self.chunk)
                self.wfile.flush()
                time.sleep(.25)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            pass

    def log_message(self, *_args):
        pass


class SlowQueueHandler(SlowHandler):
    """Long enough for a two-queue isolation test to stop one mid-transfer."""

    chunks = 24


class GatedHandler(BaseHTTPRequestHandler):
    """Hold responses until the test opens the gate, to observe queue slots."""

    gate = threading.Event()
    entered = threading.Event()

    def do_GET(self):
        # The native engine sends a Range probe first; answer it immediately
        # so the job can enter "downloading", then gate only the data request.
        if not self.headers.get("Range"):
            type(self).entered.set()
            type(self).gate.wait(timeout=5)
        body = DATA
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("ETag", '"gated-v1"')
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


class FlakyHandler(BaseHTTPRequestHandler):
    """Fail on demand so a queued job can exercise retry/backoff."""

    fail = True

    def do_GET(self):
        if type(self).fail:
            self.send_response(500)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(DATA)))
        self.send_header("ETag", '"flaky-v1"')
        self.end_headers()
        self.wfile.write(DATA)

    def log_message(self, *_args):
        pass


class LimitHandler(BaseHTTPRequestHandler):
    """1 MiB always-200 response for measuring the client-side rate cap."""

    body = bytes(range(256)) * 4096

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", str(len(self.body)))
        self.send_header("ETag", '"limit-v1"')
        self.end_headers()
        self.wfile.write(self.body)

    def log_message(self, *_args):
        pass


class ManifestHandler(BaseHTTPRequestHandler):
    """Tiny HLS master/media playlists plus a range-probe target."""

    master = (
        "#EXTM3U\n"
        "#EXT-X-STREAM-INF:BANDWIDTH=800000,RESOLUTION=640x360\n"
        "low.m3u8\n"
        "#EXT-X-STREAM-INF:AVERAGE-BANDWIDTH=400000,BANDWIDTH=500000,"
        "RESOLUTION=1280x720\n"
        "hi.m3u8\n"
    )
    media = "#EXTM3U\n#EXTINF:4.000,\nseg0.ts\n#EXTINF:6.000,\nseg1.ts\n"

    def do_GET(self):
        if self.path == "/master.m3u8":
            body = self.master.encode()
        elif self.path in ("/low.m3u8", "/hi.m3u8"):
            body = self.media.encode()
        elif self.path == "/big.bin":
            if self.headers.get("Range") == "bytes=0-0":
                self.send_response(206)
                self.send_header("Content-Range", "bytes 0-0/1048576")
                self.send_header("Content-Length", "1")
                self.end_headers()
                self.wfile.write(b"x")
                return
            body = DATA
        else:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


def bcrypt_aes_cbc_encrypt(key, iv, data):
    """AES-128-CBC encrypt with PKCS7 padding via Windows BCrypt (test helper)."""
    bcrypt = ctypes.WinDLL("bcrypt", use_last_error=True)
    pad = 16 - (len(data) % 16)
    padded = data + bytes([pad]) * pad
    alg = ctypes.c_void_p()
    handle = ctypes.c_void_p()
    assert bcrypt.BCryptOpenAlgorithmProvider(
        ctypes.byref(alg), "AES", None, 0) == 0
    mode = ctypes.create_unicode_buffer("ChainingModeCBC")
    assert bcrypt.BCryptSetProperty(
        alg, ctypes.c_wchar_p("ChainingMode"), mode, ctypes.sizeof(mode), 0) == 0
    assert bcrypt.BCryptGenerateSymmetricKey(
        alg, ctypes.byref(handle), None, 0,
        (ctypes.c_ubyte * len(key))(*key), len(key), 0) == 0
    out = ctypes.create_string_buffer(len(padded))
    written = ctypes.c_ulong()
    iv_buffer = ctypes.create_string_buffer(iv, 16)
    result = bcrypt.BCryptEncrypt(
        handle, padded, len(padded), None, iv_buffer, 16, out, len(out),
        ctypes.byref(written), 0)
    bcrypt.BCryptDestroyKey(handle)
    bcrypt.BCryptCloseAlgorithmProvider(alg, 0)
    assert result == 0, result
    return out.raw[:written.value]


class MediaHandler(BaseHTTPRequestHandler):
    """HLS master/media playlists, an AES-128 variant and a DASH manifest."""

    seg = [b"segment-zero-ts-data", b"segment-one-ts-data!", b"segment-two-ts"]

    def _send(self, body, content_type="application/octet-stream"):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path
        if path == "/redirect-master.m3u8":
            self.send_response(302)
            self.send_header("Location", "/master.m3u8")
            self.end_headers()
        elif path == "/bad-master.m3u8":
            self.send_response(302)
            self.send_header("Location", "file:///private-target")
            self.end_headers()
        elif path == "/master.m3u8":
            self._send((
                "#EXTM3U\n"
                "#EXT-X-STREAM-INF:BANDWIDTH=100000,RESOLUTION=320x180\n"
                "low.m3u8\n"
                "#EXT-X-STREAM-INF:BANDWIDTH=800000,RESOLUTION=1280x720\n"
                "hi.m3u8\n").encode(), "application/vnd.apple.mpegurl")
        elif path in ("/hi.m3u8", "/low.m3u8", "/media.m3u8"):
            self._send((
                "#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:5\n"
                "#EXTINF:4.000,\nseg0.ts\n#EXTINF:4.000,\nseg1.ts\n"
                "#EXTINF:4.000,\nseg2.ts\n#EXT-X-ENDLIST\n").encode(),
                "application/vnd.apple.mpegurl")
        elif path.startswith("/seg"):
            self._send(self.seg[int(path[4])])
        elif path == "/aes/media.m3u8":
            self._send((
                "#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:7\n"
                '#EXT-X-KEY:METHOD=AES-128,URI="key.bin"\n'
                "#EXTINF:4.000,\nenc0.ts\n#EXTINF:4.000,\nenc1.ts\n"
                "#EXT-X-ENDLIST\n").encode(), "application/vnd.apple.mpegurl")
        elif path == "/aes/key.bin":
            self._send(bytes(range(16)))
        elif path.startswith("/aes/enc"):
            index = int(path[-4])
            iv = (7 + index).to_bytes(16, "big")
            self._send(bcrypt_aes_cbc_encrypt(bytes(range(16)), iv, self.seg[index]))
        elif path == "/dash/manifest.mpd":
            self._send((
                '<MPD><Period duration="PT12S"><AdaptationSet>'
                '<Representation bandwidth="500000">'
                '<SegmentTemplate timescale="1" duration="4" startNumber="1" '
                'media="seg-$Number%03d$.m4s"/>'
                "</Representation></AdaptationSet></Period></MPD>\n").encode(),
                "application/dash+xml")
        elif path.startswith("/dash/seg-"):
            self._send(b"DASHSEG" + path.encode()[-5:-4])
        else:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()

    def log_message(self, *_args):
        pass


class GrabberHandler(BaseHTTPRequestHandler):
    """Two pages of downloadable links for the grabber scan test."""

    def do_GET(self):
        self.server.requests.append((self.path, self.headers["Host"],
                                     self.connection.getsockname()[0]))
        if self.path == "/start":
            self.send_response(302)
            self.send_header("Location", "/index.html")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path == "/index.html":
            body = (
                b"<html><body>"
                b'<a href="/files/archive.zip">Archive download</a>'
                b'<a href="/files/song.mp3">Song</a>'
                b'<img src="/files/photo.jpg">'
                b'<a href="/page2.html">Next page</a>'
                b"</body></html>")
            content_type = "text/html"
        elif self.path == "/page2.html":
            body = (b"<html><body>"
                    b'<a href="/files/doc.pdf">Document</a>'
                    b"</body></html>")
            content_type = "text/html"
        elif self.path.startswith("/files/"):
            body = DATA
            content_type = "application/octet-stream"
        else:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


class LinkInfoHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.requests.append((self.path, self.headers["Host"],
                                     self.headers.get("Range"), self.headers.get("Referer"),
                                     self.connection.getsockname()[0]))
        if self.path == "/redirect-final":
            self.send_response(302)
            self.send_header("Location", "/files/final-name.zip")
            self.end_headers()
            return
        if self.path == "/files/final-name.zip":
            self.send_response(206)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Range", f"bytes 0-15/{len(DATA)}")
            self.send_header("Content-Length", "16")
            self.end_headers()
            self.wfile.write(DATA[:16])
            return
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", self.server.redirect_target)
            self.end_headers()
            return
        if self.path.startswith("/opaque"):
            body = DATA
            self.send_response(206)
            self.send_header("Content-Disposition",
                             "attachment; filename=\"wrong.txt\"; "
                             "filename*=UTF-8''r%C3%A9sum%C3%A9.pdf")
            self.send_header("Content-Type", "application/pdf")
            self.send_header("Content-Range", f"bytes 0-15/{len(body)}")
            self.send_header("Content-Length", "16")
            self.end_headers()
            self.wfile.write(body[:16])
            return
        if self.path == "/nameless":
            body = DATA
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == "/generic":
            body = b"%PDF-" + DATA
            self.send_response(206)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Range", f"bytes 0-15/{len(body)}")
            self.send_header("Content-Length", "16")
            self.end_headers()
            self.wfile.write(body[:16])
            return
        self.send_error(404)

    def log_message(self, *_args):
        pass


class RefreshHandler(BaseHTTPRequestHandler):
    """Expired signed link that becomes valid again through the watch page."""

    def do_GET(self):
        host = f"127.0.0.1:{self.server.server_port}"
        if self.path == "/watch":
            import base64 as _b64
            token = _b64.urlsafe_b64encode(b"movie123|sig").decode().rstrip("=")
            body = (f'<html><script>var source="http://{host}/media/movie.mp4'
                    f'?acctoken={token}";</script></html>').encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path.startswith("/media/movie.mp4"):
            import base64 as _b64
            fresh = _b64.urlsafe_b64encode(b"movie123|sig").decode().rstrip("=")
            if "acctoken=" in self.path and fresh not in self.path:
                self.send_response(403)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            body = DATA
            range_header = self.headers.get("Range", "")
            match = re.fullmatch(r"bytes=(\d+)-(\d*)", range_header)
            start = int(match[1]) if match else 0
            end = int(match[2]) if match and match[2] else len(body) - 1
            reject_from = getattr(self.server, "reject_resume_from", None)
            if reject_from is not None and start >= reject_from:
                self.send_response(403)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(206 if match else 200)
            self.send_header("Content-Length", str(end - start + 1))
            self.send_header("ETag", '"refresh-v2"')
            if match:
                self.send_header("Content-Range",
                                 f"bytes {start}-{end}/{len(body)}")
            self.end_headers()
            self.wfile.write(body[start:end + 1])
            return
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *_args):
        pass


class ConcurrentHandler(BaseHTTPRequestHandler):
    """Hold each response until two requests overlap."""

    lock = threading.Lock()
    active = 0
    peak = 0
    released = threading.Event()

    def do_GET(self):
        cls = type(self)
        with cls.lock:
            cls.active += 1
            cls.peak = max(cls.peak, cls.active)
            if cls.active >= 2:
                cls.released.set()
        cls.released.wait(timeout=5)
        body = DATA
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        with cls.lock:
            cls.active -= 1

    def log_message(self, *_args):
        pass


@unittest.skipUnless(os.name == "nt" and EXE.is_file(), "native preview not built")
class NativePreviewTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

    def run_native(self, *args):
        return subprocess.run((str(EXE), *map(str, args)), timeout=25,
                              check=False).returncode

    def test_sqlite_round_trip(self):
        db = pathlib.Path(self.temp.name) / "native.sqlite3"
        self.assertEqual(self.run_native("--self-test", db), 0)
        with closing(sqlite3.connect(db)) as conn:
            self.assertEqual(conn.execute(
                "SELECT status,done,size FROM native_jobs").fetchone(),
                ("paused", 25, 100))
            self.assertEqual(conn.execute(
                "SELECT value FROM native_settings WHERE key='download_dir'"
            ).fetchone()[0], "C:\\test\\Downloads")

    def test_native_window_controls_and_add_url(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), DownloadHandler)
        server.seen_ranges = []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        env = os.environ.copy()
        for name in ("APPDATA", "LOCALAPPDATA", "USERPROFILE"):
            path = pathlib.Path(self.temp.name) / name
            path.mkdir()
            env[name] = str(path)
        url = f"http://127.0.0.1:{server.server_port}/file"
        env["MYDM_NATIVE_UI_TEST_URL"] = url
        env["MYDM_NATIVE_ALLOW_PRIVATE_HOSTS"] = "1"
        download_dir = pathlib.Path(env["USERPROFILE"]) / "Alternative"
        download_dir.mkdir()
        queued = download_dir / "file"
        db = pathlib.Path(env["LOCALAPPDATA"]) / "MyDM" / "native-preview.sqlite3"
        db.parent.mkdir()
        self.assertEqual(self.run_native("--recover", db), 0)
        with closing(sqlite3.connect(db)) as conn:
            conn.execute(
                "INSERT INTO native_settings(key,value) VALUES('download_dir',?)",
                (str(download_dir),))
            conn.execute(
                "INSERT INTO native_jobs(url,filename,path,status,origin) VALUES(?,?,?,'queued','manual')",
                (f"http://127.0.0.1:{server.server_port}/queued.txt",
                 queued.name, str(queued)))
            conn.commit()
        proc = subprocess.Popen((str(EXE), "--ui-test"), env=env)
        self.addCleanup(lambda: (proc.kill(), proc.wait()) if proc.poll() is None else None)
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.EnumWindows.argtypes = (
            ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM),
            wintypes.LPARAM)
        user32.GetWindowThreadProcessId.argtypes = (
            wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
        user32.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
        user32.GetDlgItem.argtypes = (wintypes.HWND, ctypes.c_int)
        user32.GetDlgItem.restype = wintypes.HWND
        user32.PostMessageW.argtypes = (
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        user32.SendMessageW.argtypes = (
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        user32.SendMessageW.restype = wintypes.LPARAM
        window = None
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not window:
            windows = []
            @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
            def record(hwnd, _):
                pid = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value == proc.pid:
                    name = ctypes.create_unicode_buffer(128)
                    user32.GetClassNameW(hwnd, name, len(name))
                    if name.value == "MyDMNativePreview":
                        windows.append(hwnd)
                return True
            user32.EnumWindows(record, 0)
            window = next(iter(windows), None)
            if not window:
                time.sleep(.05)
        self.assertIsNotNone(window, "preview window did not appear")
        widget_ids = (101, 102, 103, 104, 105, 106, 107, 108,
                      109, 110, 111, 113, 114)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            widgets = {id_: user32.GetDlgItem(window, id_) for id_ in widget_ids}
            if all(widgets.values()):
                break
            time.sleep(.05)
        self.assertTrue(all(widgets.values()), (widgets, proc.poll()))
        self.assertTrue(user32.SendMessageW(window, 0x7F, 0, 0))  # WM_GETICON

        def choose_numbered_if_prompted():
            # The seeded queued row makes the UI-test add an in-list
            # duplicate, so the duplicate dialog opens; choose the
            # numbered-name button (id 4102 in ui_dialogs.h).
            dialogs = []

            @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
            def record(hwnd, _):
                pid = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value == proc.pid:
                    name = ctypes.create_unicode_buffer(128)
                    user32.GetClassNameW(hwnd, name, len(name))
                    if name.value == "MyDMNativeDuplicateDialog":
                        dialogs.append(hwnd)
                return True

            user32.EnumWindows(record, 0)
            for dialog in dialogs:
                numbered = user32.GetDlgItem(dialog, 4102)
                if numbered:
                    user32.PostMessageW(numbered, 0x00F5, 0, 0)  # BM_CLICK
                    return True
            return False

        output = download_dir / "file (1)"
        # Adding only queues the new Default member; accept the numbered-name
        # duplicate prompt, then explicitly start the queue.
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if choose_numbered_if_prompted():
                break
            time.sleep(.05)
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            with closing(sqlite3.connect(db)) as conn:
                if conn.execute("SELECT count(*) FROM native_jobs WHERE path=?",
                                (str(output),)).fetchone()[0] == 1:
                    break
            time.sleep(.05)
        user32.PostMessageW(window, 0x0111, 113, 0)  # WM_COMMAND, Start queue
        deadline = time.monotonic() + 8
        while (not output.exists() or not queued.exists()) and time.monotonic() < deadline:
            time.sleep(.05)
        # Read through a sharing flag while a competing worker may still hold
        # the file briefly after writing the last chunk.
        def read_shared(path):
            end = time.monotonic() + 5
            while time.monotonic() < end:
                try:
                    return path.read_bytes()
                except PermissionError:
                    time.sleep(.05)
            return path.read_bytes()

        self.assertEqual(read_shared(output), DATA)
        self.assertEqual(read_shared(queued), DATA)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if user32.SendMessageW(widgets[103], 0x1004, 0, 0) == 2:
                with closing(sqlite3.connect(db)) as conn:
                    if conn.execute(
                            "SELECT count(*) FROM native_jobs "
                            "WHERE status='completed'").fetchone()[0] == 2:
                        break
            time.sleep(.05)
        self.assertEqual(user32.SendMessageW(widgets[103], 0x1004, 0, 0), 2)
        with closing(sqlite3.connect(db)) as conn:
            self.assertEqual(conn.execute(
                "SELECT count(*) FROM native_jobs WHERE status='completed'"
            ).fetchone()[0], 2)
        root = user32.SendMessageW(widgets[106], 0x110A, 0, 0)  # TVGN_ROOT
        unfinished = user32.SendMessageW(widgets[106], 0x110A, 1, root)  # TVGN_NEXT
        finished = user32.SendMessageW(widgets[106], 0x110A, 1, unfinished)
        self.assertTrue(finished)
        user32.SendMessageW(widgets[106], 0x110B, 9, unfinished)  # TVGN_CARET
        self.assertEqual(user32.SendMessageW(widgets[103], 0x1004, 0, 0), 0)
        user32.SendMessageW(widgets[106], 0x110B, 9, finished)
        deadline = time.monotonic() + 5
        while (user32.SendMessageW(widgets[103], 0x1004, 0, 0) != 2 and
               time.monotonic() < deadline):
            time.sleep(.05)
        self.assertEqual(user32.SendMessageW(widgets[103], 0x1004, 0, 0), 2)
        user32.PostMessageW(window, 0x0111, 132, 0)  # WM_CLOSE
        self.assertEqual(proc.wait(timeout=12), 0)

    def test_enter_in_url_box_queues_download_without_starting(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), DownloadHandler)
        server.seen_ranges = []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        env = os.environ.copy()
        for name in ("APPDATA", "LOCALAPPDATA", "USERPROFILE"):
            path = pathlib.Path(self.temp.name) / name
            path.mkdir()
            env[name] = str(path)
        env["MYDM_NATIVE_ALLOW_PRIVATE_HOSTS"] = "1"
        proc = subprocess.Popen((str(EXE), "--ui-test"), env=env)
        self.addCleanup(lambda: (proc.kill(), proc.wait()) if proc.poll() is None else None)
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.FindWindowW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR)
        user32.FindWindowW.restype = wintypes.HWND
        user32.GetWindowThreadProcessId.argtypes = (
            wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
        user32.GetDlgItem.argtypes = (wintypes.HWND, ctypes.c_int)
        user32.GetDlgItem.restype = wintypes.HWND
        user32.SendMessageW.argtypes = (
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        user32.SendMessageW.restype = wintypes.LPARAM
        user32.PostMessageW.argtypes = (
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        deadline = time.monotonic() + 5
        window = None
        while not window and time.monotonic() < deadline:
            candidate = find_preview_window(user32, proc.pid)
            pid = wintypes.DWORD()
            if candidate:
                user32.GetWindowThreadProcessId(candidate, ctypes.byref(pid))
            window = candidate if pid.value == proc.pid else None
            if not window:
                time.sleep(.05)
        self.assertTrue(window)
        deadline = time.monotonic() + 5
        url_edit = None
        while not url_edit and time.monotonic() < deadline:
            url_edit = user32.GetDlgItem(window, 101)
            if not url_edit:
                time.sleep(.05)
        self.assertTrue(url_edit)
        url = f"http://127.0.0.1:{server.server_port}/enter.bin"
        url_buffer = ctypes.c_wchar_p(url)
        user32.SendMessageW(url_edit, 0x000C, 0,
                            ctypes.cast(url_buffer, ctypes.c_void_p).value)
        user32.SendMessageW(url_edit, 0x0102, 13, 0)  # WM_CHAR, Enter
        target = pathlib.Path(env["USERPROFILE"]) / "Downloads" / "enter.bin"
        db = (pathlib.Path(env["LOCALAPPDATA"]) / "MyDM" /
              "native-preview.sqlite3")
        while True:
            with closing(sqlite3.connect(db)) as conn:
                status_row = conn.execute(
                    "SELECT id,status FROM native_jobs WHERE filename='enter.bin'"
                ).fetchone()
            if status_row and status_row[1] == "queued":
                row = status_row[1:]
                break
            if time.monotonic() >= deadline:
                row = status_row[1:] if status_row else None
                break
            time.sleep(.05)
        self.assertEqual(row, ("queued",))
        time.sleep(.5)
        self.assertFalse(target.exists(), "adding a URL must not start it")
        user32.PostMessageW(window, 0x0111, 113, 0)  # Start queue
        deadline = time.monotonic() + 8
        while not target.exists() and time.monotonic() < deadline:
            time.sleep(.05)
        self.assertEqual(read_bytes_shared(target), DATA)
        user32.PostMessageW(window, 0x0111, 132, 0)
        self.assertEqual(proc.wait(timeout=12), 0)

    def test_window_geometry_survives_restart(self):
        env = os.environ.copy()
        for name in ("APPDATA", "LOCALAPPDATA", "USERPROFILE"):
            path = pathlib.Path(self.temp.name) / name
            path.mkdir()
            env[name] = str(path)
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.FindWindowW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR)
        user32.FindWindowW.restype = wintypes.HWND
        user32.GetWindowThreadProcessId.argtypes = (
            wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
        user32.SetWindowPos.argtypes = (
            wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, ctypes.c_int, wintypes.UINT)
        user32.GetWindowRect.argtypes = (
            wintypes.HWND, ctypes.POINTER(wintypes.RECT))
        user32.PostMessageW.argtypes = (
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

        def launch():
            proc = subprocess.Popen((str(EXE), "--ui-test"), env=env)
            deadline = time.monotonic() + 5
            window = None
            while not window and time.monotonic() < deadline:
                candidate = find_preview_window(user32, proc.pid)
                pid = wintypes.DWORD()
                if candidate:
                    user32.GetWindowThreadProcessId(candidate, ctypes.byref(pid))
                window = candidate if pid.value == proc.pid else None
                if not window:
                    time.sleep(.05)
            self.assertTrue(window)
            return proc, window

        proc, window = launch()
        self.assertTrue(user32.SetWindowPos(
            window, None, 140, 110, 900, 600, 0x0004))  # SWP_NOZORDER
        user32.PostMessageW(window, 0x0111, 132, 0)
        self.assertEqual(proc.wait(timeout=12), 0)

        proc, window = launch()
        self.addCleanup(lambda: (proc.kill(), proc.wait()) if proc.poll() is None else None)
        rect = wintypes.RECT()
        self.assertTrue(user32.GetWindowRect(window, ctypes.byref(rect)))
        self.assertEqual(rect.right - rect.left, 900)
        self.assertEqual(rect.bottom - rect.top, 600)
        user32.PostMessageW(window, 0x0111, 132, 0)
        self.assertEqual(proc.wait(timeout=12), 0)

    def test_stop_selected_pauses_only_that_download(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), SlowHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        env = os.environ.copy()
        for name in ("APPDATA", "LOCALAPPDATA", "USERPROFILE"):
            path = pathlib.Path(self.temp.name) / name
            path.mkdir()
            env[name] = str(path)
        env["MYDM_NATIVE_ALLOW_PRIVATE_HOSTS"] = "1"
        download_dir = pathlib.Path(env["USERPROFILE"]) / "Downloads"
        download_dir.mkdir()
        db = pathlib.Path(env["LOCALAPPDATA"]) / "MyDM" / "native-preview.sqlite3"
        db.parent.mkdir()
        self.assertEqual(self.run_native("--recover", db), 0)
        with closing(sqlite3.connect(db)) as conn:
            for name in ("first.bin", "second.bin"):
                conn.execute(
                    "INSERT INTO native_jobs(url,filename,path,status,origin) "
                    "VALUES(?,?,?,'queued','manual')",
                    (f"http://127.0.0.1:{server.server_port}/{name}",
                     name, str(download_dir / name)))
            conn.commit()
        proc = subprocess.Popen((str(EXE), "--ui-test"), env=env)
        self.addCleanup(lambda: (proc.kill(), proc.wait()) if proc.poll() is None else None)
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.FindWindowW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR)
        user32.FindWindowW.restype = wintypes.HWND
        user32.GetWindowThreadProcessId.argtypes = (
            wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
        user32.GetDlgItem.argtypes = (wintypes.HWND, ctypes.c_int)
        user32.GetDlgItem.restype = wintypes.HWND
        user32.SendMessageW.argtypes = (
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        user32.SendMessageW.restype = wintypes.LPARAM
        user32.PostMessageW.argtypes = (
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        deadline = time.monotonic() + 5
        window = None
        while not window and time.monotonic() < deadline:
            candidate = find_preview_window(user32, proc.pid)
            pid = wintypes.DWORD()
            if candidate:
                user32.GetWindowThreadProcessId(candidate, ctypes.byref(pid))
            window = candidate if pid.value == proc.pid else None
            if not window:
                time.sleep(.05)
        self.assertTrue(window)
        deadline = time.monotonic() + 5
        list_view = start_queue = None
        while not (list_view and start_queue) and time.monotonic() < deadline:
            list_view = user32.GetDlgItem(window, 103)
            start_queue = user32.GetDlgItem(window, 113)
            if not (list_view and start_queue):
                time.sleep(.05)
        self.assertTrue(list_view and start_queue)
        user32.SendMessageW(window, 0x0111, 113, 0)  # WM_COMMAND, Start queue

        def statuses():
            with closing(sqlite3.connect(db)) as conn:
                return dict(conn.execute(
                    "SELECT id,status FROM native_jobs").fetchall())

        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if list(statuses().values()).count("downloading") == 2:
                break
            time.sleep(.05)
        self.assertEqual(list(statuses().values()).count("downloading"), 2)

        details = None
        deadline = time.monotonic() + 5
        while not details and time.monotonic() < deadline:
            details = user32.GetDlgItem(window, 107)
            if not details:
                time.sleep(.05)
        self.assertTrue(details)

        def selected_name():
            buffer = ctypes.create_unicode_buffer(2048)
            # WM_GETTEXT is marshalled by the system, so it works across
            # processes while raw control messages cannot.
            user32.SendMessageW(details, 0x000D, len(buffer),
                                ctypes.addressof(buffer))
            for name in ("first.bin", "second.bin"):
                if name in buffer.value:
                    return name
            return None

        # Select a row the way a user would, then read the details panel: list
        # messages that carry pointers cannot cross process boundaries.
        chosen = None
        for y in (30, 46, 60):
            point = (y << 16) | 60
            user32.PostMessageW(list_view, 0x0201, 1, point)  # WM_LBUTTONDOWN
            user32.PostMessageW(list_view, 0x0202, 0, point)  # WM_LBUTTONUP
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                if user32.SendMessageW(list_view, 0x1032, 0, 0) == 1:
                    chosen = selected_name()
                    if chosen:
                        break
                time.sleep(.05)
            if chosen:
                break
        self.assertIsNotNone(chosen)
        user32.SendMessageW(window, 0x0111, 105, 0)  # WM_COMMAND, Stop selected

        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            current = statuses()
            if sorted(current.values()) == ["completed", "paused"]:
                break
            time.sleep(.05)
        current = statuses()
        self.assertEqual(sorted(current.values()), ["completed", "paused"])
        with closing(sqlite3.connect(db)) as conn:
            paused_name, completed_name = (
                conn.execute("SELECT filename FROM native_jobs WHERE status=?",
                             (state,)).fetchone()[0]
                for state in ("paused", "completed"))
        self.assertEqual(paused_name, chosen)
        self.assertNotEqual(completed_name, chosen)
        self.assertTrue((download_dir / completed_name).exists())
        self.assertFalse((download_dir / paused_name).exists())
        user32.PostMessageW(window, 0x0111, 132, 0)  # WM_CLOSE
        self.assertEqual(proc.wait(timeout=12), 0)

    def test_find_box_filters_the_list(self):
        env = os.environ.copy()
        for name in ("APPDATA", "LOCALAPPDATA", "USERPROFILE"):
            path = pathlib.Path(self.temp.name) / name
            path.mkdir()
            env[name] = str(path)
        db = pathlib.Path(env["LOCALAPPDATA"]) / "MyDM" / "native-preview.sqlite3"
        db.parent.mkdir()
        self.assertEqual(self.run_native("--recover", db), 0)
        with closing(sqlite3.connect(db)) as conn:
            for name in ("alpha.bin", "beta.bin"):
                conn.execute(
                    "INSERT INTO native_jobs(url,filename,path,status) "
                    "VALUES(?,?,?,'paused')",
                    (f"https://example.test/{name}", name,
                     str(pathlib.Path(self.temp.name) / name)))
            conn.commit()
        proc = subprocess.Popen((str(EXE), "--ui-test"), env=env)
        self.addCleanup(lambda: (proc.kill(), proc.wait()) if proc.poll() is None else None)
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.FindWindowW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR)
        user32.FindWindowW.restype = wintypes.HWND
        user32.GetWindowThreadProcessId.argtypes = (
            wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
        user32.GetDlgItem.argtypes = (wintypes.HWND, ctypes.c_int)
        user32.GetDlgItem.restype = wintypes.HWND
        user32.SendMessageW.argtypes = (
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        user32.SendMessageW.restype = wintypes.LPARAM
        user32.PostMessageW.argtypes = (
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        deadline = time.monotonic() + 5
        window = None
        while not window and time.monotonic() < deadline:
            candidate = find_preview_window(user32, proc.pid)
            pid = wintypes.DWORD()
            if candidate:
                user32.GetWindowThreadProcessId(candidate, ctypes.byref(pid))
            window = candidate if pid.value == proc.pid else None
            if not window:
                time.sleep(.05)
        self.assertTrue(window)
        list_view = search = None
        while not (list_view and search) and time.monotonic() < deadline:
            list_view = user32.GetDlgItem(window, 103)
            search = user32.GetDlgItem(window, 130)
            if not (list_view and search):
                time.sleep(.05)
        self.assertTrue(list_view and search)

        def shown():
            return user32.SendMessageW(list_view, 0x1004, 0, 0)

        def find(text, expected):
            buffer = ctypes.c_wchar_p(text)
            user32.SendMessageW(search, 0x000C, 0,  # WM_SETTEXT
                                ctypes.cast(buffer, ctypes.c_void_p).value)
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and shown() != expected:
                time.sleep(.05)
            return shown()

        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and shown() != 2:
            time.sleep(.05)
        self.assertEqual(shown(), 2)
        for text, expected in (("alpha", 1), ("BETA", 1), ("paused", 2),
                               ("missing", 0), ("", 2)):
            self.assertEqual(find(text, expected), expected, text)
        user32.PostMessageW(window, 0x0111, 132, 0)  # WM_CLOSE
        self.assertEqual(proc.wait(timeout=12), 0)

    def test_tray_icon_and_completion_notifications(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), DownloadHandler)
        server.seen_ranges = []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        env = os.environ.copy()
        for name in ("APPDATA", "LOCALAPPDATA", "USERPROFILE"):
            path = pathlib.Path(self.temp.name) / name
            path.mkdir()
            env[name] = str(path)
        log = pathlib.Path(self.temp.name) / "tray.log"
        env["MYDM_NATIVE_TRAY_LOG"] = str(log)
        env["MYDM_NATIVE_UI_TEST_URL"] = (
            f"http://127.0.0.1:{server.server_port}/trayed.bin")
        env["MYDM_UI_TEST_SELECT_ID"] = "1"
        env["MYDM_NATIVE_ALLOW_PRIVATE_HOSTS"] = "1"
        db = pathlib.Path(env["LOCALAPPDATA"]) / "MyDM" / "native-preview.sqlite3"
        db.parent.mkdir()
        self.assertEqual(self.run_native("--recover", db), 0)

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.FindWindowW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR)
        user32.FindWindowW.restype = wintypes.HWND
        user32.GetWindowThreadProcessId.argtypes = (
            wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
        user32.SendMessageW.argtypes = (
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        user32.SendMessageW.restype = wintypes.LPARAM
        user32.PostMessageW.argtypes = (
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

        def window_for(process):
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                candidate = find_preview_window(user32, proc.pid)
                pid = wintypes.DWORD()
                if candidate:
                    user32.GetWindowThreadProcessId(candidate, ctypes.byref(pid))
                if candidate and pid.value == process.pid:
                    return candidate
                time.sleep(.05)
            return None

        def lines():
            if not log.exists():
                return []
            return log.read_text(encoding="utf-8", errors="replace").splitlines()

        def wait_for(predicate, timeout=12):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if predicate():
                    return True
                time.sleep(.05)
            return False

        proc = subprocess.Popen((str(EXE), "--ui-test"), env=env)
        self.addCleanup(
            lambda p=proc: (p.kill(), p.wait()) if p.poll() is None else None)
        window = window_for(proc)
        self.assertTrue(window)
        # Adding only queues; explicitly start this selected job (direct start)
        # so the completion notification path is exercised, not a silent
        # queue-started run.
        def tray_job():
            if not db.exists():
                return None
            with closing(sqlite3.connect(db)) as conn:
                return conn.execute(
                    "SELECT status FROM native_jobs WHERE filename='trayed.bin'"
                ).fetchone()
        self.assertTrue(wait_for(lambda: tray_job() is not None))
        user32.PostMessageW(window, 0x8001, 0, 0)  # WM_UPDATED applies select id
        time.sleep(.3)  # let WM_UPDATED apply MYDM_UI_TEST_SELECT_ID
        user32.PostMessageW(window, 0x0111, 104, 0)  # Download Now (direct)
        self.assertTrue(wait_for(lambda: any(
            line in ("add", "add-failed") for line in lines())))
        self.assertTrue(wait_for(lambda: any(
            line.startswith(("notify ", "window ")) for line in lines())))
        self.assertTrue(any(line in ("notify trayed.bin", "window trayed.bin")
                            for line in lines()))
        with closing(sqlite3.connect(db)) as conn:
            self.assertEqual(conn.execute(
                "SELECT status FROM native_jobs WHERE filename='trayed.bin'"
            ).fetchone(), ("completed",))
        user32.PostMessageW(window, 0x0111, 132, 0)  # WM_CLOSE
        self.assertEqual(proc.wait(timeout=12), 0)
        self.assertIn("delete", lines())

        # A finished job is not announced again on the next launch.
        log.write_text("", encoding="utf-8")
        env.pop("MYDM_NATIVE_UI_TEST_URL", None)
        proc = subprocess.Popen((str(EXE), "--ui-test"), env=env)
        self.addCleanup(
            lambda p=proc: (p.kill(), p.wait()) if p.poll() is None else None)
        window = window_for(proc)
        self.assertTrue(window)
        time.sleep(1.5)
        self.assertFalse(any(line.startswith(("notify ", "window "))
                             for line in lines()))
        # The Downloads > Completion notifications toggle persists on disk.
        user32.SendMessageW(window, 0x0111, 133, 0)  # WM_COMMAND
        with closing(sqlite3.connect(db)) as conn:
            self.assertEqual(conn.execute(
                "SELECT value FROM native_settings "
                "WHERE key='show_completion_notifications'"
            ).fetchone(), ("0",))
        # Closing the window hides it to the tray instead of exiting; the
        # tray Restore command brings it back and Exit quits for real.
        user32.IsWindowVisible.argtypes = (wintypes.HWND,)
        user32.IsWindowVisible.restype = wintypes.BOOL
        user32.PostMessageW(window, 0x10, 0, 0)  # WM_CLOSE
        deadline = time.monotonic() + 5
        while user32.IsWindowVisible(window) and proc.poll() is None and \
                time.monotonic() < deadline:
            time.sleep(.05)
        # A failed tray registration exits asynchronously; the window may be
        # destroyed just before the process itself reports its exit code.
        if any(line.startswith("add-failed") for line in lines()):
            self.assertEqual(proc.wait(timeout=12), 0)
            return
        if proc.poll() is not None:
            # Explorer refused the tray icon (add-failed): closing the window
            # falls back to exiting instead of hiding to the tray.
            self.assertTrue(any(line.startswith("add-failed") for line in lines()))
            self.assertEqual(proc.wait(timeout=12), 0)
            return
        self.assertFalse(user32.IsWindowVisible(window))
        self.assertIn("hide", lines())
        user32.PostMessageW(window, 0x0111, 131, 0)  # tray Restore command
        deadline = time.monotonic() + 5
        while not user32.IsWindowVisible(window) and time.monotonic() < deadline:
            time.sleep(.05)
        self.assertTrue(user32.IsWindowVisible(window))
        user32.PostMessageW(window, 0x0111, 132, 0)  # tray Exit command
        self.assertEqual(proc.wait(timeout=12), 0)

    def test_global_speed_limit_throttles_downloads(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), LimitHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        env = os.environ.copy()
        for name in ("APPDATA", "LOCALAPPDATA", "USERPROFILE"):
            path = pathlib.Path(self.temp.name) / name
            path.mkdir()
            env[name] = str(path)
        db = pathlib.Path(env["LOCALAPPDATA"]) / "MyDM" / "native-preview.sqlite3"
        db.parent.mkdir()
        self.assertEqual(self.run_native("--recover", db), 0)

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.FindWindowW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR)
        user32.FindWindowW.restype = wintypes.HWND
        user32.GetWindowThreadProcessId.argtypes = (
            wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
        user32.PostMessageW.argtypes = (
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

        def close(process):
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                candidate = find_preview_window(user32, process.pid)
                pid = wintypes.DWORD()
                if candidate:
                    user32.GetWindowThreadProcessId(candidate, ctypes.byref(pid))
                if candidate and pid.value == process.pid:
                    user32.PostMessageW(candidate, 0x0111, 132, 0)  # WM_CLOSE
                    break
                time.sleep(.05)
            self.assertEqual(process.wait(timeout=12), 0)

        def wait_completed(filename, timeout):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                with closing(sqlite3.connect(db)) as conn:
                    row = conn.execute(
                        "SELECT status,done,size FROM native_jobs "
                        "WHERE filename=?", (filename,)).fetchone()
                if row and row[0] == "completed":
                    return row
                time.sleep(.05)
            return row

        def start_default_queue(process):
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                candidate = find_preview_window(user32, process.pid)
                pid = wintypes.DWORD()
                if candidate:
                    user32.GetWindowThreadProcessId(candidate, ctypes.byref(pid))
                if candidate and pid.value == process.pid:
                    user32.PostMessageW(candidate, 0x0111, 113, 0)
                    return
                time.sleep(.05)
            self.fail("preview window did not appear")

        base = f"http://127.0.0.1:{server.server_port}/"
        # 1 MiB at 256 KiB/s: the first 256 KiB are the initial burst, so the
        # transfer still needs roughly three seconds.
        env["MYDM_NATIVE_ALLOW_PRIVATE_HOSTS"] = "1"
        env["MYDM_NATIVE_UI_TEST_URL"] = base + "limited.bin"
        with closing(sqlite3.connect(db)) as conn:
            conn.execute("INSERT INTO native_settings(key,value) "
                         "VALUES('global_speed','262144')")
            conn.execute("INSERT INTO native_settings(key,value) "
                         "VALUES('speed_limiter_on','1')")
            conn.commit()
        proc = subprocess.Popen((str(EXE), "--ui-test"), env=env)
        self.addCleanup(
            lambda p=proc: (p.kill(), p.wait()) if p.poll() is None else None)
        start_default_queue(proc)
        start = time.monotonic()
        row = wait_completed("limited.bin", 15)
        self.assertEqual(row, ("completed", len(LimitHandler.body), len(LimitHandler.body)))
        self.assertGreaterEqual(time.monotonic() - start, 2.0)
        close(proc)

        # With the limiter disabled the same file is essentially instantaneous.
        with closing(sqlite3.connect(db)) as conn:
            conn.execute("UPDATE native_settings SET value='0' "
                         "WHERE key='speed_limiter_on'")
            conn.commit()
        env["MYDM_NATIVE_UI_TEST_URL"] = base + "unlimited.bin"
        proc = subprocess.Popen((str(EXE), "--ui-test"), env=env)
        self.addCleanup(
            lambda p=proc: (p.kill(), p.wait()) if p.poll() is None else None)
        start_default_queue(proc)
        start = time.monotonic()
        row = wait_completed("unlimited.bin", 15)
        self.assertEqual(row, ("completed", len(LimitHandler.body), len(LimitHandler.body)))
        self.assertLess(time.monotonic() - start, 2.0)
        close(proc)

    def test_queued_job_waits_for_explicit_start_after_restart(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), DownloadHandler)
        server.seen_ranges = []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        env = os.environ.copy()
        for name in ("APPDATA", "LOCALAPPDATA", "USERPROFILE"):
            path = pathlib.Path(self.temp.name) / name
            path.mkdir()
            env[name] = str(path)
        env["MYDM_NATIVE_ALLOW_PRIVATE_HOSTS"] = "1"
        target = pathlib.Path(env["USERPROFILE"]) / "Downloads" / "manual.bin"
        db = pathlib.Path(env["LOCALAPPDATA"]) / "MyDM" / "native-preview.sqlite3"
        db.parent.mkdir()
        self.assertEqual(self.run_native("--recover", db), 0)
        with closing(sqlite3.connect(db)) as conn:
            conn.execute(
                "INSERT INTO native_jobs(url,filename,path,status,origin) VALUES(?,?,?,'queued','manual')",
                (f"http://127.0.0.1:{server.server_port}/manual.bin",
                 target.name, str(target)))
            conn.commit()
        proc = subprocess.Popen((str(EXE), "--ui-test"), env=env)
        self.addCleanup(lambda: (proc.kill(), proc.wait()) if proc.poll() is None else None)
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.FindWindowW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR)
        user32.FindWindowW.restype = wintypes.HWND
        user32.GetWindowThreadProcessId.argtypes = (
            wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
        user32.PostMessageW.argtypes = (
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        deadline = time.monotonic() + 5
        window = None
        while not window and time.monotonic() < deadline:
            candidate = find_preview_window(user32, proc.pid)
            pid = wintypes.DWORD()
            if candidate:
                user32.GetWindowThreadProcessId(candidate, ctypes.byref(pid))
            window = candidate if pid.value == proc.pid else None
            if not window:
                time.sleep(.05)
        self.assertTrue(window)
        time.sleep(.3)
        self.assertFalse(target.exists())
        with closing(sqlite3.connect(db)) as conn:
            self.assertEqual(conn.execute(
                "SELECT status FROM native_jobs").fetchone()[0], "queued")
        user32.PostMessageW(window, 0x111, 113, 0)  # WM_COMMAND, Start queue
        deadline = time.monotonic() + 8
        while not target.exists() and time.monotonic() < deadline:
            time.sleep(.05)
        self.assertEqual(read_bytes_shared(target), DATA)
        user32.PostMessageW(window, 0x0111, 132, 0)
        self.assertEqual(proc.wait(timeout=12), 0)

    def test_queued_jobs_download_concurrently(self):
        ConcurrentHandler.active = 0
        ConcurrentHandler.peak = 0
        ConcurrentHandler.released.clear()
        server = ThreadingHTTPServer(("127.0.0.1", 0), ConcurrentHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        env = os.environ.copy()
        for name in ("APPDATA", "LOCALAPPDATA", "USERPROFILE"):
            path = pathlib.Path(self.temp.name) / name
            path.mkdir()
            env[name] = str(path)
        db = pathlib.Path(env["LOCALAPPDATA"]) / "MyDM" / "native-preview.sqlite3"
        db.parent.mkdir()
        self.assertEqual(self.run_native("--recover", db), 0)
        env["MYDM_NATIVE_ALLOW_PRIVATE_HOSTS"] = "1"
        targets = []
        with closing(sqlite3.connect(db)) as conn:
            conn.execute(
                "INSERT INTO native_settings(key,value) VALUES('max_concurrent','2')")
            for index in range(3):
                target = (pathlib.Path(env["USERPROFILE"]) / "Downloads" /
                          f"concurrent-{index}.bin")
                targets.append(target)
                conn.execute(
                    "INSERT INTO native_jobs(url,filename,path,status,origin) "
                    "VALUES(?,?,?,'queued','manual')",
                    (f"http://127.0.0.1:{server.server_port}/file-{index}",
                     target.name, str(target)))
            conn.commit()
        proc = subprocess.Popen((str(EXE), "--ui-test"), env=env)
        self.addCleanup(lambda: (proc.kill(), proc.wait()) if proc.poll() is None else None)
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.FindWindowW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR)
        user32.FindWindowW.restype = wintypes.HWND
        user32.GetWindowThreadProcessId.argtypes = (
            wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
        user32.PostMessageW.argtypes = (
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        deadline = time.monotonic() + 5
        window = None
        while not window and time.monotonic() < deadline:
            candidate = find_preview_window(user32, proc.pid)
            pid = wintypes.DWORD()
            if candidate:
                user32.GetWindowThreadProcessId(candidate, ctypes.byref(pid))
            window = candidate if pid.value == proc.pid else None
            if not window:
                time.sleep(.05)
        self.assertTrue(window)
        user32.PostMessageW(window, 0x111, 113, 0)  # WM_COMMAND, Start queue
        deadline = time.monotonic() + 15
        while (not all(target.exists() for target in targets) and
               time.monotonic() < deadline):
            time.sleep(.05)
        self.assertTrue(all(target.exists() for target in targets))
        # Two requests must have been in flight at once; the third follows.
        self.assertEqual(ConcurrentHandler.peak, 2)
        for target in targets:
            self.assertEqual(read_bytes_shared(target), DATA)
        # The DB flips to completed just after the rename; poll briefly.
        deadline = time.monotonic() + 10
        completed = 0
        while time.monotonic() < deadline:
            with closing(sqlite3.connect(db)) as conn:
                completed = conn.execute(
                    "SELECT count(*) FROM native_jobs WHERE status='completed'"
                ).fetchone()[0]
            if completed == 3:
                break
            time.sleep(.05)
        self.assertEqual(completed, 3)
        user32.PostMessageW(window, 0x0111, 132, 0)
        self.assertEqual(proc.wait(timeout=12), 0)

    def test_queues_limit_concurrency_and_can_be_stopped(self):
        GatedHandler.gate = threading.Event()
        GatedHandler.entered = threading.Event()
        server = ThreadingHTTPServer(("127.0.0.1", 0), GatedHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        env = os.environ.copy()
        for name in ("APPDATA", "LOCALAPPDATA", "USERPROFILE"):
            path = pathlib.Path(self.temp.name) / name
            path.mkdir()
            env[name] = str(path)
        db = pathlib.Path(env["LOCALAPPDATA"]) / "MyDM" / "native-preview.sqlite3"
        db.parent.mkdir()
        self.assertEqual(self.run_native("--recover", db), 0)
        env["MYDM_NATIVE_ALLOW_PRIVATE_HOSTS"] = "1"
        downloads = pathlib.Path(env["USERPROFILE"]) / "Downloads"
        downloads.mkdir()
        with closing(sqlite3.connect(db)) as conn:
            conn.execute("INSERT INTO native_settings(key,value) "
                         "VALUES('max_concurrent','2')")
            conn.execute("INSERT OR REPLACE INTO native_queues(name,max_active,running) "
                         "VALUES('Default',1,1)")
            conn.execute("INSERT OR REPLACE INTO native_queues(name,max_active,running) "
                         "VALUES('Slow',1,0)")
            for name, queue in (("a.bin", "Default"), ("b.bin", "Slow"),
                                ("c.bin", "Slow")):
                target = downloads / name
                conn.execute(
                    "INSERT INTO native_jobs(url,filename,path,status,queue,origin) "
                    "VALUES(?,?,?,'queued',?,'manual')",
                    (f"http://127.0.0.1:{server.server_port}/{name}",
                     name, str(target), queue))
            conn.commit()
        proc = subprocess.Popen((str(EXE), "--ui-test"), env=env)
        self.addCleanup(
            lambda p=proc: (p.kill(), p.wait()) if p.poll() is None else None)
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.FindWindowW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR)
        user32.FindWindowW.restype = wintypes.HWND
        user32.GetWindowThreadProcessId.argtypes = (
            wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
        user32.PostMessageW.argtypes = (
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        deadline = time.monotonic() + 5
        window = None
        while not window and time.monotonic() < deadline:
            candidate = find_preview_window(user32, proc.pid)
            pid = wintypes.DWORD()
            if candidate:
                user32.GetWindowThreadProcessId(candidate, ctypes.byref(pid))
            window = candidate if pid.value == proc.pid else None
            if not window:
                time.sleep(.05)
        self.assertTrue(window)

        def statuses():
            with closing(sqlite3.connect(db)) as conn:
                return dict(conn.execute(
                    "SELECT filename,status FROM native_jobs").fetchall())

        def wait_for(predicate, timeout=10):
            end = time.monotonic() + timeout
            while time.monotonic() < end:
                if predicate():
                    return True
                time.sleep(.05)
            return False

        # Default starts only a.bin; the stopped Slow queue stays queued.
        user32.PostMessageW(window, 0x111, 113, 0)  # Start queue
        self.assertTrue(wait_for(lambda: statuses().get("a.bin") == "downloading"))
        self.assertEqual(statuses(), {"a.bin": "downloading",
                                      "b.bin": "queued", "c.bin": "queued"})
        GatedHandler.gate.set()
        self.assertTrue(wait_for(lambda: statuses().get("a.bin") == "completed"))
        self.assertEqual(statuses(), {"a.bin": "completed",
                                      "b.bin": "queued", "c.bin": "queued"})
        # Start the Slow queue: only b.bin fits its one-active limit.
        GatedHandler.gate = threading.Event()
        user32.PostMessageW(window, 0x111, 141, 0)  # Queue menu item for Slow
        self.assertTrue(wait_for(lambda: statuses().get("b.bin") == "downloading"))
        time.sleep(.3)
        self.assertEqual(statuses(), {"a.bin": "completed",
                                      "b.bin": "downloading", "c.bin": "queued"})
        GatedHandler.gate.set()
        self.assertTrue(wait_for(lambda: statuses().get("c.bin") == "completed"))
        self.assertEqual(sorted(statuses().values()),
                         ["completed", "completed", "completed"])
        user32.PostMessageW(window, 0x0111, 132, 0)
        self.assertEqual(proc.wait(timeout=12), 0)

    def test_queue_split_controls_hit_regions_and_picker_menus(self):
        env = os.environ.copy()
        for name in ("APPDATA", "LOCALAPPDATA", "USERPROFILE"):
            path = pathlib.Path(self.temp.name) / name
            path.mkdir()
            env[name] = str(path)
        db = pathlib.Path(env["LOCALAPPDATA"]) / "MyDM" / "native-preview.sqlite3"
        db.parent.mkdir()
        self.assertEqual(self.run_native("--recover", db), 0)
        with closing(sqlite3.connect(db)) as conn:
            for name, running in (("Default", 1), ("Night", 0), ("Slow", 0)):
                conn.execute(
                    "INSERT OR REPLACE INTO native_queues(name,max_active,running) "
                    "VALUES(?,3,?)", (name, running))
            conn.commit()
        proc = subprocess.Popen((str(EXE), "--ui-test"), env=env)
        self.addCleanup(
            lambda p=proc: (p.kill(), p.wait()) if p.poll() is None else None)
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.FindWindowExW.argtypes = (
            wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR)
        user32.FindWindowExW.restype = wintypes.HWND
        user32.GetWindowThreadProcessId.argtypes = (
            wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
        user32.GetDlgItem.argtypes = (wintypes.HWND, ctypes.c_int)
        user32.GetDlgItem.restype = wintypes.HWND
        user32.PostMessageW.argtypes = (
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        user32.SendMessageW.argtypes = (
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        user32.SendMessageW.restype = wintypes.LPARAM
        user32.GetWindowRect.argtypes = (
            wintypes.HWND, ctypes.POINTER(wintypes.RECT))
        user32.GetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int)
        user32.GetWindowLongW.restype = ctypes.c_long
        user32.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR,
                                        ctypes.c_int)
        user32.IsWindow.argtypes = (wintypes.HWND,)
        user32.IsWindow.restype = wintypes.BOOL
        user32.GetMenu.argtypes = (wintypes.HWND,)
        user32.GetMenu.restype = wintypes.HMENU
        user32.GetSubMenu.argtypes = (wintypes.HMENU, ctypes.c_int)
        user32.GetSubMenu.restype = wintypes.HMENU
        user32.GetMenuItemCount.argtypes = (wintypes.HMENU,)
        user32.GetMenuItemCount.restype = ctypes.c_int
        user32.GetMenuStringW.argtypes = (
            wintypes.HMENU, wintypes.UINT, wintypes.LPWSTR, ctypes.c_int,
            wintypes.UINT)
        user32.GetMenuStringW.restype = ctypes.c_int
        user32.GetMenuState.argtypes = (
            wintypes.HMENU, wintypes.UINT, wintypes.UINT)
        user32.GetMenuState.restype = wintypes.UINT

        def wait_for(predicate, timeout=5):
            end = time.monotonic() + timeout
            while time.monotonic() < end:
                value = predicate()
                if value:
                    return value
                time.sleep(.05)
            return None

        window = wait_for(lambda: find_preview_window(user32, proc.pid))
        self.assertTrue(window)

        def control(control_id):
            handle = wait_for(lambda: user32.GetDlgItem(window, control_id))
            self.assertTrue(handle, control_id)
            return handle

        start_body, start_picker = control(113), control(266)
        stop_body, stop_picker = control(114), control(267)
        WS_TABSTOP, WS_VISIBLE = 0x00010000, 0x10000000
        for handle in (start_body, start_picker, stop_body, stop_picker):
            style = user32.GetWindowLongW(handle, -16)
            self.assertTrue(style & WS_VISIBLE)
            self.assertTrue(style & WS_TABSTOP)

        def rect(handle):
            value = wintypes.RECT()
            self.assertTrue(user32.GetWindowRect(handle, ctypes.byref(value)))
            return value

        for body, picker in ((start_body, start_picker),
                             (stop_body, stop_picker)):
            # The toolbar is laid out during window creation; wait for the
            # final split geometry instead of the initial creation rectangles.
            self.assertTrue(wait_for(
                lambda b=body, p=picker: rect(p).left >= rect(b).right))
            body_rect, picker_rect = rect(body), rect(picker)
            self.assertGreater(body_rect.right - body_rect.left, 0)
            self.assertGreater(picker_rect.right - picker_rect.left, 0)
            # Separate, non-overlapping split segments: the picker sits at the
            # right edge of the action and the body keeps the normal target.
            self.assertGreaterEqual(picker_rect.left, body_rect.right)
            self.assertLessEqual(picker_rect.right - picker_rect.left,
                                 body_rect.right - body_rect.left)
            self.assertEqual(picker_rect.top, body_rect.top)
            self.assertEqual(picker_rect.bottom, body_rect.bottom)

        def menu_items(handle):
            items = []
            for index in range(user32.GetMenuItemCount(handle)):
                text = ctypes.create_unicode_buffer(128)
                user32.GetMenuStringW(handle, index, text, len(text), 0x400)
                state = user32.GetMenuState(handle, index, 0x400)
                items.append((text.value, bool(state & 0x3)))
            return items

        def open_picker(picker):
            user32.PostMessageW(picker, 0x00F5, 0, 0)  # BM_CLICK
            def find_menu():
                previous = None
                while True:
                    handle = user32.FindWindowExW(None, previous, None, None)
                    if not handle:
                        return None
                    pid = wintypes.DWORD()
                    user32.GetWindowThreadProcessId(handle, ctypes.byref(pid))
                    if pid.value == proc.pid:
                        name = ctypes.create_unicode_buffer(64)
                        user32.GetClassNameW(handle, name, len(name))
                        if name.value == "#32768":
                            return handle
                    previous = handle
            menu_window = wait_for(find_menu)
            self.assertTrue(menu_window)
            # MN_GETHMENU exposes the on-demand popup menu for inspection.
            handle = user32.SendMessageW(menu_window, 0x01E1, 0, 0)
            self.assertTrue(handle)
            return menu_window, handle

        def close_menu(menu_window):
            user32.PostMessageW(menu_window, 0x0100, 0x1B, 0)  # ESC down
            user32.PostMessageW(menu_window, 0x0101, 0x1B, 0)  # ESC up
            self.assertTrue(wait_for(lambda: not user32.IsWindow(menu_window)))

        # All queues start stopped after launch, even if a previous session
        # persisted running=1. Start allows every stopped queue; Stop disables
        # every stopped queue (only a running one can be stopped).
        # menu_items() reports MF_GRAYED|MF_DISABLED: false = enabled.
        # Default is displayed as Main, exactly like Python _queue_dropdown.
        menu_window, handle = open_picker(start_picker)
        self.assertEqual(menu_items(handle),
                         [("Main", False), ("Night", False), ("Slow", False)])
        close_menu(menu_window)
        menu_window, handle = open_picker(stop_picker)
        self.assertEqual(menu_items(handle),
                         [("Main", True), ("Night", True), ("Slow", True)])
        close_menu(menu_window)

        # The Downloads menu submenus are rebuilt on WM_INITMENUPOPUP with the
        # persisted queue names (raw Default, not the toolbar's Main alias).
        def submenu(parent, text):
            for index in range(user32.GetMenuItemCount(parent)):
                label = ctypes.create_unicode_buffer(128)
                user32.GetMenuStringW(parent, index, label, len(label), 0x400)
                if label.value == text:
                    return user32.GetSubMenu(parent, index)
            return None

        downloads = submenu(user32.GetMenu(window), "Downloads")
        self.assertTrue(downloads)
        for caption in ("Start queue", "Stop queue"):
            queue_menu = submenu(downloads, caption)
            self.assertTrue(queue_menu, caption)
            user32.SendMessageW(window, 0x0117, queue_menu, 0)
            self.assertEqual(menu_items(queue_menu),
                             [("Default", False), ("Night", False),
                              ("Slow", False)])

        # IDs stay bound to the names captured when the menu was populated:
        # a queue inserted while it is open must not steal item 0's command.
        with closing(sqlite3.connect(db, timeout=10)) as conn:
            conn.execute("INSERT OR REPLACE INTO native_queues"
                         "(name,max_active,running) VALUES('Aaa',3,0)")
            conn.execute("UPDATE native_queues SET running=0 WHERE name='Default'")
            conn.commit()
        user32.PostMessageW(window, 0x0111, 140, 0)  # Start item for Default
        def queue_running(name):
            with closing(sqlite3.connect(db, timeout=10)) as conn:
                row = conn.execute("SELECT running FROM native_queues "
                                   "WHERE name=?", (name,)).fetchone()
            return row[0] if row else None
        self.assertTrue(wait_for(lambda: queue_running("Default") == 1))
        self.assertEqual(queue_running("Aaa"), 0)
        user32.PostMessageW(window, 0x0111, 132, 0)
        self.assertEqual(proc.wait(timeout=12), 0)

    def test_python_menu_hierarchy_labels_and_dynamic_state(self):
        """The six top menus match Python _make_menu exactly.

        Labels, order, separators and ellipses are compared against
        app/main.py:1835-1943; dynamic check/grayed state is refreshed by
        WM_INITMENUPOPUP the same way Python rebuilds each menu per click.
        """
        env = os.environ.copy()
        for name in ("APPDATA", "LOCALAPPDATA", "USERPROFILE"):
            path = pathlib.Path(self.temp.name) / name
            path.mkdir()
            env[name] = str(path)
        db = pathlib.Path(env["LOCALAPPDATA"]) / "MyDM" / "native-preview.sqlite3"
        db.parent.mkdir()
        self.assertEqual(self.run_native("--recover", db), 0)
        with closing(sqlite3.connect(db)) as conn:
            conn.execute("INSERT OR REPLACE INTO native_queues"
                         "(name,max_active,running) VALUES('Default',3,1)")
            conn.execute("INSERT OR REPLACE INTO native_queues"
                         "(name,max_active,running) VALUES('Night',3,0)")
            conn.commit()
        proc = subprocess.Popen((str(EXE), "--ui-test"), env=env)
        self.addCleanup(
            lambda p=proc: (p.kill(), p.wait()) if p.poll() is None else None)
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.FindWindowExW.argtypes = (
            wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR)
        user32.FindWindowExW.restype = wintypes.HWND
        user32.GetWindowThreadProcessId.argtypes = (
            wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
        user32.PostMessageW.argtypes = (
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        user32.SendMessageW.argtypes = (
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        user32.SendMessageW.restype = wintypes.LPARAM
        user32.GetMenu.argtypes = (wintypes.HWND,)
        user32.GetMenu.restype = wintypes.HMENU
        user32.GetSubMenu.argtypes = (wintypes.HMENU, ctypes.c_int)
        user32.GetSubMenu.restype = wintypes.HMENU
        user32.GetMenuItemCount.argtypes = (wintypes.HMENU,)
        user32.GetMenuItemCount.restype = ctypes.c_int
        user32.GetMenuStringW.argtypes = (
            wintypes.HMENU, wintypes.UINT, wintypes.LPWSTR, ctypes.c_int,
            wintypes.UINT)
        user32.GetMenuStringW.restype = ctypes.c_int
        user32.GetMenuState.argtypes = (
            wintypes.HMENU, wintypes.UINT, wintypes.UINT)
        user32.GetMenuState.restype = wintypes.UINT

        def wait_for(predicate, timeout=5):
            end = time.monotonic() + timeout
            while time.monotonic() < end:
                value = predicate()
                if value:
                    return value
                time.sleep(.05)
            return None

        window = wait_for(lambda: find_preview_window(user32, proc.pid))
        self.assertTrue(window)
        top = user32.GetMenu(window)
        self.assertTrue(top)

        MF_GRAYED, MF_DISABLED, MF_CHECKED = 0x1, 0x2, 0x8
        BY_POSITION = 0x400

        def entries(handle):
            result = []
            for index in range(user32.GetMenuItemCount(handle)):
                text = ctypes.create_unicode_buffer(128)
                user32.GetMenuStringW(handle, index, text, len(text),
                                      BY_POSITION)
                result.append((text.value,
                               user32.GetMenuState(handle, index, BY_POSITION)))
            return result

        def labels(handle):
            return [text for text, _state in entries(handle)]

        def submenu(handle, text):
            for index, (label, _state) in enumerate(entries(handle)):
                if label == text:
                    return user32.GetSubMenu(handle, index)
            return None

        def state_of(handle, text):
            for label, state in entries(handle):
                if label == text:
                    return state
            return None

        self.assertEqual(labels(top),
                         ["Tasks", "File", "Downloads", "View", "Help",
                          "Registration"])
        expected = {
            "Tasks": ["Add new download…", "Add batch download…",
                      "Add batch download from clipboard", "Run site grabber…",
                      "Show drop target", "", "Export", "Import", "", "Exit"],
            "File": ["Download Now", "Stop Download", "Pause Download",
                     "Remove", "Redownload", "", "Open file", "Open folder",
                     "Properties…"],
            "Downloads": ["Pause All", "Stop All", "Delete All Completed",
                          "Clear Learned Host Profiles", "",
                          "Find (Ctrl-F)", "Find Next (F3)", "",
                          "Scheduler…", "Queues…", "Start queue", "Stop queue",
                          "Speed Limiter", "", "Options…"],
            "View": ["Light mode", "", "Hide categories", "Arrange files",
                     "Toolbar", "Customize columns…", "Categories…", "Details",
                     "", "Font", "Language: English"],
            "Help": ["Help contents", "Tutorials", "Scheduler and queues",
                     "Grabber Help", "Tip of the Day…", "",
                     "MyDM Home Page", "Contact Support", "Check for updates…",
                     "", "About MyDM", "Tell a Friend"],
            "Registration": ["About this build",
                             "No registration is required for MyDM"],
        }
        for name, want in expected.items():
            self.assertEqual(labels(submenu(top, name)), want, name)

        tasks = submenu(top, "Tasks")
        self.assertEqual(labels(submenu(tasks, "Export")),
                         ["To text file", "To MyDM file"])
        self.assertEqual(labels(submenu(tasks, "Import")),
                         ["From text file", "From MyDM file"])
        downloads = submenu(top, "Downloads")
        self.assertEqual(labels(submenu(downloads, "Speed Limiter")),
                         ["Turn on", "Turn off", "", "Settings…"])
        view = submenu(top, "View")
        self.assertEqual(
            labels(submenu(view, "Arrange files")),
            ["By Order Of Addition", "By File Name", "By Size", "By Status",
             "By Time Left", "By Transfer Rate", "By Last Try Date",
             "By Description", "By Queue", "By Save Path", "By Referer",
             "By Parent Web Page", "", "Descending"])
        self.assertEqual(labels(submenu(view, "Toolbar")),
                         ["Large Buttons", "Small Buttons", "Default size", "",
                          "Show / hide buttons…"])
        self.assertEqual(labels(submenu(view, "Font")),
                         ["Choose Font…", "Reset to default Font"])
        self.assertTrue(state_of(view, "Language: English") & MF_GRAYED)
        registration = submenu(top, "Registration")
        self.assertTrue(
            state_of(registration, "No registration is required for MyDM")
            & MF_GRAYED)

        WM_INITMENUPOPUP, WM_COMMAND = 0x0117, 0x0111
        # Python rebuilds the menu on every click; Win32 sends
        # WM_INITMENUPOPUP. Dark theme is the default: Light mode unchecked.
        user32.SendMessageW(window, WM_INITMENUPOPUP, view, 0)
        self.assertFalse(state_of(view, "Light mode") & MF_CHECKED)
        arrange = submenu(view, "Arrange files")
        self.assertTrue(state_of(arrange, "By Order Of Addition") & MF_CHECKED)
        self.assertFalse(state_of(arrange, "Descending") & MF_CHECKED)
        user32.SendMessageW(window, WM_COMMAND, 138, 0)  # ID_THEME_DARK
        user32.SendMessageW(window, WM_INITMENUPOPUP, view, 0)
        self.assertTrue(state_of(view, "Light mode") & MF_CHECKED)
        user32.SendMessageW(window, WM_COMMAND, 138, 0)

        # Downloads queue cascades are populated from persisted queues with
        # raw names (Default, not the toolbar's Main alias) and stay enabled.
        for caption in ("Start queue", "Stop queue"):
            cascade = submenu(downloads, caption)
            user32.SendMessageW(window, WM_INITMENUPOPUP, cascade, 0)
            self.assertEqual(labels(cascade), ["Default", "Night"])
            for _label, state in entries(cascade):
                self.assertFalse(state & (MF_GRAYED | MF_DISABLED), caption)

        # File commands follow Python's selection states; no selection
        # disables every command.
        file_menu = submenu(top, "File")
        user32.SendMessageW(window, WM_INITMENUPOPUP, file_menu, 0)
        for label in expected["File"]:
            if label:
                self.assertTrue(state_of(file_menu, label) & MF_GRAYED, label)
        user32.PostMessageW(window, WM_COMMAND, 132, 0)  # Exit
        self.assertEqual(proc.wait(timeout=12), 0)

    def test_named_queue_stop_isolates_another_active_queue(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), SlowQueueHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        env = os.environ.copy()
        for name in ("APPDATA", "LOCALAPPDATA", "USERPROFILE"):
            path = pathlib.Path(self.temp.name) / name
            path.mkdir()
            env[name] = str(path)
        env["MYDM_NATIVE_ALLOW_PRIVATE_HOSTS"] = "1"
        downloads = pathlib.Path(env["USERPROFILE"]) / "Downloads"
        downloads.mkdir()
        db = pathlib.Path(env["LOCALAPPDATA"]) / "MyDM" / "native-preview.sqlite3"
        db.parent.mkdir()
        self.assertEqual(self.run_native("--recover", db), 0)
        base = f"http://127.0.0.1:{server.server_port}"
        with closing(sqlite3.connect(db)) as conn:
            conn.execute("INSERT INTO native_settings(key,value) "
                         "VALUES('max_concurrent','2')")
            conn.execute("INSERT INTO native_settings(key,value) "
                         "VALUES('selected_queue','Slow')")
            for name in ("Default", "Slow"):
                conn.execute(
                    "INSERT OR REPLACE INTO native_queues(name,max_active,running) "
                    "VALUES(?,1,0)", (name,))
            for name, queue in (("default.bin", "Default"),
                                ("slow.bin", "Slow")):
                conn.execute(
                    "INSERT INTO native_jobs(url,filename,path,status,queue,origin) "
                    "VALUES(?,?,?,'queued',?,'manual')",
                    (f"{base}/{name}", name, str(downloads / name), queue))
            conn.commit()
        proc = subprocess.Popen((str(EXE), "--ui-test"), env=env)
        self.addCleanup(
            lambda p=proc: (p.kill(), p.wait()) if p.poll() is None else None)
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.FindWindowExW.argtypes = (
            wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR)
        user32.FindWindowExW.restype = wintypes.HWND
        user32.GetWindowThreadProcessId.argtypes = (
            wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
        user32.PostMessageW.argtypes = (
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        window = None
        deadline = time.monotonic() + 5
        while not window and time.monotonic() < deadline:
            window = find_preview_window(user32, proc.pid)
            if not window:
                time.sleep(.05)
        self.assertTrue(window)

        def rows():
            with closing(sqlite3.connect(db)) as conn:
                return dict(conn.execute(
                    "SELECT filename,status FROM native_jobs").fetchall())

        def queues():
            with closing(sqlite3.connect(db)) as conn:
                return dict(conn.execute(
                    "SELECT name,running FROM native_queues").fetchall())

        def wait_for(predicate, timeout=12):
            end = time.monotonic() + timeout
            while time.monotonic() < end:
                if predicate():
                    return True
                time.sleep(.05)
            return False

        # Body Start uses queue_target: the persisted sidebar queue is Slow,
        # so the Default job must stay queued.
        user32.PostMessageW(window, 0x0111, 113, 0)
        self.assertTrue(wait_for(lambda: rows().get("slow.bin") == "downloading"))
        self.assertEqual(rows().get("default.bin"), "queued")
        # Start Default from the named menu range; both now have a transfer.
        user32.PostMessageW(window, 0x0111, 140, 0)
        self.assertTrue(
            wait_for(lambda: rows().get("default.bin") == "downloading"))
        self.assertEqual(rows(), {"default.bin": "downloading",
                                  "slow.bin": "downloading"})
        # Body Stop targets Slow only. It must not call global stop-all.
        user32.PostMessageW(window, 0x0111, 114, 0)
        self.assertTrue(wait_for(lambda: rows().get("slow.bin") == "paused"))
        self.assertEqual(rows().get("default.bin"), "downloading")
        self.assertEqual(queues(), {"Default": 1, "Slow": 0})
        # Repeating Stop is not a toggle: Slow stays stopped.
        user32.PostMessageW(window, 0x0111, 114, 0)
        time.sleep(.4)
        self.assertEqual(rows().get("slow.bin"), "paused")
        self.assertEqual(queues(), {"Default": 1, "Slow": 0})
        # The other queue finishes untouched and byte-exact.
        self.assertTrue(wait_for(lambda: rows().get("default.bin") == "completed"))
        self.assertEqual(read_bytes_shared(downloads / "default.bin"),
                         SlowQueueHandler.chunk * SlowQueueHandler.chunks)
        # The stopped transfer left an intact prefix partial, not a corrupt
        # or truncated-to-zero file, and resuming it finishes exactly.
        partial = downloads / "slow.bin.part"
        self.assertTrue(wait_for(lambda: partial.exists() and
                                 partial.stat().st_size > 0))
        blob = partial.read_bytes()
        self.assertEqual(set(blob), {ord("s")})
        self.assertLess(len(blob), len(SlowQueueHandler.chunk) *
                        SlowQueueHandler.chunks)
        user32.PostMessageW(window, 0x0111, 141, 0)  # Start Slow from menu
        self.assertTrue(wait_for(lambda: rows().get("slow.bin") == "completed"))
        self.assertEqual(read_bytes_shared(downloads / "slow.bin"),
                         SlowQueueHandler.chunk * SlowQueueHandler.chunks)
        user32.PostMessageW(window, 0x0111, 132, 0)
        self.assertEqual(proc.wait(timeout=12), 0)

    def test_legacy_database_is_shown_read_only_and_unmodified(self):
        from core.state import StateStore

        env = os.environ.copy()
        for name in ("APPDATA", "LOCALAPPDATA", "USERPROFILE"):
            path = pathlib.Path(self.temp.name) / name
            path.mkdir()
            env[name] = str(path)
        legacy = pathlib.Path(env["APPDATA"]) / "MyDM" / "downloads.sqlite3"
        legacy.parent.mkdir()
        folder = str(pathlib.Path(self.temp.name) / "finished")
        pathlib.Path(folder).mkdir()
        store = StateStore(str(legacy))
        # Real Python rows: several statuses, a null final path, a large size
        # and a non-ASCII filename. The native view must show all of them.
        rows = [
            ("old-done.bin", "completed", 4096, 4096,
             str(pathlib.Path(folder) / "old-done.bin")),
            ("old-live.bin", "downloading", 8192, 2048, None),
            ("old-paused.bin", "paused", 1000, 500, ""),
            ("café-Ünïcode.bin", "error", 0, 0, None),
        ]
        for name, status, total, done, final in rows:
            job = {
                "id": f"legacy-{name}", "url": f"https://example.test/{name}",
                "filename": name, "dest_dir": folder,
                "temp_path": str(pathlib.Path(folder) / (name + ".part")),
                "queue_name": "Default", "status": status,
                "total_size": total, "bytes_downloaded": done,
                "created_at": 1, "updated_at": 1,
            }
            if final is not None:
                job["final_path"] = final
            store.create_job(job)
        store.close()
        before = hashlib.sha256(legacy.read_bytes()).hexdigest()
        self.assertEqual(self.run_native("--legacy-check", legacy, rows[0][0]), 0)
        self.assertEqual(self.run_native("--legacy-check", legacy, "not-there"), 5)

        proc = subprocess.Popen((str(EXE), "--ui-test"), env=env)
        self.addCleanup(
            lambda p=proc: (p.kill(), p.wait()) if p.poll() is None else None)
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.FindWindowW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR)
        user32.FindWindowW.restype = wintypes.HWND
        user32.GetWindowThreadProcessId.argtypes = (
            wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
        user32.GetDlgItem.argtypes = (wintypes.HWND, ctypes.c_int)
        user32.GetDlgItem.restype = wintypes.HWND
        user32.SendMessageW.argtypes = (
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        user32.SendMessageW.restype = wintypes.LPARAM
        user32.PostMessageW.argtypes = (
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        deadline = time.monotonic() + 5
        window = None
        while not window and time.monotonic() < deadline:
            candidate = find_preview_window(user32, proc.pid)
            pid = wintypes.DWORD()
            if candidate:
                user32.GetWindowThreadProcessId(candidate, ctypes.byref(pid))
            window = candidate if pid.value == proc.pid else None
            if not window:
                time.sleep(.05)
        self.assertTrue(window)
        list_view = None
        while not list_view and time.monotonic() < deadline:
            list_view = user32.GetDlgItem(window, 103)
            if not list_view:
                time.sleep(.05)
        self.assertTrue(list_view)
        deadline = time.monotonic() + 5
        while (user32.SendMessageW(list_view, 0x1004, 0, 0) != len(rows) and
               time.monotonic() < deadline):
            time.sleep(.05)
        self.assertEqual(user32.SendMessageW(list_view, 0x1004, 0, 0), len(rows))

        # Selecting a legacy row reports it as read-only and exposes no URL.
        details = user32.GetDlgItem(window, 107)
        point = (24 << 16) | 60  # first row
        user32.PostMessageW(list_view, 0x0201, 1, point)
        user32.PostMessageW(list_view, 0x0202, 0, point)
        buffer = ctypes.create_unicode_buffer(2048)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            user32.SendMessageW(details, 0x000D, len(buffer),
                                ctypes.addressof(buffer))
            if "Existing app (read-only)" in buffer.value:
                break
            time.sleep(.05)
        self.assertIn("Existing app (read-only)", buffer.value)
        self.assertEqual(user32.SendMessageW(list_view, 0x1032, 0, 0), 1)
        user32.PostMessageW(window, 0x0111, 132, 0)
        self.assertEqual(proc.wait(timeout=12), 0)
        self.assertEqual(hashlib.sha256(legacy.read_bytes()).hexdigest(), before)

    def test_failed_job_retries_with_backoff_then_resets(self):
        FlakyHandler.fail = True
        server = ThreadingHTTPServer(("127.0.0.1", 0), FlakyHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        env = os.environ.copy()
        for name in ("APPDATA", "LOCALAPPDATA", "USERPROFILE"):
            path = pathlib.Path(self.temp.name) / name
            path.mkdir()
            env[name] = str(path)
        db = pathlib.Path(env["LOCALAPPDATA"]) / "MyDM" / "native-preview.sqlite3"
        db.parent.mkdir()
        self.assertEqual(self.run_native("--recover", db), 0)
        env["MYDM_NATIVE_ALLOW_PRIVATE_HOSTS"] = "1"
        target = pathlib.Path(env["USERPROFILE"]) / "Downloads" / "retry.bin"
        with closing(sqlite3.connect(db)) as conn:
            conn.execute("INSERT OR REPLACE INTO native_queues"
                         "(name,max_active,running,max_retries) VALUES('Default',1,1,2)")
            conn.execute("INSERT INTO native_jobs(url,filename,path,status,origin) "
                         "VALUES(?,?,?,'queued','manual')",
                         (f"http://127.0.0.1:{server.server_port}/retry.bin",
                          target.name, str(target)))
            conn.commit()
        proc = subprocess.Popen((str(EXE), "--ui-test"), env=env)
        self.addCleanup(
            lambda p=proc: (p.kill(), p.wait()) if p.poll() is None else None)
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.FindWindowW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR)
        user32.FindWindowW.restype = wintypes.HWND
        user32.GetWindowThreadProcessId.argtypes = (
            wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
        user32.PostMessageW.argtypes = (
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        deadline = time.monotonic() + 5
        window = None
        while not window and time.monotonic() < deadline:
            candidate = find_preview_window(user32, proc.pid)
            pid = wintypes.DWORD()
            if candidate:
                user32.GetWindowThreadProcessId(candidate, ctypes.byref(pid))
            window = candidate if pid.value == proc.pid else None
            if not window:
                time.sleep(.05)
        self.assertTrue(window)
        user32.PostMessageW(window, 0x111, 113, 0)  # Start queue

        def state():
            with closing(sqlite3.connect(db)) as conn:
                return conn.execute(
                    "SELECT status,retry_count,next_retry_at FROM native_jobs"
                ).fetchone()

        # The first queue-level retry is recorded after run_download's bounded
        # connect attempts (1s + 2s + 4s backoff) finish.
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and state()[1] == 0:
            time.sleep(.05)
        status, retries, next_at = state()
        self.assertEqual((status, retries), ("queued", 1))
        self.assertGreater(next_at, time.time())

        # Release the retry immediately and wake the scheduler.
        FlakyHandler.fail = False
        with closing(sqlite3.connect(db)) as conn:
            conn.execute("UPDATE native_jobs SET next_retry_at=0")
            conn.commit()
        user32.PostMessageW(window, 0x8001, 0, 0)  # WM_UPDATED
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline and state() != ("completed", 0, 0.0):
            time.sleep(.05)
        self.assertEqual(state(), ("completed", 0, 0.0))
        self.assertEqual(read_bytes_shared(target), DATA)
        user32.PostMessageW(window, 0x0111, 132, 0)
        self.assertEqual(proc.wait(timeout=12), 0)

    def test_category_routes_completed_files_into_folders(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), DownloadHandler)
        server.seen_ranges = []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        env = os.environ.copy()
        for name in ("APPDATA", "LOCALAPPDATA", "USERPROFILE"):
            path = pathlib.Path(self.temp.name) / name
            path.mkdir()
            env[name] = str(path)
        db = pathlib.Path(env["LOCALAPPDATA"]) / "MyDM" / "native-preview.sqlite3"
        db.parent.mkdir()
        self.assertEqual(self.run_native("--recover", db), 0)
        env["MYDM_NATIVE_UI_TEST_URL"] = (
            f"http://127.0.0.1:{server.server_port}/archive.zip")
        env["MYDM_NATIVE_ALLOW_PRIVATE_HOSTS"] = "1"
        proc = subprocess.Popen((str(EXE), "--ui-test"), env=env)
        self.addCleanup(
            lambda p=proc: (p.kill(), p.wait()) if p.poll() is None else None)
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.FindWindowW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR)
        user32.FindWindowW.restype = wintypes.HWND
        user32.PostMessageW.argtypes = (
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        deadline = time.monotonic() + 5
        window = None
        while not window and time.monotonic() < deadline:
            window = find_preview_window(user32, proc.pid)
            if not window:
                time.sleep(.05)
        self.assertTrue(window)
        user32.PostMessageW(window, 0x0111, 113, 0)  # Start queue
        routed = (pathlib.Path(env["USERPROFILE"]) / "Downloads" / "Compressed" /
                  "archive.zip")
        # The routed file appears when finalize moves it, before the completed
        # status is persisted; file existence is not a completion signal.
        # Poll for the persisted (status, path) pair the test is about.
        deadline = time.monotonic() + 12
        state = None
        while time.monotonic() < deadline:
            if routed.exists() and db.exists():
                with closing(sqlite3.connect(db)) as conn:
                    state = conn.execute(
                        "SELECT status,path FROM native_jobs").fetchone()
                if state == ("completed", str(routed)):
                    break
            time.sleep(.05)
        self.assertTrue(routed.exists())
        self.assertEqual(read_bytes_shared(routed), DATA)
        self.assertEqual(state, ("completed", str(routed)))
        user32.PostMessageW(window, 0x0111, 132, 0)
        self.assertEqual(proc.wait(timeout=12), 0)

    def test_queue_schedule_gates_start_until_due(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), DownloadHandler)
        server.seen_ranges = []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        env = os.environ.copy()
        for name in ("APPDATA", "LOCALAPPDATA", "USERPROFILE"):
            path = pathlib.Path(self.temp.name) / name
            path.mkdir()
            env[name] = str(path)
        db = pathlib.Path(env["LOCALAPPDATA"]) / "MyDM" / "native-preview.sqlite3"
        db.parent.mkdir()
        self.assertEqual(self.run_native("--recover", db), 0)
        env["MYDM_NATIVE_ALLOW_PRIVATE_HOSTS"] = "1"
        target = pathlib.Path(env["USERPROFILE"]) / "Downloads" / "scheduled.bin"
        future = int(time.time()) + 3600
        with closing(sqlite3.connect(db)) as conn:
            conn.execute("INSERT OR REPLACE INTO native_queues"
                         "(name,max_active,running,max_retries,schedule_json) "
                         "VALUES('Default',1,1,0,?)",
                         (json.dumps({"mode": "once", "start_at": future}),))
            conn.execute("INSERT INTO native_jobs(url,filename,path,status,origin) "
                         "VALUES(?,?,?,'queued','manual')",
                         (f"http://127.0.0.1:{server.server_port}/scheduled.bin",
                          target.name, str(target)))
            conn.commit()
        proc = subprocess.Popen((str(EXE), "--ui-test"), env=env)
        self.addCleanup(
            lambda p=proc: (p.kill(), p.wait()) if p.poll() is None else None)
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.FindWindowW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR)
        user32.FindWindowW.restype = wintypes.HWND
        user32.GetWindowThreadProcessId.argtypes = (
            wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
        user32.PostMessageW.argtypes = (
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        deadline = time.monotonic() + 5
        window = None
        while not window and time.monotonic() < deadline:
            candidate = find_preview_window(user32, proc.pid)
            pid = wintypes.DWORD()
            if candidate:
                user32.GetWindowThreadProcessId(candidate, ctypes.byref(pid))
            window = candidate if pid.value == proc.pid else None
            if not window:
                time.sleep(.05)
        self.assertTrue(window)

        def status():
            with closing(sqlite3.connect(db)) as conn:
                return conn.execute("SELECT status FROM native_jobs").fetchone()[0]

        user32.PostMessageW(window, 0x111, 113, 0)  # Start queue
        time.sleep(1.5)
        self.assertEqual(status(), "queued")
        self.assertFalse(target.exists())
        # Move the start time into the past; the next scheduler pass runs it.
        with closing(sqlite3.connect(db)) as conn:
            conn.execute("UPDATE native_queues SET schedule_json=? WHERE name='Default'",
                         (json.dumps({"mode": "once",
                                      "start_at": int(time.time()) - 10}),))
            conn.commit()
        user32.PostMessageW(window, 0x8001, 0, 0)  # WM_UPDATED
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline and status() != "completed":
            time.sleep(.05)
        self.assertEqual(status(), "completed")
        self.assertEqual(read_bytes_shared(target), DATA)
        user32.PostMessageW(window, 0x0111, 132, 0)
        self.assertEqual(proc.wait(timeout=12), 0)

    def test_arrange_files_toggles_and_interleaves_python_history(self):
        env = os.environ.copy()
        for name in ("APPDATA", "LOCALAPPDATA", "USERPROFILE"):
            path = pathlib.Path(self.temp.name) / name
            path.mkdir()
            env[name] = str(path)
        db = pathlib.Path(env["LOCALAPPDATA"]) / "MyDM" / "native-preview.sqlite3"
        db.parent.mkdir()
        self.assertEqual(self.run_native("--recover", db), 0)
        with closing(sqlite3.connect(db)) as conn:
            conn.executemany(
                "INSERT INTO native_jobs(url,filename,path,status,created_at) "
                "VALUES('https://example.test/',?,?,'paused',?)",
                [("b.zip", "B", 120), ("a.zip", "A", 100)])
            conn.commit()
        history = pathlib.Path(env["APPDATA"]) / "MyDM" / "downloads.sqlite3"
        history.parent.mkdir()
        with closing(sqlite3.connect(history)) as conn:
            conn.execute("CREATE TABLE downloads(filename,final_path,status,"
                         "total_size,bytes_downloaded,created_at REAL)")
            conn.executemany("INSERT INTO downloads VALUES(?,?,'paused',1,0,?)",
                             [("c.zip", "C", 110.8), ("y.zip", "Y", 110.2),
                              ("d.zip", "D", 130)])
            conn.commit()
        before = history.read_bytes()
        proc = subprocess.Popen((str(EXE), "--ui-test"), env=env)
        self.addCleanup(lambda: (proc.kill(), proc.wait()) if proc.poll() is None else None)
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.GetDlgItem.argtypes = (wintypes.HWND, ctypes.c_int)
        user32.GetDlgItem.restype = wintypes.HWND
        send = user32.SendMessageW
        send.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        send.restype = wintypes.LPARAM
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            window = find_preview_window(user32, proc.pid)
            listing = user32.GetDlgItem(window, 103) if window else None
            if listing and send(listing, 0x1004, 0, 0) == 5:
                break
            time.sleep(.05)
        else:
            self.fail("Mixed download history did not load")

        # Select y.zip via the test Find box, then clear the filter.
        # Track its actual row using LVM_GETNEXTITEM
        # (LVNI_SELECTED), without passing ListView pointers across processes.
        search = user32.GetDlgItem(window, 130)
        send(search, 0x0102, ord("y"), 0)
        self.assertEqual(send(listing, 0x1004, 0, 0), 1)
        send(window, 0x111, 220, 0)  # Find Next
        send(search, 0x0102, 8, 0)  # Backspace
        self.assertEqual(send(listing, 0x1004, 0, 0), 5)

        def selected_index():
            return send(listing, 0x100C, -1, 2)

        self.assertEqual(selected_index(), 1)  # a, y, c, b, d
        send(window, 0x111, 272, 0)  # Order of addition, newest first
        self.assertEqual(selected_index(), 3)
        send(window, 0x111, 272, 0)
        self.assertEqual(selected_index(), 1)
        send(window, 0x111, 273, 0)  # File name, ascending
        self.assertEqual(selected_index(), 4)
        send(window, 0x111, 273, 0)
        self.assertEqual(selected_index(), 0)
        send(window, 0x111, 284, 0)  # Explicit Descending command
        self.assertEqual(selected_index(), 4)
        send(window, 0x111, 132, 0)
        self.assertEqual(proc.wait(timeout=12), 0)
        self.assertEqual(history.read_bytes(), before)

    def test_theme_and_column_toggles_persist(self):
        env = os.environ.copy()
        for name in ("APPDATA", "LOCALAPPDATA", "USERPROFILE"):
            path = pathlib.Path(self.temp.name) / name
            path.mkdir()
            env[name] = str(path)
        db = pathlib.Path(env["LOCALAPPDATA"]) / "MyDM" / "native-preview.sqlite3"
        db.parent.mkdir()
        self.assertEqual(self.run_native("--recover", db), 0)
        proc = subprocess.Popen((str(EXE), "--ui-test"), env=env)
        self.addCleanup(
            lambda p=proc: (p.kill(), p.wait()) if p.poll() is None else None)
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.FindWindowW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR)
        user32.FindWindowW.restype = wintypes.HWND
        user32.GetWindowThreadProcessId.argtypes = (
            wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
        user32.PostMessageW.argtypes = (
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        user32.FindWindowExW.argtypes = (
            wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR)
        user32.FindWindowExW.restype = wintypes.HWND
        user32.SendMessageW.argtypes = (
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        user32.SendMessageW.restype = wintypes.LPARAM
        user32.GetDlgItem.argtypes = (wintypes.HWND, ctypes.c_int)
        user32.GetDlgItem.restype = wintypes.HWND
        user32.GetWindowLongPtrW.argtypes = (wintypes.HWND, ctypes.c_int)
        user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        user32.GetClientRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
        deadline = time.monotonic() + 5
        window = None
        while not window and time.monotonic() < deadline:
            candidate = find_preview_window(user32, proc.pid)
            pid = wintypes.DWORD()
            if candidate:
                user32.GetWindowThreadProcessId(candidate, ctypes.byref(pid))
            window = candidate if pid.value == proc.pid else None
            if not window:
                time.sleep(.05)
        self.assertTrue(window)
        deadline = time.monotonic() + 5
        listview = treeview = None
        while time.monotonic() < deadline and not (listview and treeview):
            listview = user32.FindWindowExW(window, None, "SysListView32", None)
            treeview = user32.FindWindowExW(window, None, "SysTreeView32", None)
            if not (listview and treeview):
                time.sleep(.05)
        self.assertTrue(listview)
        self.assertTrue(treeview)
        # All twelve live Python toolbar actions must be real owner-drawn
        # controls, not decorative icons that swallow the existing commands.
        toolbar_ids = (102, 104, 105, 118, 111, 117,
                       217, 218, 113, 114, 139, 265, 266, 267)
        for command in toolbar_ids:
            button = user32.GetDlgItem(window, command)
            self.assertTrue(button, f"missing toolbar action {command}")
            self.assertEqual(user32.GetWindowLongPtrW(button, -16) & 0xF,
                             0xB, f"action {command} is not owner-drawn")
        button_rect = wintypes.RECT()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            user32.GetClientRect(user32.GetDlgItem(window, 102),
                                 ctypes.byref(button_rect))
            if button_rect.bottom >= 35:
                break
            time.sleep(.05)
        self.assertGreaterEqual(button_rect.bottom, 35)
        # LVM_GETBKCOLOR = LVM_FIRST + 0; TVM_GETBKCOLOR = TV_FIRST + 31.
        self.assertEqual(user32.SendMessageW(listview, 0x1000, 0, 0), 0x252525)
        self.assertEqual(user32.SendMessageW(treeview, 0x111F, 0, 0), 0x252525)
        user32.PostMessageW(window, 0x0111, 138, 0)  # Dark theme toggle

        def setting(key):
            with closing(sqlite3.connect(db)) as conn:
                row = conn.execute("SELECT value FROM native_settings "
                                   "WHERE key=?", (key,)).fetchone()
            return row[0] if row else None

        deadline = time.monotonic() + 5
        while setting("theme") != "light" and time.monotonic() < deadline:
            time.sleep(.05)
        self.assertEqual(setting("theme"), "light")
        deadline = time.monotonic() + 5
        while user32.SendMessageW(listview, 0x1000, 0, 0) != 0xFFFFFF and time.monotonic() < deadline:
            time.sleep(.05)
        self.assertEqual(user32.SendMessageW(listview, 0x1000, 0, 0), 0xFFFFFF)
        self.assertEqual(user32.SendMessageW(treeview, 0x111F, 0, 0), 0xFFFFFF)
        # Python 7-column layout, persisted in name-keyed settings.
        # Header item count (HDM_GETITEMCOUNT) is the reliable probe here.
        header = user32.SendMessageW(listview, 0x101F, 0, 0)
        self.assertTrue(header)
        self.assertEqual(user32.SendMessageW(header, 0x1200, 0, 0), 7)
        self.assertEqual(setting("column_layout_version"), "python7_v1")
        order = json.loads(setting("column_order"))
        self.assertEqual(order[0], "name")
        self.assertEqual(order[-1], "desc")
        self.assertEqual(len(order), 7)
        self.assertIn("rate", json.loads(setting("column_visible")))
        self.assertEqual(setting("sort_column"), "added")
        user32.PostMessageW(window, 0x0111, 132, 0)  # tray Exit
        self.assertEqual(proc.wait(timeout=12), 0)

    def test_grabber_scans_pages_and_queues_selected_files(self):
        # Python and the preview omit literal 127.0.0.1 from discovered links.
        # Use another loopback address instead of binding to the LAN adapter.
        host_ip = "127.0.0.2"
        server = ThreadingHTTPServer((host_ip, 0), GrabberHandler)
        server.requests = []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        env = os.environ.copy()
        env.pop("MYDM_NATIVE_ALLOW_PRIVATE_HOSTS", None)
        for name in ("APPDATA", "LOCALAPPDATA", "USERPROFILE"):
            path = pathlib.Path(self.temp.name) / name
            path.mkdir()
            env[name] = str(path)
        db = pathlib.Path(env["LOCALAPPDATA"]) / "MyDM" / "native-preview.sqlite3"
        db.parent.mkdir()
        self.assertEqual(self.run_native("--recover", db), 0)
        proc = subprocess.Popen((str(EXE), "--ui-test"), env=env)
        self.addCleanup(
            lambda p=proc: (p.kill(), p.wait()) if p.poll() is None else None)
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.FindWindowW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR)
        user32.FindWindowW.restype = wintypes.HWND
        user32.GetWindowThreadProcessId.argtypes = (
            wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
        user32.EnumWindows.argtypes = (
            ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM),
            wintypes.LPARAM)
        user32.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
        user32.GetDlgItem.argtypes = (wintypes.HWND, ctypes.c_int)
        user32.GetDlgItem.restype = wintypes.HWND
        user32.SendMessageW.argtypes = (
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        user32.SendMessageW.restype = wintypes.LPARAM
        user32.PostMessageW.argtypes = (
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

        def find_window(class_name):
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                found = []

                @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
                def record(hwnd, _):
                    pid = wintypes.DWORD()
                    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                    if pid.value == proc.pid:
                        name = ctypes.create_unicode_buffer(128)
                        user32.GetClassNameW(hwnd, name, len(name))
                        if name.value == class_name:
                            found.append(hwnd)
                    return True

                user32.EnumWindows(record, 0)
                if found:
                    return found[0]
                time.sleep(.05)
            return None

        window = find_window("MyDMNativePreview")
        self.assertTrue(window)
        user32.PostMessageW(window, 0x0111, 139, 0)  # Downloads > Grabber
        grabber = find_window("MyDMNativeGrabber")
        self.assertTrue(grabber)
        url_edit = user32.GetDlgItem(grabber, 401)
        depth_edit = user32.GetDlgItem(grabber, 402)
        results = user32.GetDlgItem(grabber, 404)
        self.assertTrue(url_edit and depth_edit and results)

        def set_text(control, value):
            buffer = ctypes.c_wchar_p(value)
            user32.SendMessageW(control, 0x000C, 0,
                                ctypes.cast(buffer, ctypes.c_void_p).value)

        authority = f"{host_ip}:{server.server_port}"
        set_text(url_edit, f"http://{authority}/start")
        set_text(depth_edit, "1")
        user32.PostMessageW(grabber, 0x0111, 403, 0)  # Scan
        deadline = time.monotonic() + 15
        while (user32.SendMessageW(results, 0x1004, 0, 0) < 4 and
               time.monotonic() < deadline):
            time.sleep(.05)
        self.assertEqual(user32.SendMessageW(results, 0x1004, 0, 0), 4)
        self.assertEqual(server.requests, [(path, authority, host_ip)
                                           for path in ("/start", "/index.html", "/page2.html")])
        user32.PostMessageW(grabber, 0x0111, 406, 0)  # Select all
        user32.PostMessageW(grabber, 0x0111, 405, 0)  # Download selected
        deadline = time.monotonic() + 10
        names = []
        while time.monotonic() < deadline:
            with closing(sqlite3.connect(db)) as conn:
                names = sorted(row[0] for row in conn.execute(
                    "SELECT filename FROM native_jobs"))
            if len(names) == 4:
                break
            time.sleep(.05)
        self.assertEqual(names, ["archive.zip", "doc.pdf", "photo.jpg", "song.mp3"])
        with closing(sqlite3.connect(db)) as conn:
            self.assertEqual(conn.execute(
                "SELECT DISTINCT origin FROM native_jobs").fetchall(), [("manual",)])
        user32.PostMessageW(grabber, 0x0111, 407, 0)  # Close grabber
        user32.PostMessageW(window, 0x0111, 132, 0)  # tray Exit
        self.assertEqual(proc.wait(timeout=12), 0)

    def test_add_link_dialog_resolves_name_type_size_and_allows_override(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), LinkInfoHandler)
        sink = ThreadingHTTPServer(("127.0.0.1", 0), LinkInfoHandler)
        server.redirect_target = f"http://127.0.0.1:{sink.server_port}/opaque?download=1"
        for endpoint in (server, sink):
            endpoint.requests = []
            threading.Thread(target=endpoint.serve_forever, daemon=True).start()
            self.addCleanup(endpoint.server_close)
            self.addCleanup(endpoint.shutdown)
        env = os.environ.copy()
        env.pop("MYDM_NATIVE_ALLOW_PRIVATE_HOSTS", None)
        for name in ("APPDATA", "LOCALAPPDATA", "USERPROFILE"):
            path = pathlib.Path(self.temp.name) / name
            path.mkdir()
            env[name] = str(path)
        download_dir = pathlib.Path(env["USERPROFILE"]) / "Downloads"
        download_dir.mkdir()
        db = pathlib.Path(env["LOCALAPPDATA"]) / "MyDM" / "native-preview.sqlite3"
        db.parent.mkdir()
        self.assertEqual(self.run_native("--recover", db), 0)
        proc = subprocess.Popen((str(EXE), "--ui-dialog-test"), env=env)
        self.addCleanup(
            lambda p=proc: (p.kill(), p.wait()) if p.poll() is None else None)
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.IsWindowVisible.argtypes = (wintypes.HWND,)
        callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        user32.EnumWindows.argtypes = (callback, wintypes.LPARAM)
        user32.GetWindowThreadProcessId.argtypes = (
            wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
        user32.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
        user32.GetDlgItem.argtypes = (wintypes.HWND, ctypes.c_int)
        user32.GetDlgItem.restype = wintypes.HWND
        user32.PostMessageW.argtypes = (
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        user32.SendMessageW.argtypes = (
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        user32.SendMessageW.restype = wintypes.LPARAM

        def find(class_name):
            end = time.monotonic() + 6
            while time.monotonic() < end:
                windows = []

                @callback
                def record(hwnd, _):
                    pid = wintypes.DWORD()
                    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                    if pid.value == proc.pid:
                        name = ctypes.create_unicode_buffer(128)
                        user32.GetClassNameW(hwnd, name, len(name))
                        # Add URL initializes the edit values after creating the
                        # controls. Wait for ShowWindow before typing into them.
                        if name.value == class_name and user32.IsWindowVisible(hwnd):
                            windows.append(hwnd)
                    return True

                user32.EnumWindows(record, 0)
                if windows:
                    return windows[0]
                time.sleep(.05)
            self.fail(f"{class_name} not shown; exit={proc.poll()}")

        def set_text(control, value):
            buffer = ctypes.c_wchar_p(value)
            user32.SendMessageW(control, 0x000C, 0,
                                ctypes.cast(buffer, ctypes.c_void_p).value)

        def get_text(control):
            buffer = ctypes.create_unicode_buffer(2048)
            user32.SendMessageW(control, 0x000D, len(buffer),
                                ctypes.cast(buffer, ctypes.c_void_p).value)
            return buffer.value

        window = find("MyDMNativePreview")
        user32.PostMessageW(window, 0x0111, 102, 0)
        dialog = find("MyDMNativeAddLink")
        deadline = time.monotonic() + 5
        url = name = info = threads = speed = None
        while time.monotonic() < deadline:
            url = user32.GetDlgItem(dialog, 601)
            name = user32.GetDlgItem(dialog, 602)
            info = user32.GetDlgItem(dialog, 608)
            threads = user32.GetDlgItem(dialog, 610)
            speed = user32.GetDlgItem(dialog, 612)
            if url and name and info and threads and speed:
                break
            time.sleep(.05)
        self.assertTrue(url and name and info and threads and speed)
        source = f"http://127.0.0.1:{server.server_port}/page?signed=synthetic"
        set_text(user32.GetDlgItem(dialog, 603), source)
        set_text(url, f"http://127.0.0.1:{server.server_port}/redirect")
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            if get_text(name) == "résumé.pdf" and "KB" in get_text(info):
                break
            time.sleep(.05)
        self.assertEqual(get_text(name), "résumé.pdf")
        self.assertEqual(server.requests, [
            ("/redirect", f"127.0.0.1:{server.server_port}", "bytes=0-15", source, "127.0.0.1")])
        self.assertEqual(sink.requests, [
            ("/opaque?download=1", f"127.0.0.1:{sink.server_port}", "bytes=0-15", None, "127.0.0.1")])
        # Python's preview label carries only the size (main.py:302-303).
        self.assertTrue(get_text(info).startswith("Size: "))
        self.assertIn("KB", get_text(info))
        self.assertNotIn("application/pdf", get_text(info))
        # Manual edits must not be replaced by a late probe or URL change.
        set_text(name, "my-report.pdf")
        set_text(threads, "2")
        set_text(speed, "128")
        user32.PostMessageW(dialog, 0x0111, 605, 0)
        deadline = time.monotonic() + 5
        rows = []
        while time.monotonic() < deadline:
            with closing(sqlite3.connect(db)) as conn:
                rows = conn.execute(
                    "SELECT filename,path,status,threads,speed_limit "
                    "FROM native_jobs").fetchall()
            if rows:
                break
            time.sleep(.05)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], "my-report.pdf")
        self.assertEqual(rows[0][3:], (2, 128 * 1024))
        # The destination/category is resolved before the duplicate check
        # (Python destination_for), so the job starts in its category folder.
        self.assertEqual(pathlib.Path(rows[0][1]).parent,
                         download_dir / "Documents")
        user32.IsWindow.argtypes = (wintypes.HWND,)
        deadline = time.monotonic() + 5
        while user32.IsWindow(dialog) and time.monotonic() < deadline:
            time.sleep(.05)
        self.assertFalse(user32.IsWindow(dialog))
        user32.PostMessageW(window, 0x0111, 102, 0)
        dialog = find("MyDMNativeAddLink")
        # Without a manual override, the HTTP filename* from the redirected
        # response must persist into the job's File Name column and path.
        set_text(user32.GetDlgItem(dialog, 601),
                 f"http://127.0.0.1:{server.server_port}/redirect")
        name = user32.GetDlgItem(dialog, 602)
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline and get_text(name) != "résumé.pdf":
            time.sleep(.05)
        self.assertEqual(get_text(name), "résumé.pdf")
        user32.PostMessageW(dialog, 0x0111, 605, 0)
        deadline = time.monotonic() + 5
        rows = []
        while time.monotonic() < deadline:
            with closing(sqlite3.connect(db)) as conn:
                rows = conn.execute(
                    "SELECT filename,path FROM native_jobs "
                    "WHERE filename='résumé.pdf'").fetchall()
            if rows:
                break
            time.sleep(.05)
        self.assertEqual(len(rows), 1)
        self.assertEqual(pathlib.Path(rows[0][1]).name, "résumé.pdf")
        deadline = time.monotonic() + 5
        while user32.IsWindow(dialog) and time.monotonic() < deadline:
            time.sleep(.05)
        self.assertFalse(user32.IsWindow(dialog))
        user32.PostMessageW(window, 0x0111, 102, 0)
        dialog = find("MyDMNativeAddLink")
        # Without Content-Disposition, use the final path after redirects.
        set_text(user32.GetDlgItem(dialog, 601),
                 f"http://127.0.0.1:{server.server_port}/redirect-final")
        name = user32.GetDlgItem(dialog, 602)
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline and get_text(name) != "final-name.zip":
            time.sleep(.05)
        self.assertEqual(get_text(name), "final-name.zip")
        user32.PostMessageW(dialog, 0x0111, 605, 0)
        deadline = time.monotonic() + 5
        rows = []
        while time.monotonic() < deadline:
            with closing(sqlite3.connect(db)) as conn:
                rows = conn.execute(
                    "SELECT filename,path FROM native_jobs "
                    "WHERE filename='final-name.zip'").fetchall()
            if rows:
                break
            time.sleep(.05)
        self.assertEqual(len(rows), 1)
        self.assertEqual(pathlib.Path(rows[0][1]).name, "final-name.zip")
        deadline = time.monotonic() + 5
        while user32.IsWindow(dialog) and time.monotonic() < deadline:
            time.sleep(.05)
        self.assertFalse(user32.IsWindow(dialog))
        user32.PostMessageW(window, 0x0111, 102, 0)
        dialog = find("MyDMNativeAddLink")
        set_text(user32.GetDlgItem(dialog, 601),
                 f"http://127.0.0.1:{server.server_port}/nameless")
        name = user32.GetDlgItem(dialog, 602)
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline and get_text(name) != "nameless.png":
            time.sleep(.05)
        self.assertEqual(get_text(name), "nameless.png")
        user32.PostMessageW(dialog, 0x0111, 605, 0)
        deadline = time.monotonic() + 5
        while user32.IsWindow(dialog) and time.monotonic() < deadline:
            time.sleep(.05)
        self.assertFalse(user32.IsWindow(dialog))
        user32.PostMessageW(window, 0x0111, 102, 0)
        dialog = find("MyDMNativeAddLink")
        set_text(user32.GetDlgItem(dialog, 601),
                 f"http://127.0.0.1:{server.server_port}/generic")
        name = user32.GetDlgItem(dialog, 602)
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline and get_text(name) != "generic.bin":
            time.sleep(.05)
        # Python's resolver prioritizes application/octet-stream -> .bin
        # ahead of a sniffed PDF magic signature.
        self.assertEqual(get_text(name), "generic.bin")
        user32.PostMessageW(dialog, 0x0111, 609, 0)  # Cancel, no job
        user32.PostMessageW(window, 0x0111, 132, 0)
        self.assertEqual(proc.wait(timeout=12), 0)

    def test_expired_signed_link_refreshes_from_source_page(self):
        import base64 as _b64

        server = ThreadingHTTPServer(("127.0.0.1", 0), RefreshHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        db = pathlib.Path(self.temp.name) / "native.sqlite3"
        self.assertEqual(self.run_native("--recover", db), 0)
        host = f"127.0.0.1:{server.server_port}"
        old_token = _b64.urlsafe_b64encode(b"movie123|old").decode().rstrip("=")
        target = pathlib.Path(self.temp.name) / "movie.mp4"
        stale = DATA[:25]
        (pathlib.Path(str(target) + ".part")).write_bytes(stale)
        with closing(sqlite3.connect(db)) as conn:
            conn.execute(
                "INSERT INTO native_jobs(url,filename,path,status,headers,"
                "validator,done,size,origin) VALUES(?,?,?,'paused',?,?,?,?,'manual')",
                (f"http://{host}/media/movie.mp4?acctoken={old_token}",
                 "movie.mp4", str(target),
                 f"Referer: http://{host}/watch\r\n", '"old-version"',
                 len(stale), len(DATA)))
            job_id = conn.execute("SELECT id FROM native_jobs").fetchone()[0]
            conn.commit()
        # The refresh discovers the fresh signed link and byte-samples the
        # saved prefix against it (the soft ETag differs). The bytes match, but
        # a CLI run has no window to confirm adopting the new validator, so it
        # must refuse, keep the partial and never publish the fresh link.
        self.assertEqual(self.run_native("--resume", job_id, db), 4)
        new_token = _b64.urlsafe_b64encode(b"movie123|sig").decode().rstrip("=")
        with closing(sqlite3.connect(db)) as conn:
            url, display_url, status, error_code, error_message, validator = \
                conn.execute(
                    "SELECT url,display_url,status,error_code,error_message,"
                    "validator FROM native_jobs WHERE id=?", (job_id,)).fetchone()
        self.assertEqual(status, "error")
        self.assertEqual(error_code, "RESUME_UNSUPPORTED")
        self.assertIn("confirm", error_message)
        self.assertEqual(validator, '"old-version"')
        self.assertEqual(pathlib.Path(str(target) + ".part").read_bytes(), stale)
        self.assertFalse(target.exists())
        # The original durable URL is kept and the unconfirmed fresh link is
        # never persisted as the display address.
        self.assertIn(old_token, url)
        self.assertNotIn(new_token, url)
        self.assertEqual(display_url, "")

    def test_refreshed_link_updates_display_url_only_after_server_accepts(self):
        import base64 as _b64

        server = ThreadingHTTPServer(("127.0.0.1", 0), RefreshHandler)
        server.reject_resume_from = 25  # probe/sample work; actual resume 403
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        db = pathlib.Path(self.temp.name) / "native.sqlite3"
        self.assertEqual(self.run_native("--recover", db), 0)
        host = f"127.0.0.1:{server.server_port}"
        old_token = _b64.urlsafe_b64encode(b"movie123|old").decode().rstrip("=")
        target = pathlib.Path(self.temp.name) / "movie.mp4"
        stale = DATA[:25]
        (pathlib.Path(str(target) + ".part")).write_bytes(stale)
        with closing(sqlite3.connect(db)) as conn:
            conn.execute(
                "INSERT INTO native_jobs(url,filename,path,status,headers,"
                "validator,done,size,origin) VALUES(?,?,?,'paused',?,?,?,?,'manual')",
                (f"http://{host}/media/movie.mp4?acctoken={old_token}",
                 "movie.mp4", str(target),
                 f"Referer: http://{host}/watch\r\n", '"old-version"',
                 len(stale), len(DATA)))
            job_id = conn.execute("SELECT id FROM native_jobs").fetchone()[0]
            conn.commit()
        self.assertEqual(self.run_native("--resume", job_id, db), 4)
        self.assertFalse(target.exists())
        self.assertEqual(pathlib.Path(str(target) + ".part").read_bytes(),
                         stale)
        with closing(sqlite3.connect(db)) as conn:
            url, display_url, status = conn.execute(
                "SELECT url,display_url,status FROM native_jobs WHERE id=?",
                (job_id,)).fetchone()
        self.assertEqual(status, "error")
        new_token = _b64.urlsafe_b64encode(b"movie123|sig").decode().rstrip("=")
        self.assertIn(old_token, url)
        self.assertEqual(display_url, "")
        self.assertNotIn(new_token, display_url)

    def test_clear_completed_entries_keeps_paused_and_files(self):
        db = pathlib.Path(self.temp.name) / "native.sqlite3"
        self.assertEqual(self.run_native("--recover", db), 0)
        finished_file = pathlib.Path(self.temp.name) / "finished.bin"
        finished_file.write_bytes(b"done")
        with closing(sqlite3.connect(db)) as conn:
            completed = conn.execute(
                "INSERT INTO native_jobs(url,filename,path,status,size,done) "
                "VALUES('https://example.test/done','finished.bin',?,'completed',4,4)",
                (str(finished_file),)).lastrowid
            conn.execute(
                "INSERT INTO native_segments(job_id,idx,start,end,current) "
                "VALUES(?,0,0,3,4)", (completed,))
            paused = conn.execute(
                "INSERT INTO native_jobs(url,filename,path,status,size,done) "
                "VALUES('https://example.test/paused','paused.bin',"
                "'C:\\paused.bin','paused',10,3)").lastrowid
            conn.execute(
                "INSERT INTO native_segments(job_id,idx,start,end,current) "
                "VALUES(?,0,0,9,3)", (paused,))
            conn.commit()
        self.assertEqual(self.run_native("--clear-completed", db), 0)
        self.assertTrue(finished_file.exists())
        with closing(sqlite3.connect(db)) as conn:
            self.assertEqual(conn.execute(
                "SELECT id,status FROM native_jobs").fetchall(),
                [(paused, "paused")])
            self.assertEqual(conn.execute(
                "SELECT job_id FROM native_segments").fetchall(), [(paused,)])

    def test_remove_downloads_keeps_files_and_hides_read_only_history(self):
        class ActiveDownload(SlowHandler):
            chunks = 60
            seen = []

        server = ThreadingHTTPServer(("127.0.0.1", 0), ActiveDownload)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        root = pathlib.Path(self.temp.name)
        local, roaming = root / "local", root / "roaming"
        for folder in (local, roaming):
            (folder / "MyDM").mkdir(parents=True)
        env = dict(os.environ, LOCALAPPDATA=str(local), APPDATA=str(roaming),
                    USERPROFILE=str(root))
        env.pop("MYDM_NATIVE_UI_TEST_URL", None)
        env["MYDM_NATIVE_ALLOW_PRIVATE_HOSTS"] = "1"
        native = local / "MyDM" / "native-preview.sqlite3"
        self.assertEqual(self.run_native("--recover", native), 0)
        source = roaming / "MyDM" / "downloads.sqlite3"
        old_file, finished_file, active_file = (
            root / "history.bin", root / "finished.bin", root / "active.bin")
        old_file.write_bytes(b"Python payload")
        finished_file.write_bytes(b"Native payload")
        with closing(sqlite3.connect(source)) as conn:
            conn.execute("CREATE TABLE downloads(id TEXT PRIMARY KEY, filename TEXT, "
                         "final_path TEXT, status TEXT, total_size INTEGER, "
                         "bytes_downloaded INTEGER, created_at REAL)")
            conn.execute("INSERT INTO downloads VALUES(?,?,?,'completed',14,14,1)",
                         ("python-one", old_file.name, str(old_file)))
            conn.commit()
        old_db = source.read_bytes()
        url = f"http://127.0.0.1:{server.server_port}/active.bin"
        with closing(sqlite3.connect(native)) as conn:
            conn.executemany(
                "INSERT INTO native_jobs(url,filename,path,status,created_at,origin) "
                "VALUES(?,?,?,?,?,'manual')",
                [(url, finished_file.name, str(finished_file), "completed", 2),
                 (url, active_file.name, str(active_file), "paused", 3)])
            conn.execute("UPDATE native_queues SET running=0")
            conn.execute("INSERT INTO native_settings VALUES('progress_view','none')")
            conn.commit()

        user = ctypes.WinDLL("user32", use_last_error=True)
        user.GetDlgItem.argtypes, user.GetDlgItem.restype = (
            (wintypes.HWND, ctypes.c_int), wintypes.HWND)
        send = user.SendMessageW
        send.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        send.restype = wintypes.LPARAM
        user.PostMessageW.argtypes = send.argtypes
        user.IsWindowEnabled.argtypes = (wintypes.HWND,)
        user.IsWindowVisible.argtypes = (wintypes.HWND,)

        def wait(predicate, description):
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                value = predicate()
                if value:
                    return value
                time.sleep(.04)
            self.fail(description)

        def launch(expected):
            proc = subprocess.Popen((str(EXE), "--ui-test"), env=env)
            self.addCleanup(lambda: (proc.kill(), proc.wait()) if proc.poll() is None else None)
            window = wait(lambda: find_preview_window(user, proc.pid), "No preview")
            listing = wait(lambda: user.GetDlgItem(window, 103), "No list")
            # SendMessage waits until the window's WM_CREATE has finished.
            self.assertEqual(send(listing, 0x1004, 0, 0), expected)
            return proc, window, listing

        def confirm(window, button_id):
            def dialog_button():
                dialog = user.FindWindowExW(None, None, "MyDMNativeRemoveConfirm", None)
                if (dialog and user.IsWindowVisible(dialog) and
                        user.GetWindow(dialog, 4) == window):  # GW_OWNER
                    return user.GetDlgItem(dialog, button_id)
            return wait(dialog_button, "No remove confirmation")

        user.GetWindow.argtypes = (wintypes.HWND, ctypes.c_uint)
        user.GetWindow.restype = wintypes.HWND
        proc, window, listing = launch(3)
        remove = user.GetDlgItem(window, 111)
        send(listing, 0x100, 0x24, 0)  # Home: history is first
        if send(listing, 0x100C, -1, 2) != 0:  # LVM_GETNEXTITEM/LVNI_SELECTED
            user.PostMessageW(listing, 0x100, 0x20, 0)  # Space
        wait(lambda: send(listing, 0x100C, -1, 2) == 0,
             "History row not selected")
        self.assertTrue(user.IsWindowEnabled(remove))
        user.PostMessageW(listing, 0x100, 0x2E, 0)  # Delete key
        send(confirm(window, 503), 0xF5, 0, 0)  # No
        self.assertEqual(send(listing, 0x1004, 0, 0), 3)
        user.PostMessageW(listing, 0x100, 0x2E, 0)
        send(confirm(window, 502), 0xF5, 0, 0)  # Yes
        wait(lambda: send(listing, 0x1004, 0, 0) == 2, "History row still shown")
        send(window, 0x111, 132, 0)
        self.assertEqual(proc.wait(timeout=12), 0)
        self.assertEqual(source.read_bytes(), old_db)
        self.assertEqual(old_file.read_bytes(), b"Python payload")

        proc, window, listing = launch(2)
        remove = user.GetDlgItem(window, 111)
        send(listing, 0x100, 0x24, 0)  # Native completed row
        user.PostMessageW(remove, 0xF5, 0, 0)
        send(confirm(window, 502), 0xF5, 0, 0)
        wait(lambda: send(listing, 0x1004, 0, 0) == 1, "Finished row still shown")
        self.assertEqual(finished_file.read_bytes(), b"Native payload")

        send(window, 0x111, 113, 0)  # Start Main
        partial = active_file.with_suffix(".bin.part")
        media_dir = root / "active.bin.media"
        media_dir.mkdir()
        (media_dir / "seg_00000").write_bytes(b"stream segment")
        wait(lambda: partial.exists() and partial.stat().st_size > 0,
             "Transfer did not write a partial")
        send(listing, 0x100, 0x24, 0)
        # Home can focus the sole surviving row without selecting it after
        # the completed row was removed. Use a real keyboard toggle rather
        # than a cross-process pointer-bearing ListView state message.
        if send(listing, 0x100C, -1, 2) != 0:  # LVM_GETNEXTITEM/LVNI_SELECTED
            user.PostMessageW(listing, 0x100, 0x20, 0)  # Space
        wait(lambda: send(listing, 0x100C, -1, 2) == 0 and
             user.IsWindowEnabled(remove), "Active row not selected for Remove")
        user.PostMessageW(remove, 0xF5, 0, 0)
        send(confirm(window, 502), 0xF5, 0, 0)
        wait(lambda: send(listing, 0x1004, 0, 0) == 0,
             "Active download did not disappear after it stopped")
        # Removing an incomplete download permanently deletes its owned
        # partial file and .media stream work folder (Phase 1), never leaving
        # them in the Recycle Bin.
        self.assertFalse(partial.exists())
        self.assertFalse(media_dir.exists())
        self.assertFalse(active_file.exists())
        send(window, 0x111, 132, 0)
        self.assertEqual(proc.wait(timeout=12), 0)
        self.assertEqual(source.read_bytes(), old_db)

    def test_migrate_python_downloads_with_missing_optional_columns(self):
        root = pathlib.Path(self.temp.name)
        source = root / "downloads.sqlite3"
        config = root / "config.json"
        config.write_text(json.dumps({"theme": "light", "sort_column": "size"}),
                          encoding="utf-8")
        with closing(sqlite3.connect(source)) as conn:
            conn.execute("CREATE TABLE downloads(id TEXT PRIMARY KEY, url TEXT, "
                         "filename TEXT, final_path TEXT, status TEXT, "
                         "total_size INTEGER, bytes_downloaded INTEGER, created_at REAL)")
            conn.executemany(
                "INSERT INTO downloads VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
                [("one", "https://example.test/done.zip", "done.zip",
                  str(root / "done.zip"), "completed", 10, 10, 1),
                 ("two", "https://example.test/paused.zip", "paused.zip",
                  str(root / "paused.zip"), "paused", 100, 20, 2)])
            conn.commit()
        before = source.read_bytes()
        env = dict(os.environ, LOCALAPPDATA=str(root), APPDATA=str(root),
                   USERPROFILE=str(root))
        native = root / "MyDM" / "native-preview.sqlite3"
        native.parent.mkdir()
        self.assertEqual(self.run_native("--recover", native), 0)

        def migrate(database, *flags):
            return subprocess.run(
                (str(EXE), "--migrate-python-config", str(config),
                 "--python-downloads", str(database), *flags), env=env,
                capture_output=True, text=True, timeout=15)

        def jobs():
            with closing(sqlite3.connect(native)) as conn:
                return conn.execute("SELECT filename,status,done,origin FROM native_jobs "
                                    "ORDER BY filename").fetchall()

        self.assertNotEqual(migrate(root / "missing.sqlite3").returncode, 0)
        with closing(sqlite3.connect(native)) as conn:
            self.assertIsNone(conn.execute(
                "SELECT value FROM native_settings WHERE key='theme'").fetchone())
        dry_run = migrate(source, "--dry-run")
        self.assertEqual(dry_run.returncode, 0, dry_run.stdout + dry_run.stderr)
        self.assertIn("downloads_inserted=2", dry_run.stdout)
        self.assertEqual(jobs(), [])
        for _ in range(2):
            result = migrate(source)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(jobs(), [("done.zip", "completed", 0, "unknown"),
                                      ("paused.zip", "paused", 0, "unknown")])
        self.assertEqual(source.read_bytes(), before)

    def test_existing_python_jobs_are_read_only(self):
        db = pathlib.Path(self.temp.name) / "downloads.sqlite3"
        with closing(sqlite3.connect(db)) as conn:
            conn.execute(
                "CREATE TABLE downloads(filename TEXT, final_path TEXT, "
                "status TEXT, total_size INTEGER, bytes_downloaded INTEGER, "
                "created_at REAL)")
            conn.execute(
                "INSERT INTO downloads VALUES(?,?,?,?,?,?)",
                ("legacy.bin", "C:\\Downloads\\legacy.bin", "completed", 20, 20, 1))
            conn.commit()
        before = hashlib.sha256(db.read_bytes()).hexdigest()
        self.assertEqual(self.run_native("--legacy-check", db, "legacy.bin"), 0)
        self.assertEqual(hashlib.sha256(db.read_bytes()).hexdigest(), before)

    def test_opt_in_native_host_persists_before_acknowledging(self):
        env = os.environ.copy()
        for name in ("APPDATA", "LOCALAPPDATA", "USERPROFILE"):
            path = pathlib.Path(self.temp.name) / name
            path.mkdir()
            env[name] = str(path)
        url = "https://example.test/browser.bin"
        url_two = "https://example.test/two.bin"
        url_three = "https://example.test/three/browser.bin"
        messages = [
            {"id": 1, "action": "sync"},
            {"id": 2, "action": "enqueue", "captureId": "capture-one",
             "url": url, "filename": "café.bin", "method": "GET",
             "requestHeaders": {}},
            {"id": 3, "action": "enqueue", "captureId": "capture-one",
             "url": url, "filename": "café.bin"},
            {"id": 4, "action": "enqueue", "captureId": "capture-two",
             "url": url_two, "filename": "café.bin"},
            {"id": 5, "action": "enqueue", "captureId": "capture-three",
             "url": url_three, "requestHeaders": {"Cookie": "secret"}},
            {"id": 6, "action": "enqueue", "captureId": "capture-four",
             "url": "https://example.test/video.m3u8"},
            {"id": 7, "action": "enqueue", "captureId": "capture-five",
             "url": "https://"},
            {"id": 8, "action": "media", "captureId": "capture-six",
             "url": url},
        ]
        raw = b"".join(
            struct.pack("<I", len(data)) + data
            for data in (json.dumps(item).encode("utf-8") for item in messages)
        )
        duplicate_keys = (
            b'{"id":9,"action":"enqueue","url":"https://example.test/a",'
            b'"url":"https://example.test/b"}')
        raw += struct.pack("<I", len(duplicate_keys)) + duplicate_keys
        proc = subprocess.Popen(
            (str(EXE), "--native-host"), stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
        output, errors = proc.communicate(raw, timeout=20)
        self.assertEqual(proc.returncode, 0, errors)
        answers = []
        while output:
            (length,) = struct.unpack("<I", output[:4])
            answers.append(json.loads(output[4:4 + length]))
            output = output[4 + length:]
        self.assertEqual(len(answers), len(messages) + 1)
        # sync now returns the real policy: enabled follows the persisted
        # show_file_info setting (default true), lists from settings.
        self.assertTrue(answers[0]["enabled"])
        self.assertEqual(answers[0]["allowed_extensions"], [])
        self.assertEqual(answers[0]["blocked_sites"], [])
        self.assertEqual(answers[0]["blocked_urls"], [])
        self.assertTrue(all(answer["ok"] for answer in answers[1:5]))
        # Default show_file_info=true: enqueue persists an awaiting
        # placeholder and acks with the job id plus prompt markers.
        for answer in answers[1:5]:
            self.assertTrue(answer["accepted_for_display"], answer)
            self.assertTrue(answer["download_persisted"], answer)
            self.assertTrue(answer["prompt_required"], answer)
        self.assertEqual(answers[1]["taskId"], answers[2]["taskId"])
        self.assertNotEqual(answers[1]["taskId"], answers[3]["taskId"])
        self.assertEqual(answers[1]["filename"], "café.bin")
        self.assertEqual(answers[3]["filename"], "café (1).bin")
        self.assertEqual(answers[4]["filename"], "browser.bin")
        # answers[5] is the .m3u8 enqueue, still routed to the silent media
        # path with taskId (no prompt); an invalid URL and a non-manifest
        # media action still fail.
        self.assertTrue(answers[5]["ok"])
        self.assertFalse(answers[5]["accepted_for_display"])
        self.assertTrue(answers[5]["download_persisted"])
        self.assertNotIn("prompt_required", answers[5])
        self.assertTrue(answers[5]["taskId"])
        self.assertTrue(all(not answer["ok"] for answer in answers[6:]))
        db = pathlib.Path(env["LOCALAPPDATA"]) / "MyDM" / "native-preview.sqlite3"
        with closing(sqlite3.connect(db)) as conn:
            rows = conn.execute(
                "SELECT capture_id,filename,path,status,headers,prompt_kind "
                "FROM native_jobs ORDER BY id"
            ).fetchall()
        self.assertEqual(len(rows), 4)
        self.assertEqual([row[0] for row in rows],
                         ["capture-one", "capture-two", "capture-three",
                          "capture-four"])
        self.assertEqual([row[3] for row in rows],
                         ["awaiting", "awaiting", "awaiting", "queued"])
        self.assertEqual([row[5] for row in rows],
                         ["file_info", "file_info", "file_info", ""])
        # A Cookie header is not replayed; only the dedicated cookies field is.
        self.assertEqual(rows[2][4], "")
        self.assertTrue(all(not pathlib.Path(row[2]).exists() for row in rows))

        # A browser launches the host with the manifest path as its only
        # argument; that shape must enter the same stdio protocol.
        manifest = pathlib.Path(self.temp.name) / "com.mydm.preview.host.json"
        manifest.write_text("{}", encoding="utf-8")
        ping = json.dumps({"id": "manifest", "action": "ping"}).encode("utf-8")
        launched = subprocess.run(
            (str(EXE), str(manifest)),
            input=struct.pack("<I", len(ping)) + ping,
            capture_output=True, timeout=20, check=False)
        self.assertEqual(launched.returncode, 0)
        (length,) = struct.unpack("<I", launched.stdout[:4])
        answer = json.loads(launched.stdout[4:4 + length])
        self.assertEqual(answer["id"], "manifest")
        self.assertTrue(answer["ok"])

    def test_native_host_enqueue_show_file_info_off_bypasses_prompt(self):
        env = os.environ.copy()
        for name in ("APPDATA", "LOCALAPPDATA", "USERPROFILE"):
            path = pathlib.Path(self.temp.name) / ("bypass-" + name)
            path.mkdir()
            env[name] = str(path)
        db = pathlib.Path(env["LOCALAPPDATA"]) / "MyDM" / "native-preview.sqlite3"

        def ask(message):
            data = json.dumps(message).encode("utf-8")
            proc = subprocess.run(
                (str(EXE), "--native-host"),
                input=struct.pack("<I", len(data)) + data,
                capture_output=True, timeout=20, env=env, check=False)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            (length,) = struct.unpack("<I", proc.stdout[:4])
            return json.loads(proc.stdout[4:4 + length])

        self.assertTrue(ask({"id": 1, "action": "sync"})["ok"])
        with closing(sqlite3.connect(db)) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO native_settings(key,value) VALUES(?,?)",
                ("show_file_info", "0"))
            conn.commit()
        answer = ask({"id": 2, "action": "enqueue",
                      "captureId": "bypass-capture",
                      "url": "https://example.test/bypass.bin",
                      "filename": "bypass.bin"})
        self.assertTrue(answer["ok"], answer)
        self.assertTrue(answer["download_persisted"], answer)
        self.assertFalse(answer["accepted_for_display"], answer)
        self.assertNotIn("prompt_required", answer)
        self.assertTrue(answer["taskId"])
        with closing(sqlite3.connect(db)) as conn:
            row = conn.execute(
                "SELECT status,prompt_kind FROM native_jobs WHERE capture_id=?",
                ("bypass-capture",)).fetchone()
        self.assertEqual(row, ("queued", ""))

    def test_native_host_uses_mime_for_extensionless_capture(self):
        env = os.environ.copy()
        for key in ("APPDATA", "LOCALAPPDATA", "USERPROFILE"):
            folder = pathlib.Path(self.temp.name) / key
            folder.mkdir()
            env[key] = str(folder)
        captures = [
            {"id": 1, "action": "enqueue", "captureId": "mime-opaque",
             "url": "https://example.test/get?token=secret",
             "mimeType": "application/pdf"},
            {"id": 2, "action": "enqueue", "captureId": "mime-nameless",
             "url": "https://example.test/", "mimeType": "image/png"},
        ]
        raw = b"".join(
            struct.pack("<I", len(item)) + item
            for item in (json.dumps(value).encode() for value in captures))
        result = subprocess.run(
            (str(EXE), "--native-host"), input=raw, capture_output=True,
            timeout=20, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        db = pathlib.Path(env["LOCALAPPDATA"]) / "MyDM" / "native-preview.sqlite3"
        with closing(sqlite3.connect(db)) as conn:
            names = conn.execute(
                "SELECT filename,status,prompt_kind FROM native_jobs "
                "ORDER BY id").fetchall()
        self.assertEqual(names, [("get.pdf", "awaiting", "file_info"),
                                 ("download.png", "awaiting", "file_info")])

    def test_native_host_resolves_empty_worker_filename_from_page_title(self):
        env = os.environ.copy()
        for key in ("APPDATA", "LOCALAPPDATA", "USERPROFILE"):
            folder = pathlib.Path(self.temp.name) / key
            folder.mkdir()
            env[key] = str(folder)
        opaque = "1562c64d7683cde45e184d37701758a3c0119"
        captures = [
            {"id": 1, "action": "enqueue", "captureId": "worker-title-only",
             "url": "https://example.test/remote_control.php?token=secret",
             "filename": "", "tabTitle": "Human Page Title | Site",
             "mimeType": "video/mp4",
             "responseHeaders": {
                 "content-disposition": f'inline; filename="{opaque}.mp4"'}},
            # An explicit human name still wins unchanged (no behavior drift).
            {"id": 2, "action": "enqueue", "captureId": "worker-explicit",
             "url": "https://example.test/remote_control.php?token=other",
             "filename": "Chosen Name.mp4", "tabTitle": "Ignored Title",
             "mimeType": "video/mp4"},
        ]
        raw = b"".join(
            struct.pack("<I", len(item)) + item
            for item in (json.dumps(value).encode() for value in captures))
        result = subprocess.run(
            (str(EXE), "--native-host"), input=raw, capture_output=True,
            timeout=20, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        answers = []
        output = result.stdout
        while output:
            (length,) = struct.unpack("<I", output[:4])
            answers.append(json.loads(output[4:4 + length]))
            output = output[4 + length:]
        self.assertTrue(all(answer["ok"] for answer in answers), answers)
        db = pathlib.Path(env["LOCALAPPDATA"]) / "MyDM" / "native-preview.sqlite3"
        with closing(sqlite3.connect(db)) as conn:
            rows = conn.execute(
                "SELECT capture_id,filename,description,status,prompt_kind "
                "FROM native_jobs ORDER BY id"
            ).fetchall()
        self.assertEqual(rows, [
            ("worker-title-only", "Human Page Title - Site.mp4",
             "Human Page Title | Site", "awaiting", "file_info"),
            ("worker-explicit", "Chosen Name.mp4", "Ignored Title",
             "awaiting", "file_info"),
        ])

    def test_native_host_replays_safe_headers_cookies_and_referer(self):
        HeaderEchoHandler.seen = []
        server = ThreadingHTTPServer(("127.0.0.1", 0), HeaderEchoHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        env = os.environ.copy()
        env["MYDM_NATIVE_ALLOW_PRIVATE_HOSTS"] = "1"
        for name in ("APPDATA", "LOCALAPPDATA", "USERPROFILE"):
            path = pathlib.Path(self.temp.name) / name
            path.mkdir()
            env[name] = str(path)
        url = f"http://127.0.0.1:{server.server_port}/guarded.bin"
        message = {
            "id": 1, "action": "enqueue", "captureId": "header-capture",
            "url": url, "filename": "guarded.bin", "method": "GET",
            "requestHeaders": {
                "User-Agent": "MyDM-Capture/1.0",
                "Accept": ["text/plain", "*/*"],
                "Authorization": "Bearer secret",
                "Cookie": "header=leak",
            },
            "cookies": "session=abc",
            "referer": "https://page.test/view",
        }
        data = json.dumps(message).encode("utf-8")
        proc = subprocess.run(
            (str(EXE), "--native-host"),
            input=struct.pack("<I", len(data)) + data,
            capture_output=True, timeout=20, env=env, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        (length,) = struct.unpack("<I", proc.stdout[:4])
        answer = json.loads(proc.stdout[4:4 + length])
        self.assertTrue(answer["ok"], answer)
        self.assertTrue(answer["prompt_required"], answer)
        # Credentials are persisted for replay but never echoed to the browser.
        self.assertNotIn("headers", answer)
        self.assertNotIn("cookies", answer)
        db = pathlib.Path(env["LOCALAPPDATA"]) / "MyDM" / "native-preview.sqlite3"
        with closing(sqlite3.connect(db)) as conn:
            job, target, headers, status, prompt_kind = conn.execute(
                "SELECT id,path,headers,status,prompt_kind FROM native_jobs"
            ).fetchone()
            conn.execute("UPDATE native_jobs SET status='paused' WHERE id=?", (job,))
            conn.commit()
        self.assertEqual((status, prompt_kind), ("awaiting", "file_info"))
        self.assertIn("User-Agent: MyDM-Capture/1.0", headers)
        self.assertIn("Accept: text/plain, */*", headers)
        self.assertIn("Cookie: session=abc", headers)
        self.assertIn("Referer: https://page.test/view", headers)
        self.assertNotIn("Bearer secret", headers)
        self.assertNotIn("header=leak", headers)
        self.assertEqual(subprocess.run(
            [str(private_host_fixture()), "--resume", str(job), str(db)],
            timeout=25, env=env).returncode, 0)
        self.assertEqual(pathlib.Path(target).read_bytes(), DATA)
        self.assertTrue(HeaderEchoHandler.seen)
        for seen in HeaderEchoHandler.seen:
            self.assertEqual(seen.get("user-agent"), "MyDM-Capture/1.0")
            self.assertEqual(seen.get("accept"), "text/plain, */*")
            self.assertEqual(seen.get("cookie"), "session=abc")
            self.assertEqual(seen.get("referer"), "https://page.test/view")

    def test_native_host_actions_and_capture_aliases(self):
        env = os.environ.copy()
        for name in ("APPDATA", "LOCALAPPDATA", "USERPROFILE"):
            path = pathlib.Path(self.temp.name) / name
            path.mkdir()
            env[name] = str(path)
        db = pathlib.Path(env["LOCALAPPDATA"]) / "MyDM" / "native-preview.sqlite3"

        def ask(message):
            data = json.dumps(message).encode("utf-8")
            proc = subprocess.run(
                (str(EXE), "--native-host"),
                input=struct.pack("<I", len(data)) + data,
                capture_output=True, timeout=20, env=env, check=False)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            (length,) = struct.unpack("<I", proc.stdout[:4])
            return json.loads(proc.stdout[4:4 + length])

        self.assertTrue(ask({"id": 1, "action": "ping"})["ok"])
        self.assertTrue(ask({"id": 2, "action": "sync"})["enabled"])

        # Snake-case capture id, finalUrl and a non-GET method are accepted;
        # the engine still downloads with GET. Credentials stay out of replies.
        answer = ask({
            "id": 3, "action": "enqueue", "capture_id": "alias-capture",
            "finalUrl": "https://example.test/alias.bin",
            "method": "POST", "cookies": "k=v",
        })
        self.assertTrue(answer["ok"], answer)
        self.assertTrue(answer["prompt_required"], answer)
        self.assertTrue(answer["accepted_for_display"], answer)
        self.assertTrue(answer["download_persisted"], answer)
        self.assertNotIn("cookies", answer)
        task_id = int(answer["taskId"])

        self.assertFalse(ask({"id": 4, "action": "enqueue",
                              "captureId": "bad-method", "url": "https://example.test/x",
                              "method": "PUT"})["ok"])
        # A manifest-looking enqueue is routed to the media action instead of
        # being rejected or prompted, so it persists as a silent queued job.
        manifest = ask({
            "id": 5, "action": "enqueue", "captureId": "manifest",
            "url": "https://example.test/list.m3u8",
            "manifestBody": "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\nseg.ts",
        })
        self.assertTrue(manifest["ok"], manifest)
        self.assertTrue(int(manifest["taskId"]) > 0)
        self.assertFalse(manifest["accepted_for_display"])
        self.assertNotIn("prompt_required", manifest)

        answer = ask({"id": 6, "action": "batch", "items": [
            {"captureId": "batch-ok", "url": "https://example.test/one.bin"},
            {"captureId": "batch-bad", "url": "ftp://example.test/two"},
        ]})
        self.assertTrue(answer["ok"])
        self.assertEqual(len(answer["items"]), 1)

        self.assertTrue(ask({"id": 7, "action": "globalSpeed",
                             "rate": 131072})["ok"])
        self.assertTrue(ask({"id": 8, "action": "queues",
                             "name": "Nightly", "limit": 4})["ok"])
        self.assertTrue(ask({"id": 9, "action": "control", "command": "speed",
                             "taskId": str(task_id), "rate": 65536})["ok"])
        self.assertTrue(ask({"id": 10, "action": "status"})["ok"])
        config = ask({"id": 11, "action": "config"})
        self.assertTrue(config["ok"])
        self.assertIn("download_dir", config)

        with closing(sqlite3.connect(db)) as conn:
            self.assertEqual(conn.execute(
                "SELECT speed_limit FROM native_jobs WHERE id=?", (task_id,)
            ).fetchone(), (65536,))
            self.assertEqual(conn.execute(
                "SELECT max_active,running FROM native_queues WHERE name='Nightly'"
            ).fetchone(), (4, 0))
            self.assertEqual(conn.execute(
                "SELECT value FROM native_settings WHERE key='global_speed'"
            ).fetchone(), ("131072",))
            self.assertEqual(conn.execute(
                "SELECT count(*) FROM native_jobs WHERE capture_id LIKE 'batch-%'"
            ).fetchone()[0], 1)
            self.assertEqual(conn.execute(
                "SELECT status,prompt_kind FROM native_jobs WHERE capture_id=?",
                ("alias-capture",)).fetchone(), ("awaiting", "file_info"))
            self.assertEqual(conn.execute(
                "SELECT status,prompt_kind FROM native_jobs WHERE capture_id=?",
                ("manifest",)).fetchone(), ("queued", ""))
            self.assertEqual(conn.execute(
                "SELECT status,prompt_kind FROM native_jobs WHERE capture_id=?",
                ("batch-ok",)).fetchone(), ("queued", ""))

    def test_user_agent_and_temp_dir_settings(self):
        SlowHandler.seen = []
        server = ThreadingHTTPServer(("127.0.0.1", 0), SlowHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        env = os.environ.copy()
        for name in ("APPDATA", "LOCALAPPDATA", "USERPROFILE"):
            path = pathlib.Path(self.temp.name) / name
            path.mkdir()
            env[name] = str(path)
        temp_dir = pathlib.Path(self.temp.name) / "partials"
        temp_dir.mkdir()
        db = pathlib.Path(env["LOCALAPPDATA"]) / "MyDM" / "native-preview.sqlite3"
        db.parent.mkdir()
        self.assertEqual(self.run_native("--recover", db), 0)
        with closing(sqlite3.connect(db)) as conn:
            for key, value in (("manual_user_agent", "NativeParity/2.0"),
                               ("temp_dir", str(temp_dir))):
                conn.execute("INSERT INTO native_settings(key,value) VALUES(?,?)",
                             (key, value))
            conn.commit()
        env["MYDM_NATIVE_UI_TEST_URL"] = (
            f"http://127.0.0.1:{server.server_port}/settings-check.bin")
        env["MYDM_NATIVE_ALLOW_PRIVATE_HOSTS"] = "1"
        proc = subprocess.Popen((str(EXE), "--ui-test"), env=env)
        self.addCleanup(
            lambda p=proc: (p.kill(), p.wait()) if p.poll() is None else None)
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.FindWindowW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR)
        user32.FindWindowW.restype = wintypes.HWND
        user32.PostMessageW.argtypes = (
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        deadline = time.monotonic() + 5
        window = None
        while not window and time.monotonic() < deadline:
            window = find_preview_window(user32, proc.pid)
            if not window:
                time.sleep(.05)
        self.assertTrue(window)
        user32.PostMessageW(window, 0x0111, 113, 0)  # Start queue
        # S8 durable partial identity: with temp_dir set the work file lives
        # in a per-job folder under it (temp_dir\mydm-<id>\<name>.part), so
        # look for the name anywhere below temp_dir instead of the legacy
        # flat path.
        partial = None
        deadline = time.monotonic() + 6
        while partial is None and time.monotonic() < deadline:
            matches = list(temp_dir.rglob("settings-check.bin.part"))
            if matches:
                partial = matches[0]
            else:
                time.sleep(.05)
        self.assertIsNotNone(partial, "temp_dir was not used for partial bytes")
        output = pathlib.Path(env["USERPROFILE"]) / "Downloads" / "settings-check.bin"
        deadline = time.monotonic() + 12
        while not output.exists() and time.monotonic() < deadline:
            time.sleep(.05)
        self.assertTrue(output.exists())
        self.assertFalse(partial.exists())
        self.assertTrue(SlowHandler.seen)
        self.assertEqual(SlowHandler.seen[-1].get("user-agent"), "NativeParity/2.0")
        user32.PostMessageW(window, 0x0111, 132, 0)
        self.assertEqual(proc.wait(timeout=12), 0)

    def test_native_host_probe_fileinfo_and_stream_sizes(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), ManifestHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        env = os.environ.copy()
        for name in ("APPDATA", "LOCALAPPDATA", "USERPROFILE"):
            path = pathlib.Path(self.temp.name) / name
            path.mkdir()
            env[name] = str(path)
        base = f"http://127.0.0.1:{server.server_port}"

        def ask(message, allow_private=False, fixture=False):
            local_env = dict(env)
            if allow_private:
                local_env["MYDM_NATIVE_ALLOW_PRIVATE_HOSTS"] = "1"
            else:
                local_env.pop("MYDM_NATIVE_ALLOW_PRIVATE_HOSTS", None)
            data = json.dumps(message).encode("utf-8")
            proc = subprocess.run(
                (str(private_host_fixture() if fixture else EXE), "--native-host"),
                input=struct.pack("<I", len(data)) + data,
                capture_output=True, timeout=20, env=local_env, check=False)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            (length,) = struct.unpack("<I", proc.stdout[:4])
            return json.loads(proc.stdout[4:4 + length])

        # Private hosts are refused by default, matching app/capture.py.
        probe = ask({"id": 1, "action": "probe", "urls": [base + "/big.bin"]})
        self.assertEqual(probe["sizes"], {})
        blocked = ask({"id": 2, "action": "streamSizes",
                       "url": base + "/master.m3u8"})
        self.assertFalse(blocked["ok"])
        self.assertIn("private", blocked["error"])

        # An inherited fixture environment cannot enable private probes in
        # the shipping-shaped executable. Exercise the positive case separately.
        request = {"id": 3, "action": "probe", "urls": [base + "/big.bin"]}
        self.assertEqual(ask(request, allow_private=True)["sizes"], {})
        probe = ask(request, allow_private=True, fixture=True)
        self.assertEqual(probe["sizes"], {base + "/big.bin": 1048576})

        sizes = ask({"id": 4, "action": "streamSizes",
                     "url": base + "/master.m3u8"}, allow_private=True, fixture=True)
        self.assertTrue(sizes["ok"], sizes)
        self.assertEqual(sizes["items"], [
            {"url": base + "/low.m3u8", "label": "360p",
             "size": 1000000, "kind": "PEAK"},
            {"url": base + "/hi.m3u8", "label": "720p",
             "size": 500000, "kind": "AVERAGE"},
        ])

        media = ask({"id": 5, "action": "media", "captureId": "m1",
                     "url": base + "/master.m3u8"})
        self.assertTrue(media["ok"], media)
        self.assertEqual(media["filename"], "master.m3u8")

        # fileInfo for an unknown capture now persists an awaiting
        # placeholder BEFORE acking (download_persisted true, with taskId);
        # once the capture is known it reports the existing download.
        info = ask({"id": 6, "action": "fileInfo", "captureId": "fi-1",
                    "url": base + "/big.bin", "filename": "big.bin"})
        self.assertTrue(info["ok"])
        self.assertTrue(info["download_persisted"])
        self.assertIn("taskId", info)
        added = ask({"id": 7, "action": "enqueue", "captureId": "fi-1",
                     "url": base + "/big.bin", "filename": "big.bin"})
        self.assertTrue(added["ok"], added)
        self.assertTrue(added["prompt_required"], added)
        self.assertTrue(added["accepted_for_display"], added)
        self.assertTrue(added["download_persisted"], added)
        info = ask({"id": 8, "action": "fileInfo", "captureId": "fi-1",
                    "url": base + "/big.bin", "filename": "big.bin"})
        self.assertTrue(info["download_persisted"])
        self.assertEqual(info["taskId"], added["taskId"])

    def test_native_host_fileinfo_coalesces_by_url_and_sync_emits_classification(self):
        env = os.environ.copy()
        for name in ("APPDATA", "LOCALAPPDATA", "USERPROFILE"):
            path = pathlib.Path(self.temp.name) / ("coalesce-" + name)
            path.mkdir()
            env[name] = str(path)
        data_dir = pathlib.Path(env["LOCALAPPDATA"]) / "MyDM"
        db = data_dir / "native-preview.sqlite3"

        def ask(messages):
            raw = b"".join(
                struct.pack("<I", len(item)) + item
                for item in (json.dumps(value).encode("utf-8") for value in messages))
            proc = subprocess.run(
                (str(EXE), "--native-host"), input=raw, capture_output=True,
                timeout=20, env=env, check=False)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            answers = []
            output = proc.stdout
            while output:
                (length,) = struct.unpack("<I", output[:4])
                answers.append(json.loads(output[4:4 + length]))
                output = output[4 + length:]
            self.assertEqual(len(answers), len(messages))
            return answers

        url = "https://example.test/get_file/0/token/4687.mp4/"
        first, second, other, sync = ask([
            {"id": 1, "action": "fileInfo", "captureId": "fi-a", "url": url,
             "filename": "4687.mp4", "title": "Watch"},
            # A different captureId (older extension / retry path) for the same
            # URL reuses the pending placeholder instead of a second dialog.
            {"id": 2, "action": "fileInfo", "captureId": "fi-b", "url": url,
             "filename": "4687.mp4", "title": "Watch"},
            {"id": 3, "action": "fileInfo", "captureId": "fi-c",
             "url": "https://example.test/other.mp4", "filename": "other.mp4"},
            {"id": 4, "action": "sync"},
        ])
        self.assertTrue(first["ok"] and second["ok"] and other["ok"])
        self.assertEqual(second["taskId"], first["taskId"],
                         "one pending placeholder per URL")
        self.assertNotEqual(other["taskId"], first["taskId"])
        # Classification lists are part of the sync snapshot (empty by default;
        # the extension applies its built-in defaults for empty lists).
        for key in ("media_exts", "segment_exts", "manifest_exts",
                    "manifest_types", "media_types", "url_patterns",
                    "noise_paths"):
            self.assertIn(key, sync, key)

        with closing(sqlite3.connect(db)) as conn:
            rows = conn.execute(
                "SELECT id,status,prompt_kind FROM native_jobs ORDER BY id"
            ).fetchall()
            self.assertEqual(len(rows), 2, rows)
            self.assertTrue(all(row[1] == "awaiting" and row[2] == "file_info"
                                for row in rows))
            conn.execute(
                "INSERT OR REPLACE INTO native_settings(key,value) VALUES(?,?)",
                ("media_exts", "mp4, ts"))
            conn.execute(
                "INSERT OR REPLACE INTO native_settings(key,value) VALUES(?,?)",
                ("segment_exts", "m4s"))
            conn.execute(
                "INSERT OR REPLACE INTO native_settings(key,value) VALUES(?,?)",
                ("url_patterns", r"stream/\d+"))
            conn.commit()
        configured = ask([{"id": 5, "action": "sync"}])[0]
        self.assertEqual(configured["media_exts"], ["mp4", "ts"])
        self.assertEqual(configured["segment_exts"], ["m4s"])
        self.assertEqual(configured["url_patterns"], [r"stream/\d+"])

    def test_hls_master_playlist_downloads_best_variant(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), MediaHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        db = pathlib.Path(self.temp.name) / "native.sqlite3"
        target = pathlib.Path(self.temp.name) / "movie.ts"
        url = f"http://127.0.0.1:{server.server_port}/master.m3u8"
        self.assertEqual(self.run_native("--download", url, target, db), 0)
        expected = b"".join(MediaHandler.seg)
        self.assertEqual(target.read_bytes(), expected)
        with closing(sqlite3.connect(db)) as conn:
            self.assertEqual(conn.execute(
                "SELECT status,size,done FROM native_jobs").fetchone(),
                ("completed", len(expected), len(expected)))

    def test_hls_manifest_redirect_is_followed_manually(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), MediaHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        db = pathlib.Path(self.temp.name) / "native.sqlite3"
        target = pathlib.Path(self.temp.name) / "redirected.ts"
        url = f"http://127.0.0.1:{server.server_port}/redirect-master.m3u8"
        self.assertEqual(self.run_native("--download", url, target, db), 0)
        self.assertEqual(target.read_bytes(), b"".join(MediaHandler.seg))

    def test_hls_unsafe_manifest_redirect_is_rejected(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), MediaHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        db = pathlib.Path(self.temp.name) / "native.sqlite3"
        target = pathlib.Path(self.temp.name) / "blocked.ts"
        url = f"http://127.0.0.1:{server.server_port}/bad-master.m3u8"
        self.assertNotEqual(self.run_native("--download", url, target, db), 0)
        self.assertFalse(target.exists())

    def test_hls_aes128_segments_are_decrypted(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), MediaHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        db = pathlib.Path(self.temp.name) / "native.sqlite3"
        target = pathlib.Path(self.temp.name) / "secret.ts"
        url = f"http://127.0.0.1:{server.server_port}/aes/media.m3u8"
        self.assertEqual(self.run_native("--download", url, target, db), 0)
        self.assertEqual(target.read_bytes(),
                         MediaHandler.seg[0] + MediaHandler.seg[1])

    def test_dash_segment_template_downloads_to_mp4(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), MediaHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        db = pathlib.Path(self.temp.name) / "native.sqlite3"
        folder = pathlib.Path(self.temp.name)
        target = folder / "clip.mp4"
        url = f"http://127.0.0.1:{server.server_port}/dash/manifest.mpd"
        self.assertEqual(self.run_native("--download", url, target, db), 0)
        expected = b"".join(b"DASHSEG" + str(i).encode() for i in (1, 2, 3))
        self.assertEqual(read_bytes_shared(target), expected)

    def test_http_download_and_resume_without_python_runtime(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), DownloadHandler)
        server.seen_ranges = []
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_port}"
        db = pathlib.Path(self.temp.name) / "native.sqlite3"
        first = pathlib.Path(self.temp.name) / "fresh.bin"
        self.assertEqual(self.run_native("--download", base + "/file", first, db), 0)
        self.assertEqual(first.read_bytes(), DATA)
        partial = pathlib.Path(self.temp.name) / "resumed.bin"
        partial.with_suffix(".bin.part").write_bytes(DATA[:13000])
        with closing(sqlite3.connect(db)) as conn:
            cursor = conn.execute(
                "INSERT INTO native_jobs(url,filename,path,status,validator,origin,size,done) "
                "VALUES(?,?,?,'paused',?,'manual',?,13000)",
                (base + "/file", partial.name, str(partial), '"native-v1"', len(DATA)))
            resume_id = cursor.lastrowid
            conn.commit()
        self.assertEqual(self.run_native("--resume", resume_id, db), 0)
        self.assertEqual(partial.read_bytes(), DATA)
        self.assertIn("bytes=13000-", server.seen_ranges)
        restarted = pathlib.Path(self.temp.name) / "restarted.bin"
        restarted.with_suffix(".bin.part").write_bytes(DATA[:13000])
        self.assertEqual(self.run_native(
            "--download", base + "/ignore-range", restarted, db), 0)
        self.assertEqual(restarted.read_bytes(), DATA)
        changed = pathlib.Path(self.temp.name) / "changed.bin"
        changed.with_suffix(".bin.part").write_bytes(b"obsolete bytes")
        with closing(sqlite3.connect(db)) as conn:
            cursor = conn.execute(
                "INSERT INTO native_jobs(url,filename,path,status,validator,origin,size,done) "
                "VALUES(?,?,?,'paused',?,'manual',?,?)",
                (base + "/file", changed.name, str(changed), '"old-version"',
                 len(DATA), len(b"obsolete bytes")))
            changed_id = cursor.lastrowid
            conn.commit()
        # A changed identity with saved bytes requires user approval to restart;
        # CLI has no prompt and refuses instead of truncating automatically.
        self.assertEqual(self.run_native("--resume", changed_id, db), 4)
        self.assertFalse(changed.exists())
        self.assertEqual(changed.with_suffix(".bin.part").read_bytes(),
                         b"obsolete bytes")
        with closing(sqlite3.connect(db)) as conn:
            self.assertEqual(conn.execute(
                "SELECT error_code FROM native_jobs WHERE id=?", (changed_id,)
            ).fetchone()[0], "RESUME_UNSUPPORTED")
        unverified = pathlib.Path(self.temp.name) / "unverified.bin"
        seed = DATA[:13000]
        unverified.with_suffix(".bin.part").write_bytes(seed)
        with closing(sqlite3.connect(db)) as conn:
            cursor = conn.execute(
                "INSERT INTO native_jobs(url,filename,path,status,validator,origin,size,done) "
                "VALUES(?,?,?,'paused',?,'manual',?,?)",
                (base + "/no-validator", unverified.name, str(unverified),
                 '"native-v1"', len(DATA), len(seed)))
            unverified_id = cursor.lastrowid
            conn.commit()
        self.assertNotEqual(self.run_native("--resume", unverified_id, db), 0)
        self.assertFalse(unverified.exists())
        self.assertEqual(unverified.with_suffix(".bin.part").read_bytes(), seed)

    def test_parallel_segments_and_restart_safe_resume(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), DownloadHandler)
        server.seen_ranges = []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_port}/big"
        db = pathlib.Path(self.temp.name) / "native.sqlite3"
        fresh = pathlib.Path(self.temp.name) / "fresh-large.bin"
        self.assertEqual(self.run_native("--download", url, fresh, db), 0)
        self.assertEqual(fresh.read_bytes(), BIG_DATA)
        with closing(sqlite3.connect(db)) as conn:
            completed = conn.execute(
                "SELECT idx,start,end,current FROM native_segments ORDER BY idx").fetchall()
        # Default 8 connections for a new job (the stale expectation of 4 was
        # from before the default thread count changed). Fast local transfer
        # completes without adaptive splitting, so all 8 initial segments stay.
        self.assertEqual(len(completed), 8)
        self.assertTrue(all(current == end + 1 for _, _, end, current in completed))
        self.assertGreaterEqual(len([value for value in server.seen_ranges if value]), 5)

        target = pathlib.Path(self.temp.name) / "resume-large.bin"
        partial = target.with_suffix(".bin.part")
        with partial.open("wb") as output:
            output.truncate(len(BIG_DATA))
        saved = []
        with partial.open("r+b") as output:
            for idx, start, end, _ in completed:
                offset = min(32768, end - start + 1)
                output.seek(start)
                output.write(BIG_DATA[start:start + offset])
                saved.append((idx, start, end, start + offset))
        with closing(sqlite3.connect(db)) as conn:
            cursor = conn.execute(
                "INSERT INTO native_jobs(url,filename,path,status,size,done,validator,origin) "
                "VALUES(?,?,?,'downloading',?,?,?,'manual')",
                (url, target.name, str(target), len(BIG_DATA),
                 sum(current - start for _, start, _, current in saved), '"native-v1"'))
            job = cursor.lastrowid
            conn.executemany(
                "INSERT INTO native_segments(job_id,idx,start,end,current) VALUES(?,?,?,?,?)",
                [(job, *part) for part in saved])
            conn.commit()
        self.assertEqual(self.run_native("--recover", db), 0)
        with closing(sqlite3.connect(db)) as conn:
            self.assertEqual(conn.execute(
                "SELECT status FROM native_jobs WHERE id=?", (job,)).fetchone()[0],
                "paused")
        server.seen_ranges.clear()
        self.assertEqual(self.run_native("--resume", job, db), 0)
        self.assertEqual(target.read_bytes(), BIG_DATA)
        for _, start, end, current in saved:
            self.assertIn(f"bytes={current}-{end}", server.seen_ranges)

        # All ranges may have reached SQLite before a crash, but the rename
        # was not performed. A changed source must not publish that file.
        complete = pathlib.Path(self.temp.name) / "already-complete.bin"
        complete_part = complete.with_suffix(".bin.part")
        complete_part.write_bytes(BIG_DATA)
        with closing(sqlite3.connect(db)) as conn:
            cursor = conn.execute(
                "INSERT INTO native_jobs(url,filename,path,status,size,done,validator,origin) "
                "VALUES(?,?,?,'paused',?,?,?,'manual')",
                (f"http://127.0.0.1:{server.server_port}/big-changed",
                 complete.name, str(complete), len(BIG_DATA), len(BIG_DATA),
                 '"native-v1"'))
            stale_id = cursor.lastrowid
            conn.executemany(
                "INSERT INTO native_segments(job_id,idx,start,end,current) VALUES(?,?,?,?,?)",
                [(stale_id, *part) for part in completed])
            conn.commit()
        # All segments are complete and the partial holds the full saved
        # length, so the assembly-only fast path publishes it without a source
        # probe (the completed representation is already on disk).
        self.assertEqual(self.run_native("--resume", stale_id, db), 0)
        self.assertTrue(complete.exists())
        self.assertEqual(complete.read_bytes(), BIG_DATA)
        with closing(sqlite3.connect(db)) as conn:
            self.assertEqual(conn.execute(
                "SELECT status FROM native_jobs WHERE id=?", (stale_id,)
            ).fetchone()[0], "completed")

        # A lost/truncated sparse file invalidates every stored offset.
        missing = pathlib.Path(self.temp.name) / "missing-partial.bin"
        with closing(sqlite3.connect(db)) as conn:
            cursor = conn.execute(
                "INSERT INTO native_jobs(url,filename,path,status,size,done,validator,origin) "
                "VALUES(?,?,?,'paused',?,?,?,'manual')",
                (url, missing.name, str(missing), len(BIG_DATA),
                 len(BIG_DATA), '"native-v1"'))
            lost_id = cursor.lastrowid
            conn.executemany(
                "INSERT INTO native_segments(job_id,idx,start,end,current) VALUES(?,?,?,?,?)",
                [(lost_id, *part) for part in completed])
            conn.commit()
        # A lost/truncated sparse file with all segments complete is a
        # retryable integrity failure: the completed fast path keeps the
        # segment checkpoints instead of silently reconnecting/redownloading.
        self.assertEqual(self.run_native("--resume", lost_id, db), 4)
        self.assertFalse(missing.exists())
        with closing(sqlite3.connect(db)) as conn:
            status, error_code = conn.execute(
                "SELECT status,error_code FROM native_jobs WHERE id=?",
                (lost_id,)).fetchone()
            kept = conn.execute(
                "SELECT COUNT(*) FROM native_segments WHERE job_id=?",
                (lost_id,)).fetchone()[0]
        self.assertEqual(status, "error")
        self.assertEqual(error_code, "INTEGRITY")
        self.assertEqual(kept, len(completed))

    def test_segmented_transfer_rejects_server_ignoring_ranges(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), DownloadHandler)
        server.seen_ranges = []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        db = pathlib.Path(self.temp.name) / "native.sqlite3"
        target = pathlib.Path(self.temp.name) / "untrusted.bin"
        url = f"http://127.0.0.1:{server.server_port}/big-bad-range"
        self.assertNotEqual(self.run_native("--download", url, target, db), 0)
        self.assertFalse(target.exists())
        with closing(sqlite3.connect(db)) as conn:
            self.assertEqual(conn.execute(
                "SELECT status FROM native_jobs"
            ).fetchone()[0], "error")

    def test_per_host_thread_limit_controls_segmentation(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), DownloadHandler)
        server.seen_ranges = []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        db = pathlib.Path(self.temp.name) / "native.sqlite3"
        self.assertEqual(self.run_native("--recover", db), 0)
        url = f"http://127.0.0.1:{server.server_port}/big"

        with closing(sqlite3.connect(db)) as conn:
            conn.execute("INSERT INTO native_settings(key,value) "
                         "VALUES('host_threads',?)",
                         ('{"127.0.0.1": 1}',))
            conn.commit()
        single = pathlib.Path(self.temp.name) / "single.bin"
        self.assertEqual(self.run_native("--download", url, single, db), 0)
        self.assertEqual(single.read_bytes(), BIG_DATA)
        with closing(sqlite3.connect(db)) as conn:
            self.assertEqual(conn.execute(
                "SELECT count(*) FROM native_segments").fetchone()[0], 0)
            conn.execute("UPDATE native_settings SET value=? WHERE key='host_threads'",
                         ('{"*": 2}',))
            conn.commit()
        multi = pathlib.Path(self.temp.name) / "multi.bin"
        self.assertEqual(self.run_native("--download", url, multi, db), 0)
        self.assertEqual(multi.read_bytes(), BIG_DATA)
        with closing(sqlite3.connect(db)) as conn:
            self.assertEqual(conn.execute(
                "SELECT count(*) FROM native_segments").fetchone()[0], 2)

    def test_large_file_without_ranges_falls_back_to_single_stream(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), DownloadHandler)
        server.seen_ranges = []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        db = pathlib.Path(self.temp.name) / "native.sqlite3"
        target = pathlib.Path(self.temp.name) / "fallback.bin"
        url = f"http://127.0.0.1:{server.server_port}/big-no-range"
        self.assertEqual(self.run_native("--download", url, target, db), 0)
        self.assertEqual(target.read_bytes(), BIG_DATA)
        self.assertIn("bytes=0-0", server.seen_ranges)
        self.assertIn("", server.seen_ranges)
        with closing(sqlite3.connect(db)) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM native_segments").fetchone()[0], 0)
