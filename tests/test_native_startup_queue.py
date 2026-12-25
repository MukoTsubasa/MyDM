"""Startup queue processing: source invariants plus isolated executable checks.

The invariant tests only read native/main.cpp. The executable tests run an
isolated native build supplied through MYDM_NATIVE_TEST_EXE with temporary
LOCALAPPDATA/APPDATA/USERPROFILE directories, a disposable SQLite database and
a loopback HTTP server; they never touch the real app, database, downloads or
partial files. Build the executable into a private sentinel directory (for
example D:\\mydm-s1-startup-<GUID>) with TEMP/TMP and the Zig cache variables
pointing inside it, then run:

    set MYDM_NATIVE_TEST_EXE=D:\\mydm-s1-startup-<GUID>\\MyDMNative.exe
    python -m unittest tests.test_native_startup_queue -v
"""

import ctypes
import json
import os
import pathlib
import re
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
MAIN = ROOT / "native" / "main.cpp"
PYTHON_REFERENCE = ROOT / "old-python-build" / "core" / "downloader.py"
EXE = pathlib.Path(os.environ.get("MYDM_NATIVE_TEST_EXE",
                                 "missing-native-test-exe"))
DATA = b"native startup queue body\n" * 8192  # ~196 KiB: single-stream path


def read_source():
    return MAIN.read_text(encoding="utf-8", errors="replace")


def wwinmain_body(text):
    start = text.index("int WINAPI wWinMain")
    return text[start:]


class SourceInvariantTests(unittest.TestCase):
    """The startup restore is conditional and the scheduler guards stay."""

    @classmethod
    def setUpClass(cls):
        cls.text = read_source()
        cls.body = wwinmain_body(cls.text)

    def test_startup_gate_follows_persisted_queue_state(self):
        body = self.body
        restore = body.index("app.queue_running = true")
        self.assertLess(body.index("native.stop_queues_on_startup()"),
                        body.index("app.queues = native.queues()"))
        self.assertLess(body.index("app.queues = native.queues()"), restore)
        self.assertLess(restore, body.index("advance_queue(&app)"))
        block = body[body.index("app.queues = native.queues()"):
                     restore + len("app.queue_running = true;")]
        self.assertIn("for (const auto& info : app.queues)", block)
        self.assertIn("!info.manual_stopped", block)
        # Only a real schedule opens the gate at startup; persisted running
        # flags are reset by stop_queues_on_startup() and never auto-resume.
        self.assertNotIn("info.running", block)
        self.assertIn('info.schedule != L"{}"', block)
        self.assertRegex(
            block,
            r"if \(!info\.manual_stopped && !info\.schedule\.empty\(\) &&\s*"
            r'info\.schedule != L"\{\}"\) \{\s*app\.queue_running = true;')
        self.assertEqual(body.count("advance_queue(&app);"), 1)

    def test_advance_queue_keeps_gate_manual_stop_and_window_guards(self):
        text = self.text
        self.assertIn("bool queue_running = false;", text)
        self.assertIn("bool schedule_startup_pending = true;", text)
        self.assertIn("if (!app->queue_running || app->shutdown) return;", text)
        self.assertIn("bool startup = app->schedule_startup_pending;", text)
        self.assertIn("app->schedule_startup_pending = false;", text)
        # The per-queue start loop still honours manual stop, running and the
        # schedule window: opening the gate never bypasses them.
        self.assertRegex(
            text,
            r"if \(!info\.enabled \|\| info\.manual_stopped \|\| !info\.running "
            r"\|\|\s*\n\s*!schedule_active\(info, epoch_seconds\(\)\)\) continue;")
        # The startup claim carries key 0 and must not be mistaken for an
        # already-consumed window key when it is committed.
        self.assertIn("(fire_key > 0 && fired == fire_key)", text)

    def test_python_reference_restores_running_and_respects_manual_stop(self):
        text = PYTHON_REFERENCE.read_text(encoding="utf-8", errors="replace")
        self.assertIn('_queue_running = {name: bool(queue.get("running", True))',
                      text)
        self.assertIn("if name in self._manual_stop:", text)
        self.assertIn("self._reconcile_schedules_on_start(current)", text)


