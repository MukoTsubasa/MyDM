"""The preview must not mark unsupported HLS snapshots as completed files."""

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


class PlaylistHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/live.m3u8":
            self.server.live_hits = getattr(self.server, "live_hits", 0) + 1
            if self.server.live_hits == 1:
                content = b"#EXTM3U\n#EXTINF:4,\nseg.ts\n"
            else:
                content = (b"#EXTM3U\n#EXTINF:4,\nseg.ts\n"
                           b"#EXTINF:4,\nseg.ts\n#EXT-X-ENDLIST\n")
        elif self.path == "/rotation.m3u8":
            content = (b'#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="a.key"\n'
                       b"#EXTINF:4,\nseg.ts\n"
                       b'#EXT-X-KEY:METHOD=AES-128,URI="b.key"\n'
                       b"#EXTINF:4,\nseg.ts\n#EXT-X-ENDLIST\n")
        elif self.path == "/implicit.m3u8":
            content = (b"#EXTM3U\n#EXT-X-BYTERANGE:4\n#EXTINF:4,\nseg.ts\n"
                       b"#EXT-X-ENDLIST\n")
        elif self.path == "/dyn/live.mpd":
            self.server.dyn_hits = getattr(self.server, "dyn_hits", 0) + 1
            if self.server.dyn_hits == 1:
                content = (
                    '<MPD type="dynamic" minimumUpdatePeriod="PT1S"><Period>'
                    '<AdaptationSet><Representation bandwidth="500000">'
                    '<SegmentTemplate timescale="1" startNumber="1" '
                    'media="seg-$Number%03d$.m4s">'
                    '<SegmentTimeline><S t="0" d="4" r="1"/></SegmentTimeline>'
                    "</SegmentTemplate></Representation></AdaptationSet>"
                    "</Period></MPD>\n").encode()
            else:
                content = (
                    '<MPD type="static"><Period>'
                    '<AdaptationSet><Representation bandwidth="500000">'
                    '<SegmentTemplate timescale="1" startNumber="1" '
                    'media="seg-$Number%03d$.m4s">'
                    '<SegmentTimeline><S t="0" d="4" r="2"/></SegmentTimeline>'
                    "</SegmentTemplate></Representation></AdaptationSet>"
                    "</Period></MPD>\n").encode()
        elif self.path.startswith("/dyn/seg-"):
            number = int(self.path.split("seg-")[1].split(".")[0])
            content = f"SEG{number}".encode()
        else:
            content = b"segment"
        self.send_response(200)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def log_message(self, *_args):
        pass


@unittest.skipUnless(os.name == "nt" and EXE.exists(), "native preview unavailable")
class NativeMediaLiveTests(unittest.TestCase):
    def test_live_playlist_completes_when_reload_gains_endlist(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = pathlib.Path(temporary)
            server = ThreadingHTTPServer(("127.0.0.1", 0), PlaylistHandler)
            server.live_hits = 0
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            target = root / "live.ts"
            db = root / "live.sqlite3"
            url = f"http://127.0.0.1:{server.server_port}/live.m3u8"
            result = subprocess.run(
                (str(EXE), "--download", url, str(target), str(db)),
                timeout=30, check=False)
            self.assertEqual(result.returncode, 0)
            self.assertEqual(target.read_bytes(), b"segmentsegment")
            self.assertGreaterEqual(server.live_hits, 2)

    def test_dynamic_dash_completes_when_reload_becomes_static(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = pathlib.Path(temporary)
            server = ThreadingHTTPServer(("127.0.0.1", 0), PlaylistHandler)
            server.dyn_hits = 0
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            target = root / "live.mp4"
            db = root / "dyn.sqlite3"
            url = f"http://127.0.0.1:{server.server_port}/dyn/live.mpd"
            result = subprocess.run(
                (str(EXE), "--download", url, str(target), str(db)),
                timeout=30, check=False)
            self.assertEqual(result.returncode, 0)
            # Routed output keeps the .mp4 name next to the target stem.
            self.assertEqual(target.read_bytes(), b"SEG1SEG2SEG3")
            self.assertGreaterEqual(server.dyn_hits, 2)

    def test_unimplemented_rotation_and_implicit_ranges_fail_closed(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = pathlib.Path(temporary)
            server = ThreadingHTTPServer(("127.0.0.1", 0), PlaylistHandler)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            for item in ("rotation", "implicit"):
                with self.subTest(item=item):
                    target = root / f"{item}.ts"
                    db = root / f"{item}.sqlite3"
                    url = f"http://127.0.0.1:{server.server_port}/{item}.m3u8"
                    result = subprocess.run(
                        (str(EXE), "--download", url, str(target), str(db)),
                        timeout=20, check=False)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertFalse(target.exists())
