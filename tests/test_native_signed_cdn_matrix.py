"""Behaviour-matrix tests for the signed-CDN loopback fixture.

Every origin is loopback and no real site is named. The standard build covers
manual jobs; captured-provenance cases use the compile-time private-host
fixture from tests/native_capture_fixture.py.
"""
import hashlib
import os
import pathlib
import sqlite3
import subprocess
import tempfile
import time
import unittest
from contextlib import closing

from tests import native_capture_fixture
from tests.support import signed_cdn_fixture as fixture

ROOT = pathlib.Path(__file__).resolve().parents[1]
EXE = pathlib.Path(os.environ.get("MYDM_NATIVE_TEST_EXE",
                                 ROOT / "native" / "out" / "MyDMNative.exe"))
SIX_MB = fixture.SIX_MB
ETAG = fixture.ETAG


class MatrixBase(unittest.TestCase):
    def setUp(self):
        isolated = pathlib.Path(tempfile.gettempdir()) / "opencode"
        self.temp = tempfile.TemporaryDirectory(
            prefix="mydm-cdn-matrix-",
            dir=str(isolated) if isolated.is_dir() else None)
        self.addCleanup(self.temp.cleanup)
        self.root = pathlib.Path(self.temp.name)
        self.env = os.environ.copy()
        for key in ("APPDATA", "LOCALAPPDATA", "USERPROFILE", "TEMP", "TMP"):
            folder = self.root / key
            folder.mkdir()
            self.env[key] = str(folder)
        self.db = self.root / "state.sqlite3"
        created = subprocess.run([str(EXE), "--recover", str(self.db)],
                                 env=self.env, capture_output=True, timeout=30)
        self.assertEqual(created.returncode, 0, created.stderr)

    def start(self, mode):
        self.server = fixture.make_server(mode=mode)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        return self.server

    def counters(self):
        return fixture.counters(self.server)

    def insert_job(self, url, filename, *, origin="manual", source_url="",
                   headers="", size=0, validator="", threads=1, done=0,
                   origin_headers="", origin_cookies=""):
        path = self.root / "downloads" / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.db)) as conn:
            cursor = conn.execute(
                "INSERT INTO native_jobs(url,filename,path,status,source_url,"
                "origin,headers,size,validator,threads,done) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (url, filename, str(path), "paused", source_url, origin,
                 headers, size, validator, threads, done))
            job = cursor.lastrowid
            if origin_headers:
                conn.execute(
                    "INSERT OR REPLACE INTO native_settings(key,value) VALUES(?,?)",
                    (f"capture_origin_headers_{job}", origin_headers))
            if origin_cookies:
                conn.execute(
                    "INSERT OR REPLACE INTO native_settings(key,value) VALUES(?,?)",
                    (f"capture_origin_cookies_{job}", origin_cookies))
            conn.commit()
        return job

    def job(self, job_id):
        with closing(sqlite3.connect(self.db)) as conn:
            conn.row_factory = sqlite3.Row
            return conn.execute("SELECT * FROM native_jobs WHERE id=?",
                                (job_id,)).fetchone()

    def resume(self, job_id, *, private=False):
        exe = native_capture_fixture.private_host_fixture() if private else EXE
        env = dict(self.env)
        if private:
            env["MYDM_NATIVE_ALLOW_PRIVATE_HOSTS"] = "1"
        return subprocess.run([str(exe), "--resume", str(job_id), str(self.db)],
                              env=env, capture_output=True, timeout=240)

    def assert_completed(self, job_id, result):
        row = self.job(job_id)
        self.assertEqual(result.returncode, 0,
                         f"{result.stderr!r} row={dict(row)}")
        self.assertEqual(row["status"], "completed", dict(row))
        final = pathlib.Path(row["path"])
        self.assertEqual(
            hashlib.sha256(final.read_bytes()).hexdigest(),
            hashlib.sha256(self.server.body).hexdigest())

    def watch_headers(self):
        return f"Referer: {fixture.watch_url(self.server)}\r\n"

    def enable_trace(self):
        folder = self.root / "trace"
        folder.mkdir()
        self.env["MYDM_DOWNLOAD_TRACE"] = "1"
        self.env["MYDM_DOWNLOAD_TRACE_DIR"] = str(folder)
        return folder

    def max_trace_value(self, folder, prefix):
        best = 0
        for path in folder.glob("download-trace*.log"):
            for line in path.read_text(errors="replace").splitlines():
                for part in line.split():
                    if part.startswith(prefix):
                        best = max(best, int(part.split("=", 1)[1]))
        return best

    def max_step_down(self, folder):
        return self.max_trace_value(folder, "step_down=")


