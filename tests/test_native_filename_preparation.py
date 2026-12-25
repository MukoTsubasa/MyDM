"""S2: transfer preparation resolves an automatic name and a known size.

Source invariants pin the guards in ``native/main.cpp``.  The executable
checks use an isolated native build supplied through ``MYDM_NATIVE_TEST_EXE``
(never ``native/out``), temporary LOCALAPPDATA/APPDATA/USERPROFILE folders,
disposable SQLite databases, disposable partial files and loopback HTTP
servers.  Build the executable into a private sentinel directory with
TEMP/TMP and the Zig cache variables pointing inside it, then run:

    set MYDM_NATIVE_TEST_EXE=D:\\mydm-s2-name-size-<GUID>\\MyDMNative.exe
    python -m unittest tests.test_native_filename_preparation -v
"""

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

ROOT = pathlib.Path(__file__).resolve().parents[1]
MAIN = ROOT / "native" / "main.cpp"
EXE = pathlib.Path(os.environ.get("MYDM_NATIVE_TEST_EXE",
                                 "missing-native-test-exe"))
BODY = bytes(range(251)) * 4  # 1004 bytes: below the segmented threshold
ETAG = '"s2-v1"'


class PrepHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.requests.append(
            (self.path, self.headers.get("Range", ""),
             self.headers.get("If-Range", "")))
        if self.headers.get("Authorization"):
            self.server.received_auth.append(
                (self.path, self.headers.get("Authorization")))
        if self.server.redirect_to and self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", self.server.redirect_to)
            self.end_headers()
            return
        if self.server.require_auth and not self.headers.get("Authorization"):
            body = b"login page"
            self.send_response(401)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Content-Disposition",
                             'attachment; filename="login.html"')
            self.end_headers()
            self.wfile.write(body)
            return
        if self.server.mode == "fail":
            self.send_error(500)
            return
        match = re.fullmatch(r"bytes=(\d+)-(\d*)", self.headers.get("Range", ""))
        if match:
            start = int(match.group(1))
            end = int(match.group(2)) if match.group(2) else len(BODY) - 1
            end = min(end, len(BODY) - 1)
            if self.server.mode == "fail-transfer" and start == 0 and end == 15:
                end = min(15, len(BODY) - 1)
            elif self.server.mode == "fail-transfer":
                self.send_error(500)
                return
            self.send_response(206)
            self.send_header("Content-Range",
                             f"bytes {start}-{end}/{len(BODY)}")
            self.send_header("Content-Length", str(end - start + 1))
            self.send_header("ETag", ETAG)
            if self.server.disposition:
                self.send_header("Content-Disposition",
                                 'attachment; filename="sample.bin"')
            self.end_headers()
            self.wfile.write(BODY[start:end + 1])
            return
        if self.server.mode == "fail-transfer":
            self.send_error(500)
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(BODY)))
        self.send_header("ETag", ETAG)
        if self.server.disposition:
            self.send_header("Content-Disposition",
                             'attachment; filename="sample.bin"')
        self.end_headers()
        self.wfile.write(BODY)

    def log_message(self, *_args):
        pass


class PreparationSourceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = MAIN.read_text(encoding="utf-8", errors="replace")
        start = cls.text.index("// Python DownloadTask.prepare() owns the final name")
        end = cls.text.index("void add_from_input", start)
        cls.prep = cls.text[start:end]
        cls.probe = cls.text[
            cls.text.index("bool probe_preparation_metadata("):
            start]
        cls.hop = cls.text[
            cls.text.index("bool probe_hop_fetch("):
            cls.text.index("bool allow_private_validation_skip()")]
        cls.replay = cls.text[
            cls.text.index("ProbeReplay probe_replay_headers("):
            cls.text.index("struct ProbeHopResult {")]
        cls.run_once = cls.text[
            cls.text.index("void run_download_once("):
            cls.text.index("// Signed-link refresh")]
        store_add = cls.text[
            cls.text.index("long long add(const Row& row)"):
            cls.text.index("long long find_capture(")]
        cls.store_add = store_add
        cls.submit = cls.text[
            cls.text.index("void submit_link("):
            cls.text.index("LRESULT CALLBACK add_link_proc")]

    def test_preparation_runs_before_transfer(self):
        self.assertIn("prepare_transfer_metadata(app, row, db, stop);",
                      self.run_once)
        self.assertLess(self.run_once.index("prepare_transfer_metadata("),
                        self.run_once.index("try_segmented("))

    def test_only_untouched_url_placeholder_is_renamed(self):
        self.assertIn(
            "same_filename_ci(row.filename, filename_from_url(row.url))",
            self.prep)
        self.assertIn("row.size > 0", self.prep)
        self.assertIn("row.done > 0", self.prep)
        self.assertIn("!row.validator.empty()", self.prep)
        self.assertIn("db.segments(row.id).empty()", self.prep)
        self.assertIn("app->partial_path(row)", self.prep)

    def test_preparation_never_truncates_or_deletes(self):
        for destructive in ("SetEndOfFile", "DeleteFileW", "reset_segments",
                            "CreateFileW", "MoveFileExW"):
            self.assertNotIn(destructive, self.prep)

    def test_preparation_resolves_and_persists_guarded(self):
        self.assertIn("probe_preparation_metadata(", self.prep)
        self.assertIn("set_prepared_identity(row.id", self.prep)
        self.assertIn("set_known_size(row.id", self.prep)
        self.assertIn("unique_output(db, folder, resolved)", self.prep)

    def test_probe_replays_credentials_only_same_origin(self):
        # S10a factored the hop loop: the origin boundary and replay filter
        # live in probe_hop_fetch/probe_replay_headers, shared by preparation
        # and the File Info size probe.
        self.assertIn("probe_hop_fetch(", self.probe)
        self.assertIn("probe_replay_headers(app, current, row.headers)",
                      self.probe)
        self.assertIn("L\"bytes=0-15\"", self.probe)
        self.assertIn(
            "capture_parity::same_origin(utf8(original), utf8(current))",
            self.hop)
        self.assertIn("headers_with_site_login(", self.replay)
        self.assertIn("req.headers = {{L\"Range\", range}};", self.hop)
        self.assertIn("droppable_header(name)", self.replay)
        # Manual redirect loop with downgrade rejection; pinned_hop_fetch is
        # never trusted with credential headers (it re-sends them every hop).
        self.assertIn('fields.find("location")', self.hop)
        self.assertIn('from.rfind("https://", 0) == 0', self.hop)
        self.assertIn('to.rfind("http://", 0) == 0', self.hop)

    def test_setters_guard_progress_and_check_rows_affected(self):
        for name in ("set_prepared_identity", "set_known_size"):
            start = self.text.index(f"bool {name}(")
            body = self.text[start:self.text.index("\n    }", start)]
            self.assertIn("done=0", body)
            self.assertIn("validator=''", body)
            self.assertIn("status!='completed'", body)
            self.assertIn("sqlite3_changes(db) == 1", body)

    def test_store_add_persists_size(self):
        self.assertIn("origin,size,direct,display_url)", self.store_add)
        self.assertIn("?8,?9,?10,?11,?12,?13,?14,?15,?16)", self.store_add)
        self.assertIn("sqlite3_bind_int64(st, 14", self.store_add)

    def test_add_url_preview_size_reaches_the_job(self):
        self.assertIn("row.size = preview.size", self.submit)
        self.assertIn("preview.url == url", self.submit)
        self.assertIn("preview.size > 0", self.submit)


@unittest.skipUnless(os.name == "nt" and EXE.is_file(),
                     "isolated native build not supplied")
class PreparationRuntimeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="mydm-s2-prep-")
        self.addCleanup(temp.cleanup)
        self.root = pathlib.Path(temp.name)
        self.db = self.root / "native.sqlite3"
        self.env = dict(os.environ, LOCALAPPDATA=temp.name, APPDATA=temp.name,
                        USERPROFILE=temp.name)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), PrepHandler)
        self.server.requests = []
        self.server.received_auth = []
        self.server.mode = "normal"
        self.server.disposition = True
        self.server.require_auth = False
        self.server.redirect_to = ""
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.assertEqual(self.invoke("--recover"), 0)

    def invoke(self, *args):
        return subprocess.run((str(EXE), *map(str, args), str(self.db)),
                              env=self.env, timeout=30).returncode

    def row(self, job=1):
        with closing(sqlite3.connect(self.db)) as connection:
            return connection.execute(
                "SELECT filename,path,status,size,done,validator "
                "FROM native_jobs WHERE id=?", (job,)).fetchone()

    def insert_job(self, url, target, headers=""):
        with closing(sqlite3.connect(self.db)) as connection:
            job = connection.execute(
                "INSERT INTO native_jobs(url,filename,path,status,headers,origin) "
                "VALUES(?,?,?,'paused',?,'manual')",
                (url, target.name, str(target), headers)).lastrowid
            connection.commit()
            return job

    def test_early_start_content_disposition_resolves_server_name(self):
        target = self.root / "start"
        self.assertEqual(self.invoke("--download", self.base + "/start", target), 0)
        resolved = self.root / "sample.bin"
        self.assertEqual(resolved.read_bytes(), BODY)
        self.assertFalse(target.exists())
        filename, path, status, size, done, _ = self.row()
        self.assertEqual(filename, "sample.bin")
        self.assertEqual(pathlib.Path(path), resolved)
        self.assertEqual((status, size, done), ("completed", len(BODY), len(BODY)))

    def test_user_entered_name_is_preserved(self):
        target = self.root / "chosen.bin"
        self.assertEqual(self.invoke("--download", self.base + "/start", target), 0)
        self.assertEqual(target.read_bytes(), BODY)
        self.assertFalse((self.root / "sample.bin").exists())
        self.assertEqual(self.row()[0], "chosen.bin")

    def test_numbered_auto_variant_keeps_its_name(self):
        # unique_output numbers a colliding auto name ("start (1)"). S2 only
        # recognises the exact URL-derived placeholder, so a numbered variant
        # keeps its name: a possible user choice is never renamed.
        target = self.root / "start (1)"
        self.assertEqual(self.invoke("--download", self.base + "/start", target), 0)
        self.assertEqual(target.read_bytes(), BODY)
        self.assertFalse((self.root / "sample.bin").exists())
        self.assertEqual(self.row()[0], "start (1)")

    def test_captured_authorization_is_replayed_same_origin(self):
        self.server.require_auth = True
        target = self.root / "start"
        job = self.insert_job(self.base + "/start", target,
                              "Authorization: Basic dXNlcjpwYXNz\r\n")
        self.assertEqual(self.invoke("--resume", job), 0)
        self.assertEqual((self.root / "sample.bin").read_bytes(), BODY)
        self.assertTrue(self.server.received_auth)

    def test_authorization_is_not_forwarded_across_redirect_origin(self):
        other = ThreadingHTTPServer(("127.0.0.1", 0), PrepHandler)
        other.requests, other.received_auth = [], []
        other.mode, other.disposition = "normal", True
        other.require_auth, other.redirect_to = False, ""
        threading.Thread(target=other.serve_forever, daemon=True).start()
        self.addCleanup(other.server_close)
        self.addCleanup(other.shutdown)
        self.server.redirect_to = (
            f"http://127.0.0.1:{other.server_port}/file")
        target = self.root / "redirect"
        job = self.insert_job(self.base + "/redirect", target,
                              "Authorization: Basic dXNlcjpwYXNz\r\n")
        self.assertEqual(self.invoke("--resume", job), 0)
        self.assertEqual((self.root / "sample.bin").read_bytes(), BODY)
        self.assertTrue(self.server.received_auth)  # first origin only
        self.assertEqual(other.received_auth, [])

    def test_store_add_persists_a_known_size(self):
        self.assertEqual(self.invoke("--self-test"), 0)

    def test_content_range_total_not_probe_byte_length(self):
        self.server.mode = "fail-transfer"
        target = self.root / "start"
        self.assertNotEqual(self.invoke("--download", self.base + "/start", target), 0)
        filename, path, status, size, done, _ = self.row()
        self.assertEqual(filename, "sample.bin")
        self.assertEqual(pathlib.Path(path), self.root / "sample.bin")
        self.assertEqual(status, "error")
        self.assertEqual(size, len(BODY))
        self.assertNotIn(size, (1, 16))
        self.assertEqual(done, 0)
        self.server.mode = "normal"
        self.assertEqual(self.invoke("--resume", 1), 0)
        self.assertEqual((self.root / "sample.bin").read_bytes(), BODY)

    def test_existing_partial_and_checkpoint_are_untouched(self):
        target = self.root / "start"
        target.with_suffix(".part").write_bytes(BODY[:300])
        with closing(sqlite3.connect(self.db)) as connection:
            job = connection.execute(
                "INSERT INTO native_jobs(url,filename,path,status,validator,"
                "origin,size,done) VALUES(?,?,?,'paused',?,'manual',?,300)",
                (self.base + "/start", target.name, str(target), ETAG,
                 len(BODY))).lastrowid
            connection.commit()
        self.server.requests.clear()
        self.assertEqual(self.invoke("--resume", job), 0)
        self.assertEqual(target.read_bytes(), BODY)
        self.assertFalse((self.root / "sample.bin").exists())
        filename, path, status, size, done, validator = self.row(job)
        self.assertEqual((filename, pathlib.Path(path)),
                         ("start", target))
        self.assertEqual((status, size, done, validator),
                         ("completed", len(BODY), len(BODY), ETAG))
        self.assertTrue(any(rng.startswith("bytes=300-")
                            for _, rng, _ in self.server.requests))

    def test_failed_preparation_leaves_row_recoverable(self):
        self.server.mode = "fail"
        target = self.root / "start"
        self.assertNotEqual(self.invoke("--download", self.base + "/start", target), 0)
        filename, path, status, size, done, _ = self.row()
        self.assertEqual((filename, pathlib.Path(path), status, size, done),
                         ("start", target, "error", 0, 0))
        self.assertFalse((self.root / "sample.bin").exists())
        # The failed attempt leaves an empty partial; removing it is the
        # user's cleanup, after which the same row resumes and resolves.
        partial = target.with_suffix(".part")
        self.assertEqual(partial.read_bytes(), b"")
        partial.unlink()
        self.server.mode = "normal"
        self.assertEqual(self.invoke("--resume", 1), 0)
        self.assertEqual((self.root / "sample.bin").read_bytes(), BODY)
        self.assertEqual(self.row()[0], "sample.bin")


if __name__ == "__main__":
    unittest.main()
