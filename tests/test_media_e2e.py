"""End-to-end HLS download: master playlist -> media playlist -> segments."""

import functools
import http.server
import os
import shutil
import tempfile
import threading
import time
import unittest

from core import DownloadEngine


class MediaE2ETests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="mydm-hls-")
        self.web = os.path.join(self.tmp, "web")
        os.makedirs(self.web, exist_ok=True)
        self.payloads = [b"SEGMENT-ZERO", b"SEGMENT-ONE", b"SEGMENT-TWO"]
        with open(os.path.join(self.web, "master.m3u8"), "w") as fh:
            fh.write("#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=400000\nlow.m3u8\n")
        with open(os.path.join(self.web, "low.m3u8"), "w") as fh:
            fh.write("#EXTM3U\n#EXTINF:10,\nseg0.ts\n#EXTINF:10,\nseg1.ts\n"
                     "#EXTINF:10,\nseg2.ts\n")
        for i, data in enumerate(self.payloads):
            with open(os.path.join(self.web, f"seg{i}.ts"), "wb") as fh:
                fh.write(data)
        handler = functools.partial(http.server.SimpleHTTPRequestHandler,
                                    directory=self.web)
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.state = os.path.join(self.tmp, "state.sqlite3")

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_hls_download(self):
        temp_dir = os.path.join(self.tmp, "chunk cache")
        engine = DownloadEngine(os.path.join(self.tmp, "downloads"),
                                threads=3, max_concurrent=1, state_path=self.state,
                                temp_dir=temp_dir)
        main = engine.get_queue("Default")
        if main and not main.get("running", False):
            engine.start_queue("Default")
        task = engine.add(f"http://127.0.0.1:{self.port}/master.m3u8", media=True)
        deadline = time.time() + 15
        while task.status not in ("completed", "error", "canceled") and time.time() < deadline:
            time.sleep(0.05)
        self.assertEqual(task.status, "completed", task.error)
        with open(task.final_path, "rb") as fh:
            self.assertEqual(fh.read(), b"".join(self.payloads))
        self.assertEqual(task.category, "Video")
        self.assertTrue(os.path.isdir(temp_dir))
        self.assertEqual(os.listdir(temp_dir), [])
        engine.shutdown()


if __name__ == "__main__":
    unittest.main()
