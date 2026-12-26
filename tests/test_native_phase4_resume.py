"""Phase 4 resume negotiation tests: no If-Range, 200 retry/approval, 206 checks,
queue-started silence, partial preservation and RESUME_UNSUPPORTED."""
import ctypes
import hashlib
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
DATA = b"phase4 resume body\n" * 5000  # ~90 KiB
SEED = DATA[:30000]


class _Handler(BaseHTTPRequestHandler):
    requests = []
    body = DATA
    etag = '"phase4-v1"'

    def do_GET(self):
        type(self).requests.append((self.path, self.headers.get("Range", ""),
                                    self.headers.get("If-Range", ""),
                                    self.headers.get("X-Test-Header", "")))
        if self.path.startswith("/403"):
            self.send_response(403)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path.startswith("/404"):
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = self.body
        rng = self.headers.get("Range", "")
        match = re.fullmatch(r"bytes=(\d+)-(\d*)", rng)
        ignore = self.path.startswith("/ignore")
        if ignore or not match:
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("ETag", type(self).etag)
            self.send_header("Accept-Ranges", "bytes")
            self.end_headers()
            try:
                self.wfile.write(body)
            except OSError:
                pass
            return
        start = int(match.group(1))
        end = int(match.group(2)) if match.group(2) else len(body) - 1
        end = min(end, len(body) - 1)
        length = end - start + 1
        total = len(body)
        if self.path.startswith("/changed-total"):
            total += 1000
        self.send_response(206)
        self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
        self.send_header("Content-Length", str(length))
        self.send_header("ETag", type(self).etag)
        self.end_headers()
        try:
            self.wfile.write(body[start:end + 1])
        except OSError:
            pass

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
        self.lib.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
        self.lib.EnumWindows.argtypes = (ctypes.c_void_p, wintypes.LPARAM)
        self.lib.EnumChildWindows.argtypes = (wintypes.HWND, ctypes.c_void_p, wintypes.LPARAM)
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
        return areas[1] if len(areas) > 1 else (areas[0] if areas else wintypes.RECT(0, 0, 1024, 768))

    def windows(self, pid, class_name=None):
        found = []
        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def each(hwnd, _):
            p = wintypes.DWORD()
            self.lib.GetWindowThreadProcessId(hwnd, ctypes.byref(p))
            if p.value != pid:
                return True
            name = ctypes.create_unicode_buffer(128)
            self.lib.GetClassNameW(hwnd, name, 128)
            if class_name is None or name.value == class_name:
                found.append(hwnd)
            return True
        self.lib.EnumWindows(each, 0)
        return found

    def find_main(self, pid, timeout=8):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            wins = self.windows(pid, "MyDMNativePreview")
            if wins:
                return wins[0]
            time.sleep(.05)
        return None

    def dialog_text(self, hwnd):
        buf = ctypes.create_unicode_buffer(2048)
        self.lib.GetWindowTextW(hwnd, buf, 2048)
        parts = [buf.value]
        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def child(h, _):
            name = ctypes.create_unicode_buffer(128)
            self.lib.GetClassNameW(h, name, 128)
            if name.value == "Static":
                b = ctypes.create_unicode_buffer(2048)
                self.lib.GetWindowTextW(h, b, 2048)
                if b.value:
                    parts.append(b.value)
            return True
        self.lib.EnumChildWindows(hwnd, child, 0)
        return "\n".join(parts)


