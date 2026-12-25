"""Strict native slice 1 regressions.

Completed-segment resume retries assembly without any HTTP probe, a bad
partial is a retryable INTEGRITY error, a failed assembly keeps the partial
and segments for the next resume, the error dialog is decoupled from the
progress window, and the context menu orders Remove -> Refresh -> Stop.

Executable-backed tests need MYDM_NATIVE_TEST_EXE; source invariants always
run against native/main.cpp.
"""

import os
import pathlib
import sqlite3
import subprocess
import tempfile
import threading
import unittest
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = pathlib.Path(__file__).resolve().parents[1]
MAIN_CPP = ROOT / "native" / "main.cpp"
EXE = pathlib.Path(os.environ.get("MYDM_NATIVE_TEST_EXE") or
                   ROOT / "native" / "out" / "MyDMNative.exe")
BODY = bytes(range(251)) * 1024
ETAG = '"strict-slice-1"'


class BodyHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.requests.append(self.headers.get("Range", ""))
        self.send_response(200)
        self.send_header("Content-Length", str(len(BODY)))
        self.send_header("ETag", ETAG)
        self.end_headers()
        self.wfile.write(BODY)

    def log_message(self, *args):
        pass


@unittest.skipUnless(os.name == "nt" and EXE.is_file(),
                     "native preview unavailable")
class CompletedSegmentResumeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = pathlib.Path(temp.name)
        self.db = self.root / "native.sqlite3"
        self.env = dict(os.environ, LOCALAPPDATA=temp.name,
                        APPDATA=temp.name, USERPROFILE=temp.name)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), BodyHandler)
        self.server.requests = []
        threading.Thread(target=self.server.serve_forever,
                         daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.assertEqual(self.invoke("--recover"), 0)

    def invoke(self, *args):
        return subprocess.run([EXE, *map(str, args), self.db], env=self.env,
                              timeout=25).returncode

    def insert_job(self, target, partial_bytes):
        half = len(BODY) // 2
        partial = target.with_suffix(".bin.part")
        partial.write_bytes(partial_bytes)
        with closing(sqlite3.connect(self.db)) as db:
            job = db.execute(
                "INSERT INTO native_jobs(url,path,filename,status,origin,"
                "validator,size,done) VALUES(?,?,?,'paused','manual',?,?,?)",
                (self.base + "/full", str(target), target.name, ETAG,
                 len(BODY), len(BODY))).lastrowid
            db.executemany(
                "INSERT INTO native_segments(job_id,idx,start,end,current) "
                "VALUES(?,?,?,?,?)",
                [(job, 0, 0, half - 1, half),
                 (job, 1, half, len(BODY) - 1, len(BODY))])
            db.commit()
        return job, partial

    def test_completed_segmented_resume_assembles_without_http(self):
        target = self.root / "done.bin"
        job, partial = self.insert_job(target, BODY)
        self.assertEqual(self.invoke("--resume", job), 0)
        self.assertEqual(target.read_bytes(), BODY)
        self.assertFalse(partial.exists())
        self.assertEqual(self.server.requests, [])
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute(
                "SELECT status FROM native_jobs WHERE id=?",
                (job,)).fetchone()[0], "completed")

    def test_completed_partial_size_mismatch_is_retryable_integrity(self):
        target = self.root / "short.bin"
        job, partial = self.insert_job(target, BODY[:-10])
        self.assertEqual(self.invoke("--resume", job), 4)
        self.assertFalse(target.exists())
        self.assertEqual(self.server.requests, [])
        self.assertEqual(partial.read_bytes(), BODY[:-10])
        with closing(sqlite3.connect(self.db)) as db:
            status, code = db.execute(
                "SELECT status,error_code FROM native_jobs WHERE id=?",
                (job,)).fetchone()
            self.assertEqual((status, code), ("error", "INTEGRITY"))
            self.assertEqual([r[0] for r in db.execute(
                "SELECT current FROM native_segments ORDER BY idx")],
                [len(BODY) // 2, len(BODY)])

    def test_assembly_failure_is_not_refreshed_and_resume_retries(self):
        target = self.root / "blocked.bin"
        target.write_bytes(b"unrelated")
        job, partial = self.insert_job(target, BODY)
        self.assertEqual(self.invoke("--resume", job), 4)
        self.assertEqual(self.server.requests, [])
        with closing(sqlite3.connect(self.db)) as db:
            status, code = db.execute(
                "SELECT status,error_code FROM native_jobs WHERE id=?",
                (job,)).fetchone()
        self.assertEqual(status, "error")
        self.assertNotEqual(code, "NEEDS_REFRESH")
        self.assertEqual(partial.read_bytes(), BODY)
        target.unlink()
        self.assertEqual(self.invoke("--resume", job), 0)
        self.assertEqual(target.read_bytes(), BODY)
        self.assertEqual(self.server.requests, [])


class SourceInvariantTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = MAIN_CPP.read_text(encoding="utf-8", errors="replace")

    def region(self, start, end):
        begin = self.text.index(start)
        return self.text[begin:self.text.index(end, begin)]

    def test_completed_segments_skip_the_source_probe(self):
        block = self.region("bool try_segmented(",
                            "std::wstring resolve_url(")
        self.assertIn("all_complete", block)
        fast = block[block.index("if (all_complete) {"):
                     block.index("} else {", block.index("if (all_complete) {"))]
        # The assembly-only fast path must contain no source probe at all.
        self.assertNotIn("probe_segment_source", fast)
        self.assertIn("s8_existing_file_size(partial)", fast)
        # Phase 4 moved the incomplete-resume check to the saved-offset
        # resume probe; the assembly-only fast path must still precede it.
        self.assertLess(block.index("if (all_complete)"),
                        block.index("probe_resume_source_result"))
        self.assertIn("the completed partial is missing or has the wrong size",
                      block)

    def test_error_presentation_is_decoupled_from_progress_window(self):
        block = self.region("void refresh_progress(Store& native",
                            "bool start(long long id, const std::wstring& origin = L\"queue\");")
        error = block.index('if (row.status == L"error")')
        window_gate = block.index("if (existing == progress_windows.end())")
        self.assertLess(error, window_gate)
        self.assertIn("pending_error_prompts.push_back(row.id);", block[error:])
        self.assertNotIn("show_download_error(this, row);", block)
        self.assertIn("if (!error_rows_seeded)", block)
        self.assertIn("error_shown.insert(row.id)", block)

    def test_context_menu_orders_refresh_between_remove_and_stop(self):
        block = self.region(
            "// Order/labels/enabled states follow Python _context_menu",
            "bool assignable = false;")
        remove = block.index('ID_REMOVE, L"Remove"')
        refresh = block.index(
            'ID_REFRESH_ADDRESS, L"Refresh download address"')
        self.assertLess(remove, refresh)
        self.assertLess(refresh, block.index('ID_RESUME, L"Resume Download"'))
        self.assertLess(refresh, block.index('ID_PAUSE, L"Stop Download"'))
        self.assertEqual(block.count("ID_REFRESH_ADDRESS"), 1)

    def test_resumed_for_error_marker_lifecycle(self):
        self.assertGreaterEqual(self.text.count("resumed_for_error.insert"), 3)
        self.assertIn(
            'if (row.status == L"completed") resumed_for_error.erase(row.id);',
            self.text)