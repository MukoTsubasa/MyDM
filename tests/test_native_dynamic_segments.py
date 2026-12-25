"""S7: dynamic segmentation (tail stealing), reset invalidation and
changed-thread-count resume.

These tests run an isolated native build supplied through
``MYDM_NATIVE_TEST_EXE`` against a loopback HTTP fixture and a disposable
SQLite database, so no installed app, database, download, partial or Python
backup is touched. Build the executable into a private sentinel directory::

    set MYDM_NATIVE_TEST_EXE=D:\\mydm-s7-dynamic-<GUID>\\MyDMNative.exe
    set TEMP=D:\\mydm-s7-dynamic-<GUID>\\temp
    set TMP=D:\\mydm-s7-dynamic-<GUID>\\temp
    set ZIG_GLOBAL_CACHE_DIR=D:\\mydm-s7-dynamic-<GUID>\\zig-cache
    python -m unittest tests.test_native_dynamic_segments -v

The fixture owns a server-side set of active byte ranges: any request whose
range intersects a range still being served is recorded as a violation (the
handler watches the client socket, so a paused donor leaves the set as soon
as its connection closes). Final bytes are always compared by hash, and the
persisted segment table is checked for partition/ownership/done-sum validity.

Not deterministically reachable from outside: a donor whose committed cursor
is old_end+1 exactly when the pause lands. It is guarded in Store::split_segment
(cursor > old_end is rejected, the CAS rolls back and the slot is cooled down
until it makes progress again); the failed-CAS test below exercises the same
rollback path with a database trigger.
"""

import hashlib
import json
import os
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
import select
import socket
import sqlite3
import subprocess
import tempfile
import threading
import time
import unittest


EXE = Path(os.environ.get("MYDM_NATIVE_TEST_EXE", "missing-native-test-exe"))
ETAG = '"s7-dynamic-v1"'
ETAG2 = '"s7-dynamic-v2"'
CHUNK = 16 * 1024
MIB = 1024 * 1024


def make_body(size, seed):
    return bytes((i * seed + 11) % 256 for i in range(size))


class Origin(BaseHTTPRequestHandler):
    """Range server with per-request range ownership and timing records."""

    protocol_version = "HTTP/1.1"

    def _client_closed(self):
        try:
            readable, _, _ = select.select([self.connection], [], [], 0)
            if not readable:
                return False
            return self.connection.recv(1, socket.MSG_PEEK) == b""
        except OSError:
            return True

    def do_GET(self):
        header = self.headers.get("Range", "")
        match = re.fullmatch(r"bytes=(\d+)-(\d*)", header)
        start = int(match[1]) if match else 0
        end = int(match[2]) if match and match[2] else self.server.size - 1
        end = min(end, self.server.size - 1)
        token = object()
        with self.server.lock:
            # Flip to the second representation exactly when a helper request
            # (a start that is not an initial boundary) proves a split exists;
            # from then on /file redirects to /file2 so the client reprobes a
            # changed validator and runs its restart-zero reset path.
            if (self.server.switch_on_split and self.server.generation == 1 and
                    start > 0 and start not in self.server.boundaries):
                self.server.generation = 2
                self.server.redirect_mode = True
            redirect = self.server.redirect_mode and self.path == "/file"
            if not redirect:
                for other_start, other_end in self.server.active_ranges.values():
                    if not (end < other_start or start > other_end):
                        self.server.overlaps.append(
                            (start, end, other_start, other_end))
                self.server.active_ranges[token] = (start, end)
                self.server.active += 1
                self.server.peak = max(self.server.peak, self.server.active)
            self.server.requests.append(
                {"range": header, "start": start, "end": end, "path": self.path})
        try:
            if redirect:
                self.send_response(302)
                self.send_header("Location", "/file2")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            body, etag = ((self.server.body2, self.server.etag2)
                          if self.path == "/file2"
                          else (self.server.body, self.server.etag))
            self.send_response(206 if match else 200)
            if match:
                self.send_header(
                    "Content-Range", f"bytes {start}-{end}/{self.server.size}")
            self.send_header("ETag", etag)
            self.send_header("Content-Length", str(end - start + 1))
            self.end_headers()
            position = start
            while position <= end:
                stop = min(position + CHUNK, end + 1)
                delay = (self.server.slow_delay
                         if position >= self.server.slow_from else 0)
                deadline = time.monotonic() + delay
                while time.monotonic() < deadline:
                    if self._client_closed():
                        return
                    time.sleep(0.001)
                if self._client_closed():
                    return
                self.wfile.write(body[position:stop])
                self.wfile.flush()
                position = stop
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass  # a paused donor closes its connection mid-response
        finally:
            if not redirect:
                with self.server.lock:
                    self.server.active_ranges.pop(token, None)
                    self.server.active -= 1

    def log_message(self, *_args):
        pass


