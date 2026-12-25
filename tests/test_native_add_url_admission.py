"""Add URL admission, stale-preview reset and category-aware duplicate tests.

Source invariants always run against native/main.cpp. Executable cases need
MYDM_NATIVE_TEST_EXE pointing at an isolated build and use only temporary
APPDATA/LOCALAPPDATA/USERPROFILE plus a local HTTP server -- never the
installed app, its profile or its live database.

Python references: AddUrlDialog app/main.py:195-329, add_url 2994-3027,
_check_duplicate 2848-2882, core/downloader.py destination_for 2257-2280 and
request_resume/start_requested 1874-1926.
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
PYTHON_MAIN = ROOT / "old-python-build" / "app" / "main.py"
EXE = pathlib.Path(os.environ.get("MYDM_NATIVE_TEST_EXE",
                                 "missing-native-test-exe"))


def read_source():
    return MAIN.read_text(encoding="utf-8", errors="replace")


def find_preview_window(user32, process_id):
    """Find this test's main window even if another preview is already open."""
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


class SourceInvariantTests(unittest.TestCase):
    """The admission/reset contract is visible in the source without a build."""

    @classmethod
    def setUpClass(cls):
        cls.text = read_source()

    def slice(self, start, end):
        begin = self.text.index(start)
        return self.text[begin:self.text.index(end, begin)]

    def test_url_change_invalidates_token_and_stale_auto_name(self):
        reset = self.slice("void reset_link_preview",
                           "void schedule_link_probe")
        # Python _schedule_preview bumps _preview_token and resets the label
        # (app/main.py:251-255); the native token lives on the shared probe.
        self.assertIn("next_probe_generation()", reset)
        self.assertIn("state->probe->generation = stale", reset)
        self.assertIn("state->generation = stale", reset)
        self.assertIn("state->working = false", reset)
        self.assertIn(r'L"Size: \u2014"', reset)
        # An auto-filled name is cleared; a user-edited name is preserved.
        self.assertIn("current == state->auto_name", reset)
        self.assertIn("state->auto_name.clear()", reset)

    def test_add_url_resolves_category_before_duplicate_check(self):
        submit = self.slice("void submit_link(",
                            "LRESULT CALLBACK add_link_proc")
        self.assertIn(
            "manual_destination(state->app, name, url, row.size, destination)",
            submit)
        self.assertLess(submit.index("manual_destination("),
                        submit.index("resolve_manual_add_output("))
        self.assertNotIn("state->app->folder", submit)
        helper = self.slice("bool path_under_root",
                            "std::wstring route_output")
        # destination_for parity: category rules, commonpath containment,
        # checked makedirs (a file at the target is not a directory).
        self.assertIn("destination_subfolder(store, row)", helper)
        self.assertIn("category_named_folder(store, row.category)", helper)
        self.assertIn("GetFullPathNameW", helper)
        self.assertIn("path.starts_with(base)", helper)
        self.assertIn("path[base.size()] == L'\\\\'", helper)
        self.assertIn("SHCreateDirectoryExW", helper)
        self.assertIn(
            "created != ERROR_SUCCESS && created != ERROR_ALREADY_EXISTS",
            helper)
        self.assertIn("attributes & FILE_ATTRIBUTE_DIRECTORY", helper)
        self.assertNotIn("ERROR_FILE_EXISTS",
                         helper.split("bool manual_destination")[1])

    def test_route_output_reroutes_only_from_the_base_dir(self):
        route = self.slice("std::wstring route_output",
                           "bool host_pattern_match")
        # Root-relative, never a suffix match: a download root named Video
        # still routes into <root>\Video.
        self.assertIn(
            "path_under_root(app->folder, folder, nullptr, &relative)", route)
        self.assertIn("if (!relative.empty()) return folder;", route)
        # Empty root (CLI resume): skip only when the parent already is the
        # category destination; the root-relative branch above is unchanged.
        self.assertIn("if (app->folder.empty())", route)
        self.assertIn("folder_is_category_destination(folder, sub)", route)
        self.assertNotIn("ends_with", route)
        # Never number the job's own just-moved file.
        self.assertIn("folded(candidate) == folded(row.path)", route)
        # Absolute category folders cannot escape the root either.
        self.assertIn(
            "path_under_root(app->folder, target_folder, &resolved)", route)

    def test_cli_resume_applies_persisted_row_speed_limit(self):
        resume = self.slice('wcscmp(argv[1], L"--resume")',
                            'wcscmp(argv[1], L"--clear-completed")')
        self.assertIn("probe.limiter.set_job(id, row.speed_limit)", resume)
        # The row's parent is never fabricated as a download root.
        self.assertNotIn("probe.folder = row.path.substr", resume)

    def test_add_url_only_queues_member_without_starting(self):
        submit = self.slice("void submit_link(",
                            "LRESULT CALLBACK add_link_proc")
        main_add = self.slice("void add_from_input(",
                              "constexpr int ID_LINK_URL")
        for body in (submit, main_add):
            self.assertIn('store.update(id, "queued", 0, 0)', body)
            self.assertNotIn("store.request_start(id)", body)
            self.assertNotIn("manual_start_job(app, id)", body)
            self.assertNotIn("app->start(", body)
            # Adding to any queue, including Default, never opens the queue
            # gate or takes a one-job override.
            self.assertNotIn("resume_override", body)
            self.assertNotIn("advance_queue(app)", body)
            self.assertNotIn("apply_manual_queue_state", body)
            self.assertNotIn("save_queue", body)
            self.assertNotIn("app->queue_running = true", body)
        self.assertIn("row.direct = false;", submit)
        self.assertIn("row.direct = false;", main_add)

    def test_direct_start_entries_use_manual_launch_and_only_queue_uses_start(self):
        entries = {
            "add_url": self.slice("void submit_link(",
                                  "LRESULT CALLBACK add_link_proc"),
            "main_add": self.slice("void add_from_input(",
                                   "constexpr int ID_LINK_URL"),
            "progress_start": self.slice(
                "void progress_toggle_pause(void* ctx, "
                "const std::string& task_id) {",
                "void progress_cancel"),
            "resume": self.slice("if (LOWORD(wparam) == ID_RESUME)",
                                 "if (LOWORD(wparam) == ID_OPEN)"),
            "redownload": self.slice(
                "if (LOWORD(wparam) == ID_REDOWLOAD)",
                "if (LOWORD(wparam) == ID_REFRESH_ADDRESS)"),
            "file_info_start": self.slice(
                "callbacks.on_start =", "callbacks.on_later ="),
        }
        # Adding paths only queue; they never start.
        for label in ("add_url", "main_add"):
            with self.subTest(entry=label):
                self.assertNotIn("request_start(", entries[label])
                self.assertNotIn("manual_start_job(app", entries[label])
        # Explicit job-level direct starts are allowed and launch manually.
        for label in ("progress_start", "resume", "redownload",
                      "file_info_start"):
            with self.subTest(entry=label):
                self.assertIn("request_start(", entries[label])
        # advance_queue is the only place queue/scheduler capacity is checked
        # and the only place allowed to call the queue-mode worker launch.
        advance = self.slice("void advance_queue(App* app)",
                             "// Python _start_queue_named")
        self.assertEqual(self.text.count("app->start("), 3)
        outside = self.text.replace(advance, "")
        self.assertNotIn("app->start(", outside)
        # Explicit direct starts launch manually, bypassing limits and not
        # taking a queue slot. File Info starts from the dialog's result.
        for label in ("progress_start", "resume", "redownload"):
            self.assertIn("manual_start_job(app", entries[label])
        start_at = self.text.index("bool applied_start = false;")
        file_info = self.text[
            start_at:self.text.index("return outcome;", start_at)]
        self.assertIn("manual_start_job(app, applied_start_id)", file_info)

    def test_manual_launch_bypasses_limits_and_does_not_occupy_slots(self):
        queue_start = self.slice(
            "bool App::start(long long id, const std::wstring& origin)",
            "bool App::start_manual(long long id, const std::wstring& origin)")
        self.assertIn("active.load() >= max_concurrent", queue_start)
        self.assertIn("job->manual = false", queue_start)
        manual_start = self.slice(
            "bool App::start_manual(long long id, const std::wstring& origin)",
            "// Launch a user-requested start")
        self.assertNotIn("active.load()", manual_start)
        self.assertNotIn("active_in_queue", manual_start)
        self.assertIn("job->manual = true", manual_start)
        self.assertIn("manual_active.fetch_add(1)", manual_start)
        download = self.slice("void download(App* app, long long id,",
                              "bool App::start(long long id, const std::wstring& origin)")
        self.assertIn("if (manual) app->manual_active.fetch_sub(1);", download)
        self.assertIn("else app->active.fetch_sub(1);", download)
        in_queue = self.slice("int active_in_queue(", "bool is_running(")
        self.assertIn("!entry.second->manual", in_queue)
        self.assertIn("return active.load() > 0 || manual_active.load() > 0;",
                      self.slice("bool busy() const", "int active_in_queue("))

    def test_manual_start_helper_presents_progress_and_defers_stopping_resume(self):
        helper = self.slice("bool manual_start_job(App* app, long long id)",
                            "// Consume pending manual starts")
        self.assertIn("app->start_manual(id)", helper)
        self.assertIn("present_progress_window(app, id)", helper)
        self.assertIn("app->pending_manual_starts.insert(id)", helper)
        consume = self.slice("void consume_pending_manual_starts(App* app)",
                             "void progress_toggle_pause")
        self.assertIn("native.request_start(id)", consume)
        self.assertIn("manual_start_job(app, id)", consume)
        present = self.slice("void present_progress_window(App* app,",
                             "// Whether an enabled schedule")
        self.assertIn('native.setting("progress_view") == L"none"', present)
        self.assertIn("open_progress_window_for_job(app, native, row, true, false)",
                      present)
        timer = self.slice("case WM_TIMER:", "case WM_UPDATE_OFFER:")
        self.assertIn("app->reap();\n            consume_pending_manual_starts(app);",
                      timer)

    def test_advance_queue_enforces_global_and_queue_limits(self):
        advance = self.slice("void advance_queue(App* app)",
                             "// Python _start_queue_named")
        self.assertIn("app->active.load() < app->max_concurrent", advance)
        self.assertIn("app->active_in_queue(name) < limit", advance)
        self.assertIn("app->active_in_queue(info.name) >= info.max_active",
                      advance)
        self.assertIn("app->active.load() >= app->max_concurrent", advance)

    def test_stopped_queue_override_is_separate_from_running_loop(self):
        advance = self.slice("void advance_queue(App* app)",
                             "// Python _start_queue_named")
        begin = advance.index("// Python's request_resume allows")
        first = advance.index("for (const auto& info : snapshot)", begin)
        override = advance[begin:advance.index(
            "for (const auto& info : snapshot)", first + 1)]
        # request_resume lets one requested job through a stopped queue; the
        # gate is capacity, not info.running -- and a running queue drops the
        # override so the job keeps its queue order instead of jumping.
        self.assertIn("db.override_ids()", override)
        self.assertIn("queue_info->running && !queue_info->manual_stopped",
                      override)
        self.assertIn("db.clear_resume_override(id)", override)
        self.assertNotIn("schedule_active", override)
        normal = advance[advance.index("for (const auto& info : snapshot)"):]
        self.assertIn("!info.running", normal)
        self.assertIn("info.manual_stopped", normal)
        # Python start_requested also keeps the per-queue active limit.
        self.assertIn("self.queues.get(task.queue_name", (
            ROOT / "old-python-build" / "core" / "downloader.py"
        ).read_text(encoding="utf-8", errors="replace"))

    def test_download_later_and_refresh_claim_stay_with_ui_stage(self):
        dialog = self.slice("LRESULT CALLBACK add_link_proc",
                            "void open_add_link")
        # Python AddUrlDialog has only Add/Cancel; ID_LINK_LATER exists as an
        # id but no control is created, so there is no paused add path yet.
        self.assertNotIn("ID_LINK_LATER", dialog)
        python_dialog = PYTHON_MAIN.read_text(
            encoding="utf-8", errors="replace")
        python_dialog = python_dialog[python_dialog.index("class AddUrlDialog"):
                                      python_dialog.index("class FileInfoDialog")]
        self.assertNotIn("Download Later", python_dialog)
        # Interactive refresh-claim is S4: the Python dialog claims a URL for
        # the refresh wait (_claimed_refresh); the native add path does not.
        self.assertIn("_claimed_refresh", python_dialog)
        self.assertNotIn("refresh_claim", dialog)


