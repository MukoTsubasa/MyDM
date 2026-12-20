"""Bounded QUEUE LIFECYCLE parity slice for the native engine.

Source-invariant checks always run against native/main.cpp. Executable-backed
tests need MYDM_NATIVE_TEST_EXE pointing at an isolated build and use only
temporary LOCALAPPDATA/APPDATA/USERPROFILE folders plus local HTTP servers --
never the installed app, its profile or its live database.

Python reference: core/state.py (finish_queued_job, sink_failed_job,
detach_completed_jobs, _queue_members, _reindex) and core/downloader.py
(_detach_completed_members, _start_queued).

The slice is deliberately bounded: one queue is reindexed per terminal
transition, no other job is started, and no sync queue kind is introduced.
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
EXE = pathlib.Path(os.environ.get("MYDM_NATIVE_TEST_EXE", "missing-native-test-exe"))


def _source() -> str:
    return MAIN_CPP.read_text(encoding="utf-8", errors="replace")


class QueueLifecycleSourceTests(unittest.TestCase):
    """The contract is visible in the source even without a build."""

    @classmethod
    def setUpClass(cls):
        cls.text = _source()

    def _slice(self, start: str, end: str) -> str:
        begin = self.text.index(start)
        return self.text[begin:self.text.index(end, begin)]

    def test_update_repairs_terminal_membership_in_the_same_transaction(self):
        update = self._slice("bool update(long long id", "bool fail(long long id")
        self.assertIn('const std::string target(status);', update)
        self.assertIn(
            'const bool terminal = target == "completed" || target == "error";',
            update)
        # A terminal BEGIN failure must stop before any status write; there is
        # no non-transactional fallthrough.
        self.assertIn('if (terminal && !exec("BEGIN IMMEDIATE")) return false;',
                      update)
        self.assertNotIn("began = terminal && exec", update)
        # S6: an ordinary completed job still detaches from its queue, while a
        # completed member of a sync queue is retained for its next recheck.
        self.assertIn('if (ok && target == "completed") {', update)
        self.assertIn(
            "if (queue_is_sync(prior_queue)) ok = finish_synced_job(id, prior_queue);",
            update)
        self.assertIn("else ok = detach_completed_job(id);", update)
        self.assertIn('else if (ok && target == "error" && prior_status != L"error")',
                      update)
        self.assertIn('ok = sink_failed_job(id, prior_queue);', update)
        self.assertIn("if (terminal) {", update)
        self.assertIn('if (ok) ok = exec("COMMIT");', update)
        self.assertIn('if (!ok) exec("ROLLBACK");', update)
        # Error-slice contract stays intact: bounded detail only on failure.
        self.assertIn("error_message=COALESCE(?7,''),error_code=COALESCE(?8,'')",
                      update)
        self.assertIn("error_message='',error_code=''", update)

    def test_completion_detach_is_scoped_and_compacts_one_queue(self):
        detach = self._slice("bool detach_completed_job", "bool sink_failed_job")
        self.assertIn("SET queue='',queue_position=NULL,", detach)
        self.assertIn("resume_override=0 WHERE id=? AND status='completed'", detach)
        self.assertIn("normalize_queue_positions(queue)", detach)
        normalize = self._slice("bool normalize_queue_positions",
                                "bool backfill_null_queue_positions")
        self.assertIn("queue_member_ids(queue, &positions)", normalize)
        self.assertIn("if (canonical) return true;", normalize)
        self.assertIn("return set_queue_positions(queue, ids);", normalize)
        set_positions = self._slice("bool set_queue_positions",
                                    "bool normalize_queue_positions")
        self.assertIn("WHERE id=? AND queue=?", set_positions)

    def test_failure_sinks_last_in_error_section_without_starting_others(self):
        sink = self._slice("bool sink_failed_job", "bool update(long long id")
        self.assertIn(
            "ids.erase(std::remove(ids.begin(), ids.end(), id), ids.end());", sink)
        self.assertIn("ids.push_back(id);", sink)
        self.assertIn("set_queue_positions(queue, ids)", sink)
        self.assertNotIn("app->start", sink)
        self.assertNotIn("status='queued'", sink)
        self.assertNotIn("kind", sink)

    def test_startup_recovers_stale_completed_membership(self):
        ctor = self._slice("Store(const std::wstring& path", "~Store()")
        self.assertIn("WHERE status='completed' AND ", ctor)
        self.assertIn("resume_override!=0", ctor)
        # Read-only probe first, then ONE checked transaction with rollback.
        probe = ctor.index('"SELECT 1 FROM native_jobs WHERE status=\'completed\' AND "')
        begin = ctor.index('if (repair && sql.sqlite3_exec(db, "BEGIN IMMEDIATE"')
        self.assertLess(probe, begin)
        self.assertIn('if (ok) ok = sql.sqlite3_exec(db, "COMMIT"', ctor)
        self.assertIn('if (sql.sqlite3_exec(db, "ROLLBACK"', ctor)
        self.assertIn("if (ok) ok = backfill_null_queue_positions();", ctor)
        self.assertIn("if (ok) ok = normalize_all_queue_positions();", ctor)
        self.assertLess(begin, ctor.index(
            '"UPDATE native_jobs SET queue=\'\',queue_position=NULL,"'))

    def test_legacy_backfill_rechecks_nulls_under_the_transaction(self):
        backfill = self._slice("bool backfill_null_queue_positions",
                               "bool normalize_all_queue_positions")
        self.assertIn("queue_position IS NULL", backfill)
        self.assertIn("UPDATE native_jobs SET queue_position=? WHERE id=? AND ",
                      backfill)
        self.assertIn("if (!ok) return false;", backfill)
        normalize_all = self._slice("bool normalize_all_queue_positions",
                                    "bool detach_completed_job")
        self.assertIn("if (!normalize_queue_positions(name)) return false;",
                      normalize_all)

    def test_order_normalization_matches_canonical_sections(self):
        members = self._slice("std::vector<long long> queue_member_ids",
                              "bool set_queue_positions")
        for fragment in ("status!='completed'",
                         "WHEN status IN ('downloading','probing') THEN 0",
                         "WHEN status='error' THEN 2 ELSE 1",
                         "queue_position IS NULL",
                         "created_at,id"):
            self.assertIn(fragment, members)
        # Bounded to one named queue: no unscoped table scan.
        self.assertIn("WHERE queue=?", members)
        self.assertNotIn("LIMIT 64", members)

    def test_sync_retention_is_explicit_and_ordinary_jobs_still_detach(self):
        # S6 deliberately retains completed members of sync queues for their
        # periodic recheck. Retention must be explicit (finish_synced_job) and
        # scoped to sync queues; ordinary completed jobs still detach.
        members = self._slice("std::vector<long long> queue_member_ids",
                              "bool set_queue_positions")
        self.assertIn("status!='completed'", members)
        detach = self._slice("bool detach_completed_job", "bool finish_synced_job")
        self.assertIn("WHERE id=? AND status='completed'", detach)
        finish = self._slice("bool finish_synced_job", "struct SyncJob")
        self.assertIn("queue_sync_interval(queue)", finish)
        self.assertIn("status='completed' AND queue=?", finish)
        update = self._slice("bool update(long long id", "bool fail(long long id")
        self.assertIn("if (queue_is_sync(prior_queue))", update)
        self.assertIn("detach_completed_job(id)", update)
        # No second queue-kind mechanism: sync is only the native_queues kind
        # consulted through queue_is_sync.
        self.assertNotIn("kind='sync'", members.lower())
        self.assertNotIn("kind='sync'", detach.lower())


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        status = self.server.status
        if status != 200:
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = b"native-queue-lifecycle-body" * 4000
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


@unittest.skipUnless(os.name == "nt" and EXE.is_file(),
                     "set MYDM_NATIVE_TEST_EXE to an isolated build")
class QueueLifecycleExecutableTests(unittest.TestCase):
    def setUp(self):
        isolated = pathlib.Path(tempfile.gettempdir()) / "opencode"
        self.temp = tempfile.TemporaryDirectory(
            prefix="mydm-queue-lifecycle-",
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
        result = self.run_exe("--clear-completed", self.db)
        self.assertEqual(result.returncode, 0, result.stderr)

    # -- fixtures ---------------------------------------------------------
    def start_server(self, status=200):
        server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        server.status = status
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def run_exe(self, *args):
        return subprocess.run([str(EXE), *map(str, args)], env=self.env,
                              capture_output=True, timeout=60)

    def insert(self, name, status="paused", queue="Default", position=None,
               override=0, url="http://127.0.0.1:1/file.bin"):
        with closing(sqlite3.connect(self.db)) as connection:
            cursor = connection.execute(
                "INSERT INTO native_jobs(url,filename,path,status,queue,"
                "queue_position,resume_override,origin) "
                "VALUES(?,?,?,?,?,?,?,'manual')",
                (url, name, str(self.root / name), status, queue, position,
                 override))
            connection.commit()
            return cursor.lastrowid

    def row(self, job_id):
        with closing(sqlite3.connect(self.db)) as connection:
            connection.row_factory = sqlite3.Row
            return dict(connection.execute(
                "SELECT * FROM native_jobs WHERE id=?", (job_id,)).fetchone())

    def members(self, queue):
        with closing(sqlite3.connect(self.db)) as connection:
            connection.row_factory = sqlite3.Row
            return [dict(row) for row in connection.execute(
                "SELECT id,status,queue_position FROM native_jobs "
                "WHERE queue=? ORDER BY queue_position IS NULL, "
                "queue_position, id", (queue,))]

    # -- tests ------------------------------------------------------------
    def test_completion_detaches_and_compacts_only_its_queue(self):
        server = self.start_server(200)
        url = f"http://127.0.0.1:{server.server_port}/file.bin"
        first = self.insert("a.bin", status="paused", queue="Q", position=0)
        target = self.insert("target.bin", status="paused", queue="Q",
                             position=1, url=url)
        queued = self.insert("b.bin", status="queued", queue="Q", position=2)
        failed = self.insert("e.bin", status="error", queue="Q", position=3)
        other = self.insert("o.bin", status="queued", queue="Other", position=0)
        result = self.run_exe("--resume", target, self.db)
        self.assertEqual(result.returncode, 0, result.stderr)
        done = self.row(target)
        self.assertEqual(done["status"], "completed")
        self.assertEqual(done["queue"], "")
        self.assertIsNone(done["queue_position"])
        self.assertEqual(done["resume_override"], 0)
        # Bounded: no unrelated job was started by the completion.
        self.assertEqual(self.row(queued)["status"], "queued")
        self.assertEqual(self.row(other)["status"], "queued")
        self.assertEqual(
            [(member["id"], member["queue_position"]) for member in self.members("Q")],
            [(first, 0), (queued, 1), (failed, 2)])
        self.assertEqual(
            [(member["id"], member["queue_position"])
             for member in self.members("Other")], [(other, 0)])

    def test_startup_detach_is_idempotent_and_preserves_row_fields(self):
        stale = self.insert("done.bin", status="completed", queue="Q",
                            position=7, override=1)
        first = self.insert("a.bin", status="paused", queue="Q", position=3)
        second = self.insert("b.bin", status="error", queue="Q", position=4)
        before = self.row(stale)
        result = self.run_exe("--recover", self.db)
        self.assertEqual(result.returncode, 0, result.stderr)
        after = self.row(stale)
        self.assertEqual(after["queue"], "")
        self.assertIsNone(after["queue_position"])
        self.assertEqual(after["resume_override"], 0)
        for column in ("status", "url", "filename", "path", "done", "size",
                       "error_message", "error_code"):
            self.assertEqual(after[column], before[column], column)
        expected = [(first, 0), (second, 1)]
        self.assertEqual(
            [(member["id"], member["queue_position"]) for member in self.members("Q")],
            expected)
        again = self.run_exe("--recover", self.db)
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual(
            [(member["id"], member["queue_position"]) for member in self.members("Q")],
            expected)

    def test_failure_sinks_to_error_section_bottom_without_starting_others(self):
        server = self.start_server(404)
        url = f"http://127.0.0.1:{server.server_port}/file.bin"
        pending = self.insert("p.bin", status="paused", queue="Q", position=0)
        queued = self.insert("q.bin", status="queued", queue="Q", position=1)
        existing = self.insert("e.bin", status="error", queue="Q", position=2)
        target = self.insert("t.bin", status="paused", queue="Q",
                             position=3, url=url)
        result = self.run_exe("--resume", target, self.db)
        self.assertEqual(result.returncode, 4)
        self.assertEqual(self.row(target)["status"], "error")
        # Bounded: the queued sibling stays queued, never downloading.
        self.assertEqual(self.row(queued)["status"], "queued")
        self.assertEqual(
            [(member["id"], member["queue_position"]) for member in self.members("Q")],
            [(pending, 0), (queued, 1), (existing, 2), (target, 3)])


if __name__ == "__main__":
    unittest.main()