@unittest.skipUnless(os.name == "nt" and EXE.is_file(),
                     "set MYDM_NATIVE_TEST_EXE to an isolated Windows build")
class DynamicSegmentTests(unittest.TestCase):
    def setUp(self):
        isolated = Path(tempfile.gettempdir()) / "opencode"
        self.temp = tempfile.TemporaryDirectory(
            prefix="mydm-s7-dynamic-", dir=isolated if isolated.is_dir() else None)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.env = os.environ.copy()
        for name in ("APPDATA", "LOCALAPPDATA", "USERPROFILE"):
            folder = self.root / name
            folder.mkdir()
            self.env[name] = str(folder)
        self.db = self.root / "state.sqlite3"
        run = subprocess.run((str(EXE), "--recover", str(self.db)),
                             env=self.env, capture_output=True, timeout=20)
        self.assertEqual(run.returncode, 0, run.stderr)

    # -- fixtures ---------------------------------------------------------
    def origin(self, size, slow_from=None, slow_delay=0.01,
               switch_on_split=False):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Origin)
        server.body = make_body(size, 37)
        server.body2 = make_body(size, 91)
        server.etag = ETAG
        server.etag2 = ETAG2
        server.size = size
        server.slow_from = size if slow_from is None else slow_from
        server.slow_delay = slow_delay
        server.switch_on_split = switch_on_split
        server.generation = 1
        server.redirect_mode = False
        server.boundaries = set()
        server.requests = []
        server.overlaps = []
        server.active_ranges = {}
        server.lock = threading.Lock()
        server.active = 0
        server.peak = 0
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def set_host_threads(self, limit):
        with closing(sqlite3.connect(self.db)) as db:
            with db:
                db.execute(
                    "INSERT OR REPLACE INTO native_settings(key,value) VALUES(?,?)",
                    ("host_threads", json.dumps({"*": limit})))

    def add_job(self, url, target, threads=4, size=0, done=0, validator="",
                segments=()):
        with closing(sqlite3.connect(self.db)) as db:
            with db:
                job = db.execute(
                    "INSERT INTO native_jobs(url,filename,path,status,origin,"
                    "validator,size,done,threads) "
                    "VALUES(?,?,?,'paused','manual',?,?,?,?)",
                    (url, target.name, str(target), validator, size, done,
                     threads)).lastrowid
                db.executemany(
                    "INSERT INTO native_segments(job_id,idx,start,end,current) "
                    "VALUES(?,?,?,?,?)", [(job, *row) for row in segments])
        return job

    def invoke(self, *args):
        return subprocess.run((str(EXE), *map(str, args), str(self.db)),
                              env=self.env, capture_output=True, timeout=120)

    def partial(self, target):
        return target.with_name(target.name + ".part")

    def url(self, server):
        return f"http://127.0.0.1:{server.server_port}/file"

    # -- assertions -------------------------------------------------------
    def assert_layout(self, job, size):
        """One exact partition: unique idx, ordered by start, no overlap,
        every committed cursor inside its own range, done == SUM == size."""
        with closing(sqlite3.connect(self.db)) as db:
            rows = db.execute(
                "SELECT idx,start,end,current FROM native_segments "
                "WHERE job_id=? ORDER BY start", (job,)).fetchall()
            done, total = db.execute(
                "SELECT done,size FROM native_jobs WHERE id=?", (job,)).fetchone()
        self.assertGreaterEqual(len(rows), 2)
        self.assertEqual(len({row[0] for row in rows}), len(rows))
        next_offset = committed = 0
        for _idx, start, end, current in rows:
            self.assertEqual(start, next_offset, rows)
            self.assertLessEqual(start, end)
            self.assertGreaterEqual(current, start)
            self.assertLessEqual(current, end + 1)
            committed += current - start
            next_offset = end + 1
        self.assertEqual(next_offset, size)
        self.assertEqual(total, size)
        self.assertEqual(committed, size)
        self.assertEqual(done, size)

    def assert_no_range_overlap(self, server):
        self.assertEqual(server.overlaps, [],
                         "two requests owned the same byte range at once")

    def assert_bytes(self, target, body):
        data = target.read_bytes()
        self.assertEqual(hashlib.sha256(data).hexdigest(),
                         hashlib.sha256(body).hexdigest())

    def segment_count(self, job):
        with closing(sqlite3.connect(self.db)) as db:
            return db.execute("SELECT count(*) FROM native_segments "
                              "WHERE job_id=?", (job,)).fetchone()[0]

    # -- tests ------------------------------------------------------------
    def test_idle_worker_steals_tail_of_slow_final_segment(self):
        size = 8 * MIB
        # The slow tail must outlive the one-split-per-second cooldown, or the
        # single allowed split can land elsewhere and this assertion flakes.
        server = self.origin(size, slow_from=size - 2 * MIB, slow_delay=0.02)
        target = self.root / "dynamic.bin"
        self.set_host_threads(4)
        job = self.add_job(self.url(server), target, threads=4)
        run = self.invoke("--resume", job)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assert_bytes(target, server.body)
        self.assert_layout(job, size)
        count = self.segment_count(job)
        self.assertGreater(count, 4, "slow segment was never split")
        self.assertLessEqual(count, 32)
        boundaries = {size * i // 4 for i in range(4)}
        stolen = [r for r in server.requests
                  if r["start"] not in boundaries and r["start"] >= size - 2 * MIB]
        self.assertTrue(stolen, [r["range"] for r in server.requests])
        self.assert_no_range_overlap(server)

    def test_per_host_cap_bounds_workers(self):
        size = 2 * MIB
        server = self.origin(size, slow_from=0, slow_delay=0.005)
        target = self.root / "capped.bin"
        self.set_host_threads(2)
        job = self.add_job(self.url(server), target, threads=8)
        run = self.invoke("--resume", job)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assert_bytes(target, server.body)
        self.assert_layout(job, size)
        self.assertLessEqual(server.peak, 2)
        self.assertGreaterEqual(self.segment_count(job), 2)
        self.assert_no_range_overlap(server)

    def test_configured_threads_cap_bounds_workers(self):
        size = 4 * MIB
        server = self.origin(size, slow_from=0, slow_delay=0.004)
        target = self.root / "threads.bin"
        self.set_host_threads(8)
        job = self.add_job(self.url(server), target, threads=3)
        run = self.invoke("--resume", job)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assert_bytes(target, server.body)
        self.assert_layout(job, size)
        self.assertLessEqual(server.peak, 3)
        self.assert_no_range_overlap(server)

    def test_resume_with_more_threads_preserves_bytes(self):
        size = 8 * MIB
        half = size // 2
        committed = MIB
        server = self.origin(size, slow_from=committed)
        target = self.root / "more.bin"
        partial = self.partial(target)
        data = bytearray(size)
        data[:committed] = server.body[:committed]
        data[half:] = server.body[half:]
        partial.write_bytes(bytes(data))
        self.set_host_threads(6)
        job = self.add_job(
            self.url(server), target, threads=6, size=size,
            done=committed + half, validator=ETAG,
            segments=[(0, 0, half - 1, committed),
                      (1, half, size - 1, size)])
        run = self.invoke("--resume", job)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assert_bytes(target, server.body)
        self.assert_layout(job, size)
        for request in server.requests:
            if request["range"] == "bytes=0-0":
                continue  # the mandatory one-byte validator probe
            if request["end"] == request["start"]:
                continue  # Phase 4 resume probe at the saved offset
            self.assertGreaterEqual(request["start"], committed, request)
            self.assertLessEqual(request["end"], half - 1, request)
        self.assertGreater(self.segment_count(job), 2,
                           "extra connections never stole a tail")
        self.assert_no_range_overlap(server)

    def test_resume_with_fewer_threads_keeps_every_segment_claimable(self):
        size = 4 * MIB
        server = self.origin(size)
        target = self.root / "fewer.bin"
        partial = self.partial(target)
        quarter = size // 4
        data = bytearray(size)
        data[:quarter] = server.body[:quarter]
        partial.write_bytes(bytes(data))
        self.set_host_threads(2)
        job = self.add_job(
            self.url(server), target, threads=2, size=size, done=quarter,
            validator=ETAG,
            segments=[(0, 0, quarter - 1, quarter),
                      (1, quarter, 2 * quarter - 1, quarter),
                      (2, 2 * quarter, 3 * quarter - 1, 2 * quarter),
                      (3, 3 * quarter, size - 1, 3 * quarter)])
        run = self.invoke("--resume", job)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assert_bytes(target, server.body)
        self.assert_layout(job, size)
        for request in server.requests:
            if request["range"] == "bytes=0-0":
                continue
            self.assertGreaterEqual(request["start"], quarter, request)
        self.assert_no_range_overlap(server)

    def test_resume_accepts_shuffled_idx_layout(self):
        size = 4 * MIB
        server = self.origin(size)
        target = self.root / "shuffled.bin"
        partial = self.partial(target)
        quarter = size // 4
        data = bytearray(size)
        data[:quarter] = server.body[:quarter]
        partial.write_bytes(bytes(data))
        self.set_host_threads(2)
        job = self.add_job(
            self.url(server), target, threads=2, size=size, done=quarter,
            validator=ETAG,
            segments=[(7, 0, quarter - 1, quarter),
                      (2, quarter, 2 * quarter - 1, quarter),
                      (9, 2 * quarter, 3 * quarter - 1, 2 * quarter),
                      (5, 3 * quarter, size - 1, 3 * quarter)])
        run = self.invoke("--resume", job)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assert_bytes(target, server.body)
        self.assert_layout(job, size)
        self.assert_no_range_overlap(server)

    def test_failed_split_rolls_back_and_job_completes(self):
        size = 8 * MIB
        server = self.origin(size, slow_from=size - 2 * MIB)
        target = self.root / "cas.bin"
        self.set_host_threads(4)
        with closing(sqlite3.connect(self.db)) as db:
            with db:
                db.execute(
                    "CREATE TRIGGER refuse_split BEFORE UPDATE OF end "
                    "ON native_segments WHEN NEW.end < OLD.end "
                    "BEGIN SELECT RAISE(ABORT,'no split'); END")
        job = self.add_job(self.url(server), target, threads=4)
        run = self.invoke("--resume", job)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assert_bytes(target, server.body)
        self.assert_layout(job, size)
        self.assertEqual(self.segment_count(job), 4)  # no half-applied split

    def test_reset_during_dynamic_transfer_uses_new_representation(self):
        size = 8 * MIB
        server = self.origin(size, slow_from=size - 2 * MIB,
                             switch_on_split=True)
        server.boundaries = {size * i // 4 for i in range(4)}
        target = self.root / "reset.bin"
        self.set_host_threads(4)
        job = self.add_job(self.url(server), target, threads=4)
        run = self.invoke("--resume", job)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(server.generation, 2, "split never happened")
        self.assert_bytes(target, server.body2)
        self.assert_layout(job, size)


if __name__ == "__main__":
    unittest.main()