class HoldHandler(BaseHTTPRequestHandler):
    """Slow stream: probe ranges answer fast, real transfers drip slowly so a
    started job stays in a downloading state while the test looks at slots."""

    requests = []
    TOTAL = 32 * 1024 * 1024

    def do_GET(self):
        rng = self.headers.get("Range", "")
        type(self).requests.append((self.path, rng))
        match = re.fullmatch(r"bytes=(\d+)-(\d*)", rng)
        start = int(match.group(1)) if match else 0
        end = int(match.group(2)) if match and match.group(2) else self.TOTAL - 1
        end = min(end, self.TOTAL - 1)
        length = end - start + 1
        try:
            if match and length <= 16:  # probe: answer immediately
                self.send_response(206)
                self.send_header("Content-Range",
                                 f"bytes {start}-{end}/{self.TOTAL}")
                self.send_header("Content-Length", str(length))
                self.send_header("ETag", '"hold-v1"')
                self.end_headers()
                self.wfile.write(b"x" * length)
                return
            self.send_response(206 if match else 200)
            self.send_header("Content-Length", str(length))
            if match:
                self.send_header("Content-Range",
                                 f"bytes {start}-{end}/{self.TOTAL}")
            self.send_header("ETag", '"hold-v1"')
            self.end_headers()
            chunk = b"y" * 4096
            sent = 0
            while sent < length:
                piece = chunk[:min(len(chunk), length - sent)]
                self.wfile.write(piece)
                self.wfile.flush()
                sent += len(piece)
                time.sleep(1)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, *_args):
        pass


