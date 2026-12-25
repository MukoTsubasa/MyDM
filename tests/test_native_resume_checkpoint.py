"""Exercise persisted native checkpoints across separate CLI processes."""
import os
import pathlib
import re
import sqlite3
import subprocess
import tempfile
import threading
import unittest
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


EXE = pathlib.Path(os.environ.get("MYDM_NATIVE_TEST_EXE") or
                   pathlib.Path(__file__).resolve().parents[1] / "native/out/MyDMNative.exe")
BODY = bytes(range(251)) * 1024
ETAG = '"checkpoint-v1"'


class CheckpointHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        header = self.headers.get("Range", "")
        self.server.requests.append((header, self.headers.get("If-Range", "")))
        if self.path == "/refuse":
            self.send_error(403)
            return
        match = re.fullmatch(r"bytes=(\d+)-(\d*)", header)
        start = int(match[1]) if match else 0
        end = int(match[2]) if match and match[2] else len(BODY) - 1
        self.send_response(206 if match else 200)
        if match:
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(BODY)}")
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("ETag", ETAG)
        self.end_headers()
        if not match and self.path == "/interrupt":
            # Close well before the announced length. The second process
            # must use the prefix that the first one actually flushed.
            self.wfile.write(BODY[:100003])
            self.close_connection = True
            return
        self.wfile.write(BODY[start:end + 1])

    def log_message(self, *args):
        pass


