"""Expired-link refresh: page discovery, fingerprint matching, end-to-end retry."""

import base64
import functools
import http.server
import os
import shutil
import tempfile
import threading
import time
import unittest
import urllib.parse

PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
import sys
sys.path.insert(0, PROJECT)

from core import DownloadEngine
from core.linkrefresh import decode_token, discover_links, fingerprint, rank_links

HASH = "abc123deadbeef"
TOKEN = base64.urlsafe_b64encode(
    f"{HASH}|1795055994|1455000|site.test|1||signature".encode()
).decode().rstrip("=")


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    payload = b"REFRESHED-FILE-CONTENT-" * 20000

    def log_message(self, *_):
        pass

    def do_GET(self):
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path == "/expired":
            self.send_response(403)
            self.send_header("Content-Length", "0")
            self.send_header("X-Edge-Auth-Status", "denied")
            self.end_headers()
            return
        if parsed.path == "/page":
            body = ("<script>video_url: '" + self.server.file_url + "'</script>").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if parsed.path == "/file":
            import re
            rng = self.headers.get("Range")
            start, end = 0, len(self.payload) - 1
            status = 200
            if rng:
                m = re.match(r"bytes=(\d+)-(\d*)", rng)
                if m:
                    start = int(m.group(1))
                    end = int(m.group(2)) if m.group(2) else end
                    end = min(end, len(self.payload) - 1)
                    status = 206
            body = self.payload[start:end + 1]
            self.send_response(status)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(self.payload)}")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()


class RefreshTests(unittest.TestCase):
    def test_token_and_discovery(self):
        url = "https://cdn.test/remote_control.php?file=x&acctoken=" + TOKEN
        self.assertEqual(decode_token(url), HASH)
        self.assertEqual(fingerprint(url), HASH)
        html = """
        video_url: 'https://cdn.test/a.mp4/?acctoken=AAA',
        video_alt_url: 'https://cdn.test/b.mp4/?acctoken=BBB',
        <a href="https://cdn.test/c.mp4">x</a>
        """
        links = discover_links(html, "https://site.test/page")
        self.assertEqual(len(links), 3)
        self.assertEqual(links[0]["source"], "video_url")
        ranked = rank_links(links, fingerprint("https://x/?acctoken=" + TOKEN))
        self.assertEqual(len(ranked), 3)

    def test_end_to_end_auto_refresh(self):
        tmp = tempfile.mkdtemp(prefix="mydm-refresh-")
        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        httpd.file_url = base + "/file?acctoken=" + TOKEN
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            engine = DownloadEngine(os.path.join(tmp, "dl"), threads=2,
                                    max_concurrent=1,
                                    state_path=os.path.join(tmp, "state.sqlite3"))
            main = engine.get_queue("Default")
            if main and not main.get("running", False):
                engine.start_queue("Default")
            expired = base + "/expired?acctoken=" + TOKEN
            task = engine.add(expired, filename="refreshed.bin",
                              source_url=base + "/page")
            deadline = time.time() + 20
            while task.status not in ("completed", "error", "canceled") and time.time() < deadline:
                time.sleep(0.05)
            self.assertEqual(task.status, "completed", f"{task.error_code}: {task.error}")
            self.assertEqual(task.url, httpd.file_url)
            with open(task.final_path, "rb") as fh:
                self.assertEqual(fh.read(), Handler.payload)
            engine.shutdown()
        finally:
            httpd.shutdown()
            httpd.server_close()
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
