"""Phase 3 queue behaviour tests: stopped defaults, self-stop, retries, silent queue/scheduled runs."""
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
MAIN = (ROOT / "native" / "main.cpp").read_text(encoding="utf-8", errors="replace")
EXE = pathlib.Path(os.environ.get("MYDM_NATIVE_TEST_EXE", "missing-native-test-exe"))
DATA = b"phase3 queue body\n" * 4096


class _Handler(BaseHTTPRequestHandler):
    requests = []
    gate = None

    def do_GET(self):
        type(self).requests.append((self.path, self.headers.get("Range", "")))
        if self.path.startswith("/bad"):
            self.send_response(503)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path.startswith("/missing"):
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path.startswith("/forbidden"):
            self.send_response(403)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path.startswith("/ignore"):
            self.send_response(200)
            self.send_header("Content-Length", str(len(DATA)))
            self.send_header("ETag", '"phase3-v1"')
            self.end_headers()
            try:
                self.wfile.write(DATA)
            except (BrokenPipeError, ConnectionResetError):
                pass
            return
        match = re.fullmatch(r"bytes=(\d+)-(\d*)", self.headers.get("Range", ""))
        start, end = 0, len(DATA) - 1
        if match:
            start = int(match.group(1))
            end = int(match.group(2)) if match.group(2) else end
            end = min(end, len(DATA) - 1)
        length = end - start + 1
        try:
            if match and length <= 16:
                self._send(206, start, end, length)
                self.wfile.write(DATA[start:end + 1])
                return
            self._send(206 if match else 200, start, end, length)
            if self.path.startswith("/gate"):
                gate = type(self).gate
                if gate is not None:
                    gate.wait(20)
            self.wfile.write(DATA[start:end + 1])
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _send(self, status, start, end, length):
        self.send_response(status)
        self.send_header("Content-Length", str(length))
        self.send_header("ETag", '"phase3-v1"')
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(DATA)}")
        self.end_headers()

    def log_message(self, *_args):
        pass


class User32:
    def __init__(self):
        self.lib = ctypes.WinDLL("user32", use_last_error=True)
        self.lib.FindWindowExW.argtypes = (wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR)
        self.lib.FindWindowExW.restype = wintypes.HWND
        self.lib.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
        self.lib.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        self.lib.SendMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        self.lib.SendMessageW.restype = wintypes.LPARAM
        self.lib.GetDlgItem.argtypes = (wintypes.HWND, ctypes.c_int)
        self.lib.GetDlgItem.restype = wintypes.HWND
        self.lib.IsWindowVisible.argtypes = (wintypes.HWND,)
        self.lib.IsWindowVisible.restype = wintypes.BOOL
        self.lib.IsWindow.argtypes = (wintypes.HWND,)
        self.lib.IsWindow.restype = wintypes.BOOL
        self.lib.EnumWindows.argtypes = (ctypes.c_void_p, wintypes.LPARAM)
        self.lib.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
        self.lib.EnumDisplayMonitors.argtypes = (wintypes.HDC, ctypes.c_void_p, ctypes.c_void_p, wintypes.LPARAM)
        self.lib.GetMonitorInfoW.argtypes = (wintypes.HANDLE, ctypes.c_void_p)
        self.lib.GetMonitorInfoW.restype = wintypes.BOOL

    def second_work(self):
        class MI(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                        ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]
        areas = []
        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HANDLE, wintypes.HDC,
                            ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)
        def each(mon, _dc, _r, _d):
            info = MI(); info.cbSize = ctypes.sizeof(info)
            if self.lib.GetMonitorInfoW(mon, ctypes.byref(info)):
                areas.append(info.rcWork)
            return True
        self.lib.EnumDisplayMonitors(None, None, each, 0)
        if len(areas) > 1:
            return areas[1]
        return areas[0] if areas else wintypes.RECT(0, 0, 1024, 768)

    def find_main(self, pid, timeout=8):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            found = []
            @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
            def each(hwnd, _):
                p = wintypes.DWORD()
                self.lib.GetWindowThreadProcessId(hwnd, ctypes.byref(p))
                if p.value != pid:
                    return True
                name = ctypes.create_unicode_buffer(128)
                self.lib.GetClassNameW(hwnd, name, 128)
                if name.value == "MyDMNativePreview":
                    found.append(hwnd)
                    return False
                return True
            self.lib.EnumWindows(each, 0)
            if found:
                return found[0]
            time.sleep(.05)
        return None

    def visible_windows(self, pid):
        found = []
        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def each(hwnd, _):
            p = wintypes.DWORD()
            self.lib.GetWindowThreadProcessId(hwnd, ctypes.byref(p))
            if p.value == pid and self.lib.IsWindowVisible(hwnd):
                name = ctypes.create_unicode_buffer(128)
                self.lib.GetClassNameW(hwnd, name, 128)
                found.append(name.value)
            return True
        self.lib.EnumWindows(each, 0)
        return found

    def find_class(self, pid, class_name, timeout=6):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            found = []
            @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
            def each(hwnd, _):
                p = wintypes.DWORD()
                self.lib.GetWindowThreadProcessId(hwnd, ctypes.byref(p))
                if p.value != pid:
                    return True
                name = ctypes.create_unicode_buffer(128)
                self.lib.GetClassNameW(hwnd, name, 128)
                if name.value == class_name and self.lib.IsWindowVisible(hwnd):
                    found.append(hwnd)
                    return False
                return True
            self.lib.EnumWindows(each, 0)
            if found:
                return found[0]
            time.sleep(.05)
        return None


