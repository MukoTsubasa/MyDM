"""Interactive refresh offer classification through the real --ui-test app.

Loopback only: the waiting job and the capture point at one local server. The
test drives the real main window (select row, Refresh Address), inserts the
capture row the extension would insert, and checks the classified outcome:
silent adoption, rename prompt, restart swap or error-and-keep-waiting.
"""

import ctypes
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
from urllib.parse import urlparse

if __package__:
    from .native_capture_fixture import private_host_fixture
else:
    from native_capture_fixture import private_host_fixture

ROOT = pathlib.Path(__file__).resolve().parents[1]
BODY = bytes((i * 11) % 251 for i in range(512 * 1024))
OTHER = bytes((i * 7) % 253 for i in range(300 * 1024))
ETAG = '"smart-refresh-fixture"'
PARTIAL = 100 * 1024
ID_REFRESH_ADDRESS = 222
WM_UPDATED = 0x8001
WM_COMMAND = 0x0111
ID_EXIT = 132


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        server = self.server
        path = urlparse(self.path).path
        if path == "/page.html" or path == "/slowpage.html":
            if path == "/slowpage.html":
                server.slow_page_hits += 1
                time.sleep(1.2)
            body = b"<html><body>watch</body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path.startswith("/forbidden"):
            server.forbidden_hits += 1
            self.send_response(403)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if path.startswith("/html"):
            body = b"<html><body>not a file</body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path.startswith("/mirror") or path.startswith("/media"):
            data = server.body
            mime = "video/mp4"
            name = "movie.mp4"
            if path.startswith("/mirror"):
                server.mirror_hits += 1
                if server.mirror_delay:
                    time.sleep(server.mirror_delay)
                data = server.mirror_body
                mime = server.mirror_mime
                name = server.mirror_name
                match = re.match(r"bytes=(\d+)-(\d*)",
                                 self.headers.get("Range") or "")
                if match:
                    server.mirror_ranges.append(
                        (int(match.group(1)),
                         int(match.group(2)) if match.group(2) else -1))
                server.mirror_cookies.append(self.headers.get("Cookie") or "")
            else:
                server.media_hits += 1
            total = len(data)
            start, end = 0, total - 1
            match = re.match(r"bytes=(\d+)-(\d*)", self.headers.get("Range") or "")
            if match:
                start = int(match.group(1))
                if match.group(2):
                    end = min(int(match.group(2)), total - 1)
                if start > end or start >= total:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{total}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                chunk = data[start:end + 1]
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
            else:
                chunk = data
                self.send_response(200)
            self.send_header("Content-Length", str(len(chunk)))
            self.send_header("Content-Type", mime)
            self.send_header("ETag", ETAG)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Disposition",
                             f'attachment; filename="{name}"')
            self.end_headers()
            self.wfile.write(chunk)
            return
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *_args):
        pass


class MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


