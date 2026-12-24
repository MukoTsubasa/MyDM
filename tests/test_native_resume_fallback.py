"""Behavior test: Resume clicked while the previous worker is still stopping.

The worker thread is given a stop flag by Pause; Resume is then sent through
the real GUI message loop before that worker has exited.  The pending resume
must launch once the old worker is reaped, even though the row was still
marked downloading when Resume was clicked.  Requires the built native exe.
"""

import ctypes
import os
import pathlib
import sqlite3
import subprocess
import tempfile
import threading
import time
import unittest
from contextlib import closing
from ctypes import wintypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


ROOT = pathlib.Path(__file__).resolve().parents[1]
EXE = pathlib.Path(os.environ.get("MYDM_NATIVE_TEST_EXE") or
                   ROOT / "native" / "out" / "MyDMNative.exe")


class SlowBodyHandler(BaseHTTPRequestHandler):
    chunk = b"r" * 16384
    chunks = 16
    delay = 0.15
    requests = []

    def do_GET(self):
        type(self).requests.append((self.path, self.headers.get("Range", "")))
        if self.headers.get("Range"):
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        total = len(self.chunk) * self.chunks
        self.send_response(200)
        self.send_header("Content-Length", str(total))
        self.send_header("Content-Type", "application/octet-stream")
        self.end_headers()
        try:
            for _ in range(self.chunks):
                self.wfile.write(self.chunk)
                self.wfile.flush()
                time.sleep(self.delay)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            pass

    def log_message(self, *_args):
        pass


def find_preview_window(user32, process_id):
    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND,
                                  wintypes.LPARAM)
    user32.EnumWindows.argtypes = (callback, wintypes.LPARAM)
    user32.GetWindowThreadProcessId.argtypes = (
        wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    user32.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR,
                                     ctypes.c_int)
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        found = []

        @callback
        def record(hwnd, _):
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value != process_id:
                return True
            name = ctypes.create_unicode_buffer(128)
            user32.GetClassNameW(hwnd, name, len(name))
            if name.value == "MyDMNativePreview":
                found.append(hwnd)
            return True

        user32.EnumWindows(record, 0)
        if found:
            return found[0]
        time.sleep(0.05)
    return None


@unittest.skipUnless(os.name == "nt" and EXE.is_file(),
                     "built native preview exe required")
class ResumeWhileStoppingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="mydm-resume-stop-")
        self.addCleanup(self.temp.cleanup)
        root = pathlib.Path(self.temp.name)
        self.env = os.environ.copy()
        for name in ("APPDATA", "LOCALAPPDATA", "USERPROFILE"):
            path = root / name
            path.mkdir()
            self.env[name] = str(path)
        self.env["MYDM_NATIVE_ALLOW_PRIVATE_HOSTS"] = "1"
        self.db = (root / "LOCALAPPDATA" / "MyDM" /
                   "native-preview.sqlite3")
        self.db.parent.mkdir()
        self.assertEqual(subprocess.run(
            (str(EXE), "--recover", str(self.db)),
            env=self.env, timeout=30, check=False).returncode, 0)
        self.downloads = root / "USERPROFILE" / "Downloads"
        self.downloads.mkdir()
        self.process = None

    def tearDown(self):
        process = self.process
        if process is not None and process.poll() is None:
            process.kill()
            process.wait(timeout=15)

    def query(self, sql, params=()):
        with closing(sqlite3.connect(self.db, timeout=10)) as conn:
            return conn.execute(sql, params).fetchall()

    def wait_for(self, predicate, timeout, message):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            value = predicate()
            if value:
                return value
            time.sleep(0.05)
        self.fail(message)

    def test_resume_clicked_while_worker_stopping_starts_after_exit(self):
        SlowBodyHandler.requests = []
        server = ThreadingHTTPServer(("127.0.0.1", 0), SlowBodyHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        target = self.downloads / "resumed-after-stop.bin"
        url = f"http://127.0.0.1:{server.server_port}/resumed-after-stop.bin"
        with closing(sqlite3.connect(self.db, timeout=10)) as conn:
            conn.execute(
                "INSERT INTO native_jobs(url,filename,path,status,origin) "
                "VALUES(?,?,?,'queued','manual')",
                (url, target.name, str(target)))
            conn.execute(
                "INSERT OR REPLACE INTO native_settings(key,value) "
                "VALUES('progress_view','none')")
            conn.commit()

        self.process = subprocess.Popen((str(EXE), "--ui-test"), env=self.env)
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.GetDlgItem.argtypes = (wintypes.HWND, ctypes.c_int)
        user32.GetDlgItem.restype = wintypes.HWND
        user32.SendMessageW.argtypes = (
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        user32.SendMessageW.restype = wintypes.LPARAM
        user32.PostMessageW.argtypes = user32.SendMessageW.argtypes
        user32.IsWindowEnabled.argtypes = (wintypes.HWND,)
        window = find_preview_window(user32, self.process.pid)
        self.assertTrue(window, "preview window did not appear")
        listing = self.wait_for(
            lambda: user32.GetDlgItem(window, 103) or None, 5,
            "download list did not appear")

        # Start the Default queue and wait until the worker has written bytes.
        user32.SendMessageW(window, 0x0111, 113, 0)  # Start queue
        partial = self.downloads / "resumed-after-stop.bin.part"
        self.wait_for(
            lambda: partial.exists() and partial.stat().st_size > 0, 10,
            "transfer did not start")

        # Select the sole row, then send Pause and Resume synchronously.
        user32.SendMessageW(listing, 0x0100, 0x24, 0)  # Home
        if user32.SendMessageW(listing, 0x100C, -1, 2) != 0:
            user32.PostMessageW(listing, 0x0100, 0x20, 0)  # Space
        self.wait_for(
            lambda: user32.SendMessageW(listing, 0x100C, -1, 2) == 0 and
            user32.IsWindowEnabled(user32.GetDlgItem(window, 105)), 5,
            "row was not selected")
        user32.SendMessageW(window, 0x0111, 105, 0)  # Pause selected
        # The old worker has been told to stop but is still in the jobs map;
        # this Resume must be accepted as a pending manual start.
        user32.SendMessageW(window, 0x0111, 104, 0)  # Resume selected

        expected = len(SlowBodyHandler.chunk) * SlowBodyHandler.chunks
        self.wait_for(
            lambda: self.query(
                "SELECT status FROM native_jobs WHERE id=1") ==
            [("completed",)], 20,
            "pending resume never completed after the old worker stopped")
        self.assertTrue(target.exists(), "resumed output file missing")
        self.assertEqual(target.stat().st_size, expected)
        self.assertGreaterEqual(len(SlowBodyHandler.requests), 2,
                                "a second request must run after the stop")
        user32.PostMessageW(window, 0x0111, 132, 0)  # WM_CLOSE
        self.assertEqual(self.process.wait(timeout=12), 0)


if __name__ == "__main__":
    unittest.main()