class LinkHandler(BaseHTTPRequestHandler):
    """Fast Add URL probe target with a Content-Disposition filename."""

    requests = []

    def do_GET(self):
        type(self).requests.append((self.path,
                                    self.headers.get("Range", "")))
        body = b"native add url body\n" * 64
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Disposition",
                         'attachment; filename="probed.bin"')
        self.send_header("Content-Type", "application/octet-stream")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


class FastHandler(BaseHTTPRequestHandler):
    """Completes quickly so completion-time category routing is observable."""

    BODY = b"fast native body\n" * 512

    def do_GET(self):
        match = re.fullmatch(r"bytes=(\d+)-(\d*)",
                             self.headers.get("Range", ""))
        body = self.BODY
        start = int(match.group(1)) if match else 0
        end = int(match.group(2)) if match and match.group(2) else len(body) - 1
        end = min(end, len(body) - 1)
        self.send_response(206 if match else 200)
        self.send_header("Content-Length", str(end - start + 1))
        if match:
            self.send_header("Content-Range",
                             f"bytes {start}-{end}/{len(body)}")
        self.send_header("ETag", '"fast-v1"')
        self.end_headers()
        self.wfile.write(body[start:end + 1])

    def log_message(self, *_args):
        pass


@unittest.skipUnless(os.name == "nt" and EXE.is_file(),
                     "set MYDM_NATIVE_TEST_EXE to an isolated native build")
class NativeAddUrlExecutableTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="mydm-s3-addurl-")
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
        self.process = None
        self._window = None
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.user32.PostMessageW.argtypes = (
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        self.user32.SendMessageW.argtypes = (
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        self.user32.SendMessageW.restype = wintypes.LPARAM
        self.user32.GetDlgItem.argtypes = (wintypes.HWND, ctypes.c_int)
        self.user32.GetDlgItem.restype = wintypes.HWND
        self.user32.IsWindow.argtypes = (wintypes.HWND,)
        self.addCleanup(self.stop_app)

    def tearDown(self):
        self.stop_app()

    def stop_app(self):
        process = self.process
        if process is None or process.poll() is not None:
            return
        process.kill()
        process.wait(timeout=15)

    def execute(self, sql, params=()):
        with closing(sqlite3.connect(self.db, timeout=10)) as conn:
            conn.execute(sql, params)
            conn.commit()

    def query(self, sql, params=()):
        with closing(sqlite3.connect(self.db, timeout=10)) as conn:
            return conn.execute(sql, params).fetchall()

    def add_job(self, url, target, queue="Default", status="queued"):
        with closing(sqlite3.connect(self.db, timeout=10)) as conn:
            cursor = conn.execute(
                "INSERT INTO native_jobs(url,filename,path,status,origin,queue)"
                " VALUES(?,?,?,?,'manual',?)",
                (url, target.name, str(target), status, queue))
            conn.commit()
            return cursor.lastrowid

    def statuses(self):
        return self.query("SELECT id,status,queue FROM native_jobs ORDER BY id")

    def active_count(self):
        return self.query(
            "SELECT COUNT(*) FROM native_jobs "
            "WHERE status IN ('downloading','probing')")[0][0]

    def count_status(self, status):
        return self.query("SELECT COUNT(*) FROM native_jobs WHERE status=?",
                          (status,))[0][0]

    def job_status(self, job_id):
        rows = self.query("SELECT status FROM native_jobs WHERE id=?",
                          (job_id,))
        return rows[0][0] if rows else None

    def job_path(self, job_id):
        rows = self.query("SELECT path FROM native_jobs WHERE id=?",
                          (job_id,))
        return pathlib.Path(rows[0][0]) if rows else None

    def wait_for(self, predicate, timeout):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.05)
        return predicate()

    def launch(self, mode="--ui-test"):
        self.process = subprocess.Popen((str(EXE), mode), env=self.env)
        self.addCleanup(self.stop_app)

    def window(self, timeout=8):
        if self._window:
            return self._window
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            candidate = find_preview_window(self.user32, self.process.pid)
            if candidate:
                self._window = candidate
                return candidate
            time.sleep(0.05)
        return None

    def find_window(self, class_name, timeout=6):
        callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND,
                                     wintypes.LPARAM)
        self.user32.EnumWindows.argtypes = (callback, wintypes.LPARAM)
        self.user32.GetWindowThreadProcessId.argtypes = (
            wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
        self.user32.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR,
                                              ctypes.c_int)
        self.user32.IsWindowVisible.argtypes = (wintypes.HWND,)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            found = []

            @callback
            def record(hwnd, _):
                pid = wintypes.DWORD()
                self.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value != self.process.pid:
                    return True
                name = ctypes.create_unicode_buffer(128)
                self.user32.GetClassNameW(hwnd, name, len(name))
                if name.value == class_name and self.user32.IsWindowVisible(hwnd):
                    found.append(hwnd)
                return True

            self.user32.EnumWindows(record, 0)
            if found:
                return found[0]
            time.sleep(0.05)
        return None

    def set_text(self, control, value):
        buffer = ctypes.c_wchar_p(value)
        self.user32.SendMessageW(control, 0x000C, 0,
                                 ctypes.cast(buffer, ctypes.c_void_p).value)

    def get_text(self, control):
        buffer = ctypes.create_unicode_buffer(2048)
        self.user32.SendMessageW(control, 0x000D, len(buffer),
                                 ctypes.cast(buffer, ctypes.c_void_p).value)
        return buffer.value

    def start_server(self, handler):
        handler.requests = []
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def url(self, server, name):
        return f"http://127.0.0.1:{server.server_port}/{name}"

    def test_queue_active_limit_two_with_global_eight(self):
        self.server = self.start_server(HoldHandler)
        self.execute("INSERT OR REPLACE INTO native_queues"
                     "(name,max_active,running,manual_stopped) "
                     "VALUES('Default',2,1,0)")
        self.execute("INSERT OR REPLACE INTO native_settings(key,value) "
                     "VALUES('max_concurrent','8')")
        for index in range(4):
            target = self.downloads / f"q{index}.bin"
            self.add_job(f"http://127.0.0.1:{self.server.server_port}/"
                         f"q{index}.bin", target)
        self.launch()
        self.assertTrue(self.window(), "preview window did not appear")
        # Running flags no longer auto-resume after restart; start the queue
        # explicitly to exercise its concurrency limits.
        self.user32.PostMessageW(self.window(), 0x0111, 113, 0)
        self.assertTrue(self.wait_for(lambda: self.active_count() == 2, 25),
                        self.statuses())
        time.sleep(2)
        self.assertEqual(self.active_count(), 2, self.statuses())
        self.assertEqual(self.count_status("queued"), 2, self.statuses())

    def test_global_limit_caps_two_queues(self):
        self.server = self.start_server(HoldHandler)
        self.execute("INSERT OR REPLACE INTO native_queues"
                     "(name,max_active,running,manual_stopped) VALUES"
                     "('Alpha',2,1,0),('Beta',2,1,0)")
        self.execute("INSERT OR REPLACE INTO native_settings(key,value) "
                     "VALUES('max_concurrent','2')")
        for queue in ("Alpha", "Beta"):
            for index in range(2):
                target = self.downloads / f"{queue}{index}.bin"
                self.add_job(f"http://127.0.0.1:{self.server.server_port}/"
                             f"{queue}{index}.bin", target, queue=queue)
        self.launch()
        self.assertTrue(self.window(), "preview window did not appear")
        # Queues are sorted by name: Alpha (140), Beta (141), Default (142).
        self.user32.PostMessageW(self.window(), 0x0111, 140, 0)
        self.user32.PostMessageW(self.window(), 0x0111, 141, 0)
        self.assertTrue(self.wait_for(lambda: self.active_count() == 2, 25),
                        self.statuses())
        time.sleep(2)
        self.assertEqual(self.active_count(), 2, self.statuses())
        self.assertEqual(self.count_status("queued"), 2, self.statuses())

    def test_add_url_queues_without_start_then_start_queue_runs_only_default(self):
        self.server = self.start_server(HoldHandler)
        self.execute("INSERT OR REPLACE INTO native_queues"
                     "(name,max_active,running,manual_stopped) "
                     "VALUES('Night',4,0,1)")
        for index in range(2):
            target = self.downloads / f"seed{index}.bin"
            self.add_job(f"http://127.0.0.1:{self.server.server_port}/"
                         f"seed{index}.bin", target, queue="Night")
        self.launch("--ui-dialog-test")
        window = self.window()
        self.assertTrue(window, "preview window did not appear")
        self.user32.PostMessageW(window, 0x0111, 102, 0)  # Add URL
        dialog = self.find_window("MyDMNativeAddLink")
        self.assertTrue(dialog, "Add URL dialog did not open")
        url = self.user32.GetDlgItem(dialog, 601)
        name = self.user32.GetDlgItem(dialog, 602)
        self.set_text(url, self.url(self.server, "requested.bin"))
        self.assertTrue(self.wait_for(
            lambda: self.get_text(name) == "requested.bin", 15),
            self.get_text(name))
        self.user32.PostMessageW(dialog, 0x0111, 605, 0)  # Add
        self.assertTrue(self.wait_for(
            lambda: self.query("SELECT status,queue FROM native_jobs "
                               "WHERE filename='requested.bin'") ==
                    [("queued", "Default")], 10))
        time.sleep(1.5)
        # Adding to Default (stopped) starts nothing.
        self.assertEqual(self.active_count(), 0, self.statuses())
        self.assertEqual(self.count_status("queued"), 3, self.statuses())
        self.assertEqual(self.query("SELECT running FROM native_queues "
                                    "WHERE name='Default'"), [(0,)])
        # Explicit Start Queue for Default (sorted: Default 140, Night 141)
        # starts only the requested Default member; the stopped Night queue
        # keeps its two members parked.
        self.user32.PostMessageW(window, 0x0111, 140, 0)
        self.assertTrue(self.wait_for(lambda: self.active_count() == 1, 25),
                        self.statuses())
        time.sleep(2)
        self.assertEqual(self.active_count(), 1, self.statuses())
        self.assertEqual(self.count_status("queued"), 2, self.statuses())

    def test_add_url_stale_reset_user_name_and_category_destination(self):
        server = self.start_server(LinkHandler)
        self.execute("INSERT OR REPLACE INTO native_settings(key,value) "
                     "VALUES('categories',?)", (json.dumps([{
                         "name": "Docs", "folder": "Docs",
                         "extensions": "bin", "domains": "", "mime": "",
                         "min_size": 0, "max_size": 0}]),))
        # A same-name job in the download root must not be treated as a
        # duplicate of a file destined for Docs\: the check runs against the
        # category folder Python resolves first.
        self.execute(
            "INSERT INTO native_jobs(url,filename,path,status,origin) "
            "VALUES('http://old.example/mine.bin','mine.bin',?,'completed',"
            "'manual')", (str(self.downloads / "mine.bin"),))
        self.launch("--ui-dialog-test")
        window = self.window()
        self.assertTrue(window, "preview window did not appear")
        self.user32.PostMessageW(window, 0x0111, 102, 0)  # Add URL
        dialog = self.find_window("MyDMNativeAddLink")
        self.assertTrue(dialog, "Add URL dialog did not open")
        url = self.user32.GetDlgItem(dialog, 601)
        name = self.user32.GetDlgItem(dialog, 602)
        info = self.user32.GetDlgItem(dialog, 608)
        self.assertTrue(url and name and info)
        self.set_text(url, self.url(server, "first.bin"))
        self.assertTrue(self.wait_for(
            lambda: self.get_text(name) == "probed.bin", 15),
            self.get_text(info))
        # A changed URL drops the old URL's auto metadata immediately.
        self.set_text(url, "http://127.0.0.1:9/nope.bin")
        self.assertTrue(self.wait_for(
            lambda: self.get_text(info).startswith("Size: unknown"), 20),
            self.get_text(info))
        self.assertEqual(self.get_text(name), "")
        # A user-typed name survives later URL edits and probes.
        self.set_text(name, "mine.bin")
        self.set_text(url, self.url(server, "second.bin"))
        time.sleep(1.5)
        self.assertEqual(self.get_text(name), "mine.bin")
        self.user32.PostMessageW(dialog, 0x0111, 605, 0)  # Add
        # Adding only queues; explicitly Start Default, then verify the
        # completed job kept its own path and filename (no "mine (1).bin").
        self.user32.PostMessageW(window, 0x0111, 140, 0)  # Start queue
        # Wait for completion: category routing must leave the job's own
        # path and filename untouched (no "mine (1).bin" + stale filename).
        self.assertTrue(self.wait_for(
            lambda: self.query(
                "SELECT 1 FROM native_jobs WHERE filename='mine.bin' "
                "AND path LIKE '%Docs%' AND status='completed'"), 25),
            self.statuses())
        row = self.query(
            "SELECT path,filename FROM native_jobs WHERE path LIKE '%Docs%'"
        )[0]
        self.assertEqual(pathlib.Path(row[0]),
                         self.downloads / "Docs" / "mine.bin")
        self.assertEqual(row[1], "mine.bin")
        self.assertFalse(self.user32.IsWindow(dialog))

    def test_absolute_category_folder_cannot_escape_root(self):
        self.server = self.start_server(HoldHandler)
        escape = pathlib.Path(self.temp.name) / "escape"
        self.execute("INSERT OR REPLACE INTO native_settings(key,value) "
                     "VALUES('categories',?)", (json.dumps([{
                         "name": "Escape", "folder": str(escape),
                         "extensions": "bin", "domains": "", "mime": "",
                         "min_size": 0, "max_size": 0}]),))
        self.launch("--ui-dialog-test")
        window = self.window()
        self.assertTrue(window, "preview window did not appear")
        self.user32.PostMessageW(window, 0x0111, 102, 0)  # Add URL
        dialog = self.find_window("MyDMNativeAddLink")
        self.assertTrue(dialog, "Add URL dialog did not open")
        self.set_text(self.user32.GetDlgItem(dialog, 601),
                      self.url(self.server, "escape.bin"))
        name = self.user32.GetDlgItem(dialog, 602)
        self.assertTrue(self.wait_for(
            lambda: self.get_text(name) == "escape.bin", 15),
            self.get_text(name))
        self.user32.PostMessageW(dialog, 0x0111, 605, 0)  # Add
        self.assertTrue(self.wait_for(
            lambda: self.query("SELECT path FROM native_jobs "
                               "WHERE filename='escape.bin'"), 15),
            self.statuses())
        path = pathlib.Path(self.query(
            "SELECT path FROM native_jobs WHERE filename='escape.bin'")[0][0])
        # Python destination_for falls back to the download root; an absolute
        # category folder outside it is never used.
        self.assertEqual(path.parent, self.downloads)
        self.assertFalse((escape / "escape.bin").exists())

    def test_uncreatable_category_folder_aborts_add(self):
        self.server = self.start_server(LinkHandler)
        self.execute("INSERT OR REPLACE INTO native_settings(key,value) "
                     "VALUES('categories',?)", (json.dumps([{
                         "name": "Blocked", "folder": "Blocked",
                         "extensions": "bin", "domains": "", "mime": "",
                         "min_size": 0, "max_size": 0}]),))
        (self.downloads / "Blocked").write_text("not a directory")
        self.launch("--ui-dialog-test")
        window = self.window()
        self.assertTrue(window, "preview window did not appear")
        self.user32.PostMessageW(window, 0x0111, 102, 0)  # Add URL
        dialog = self.find_window("MyDMNativeAddLink")
        self.assertTrue(dialog, "Add URL dialog did not open")
        self.set_text(self.user32.GetDlgItem(dialog, 601),
                      self.url(self.server, "blocked.bin"))
        name = self.user32.GetDlgItem(dialog, 602)
        self.assertTrue(self.wait_for(
            lambda: self.get_text(name) != "", 15),
            self.get_text(name))
        resolved_name = self.get_text(name)
        self.user32.PostMessageW(dialog, 0x0111, 605, 0)  # Add
        box = self.find_window("#32770", timeout=10)
        self.assertTrue(box, "expected a create-folder error, add proceeded")
        self.user32.PostMessageW(box, 0x0111, 1, 0)  # IDOK
        time.sleep(.5)
        self.assertEqual(self.query(
            "SELECT COUNT(*) FROM native_jobs WHERE filename=?", (resolved_name,)
        )[0][0], 0)
        self.assertTrue(self.user32.IsWindow(dialog))
        self.user32.PostMessageW(dialog, 0x0111, 609, 0)  # Cancel

    def test_root_named_video_still_routes_to_video(self):
        self.server = self.start_server(FastHandler)
        video_root = self.downloads / "Video"
        video_root.mkdir()
        self.execute("INSERT OR REPLACE INTO native_settings(key,value) "
                     "VALUES('download_dir',?)", (str(video_root),))
        self.execute("INSERT OR REPLACE INTO native_queues"
                     "(name,max_active,running,manual_stopped) "
                     "VALUES('Default',2,1,0)")
        job = self.add_job(self.url(self.server, "movie.mp4"),
                           video_root / "movie.mp4")
        self.launch()
        self.assertTrue(self.window(), "preview window did not appear")
        self.user32.PostMessageW(self.window(), 0x0111, 113, 0)  # Start queue
        self.assertTrue(self.wait_for(
            lambda: self.job_status(job) == "completed", 30),
            self.statuses())
        # A suffix match would think the root itself is the Video category.
        self.assertEqual(self.job_path(job),
                         video_root / "Video" / "movie.mp4")

    def test_job_in_other_category_is_not_nested(self):
        self.server = self.start_server(FastHandler)
        music = self.downloads / "Music"
        music.mkdir()
        target = music / "song.mp4"
        self.execute("INSERT OR REPLACE INTO native_queues"
                     "(name,max_active,running,manual_stopped) "
                     "VALUES('Default',2,1,0)")
        job = self.add_job(self.url(self.server, "song.mp4"), target)
        self.launch()
        self.assertTrue(self.window(), "preview window did not appear")
        self.user32.PostMessageW(self.window(), 0x0111, 113, 0)  # Start queue
        self.assertTrue(self.wait_for(
            lambda: self.job_status(job) == "completed", 30),
            self.statuses())
        # Python _finalize only re-resolves at the router base, no Video nest.
        self.assertEqual(self.job_path(job), target)


if __name__ == "__main__":
    unittest.main()
