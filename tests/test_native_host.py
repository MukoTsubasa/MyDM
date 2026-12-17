"""Exercise the native messaging host protocol over stdin/stdout."""

import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest
import urllib.request

PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT)

from app.ipc import IPCServer
from core import DownloadEngine
from tiny_http_server import TinyServer


def call_host(message: dict) -> dict:
    host = os.path.join(PROJECT, "native_host", "host.py")
    data = json.dumps(message).encode("utf-8")
    frame = struct.pack("<I", len(data)) + data
    proc = subprocess.run(
        [sys.executable, host], input=frame, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, timeout=15,
    )
    raw = proc.stdout
    if len(raw) < 4:
        raise AssertionError(f"no host response: {proc.stderr.decode(errors='ignore')}")
    (length,) = struct.unpack("<I", raw[:4])
    return json.loads(raw[4:4 + length].decode("utf-8"))


class NativeHostTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="mydm-host-test-")
        self.engine = DownloadEngine(
            self.tmp, threads=2, max_concurrent=1,
            state_path=os.path.join(self.tmp, "state.sqlite3"),
        )
        self.ipc = IPCServer(self.engine, port=20260)
        self.assertTrue(self.ipc.start(), "could not bind test IPC port")

    def tearDown(self):
        self.ipc.stop()
        self.engine.shutdown()

    def test_ping_and_status(self):
        response = call_host({"id": 7, "action": "ping"})
        self.assertTrue(response["ok"])
        self.assertEqual(response["id"], 7)
        status = call_host({"id": 8, "action": "status"})
        self.assertTrue(status["ok"])
        self.assertIn("tasks", status)

    def test_file_info_callback(self):
        received = []
        ipc = IPCServer(self.engine, port=0,
                        on_file_info=lambda data: received.append(data))
        self.assertTrue(ipc.start())
        ipc.port = ipc.httpd.server_port
        try:
            request = urllib.request.Request(
                f"http://127.0.0.1:{ipc.port}/file-info",
                data=json.dumps({"url": "https://example.test/a.mp4",
                                 "filename": "a.mp4", "title": "A"}).encode(),
                headers={"Content-Type": "application/json"},
            )
            response = json.loads(urllib.request.urlopen(request, timeout=15).read())
            self.assertTrue(response["ok"])
            self.assertEqual(received[0]["filename"], "a.mp4")
        finally:
            ipc.stop()

    def test_enqueue(self):
        with TinyServer() as server:
            response = call_host({
                "id": 9, "action": "enqueue", "url": server.url,
                "filename": "host-test.bin",
            })
            self.assertTrue(response["ok"], response)
            self.assertTrue(response["taskId"])


if __name__ == "__main__":
    unittest.main()
