"""Resume identity: unstable/flapping validators, real same-size changes,
transient probe failures, synthetic<->real switches and hard size changes.

Loopback only. Windows-only because it drives the native executable.
"""
import email.utils
import hashlib
import os
import pathlib
import sqlite3
import subprocess
import tempfile
import threading
import time
import unittest
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

EXE = pathlib.Path(os.environ.get("MYDM_NATIVE_TEST_EXE", "missing-native-test-exe"))
MIB = 1024 * 1024
SIZE = 4 * MIB
ETAG = '"resume-identity-v1"'


def make_body(size, seed):
    return bytes((i * seed + 23) % 256 for i in range(size))


class Origin(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        s = self.server
        with s.lock:
            s.serial += 1
            serial = s.serial
        if s.fail_once and not s.failed:
            s.failed = True
            self.send_response(429)
            self.send_header("Retry-After", "1")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = s.body
        total = len(body) + s.total_delta
        etag = f'"flap-{serial}"' if (s.flap or s.flap_etag) else s.saved_etag
        stamp = email.utils.formatdate(time.time() + serial, usegmt=True) \
            if s.flap else s.saved_stamp
        if serial <= s.no_validator_first:
            etag = stamp = ""
        match = None if s.ignore_range else \
            __import__("re").match(r"bytes=(\d+)-(\d*)", self.headers.get("Range", ""))
        if match and int(match[1]) > 0:
            with s.lock:
                if self.headers.get("If-Range"):
                    s.if_range_requests += 1
                else:
                    s.plain_nonzero += 1
        start = int(match[1]) if match else 0
        end = min(int(match[2]) if match and match[2] else len(body) - 1, len(body) - 1)
        self.send_response(206 if match else 200)
        if match:
            self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
        if etag:
            self.send_header("ETag", etag)
        if stamp:
            self.send_header("Last-Modified", stamp)
        self.send_header("Content-Length", str(end - start + 1))
        self.end_headers()
        position = start
        while position <= end:
            stop = min(position + 16384, end + 1)
            try:
                self.wfile.write(body[position:stop])
                self.wfile.flush()
            except OSError:
                return
            amount = stop - position
            position = stop
            with s.lock:
                s.served += amount
            time.sleep(amount / s.rate)

    def log_message(self, *args):
        pass


@unittest.skipUnless(os.name == "nt" and EXE.is_file(),
                     "set MYDM_NATIVE_TEST_EXE to an isolated Windows build")
class ResumeIdentityTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="mydm-resume-identity-")
        self.addCleanup(temp.cleanup)
        self.root = pathlib.Path(temp.name)
        self.db = self.root / "state.sqlite3"
        self.env = dict(os.environ, LOCALAPPDATA=temp.name, APPDATA=temp.name,
                        USERPROFILE=temp.name, TEMP=temp.name, TMP=temp.name)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Origin)
        self.server.body = make_body(SIZE, 31)
        self.server.body2 = make_body(SIZE, 67)
        self.server.saved_etag = ETAG
        self.server.saved_stamp = "Wed, 18 Nov 2026 23:41:52 GMT"
        self.server.flap = False
        self.server.flap_etag = False
        self.server.if_range_requests = 0
        self.server.plain_nonzero = 0
        self.server.ignore_range = False
        self.server.fail_once = False
        self.server.failed = False
        self.server.total_delta = 0
        self.server.no_validator_first = 0
        self.server.serial = 0
        self.server.served = 0
        self.server.rate = 256 * 1024
        self.server.lock = threading.Lock()
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_port}/file"
        self.assertEqual(self.invoke("--recover").returncode, 0)

    def invoke(self, *args):
        return subprocess.run((str(EXE), *map(str, args), str(self.db)),
                              env=self.env, capture_output=True, timeout=180)

    def job(self, job_id, row_factory=sqlite3.Row):
        with closing(sqlite3.connect(self.db)) as conn:
            if row_factory:
                conn.row_factory = row_factory
            return conn.execute("SELECT * FROM native_jobs WHERE id=?",
                                (job_id,)).fetchone()

    def add_job(self, *, done=0, validator=ETAG, segments=()):
        target = self.root / "downloads" / "file.bin"
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_name(target.name + ".part")
        if done and not partial.exists():
            partial.write_bytes(self.server.body[:done])
        with closing(sqlite3.connect(self.db)) as conn:
            job = conn.execute(
                "INSERT INTO native_jobs(url,filename,path,status,origin,"
                "validator,size,done,threads) VALUES(?,?,?,'paused','manual',"
                "?,?,?,4)",
                (self.url, target.name, str(target), validator, SIZE, done)).lastrowid
            conn.executemany(
                "INSERT INTO native_segments(job_id,idx,start,end,current) "
                "VALUES(?,?,?,?,?)", [(job, *row) for row in segments])
            conn.commit()
        return job, target, partial

    def wait_served(self, baseline, amount, timeout=30):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self.server.lock:
                if self.server.served - baseline >= amount:
                    return True
            time.sleep(0.01)
        return False

    def hash_ok(self, target):
        return hashlib.sha256(target.read_bytes()).hexdigest() == \
            hashlib.sha256(self.server.body).hexdigest()

    def test_flapping_validator_requires_confirmation_and_keeps_partial(self):
        job, target, partial = self.add_job()
        with self.server.lock:
            baseline = self.server.served
        proc = subprocess.Popen((str(EXE), "--resume", str(job), str(self.db)),
                                env=self.env, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
        try:
            self.assertTrue(self.wait_served(baseline, 2 * MIB))
            proc.kill()
        finally:
            proc.wait(timeout=20)
        self.assertEqual(self.invoke("--recover").returncode, 0)
        before = partial.read_bytes()
        self.assertTrue(before)
        saved_validator = self.job(job)["validator"]
        # Every later answer claims a different version tag for the same bytes.
        # The sample matches, but a CLI run has no prompt to approve adopting
        # the new validator, so the partial is preserved and the reason recorded.
        self.server.flap = True
        result = self.invoke("--resume", job)
        row = self.job(job)
        self.assertEqual(result.returncode, 4, f"{result.stderr!r} {dict(row)}")
        self.assertEqual(row["status"], "error", dict(row))
        self.assertEqual(row["error_code"], "RESUME_UNSUPPORTED", dict(row))
        self.assertIn("confirm", row["error_message"])
        self.assertEqual(row["validator"], saved_validator)
        self.assertEqual(partial.read_bytes(), before)
        self.assertFalse(target.exists())

    def test_etag_flap_with_stable_last_modified_skips_sampling(self):
        # A modern row already stores Last-Modified: edges disagreeing on the
        # ETag must not trigger byte sampling.
        job, target, _ = self.add_job(
            done=256 * 1024, validator=self.server.saved_stamp,
            segments=((0, 0, SIZE // 2 - 1, 256 * 1024),
                      (1, SIZE // 2, SIZE - 1, SIZE // 2)))
        self.server.flap_etag = True
        result = self.invoke("--resume", job)
        row = self.job(job)
        self.assertEqual(result.returncode, 0, f"{result.stderr!r} {dict(row)}")
        self.assertEqual(row["status"], "completed", dict(row))
        self.assertTrue(self.hash_ok(target))
        # Phase 4 resume requests always use plain Range (no If-Range).
        self.assertEqual(self.server.if_range_requests, 0)
        self.assertGreater(self.server.plain_nonzero, 0)

    def test_last_modified_differs_same_bytes_asks_and_cli_refuses(self):
        old_stamp = self.server.saved_stamp
        job, target, partial = self.add_job(
            done=256 * 1024, validator=old_stamp,
            segments=((0, 0, SIZE // 2 - 1, 256 * 1024),
                      (1, SIZE // 2, SIZE - 1, SIZE // 2)))
        before = partial.read_bytes()
        changed_stamp = "Thu, 19 Nov 2026 23:41:52 GMT"
        self.server.saved_stamp = changed_stamp
        result = self.invoke("--resume", job)
        row = self.job(job)
        self.assertEqual(result.returncode, 4, f"{result.stderr!r} {dict(row)}")
        self.assertEqual(row["status"], "error", dict(row))
        self.assertEqual(row["error_code"], "RESUME_UNSUPPORTED", dict(row))
        self.assertIn("confirm", row["error_message"])
        self.assertGreater(self.server.plain_nonzero, 0)  # sampling was used
        self.assertEqual(row["validator"], old_stamp)
        self.assertEqual(partial.read_bytes(), before)
        self.assertFalse(target.exists())

    def test_real_change_same_size_fails_sampling(self):
        job, target, partial = self.add_job(
            done=256 * 1024, validator=ETAG,
            segments=((0, 0, SIZE // 2 - 1, 256 * 1024),
                      (1, SIZE // 2, SIZE - 1, SIZE // 2)))
        before = partial.read_bytes()
        self.server.body = self.server.body2
        self.server.saved_etag = '"changed-representation"'
        result = self.invoke("--resume", job)
        row = self.job(job)
        self.assertEqual(result.returncode, 4, f"{result.stderr!r} {dict(row)}")
        self.assertEqual(row["error_code"], "INTEGRITY", dict(row))
        self.assertIn("source changed", row["error_message"])
        self.assertEqual(partial.read_bytes(), before)

    def test_transient_probe_failure_is_retried(self):
        self.server.fail_once = True
        # Store the stable Last-Modified identity the server advertises so
        # this scenario exercises the 429 retry without a validator change.
        job, target, _ = self.add_job(
            done=256 * 1024, validator=self.server.saved_stamp,
            segments=((0, 0, SIZE // 2 - 1, 256 * 1024),
                      (1, SIZE // 2, SIZE - 1, SIZE // 2)))
        result = self.invoke("--resume", job)
        row = self.job(job)
        self.assertEqual(result.returncode, 0, f"{result.stderr!r} {dict(row)}")
        self.assertEqual(row["status"], "completed", dict(row))
        self.assertTrue(self.hash_ok(target))

    def test_synthetic_saved_validator_vs_real_fresh(self):
        job, target, partial = self.add_job(
            done=256 * 1024, validator=f"size:{SIZE}",
            segments=((0, 0, SIZE // 2 - 1, 256 * 1024),
                      (1, SIZE // 2, SIZE - 1, SIZE // 2)))
        before = partial.read_bytes()
        result = self.invoke("--resume", job)
        row = self.job(job)
        self.assertEqual(result.returncode, 4, f"{result.stderr!r} {dict(row)}")
        self.assertEqual(row["status"], "error", dict(row))
        self.assertEqual(row["error_code"], "RESUME_UNSUPPORTED", dict(row))
        self.assertIn("confirm", row["error_message"])
        self.assertEqual(row["validator"], f"size:{SIZE}")
        self.assertEqual(partial.read_bytes(), before)
        self.assertFalse(target.exists())

    def test_range_ignoring_source_is_unverifiable(self):
        self.server.ignore_range = True
        self.server.saved_etag = '"different"'
        job, target, partial = self.add_job(
            done=256 * 1024, validator=ETAG,
            segments=((0, 0, SIZE // 2 - 1, 256 * 1024),
                      (1, SIZE // 2, SIZE - 1, SIZE // 2)))
        before = partial.read_bytes()
        result = self.invoke("--resume", job)
        row = self.job(job)
        # CLI has no prompt, so the unapproved restart is refused and recorded.
        self.assertEqual(result.returncode, 4, f"{result.stderr!r} {dict(row)}")
        self.assertEqual(row["error_code"], "RESUME_UNSUPPORTED", dict(row))
        self.assertIn("cannot resume", row["error_message"])
        self.assertEqual(partial.read_bytes(), before)

    def test_total_differs_is_hard_change(self):
        job, target, partial = self.add_job(
            done=256 * 1024, validator=ETAG,
            segments=((0, 0, SIZE // 2 - 1, 256 * 1024),
                      (1, SIZE // 2, SIZE - 1, SIZE // 2)))
        before = partial.read_bytes()
        self.server.total_delta = 4096
        result = self.invoke("--resume", job)
        row = self.job(job)
        # A 206 with a different total asks to restart; unapproved CLI refuses.
        self.assertEqual(result.returncode, 4, f"{result.stderr!r} {dict(row)}")
        self.assertEqual(row["error_code"], "RESUME_UNSUPPORTED", dict(row))
        self.assertIn("cannot resume", row["error_message"])
        self.assertEqual(partial.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