@unittest.skipUnless(os.name == "nt" and EXE.is_file(), "native preview unavailable")
class NativeResumeCheckpointTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = pathlib.Path(temp.name)
        self.db = self.root / "native.sqlite3"
        self.env = dict(os.environ, LOCALAPPDATA=temp.name, APPDATA=temp.name,
                        USERPROFILE=temp.name)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), CheckpointHandler)
        self.server.requests = []
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.assertEqual(self.invoke("--recover"), 0)

    def invoke(self, *args):
        return subprocess.run([EXE, *map(str, args), self.db], env=self.env,
                              timeout=25).returncode

    def test_interrupted_response_retries_from_checkpoint_in_process(self):
        # 7661853's connect loop resumes a truncated response in the same
        # process. The retry must reuse the flushed prefix AND its validator:
        # a full GET would also complete, so the plain Range request is the
        # evidence that the checkpoint identity survived the interruption.
        # Phase 4 sends Range without If-Range.
        target = self.root / "resume.bin"
        self.assertEqual(self.invoke("--download", self.base + "/interrupt", target), 0)
        self.assertEqual(target.read_bytes(), BODY)
        self.assertTrue(any(
            header.startswith("bytes=") and header != "bytes=0-0" and
            if_range == ""
            for header, if_range in self.server.requests),
            self.server.requests)
        with closing(sqlite3.connect(self.db)) as db:
            status, done, total, validator = db.execute(
                "SELECT status,done,size,validator FROM native_jobs").fetchone()
        self.assertEqual((status, done, total, validator),
                         ("completed", len(BODY), len(BODY), ETAG))

    def test_segment_reset_failure_keeps_old_file_and_cursors(self):
        target = self.root / "truncated.bin"
        partial = target.with_suffix(".bin.part")
        partial.write_bytes(b"old file")
        half = len(BODY) // 2
        with closing(sqlite3.connect(self.db)) as db:
            job = db.execute(
                "INSERT INTO native_jobs(url,path,filename,status,origin,validator,"
                "size,done) VALUES(?,?,?,'paused','manual',?,?,?)",
                (self.base + "/full", str(target), target.name, ETAG,
                 len(BODY), len(BODY))).lastrowid
            db.executemany("INSERT INTO native_segments(job_id,idx,start,end,current) "
                           "VALUES(?,?,?,?,?)",
                           # Keep one segment incomplete: a fully
                           # checked-out set with a short partial is a
                           # bounded integrity error now (no probe/reset).
                           [(job, 0, 0, half - 1, half),
                            (job, 1, half, len(BODY) - 1, half)])
            db.execute("CREATE TRIGGER refuse_reset BEFORE UPDATE ON native_segments "
                       "BEGIN SELECT RAISE(ABORT,'reset failed'); END")
            db.commit()
        self.assertEqual(self.invoke("--resume", job), 4)
        self.assertFalse(target.exists())
        self.assertEqual(partial.read_bytes(), b"old file")
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT current FROM native_segments ORDER BY idx"
                                        ).fetchall(), [(half,), (half,)])
            db.execute("DROP TRIGGER refuse_reset")
        self.assertEqual(self.invoke("--resume", job), 0)
        self.assertEqual(target.read_bytes(), BODY)

    def test_untrusted_prefix_never_spliced_or_erased_by_refusal(self):
        for index, (total, done, validator, path) in enumerate([
            (0, 8, ETAG, "/full"),
            (len(BODY), 0, ETAG, "/full"),
            (len(BODY), 5, ETAG, "/full"),
            (len(BODY), 12, ETAG, "/full"),
            (len(BODY), 8, "W/" + ETAG, "/full"),
            (len(BODY), 8, "", "/full"),
            (len(BODY), 8, "", "/refuse"),
        ]):
            with self.subTest(total=total, done=done, validator=validator, path=path):
                target = self.root / f"job-{index}.bin"
                partial = target.with_suffix(".bin.part")
                partial.write_bytes(b"old-data")
                with closing(sqlite3.connect(self.db)) as db:
                    job = db.execute(
                        "INSERT INTO native_jobs(url,path,filename,status,origin,validator,"
                        "size,done) VALUES(?,?,?,'paused','manual',?,?,?)",
                        (self.base + path, str(target), target.name, validator,
                         total, done)).lastrowid
                    db.commit()
                self.server.requests.clear()
                rc = self.invoke("--resume", job)
                self.assertEqual(self.server.requests, [("", "")])
                if path == "/refuse":
                    self.assertEqual(rc, 4)
                    self.assertFalse(target.exists())
                    self.assertEqual(partial.read_bytes(), b"old-data")
                else:
                    self.assertEqual(rc, 0)
                    self.assertEqual(target.read_bytes(), BODY)

    def _insert_paused_full_row(self, target, done, size):
        with closing(sqlite3.connect(self.db)) as db:
            job = db.execute(
                "INSERT INTO native_jobs(url,path,filename,status,origin,"
                "size,done) VALUES(?,?,?,'paused','manual',?,?)",
                (self.base + "/full", str(target), target.name, size,
                 done)).lastrowid
            db.commit()
        return job

    def test_resume_with_complete_partial_and_existing_target_is_idempotent(self):
        target = self.root / "already.bin"
        target.write_bytes(BODY)
        partial = self.root / "already.bin.part"
        partial.write_bytes(BODY)
        job = self._insert_paused_full_row(target, len(BODY), len(BODY))
        self.assertEqual(self.invoke("--resume", job), 0)
        self.assertEqual(target.read_bytes(), BODY)
        self.assertFalse(partial.exists())
        with closing(sqlite3.connect(self.db)) as db:
            status, path = db.execute(
                "SELECT status,path FROM native_jobs WHERE id=?",
                (job,)).fetchone()
        self.assertEqual(status, "completed")
        self.assertEqual(pathlib.Path(path), target)

    def test_resume_never_overwrites_a_different_existing_target(self):
        target = self.root / "keep.bin"
        target.write_bytes(b"unrelated")
        partial = self.root / "keep.bin.part"
        partial.write_bytes(BODY)
        job = self._insert_paused_full_row(target, len(BODY), len(BODY))
        self.assertEqual(self.invoke("--resume", job), 4)
        self.assertEqual(target.read_bytes(), b"unrelated")
        self.assertEqual(partial.read_bytes(), BODY)
        with closing(sqlite3.connect(self.db)) as db:
            status, code = db.execute(
                "SELECT status,error_code FROM native_jobs WHERE id=?",
                (job,)).fetchone()
        self.assertEqual((status, code), ("error", "IO"))