@unittest.skipUnless(os.name == "nt" and EXE.is_file(),
                     "needs Windows and a native build")
class SignedCdnMatrixTests(MatrixBase):
    def test_m2_captured_cookie_only_reaches_durable_origin(self):
        self.start(fixture.Mode(cookie_gate=True))
        watch = fixture.watch_url(self.server)
        job = self.insert_job(fixture.durable_url(self.server), "cookie.mp4",
                              origin="captured", source_url=watch,
                              origin_headers=f"Referer: {watch}\r\n",
                              origin_cookies="fixture=1", threads=4)
        result = self.resume(job, private=True)
        self.assert_completed(job, result)
        counts = self.counters()
        self.assertEqual(counts.get("durable_no_cookie", 0), 0, counts)
        self.assertEqual(counts.get("cdn_cookie_seen", 0), 0, counts)

    def test_m4_ua_origin_positive(self):
        self.start(fixture.Mode(require_ua_origin=True))
        headers = self.watch_headers() + \
            f"Origin: http://127.0.0.1:{self.server.server_port}\r\n"
        job = self.insert_job(fixture.durable_url(self.server), "ua-ok.mp4",
                              headers=headers, threads=2)
        result = self.resume(job)
        self.assert_completed(job, result)
        counts = self.counters()
        self.assertGreater(counts.get("cdn_ua_origin_ok", 0), 0, counts)
        self.assertEqual(counts.get("cdn_bad_ua_origin", 0), 0, counts)

    def test_m4_ua_origin_negative_control(self):
        self.start(fixture.Mode(require_ua_origin=True))
        job = self.insert_job(fixture.durable_url(self.server), "ua-bad.mp4",
                              headers=self.watch_headers(), threads=2)
        result = self.resume(job)
        row = self.job(job)
        self.assertNotEqual(row["status"], "completed", dict(row))
        self.assertEqual(result.returncode, 4, f"{result.stderr!r}")
        self.assertGreater(self.counters().get("cdn_bad_ua_origin", 0), 0)

    @unittest.skip("per-connection signed-link re-resolution is not implemented; "
                   "the app fails closed with NEEDS_REFRESH and keeps the partial")
    def test_m3_single_use_token_recovers(self):
        self.start(fixture.Mode(single_use_token=True))
        job = self.insert_job(fixture.durable_url(self.server), "single.mp4",
                              source_url=fixture.watch_url(self.server),
                              headers=self.watch_headers(), threads=4)
        result = self.resume(job)
        self.assert_completed(job, result)
        self.assertGreater(self.counters().get("cdn_reused", 0), 0)

    def test_m5_multi_hop_keeps_referer_on_every_hop(self):
        self.start(fixture.Mode(multi_hop=True))
        job = self.insert_job(fixture.durable_url(self.server), "hops.mp4",
                              headers=self.watch_headers(), threads=2)
        result = self.resume(job)
        self.assert_completed(job, result)
        counts = self.counters()
        self.assertGreater(counts.get("hop_hits", 0), 0, counts)
        self.assertEqual(counts.get("hop_no_referer", 0), 0, counts)

    def test_m6_no_validators_captured_stream_resumes(self):
        self.start(fixture.Mode(no_validators=True))
        watch = fixture.watch_url(self.server)
        job = self.insert_job(fixture.durable_url(self.server), "noval.mp4",
                              origin="captured", source_url=watch,
                              origin_headers=f"Referer: {watch}\r\n",
                              threads=8)
        result = self.resume(job, private=True)
        self.assert_completed(job, result)
        self.assertGreater(self.counters().get("cdn_hits", 0), 0)

    def test_m7_ignored_range_refuses_restart_and_keeps_partial(self):
        self.start(fixture.Mode(ignore_range=True))
        target = self.root / "downloads" / "ignored.bin"
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_name(target.name + ".part")
        partial.write_bytes(b"x" * 1000)
        job = self.insert_job(fixture.durable_url(self.server), target.name,
                              headers=self.watch_headers(), size=SIX_MB,
                              validator=ETAG, threads=1, done=1000)
        result = self.resume(job)
        row = self.job(job)
        # A 200 for the ranged resume is retried twice, then requires user
        # approval before restarting from zero. CLI has no prompt, so it
        # refuses, records RESUME_UNSUPPORTED, and preserves the partial.
        self.assertEqual(result.returncode, 4, f"{result.stderr!r}")
        self.assertEqual(row["status"], "error", dict(row))
        self.assertEqual(row["error_code"], "RESUME_UNSUPPORTED", dict(row))
        self.assertEqual(partial.read_bytes(), b"x" * 1000)
        self.assertFalse(target.exists())
        self.assertGreaterEqual(self.counters().get("cdn_hits", 0), 1)

    def test_m8_connection_cap_is_bounded_and_completes(self):
        # Throttle so the eight workers reliably overlap the two-connection
        # cap; otherwise a fast loopback run can serialize them and never
        # exercise the 429 path this test is about.
        self.start(fixture.Mode(connection_cap=2, throttle_bps=2 * 1024 * 1024))
        job = self.insert_job(fixture.durable_url(self.server), "cap.mp4",
                              headers=self.watch_headers(), threads=8)
        result = self.resume(job)
        self.assert_completed(job, result)
        self.assertGreater(self.counters().get("cdn_429", 0), 0)
        self.assertLessEqual(self.server.peak, 3)

    def test_m9_mid_transfer_drop_reconnects(self):
        self.start(fixture.Mode(drop_after=1024 * 1024))
        job = self.insert_job(fixture.durable_url(self.server), "drop.mp4",
                              headers=self.watch_headers(), threads=4)
        result = self.resume(job)
        self.assert_completed(job, result)
        self.assertEqual(self.counters().get("drops", 0), 1)

    def test_m13_connection_cap_403_is_busy_not_expiry(self):
        # A per-connection CDN limit answered with 403 (no Retry-After) while
        # admitted workers keep downloading: the job finishes intact, never
        # reports expiry, and the host ceiling steps down.
        self.start(fixture.Mode(connection_cap=2, cap_refusal_403=True,
                                throttle_bps=2 * 1024 * 1024))
        trace = self.enable_trace()
        job = self.insert_job(fixture.durable_url(self.server), "cap403.mp4",
                              headers=self.watch_headers(), threads=8)
        result = self.resume(job)
        self.assert_completed(job, result)
        counts = self.counters()
        self.assertGreater(counts.get("cdn_403_cap", 0), 0, counts)
        row = self.job(job)
        self.assertNotEqual(row["error_code"], "NEEDS_REFRESH", dict(row))
        trace_text = "\n".join(p.read_text(errors="replace")
                               for p in trace.glob("download-trace*.log"))
        self.assertGreaterEqual(self.max_step_down(trace), 1, trace_text)

    def test_m14_stalled_403_is_expired_and_refreshes(self):
        # Every segment request is refused for a window: no worker receives
        # data, the whole-download clock stalls, and the refusal becomes
        # expiry (the job already has saved bytes) -> the source page is
        # reopened and the job finishes intact.
        self.start(fixture.Mode(refuse_segments_for=20.0, no_etag=True))
        trace = self.enable_trace()
        watch = fixture.watch_url(self.server)
        job = self.insert_job(fixture.durable_url(self.server), "stalled403.mp4",
                              headers=f"Referer: {watch}\r\n", size=SIX_MB,
                              validator=fixture.LM, threads=4, done=1024 * 1024)
        target = self.root / "downloads" / "stalled403.mp4"
        with open(target.with_name(target.name + ".part"), "wb") as partial:
            partial.write(self.server.body[:1024 * 1024])
            partial.truncate(SIX_MB)
        with closing(sqlite3.connect(self.db)) as conn:
            step = SIX_MB // 4
            conn.executemany(
                "INSERT INTO native_segments(job_id,idx,start,end,current) "
                "VALUES(?,?,?,?,?)",
                [(job, 0, 0, step - 1, 1024 * 1024),
                 (job, 1, step, 2 * step - 1, step),
                 (job, 2, 2 * step, 3 * step - 1, 2 * step),
                 (job, 3, 3 * step, SIX_MB - 1, 3 * step)])
            conn.commit()
        result = self.resume(job)
        self.assert_completed(job, result)
        counts = self.counters()
        self.assertGreater(counts.get("cdn_403_segments", 0), 0, counts)
        self.assertGreater(counts.get("page_hits", 0), 0, counts)
        # The refresh happened inside the run (gate allowed it), not only as
        # the post-run fallback.
        self.assertGreaterEqual(self.max_trace_value(trace, "mid_refresh="), 1)

    def test_m15_403_with_retry_after_waits_and_completes(self):
        # An explicit Retry-After always means busy, never expiry, and the
        # wait is honoured.
        self.start(fixture.Mode(retry_after_once=2))
        started = time.monotonic()
        job = self.insert_job(fixture.durable_url(self.server), "retryafter.mp4",
                              headers=self.watch_headers(), threads=4)
        result = self.resume(job)
        elapsed = time.monotonic() - started
        self.assert_completed(job, result)
        self.assertGreater(self.counters().get("cdn_403_retry_after", 0), 0)
        self.assertGreaterEqual(elapsed, 2.0)

    def test_m10_token_expiry_recovers_via_durable_link(self):
        self.start(fixture.Mode(token_ttl=2, throttle_bps=128 * 1024))
        job = self.insert_job(fixture.durable_url(self.server), "expiry.mp4",
                              headers=self.watch_headers(), threads=4)
        result = self.resume(job)
        self.assert_completed(job, result)
        counts = self.counters()
        self.assertGreater(counts.get("cdn_expired", 0) +
                           counts.get("cdn_expired_mid", 0), 0, counts)
        # Recovery re-resolved the durable link (the source page is not
        # necessarily re-fetched for a still-known durable URL).
        self.assertGreater(counts.get("durable_hits", 0), 0, counts)

    def test_m11_non_static_page_fails_closed(self):
        self.start(fixture.Mode(static_page=False))
        target = self.root / "downloads" / "nostatic.bin"
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_name(target.name + ".part")
        partial.write_bytes(b"p" * 1000)
        job = self.insert_job(fixture.expired_url(self.server), target.name,
                              headers=self.watch_headers(), size=SIX_MB,
                              validator=ETAG, threads=1, done=1000)
        result = self.resume(job)
        row = self.job(job)
        self.assertNotEqual(row["status"], "completed", dict(row))
        self.assertEqual(result.returncode, 4, f"{result.stderr!r}")
        self.assertEqual(partial.read_bytes(), b"p" * 1000)

    @unittest.skip("M12 tokenised HLS needs the HLS re-resolution path; "
                   "not wired into this fixture yet")
    def test_m12_tokenised_hls(self):
        pass

    def test_private_host_hook_is_compile_time_only(self):
        main = (ROOT / "native" / "main.cpp").read_text(encoding="utf-8")
        start = main.index("bool allow_private_validation_skip()")
        block = main[start:main.index("bool pinned_transfer_probe(", start)]
        self.assertIn("#ifdef MYDM_PRIVATE_HOST_FIXTURES", block)
        self.assertLess(block.index("#ifdef MYDM_PRIVATE_HOST_FIXTURES"),
                        block.index('MYDM_NATIVE_ALLOW_PRIVATE_HOSTS'))
        if EXE.is_file():
            self.assertNotIn(b"MYDM_NATIVE_ALLOW_PRIVATE_HOSTS",
                             EXE.read_bytes())


if __name__ == "__main__":
    unittest.main()