class SourceInvariantTests(unittest.TestCase):
    def test_queue_ddl_and_migration_stopped_once(self):
        self.assertIn('"running INTEGER NOT NULL DEFAULT 0,"', MAIN)
        self.assertIn('"max_retries INTEGER NOT NULL DEFAULT 10,"', MAIN)
        self.assertIn('"limit_retries INTEGER NOT NULL DEFAULT 1,"', MAIN)
        self.assertIn("queues_stopped_default_v1", MAIN)
        self.assertIn("bool stop_queues_on_startup()", MAIN)
        self.assertIn("native.stop_queues_on_startup();", MAIN)
        # The new default gate opens only for an actual schedule.
        body = MAIN[MAIN.index("native.stop_queues_on_startup();"):]
        body = body[:body.index("advance_queue(&app)")]
        self.assertIn('info.schedule != L"{}"', body)
        self.assertNotIn("info.running", body)

    def test_retry_limit_and_direct_exclusion(self):
        save = MAIN[MAIN.index("bool save_queue("):]
        save = save[:save.index("bool set_queue_schedule(")]
        self.assertIn("limit_retries", save)
        self.assertIn("clamp_queue_retries(max_retries)", save)
        manual = MAIN[MAIN.index("bool apply_manual_queue_state("):]
        manual = manual[:manual.index("bool record_retry(")]
        self.assertIn("AND direct=0 AND status IN ('downloading','probing')", manual)
        self.assertIn("AND direct=0 AND status='queued'", manual)
        self.assertIn("requeue_exhausted_errors(name)", manual)
        requeue = MAIN[MAIN.index("bool requeue_exhausted_errors("):]
        requeue = requeue[:requeue.index("bool apply_schedule_start(")]
        self.assertIn("error_code NOT IN ('NEEDS_REFRESH','AUTH_REQUIRED')", requeue)
        self.assertIn("retry_count=0", requeue)
        self.assertIn("limit_retries", requeue)

    def test_download_retry_policy_and_disk_stop(self):
        download = MAIN[MAIN.index("void download(App* app"):]
        download = download[:download.index("bool App::start(")]
        for code in ('row.error_code == L"HTTP_RETRYABLE"',
                     'row.error_code == L"SERVER_BUSY"',
                     'row.error_code == L"ERROR"'):
            self.assertIn(code, download)
        self.assertIn("limit_retries ? (max_retries > 0 && row.retry_count < max_retries)",
                      download)
        self.assertIn("(row.error_code == L\"DISK\" || row.error_code == L\"IO\")",
                      download)
        self.assertIn("apply_manual_queue_state(row.queue, false, pause_ids)",
                      download)

    def test_queue_self_stop_in_completion_transaction(self):
        update = MAIN[MAIN.index("bool update(long long id"):]
        update = update[:update.index("bool fail(long long id")]
        self.assertIn("queue_remaining_count(prior_queue, id) == 0", update)
        self.assertIn("UPDATE native_queues SET running=0,schedule_auto_running=0", update)
        self.assertIn('if (queue_has_completion_action(prior_queue))', update)
        self.assertIn('set_setting("queue_drain_candidate", prior_queue)', update)
        remaining = MAIN[MAIN.index("long long queue_remaining_count("):]
        remaining = remaining[:remaining.index("bool queue_has_completion_action(")]
        self.assertIn("status!='completed'", remaining)
        # Removal never updates queue running state.
        finish = MAIN[MAIN.index("void finish_download_removals("):]
        finish = finish[:finish.index("void exit_application(")]
        self.assertNotIn("native_queues SET running", finish)
        self.assertNotIn("apply_manual_queue_state", finish)

    def test_assign_queue_is_transactional_and_unpauses_into_running_target(self):
        assign = MAIN[MAIN.index("bool assign_queue("):]
        assign = assign[:assign.index("bool request_start(")]
        self.assertIn('BEGIN IMMEDIATE', assign)
        self.assertIn("manual_stopped", assign)
        self.assertIn("status='queued'", assign)
        self.assertIn("pause_reason=''", assign)
        self.assertIn("direct=0", assign)
        self.assertIn('exec("COMMIT")', assign)
        self.assertIn('exec("ROLLBACK")', assign)
        delete = MAIN[MAIN.index("bool delete_queue("):]
        delete = delete[:delete.index("bool reorder_jobs(")]
        self.assertIn("manual_stopped", delete)
        self.assertIn("status='queued'", delete)
        self.assertIn("queue_position", delete)
        sidebar = MAIN[MAIN.index("if (LOWORD(wparam) == ID_SIDEBAR_REMOVE_QUEUE)"):]
        sidebar = sidebar[:sidebar.index("if (LOWORD(wparam) == ID_SIDEBAR_OPEN_PROJECT)")]
        self.assertIn("advance_queue(app);", sidebar)
        self.assertIn("delete_queue_from_ui", sidebar)

    def test_terminal_failure_arms_queue_completion_after_retry_decision(self):
        download = MAIN[MAIN.index("void download(App* app"):]
        download = download[:download.index("bool App::start(")]
        retry_at = download.index("db.record_retry(")
        self.assertIn("arm_queue_completion(row.id)", download)
        self.assertGreater(download.index("arm_queue_completion(row.id)"),
                           retry_at)
        self.assertNotIn("queue_drain_candidate", download)
        finish = MAIN[MAIN.index("void run_pending_completion_action("):]
        self.assertIn("queue_active_count", finish)
        # Removal never arms a completion marker; pause paths never do either.
        finish_removal = MAIN[MAIN.index("void finish_download_removals("):]
        finish_removal = finish_removal[:finish_removal.index("void exit_application(")]
        self.assertNotIn("queue_drain_candidate", finish_removal)
        self.assertNotIn("arm_queue_completion", finish_removal)

    def test_silent_origins_balloon_and_progress(self):
        self.assertIn("run_origin TEXT NOT NULL DEFAULT ''", MAIN)
        self.assertIn("direct INTEGER NOT NULL DEFAULT 0", MAIN)
        self.assertIn("bool set_run_origin(long long id", MAIN)
        self.assertIn("bool clear_run_origin(long long id", MAIN)
        self.assertIn("void show_tray_balloon(App* app", MAIN)
        self.assertIn('show_tray_balloon(app, L"Queue \\"" + name + L"\\" started")', MAIN)
        progress = MAIN[MAIN.index("void refresh_progress("):]
        progress = progress[:progress.index("bool start(long long id")]
        self.assertIn('row.run_origin == L"scheduled"', progress)
        self.assertIn("if (silent_run) {", progress)
        self.assertNotIn("show_download_error(this, row);", progress)
        completions = MAIN[MAIN.index("void App::check_completions("):]
        completions = completions[:completions.index("void App::schedule_completion_action(")]
        self.assertIn("silent_run", completions)
        self.assertIn("if (show && !silent_run) show_completion(this, row);", completions)
        self.assertIn("sounds_db.clear_run_origin(row.id);", completions)
        show = MAIN[MAIN.index("void show_download_error(App* app"):]
        show = show[:show.index("// S10b: drag-out")]
        self.assertIn('row.run_origin == L"scheduled"', show)
        # Add URL/batch never open the queue gate.
        batch = MAIN[MAIN.index("int add_batch_items("):]
        batch = batch[:batch.index("void open_batch_dialog(")]
        self.assertNotIn("app->queue_running = true", batch)
        self.assertIn("manual_start_job(app, id)", batch)