class User32:
    def __init__(self):
        self.lib = ctypes.WinDLL("user32", use_last_error=True)
        self.lib.FindWindowW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR)
        self.lib.FindWindowW.restype = wintypes.HWND
        self.lib.GetWindowThreadProcessId.argtypes = (
            wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
        self.lib.GetDlgItem.argtypes = (wintypes.HWND, ctypes.c_int)
        self.lib.GetDlgItem.restype = wintypes.HWND
        self.lib.SendMessageW.argtypes = (
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        self.lib.SendMessageW.restype = wintypes.LPARAM
        self.lib.PostMessageW.argtypes = (
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        self.lib.GetWindowTextW.argtypes = (
            wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
        self.lib.GetWindowLongPtrW.argtypes = (wintypes.HWND, ctypes.c_int)
        self.lib.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        self.lib.GetClassNameW.argtypes = (
            wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
        self.lib.GetDlgCtrlID.argtypes = (wintypes.HWND,)
        self.lib.GetDlgCtrlID.restype = ctypes.c_int
        self.lib.EnumChildWindows.argtypes = (
            wintypes.HWND, ctypes.c_void_p, wintypes.LPARAM)
        self.lib.EnumDisplayMonitors.argtypes = (
            wintypes.HDC, ctypes.c_void_p, ctypes.c_void_p, wintypes.LPARAM)
        self.lib.GetMonitorInfoW.argtypes = (wintypes.HANDLE, ctypes.c_void_p)
        self.lib.GetMonitorInfoW.restype = wintypes.BOOL
        self.lib.IsWindowVisible.argtypes = (wintypes.HWND,)
        self.lib.IsWindowVisible.restype = wintypes.BOOL
        self.lib.IsWindowEnabled.argtypes = (wintypes.HWND,)
        self.lib.IsWindowEnabled.restype = wintypes.BOOL
        self.lib.EnumWindows.argtypes = (ctypes.c_void_p, wintypes.LPARAM)

    def second_monitor_work_area(self):
        areas = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HANDLE, wintypes.HDC,
                            ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)
        def each(monitor, _dc, _rect, _data):
            info = MONITORINFO()
            info.cbSize = ctypes.sizeof(info)
            if self.lib.GetMonitorInfoW(monitor, ctypes.byref(info)):
                areas.append(info.rcWork)
            return True

        self.lib.EnumDisplayMonitors(None, None, each, 0)
        if len(areas) > 1:
            return areas[1]
        return areas[0] if areas else wintypes.RECT(0, 0, 1024, 768)

    def find_main(self, pid):
        found = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def each(hwnd, _):
            owner = wintypes.DWORD()
            self.lib.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
            if owner.value != pid:
                return True
            name = ctypes.create_unicode_buffer(128)
            self.lib.GetClassNameW(hwnd, name, 128)
            if name.value == "MyDMNativePreview":
                found.append(hwnd)
                return False
            return True

        self.lib.EnumWindows(each, 0)
        return found[0] if found else None

    def text(self, hwnd):
        buffer = ctypes.create_unicode_buffer(1024)
        self.lib.GetWindowTextW(hwnd, buffer, 1024)
        return buffer.value

    def find_child(self, parent, ctrl_id):
        found = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def each(hwnd, _):
            if self.lib.GetDlgCtrlID(hwnd) == ctrl_id:
                found.append(hwnd)
                return False
            return True

        self.lib.EnumChildWindows(parent, each, 0)
        return found[0] if found else None


@unittest.skipUnless(os.name == "nt", "needs Windows")
class SmartRefreshTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Captured-origin loopback probes need the private-host fixture build
        # (MYDM_PRIVATE_HOST_FIXTURES gates the local test hook). Reuse one
        # build across runs with MYDM_NATIVE_FIXTURE_EXE when iterating.
        provided = os.environ.get("MYDM_NATIVE_FIXTURE_EXE")
        cls.exe = pathlib.Path(provided) if provided else private_host_fixture()

    def setUp(self):
        isolated = pathlib.Path(tempfile.gettempdir()) / "opencode"
        self.temp = tempfile.TemporaryDirectory(
            prefix="mydm-refresh-smart-",
            dir=str(isolated) if isolated.is_dir() else None)
        self.addCleanup(self.temp.cleanup)
        self.root = pathlib.Path(self.temp.name)
        self.env = os.environ.copy()
        for key in ("APPDATA", "LOCALAPPDATA", "USERPROFILE"):
            folder = self.root / key
            folder.mkdir()
            self.env[key] = str(folder)
        self.env["MYDM_NATIVE_ALLOW_PRIVATE_HOSTS"] = "1"
        self.downloads = pathlib.Path(self.env["USERPROFILE"]) / "Downloads"
        self.downloads.mkdir()
        self.db = pathlib.Path(self.env["LOCALAPPDATA"]) / "MyDM" / \
            "native-preview.sqlite3"
        self.db.parent.mkdir()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.server.body = BODY
        self.server.mirror_body = BODY
        self.server.mirror_mime = "video/mp4"
        self.server.mirror_name = "mirror.mp4"
        self.server.mirror_hits = 0
        self.server.mirror_delay = 0.0
        self.server.slow_page_hits = 0
        self.server.mirror_ranges = []
        self.server.mirror_cookies = []
        self.server.media_hits = 0
        self.server.forbidden_hits = 0
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.user32 = User32()

    # -- helpers -----------------------------------------------------------
    def run_exe(self, *args):
        return subprocess.run([str(self.exe), *map(str, args)], env=self.env,
                              capture_output=True, timeout=120)

    def prepare_job(self, *, done=PARTIAL, size=len(BODY)):
        self.assertEqual(self.run_exe("--recover", self.db).returncode, 0)
        # Keep spawned UI off the primary monitor.
        work = self.user32.second_monitor_work_area()
        width = min(900, work.right - work.left)
        height = min(650, work.bottom - work.top)
        x = work.left + max(0, (work.right - work.left - width) // 2)
        y = work.top + max(0, (work.bottom - work.top - height) // 2)
        with closing(sqlite3.connect(self.db)) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO native_settings(key,value) "
                "VALUES('window_rect',?)", (f"{x},{y},{width},{height},0",))
            conn.commit()
        target = self.downloads / "movie.mp4"
        partial = self.root / "partials" / "job-1.part"
        partial.parent.mkdir()
        with closing(sqlite3.connect(self.db)) as conn:
            job = conn.execute(
                "INSERT INTO native_jobs(url,filename,path,status,source_url,"
                "origin,size,done,validator,partial_path) "
                "VALUES(?,?,?,'paused',?,'manual',?,?,?,?)",
                (f"http://127.0.0.1:{self.server.server_port}/media/movie.mp4",
                 "movie.mp4", str(target), self.page_url(), size, done, ETAG,
                 str(partial) if done else "")).lastrowid
            if done:
                # The segmented engine requires a contiguous partition with
                # at least two parts, and the partial holds each part's
                # committed prefix at its absolute offset.
                half = size // 2
                each = done // 2
                with open(partial, "wb") as handle:
                    for start in (0, half):
                        handle.seek(start)
                        handle.write(BODY[start:start + each])
                    handle.truncate(half + each)
                conn.execute(
                    "INSERT INTO native_segments(job_id,idx,start,end,current) "
                    "VALUES(?,0,0,?,?)", (job, half - 1, each))
                conn.execute(
                    "INSERT INTO native_segments(job_id,idx,start,end,current) "
                    "VALUES(?,1,?,?,?)", (job, half, size - 1, half + each))
            conn.commit()
        return job, target, partial

    def page_url(self):
        return f"http://127.0.0.1:{self.server.server_port}/page.html"

    def launch(self, answer="no", select_id=0):
        self.env["MYDM_UI_TEST_REFRESH_ANSWER"] = answer
        if select_id:
            self.env["MYDM_UI_TEST_SELECT_ID"] = str(select_id)
        proc = subprocess.Popen([str(self.exe), "--ui-test"], env=self.env)
        self.addCleanup(
            lambda p=proc: (p.kill(), p.wait()) if p.poll() is None else None)
        deadline = time.monotonic() + 10
        window = None
        while time.monotonic() < deadline and not window:
            window = self.user32.find_main(proc.pid)
            if not window:
                time.sleep(.05)
        self.assertTrue(window, "main window did not appear")
        self.window = window
        self.pid = proc.pid
        listing = None
        deadline = time.monotonic() + 10
        while not listing and time.monotonic() < deadline:
            listing = self.user32.find_child(window, 103)
            if not listing:
                time.sleep(.05)
        self.assertTrue(listing, "download list not found")
        self.user32.lib.PostMessageW(window, WM_UPDATED, 0, 0)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and \
                self.user32.lib.SendMessageW(listing, 0x1004, 0, 0) < 1:
            time.sleep(.05)
        self.assertGreaterEqual(
            self.user32.lib.SendMessageW(listing, 0x1004, 0, 0), 1,
            "download row not shown")
        if select_id:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and \
                    self.user32.lib.SendMessageW(listing, 0x1032, 0, 0) != 1:
                self.user32.lib.PostMessageW(window, WM_UPDATED, 0, 0)
                time.sleep(.1)
            self.assertEqual(
                self.user32.lib.SendMessageW(listing, 0x1032, 0, 0), 1,
                "row was not selected")
        return proc, window

    def start_queue(self, window):
        self.user32.lib.PostMessageW(window, WM_COMMAND, 113, 0)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            with closing(sqlite3.connect(self.db)) as conn:
                row = conn.execute(
                    "SELECT running FROM native_queues WHERE name='Default'"
                ).fetchone()
            if row and row[0] == 1:
                return
            time.sleep(.05)
        self.fail("queue did not start")

    def start_wait(self, window):
        self.user32.lib.PostMessageW(window, WM_COMMAND, ID_REFRESH_ADDRESS, 0)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            waiting = self.visible("MyDMNativeRefreshWaiting")
            if waiting:
                # Phase 3: new queues start stopped. These refresh tests cover
                # the normal queue flow, so start the default queue now that
                # the wait is active; the waiting job stays parked.
                self.start_queue(window)
                return waiting
            time.sleep(.05)
        self.fail("waiting window did not appear")

    def insert_capture(self, url, filename, size, capture_id="cap-smart-1",
                       page=None, status="queued", prompt_kind=""):
        page_url = page or self.page_url()
        with closing(sqlite3.connect(self.db)) as conn:
            capture = conn.execute(
                "INSERT INTO native_jobs(url,filename,path,status,source_url,"
                "origin,size,headers,capture_id,prompt_kind) "
                "VALUES(?,?,?,?,?,'captured',?,?,?,?)",
                (url, filename, str(self.downloads / ("capture-" + filename)),
                 status, page_url, size, f"Referer: {page_url}\r\n",
                 capture_id, prompt_kind)).lastrowid
            conn.commit()
        return capture

    def visible(self, class_name):
        found = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def each(hwnd, _):
            owner = wintypes.DWORD()
            self.user32.lib.GetWindowThreadProcessId(hwnd,
                                                     ctypes.byref(owner))
            if owner.value != self.pid:
                return True
            name = ctypes.create_unicode_buffer(128)
            self.user32.lib.GetClassNameW(hwnd, name, 128)
            if name.value == class_name and \
                    self.user32.lib.IsWindowVisible(hwnd):
                found.append(hwnd)
                return False
            return True

        self.user32.lib.EnumWindows(each, 0)
        return found[0] if found else None

    def wake(self, window):
        self.user32.lib.PostMessageW(window, WM_UPDATED, 0, 0)

    def job(self, job_id):
        with closing(sqlite3.connect(self.db)) as conn:
            conn.row_factory = sqlite3.Row
            return conn.execute("SELECT * FROM native_jobs WHERE id=?",
                                (job_id,)).fetchone()

    def wait_for(self, predicate, timeout=30, message="condition"):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            value = predicate()
            if value:
                return value
            time.sleep(.1)
        self.fail(message + " not reached")

    def close_app(self, proc, window):
        self.user32.lib.PostMessageW(window, WM_COMMAND, ID_EXIT, 0)
        proc.wait(timeout=15)

    # -- tests -------------------------------------------------------------
    def test_queue_start_during_refresh_wait_keeps_target_parked(self):
        # Regression for the queued-refresh failure: the waiting job belongs to
        # a queue. Starting that queue mid-wait must not launch the target with
        # the old link; it stays parked until a fresh capture is accepted.
        job_id, _, _ = self.prepare_job()
        proc, window = self.launch(answer="yes", select_id=job_id)
        self.start_wait(window)
        self.user32.lib.PostMessageW(window, WM_COMMAND, 113, 0)  # Start Queue
        time.sleep(1.5)
        row = self.job(job_id)
        self.assertEqual(row["status"], "paused",
                         "queued target started with the old link mid-wait")
        self.assertEqual(self.server.media_hits, 0,
                         "old target link was requested during the wait")
        self.assertTrue(self.visible("MyDMNativeRefreshWaiting"),
                        "wait window disappeared when the queue started")
        # A fresh capture still resolves the wait and downloads from it.
        capture = self.insert_capture(
            f"http://127.0.0.1:{self.server.server_port}/mirror/movie.mp4",
            "movie.mp4", len(BODY))
        self.wake(window)
        self.wait_for(lambda: "mirror" in self.job(job_id)["display_url"],
                      message="fresh capture was not adopted after queue start")
        self.wait_for(lambda: self.job(job_id)["status"] == "completed",
                      message="download from the fresh link did not complete")
        self.close_app(proc, window)

    def test_same_size_mirror_different_name_yes_keeps_name_and_progress(self):
        job_id, target, partial = self.prepare_job()
        with closing(sqlite3.connect(self.db)) as conn:
            for key, value in (
                    ("capture_origin_headers_1", "X-Old: 1"),
                    ("capture_origin_cookies_1", "old=1"),
                    ("capture_final_url_1", "http://old.invalid/hint"),
                    ("capture_origin_headers_2", "X-New: 2"),
                    ("capture_origin_cookies_2", "new=1")):
                conn.execute("INSERT OR REPLACE INTO native_settings(key,value) "
                             "VALUES(?,?)", (key, value))
            conn.commit()
        proc, window = self.launch(answer="yes", select_id=job_id)
        self.start_wait(window)
        capture = self.insert_capture(
            f"http://127.0.0.1:{self.server.server_port}/mirror/movie.mp4",
            "mirror.mp4", len(BODY))
        self.wake(window)
        # Yes continues with the new link but keeps the name the job had.
        row = self.wait_for(
            lambda: ("mirror" in self.job(job_id)["display_url"]
                     and dict(self.job(job_id))),
            message="link was not adopted")
        self.assertEqual(row["filename"], "movie.mp4")
        self.assertEqual(pathlib.Path(row["path"]).name, "movie.mp4")
        # The original durable URL stays intact for minting future links; the
        # accepted fresh link is the display/current address.
        self.assertTrue(row["url"].endswith("/media/movie.mp4"))
        self.assertIn("/mirror/movie.mp4", row["display_url"])
        self.wait_for(lambda: self.job(job_id)["status"] == "completed",
                      message="download did not complete")
        # The resumed transfer asked for the remainder, not the whole file
        # again: the saved progress was reused.
        self.assertTrue(any(start >= PARTIAL // 2
                            for start, _ in self.server.mirror_ranges),
                        self.server.mirror_ranges)
        final = pathlib.Path(self.job(job_id)["path"])
        self.assertEqual(final.read_bytes(), BODY)
        # Silent evidence adoption: the old origin material and hint are
        # gone, the capture's origin evidence took their place, and the old
        # cookie never reached the new origin.
        self.assertEqual(self.setting("capture_origin_headers_1"), "X-New: 2")
        self.assertEqual(self.setting("capture_origin_cookies_1"), "new=1")
        self.assertEqual(self.setting("capture_final_url_1"), "")
        self.assertEqual(self.setting("capture_origin_headers_2"), "")
        self.assertNotIn("old=1", " ".join(self.server.mirror_cookies))
        self.assertFalse(self.visible("MyDMNativeRefreshWaiting"),
                         "wait window stayed open")
        self.close_app(proc, window)

    def test_same_size_mirror_different_name_no_keeps_waiting(self):
        job_id, _, _ = self.prepare_job()
        proc, window = self.launch(answer="no", select_id=job_id)
        self.start_wait(window)
        capture = self.insert_capture(
            f"http://127.0.0.1:{self.server.server_port}/mirror/movie.mp4",
            "mirror.mp4", len(BODY))
        self.wake(window)
        # No keeps waiting: the waiting job is untouched and the capture is
        # released to become its own download.
        self.wait_for(lambda: self.job(capture)["status"] != "queued",
                      message="capture was not released")
        self.assertTrue(self.job(job_id)["url"].endswith("movie.mp4"),
                        "waiting job must stay untouched")
        self.assertTrue(self.visible("MyDMNativeRefreshWaiting"),
                        "wait must continue")
        self.close_app(proc, window)

    def test_numbered_capture_claims_waiting_job(self):
        job_id, target, _partial = self.prepare_job()
        self.server.mirror_name = "movie.mp4"
        proc, window = self.launch(answer="no", select_id=job_id)
        self.start_wait(window)
        # The browser-generated duplicate name and a re-opened tab URL (same
        # page path, different query) must still identify the waiting file.
        capture = self.insert_capture(
            f"http://127.0.0.1:{self.server.server_port}/mirror/movie.mp4",
            "movie (1).mp4", len(BODY),
            page=self.page_url() + "?again=1")
        self.wake(window)
        row = self.wait_for(
            lambda: ("mirror" in self.job(job_id)["display_url"] and
                     dict(self.job(job_id))),
            message="numbered capture was not adopted")
        self.assertEqual(row["filename"], "movie.mp4")
        self.assertEqual(pathlib.Path(row["path"]).name, "movie.mp4")
        self.wait_for(lambda: self.job(job_id)["status"] == "completed",
                      message="download did not complete")
        self.assertEqual(pathlib.Path(self.job(job_id)["path"]).read_bytes(),
                         BODY)
        self.assertIsNone(self.job(capture), "capture row was not retired")
        self.close_app(proc, window)

    def test_replaced_capture_under_reused_id_is_evaluated_again(self):
        # The capture host cannot post WM_UPDATED and SQLite reuses a deleted
        # maximum id.  A rejected capture that is replaced by a new one under
        # the same id must be probed again instead of inheriting the stale
        # rejection (which used to open File Info and start a numbered job).
        job_id, _, _ = self.prepare_job(done=0)
        self.server.mirror_name = "movie.mp4"
        proc, window = self.launch(answer="no", select_id=job_id)
        self.start_wait(window)
        bad = f"http://127.0.0.1:{self.server.server_port}/forbidden/movie.mp4"
        first = self.insert_capture(bad, "movie.mp4", len(BODY),
                                    capture_id="cap-bad")
        self.wake(window)
        self.wait_for(lambda: self.server.forbidden_hits >= 1,
                      message="bad capture was not probed")
        self.wait_for(
            lambda: self.job(first)["status"] in ("error", "completed"),
            message="rejected capture was not released")
        with closing(sqlite3.connect(self.db)) as conn:
            conn.execute("DELETE FROM native_jobs WHERE id=?", (first,))
            conn.commit()
        second = self.insert_capture(
            f"http://127.0.0.1:{self.server.server_port}/mirror/movie.mp4",
            "movie.mp4", len(BODY), capture_id="cap-good")
        self.assertEqual(second, first, "expected the row id to be reused")
        self.wake(window)
        self.wait_for(lambda: "mirror" in self.job(job_id)["display_url"],
                      message="replacement capture was not adopted")
        self.close_app(proc, window)

    def test_timer_claims_capture_without_wm_updated(self):
        # No wake(): the main timer alone must discover the capture row.
        job_id, _, _ = self.prepare_job(done=0)
        self.server.mirror_name = "movie.mp4"
        proc, window = self.launch(answer="no", select_id=job_id)
        self.start_wait(window)
        self.insert_capture(
            f"http://127.0.0.1:{self.server.server_port}/mirror/movie.mp4",
            "movie.mp4", len(BODY), capture_id="cap-timer")
        self.wait_for(lambda: "mirror" in self.job(job_id)["display_url"], timeout=40,
                      message="timer did not claim the capture")
        self.close_app(proc, window)

    def test_resumed_error_opens_refresh_waiting_window(self):
        job_id, _, _ = self.prepare_job(done=0)
        with closing(sqlite3.connect(self.db)) as conn:
            conn.execute(
                "UPDATE native_jobs SET status='error',url=?,source_url=?,"
                "error_code='NEEDS_REFRESH',error_message='HTTP 403' "
                "WHERE id=?",
                (f"http://127.0.0.1:{self.server.server_port}/forbidden.mp4",
                 self.page_url(), job_id))
            conn.commit()
        proc, window = self.launch(answer="yes", select_id=job_id)
        self.user32.lib.PostMessageW(window, WM_COMMAND, 104, 0)  # Resume
        self.wait_for(
            lambda: self.visible("MyDMNativeRefreshWaiting"),
            message="resume error did not open the waiting window")
        self.close_app(proc, window)

    def test_resume_refresh_keeps_progress_until_waiting_prompt(self):
        job_id, _, _ = self.prepare_job(done=0)
        slow_page = (f"http://127.0.0.1:{self.server.server_port}"
                     "/slowpage.html")
        with closing(sqlite3.connect(self.db)) as conn:
            conn.execute(
                "UPDATE native_jobs SET status='error',url=?,source_url=?,"
                "error_code='NEEDS_REFRESH',error_message='HTTP 403' "
                "WHERE id=?",
                (f"http://127.0.0.1:{self.server.server_port}/forbidden.mp4",
                 slow_page, job_id))
            conn.commit()
        proc, window = self.launch(answer="yes", select_id=job_id)
        self.user32.lib.PostMessageW(window, WM_COMMAND, 104, 0)  # Resume
        self.wait_for(
            lambda: self.visible("MyDMNativeProgressDialog"),
            message="progress window did not open on resume")
        self.wait_for(
            lambda: self.server.slow_page_hits >= 1,
            message="slow refresh page was not requested")
        time.sleep(0.4)
        self.assertTrue(
            self.visible("MyDMNativeProgressDialog"),
            "progress window closed during the initial refresh attempt")
        self.wait_for(
            lambda: self.visible("MyDMNativeRefreshWaiting"),
            message="refresh prompt did not appear after refresh failed")
        self.wait_for(
            lambda: not self.visible("MyDMNativeProgressDialog"),
            message="progress window stayed open after refresh prompt appeared")
        self.close_app(proc, window)

    def test_exact_capture_shows_receipt_then_progress_on_dismiss(self):
        job_id, _, _ = self.prepare_job(done=0)
        self.server.mirror_name = "movie.mp4"
        self.server.mirror_delay = 1.0
        proc, window = self.launch(answer="yes", select_id=job_id)
        self.start_wait(window)
        self.insert_capture(
            f"http://127.0.0.1:{self.server.server_port}/mirror/movie.mp4",
            "movie.mp4", len(BODY), capture_id="cap-receipt")
        self.wake(window)
        self.wait_for(
            lambda: "mirror" in self.job(job_id)["display_url"],
            message="window did not close with a new link")
        receipt = self.wait_for(
            lambda: self.visible("MyDMNativeRefreshReceived"),
            message="new link received receipt did not appear")
        self.assertFalse(self.visible("MyDMNativeRefreshWaiting"),
                         "waiting window stayed open")
        self.assertFalse(self.visible("MyDMNativeProgressDialog"),
                         "progress window opened before receipt dismissal")
        hits = self.server.mirror_hits
        self.wait_for(
            lambda: self.server.mirror_hits > hits, timeout=15,
            message="download did not continue while receipt was open")
        self.assertTrue(self.visible("MyDMNativeRefreshReceived"),
                        "receipt closed before user dismissed it")
        self.user32.lib.PostMessageW(receipt, WM_COMMAND, 912, 0)
        self.wait_for(
            lambda: not self.visible("MyDMNativeRefreshReceived"),
            message="new link received receipt did not close")
        self.wait_for(
            lambda: self.visible("MyDMNativeProgressDialog"),
            message="progress window did not open after receipt dismissal")
        self.wait_for(lambda: self.job(job_id)["status"] == "completed",
                      message="download did not complete")
        self.close_app(proc, window)

    def test_details_different_awaiting_capture_yes_starts_download(self):
        job_id, _, _ = self.prepare_job(done=0)
        self.server.mirror_delay = 0.5
        proc, window = self.launch(answer="yes", select_id=job_id)
        self.start_wait(window)
        capture = self.insert_capture(
            f"http://127.0.0.1:{self.server.server_port}/mirror/movie.mp4",
            "mirror.mp4", len(BODY), capture_id="cap-fi-yes",
            status="awaiting", prompt_kind="file_info")
        self.wake(window)
        self.wait_for(
            lambda: "mirror" in self.job(job_id)["display_url"],
            message="details-different awaiting capture was not adopted")
        self.wait_for(
            lambda: self.job(capture) is None,
            message="File Info capture row was not retired")
        self.wait_for(
            lambda: self.visible("MyDMNativeProgressDialog"),
            message="progress window did not come into view after Yes")
        self.assertFalse(self.visible("MyDMNativeFileInfoDialog"),
                         "File Info stayed open after Yes")
        self.close_app(proc, window)

    def test_details_different_awaiting_capture_no_keeps_file_info(self):
        job_id, _, _ = self.prepare_job(done=0)
        proc, window = self.launch(answer="no", select_id=job_id)
        self.start_wait(window)
        capture = self.insert_capture(
            f"http://127.0.0.1:{self.server.server_port}/mirror/movie.mp4",
            "mirror.mp4", len(BODY), capture_id="cap-fi-no",
            status="awaiting", prompt_kind="file_info")
        self.wake(window)
        file_info = self.wait_for(
            lambda: self.visible("MyDMNativeFileInfoDialog"),
            message="File Info did not appear beneath the new-link prompt")
        self.assertTrue(
            self.user32.lib.IsWindowEnabled(file_info),
            "File Info stayed disabled after No")
        self.assertTrue(
            self.visible("MyDMNativeRefreshWaiting"),
            "waiting window closed after No")
        self.assertTrue(self.job(job_id)["url"].endswith("movie.mp4"),
                        "waiting job must stay untouched")
        self.user32.lib.PostMessageW(file_info, WM_COMMAND, 4209, 0)
        self.wait_for(
            lambda: self.job(capture)["status"] != "awaiting",
            message="declined capture was not handled as a new job")
        self.assertTrue(
            self.visible("MyDMNativeRefreshWaiting"),
            "wait must continue while the new job runs")
        self.close_app(proc, window)

    def test_different_size_restart_yes_replaces_job(self):
        job_id, target, partial = self.prepare_job()
        self.server.mirror_body = OTHER
        proc, window = self.launch(answer="yes", select_id=job_id)
        self.start_wait(window)
        capture = self.insert_capture(
            f"http://127.0.0.1:{self.server.server_port}/mirror/movie.mp4",
            "movie.mp4", len(OTHER))
        self.wake(window)
        replacement = self.wait_for(
            lambda: next((r["id"] for r in self.rows()
                          if r["id"] not in (job_id, capture)), None),
            message="replacement job not created")
        self.wait_for(lambda: self.job(job_id) is None,
                      message="old job was not deleted")
        self.assertFalse(partial.exists(), "old partial was not deleted")
        self.wait_for(
            lambda: self.job(replacement)["status"] == "completed",
            message="replacement did not complete")
        final = pathlib.Path(self.job(replacement)["path"])
        self.assertEqual(final.read_bytes(), OTHER)
        with closing(sqlite3.connect(self.db)) as conn:
            original, shown = conn.execute(
                "SELECT url,display_url FROM native_jobs WHERE id=?",
                (replacement,)).fetchone()
        self.assertTrue(original.endswith("/media/movie.mp4"),
                        "durable original URL must survive the restart")
        self.assertIn("/mirror/movie.mp4", shown,
                      "accepted fresh link must be the display address")
        with closing(sqlite3.connect(self.db)) as conn:
            self.assertEqual(conn.execute(
                "SELECT COUNT(*) FROM native_jobs").fetchone()[0], 1)
        self.close_app(proc, window)

    def test_different_size_restart_no_keeps_waiting(self):
        job_id, _, _ = self.prepare_job()
        self.server.mirror_body = OTHER
        proc, window = self.launch(answer="no", select_id=job_id)
        self.start_wait(window)
        capture = self.insert_capture(
            f"http://127.0.0.1:{self.server.server_port}/mirror/movie.mp4",
            "movie.mp4", len(OTHER))
        self.wake(window)
        self.wait_for(lambda: self.job(capture)["status"] != "queued",
                      message="capture was not released")
        self.assertTrue(self.job(job_id)["url"].endswith("movie.mp4"),
                        "waiting job must stay untouched")
        self.assertTrue(self.visible("MyDMNativeRefreshWaiting"),
                        "wait must continue")
        # A later update must not adopt the same capture into the waiting job.
        self.wake(window)
        time.sleep(1.0)
        self.assertTrue(self.job(job_id)["url"].endswith("movie.mp4"),
                        "waiting job must stay untouched")
        self.close_app(proc, window)

    def test_extension_change_errors_and_wait_continues(self):
        job_id, _, _ = self.prepare_job(done=0)
        self.server.mirror_mime = "video/webm"
        self.server.mirror_name = "movie.webm"
        proc, window = self.launch(answer="no", select_id=job_id)
        waiting = self.start_wait(window)
        capture = self.insert_capture(
            f"http://127.0.0.1:{self.server.server_port}/mirror/movie.webm",
            "movie.webm", len(BODY))
        self.wake(window)
        self.wait_for(lambda: self.job(job_id)["url"].endswith("movie.mp4"),
                      message="job URL must stay untouched")
        self.assertTrue(self.visible("MyDMNativeRefreshWaiting"),
                        "wait must continue")
        # The rejected capture is released to the normal flow exactly once.
        self.wait_for(lambda: self.job(capture) is not None,
                      message="capture row disappeared")
        self.close_app(proc, window)

    def test_html_response_errors_and_wait_continues(self):
        job_id, _, _ = self.prepare_job(done=0)
        proc, window = self.launch(answer="no", select_id=job_id)
        self.start_wait(window)
        self.insert_capture(
            f"http://127.0.0.1:{self.server.server_port}/html/movie.mp4",
            "movie.mp4", len(BODY))
        self.wake(window)
        self.wait_for(lambda: self.job(job_id)["url"].endswith("movie.mp4"),
                      message="job must stay untouched")
        self.assertTrue(self.visible("MyDMNativeRefreshWaiting"),
                        "wait must continue")
        self.close_app(proc, window)

    def test_refused_capture_is_an_ordinary_error(self):
        job_id, _, _ = self.prepare_job(done=0)
        proc, window = self.launch(answer="no", select_id=job_id)
        self.start_wait(window)
        self.insert_capture(
            f"http://127.0.0.1:{self.server.server_port}/forbidden/movie.mp4",
            "movie.mp4", len(BODY))
        self.wake(window)
        self.wait_for(lambda: self.server.forbidden_hits >= 1,
                      message="capture was not probed")
        self.wait_for(lambda: self.job(job_id)["url"].endswith("movie.mp4"),
                      message="job must stay untouched")
        self.assertTrue(self.visible("MyDMNativeRefreshWaiting"),
                        "wait must continue")
        self.close_app(proc, window)

    def test_second_wait_is_refused(self):
        job_id, _, _ = self.prepare_job(done=0)
        proc, window = self.launch(answer="no", select_id=job_id)
        first = self.start_wait(window)
        self.user32.lib.PostMessageW(window, WM_COMMAND, ID_REFRESH_ADDRESS, 0)
        time.sleep(.5)
        second = self.visible("MyDMNativeRefreshWaiting")
        self.assertEqual(first, second, "a second wait window was created")
        status = self.user32.find_child(window, 108)
        self.assertIn("Already waiting for a new link",
                      self.user32.text(status))
        self.close_app(proc, window)

    def test_swap_journal_finishes_an_interrupted_restart(self):
        job_id, _, partial = self.prepare_job()
        mirror = f"http://127.0.0.1:{self.server.server_port}/mirror/movie.mp4"
        replacement_path = self.downloads / "replacement.mp4"
        with closing(sqlite3.connect(self.db)) as conn:
            new_id = conn.execute(
                "INSERT INTO native_jobs(url,filename,path,status,source_url,"
                "origin,size,queue_position) VALUES(?,?,?,'paused',?,"
                "'captured',?,1)",
                (mirror, "replacement.mp4", str(replacement_path),
                 self.page_url(), len(BODY))).lastrowid
            for key, value in (("refresh_swap_old", str(job_id)),
                               ("refresh_swap_new", str(new_id)),
                               ("refresh_swap_phase", "1")):
                conn.execute("INSERT OR REPLACE INTO native_settings(key,value) "
                             "VALUES(?,?)", (key, value))
            conn.commit()
        proc, window = self.launch()
        self.start_queue(window)
        self.wait_for(lambda: self.job(job_id) is None,
                      message="journal did not delete the old job")
        self.assertFalse(partial.exists(), "old partial survived recovery")
        self.wait_for(lambda: self.job(new_id)["status"] == "completed",
                      message="replacement did not complete")
        with closing(sqlite3.connect(self.db)) as conn:
            self.assertEqual(conn.execute(
                "SELECT COUNT(*) FROM native_jobs").fetchone()[0], 1)
            self.assertEqual(conn.execute(
                "SELECT value FROM native_settings WHERE key='refresh_swap_old'"
            ).fetchone()[0], "")
        self.close_app(proc, window)

    def test_swap_journal_drops_when_no_replacement_was_committed(self):
        job_id, _, _ = self.prepare_job(done=0)
        with closing(sqlite3.connect(self.db)) as conn:
            for key, value in (("refresh_swap_old", str(job_id)),
                               ("refresh_swap_new", "9999"),
                               ("refresh_swap_phase", "0")):
                conn.execute("INSERT OR REPLACE INTO native_settings(key,value) "
                             "VALUES(?,?)", (key, value))
            conn.commit()
        proc, window = self.launch()
        self.wait_for(lambda: self.setting("refresh_swap_old") == "",
                      message="journal was not dropped")
        self.assertIsNotNone(self.job(job_id), "old job must survive")
        self.close_app(proc, window)

    def test_wait_token_released_on_stop_and_job_delete(self):
        job_id, _, _ = self.prepare_job(done=0)
        proc, window = self.launch(select_id=job_id)
        waiting = self.start_wait(window)
        self.user32.lib.PostMessageW(waiting, WM_COMMAND, 902, 0)
        self.wait_for(
            lambda: not self.visible("MyDMNativeRefreshWaiting"),
            message="Stop waiting did not release the token")
        # The token is really gone: a new wait can start.
        self.start_wait(window)
        with closing(sqlite3.connect(self.db)) as conn:
            conn.execute("DELETE FROM native_jobs WHERE id=?", (job_id,))
            conn.commit()
        self.wake(window)
        self.wait_for(
            lambda: not self.visible("MyDMNativeRefreshWaiting"),
            message="deleting the job did not end the wait")
        self.close_app(proc, window)

    def setting(self, key):
        with closing(sqlite3.connect(self.db)) as conn:
            row = conn.execute("SELECT value FROM native_settings WHERE key=?",
                               (key,)).fetchone()
            return row[0] if row else ""

    def rows(self):
        with closing(sqlite3.connect(self.db)) as conn:
            conn.row_factory = sqlite3.Row
            return conn.execute("SELECT * FROM native_jobs").fetchall()


if __name__ == "__main__":
    unittest.main()