class SourceTests(unittest.TestCase):
    def test_resume_request_and_decisions(self):
        http = (ROOT / "native" / "http_parity.h").read_text(encoding="utf-8", errors="replace")
        redirect = (ROOT / "native" / "download_redirect.h").read_text(
            encoding="utf-8", errors="replace")
        self.assertIn("restart_confirm", http)
        self.assertIn("RangeDecision::restart_confirm", redirect)
        self.assertIn('"resume_unsupported"', redirect)
        self.assertIn('"resume_changed"', redirect)
        self.assertIn("range_200_retries < 2", redirect)
        self.assertIn("RESUME_UNSUPPORTED", MAIN)
        self.assertIn("This server can\\u2019t resume this file. Download it again from ", MAIN)
        self.assertIn("the beginning? You will lose ", MAIN)
        self.assertIn("the server cannot resume this download", MAIN)
        # Both single-stream and segmented resume requests omit If-Range.
        single = MAIN[MAIN.index("void run_download_once("):]
        single = single[:single.index("std::wstring header_value(")]
        self.assertIn("req.suppress_if_range = true;", single)
        self.assertIn("request_resume_reset_approval", single)
        self.assertIn("reset_transfer_for_restart", single)
        segmented = MAIN[MAIN.index("bool try_segmented("):]
        segmented = segmented[:segmented.index("std::wstring resolve_url(")]
        self.assertIn("probe_resume_source_result", segmented)
        self.assertIn("request_resume_reset_approval", segmented)
        self.assertIn('L"RESUME_UNSUPPORTED"', segmented)
        transfer = MAIN[MAIN.index("SegmentResult transfer_segment("):]
        transfer = transfer[:transfer.index("bool s8_same_volume(")]
        self.assertIn("req.suppress_if_range = true;", transfer)
        # A sampled validator change is never adopted silently: direct workers
        # ask first, and denied/queue/CLI runs keep the partial with a reason.
        self.assertIn("confirmation is required to resume", MAIN)
        refresh = MAIN[MAIN.index("bool refresh_expired_link("):]
        refresh = refresh[:refresh.index("void clear_signed_hint(")]
        self.assertIn("request_resume_reset_approval", refresh)
        self.assertIn("RESUME_UNSUPPORTED", refresh)
        self.assertNotIn("could not save the verified source version", segmented)
        self.assertNotIn("could not save the verified source version", transfer)

    def test_queue_scheduled_never_prompt(self):
        helper = MAIN[MAIN.index("ResumeResetApproval request_resume_reset_approval("):]
        helper = helper[:helper.index("void present_resume_prompts(")]
        self.assertIn('row.run_origin != L"direct"', helper)
        self.assertIn("ResumeResetApproval::denied", helper)
        present = MAIN[MAIN.index("void present_resume_prompts(App* app)"):]
        present = present[:present.index("// Terminal failure detail")]
        self.assertIn("MB_YESNOCANCEL", present)
        self.assertIn("answer == IDYES", present)
        self.assertIn("present_resume_prompts(app);", MAIN)
        # 401/403/404/410 and transient statuses are handled before any restart
        # prompt in the segmented resume path.
        self.assertIn('L"HTTP_FATAL"', segmented_block(MAIN))
        self.assertIn('L"NEEDS_REFRESH"', segmented_block(MAIN))
        self.assertIn('L"AUTH_REQUIRED"', segmented_block(MAIN))


def segmented_block(text):
    block = text[text.index("bool try_segmented("):]
    return block[:block.index("std::wstring resolve_url(")]


@unittest.skipUnless(os.name == "nt" and EXE.is_file(),
                     "set MYDM_NATIVE_TEST_EXE to an isolated build")