@unittest.skipUnless(os.name == "nt" and EXE.is_file(),
                     "set MYDM_NATIVE_TEST_EXE to an isolated build")
class Phase3ExecutableTests(unittest.TestCase):
    def setUp(self):
        isolated = pathlib.Path(tempfile.gettempdir()) / "opencode"
        self.temp = tempfile.TemporaryDirectory(
            prefix="mydm-phase3-", dir=str(isolated) if isolated.is_dir() else None)
        self.addCleanup(self.temp.cleanup)
        self.root = pathlib.Path(self.temp.name)
        self.env = os.environ.copy()
        for key in ("APPDATA", "LOCALAPPDATA", "USERPROFILE"):
            folder = self.root / key
            folder.mkdir()
            self.env[key] = str(folder)
        self.env["MYDM_NATIVE_ALLOW_PRIVATE_HOSTS"] = "1"
        self.tray_log = self.root / "tray.log"
        self.env["MYDM_NATIVE_TRAY_LOG"] = str(self.tray_log)
        self.db = self.root / "LOCALAPPDATA" / "MyDM" / "native-preview.sqlite3"
        self.db.parent.mkdir()
        self.downloads = self.root / "USERPROFILE" / "Downloads"
        self.downloads.mkdir()
        self.assertEqual(self.run_exe("--recover", self.db).returncode, 0)
        self.u = User32()
        work = self.u.second_work()
        width = min(900, work.right - work.left)
        height = min(650, work.bottom - work.top)
        x = work.left + max(0, (work.right - work.left - width) // 2)
        y = work.top + max(0, (work.bottom - work.top - height) // 2)
        self.execute("INSERT OR REPLACE INTO native_settings(key,value) "
                     "VALUES('window_rect',?)", (f"{x},{y},{width},{height},0",))
        _Handler.requests = []
        _Handler.gate = None
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.process = None
        self.window_handle = None

    def tearDown(self):
        self.stop_app()

    def run_exe(self, *args):
        return subprocess.run([str(EXE), *map(str, args)], env=self.env,
                              capture_output=True, timeout=60)

    def execute(self, sql, params=()):
        with closing(sqlite3.connect(self.db, timeout=10)) as conn:
            conn.execute(sql, params)
            conn.commit()

    def query(self, sql, params=()):
        with closing(sqlite3.connect(self.db, timeout=10)) as conn:
            return conn.execute(sql, params).fetchall()

    def url(self, name):
        return f"http://127.0.0.1:{self.server.server_port}/{name}"

    def add_job(self, name, target=None, queue="Default", status="queued",
                url_name=None):
        target = target or (self.downloads / name)
        with closing(sqlite3.connect(self.db, timeout=10)) as conn:
            cursor = conn.execute(
                "INSERT INTO native_jobs(url,filename,path,status,origin,queue) "
                "VALUES(?,?,?,?,'manual',?)",
                (self.url(url_name or name), name, str(target), status, queue))
            conn.commit()
            return cursor.lastrowid

    def launch(self, extra_env=None, old="--ui-test"):
        env = self.env.copy()
        if extra_env:
            env.update(extra_env)
        self.process = subprocess.Popen([str(EXE), old], env=env)
        self.addCleanup(self.stop_app)
        self.window_handle = self.u.find_main(self.process.pid)
        self.assertTrue(self.window_handle, "preview window did not appear")
        return self.window_handle

    def stop_app(self):
        p = self.process
        if p is None or p.poll() is not None:
            return
        p.kill()
        p.wait(timeout=15)

    def exit_app(self):
        if self.process and self.process.poll() is None and self.window_handle:
            self.u.lib.PostMessageW(self.window_handle, 0x0111, 132, 0)
            try:
                self.process.wait(timeout=12)
            except subprocess.TimeoutExpired:
                self.stop_app()

    def wait_for(self, predicate, timeout=15):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            value = predicate()
            if value:
                return value
            time.sleep(.05)
        return predicate()

    def tray_lines(self):
        if not self.tray_log.exists():
            return []
        return self.tray_log.read_text(encoding="utf-8", errors="replace").splitlines()

    def job(self, job_id):
        with closing(sqlite3.connect(self.db, timeout=10)) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute("SELECT * FROM native_jobs WHERE id=?", (job_id,)).fetchone()
            return dict(row) if row else {}

    def queue_running(self, name="Default"):
        rows = self.query("SELECT running FROM native_queues WHERE name=?", (name,))
        return rows[0][0] if rows else None

    def test_add_to_any_stopped_queue_waits_for_explicit_start(self):
        # Fresh DB defaults: Default stopped, 10 retries, limited.
        row = self.query("SELECT running,max_retries,limit_retries FROM native_queues "
                         "WHERE name='Default'")[0]
        self.assertEqual(row, (0, 10, 1))
        # Add a URL to stopped non-Default queue Night via the Add URL dialog.
        self.execute("INSERT OR REPLACE INTO native_queues"
                     "(name,max_active,running,manual_stopped) VALUES('Night',2,0,0)")
        target = self.downloads / "night.bin"
        self.launch(old="--ui-dialog-test")
        self.u.lib.PostMessageW(self.window_handle, 0x0111, 102, 0)  # Add URL
        dialog = self.u.find_class(self.process.pid, "MyDMNativeAddLink")
        self.assertTrue(dialog, "Add URL dialog did not open")
        url_edit = self.u.lib.GetDlgItem(dialog, 601)
        name_edit = self.u.lib.GetDlgItem(dialog, 602)
        queue_combo = self.u.lib.GetDlgItem(dialog, 611)
        # Queue list is sorted by name: Default index 0, Night index 1.
        self.u.lib.SendMessageW(queue_combo, 0x014E, 1, 0)  # CB_SETCURSEL
        text = ctypes.create_unicode_buffer(self.url("night.bin"))
        self.u.lib.SendMessageW(url_edit, 0x000C, 0, ctypes.addressof(text))
        self.assertTrue(self.wait_for(
            lambda: self._edit_text(name_edit) == "night.bin", 12))
        self.u.lib.PostMessageW(dialog, 0x0111, 605, 0)  # Add
        self.assertTrue(self.wait_for(
            lambda: self.query("SELECT id,queue,status FROM native_jobs "
                               "WHERE filename='night.bin'") and
            self.query("SELECT queue,status FROM native_jobs "
                       "WHERE filename='night.bin'") == [("Night", "queued")], 10))
        added = self.query("SELECT id,queue,status FROM native_jobs "
                           "WHERE filename='night.bin'")[0]
        self.assertEqual((added[1], added[2]), ("Night", "queued"))
        _Handler.requests.clear()  # ignore the Add URL preview probe itself
        time.sleep(1.5)
        self.assertEqual(_Handler.requests, [])
        self.assertEqual(self.queue_running("Night"), 0)
        self.assertEqual(self.job(added[0])["status"], "queued")
        self.exit_app()

        # Restart: a persisted running=0/stopped queue still starts nothing.
        self.execute("UPDATE native_queues SET running=1 WHERE name='Night'")
        self.launch()
        time.sleep(1.5)
        self.assertEqual(_Handler.requests, [])
        self.assertEqual(self.job(added[0])["status"], "queued")
        self.assertEqual(self.queue_running("Night"), 0)
        # Explicit Start Queue for Night (sorted names: Default 140, Night 141).
        self.u.lib.PostMessageW(self.window_handle, 0x0111, 141, 0)
        self.assertTrue(self.wait_for(
            lambda: self.job(added[0]).get("status") == "completed", 25))
        self.assertTrue(target.exists())
        self.assertEqual(read_shared(target), DATA)
        self.assertTrue(self.wait_for(lambda: self.queue_running("Night") == 0, 5))
        self.exit_app()

        # Adding to Default must also not start anything while it is stopped.
        self.tray_log.write_text("", encoding="utf-8")
        _Handler.requests = []
        direct_target = self.downloads / "direct.bin"
        self.launch(extra_env={"MYDM_NATIVE_UI_TEST_URL": self.url("direct.bin")})
        self.assertTrue(self.wait_for(
            lambda: self.query("SELECT status FROM native_jobs "
                               "WHERE filename='direct.bin'") == [("queued",)], 10),
            "direct add row missing or not queued")
        added = self.query("SELECT id,status FROM native_jobs "
                           "WHERE filename='direct.bin'")
        self.assertEqual(added[0][1], "queued")
        _Handler.requests.clear()
        time.sleep(1.5)
        self.assertEqual(_Handler.requests, [])
        self.assertEqual(self.queue_running("Default"), 0)
        self.assertEqual(self.job(added[0][0])["status"], "queued")
        self.assertFalse(direct_target.exists())
        # Explicit Start Queue starts the queued Default member.
        self.u.lib.PostMessageW(self.window_handle, 0x0111, 140, 0)
        self.assertTrue(self.wait_for(
            lambda: self.job(added[0][0]).get("status") == "completed", 25))
        self.assertEqual(read_shared(direct_target), DATA)
        self.assertTrue(self.wait_for(lambda: self.queue_running("Default") == 0, 5))
        self.exit_app()

    def list_count(self):
        listing = self.u.lib.GetDlgItem(self.window_handle, 103)
        if not listing:
            return 0  # window found during WM_CREATE before children exist
        return self.u.lib.SendMessageW(listing, 0x1004, 0, 0)

    def select_indices(self, indices):
        listing = self.u.lib.GetDlgItem(self.window_handle, 103)
        self.assertTrue(listing, "download list missing")

        class LVITEM(ctypes.Structure):
            _fields_ = [
                ("mask", wintypes.UINT),
                ("iItem", ctypes.c_int),
                ("iSubItem", ctypes.c_int),
                ("state", wintypes.UINT),
                ("stateMask", wintypes.UINT),
                ("pszText", wintypes.LPWSTR),
                ("cchTextMax", ctypes.c_int),
                ("iImage", ctypes.c_int),
                ("lParam", wintypes.LPARAM),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.VirtualAllocEx.restype = ctypes.c_void_p
        kernel32.VirtualAllocEx.argtypes = (wintypes.HANDLE, ctypes.c_void_p,
                                            ctypes.c_size_t, wintypes.DWORD,
                                            wintypes.DWORD)
        kernel32.WriteProcessMemory.argtypes = (wintypes.HANDLE, ctypes.c_void_p,
                                                ctypes.c_void_p, ctypes.c_size_t,
                                                ctypes.POINTER(ctypes.c_size_t))
        kernel32.VirtualFreeEx.argtypes = (wintypes.HANDLE, ctypes.c_void_p,
                                           ctypes.c_size_t, wintypes.DWORD)
        process = kernel32.OpenProcess(0x0008 | 0x0010 | 0x0020, False,
                                       self.process.pid)
        self.assertTrue(process, "could not open preview process")
        item = LVITEM()
        item.mask = 0x0002  # LVIF_STATE
        remote = kernel32.VirtualAllocEx(process, None, ctypes.sizeof(item),
                                         0x3000, 0x04)
        self.assertTrue(remote, "could not allocate remote LVITEM")
        self.addCleanup(kernel32.CloseHandle, process)
        self.addCleanup(kernel32.VirtualFreeEx, process, remote, 0, 0x8000)
        def set_state(index, state):
            item.iItem = index
            item.state = state
            item.stateMask = 0x0003  # LVIS_FOCUSED | LVIS_SELECTED
            written = ctypes.c_size_t()
            self.assertTrue(kernel32.WriteProcessMemory(
                process, remote, ctypes.byref(item), ctypes.sizeof(item),
                ctypes.byref(written)))
            # LVM_SETITEMSTATE takes the item index in wParam; the LVITEM
            # pointer in lParam carries the state/stateMask.
            self.u.lib.SendMessageW(listing, 0x102B, index, remote)
        for index in range(self.list_count()):
            set_state(index, 0)
        for index in indices:
            set_state(index, 0x0003)
        selected = self.u.lib.SendMessageW(listing, 0x1032, 0, 0)
        self.assertEqual(selected, len(indices), "selection count mismatch")

    def _edit_text(self, hwnd):
        n = self.u.lib.SendMessageW(hwnd, 0x000E, 0, 0)  # WM_GETTEXTLENGTH
        buf = ctypes.create_unicode_buffer(n + 1)
        self.u.lib.SendMessageW(hwnd, 0x000D, n + 1, ctypes.addressof(buf))
        return buf.value

    def test_removing_remaining_jobs_does_not_stop_queue_but_last_completion_does(self):
        _Handler.gate = threading.Event()
        self.execute("INSERT OR REPLACE INTO native_queues"
                     "(name,max_active,running,manual_stopped) VALUES('Default',1,0,0)")
        first = self.add_job("gate-a.bin", url_name="gate-a.bin")
        second = self.add_job("gate-b.bin", url_name="gate-b.bin")
        self.launch()
        self.u.lib.PostMessageW(self.window_handle, 0x0111, 113, 0)
        self.assertTrue(self.wait_for(
            lambda: self.job(first).get("status") == "downloading", 20))
        self.assertTrue(self.wait_for(
            lambda: any(r[0].startswith("/gate-a.bin") and not r[1] or
                        r[0].startswith("/gate-a.bin") for r in _Handler.requests), 2))
        # Removing the remaining queued job never stops the running queue.
        self.execute("DELETE FROM native_jobs WHERE id=?", (second,))
        time.sleep(.5)
        self.assertEqual(self.queue_running("Default"), 1)
        _Handler.gate.set()
        self.assertTrue(self.wait_for(
            lambda: self.job(first).get("status") == "completed", 20))
        self.assertTrue(self.wait_for(lambda: self.queue_running("Default") == 0, 5))
        self.exit_app()

    def test_every_non_completed_state_counts_as_left_for_self_stop(self):
        cases = [
            ("paused", "status='paused',error_code='',error_message='',retry_count=0"),
            ("failed", "status='error',error_code='HTTP_FATAL',"
                       "error_message='failed',retry_count=0"),
            ("retries-used-up", "status='error',error_code='HTTP_RETRYABLE',"
                               "error_message='HTTP 503',retry_count=3"),
            ("needs-refresh", "status='error',error_code='NEEDS_REFRESH',"
                             "error_message='HTTP 403',retry_count=0"),
            ("resume-unsupported", "status='error',error_code='RESUME_UNSUPPORTED',"
                                   "error_message='the server cannot resume this download',"
                                   "retry_count=0"),
        ]
        for label, assignment in cases:
            with self.subTest(left_state=label):
                self.stop_app()
                self.execute("DELETE FROM native_jobs")
                self.execute("DELETE FROM native_segments")
                self.execute("INSERT OR REPLACE INTO native_queues"
                             "(name,max_active,running,manual_stopped) "
                             "VALUES('Default',1,0,0)")
                _Handler.gate = threading.Event()
                active = self.add_job("gate-active.bin", url_name="gate-active.bin")
                left = self.add_job("left.bin", url_name="left.bin")
                self.launch()
                self.u.lib.PostMessageW(self.window_handle, 0x0111, 113, 0)
                self.assertTrue(self.wait_for(
                    lambda: self.job(active).get("status") == "downloading", 20),
                    self.job(active))
                self.assertTrue(self.wait_for(
                    lambda: self.job(left).get("status") == "queued", 10),
                    self.job(left))
                self.execute(f"UPDATE native_jobs SET {assignment} WHERE id=?", (left,))
                _Handler.gate.set()
                self.assertTrue(self.wait_for(
                    lambda: self.job(active).get("status") == "completed", 20),
                    self.job(active))
                time.sleep(.3)
                self.assertEqual(self.queue_running("Default"), 1, label)
                expected = "paused" if label == "paused" else "error"
                self.assertEqual(self.job(left)["status"], expected, label)
                self.exit_app()

    def test_completion_action_runs_when_nothing_left_to_try_even_if_queue_runs(self):
        self.execute("INSERT OR REPLACE INTO native_queues"
                     "(name,max_active,running,manual_stopped,schedule_json) "
                     "VALUES('Default',1,0,0,?)",
                     (json.dumps({"enabled": False, "exit_when_done": True}),))
        good = self.add_job("finish.bin", url_name="finish.bin")
        left = self.add_job("left-error.bin", url_name="left-error.bin",
                            status="error")
        self.execute("UPDATE native_jobs SET error_code='NEEDS_REFRESH',"
                     "error_message='HTTP 403',retry_count=0 WHERE id=?", (left,))
        self.launch()
        self.u.lib.PostMessageW(self.window_handle, 0x0111, 113, 0)
        self.assertTrue(self.wait_for(
            lambda: self.job(good).get("status") == "completed", 20),
            self.job(good))
        self.assertTrue(self.wait_for(
            lambda: self.process.poll() is not None, 12),
            "completion action did not fire while queue still running")
        self.assertEqual(self.process.returncode, 0)
        self.process = None
        self.assertEqual(self.queue_running("Default"), 1)
        self.assertEqual(self.job(left)["status"], "error")

    def test_paused_jobs_move_to_running_queue_at_bottom_as_silent_queue_jobs(self):
        _Handler.gate = threading.Event()
        _Handler.requests = []
        self.execute("INSERT OR REPLACE INTO native_queues"
                     "(name,max_active,running,manual_stopped) VALUES('Default',1,0,0)")
        self.execute("INSERT OR REPLACE INTO native_queues"
                     "(name,max_active,running,manual_stopped) VALUES('Night',2,0,0)")
        ahead = self.add_job("ahead.bin", url_name="gate-ahead.bin")
        self.execute("UPDATE native_jobs SET queue_position=5 WHERE id=?", (ahead,))
        first = self.add_job("paused-one.bin", queue="Night", status="paused")
        second = self.add_job("paused-two.bin", queue="Night", status="paused")
        self.execute("UPDATE native_jobs SET queue_position=0,pause_reason='user',"
                     "retry_count=2,next_retry_at=99,resume_override=1,direct=1 "
                     "WHERE id=?", (first,))
        self.execute("UPDATE native_jobs SET queue_position=1,pause_reason='user',"
                     "direct=1 WHERE id=?", (second,))
        self.tray_log.write_text("", encoding="utf-8")
        self.launch()
        self.assertTrue(self.wait_for(lambda: self.list_count() == 3, 8))
        self.u.lib.PostMessageW(self.window_handle, 0x0111, 113, 0)  # Start Default
        self.assertTrue(self.wait_for(
            lambda: self.job(ahead).get("status") == "downloading", 20),
            self.job(ahead))
        self.assertEqual(self.queue_running("Default"), 1)
        # Both paused Night members are selected and moved to running Default.
        self.select_indices([1, 2])
        _Handler.requests.clear()
        self.u.lib.PostMessageW(self.window_handle, 0x0111, 182, 0)  # queue 0 Default
        self.assertTrue(self.wait_for(
            lambda: self.job(first).get("status") == "queued" and
            self.job(second).get("status") == "queued", 10),
            (self.job(first), self.job(second)))
        one, two = self.job(first), self.job(second)
        ahead_position = self.job(ahead)["queue_position"]
        self.assertEqual((one["queue"], one["direct"], one["pause_reason"]),
                         ("Default", 0, ""), one)
        self.assertEqual((two["queue"], two["direct"], two["pause_reason"]),
                         ("Default", 0, ""), two)
        self.assertEqual(one["resume_override"], 0)
        self.assertEqual(one["retry_count"], 0)
        self.assertEqual(one["next_retry_at"], 0)
        self.assertEqual(one["queue_position"], ahead_position + 1, one)
        self.assertEqual(two["queue_position"], ahead_position + 2, two)
        # The gate still holds the one active slot; release it and both run.
        _Handler.gate.set()
        self.assertTrue(self.wait_for(
            lambda: self.job(ahead).get("status") == "completed", 20))
        self.assertTrue(self.wait_for(
            lambda: self.job(first).get("status") == "completed" and
            self.job(second).get("status") == "completed", 30),
            (self.job(first), self.job(second)))
        self.assertTrue((self.downloads / "paused-one.bin").exists())
        self.assertTrue((self.downloads / "paused-two.bin").exists())
        time.sleep(.4)
        self.assertFalse(any(c in ("MyDMNativeDone", "#32770")
                             for c in self.u.visible_windows(self.process.pid)))
        notifications = [l for l in self.tray_lines()
                         if l.startswith(("notify ", "window "))]
        self.assertFalse(any("paused-one.bin" in l or "paused-two.bin" in l
                             for l in notifications), notifications)
        self.exit_app()

    def test_paused_stopped_same_queue_and_error_assignments_stay_put(self):
        self.execute("INSERT OR REPLACE INTO native_queues"
                     "(name,max_active,running,manual_stopped) VALUES('Default',2,0,0)")
        self.execute("INSERT OR REPLACE INTO native_queues"
                     "(name,max_active,running,manual_stopped) VALUES('Night',2,0,0)")
        paused = self.add_job("stopped-target.bin", queue="Night", status="paused")
        error = self.add_job("error-target.bin", queue="Night", status="error")
        self.execute("UPDATE native_jobs SET error_code='NEEDS_REFRESH',"
                     "error_message='HTTP 403',pause_reason='' WHERE id=?", (error,))
        self.launch()
        self.assertTrue(self.wait_for(lambda: self.list_count() == 2, 8))
        self.select_indices([0])
        self.u.lib.PostMessageW(self.window_handle, 0x0111, 113, 0)  # Start Default
        self.assertTrue(self.wait_for(lambda: self.queue_running("Default") == 1, 8))
        _Handler.requests.clear()
        # Paused member assigned to the stopped Night queue stays paused.
        self.u.lib.PostMessageW(self.window_handle, 0x0111, 183, 0)  # queue 1 Night
        time.sleep(.8)
        row = self.job(paused)
        self.assertEqual((row["queue"], row["status"]), ("Night", "paused"), row)
        self.assertEqual(_Handler.requests, [])
        # Error member assigned to running Default stays an error, never starts.
        self.select_indices([1])
        self.u.lib.PostMessageW(self.window_handle, 0x0111, 182, 0)  # Default
        time.sleep(.8)
        row = self.job(error)
        self.assertEqual((row["queue"], row["status"], row["error_code"]),
                         ("Default", "error", "NEEDS_REFRESH"), row)
        self.assertEqual(_Handler.requests, [])
        # Inserting a paused member directly into the already-running Default
        # and reassigning it to Default must not unpause it.
        same = self.add_job("same-queue.bin", queue="Default", status="paused")
        self.execute("UPDATE native_jobs SET pause_reason='user' WHERE id=?", (same,))
        self.u.lib.PostMessageW(self.window_handle, 0x8001, 0, 0)
        self.assertTrue(self.wait_for(lambda: self.list_count() == 3, 8))
        self.select_indices([2])
        self.u.lib.PostMessageW(self.window_handle, 0x0111, 182, 0)  # Default
        time.sleep(.8)
        row = self.job(same)
        self.assertEqual((row["queue"], row["status"], row["pause_reason"]),
                         ("Default", "paused", "user"), row)
        self.assertEqual(_Handler.requests, [])
        self.exit_app()

    def test_remove_from_queue_moves_paused_to_running_default_silently(self):
        self.execute("INSERT OR REPLACE INTO native_queues"
                     "(name,max_active,running,manual_stopped) VALUES('Default',2,0,0)")
        self.execute("INSERT OR REPLACE INTO native_queues"
                     "(name,max_active,running,manual_stopped) VALUES('Night',2,0,0)")
        job = self.add_job("to-default.bin", queue="Night", status="paused")
        target = self.downloads / "to-default.bin"
        self.tray_log.write_text("", encoding="utf-8")
        self.launch()
        self.assertTrue(self.wait_for(lambda: self.list_count() == 1, 8))
        self.select_indices([0])
        self.u.lib.PostMessageW(self.window_handle, 0x0111, 113, 0)  # Start Default
        self.assertTrue(self.wait_for(lambda: self.queue_running("Default") == 1, 8))
        self.u.lib.PostMessageW(self.window_handle, 0x0111, 216, 0)  # Remove from queue
        self.assertTrue(self.wait_for(
            lambda: self.job(job).get("status") == "completed", 25),
            self.job(job))
        row = self.job(job)
        self.assertEqual(row["queue"], "")
        self.assertEqual(row["direct"], 0, row)
        self.assertEqual(read_shared(target), DATA)
        time.sleep(.4)
        self.assertFalse(any(c in ("MyDMNativeDone", "#32770")
                             for c in self.u.visible_windows(self.process.pid)))
        notifications = [l for l in self.tray_lines()
                         if l.startswith(("notify ", "window "))]
        self.assertFalse(any("to-default.bin" in l for l in notifications),
                         notifications)
        self.exit_app()

    def test_new_queue_keeps_selected_paused_job_paused(self):
        self.execute("INSERT OR REPLACE INTO native_queues"
                     "(name,max_active,running,manual_stopped) VALUES('Default',2,0,0)")
        job = self.add_job("new-queue.bin", status="paused")
        self.launch()
        self.assertTrue(self.wait_for(lambda: self.list_count() == 1, 8))
        self.select_indices([0])
        self.u.lib.PostMessageW(self.window_handle, 0x0111, 180, 0)  # New queue
        self.assertTrue(self.wait_for(
            lambda: self.job(job).get("queue") == "Queue 2", 8),
            self.job(job))
        time.sleep(.8)
        row = self.job(job)
        self.assertEqual(row["status"], "paused", row)
        self.assertEqual(self.queue_running("Queue 2"), 0)
        self.assertEqual(_Handler.requests, [])
        self.exit_app()

    def test_queue_completion_action_fires_on_terminal_failure_states(self):
        cases = [
            ("http-fatal", "missing.bin", "error", "HTTP_FATAL", None, 0),
            ("needs-refresh", "forbidden.bin", "error", "NEEDS_REFRESH", None, 0),
            ("retries-used-up", "bad.bin", "error", "HTTP_RETRYABLE", None, 1),
            ("resume-unsupported", "ignore.bin", "error", "RESUME_UNSUPPORTED", "partial", 0),
        ]
        for label, name, final_status, error_code, extra, max_retries in cases:
            with self.subTest(case=label):
                self.stop_app()
                self.execute("DELETE FROM native_jobs")
                self.execute("DELETE FROM native_segments")
                self.execute("DELETE FROM native_settings WHERE key='queue_drain_candidate'")
                self.execute("INSERT OR REPLACE INTO native_queues"
                             "(name,max_active,running,manual_stopped,max_retries,"
                             "limit_retries,schedule_json) VALUES('Default',1,0,0,?,1,?)",
                             (max_retries, json.dumps({"enabled": False,
                                                       "exit_when_done": True})))
                if extra == "partial":
                    target = self.downloads / name
                    partial = pathlib.Path(str(target) + ".part")
                    partial.write_bytes(DATA[:4096])
                    self.execute(
                        "INSERT INTO native_jobs(url,filename,path,status,origin,"
                        "queue,validator,size,done) "
                        "VALUES(?,?,?,'queued','manual','Default',?,?,?)",
                        (self.url("ignore-" + name), name, str(target),
                         '"phase3-v1"', len(DATA), 4096))
                    job = self.query("SELECT id FROM native_jobs WHERE filename=?",
                                     (name,))[0][0]
                else:
                    job = self.add_job(name)
                self.launch()
                self.u.lib.PostMessageW(self.window_handle, 0x0111, 113, 0)  # Start
                if label == "retries-used-up":
                    self.assertTrue(self.wait_for(
                        lambda: self.job(job).get("status") == "queued" and
                        self.job(job).get("retry_count") == 1, 20),
                        self.job(job))
                    self.execute("UPDATE native_jobs SET next_retry_at=0 WHERE id=?",
                                 (job,))
                    self.u.lib.PostMessageW(self.window_handle, 0x8001, 0, 0)
                self.assertTrue(self.wait_for(
                    lambda: self.job(job).get("status") == final_status, 25),
                    self.job(job))
                self.assertEqual(self.job(job).get("error_code"), error_code,
                                 self.job(job))
                self.assertTrue(self.wait_for(
                    lambda: self.process.poll() is not None, 12),
                    f"completion action did not fire for {label}: {self.job(job)}")
                self.assertEqual(self.process.returncode, 0)
                self.process = None
                self.assertEqual(self.queue_running("Default"), 1)
                if extra == "partial":
                    self.assertEqual(partial.read_bytes(), DATA[:4096])

    def test_pausing_or_removing_jobs_never_fires_completion_action(self):
        for label in ("pause", "remove"):
            with self.subTest(action=label):
                self.stop_app()
                self.execute("DELETE FROM native_jobs")
                self.execute("DELETE FROM native_segments")
                self.execute("DELETE FROM native_settings WHERE key='queue_drain_candidate'")
                _Handler.gate = threading.Event()
                self.execute("INSERT OR REPLACE INTO native_queues"
                             "(name,max_active,running,manual_stopped,schedule_json) "
                             "VALUES('Default',1,0,0,?)",
                             (json.dumps({"enabled": False,
                                          "exit_when_done": True}),))
                job = self.add_job(f"gate-{label}.bin",
                                   url_name=f"gate-{label}.bin")
                target = self.downloads / f"gate-{label}.bin"
                self.launch()
                self.assertTrue(self.wait_for(lambda: self.list_count() == 1, 8))
                self.select_indices([0])
                self.u.lib.PostMessageW(self.window_handle, 0x0111, 113, 0)
                self.assertTrue(self.wait_for(
                    lambda: self.job(job).get("status") == "downloading", 20),
                    self.job(job))
                if label == "pause":
                    self.u.lib.PostMessageW(self.window_handle, 0x0111, 105, 0)
                    self.assertTrue(self.wait_for(
                        lambda: self.job(job).get("status") == "paused", 15),
                        self.job(job))
                else:
                    self.u.lib.PostMessageW(self.window_handle, 0x0111, 111, 0)
                    dialog = self.wait_for(lambda: self.u.find_class(
                        self.process.pid, "MyDMNativeRemoveConfirm", 2), 8)
                    self.assertTrue(dialog, "remove confirmation did not appear")
                    button = self.u.lib.GetDlgItem(dialog, 502)
                    self.assertTrue(button, "remove Yes button missing")
                    self.u.lib.PostMessageW(button, 0x00F5, 0, 0)  # BM_CLICK
                    self.assertTrue(self.wait_for(
                        lambda: not self.query("SELECT id FROM native_jobs WHERE id=?",
                                               (job,)), 15),
                        "job was not removed")
                _Handler.gate.set()
                time.sleep(3.0)
                self.assertIsNone(self.process.poll(),
                                  "completion action fired after " + label)
                self.assertFalse(target.exists())
                self.exit_app()

    def test_retry_limit_exhaustion_unlimited_and_start_reset(self):
        self.execute("INSERT OR REPLACE INTO native_queues"
                     "(name,max_active,running,max_retries,limit_retries,manual_stopped) "
                     "VALUES('Default',1,0,3,1,0)")
        job = self.add_job("bad.bin", url_name="bad.bin")
        self.launch()
        self.u.lib.PostMessageW(self.window_handle, 0x0111, 113, 0)
        # Drive the three retries (four total attempts) by making each due retry immediate.
        for expected in (1, 2, 3):
            self.assertTrue(self.wait_for(
                lambda e=expected: self.job(job).get("retry_count") == e and
                self.job(job).get("status") == "queued", 15),
                self.job(job))
            self.execute("UPDATE native_jobs SET next_retry_at=0 WHERE id=?", (job,))
            self.u.lib.PostMessageW(self.window_handle, 0x8001, 0, 0)
        self.assertTrue(self.wait_for(
            lambda: self.job(job).get("status") == "error", 15), self.job(job))
        row = self.job(job)
        self.assertEqual(row["retry_count"], 3)
        self.assertIn("503", row["error_message"])
        # Failed counts as left: queue keeps running, error stays at the bottom,
        # and no error dialog/window opens for a queue-started run.
        # Hand-started queue progress follows the setting, but there is no
        # completion window and no modal error dialog.
        self.assertEqual(self.queue_running("Default"), 1)
        # Wait until the worker has finished its internal connect attempts and
        # the UI has handled the terminal error (origin cleared).
        self.assertTrue(self.wait_for(
            lambda: self.job(job).get("run_origin") == "", 15), self.job(job))
        self.assertTrue(self.wait_for(
            lambda: "MyDMNativeProgressDialog" not in
            self.u.visible_windows(self.process.pid), 5))
        self.assertFalse(any(c in ("MyDMNativeDone", "#32770")
                             for c in self.u.visible_windows(self.process.pid)))
        self.assertFalse(any(line.startswith(("notify bad.bin", "window bad.bin"))
                             for line in self.tray_lines()))
        # Start Queue gives the exhausted-retry job a fresh retry count. The
        # fast 503 can fail again before a poll observes the transient 0, in
        # which case the first retry is recorded as 1 (still below the old 3).
        self.u.lib.PostMessageW(self.window_handle, 0x0111, 113, 0)
        self.assertTrue(self.wait_for(
            lambda: self.job(job).get("status") == "queued" and
            self.job(job).get("retry_count") in (0, 1), 15), self.job(job))
        self.assertLess(self.job(job)["retry_count"], 3)
        # Stop, then untick Limit retries: the same bad job retries past the old 3.
        self.u.lib.PostMessageW(self.window_handle, 0x0111, 114, 0)
        self.assertTrue(self.wait_for(lambda: self.queue_running("Default") == 0, 5))
        self.execute("UPDATE native_queues SET max_retries=0,limit_retries=0 "
                     "WHERE name='Default'")
        self.execute("UPDATE native_jobs SET status='queued',retry_count=0,"
                     "next_retry_at=0 WHERE id=?", (job,))
        self.u.lib.PostMessageW(self.window_handle, 0x0111, 140, 0)
        for expected in (1, 2, 3, 4):
            self.assertTrue(self.wait_for(
                lambda e=expected: self.job(job).get("retry_count") == e and
                self.job(job).get("status") == "queued", 15),
                self.job(job))
            if expected != 4:
                self.execute("UPDATE native_jobs SET next_retry_at=0 WHERE id=?", (job,))
                self.u.lib.PostMessageW(self.window_handle, 0x8001, 0, 0)
        # Unlimited retries keep the queue running until the user stops it.
        self.assertEqual(self.queue_running("Default"), 1)
        self.u.lib.PostMessageW(self.window_handle, 0x0111, 114, 0)
        self.assertTrue(self.wait_for(lambda: self.queue_running("Default") == 0, 5))
        stopped_attempts = self.job(job)["retry_count"]
        time.sleep(1)
        self.assertLessEqual(self.job(job)["retry_count"], stopped_attempts + 1)
        self.exit_app()

    def test_unwritable_partial_stops_the_whole_queue(self):
        self.execute("INSERT OR REPLACE INTO native_queues"
                     "(name,max_active,running,manual_stopped) VALUES('Default',1,0,0)")
        bad_target = self.downloads / "unwritable.bin"
        (self.downloads / "unwritable.bin.part").mkdir()  # CreateFile -> IO error
        first = self.add_job("unwritable.bin")
        second_target = self.downloads / "second.bin"
        second = self.add_job("second.bin", target=second_target)
        self.launch()
        self.u.lib.PostMessageW(self.window_handle, 0x0111, 113, 0)
        self.assertTrue(self.wait_for(
            lambda: self.job(first).get("status") == "error", 20), self.job(first))
        row = self.job(first)
        self.assertIn(row["error_code"], ("IO", "DISK"))
        self.assertTrue(self.wait_for(lambda: self.queue_running("Default") == 0, 5))
        self.assertEqual(self.job(second)["status"], "paused")
        self.assertFalse(second_target.exists())
        self.exit_app()

    def test_scheduled_run_from_tray_is_silent_with_one_balloon(self):
        _Handler.gate = threading.Event()
        target = self.downloads / "scheduled.bin"
        self.execute("INSERT OR REPLACE INTO native_queues"
                     "(name,max_active,running,manual_stopped,schedule_json) "
                     "VALUES('Night',1,0,0,?)",
                     (json.dumps({"enabled": True, "mode": "once",
                                  "start_at": int(time.time()) + 3600}),))
        job = self.add_job("scheduled.bin", target=target, queue="Night",
                           status="paused", url_name="gate-scheduled.bin")
        self.launch()
        # Hide to tray; the scheduled start happens while the main window is hidden.
        self.u.lib.PostMessageW(self.window_handle, 0x0010, 0, 0)  # WM_CLOSE
        self.assertTrue(self.wait_for(
            lambda: not self.u.lib.IsWindowVisible(self.window_handle), 5))
        self.execute("UPDATE native_queues SET schedule_json=? WHERE name='Night'",
                     (json.dumps({"enabled": True, "mode": "once",
                                  "start_at": int(time.time()) - 10}),))
        self.u.lib.PostMessageW(self.window_handle, 0x8001, 0, 0)  # WM_UPDATED
        self.assertTrue(self.wait_for(
            lambda: self.job(job).get("status") == "downloading", 20), self.job(job))
        self.assertEqual(self.job(job).get("run_origin"), "scheduled")
        self.assertEqual([w for w in self.u.visible_windows(self.process.pid)
                          if w != "MyDMNativePreview"], [])
        # One balloon for the queue start, none for files/errors.
        time.sleep(.5)
        notifications = [l for l in self.tray_lines()
                         if l.startswith(("notify ", "window "))]
        self.assertEqual(len([l for l in notifications if "Night" in l]), 1,
                         notifications)
        self.assertFalse(any("scheduled.bin" in l for l in notifications))
        _Handler.gate.set()
        self.assertTrue(self.wait_for(
            lambda: self.job(job).get("status") == "completed", 20))
        self.assertTrue(target.exists())
        time.sleep(.5)
        notifications_after = [l for l in self.tray_lines()
                               if l.startswith(("notify ", "window "))]
        self.assertEqual(len([l for l in notifications_after if "scheduled.bin" in l]), 0)
        self.assertEqual([w for w in self.u.visible_windows(self.process.pid)
                          if w != "MyDMNativePreview"], [])
        self.exit_app()


def read_shared(path):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        try:
            return path.read_bytes()
        except OSError:
            time.sleep(.02)
    return path.read_bytes()


if __name__ == "__main__":
    unittest.main()
