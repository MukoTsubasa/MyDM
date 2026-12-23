"""Tests for native/host_launcher.cpp (MyDMHost.exe).

The launcher is a thin stdio-preserving wrapper: it accepts the launch shapes
browsers use and starts the adjacent MyDM.exe --native-host, waits, and
propagates the child exit status. Everything runs in a temporary directory
with isolated APPDATA/LOCALAPPDATA/USERPROFILE; no registry, browser profile
or installed MyDM is touched.

Set MYDM_HOST_LAUNCHER_EXE to the built MyDMHost.exe and
MYDM_HOST_TEST_ENGINE to the engine exe if they are outside native/out.
"""

from __future__ import annotations

import json
import os
import pathlib
import queue
import shutil
import sqlite3
import struct
import subprocess
import tempfile
import threading
import unittest
from contextlib import closing

ROOT = pathlib.Path(__file__).resolve().parents[1]
HOST_EXE = pathlib.Path(os.environ.get(
    "MYDM_HOST_LAUNCHER_EXE", ROOT / "native" / "out" / "MyDMHost.exe"))
ENGINE_EXE = pathlib.Path(os.environ.get(
    "MYDM_HOST_TEST_ENGINE", os.getenv("MYDM_NATIVE_TEST_EXE") or ROOT / "native/out/MyDMNative.exe"))


def frame(message: dict) -> bytes:
    body = json.dumps(message).encode("utf-8")
    return struct.pack("<I", len(body)) + body


def read_exact(stream, size: int) -> bytes:
    data = b""
    while len(data) < size:
        chunk = stream.read(size - len(data))
        if not chunk:
            raise EOFError("host closed the stream")
        data += chunk
    return data


def read_frame(stream) -> dict:
    (length,) = struct.unpack("<I", read_exact(stream, 4))
    return json.loads(read_exact(stream, length))


@unittest.skipUnless(
    os.name == "nt" and HOST_EXE.is_file() and ENGINE_EXE.is_file(),
    "Windows with a built MyDMHost.exe and MyDM.exe is required")
class HostLauncherTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="mydm-host-launcher-")
        self.addCleanup(self.temp.cleanup)
        self.base = pathlib.Path(self.temp.name)
        self.app = self.base / "app"
        self.app.mkdir()
        self.host = self.app / "MyDMHost.exe"
        shutil.copy2(HOST_EXE, self.host)
        shutil.copy2(ENGINE_EXE, self.app / "MyDM.exe")

        self.roaming = self.base / "Roaming"
        self.local = self.base / "Local"
        self.home = self.base / "Home"
        for directory in (self.roaming, self.local, self.home):
            directory.mkdir(parents=True, exist_ok=True)
        self.env = os.environ.copy()
        self.env.update(APPDATA=str(self.roaming),
                        LOCALAPPDATA=str(self.local),
                        USERPROFILE=str(self.home))

    # -- helpers ---------------------------------------------------------
    def exchange(self, messages, args=(), env=None):
        """Start the launcher, exchange framed messages, return answers."""
        process = subprocess.Popen(
            [str(self.host), *args], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=env or self.env, cwd=str(self.app), bufsize=0)
        answers: queue.Queue = queue.Queue()

        def reader():
            try:
                while True:
                    answers.put(("answer", read_frame(process.stdout)))
            except (EOFError, OSError):
                answers.put(("eof", None))

        self.addCleanup(process.stdout.close)
        self.addCleanup(process.stderr.close)
        thread = threading.Thread(target=reader, daemon=True)
        thread.start()
        try:
            for message in messages:
                process.stdin.write(frame(message))
            process.stdin.flush()
            collected = []
            for _ in messages:
                kind, value = answers.get(timeout=30)
                if kind != "answer":
                    self.fail("host closed before answering every message")
                collected.append(value)
        finally:
            try:
                process.stdin.close()
            except OSError:
                pass
            try:
                process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=10)
                self.fail("host did not exit after stdin closed")
        thread.join(timeout=2)
        errors = process.stderr.read()
        self.assertEqual(process.returncode, 0, errors)
        return collected

    def database(self):
        return self.local / "MyDM" / "native-preview.sqlite3"

    # -- launch shapes ---------------------------------------------------
    def test_accepts_browser_launch_shapes(self):
        manifest = str(self.roaming / "MyDM" / "com.mydm.preview.host.json")
        shapes = [
            (),
            ("--native-host",),
            ("chrome-extension://abcdefghijklmnopabcdefghijklmnop/", "123456"),
            ("chrome-extension://abcdefghijklmnopabcdefghijklmnop/",
             "--parent-window=123456"),
            ("moz-extension://11111111-2222-3333-4444-555555555555/",),
            (manifest, "mydm@example.com"),
        ]
        for shape in shapes:
            with self.subTest(args=shape):
                answers = self.exchange(
                    [{"id": 1, "action": "ping"}], args=shape)
                self.assertTrue(answers[0]["ok"], answers)
                self.assertEqual(answers[0]["name"], "MyDM Native Preview")

    def test_rejects_unknown_launch_shape(self):
        result = subprocess.run(
            [str(self.host), "--bogus"], input=b"", capture_output=True,
            env=self.env, cwd=str(self.app), timeout=30)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("unrecognized",
                      result.stderr.decode("utf-16-le", errors="replace"))
        self.assertFalse(self.database().exists(),
                         "engine must not start for a rejected shape")

    # -- framed stdio + engine behavior ----------------------------------
    def test_framed_ping_and_status(self):
        answers = self.exchange([
            {"id": "ping-1", "action": "ping"},
            {"id": "status-1", "action": "status"},
        ])
        self.assertTrue(answers[0]["ok"], answers)
        self.assertEqual(answers[0]["id"], "ping-1")
        self.assertEqual(answers[0]["name"], "MyDM Native Preview")
        self.assertTrue(answers[1]["ok"], answers)
        self.assertEqual(answers[1]["id"], "status-1")
        for field in ("queued", "active", "completed", "download_dir",
                      "max_concurrent"):
            self.assertIn(field, answers[1])

    def test_enqueue_and_dedup_persist(self):
        url = "https://example.test/launcher.bin"
        url_other = "https://example.test/launcher-other.bin"
        answers = self.exchange([
            {"id": 1, "action": "enqueue", "captureId": "launcher-dup",
             "url": url, "filename": "launcher.bin"},
            {"id": 2, "action": "enqueue", "captureId": "launcher-dup",
             "url": url, "filename": "launcher.bin"},
            {"id": 3, "action": "enqueue", "captureId": "launcher-other",
             "url": url_other, "filename": "launcher.bin"},
        ])
        self.assertTrue(all(answer["ok"] for answer in answers), answers)
        self.assertEqual([answer["id"] for answer in answers], [1, 2, 3])
        for answer in answers:
            self.assertTrue(answer["accepted_for_display"], answer)
            self.assertTrue(answer["download_persisted"], answer)
            self.assertTrue(answer["prompt_required"], answer)
        self.assertEqual(answers[0]["taskId"], answers[1]["taskId"])
        self.assertNotEqual(answers[0]["taskId"], answers[2]["taskId"])
        with closing(sqlite3.connect(self.database())) as connection:
            rows = connection.execute(
                "SELECT capture_id, status, prompt_kind FROM native_jobs "
                "ORDER BY id"
            ).fetchall()
        self.assertEqual(rows, [("launcher-dup", "awaiting", "file_info"),
                                ("launcher-other", "awaiting", "file_info")])

    # -- child lifecycle -------------------------------------------------
    def test_child_exit_status_is_propagated(self):
        env = self.env.copy()
        env["LOCALAPPDATA"] = ""
        env["USERPROFILE"] = ""
        result = subprocess.run(
            [str(self.host), "--native-host"], input=b"",
            capture_output=True, env=env, cwd=str(self.app), timeout=30)
        # native_host returns 1 when its user-data roots are unavailable;
        # the launcher must return that code, not its own.
        self.assertEqual(result.returncode, 1, result.stderr)

    def test_missing_adjacent_engine_fails_safely(self):
        lonely = self.base / "lonely"
        lonely.mkdir()
        host = lonely / "MyDMHost.exe"
        shutil.copy2(HOST_EXE, host)
        result = subprocess.run(
            [str(host)], input=b"", capture_output=True, env=self.env,
            cwd=str(lonely), timeout=30)
        self.assertEqual(result.returncode, 127, result.stderr)
        self.assertIn("adjacent engine not found",
                      result.stderr.decode("utf-16-le", errors="replace"))


if __name__ == "__main__":
    unittest.main()
