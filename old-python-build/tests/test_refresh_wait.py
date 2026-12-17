"""Extension-driven refresh matching and IPC handoff."""

import json
import socket
import unittest
import urllib.request
from types import SimpleNamespace

from app.ipc import IPCServer
from app.refresh_wait import RefreshWait


class RefreshWaitTests(unittest.TestCase):
    def setUp(self):
        self.task = SimpleNamespace(
            id="old", filename="movie.mp4", total_size=1200,
            source_url="https://example.test/watch?id=2")
        self.waiting = RefreshWait(self.task)
        self.capture = {
            "url": "https://cdn.test/new.mp4",
            "tabUrl": "https://example.test/watch?id=2",
            "filename": "movie.mp4", "fileSize": 1200,
        }

    def test_exact_match_requires_name_and_known_size(self):
        self.assertTrue(self.waiting.exact(self.capture))
        self.assertFalse(self.waiting.exact(dict(self.capture, filename="other.mp4")))
        self.assertFalse(self.waiting.exact(dict(self.capture, fileSize=1201)))
        self.assertFalse(self.waiting.exact(dict(self.capture, fileSize=None)))

    def test_only_original_page_is_claimed_and_stop_releases_offers(self):
        self.assertFalse(self.waiting.claim(dict(self.capture, tabUrl="https://other.test/")))
        self.assertTrue(self.waiting.claim(self.capture))
        self.assertEqual(self.waiting.stop(), [(self.capture, False)])
        self.assertFalse(self.waiting.claim(self.capture))

    def test_ipc_claims_refresh_instead_of_creating_new_job(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        created = []
        engine = SimpleNamespace(
            add=lambda **kwargs: created.append(kwargs) or
                SimpleNamespace(id="new", filename="movie.mp4"))
        server = IPCServer(engine, port=port, config={"allowed_extensions": "mp4"},
                           on_capture=lambda data, manual: (
                               self.task if self.waiting.claim(data, manual) else None))
        self.assertTrue(server.start())
        try:
            for path in ("/enqueue", "/file-info"):
                request = urllib.request.Request(
                    server.address + path,
                    data=json.dumps(self.capture).encode(),
                    headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(request, timeout=5) as response:
                    self.assertEqual(json.load(response)["id"], "old")
            self.assertEqual(created, [])
            self.assertEqual([manual for _, manual in self.waiting.stop()],
                             [False, True])
            request = urllib.request.Request(
                server.address + "/enqueue",
                data=json.dumps(self.capture).encode(),
                headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(request, timeout=5) as response:
                self.assertEqual(json.load(response)["id"], "new")
            self.assertEqual(len(created), 1)
        finally:
            server.stop()
