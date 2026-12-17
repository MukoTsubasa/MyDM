"""Tiny local HTTP server with byte-range support, for engine tests."""

import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PAYLOAD = (b"MyDM range-test payload :: " * 32768)  # ~1.2 MB


class RangeHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    delay = 0.0  # seconds per 4 KB write; set by TinyServer for slow tests

    def log_message(self, *_args):
        pass

    def _head(self, include_body=True):
        size = len(PAYLOAD)
        rng = self.headers.get("Range")
        start, end = 0, size - 1
        status = 200
        if rng:
            match = re.match(r"bytes=(\d+)-(\d*)", rng)
            if match:
                start = int(match.group(1))
                end = int(match.group(2)) if match.group(2) else size - 1
                end = min(end, size - 1)
                if start > end or start >= size:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                status = 206
        body = PAYLOAD[start:end + 1]
        self.send_response(status)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Disposition", 'attachment; filename="sample.bin"')
        self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if include_body:
            try:
                if self.delay:
                    for offset in range(0, len(body), 4096):
                        self.wfile.write(body[offset:offset + 4096])
                        self.wfile.flush()
                        time.sleep(self.delay)
                else:
                    self.wfile.write(body)
            except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
                pass

    def do_HEAD(self):
        self._head(include_body=False)

    def do_GET(self):
        self._head(include_body=True)


class TinyServer:
    def __init__(self, delay=0.0):
        RangeHandler.delay = delay
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), RangeHandler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *args):
        self.httpd.shutdown()
        self.httpd.server_close()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}/sample.bin"