class StartupHandler(BaseHTTPRequestHandler):
    requests = []

    def do_GET(self):
        type(self).requests.append((self.path, self.headers.get("Range", "")))
        body = DATA
        start, end = 0, len(body) - 1
        match = re.fullmatch(r"bytes=(\d+)-(\d*)",
                             self.headers.get("Range", ""))
        if match:
            start = int(match.group(1))
            end = int(match.group(2)) if match.group(2) else end
            end = min(end, len(body) - 1)
        self.send_response(206 if match else 200)
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("ETag", '"startup-v1"')
        if match:
            self.send_header("Content-Range",
                             f"bytes {start}-{end}/{len(body)}")
        self.end_headers()
        try:
            self.wfile.write(body[start:end + 1])
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, *_args):
        pass


def find_preview_window(user32, process_id):
    """Find this test's main window even if another preview is open."""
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


@unittest.skipUnless(os.name == "nt" and EXE.is_file(),
                     "set MYDM_NATIVE_TEST_EXE to an isolated native build")
class NativeStartupQueueExecutableTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="mydm-startup-queue-")
        self.addCleanup(self.temp.cleanup)
        root = pathlib.Path(self.temp.name)
        self.env = os.environ.copy()
        for name in ("APPDATA", "LOCALAPPDATA", "USERPROFILE"):
            path = root / name
            path.mkdir()
            self.env[name] = str(path)
        self.env["MYDM_NATIVE_ALLOW_PRIVATE_HOSTS"] = "1"
        self.db = root / "LOCALAPPDATA" / "MyDM" / "native-preview.sqlite3"
        self.db.parent.mkdir()
        result = subprocess.run((str(EXE), "--recover", str(self.db)),
                                env=self.env, capture_output=True,
                                timeout=60, check=False)
        self.assertEqual(result.returncode, 0,
                         result.stdout + result.stderr)
        self.downloads = root / "USERPROFILE" / "Downloads"
        self.downloads.mkdir()
        StartupHandler.requests = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), StartupHandler)
        threading.Thread(target=self.server.serve_forever,
                         daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.process = None
        self._window = None

    def tearDown(self):
        self.stop_app()

    def stop_app(self):
        process = self.process
        if process is None or process.poll() is not None:
            return
        process.kill()
        process.wait(timeout=15)

    def url(self, name):
        return f"http://127.0.0.1:{self.server.server_port}/{name}"

    def execute(self, sql, params=()):
        with closing(sqlite3.connect(self.db, timeout=10)) as conn:
            conn.execute(sql, params)
            conn.commit()

    def add_job(self, url, target, queue="Default", status="queued"):
        with closing(sqlite3.connect(self.db, timeout=10)) as conn:
            cursor = conn.execute(
                "INSERT INTO native_jobs(url,filename,path,status,origin,queue)"
                " VALUES(?,?,?,?,'manual',?)",
                (url, target.name, str(target), status, queue))
            conn.commit()
            return cursor.lastrowid

    def job_status(self, job_id):
        with closing(sqlite3.connect(self.db, timeout=10)) as conn:
            row = conn.execute("SELECT status FROM native_jobs WHERE id=?",
                               (job_id,)).fetchone()
            return row[0] if row else None

    def queue_state(self, name):
        with closing(sqlite3.connect(self.db, timeout=10)) as conn:
            row = conn.execute(
                "SELECT running,manual_stopped,schedule_auto_running "
                "FROM native_queues WHERE name=?", (name,)).fetchone()
            return row

    def wait_for(self, predicate, timeout):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.05)
        return predicate()

    def launch(self):
        self.process = subprocess.Popen((str(EXE), "--ui-test"),
                                        env=self.env)
        self.addCleanup(self.stop_app)

    def window(self, timeout=8):
        if self._window:
            return self._window
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            candidate = find_preview_window(user32, self.process.pid)
            if candidate:
                self._window = candidate
                return candidate
            time.sleep(0.05)
        return None

    def post_updated(self):
        window = self.window()
        self.assertTrue(window, "preview window did not appear")
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.PostMessageW.argtypes = (
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        self.assertTrue(user32.PostMessageW(window, 0x8001, 0, 0))

    def exit_app(self):
        window = self.window(timeout=1)
        if window:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.PostMessageW.argtypes = (
                wintypes.HWND, wintypes.UINT, wintypes.WPARAM,
                wintypes.LPARAM)
            user32.PostMessageW(window, 0x0111, 132, 0)  # ID_TRAY_EXIT
            try:
                self.process.wait(timeout=15)
                return
            except subprocess.TimeoutExpired:
                pass
        self.stop_app()

    def test_persisted_running_queue_waits_for_explicit_start_after_restart(self):
        target = self.downloads / "startup.bin"
        self.execute("INSERT OR REPLACE INTO native_queues"
                     "(name,max_active,running,manual_stopped) "
                     "VALUES('Default',1,1,0)")
        job_id = self.add_job(self.url("startup.bin"), target)
        self.launch()
        self.assertTrue(self.window(), "preview window did not appear")
        time.sleep(2)
        # Phase 3: a persisted running queue does not auto-resume on restart;
        # startup resets it to stopped and the job stays queued.
        self.assertEqual(self.job_status(job_id), "queued")
        self.assertEqual(self.queue_state("Default")[0], 0)
        self.assertFalse(target.exists())
        self.assertEqual(StartupHandler.requests, [])
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.PostMessageW.argtypes = (
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        self.assertTrue(user32.PostMessageW(self.window(), 0x0111, 113, 0))
        self.assertTrue(self.wait_for(
            lambda: self.job_status(job_id) == "completed", 30))
        self.assertEqual(target.read_bytes(), DATA)
        probes = [entry for entry in StartupHandler.requests
                  if entry[1] == "bytes=0-0"]
        self.assertEqual(len(probes), 1, StartupHandler.requests)
        # Completing the last job stops the queue itself.
        self.assertTrue(self.wait_for(
            lambda: self.queue_state("Default")[0] == 0, 5))
        self.exit_app()

    def test_manual_stopped_queue_does_not_start(self):
        target = self.downloads / "manual.bin"
        # Another running queue opens the scheduler gate; the manual stop on
        # Night must still keep its queued member parked.
        self.execute("INSERT OR REPLACE INTO native_queues"
                     "(name,max_active,running,manual_stopped) "
                     "VALUES('Default',1,1,0)")
        self.execute("INSERT OR REPLACE INTO native_queues"
                     "(name,max_active,running,manual_stopped) "
                     "VALUES('Night',1,0,1)")
        job_id = self.add_job(self.url("manual.bin"), target, queue="Night")
        self.launch()
        self.assertTrue(self.window(), "preview window did not appear")
        time.sleep(2)
        self.assertEqual(self.job_status(job_id), "queued")
        self.assertFalse(target.exists())
        self.assertEqual(StartupHandler.requests, [])
        self.exit_app()

    def test_startup_schedule_fires_once_and_keeps_window_gate(self):
        target = self.downloads / "scheduled.bin"
        now = int(time.time())
        schedule = {"enabled": True, "mode": "once",
                    "start_at": now + 3600, "stop_at": now + 7200,
                    "start_on_startup": True}
        # Default stopped: only the schedule may open the scheduler gate.
        self.execute("UPDATE native_queues SET running=0 WHERE name='Default'")
        self.execute("INSERT OR REPLACE INTO native_queues"
                     "(name,max_active,running,manual_stopped,schedule_json) "
                     "VALUES('Night',1,0,0,?)", (json.dumps(schedule),))
        job_id = self.add_job(self.url("scheduled.bin"), target,
                              queue="Night", status="paused")
        self.launch()
        self.assertTrue(self.window(), "preview window did not appear")
        # The boot-only pass fires start_on_startup: queue started, paused
        # member queued.
        self.assertTrue(self.wait_for(
            lambda: (self.queue_state("Night") or (0, 0, 0))[2] == 1, 10))
        self.assertEqual(self.queue_state("Night")[:3], (1, 0, 1))
        self.assertEqual(self.job_status(job_id), "queued")
        # schedule_active() still gates the download outside the window.
        self.assertFalse(target.exists())
        # A later pass is NOT a startup pass: it stops the auto-started queue
        # because the window is still in the future.
        self.post_updated()
        self.assertTrue(self.wait_for(
            lambda: (self.queue_state("Night") or (1,))[0] == 0, 5))
        self.assertEqual(self.queue_state("Night")[0], 0)
        # A paused member added now must stay paused: the one-shot startup
        # pass is consumed and cannot re-start the queue.
        second = self.add_job(self.url("second.bin"),
                              self.downloads / "second.bin",
                              queue="Night", status="paused")
        self.post_updated()
        time.sleep(1.0)
        self.assertEqual(self.job_status(second), "paused")
        self.assertFalse((self.downloads / "second.bin").exists())
        self.exit_app()


if __name__ == "__main__":
    unittest.main()
