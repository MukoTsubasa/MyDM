"""Crash-and-resume and slow-link progress tests for the native transfer.

Both use a loopback throttled range server and a disposable SQLite database.
Windows-only: set MYDM_NATIVE_TEST_EXE to an isolated native build.
"""
import hashlib
import os
import pathlib
import random
import re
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


def make_body(size, seed):
    return bytes((i * seed + 17) % 256 for i in range(size))


class ThrottledOrigin(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        header = self.headers.get("Range", "")
        match = re.fullmatch(r"bytes=(\d+)-(\d*)", header)
        start = int(match[1]) if match else 0
        end = int(match[2]) if match and match[2] else self.server.size - 1
        end = min(end, self.server.size - 1)
        self.send_response(206 if match else 200)
        if match:
            self.send_header("Content-Range", f"bytes {start}-{end}/{self.server.size}")
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("ETag", self.server.etag)
        self.send_header("Accept-Ranges", "bytes")
        self.end_headers()
        position = start
        while position <= end:
            stop = min(position + self.server.chunk, end + 1)
            try:
                self.wfile.write(self.server.body[position:stop])
                self.wfile.flush()
            except OSError:
                return
            amount = stop - position
            with self.server.lock:
                self.server.served += amount
            position = stop
            time.sleep(amount / self.server.rate_per_connection)

    def log_message(self, *args):
        pass


@unittest.skipUnless(os.name == "nt" and EXE.is_file(),
                     "set MYDM_NATIVE_TEST_EXE to an isolated Windows build")
class NativeTransferResilienceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="mydm-resilience-")
        self.addCleanup(temp.cleanup)
        self.root = pathlib.Path(temp.name)
        self.db = self.root / "state.sqlite3"
        self.env = dict(os.environ, LOCALAPPDATA=temp.name, APPDATA=temp.name,
                        USERPROFILE=temp.name, TEMP=temp.name, TMP=temp.name)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), ThrottledOrigin)
        self.server.body = make_body(4 * MIB, 41)
        self.server.size = len(self.server.body)
        self.server.etag = '"resilience-v1"'
        self.server.rate_per_connection = 512 * 1024
        self.server.chunk = 16 * 1024
        self.server.served = 0
        self.server.lock = threading.Lock()
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_port}/file"
        self.assertEqual(self.invoke("--recover").returncode, 0)

    def invoke(self, *args):
        return subprocess.run((str(EXE), *map(str, args), str(self.db)),
                              env=self.env, capture_output=True, timeout=120)

    def add_job(self, target, threads):
        with closing(sqlite3.connect(self.db)) as db:
            with db:
                return db.execute(
                    "INSERT INTO native_jobs(url,filename,path,status,origin,"
                    "validator,size,done,threads) VALUES(?,?,?,'paused','manual',"
                    "?,?,0,?)",
                    (self.url, target.name, str(target), self.server.etag,
                     self.server.size, threads)).lastrowid

    def wait_served(self, baseline, amount, timeout=30):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self.server.lock:
                if self.server.served - baseline >= amount:
                    return True
            time.sleep(0.01)
        return False

    def test_crash_and_resume_hash(self):
        for threads in (1, 4, 8):
            for iteration in (0, 1):
                seed = threads * 100 + iteration
                rng = random.Random(seed)
                kill_at = rng.choice((MIB, 2 * MIB))
                with self.subTest(threads=threads, seed=seed, kill_at=kill_at):
                    target = self.root / f"crash-{threads}-{iteration}.bin"
                    job = self.add_job(target, threads)
                    with self.server.lock:
                        baseline = self.server.served
                    proc = subprocess.Popen(
                        (str(EXE), "--resume", str(job), str(self.db)),
                        env=self.env, stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL)
                    try:
                        if not self.wait_served(baseline, kill_at):
                            self.fail(f"seed={seed}: server did not reach "
                                      f"{kill_at} bytes before the process ended")
                        proc.kill()
                    finally:
                        proc.wait(timeout=20)
                    self.assertEqual(self.invoke("--recover").returncode, 0)
                    done = self.invoke("--resume", job)
                    self.assertEqual(done.returncode, 0,
                                     f"seed={seed}: {done.stderr!r}")
                    self.assertEqual(
                        hashlib.sha256(target.read_bytes()).hexdigest(),
                        hashlib.sha256(self.server.body).hexdigest(),
                        f"seed={seed}")

    def test_slow_link_committed_progress_gap(self):
        self.server.rate_per_connection = 16 * 1024  # 4 workers ~= 64 KiB/s
        target = self.root / "slow.bin"
        job = self.add_job(target, 4)
        trace_dir = self.root / "trace"
        trace_dir.mkdir()
        env = dict(self.env, MYDM_DOWNLOAD_TRACE="1",
                   MYDM_DOWNLOAD_TRACE_DIR=str(trace_dir))
        proc = subprocess.Popen(
            (str(EXE), "--resume", str(job), str(self.db)), env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        samples = []
        try:
            while proc.poll() is None:
                with closing(sqlite3.connect(self.db)) as db:
                    row = db.execute(
                        "SELECT done FROM native_jobs WHERE id=?", (job,)).fetchone()
                if row:
                    samples.append((time.monotonic(), row[0]))
                time.sleep(0.25)
        finally:
            rc = proc.wait(timeout=60)
        self.assertEqual(rc, 0)
        advances = [tick for i, (tick, done) in enumerate(samples)
                    if i == 0 or done > samples[i - 1][1]]
        self.assertGreaterEqual(len(advances), 2, samples)
        gaps = [b - a for a, b in zip(advances, advances[1:])]
        self.assertLessEqual(max(gaps), 1.5,
                             f"committed progress stalled for {max(gaps):.2f}s")
        trace = (trace_dir / "download-trace.log").read_text(encoding="utf-8")
        summary = [line for line in trace.splitlines()
                   if line.startswith("summary ")][-1]
        self.assertIn("buffered_peak=", summary)
        self.assertIn("max_commit_gap_ms=", summary)
        gap = int(re.search(r"max_commit_gap_ms=(\d+)", summary)[1])
        self.assertLessEqual(gap, 1500, summary)
        buffered = int(re.search(r"buffered_peak=(\d+)", summary)[1])
        self.assertLess(buffered, 512 * 1024, summary)
        for forbidden in ("http://", "https://", "Cookie", "Authorization",
                          "token=", str(self.root)):
            self.assertNotIn(forbidden, trace)


if __name__ == "__main__":
    unittest.main()
