"""Bounded ERROR-HANDLING parity slice for the native engine.

Source-invariant checks always run against native/main.cpp. Executable-backed
tests need MYDM_NATIVE_TEST_EXE pointing at an isolated build and use only
temporary LOCALAPPDATA/USERPROFILE/APPDATA folders plus local HTTP servers --
never the installed app, its profile or its live database.

Python reference: core/downloader.py (_classify_error, run's refresh retry),
app/main.py (_show_download_error, refresh loop).
"""

import os
import pathlib
import re
import socket
import sqlite3
import subprocess
import tempfile
import threading
import unittest
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


ROOT = pathlib.Path(__file__).resolve().parents[1]
MAIN_CPP = ROOT / "native" / "main.cpp"
EXE = pathlib.Path(os.environ.get("MYDM_NATIVE_TEST_EXE", "missing-native-test-exe"))
SECRET = "super-secret-token"


def _source() -> str:
    return MAIN_CPP.read_text(encoding="utf-8", errors="replace")


class SourceInvariantTests(unittest.TestCase):
    """The contract is visible in the source even without a build."""

    @classmethod
    def setUpClass(cls):
        cls.text = _source()

    def test_error_columns_are_additive_and_idempotently_probed(self):
        self.assertIn(
            "ALTER TABLE native_jobs ADD COLUMN error_message TEXT NOT NULL DEFAULT ''",
            self.text)
        self.assertIn(
            "ALTER TABLE native_jobs ADD COLUMN error_code TEXT NOT NULL DEFAULT ''",
            self.text)
        start = self.text.index('{"error_message",')
        block = self.text[start:start + 1200]
        self.assertIn('{"error_code",', block)
        # Existing migration style: prepare "SELECT <col> ... LIMIT 0" first.
        self.assertIn("sqlite3_prepare_v2(db, probe_sql.c_str()", block)
        self.assertIn('" FROM native_jobs LIMIT 0"', block)

    def test_row_reader_and_finder_load_error_fields(self):
        rows = self.text[self.text.index("std::vector<Row> rows("):]
        rows = rows[:rows.index("Row find(long long id)")]
        self.assertIn("error_message,error_code", rows)
        self.assertIn("r.error_message = wide(text(st, 25));", rows)
        self.assertIn("r.error_code = wide(text(st, 26));", rows)
        find = self.text[self.text.index("Row find(long long id)"):]
        find = find[:find.index("bool set_job_info(")]
        self.assertIn("error_message,error_code", find)
        self.assertIn("row.error_message = wide(text(st, 25));", find)
        self.assertIn("row.error_code = wide(text(st, 26));", find)

    def test_update_writes_error_only_for_error_status_and_clears_otherwise(self):
        update = self.text[self.text.index("bool update(long long id"):]
        update = update[:update.index("bool fail(long long id")]
        self.assertIn('const bool failed = std::string(status) == "error";', update)
        self.assertIn("error_message=COALESCE(?7,''),error_code=COALESCE(?8,'')",
                      update)
        self.assertIn("error_message='',error_code=''", update)

    def test_failure_transition_sanitizes_before_storing(self):
        fail = self.text[self.text.index("bool fail(long long id"):]
        fail = fail[:fail.index("std::vector<Segment> segments(")]
        self.assertIn("sanitize_error_text(reason)", fail)
        self.assertIn("sanitize_error_text(code, 48)", fail)
        self.assertIn('update(id, "error"', fail)

    def test_media_error_branches_publish_bounded_detail(self):
        # A bare error status must never be persisted from the media worker:
        # if the caller's follow-up fail() loses the BEGIN race, the row would
        # stay error with empty message/code. Every terminal media branch
        # carries the same bounded, non-secret detail classification.
        media = self.text[self.text.index("std::string run_media_job("):]
        media = media[:media.index("void run_download_once(")]
        self.assertNotRegex(media, r'db\.update\([^;]*"error"')
        # S8 added one bounded DISK branch, so four terminal media branches.
        self.assertEqual(media.count("db.fail(row.id"), 4)
        # Every branch carries a literal, bounded reason/code pair; a bare
        # status or a raw exception text is never persisted.
        for call in media.split("db.fail(row.id")[1:]:
            call = call[:call.index(");")]
            self.assertEqual(call.count('L"'), 2, call)
        self.assertEqual(media.count('L"media download failed", L"ERROR"'), 3)
        self.assertEqual(
            media.count('L"not enough free disk space", L"DISK"'), 1)
        run = self.text[self.text.index("void run_download_once("):]
        run = run[:run.index("void run_download(")]
        self.assertIn('if (outcome == "error")', run)
        self.assertIn('db.fail(id, done, total, L"media download failed", L"ERROR")',
                      run)

    def test_retry_and_start_clear_persisted_error(self):
        request = self.text[self.text.index("bool request_start(long long id)"):]
        request = request[:request.index("std::vector<long long> override_ids(")]
        self.assertIn("error_message='',error_code=''", request)
        retry = self.text[self.text.index("bool record_retry(long long id"):]
        retry = retry[:retry.index("void reset_retry(")]
        self.assertIn("error_message='',error_code=''", retry)
        reset = self.text[self.text.index("void reset_retry("):]
        reset = reset[:reset.index("bool update_path(")]
        self.assertRegex(reset, r"error_message='',error_code=''")

    def test_sanitizer_redacts_urls_headers_and_bounds_length(self):
        sanitizer = self.text[self.text.index("std::wstring sanitize_error_text("):]
        sanitizer = sanitizer[:sanitizer.index("struct Row {")]
        # First line only, URL reduced to scheme://host, header secrets cut.
        self.assertIn("first line only", sanitizer)
        self.assertIn("rfind(L'@')", sanitizer)
        for needle in ("authorization:", "cookie:", "bearer ", "token=", "sig="):
            self.assertIn(f'L"{needle}"', sanitizer)
        self.assertIn("[redacted]", sanitizer)
        self.assertIn("out.substr(0, limit)", sanitizer)

    def test_refresh_eligibility_is_limited_to_expired_or_auth_links(self):
        run = self.text[self.text.index("void run_download(App* app"):]
        run = run[:run.index("void download(App* app")]
        self.assertIn(
            '(row.error_code == L"NEEDS_REFRESH" || row.error_code == L"AUTH_REQUIRED")',
            run)
        self.assertIn("!stop &&", run)
        # Refresh happens at most once per attempt: one retry call, no loop.
        self.assertEqual(run.count("refresh_expired_link("), 1)
        # One hint fast path, one durable re-resolve after a dropped hint, and
        # one refresh retry -- each bounded to a single call.
        self.assertEqual(run.count("run_download_once("), 3)
        self.assertEqual(run.count("run_download_once(app, id, stop, hint)"), 1)
        self.assertEqual(run.count("refreshable_error(row)"), 1)

    def test_peer_progress_is_fresh_per_attempt_and_busy_retry_is_bounded(self):
        transfer = self.text[self.text.index("SegmentResult transfer_segment("):]
        transfer = transfer[:transfer.index("void run_download_once(")]
        loop = transfer.index("while (!stop && !abort)")
        baseline = transfer.index(
            "long long progress_before = progress_counter.load();")
        # The baseline is captured inside the attempt, before the fetch, so a
        # previous attempt's busy verdict can never leak into this one.
        self.assertGreater(baseline, loop)
        self.assertLess(baseline,
                        transfer.index("download_redirect::fetch_for_segment(req)"))
        self.assertIn("bool peer_progress = peer_epoch &&", transfer)
        self.assertIn("http_parity::peer_advanced(peer_epoch_before,", transfer)
        self.assertEqual(self.text.count("bool peer_progress ="), 1)
        # SERVER_BUSY (403/410 with real peer progress) is retried, but the
        # budget is bounded and refilled only by this segment's own progress;
        # without peer progress the code stays NEEDS_REFRESH and is fatal.
        self.assertIn('attempt_failure.code == L"SERVER_BUSY"', transfer)
        self.assertIn("++busy_attempts <= 12", transfer)
        self.assertIn("if (part.current > attempt_start) busy_attempts = 0;",
                      transfer)

    def test_refresh_recovery_is_single_shot_in_one_attempt(self):
        run = self.text[self.text.index("void run_download(App* app"):]
        run = run[:run.index("void download(App* app")]
        self.assertEqual(run.count("refresh_expired_link("), 1)
        self.assertEqual(run.count("run_download_once("), 3)
        # The hint is tried once and, on a refreshable failure, dropped for a
        # single durable re-resolve; no loop.
        self.assertEqual(run.count("clear_signed_hint(db, id)"), 1)
        # The retry is the body of the refresh decision: a refreshed attempt
        # that fails again cannot re-enter the refresh path.
        self.assertRegex(
            run, r"refresh_expired_link\([^;]*\)\s*\n\s*run_download_once\(")
        self.assertIn("!app->shutdown", run)
        self.assertIn("!stop", run)

    def test_peer_progress_counts_only_other_workers_and_survives_reset(self):
        transfer = self.text[self.text.index("SegmentResult transfer_segment("):]
        transfer = transfer[:transfer.index("void run_download_once(")]
        self.assertIn("http_parity::peer_advanced(", transfer)
        self.assertIn("own_written += size;", transfer)
        self.assertIn("peer_epoch->fetch_add(size);", transfer)
        # The global counter (own writes included, zeroed by reset_ex) must
        # not decide SERVER_BUSY anymore.
        self.assertNotIn(
            "bool peer_progress = progress_counter.load() > progress_before;",
            transfer)
        # reset_ex may reset the UI counter but never the peer epoch.
        self.assertIn("progress_counter = 0;", transfer)
        self.assertNotIn("peer_epoch = 0", transfer)
        self.assertNotIn("peer_epoch->store(", transfer)
        # Bounded busy retry is preserved.
        self.assertIn("++busy_attempts <= 12", transfer)

    def test_terminal_failure_prioritizes_refreshable_codes(self):
        segmented = self.text[self.text.index("bool try_segmented("):]
        segmented = segmented[:segmented.index("std::wstring resolve_url(")]
        self.assertIn("failures.push_back(", segmented)
        self.assertIn("http_parity::failure_priority(", segmented)
        # No first-writer-wins masking of a concurrent refreshable failure.
        self.assertNotIn("if (failure.empty()) failure = std::move(mine);",
                         segmented)
        # Peers are still stopped on the first terminal error.
        self.assertIn("abort = true;", segmented)

    def test_refresh_keeps_partial_until_db_commit(self):
        refresh = self.text[self.text.index("bool refresh_expired_link("):]
        refresh = refresh[:refresh.index("void run_download(")]
        rename = refresh.index(
            "MoveFileExW(partial.c_str(), partial_backup.c_str(), 0)")
        commit = refresh.index("db.replace_refreshed_url(")
        restore = refresh.index(
            "MoveFileExW(partial_backup.c_str(), partial.c_str(), 0)")
        discard = refresh.index("DeleteFileW(partial_backup.c_str())")
        self.assertLess(rename, commit)
        self.assertLess(commit, restore)
        self.assertLess(commit, discard)
        self.assertNotIn("DeleteFileW(partial.c_str())", refresh)

    def test_refresh_prefers_source_url_then_referer(self):
        refresh = self.text[self.text.index("bool refresh_expired_link("):]
        refresh = refresh[:refresh.index("void run_download(")]
        self.assertLess(refresh.index("row.source_url"),
                        refresh.index('header_value(row.headers, L"Referer")'))
        # Native's stronger validator/size check is retained.
        self.assertIn("may_preserve_partial(", refresh)

    def test_failure_classification_reuses_http_parity_and_transfer_outcome(self):
        classify = self.text[self.text.index(
            "FailureInfo classify_transfer_failure("):]
        classify = classify[:classify.index("SegmentResult transfer_segment(")]
        self.assertIn("http_parity::classify_http(status, peer_progress)",
                      classify)
        self.assertIn("http_parity::error_code(disposition)", classify)
        self.assertIn("out.fetch.reject_reason", classify)
        self.assertIn("out.fetch.http_status", classify)
        # Never derives stored text from the job URL, headers or a body.
        for forbidden in ("row.url", "row.headers", "response body"):
            self.assertNotIn(forbidden, classify)

    def test_gui_error_popup_is_one_time_and_gated(self):
        show = self.text[self.text.index("void show_download_error(App* app"):]
        show = show[:show.index("LRESULT CALLBACK window_proc(")]
        self.assertIn("app->error_shown.count(row.id)", show)
        self.assertIn("app->error_shown.insert(row.id)", show)
        self.assertIn("app->resumed_for_error.erase(row.id)", show)
        # Ordinary error unless the job was explicitly resumed and a source
        # page exists; Yes reuses the Refresh Address command path.
        self.assertIn("resumed && !row_source_page(row).empty()", show)
        self.assertIn("MB_YESNO", show)
        self.assertIn("request_refresh_address(app, app->window, row, false)",
                      show)
        self.assertIn("MB_ICONERROR", show)

    def test_progress_window_closed_before_single_error_report(self):
        progress = self.text[self.text.index("void refresh_progress("):]
        progress = progress[:progress.index("bool start(long long id);")]
        self.assertRegex(
            progress,
            r"if \(existing != progress_windows\.end\(\)\) \{\s*"
            r"(?:set_taskbar_progress\([^\n]*\);\s*)?"
            r"ui_dialogs2::close_progress_window\(existing->second\);\s*"
            r"progress_windows\.erase\(existing\);\s*\}\s*"
            r"show_download_error\(this, row\);\s*continue;")
        self.assertIn("error_shown.erase(row.id)", progress)

    def test_resume_paths_mark_resumed_for_error(self):
        self.assertIn("app->resumed_for_error.insert(row->id)", self.text)
        self.assertIn("app->resumed_for_error.insert(id)", self.text)
        # Refresh Address is the shared interactive command now: the resume
        # marker is consumed by the one-time error popup through that path, and
        # no manual HTML-scan worker remains.
        self.assertIn("show_download_error(", self.text)
        self.assertIn("request_refresh_address(app, app->window, row, false)",
                      self.text)
        self.assertNotIn("manual_refresh_worker", self.text)


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/page.html"):
            self.server.page_hits += 1
            port = self.server.server_port
            body = (
                "<html><body>"
                f'<a href="http://127.0.0.1:{port}/file.bin?token={SECRET}">'
                "download</a></body></html>"
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.server.download_hits += 1
        status = self.server.download_status
        if status != 200:
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = self.server.body
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


@unittest.skipUnless(os.name == "nt" and EXE.is_file(),
                     "set MYDM_NATIVE_TEST_EXE to an isolated build")
class NativeErrorParityExecutableTests(unittest.TestCase):
    def setUp(self):
        isolated = pathlib.Path(tempfile.gettempdir()) / "opencode"
        self.temp = tempfile.TemporaryDirectory(
            prefix="mydm-error-parity-",
            dir=str(isolated) if isolated.is_dir() else None)
        self.addCleanup(self.temp.cleanup)
        self.root = pathlib.Path(self.temp.name)
        self.env = os.environ.copy()
        for key in ("APPDATA", "LOCALAPPDATA", "USERPROFILE"):
            folder = self.root / key
            folder.mkdir()
            self.env[key] = str(folder)
        self.env["MYDM_NATIVE_ALLOW_PRIVATE_HOSTS"] = "1"
        self.db = self.root / "state.sqlite3"

    # -- fixtures ---------------------------------------------------------
    def start_server(self, status=200, body=b"native-error-parity-body" * 20000):
        server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        server.download_status = status
        server.body = body
        server.page_hits = 0
        server.download_hits = 0
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def run_exe(self, *args, timeout=60):
        return subprocess.run([str(EXE), *map(str, args)], env=self.env,
                              capture_output=True, timeout=timeout)

    def init_db(self):
        result = self.run_exe("--clear-completed", self.db)
        self.assertEqual(result.returncode, 0, result.stderr)

    def insert_job(self, server, status="paused", path=None, source_page=True,
                   url=None):
        self.init_db()
        self._serial = getattr(self, "_serial", 0) + 1
        target = path or (self.root / f"target-{self._serial}.bin")
        download_url = url or (
            f"http://127.0.0.1:{server.server_port}/file.bin?token={SECRET}")
        page = (f"http://127.0.0.1:{server.server_port}/page.html"
                if source_page else "")
        with closing(sqlite3.connect(self.db)) as connection:
            cursor = connection.execute(
                "INSERT INTO native_jobs(url,filename,path,status,source_url) "
                "VALUES(?,?,?,?,?)",
                (download_url, "target.bin", str(target), status, page))
            connection.commit()
            return cursor.lastrowid

    def job(self, job_id=1):
        with closing(sqlite3.connect(self.db)) as connection:
            connection.row_factory = sqlite3.Row
            return connection.execute(
                "SELECT * FROM native_jobs WHERE id=?", (job_id,)).fetchone()

    def resume(self, job_id=1):
        return self.run_exe("--resume", job_id, self.db)

    # -- tests ------------------------------------------------------------
    def test_error_persists_then_clears_on_restart(self):
        server = self.start_server(status=404)
        job_id = self.insert_job(server)
        result = self.resume(job_id)
        self.assertEqual(result.returncode, 4)
        failed = self.job(job_id)
        self.assertEqual(failed["status"], "error")
        self.assertEqual(failed["error_code"], "HTTP_FATAL")
        self.assertIn("404", failed["error_message"])
        self.assertEqual(server.page_hits, 0)
        # Restart with a working server: start clears the stored failure.
        server.download_status = 200
        result = self.resume(job_id)
        self.assertEqual(result.returncode, 0)
        recovered = self.job(job_id)
        self.assertEqual(recovered["status"], "completed")
        self.assertEqual(recovered["error_code"], "")
        self.assertEqual(recovered["error_message"], "")

    def test_403_and_401_attempt_refresh_404_does_not(self):
        for status, expected in ((403, "NEEDS_REFRESH"), (401, "AUTH_REQUIRED")):
            with self.subTest(status=status):
                server = self.start_server(status=status)
                job_id = self.insert_job(server)
                result = self.resume(job_id)
                self.assertEqual(result.returncode, 4)
                row = self.job(job_id)
                self.assertEqual(row["error_code"], expected)
                # Exactly one source-page fetch per attempt (never per tick).
                self.assertEqual(server.page_hits, 1)

    def test_fatal_http_is_not_refreshed(self):
        server = self.start_server(status=404)
        job_id = self.insert_job(server)
        self.resume(job_id)
        self.assertEqual(self.job(job_id)["error_code"], "HTTP_FATAL")
        self.assertEqual(server.page_hits, 0)

    def test_disk_failure_is_not_refreshed(self):
        server = self.start_server(status=200)
        # A missing folder is not a failure: ensure_partial_path creates it.
        # A genuinely unwritable destination is an existing partial opened
        # read-only, so CreateFileW(GENERIC_READ|GENERIC_WRITE) fails with
        # ACCESS_DENIED and the engine reports IO (DISK is reserved for a
        # full volume, which cannot be simulated safely here).
        target = self.root / "blocked.bin"
        partial = pathlib.Path(str(target) + ".part")
        partial.write_bytes(b"preserved-partial")
        os.chmod(partial, 0o444)
        self.addCleanup(os.chmod, partial, 0o666)
        job_id = self.insert_job(server, path=target)
        result = self.resume(job_id)
        self.assertEqual(result.returncode, 4)
        row = self.job(job_id)
        self.assertEqual(row["status"], "error")
        self.assertEqual(row["error_code"], "IO")
        self.assertEqual(server.page_hits, 0)
        self.assertEqual(partial.read_bytes(), b"preserved-partial")

    def test_generic_network_error_is_not_refreshed(self):
        server = self.start_server(status=200)
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            closed_port = probe.getsockname()[1]
        job_id = self.insert_job(
            server, url=f"http://127.0.0.1:{closed_port}/file.bin")
        result = self.resume(job_id)
        self.assertEqual(result.returncode, 4)
        row = self.job(job_id)
        self.assertNotIn(row["error_code"], ("NEEDS_REFRESH", "AUTH_REQUIRED"))
        self.assertEqual(server.page_hits, 0)

    def test_no_secret_persisted_in_error_fields(self):
        server = self.start_server(status=403)
        job_id = self.insert_job(server)
        self.resume(job_id)
        row = self.job(job_id)
        for column in ("error_message", "error_code", "headers"):
            self.assertNotIn(SECRET, row[column] or "", column)
        self.assertNotIn("http://", row["error_message"])
        self.assertNotIn("token=", row["error_message"])
        self.assertLessEqual(len(row["error_message"]), 243)

    def test_migration_is_idempotent_and_upgrades_a_legacy_db(self):
        self.init_db()
        self.init_db()
        with closing(sqlite3.connect(self.db)) as connection:
            columns = [row[1] for row in connection.execute(
                "PRAGMA table_info(native_jobs)")]
            self.assertEqual(columns.count("error_message"), 1)
            self.assertEqual(columns.count("error_code"), 1)
        legacy = self.root / "legacy.sqlite3"
        with closing(sqlite3.connect(legacy)) as connection:
            connection.execute(
                "CREATE TABLE native_jobs(id INTEGER PRIMARY KEY, "
                "url TEXT NOT NULL, filename TEXT NOT NULL, "
                "path TEXT NOT NULL, status TEXT NOT NULL)")
            connection.commit()
        result = self.run_exe("--clear-completed", legacy)
        self.assertEqual(result.returncode, 0, result.stderr)
        with closing(sqlite3.connect(legacy)) as connection:
            columns = [row[1] for row in connection.execute(
                "PRAGMA table_info(native_jobs)")]
            self.assertIn("error_message", columns)
            self.assertIn("error_code", columns)

    def test_self_test_covers_persist_sanitize_and_clear(self):
        result = self.run_exe("--self-test", self.db)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