class Phase4ExecutableTests(unittest.TestCase):
    def setUp(self):
        isolated = pathlib.Path(tempfile.gettempdir()) / "opencode"
        self.temp = tempfile.TemporaryDirectory(
            prefix="mydm-phase4-", dir=str(isolated) if isolated.is_dir() else None)
        self.addCleanup(self.temp.cleanup)
        self.root = pathlib.Path(self.temp.name)
        self.env = os.environ.copy()
        for key in ("APPDATA", "LOCALAPPDATA", "USERPROFILE"):
            folder = self.root / key
            folder.mkdir()
            self.env[key] = str(folder)
        self.env["MYDM_NATIVE_ALLOW_PRIVATE_HOSTS"] = "1"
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
        _Handler.body = DATA
        _Handler.etag = '"phase4-v1"'
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.process = None
        self.window = None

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

    def add_resume_job(self, name, path_name, queue="Default", status="paused",
                       target=None):
        target = target or (self.downloads / path_name)
        partial = pathlib.Path(str(target) + ".part")
        partial.write_bytes(SEED)
        with closing(sqlite3.connect(self.db, timeout=10)) as conn:
            cursor = conn.execute(
                "INSERT INTO native_jobs(url,filename,path,status,origin,queue,"
                "validator,size,done,headers) VALUES(?,?,?,?,'manual',?,?,?,?,?)",
                (self.url(name), path_name, str(target), status, queue,
                 '"phase4-v1"', len(DATA), len(SEED),
                 "X-Test-Header: keep-me\r\n"))
            conn.commit()
            return cursor.lastrowid, target, partial

    def add_segment_job(self, name, path_name, queue="Default", status="paused",
                        target=None):
        target = target or (self.downloads / path_name)
        partial = pathlib.Path(str(target) + ".part")
        # Sparse partial of full total with the first segment's prefix.
        half = len(DATA) // 2
        with partial.open("wb") as out:
            out.truncate(len(DATA))
            out.seek(0)
            out.write(DATA[:half])
        with closing(sqlite3.connect(self.db, timeout=10)) as conn:
            job = conn.execute(
                "INSERT INTO native_jobs(url,filename,path,status,origin,queue,"
                "validator,size,done) VALUES(?,?,?,?,'manual',?,?,?,?)",
                (self.url(name), path_name, str(target), status, queue,
                 '"phase4-v1"', len(DATA), half)).lastrowid
            conn.executemany(
                "INSERT INTO native_segments(job_id,idx,start,end,current) "
                "VALUES(?,?,?,?,?)",
                [(job, 0, 0, half - 1, half),
                 (job, 1, half, len(DATA) - 1, half)])
            conn.commit()
            return job, target, partial, half

    def launch(self, select_id=None):
        env = self.env.copy()
        if select_id:
            env["MYDM_UI_TEST_SELECT_ID"] = str(select_id)
        self.process = subprocess.Popen([str(EXE), "--ui-test"], env=env)
        self.addCleanup(self.stop_app)
        self.window = self.u.find_main(self.process.pid)
        self.assertTrue(self.window, "preview window did not appear")
        self.u.lib.PostMessageW(self.window, 0x8001, 0, 0)  # WM_UPDATED selects
        return self.window

    def stop_app(self):
        p = self.process
        if p is None or p.poll() is not None:
            return
        p.kill()
        p.wait(timeout=15)

    def exit_app(self):
        if self.process and self.process.poll() is None and self.window:
            self.u.lib.PostMessageW(self.window, 0x0111, 132, 0)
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

    def job(self, job_id):
        with closing(sqlite3.connect(self.db, timeout=10)) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute("SELECT * FROM native_jobs WHERE id=?", (job_id,)).fetchone()
            return dict(row) if row else {}

    def find_prompt(self, timeout=10):
        def visible_prompt():
            for h in self.u.windows(self.process.pid, "#32770"):
                if not self.u.lib.IsWindowVisible(h):
                    continue
                if "resume this file" in self.u.dialog_text(h):
                    return h
            return None
        return self.wait_for(visible_prompt, timeout)

    def click_dialog(self, dialog, button_id):
        button = self.u.lib.GetDlgItem(dialog, button_id)
        self.assertTrue(button, f"dialog button {button_id} missing")
        self.u.lib.PostMessageW(button, 0x00F5, 0, 0)  # BM_CLICK

    def range_requests(self, path_prefix):
        return [r for r in _Handler.requests if r[0].startswith(path_prefix)]

    def test_single_stream_200_retries_twice_then_yes_restarts_and_cancel_keeps_partial(self):
        # Cancel: prompt after 3 Range attempts, no If-Range, partial untouched.
        job, target, partial = self.add_resume_job("ignore-cancel", "cancel.bin")
        self.launch(select_id=job)
        self.u.lib.PostMessageW(self.window, 0x0111, 104, 0)  # ID_RESUME
        dialog = self.find_prompt()
        self.assertTrue(dialog, "resume restart prompt did not appear")
        text = self.u.dialog_text(dialog)
        self.assertIn("This server can\u2019t resume this file. Download it again "
                      "from the beginning? You will lose", text)
        self.assertTrue(self.u.lib.GetDlgItem(dialog, 2), "Cancel button missing")
        self.click_dialog(dialog, 2)  # IDCANCEL
        self.assertTrue(self.wait_for(
            lambda: self.job(job).get("status") == "error", 15), self.job(job))
        self.assertTrue(self.wait_for(
            lambda: self.job(job).get("run_origin") == "", 10), self.job(job))
        row = self.job(job)
        self.assertEqual(row["error_code"], "RESUME_UNSUPPORTED")
        self.assertEqual(row["done"], len(SEED))
        self.assertEqual(partial.read_bytes(), SEED)
        self.assertFalse(target.exists())
        attempts = self.range_requests("/ignore-cancel")
        ranges = [r[1] for r in attempts]
        self.assertEqual(len(ranges), 3, attempts)  # 200 retried twice then ask
        self.assertTrue(all(r == f"bytes={len(SEED)}-" for r in ranges), ranges)
        self.assertTrue(all(r[2] == "" for r in attempts), attempts)  # no If-Range
        self.assertTrue(all("keep-me" in r[3] for r in attempts), attempts)
        self.exit_app()

        # Yes: restart from the beginning and finish with the full body.
        _Handler.requests = []
        job, target, partial = self.add_resume_job("ignore-yes", "yes.bin")
        self.launch(select_id=job)
        self.u.lib.PostMessageW(self.window, 0x0111, 104, 0)
        dialog = self.find_prompt()
        self.assertTrue(dialog, "resume restart prompt did not appear")
        self.click_dialog(dialog, 6)  # IDYES
        self.assertTrue(self.wait_for(
            lambda: self.job(job).get("status") == "completed", 20), self.job(job))
        self.assertEqual(hashlib.sha256(target.read_bytes()).hexdigest(),
                         hashlib.sha256(DATA).hexdigest())
        self.assertFalse(partial.exists())
        self.exit_app()

    def test_single_stream_206_different_total_asks_restart(self):
        job, target, partial = self.add_resume_job(
            "changed-total", "changed.bin")
        self.launch(select_id=job)
        self.u.lib.PostMessageW(self.window, 0x0111, 104, 0)
        dialog = self.find_prompt()
        self.assertTrue(dialog, "206 total change did not ask for restart")
        self.click_dialog(dialog, 2)
        self.assertTrue(self.wait_for(
            lambda: self.job(job).get("status") == "error", 15), self.job(job))
        row = self.job(job)
        self.assertEqual(row["error_code"], "RESUME_UNSUPPORTED")
        self.assertEqual(partial.read_bytes(), SEED)
        self.assertEqual(len(self.range_requests("/changed-total")), 1)
        self.exit_app()

    def test_403_and_404_do_not_prompt_or_record_resume_unsupported(self):
        for status, code in ((403, "NEEDS_REFRESH"), (404, "HTTP_FATAL")):
            _Handler.requests = []
            job, target, partial = self.add_resume_job(
                f"{status}-case", f"{status}.bin")
            result = self.run_exe("--resume", job, self.db)
            self.assertEqual(result.returncode, 4, result.stdout + result.stderr)
            row = self.job(job)
            self.assertEqual(row["error_code"], code, row)
            self.assertEqual(partial.read_bytes(), SEED)
            attempts = self.range_requests(f"/{status}-case")
            self.assertEqual(len(attempts), 1, attempts)
            self.assertEqual(attempts[0][1], f"bytes={len(SEED)}-")
            self.assertEqual(attempts[0][2], "")  # no If-Range

    def test_queue_started_never_prompts_keeps_partial_and_keeps_queue_running(self):
        self.execute("INSERT OR REPLACE INTO native_queues"
                     "(name,max_active,running,manual_stopped) VALUES('Default',1,0,0)")
        bad, bad_target, bad_partial = self.add_resume_job(
            "ignore-queue", "queue.bin", status="queued")
        good_url = self.url("ok.bin")
        good_target = self.downloads / "ok.bin"
        with closing(sqlite3.connect(self.db, timeout=10)) as conn:
            good = conn.execute(
                "INSERT INTO native_jobs(url,filename,path,status,origin,queue) "
                "VALUES(?,?,?,'queued','manual','Default')",
                (good_url, "ok.bin", str(good_target))).lastrowid
            conn.commit()
        self.launch()
        self.u.lib.PostMessageW(self.window, 0x0111, 113, 0)  # Start queue
        self.assertTrue(self.wait_for(
            lambda: self.job(bad).get("status") == "error", 20), self.job(bad))
        self.assertTrue(self.wait_for(
            lambda: self.job(good).get("status") == "completed", 20), self.job(good))
        row = self.job(bad)
        self.assertEqual(row["error_code"], "RESUME_UNSUPPORTED")
        self.assertEqual(row["retry_count"], 0)
        self.assertEqual(bad_partial.read_bytes(), SEED)
        self.assertFalse(bad_target.exists())
        # Queue self-stops only when nothing is left; the failed job counts.
        self.assertEqual(self.query("SELECT running FROM native_queues "
                                    "WHERE name='Default'")[0][0], 1)
        self.assertEqual([h for h in self.u.windows(self.process.pid, "#32770")
                          if self.u.lib.IsWindowVisible(h)], [])
        self.assertTrue(self.wait_for(
            lambda: self.job(good).get("run_origin") == "", 5), self.job(good))
        self.exit_app()

    def test_segmented_resume_refuses_unapproved_restart_cli(self):
        # CLI has no prompt window: treat as unapproved and keep partial bytes.
        _Handler.requests = []
        job, target, partial, half = self.add_segment_job(
            "ignore-seg", "segmented.bin")
        before = partial.read_bytes()
        result = self.run_exe("--resume", job, self.db)
        self.assertEqual(result.returncode, 4, result.stdout + result.stderr)
        row = self.job(job)
        self.assertEqual(row["error_code"], "RESUME_UNSUPPORTED", row)
        self.assertEqual(partial.read_bytes(), before)
        self.assertFalse(target.exists())
        attempts = self.range_requests("/ignore-seg")
        self.assertGreaterEqual(len(attempts), 1)
        self.assertTrue(all(r[1] for r in attempts))
        self.assertTrue(all(r[2] == "" for r in attempts))

    def _soft_validator_dialog(self):
        def visible_prompt():
            for h in self.u.windows(self.process.pid, "#32770"):
                if not self.u.lib.IsWindowVisible(h):
                    continue
                if "different version" in self.u.dialog_text(h):
                    return h
            return None
        return self.wait_for(visible_prompt, 10)

    def test_soft_validator_change_prompts_direct_and_keeps_partial_on_no(self):
        for label, button in (("yes", 6), ("no", 7)):
            with self.subTest(answer=label):
                self.stop_app()
                self.execute("DELETE FROM native_jobs")
                self.execute("DELETE FROM native_segments")
                _Handler.requests = []
                _Handler.body = DATA
                _Handler.etag = '"phase4-v1"'
                job, target, partial, _ = self.add_segment_job(
                    f"soft-{label}", f"soft-{label}.bin")
                before = partial.read_bytes()
                _Handler.etag = '"phase4-v2"'
                self.launch(select_id=job)
                self.u.lib.PostMessageW(self.window, 0x0111, 104, 0)  # ID_RESUME
                dialog = self._soft_validator_dialog()
                self.assertTrue(dialog, "soft validator confirmation did not appear")
                text = self.u.dialog_text(dialog)
                self.assertIn("resume this file", text)
                self.assertIn("new version", text)
                self.assertNotIn("can\u2019t resume", text)
                self.click_dialog(dialog, button)
                if label == "yes":
                    self.assertTrue(self.wait_for(
                        lambda: self.job(job).get("status") == "completed", 25),
                        self.job(job))
                    self.assertEqual(self.job(job).get("validator"), '"phase4-v2"')
                    self.assertEqual(hashlib.sha256(target.read_bytes()).hexdigest(),
                                     hashlib.sha256(DATA).hexdigest())
                else:
                    self.assertTrue(self.wait_for(
                        lambda: self.job(job).get("status") == "error", 20),
                        self.job(job))
                    row = self.job(job)
                    self.assertEqual(row["error_code"], "RESUME_UNSUPPORTED", row)
                    self.assertIn("confirm", row["error_message"])
                    self.assertEqual(row["validator"], '"phase4-v1"')
                    self.assertEqual(partial.read_bytes(), before)
                    self.assertFalse(target.exists())
                self.exit_app()

    def test_soft_validator_change_never_prompts_queue_job(self):
        self.execute("INSERT OR REPLACE INTO native_queues"
                     "(name,max_active,running,manual_stopped) VALUES('Default',1,0,0)")
        job, target, partial, _ = self.add_segment_job(
            "soft-queue", "soft-queue.bin", status="queued")
        before = partial.read_bytes()
        _Handler.etag = '"phase4-v2"'
        self.launch()
        self.u.lib.PostMessageW(self.window, 0x0111, 113, 0)  # Start queue
        self.assertTrue(self.wait_for(
            lambda: self.job(job).get("status") == "error", 25), self.job(job))
        row = self.job(job)
        self.assertEqual(row["error_code"], "RESUME_UNSUPPORTED", row)
        self.assertIn("confirm", row["error_message"])
        self.assertEqual(row["validator"], '"phase4-v1"')
        self.assertEqual(partial.read_bytes(), before)
        self.assertFalse(target.exists())
        self.assertEqual(self.query("SELECT running FROM native_queues "
                                    "WHERE name='Default'")[0][0], 1)
        self.assertEqual([h for h in self.u.windows(self.process.pid, "#32770")
                          if self.u.lib.IsWindowVisible(h)], [])
        self.exit_app()

    def test_accept_ranges_header_alone_is_not_trusted(self):
        # /ignore sends Accept-Ranges: bytes yet ignores Range with 200; the
        # segmented resume must not treat the header as proof of resume.
        job, target, partial, _ = self.add_segment_job(
            "ignore-accept", "accept.bin")
        before = partial.read_bytes()
        result = self.run_exe("--resume", job, self.db)
        self.assertEqual(result.returncode, 4, result.stdout + result.stderr)
        self.assertEqual(self.job(job)["error_code"], "RESUME_UNSUPPORTED")
        self.assertEqual(partial.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
