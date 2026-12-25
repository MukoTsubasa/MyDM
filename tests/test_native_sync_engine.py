"""S6 periodic synchronization queues: pure decisions + isolated engine tests.

Two layers, neither touching the live app, database, downloads or partials:

* NativeSyncParityHarness compiles native/sync_parity.h (with the
  queue_persistence row model) through Zig and executes the migration
  mapping, interval clamp, 304/unchanged/changed/failure decisions,
  retention, due ordering, in-progress de-duplication and restart
  round-trips.
* NativeSyncEngineExecutableTests drive the isolated native build supplied
  through MYDM_NATIVE_TEST_EXE against a disposable SQLite database and a
  loopback HTTP server only (migration idempotence on a pre-S6 database,
  sync retention vs ordinary detach, 304 reschedule, changed ETag/size
  backup+requeue, failure keeping the old file, restart persistence and
  interval clamping). Build the executable into a private sentinel
  directory (for example D:\\mydm-s6-sync-<GUID>) with TEMP/TMP and the Zig
  cache variables pointing inside it, then run:

      set MYDM_NATIVE_TEST_EXE=D:\\mydm-s6-sync-<GUID>\\MyDMNative.exe
      python -m unittest tests.test_native_sync_engine -v
"""

import json
import os
import pathlib
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
import unittest
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


ROOT = pathlib.Path(__file__).resolve().parents[1]
MAIN = ROOT / "native" / "main.cpp"
EXE = pathlib.Path(os.environ.get("MYDM_NATIVE_TEST_EXE",
                                 "missing-native-test-exe"))
DATA = b"sync body 0123456789"
LM = "Wed, 01 Jan 2025 00:00:00 GMT"

HARNESS = r"""
#include "sync_parity.h"
#include <cassert>
#include <cmath>
#include <cstdint>
#include <iostream>
#include <set>
#include <string>
#include <unordered_set>
#include <vector>

using namespace sync_parity;
using Status = queue_persistence::Status;

JobRow job(std::int64_t id, std::wstring queue, Status status) {
    JobRow row;
    row.id = id;
    row.queue = std::move(queue);
    row.status = status;
    row.identity.url = L"http://127.0.0.1/file";
    row.identity.filename = L"file.bin";
    row.identity.path = L"C:\\dl\\file.bin";
    return row;
}

QueueRow queue_row(std::wstring name, std::string kind) {
    QueueRow row;
    row.name = std::move(name);
    row.kind = std::move(kind);
    return row;
}

void migration() {
    std::vector<QueueRow> rows = {
        queue_row(L"Night", "download"),
        queue_row(L"Stable", "sync"),
        queue_row(L"Main", "download"),
    };
    auto sync_enabled = [](const QueueRow& row) {
        return row.name != L"Main";
    };
    auto first = plan_sync_kind_mapping(true, rows, sync_enabled);
    assert(first.size() == 1 && first[0] == L"Night");
    for (auto& row : rows)
        if (row.name == L"Night") row.kind = "sync";
    // Second open: the column exists, nothing is re-mapped (idempotent).
    assert(plan_sync_kind_mapping(false, rows, sync_enabled).empty());
    // An explicit kind survives later opens even with sync_enabled still set.
    rows[0].kind = "download";
    assert(plan_sync_kind_mapping(false, rows, sync_enabled).empty());
    assert(rows[1].kind == "sync");
    // Dialog apply persists the explicit choice.
    QueueRow dialog = queue_row(L"Night", "download");
    assert(apply_sync_kind(dialog, true) && dialog.kind == "sync");
    assert(!apply_sync_kind(dialog, true));
    assert(apply_sync_kind(dialog, false) && dialog.kind == "download");
    // Unknown persisted text degrades to ordinary download.
    QueueRow weird = queue_persistence::sanitize_queue_row(
        queue_row(L"Weird", "bogus"));
    assert(weird.kind == "download");
    QueueRow synced = queue_persistence::sanitize_queue_row(
        queue_row(L"Night", "sync"));
    assert(synced.kind == "sync");
    // S6 migrations are additive and separate; earlier-stage list includes
    // the later retry-limit column added alongside them.
    assert(queue_persistence::column_migrations().size() == 7);
    auto& sync_migrations = queue_persistence::sync_column_migrations();
    std::vector<std::string> columns;
    for (const auto& migration : sync_migrations)
        columns.push_back(std::string(migration.table) + "." + migration.column);
    assert((columns == std::vector<std::string>{
        "native_queues.kind", "native_jobs.etag", "native_jobs.last_modified",
        "native_jobs.next_check", "native_jobs.last_checked"}));
    for (const auto& migration : sync_migrations) {
        assert(std::string(migration.alter_sql).find("ALTER TABLE ") == 0);
        assert(std::string(migration.probe_sql).find(
                   "SELECT " + std::string(migration.column)) == 0);
    }
}

void interval() {
    assert(clamp_interval(0) == 3600);
    // Python: a real negative is truthy -> max(60, int(-5)) == 60.
    assert(clamp_interval(-5) == 60);
    assert(clamp_interval(-0.5) == 60);
    assert(clamp_interval(std::nan("")) == 3600);
    assert(clamp_interval(1) == 60);
    assert(clamp_interval(59.9) == 60);
    assert(clamp_interval(60) == 60);
    assert(clamp_interval(3600) == 3600);
    assert(clamp_interval(7200.7) == 7200);
}

void response() {
    PriorSyncState prior;
    prior.validators = {"\"v1\"", "Wed, 01 Jan 2025 00:00:00 GMT"};
    prior.total_size = 100;

    HttpResponse not_modified;
    not_modified.transport_ok = true;
    not_modified.status = 304;
    auto decision = decide_sync_check(prior, not_modified, 1000, 3600);
    assert(decision.action == CheckAction::reschedule);
    assert(decision.unchanged && !decision.backup && !decision.requeue);
    assert(decision.next_check == 4600);
    assert(decision.validators.etag == prior.validators.etag);
    assert(decision.validators.last_modified == prior.validators.last_modified);
    not_modified.etag = "\"v2\"";
    decision = decide_sync_check(prior, not_modified, 1000, 3600);
    assert(decision.validators.etag == "\"v2\"");

    HttpResponse same;
    same.transport_ok = true;
    same.status = 206;
    same.etag = prior.validators.etag;
    same.last_modified = prior.validators.last_modified;
    same.total_size = 100;
    same.total_known = true;
    decision = decide_sync_check(prior, same, 1000, 60);
    assert(decision.action == CheckAction::reschedule && decision.unchanged);
    assert(decision.next_check == 1060);

    HttpResponse changed = same;
    changed.etag = "\"v2\"";
    decision = decide_sync_check(prior, changed, 1000, 3600);
    assert(decision.action == CheckAction::changed);
    assert(!decision.unchanged && decision.backup && decision.requeue);
    assert(!decision.keep_validators);
    assert(decision.validators.etag.empty());
    assert(decision.next_check == 0);

    PriorSyncState size_only;
    size_only.total_size = 100;
    HttpResponse grown = same;
    grown.etag.clear();
    grown.last_modified.clear();
    grown.total_size = 101;
    assert(decide_sync_check(size_only, grown, 1000, 3600).action ==
           CheckAction::changed);
    // Content-Length style total (no Content-Range) is still compared.
    HttpResponse shrunk = grown;
    shrunk.total_size = 99;
    assert(decide_sync_check(size_only, shrunk, 1000, 3600).action ==
           CheckAction::changed);
    // Unknown total never counts as a change.
    HttpResponse unknown = same;
    unknown.etag.clear();
    unknown.last_modified.clear();
    unknown.total_known = false;
    assert(decide_sync_check(prior, unknown, 1000, 3600).action ==
           CheckAction::reschedule);

    PriorSyncState modified;
    modified.validators.last_modified = prior.validators.last_modified;
    HttpResponse new_modified = same;
    new_modified.last_modified = "Thu, 02 Jan 2025 00:00:00 GMT";
    assert(decide_sync_check(modified, new_modified, 1000, 3600).action ==
           CheckAction::changed);
    modified.ignore_last_modified = true;
    assert(decide_sync_check(modified, new_modified, 1000, 3600).action ==
           CheckAction::reschedule);
    assert(decide_sync_check(modified, new_modified, 1000, 3600).unchanged);

    HttpResponse failed;  // transport_ok stays false
    decision = decide_sync_check(prior, failed, 1000, 3600);
    assert(decision.action == CheckAction::reschedule && decision.backoff);
    assert(decision.next_check == 1600);  // min(interval, 600) backoff
    assert(decision.validators.etag == prior.validators.etag);
    assert(!decision.backup && !decision.requeue);
    assert(decide_sync_check(prior, failed, 1000, 300).next_check == 1300);

    // A completed fetch carrying an HTTP error must behave exactly like a
    // network failure: no size/validator comparison, old file kept.
    for (unsigned code : {400u, 404u, 500u, 503u}) {
        HttpResponse error = same;
        error.status = code;
        error.etag = "\"error-page\"";
        error.last_modified = "Thu, 02 Jan 2025 00:00:00 GMT";
        error.total_size = 9999;
        error.total_known = true;
        decision = decide_sync_check(prior, error, 1000, 3600);
        assert(decision.action == CheckAction::reschedule);
        assert(decision.backoff && !decision.backup && !decision.requeue);
        assert(decision.next_check == 1600);
        assert(decision.validators.etag == prior.validators.etag);
        assert(decision.validators.last_modified ==
               prior.validators.last_modified);
    }
    // 304 is the one non-2xx status that stays an unchanged reschedule.
    not_modified.etag.clear();
    decision = decide_sync_check(prior, not_modified, 1000, 3600);
    assert(!decision.backoff && decision.unchanged);
}

void retention() {
    JobRow member = job(1, L"Night", Status::completed);
    member.queue_position = 3;
    member.etag = "\"v1\"";
    assert(finish_sync_job(member, true, 1000, 60));
    assert(member.status == Status::completed);
    assert(member.queue == L"Night" && member.queue_position == 3);
    assert(member.last_checked == 1000 && member.next_check == 1060);
    JobRow ordinary = job(2, L"Default", Status::completed);
    ordinary.queue_position = 0;
    assert(!finish_sync_job(ordinary, false, 1000, 60));
    // The ordinary caller detaches exactly as before.
    ordinary.queue.clear();
    ordinary.queue_position = std::nullopt;
    assert(ordinary.queue.empty());

    // A completed sync member is valid membership; the ordinary completed
    // row is not (same validation, sync set supplied).
    std::vector<JobRow> rows = {member, ordinary};
    std::set<std::wstring> sync_queues = {L"Night"};
    assert(queue_persistence::validate_job_rows(rows, &sync_queues).empty());
    JobRow stray = ordinary;
    stray.queue = L"Default";
    std::vector<JobRow> bad = {stray};
    auto issues = queue_persistence::validate_job_rows(bad);
    assert(!issues.empty() && issues[0].code == "stale_completed_membership");

    // Normalization keeps sync membership and detaches ordinary rows.
    JobRow ordinary_member = job(3, L"Default", Status::completed);
    ordinary_member.queue_position = 0;
    auto normalized = queue_persistence::normalize_legacy_job_rows(
        {member, ordinary_member}, &sync_queues);
    assert(normalized[0].queue == L"Night");
    assert(normalized[1].queue.empty());
}

void due() {
    std::unordered_set<std::wstring> sync_queues = {L"Night"};
    std::vector<JobRow> jobs;
    JobRow a = job(1, L"Night", Status::completed);
    a.next_check = 50;
    JobRow b = job(2, L"Night", Status::completed);
    b.next_check = 50;
    JobRow c = job(3, L"Night", Status::completed);
    c.next_check = 20;
    JobRow queued = job(4, L"Night", Status::queued);
    JobRow other = job(5, L"Default", Status::completed);
    jobs = {a, b, c, queued, other};
    auto ids = due_sync_job_ids(jobs, sync_queues, {}, 100, 2);
    assert(ids.size() == 2 && ids[0] == 3 && ids[1] == 1);
    // next_check 0 means due immediately, and a future stamp is not due.
    JobRow zero = job(6, L"Night", Status::completed);
    zero.next_check = 0;
    JobRow future = job(7, L"Night", Status::completed);
    future.next_check = 500;
    jobs.push_back(zero);
    jobs.push_back(future);
    ids = due_sync_job_ids(jobs, sync_queues, {}, 100, 10);
    assert(ids.front() == 6 && ids.size() == 4);
    assert(std::find(ids.begin(), ids.end(), 7) == ids.end());

    std::vector<JobRow> claim_jobs = {a, b, c, queued, other};
    std::unordered_set<std::int64_t> in_progress;
    auto first = select_due_checks(claim_jobs, sync_queues, in_progress, 100, 2);
    assert(first.size() == 2 && first[0] == 3 && first[1] == 1);
    // LIMIT applies before the in-progress skip (Python list_sync_due [:2]):
    // the busy top two consume the tick, so the next due job (2) does NOT
    // jump ahead and no duplicate check starts.
    auto second = select_due_checks(claim_jobs, sync_queues, in_progress, 100, 2);
    assert(second.empty());
    assert(in_progress.count(first[0]) && in_progress.count(first[1]));
    // The worker finishing releases its id; the next tick can claim it again
    // while the still-busy higher id keeps consuming the other slot.
    in_progress.erase(first[0]);
    auto again = select_due_checks(claim_jobs, sync_queues, in_progress, 100, 2);
    assert(again.size() == 1 && again[0] == first[0]);
    // `again` re-claimed 3; release both workers before the next tick.
    in_progress.erase(first[0]);
    in_progress.erase(first[1]);
    auto drained = select_due_checks(claim_jobs, sync_queues, in_progress, 100, 2);
    assert(drained.size() == 2 && drained[0] == 3 && drained[1] == 1);
    // Once these checks persisted a future next_check they leave the due set.
    for (auto& row : claim_jobs)
        if (row.id == 3 || row.id == 1) row.next_check = 500;
    in_progress.clear();
    auto next_tier = select_due_checks(claim_jobs, sync_queues, in_progress, 100, 2);
    assert(next_tier.size() == 1 && next_tier[0] == 2);
}

void apply() {
    CheckDecision changed;
    changed.action = CheckAction::changed;
    changed.unchanged = false;
    changed.backup = true;
    changed.requeue = true;
    changed.keep_validators = false;
    JobRow row = job(9, L"Night", Status::completed);
    row.queue_position = 4;
    row.done = 100;
    row.size = 100;
    row.validator = L"W/\"x\"";
    row.etag = "\"v1\"";
    row.last_modified = "lm";
    row.error_message = L"old";
    row.error_code = "E";
    row.retry_count = 2;
    row.next_retry_at = 5;
    apply_sync_decision(row, changed, 1000);
    assert(row.status == Status::queued);
    assert(row.done == 0 && row.size == 0 && row.validator.empty());
    assert(row.etag.empty() && row.last_modified.empty());
    assert(row.next_check == 0 && row.last_checked == 1000);
    assert(row.queue == L"Night" && row.queue_position == 4);
    assert(row.error_message.empty() && row.error_code.empty());
    assert(row.retry_count == 0 && row.next_retry_at == 0);

    CheckDecision keep;
    keep.next_check = 4600;
    keep.validators = {"\"v1\"", "lm"};
    JobRow kept = job(10, L"Night", Status::completed);
    apply_sync_decision(kept, keep, 1000);
    assert(kept.status == Status::completed);
    assert(kept.next_check == 4600 && kept.last_checked == 1000);
    assert(kept.etag == "\"v1\"" && kept.last_modified == "lm");
    // Restart: rows reloaded from the database keep the persisted due time,
    // so nothing runs early and the same row is due later.
    std::vector<JobRow> reloaded = {kept};
    std::unordered_set<std::wstring> sync_queues = {L"Night"};
    assert(due_sync_job_ids(reloaded, sync_queues, {}, 2000).empty());
    assert(due_sync_job_ids(reloaded, sync_queues, {}, 4600).size() == 1);

    std::tm when{};
    when.tm_year = 124;
    when.tm_mon = 11;
    when.tm_mday = 31;
    when.tm_hour = 23;
    when.tm_min = 59;
    when.tm_sec = 5;
    assert(backup_path(L"C:\\dl\\a.bin", when) ==
           L"C:\\dl\\a.bin.bak-20241231-235905");
    assert(backup_path(L"", when).empty());
}

int main(int argc, char** argv) {
    std::string scenario = argc > 1 ? argv[1] : "";
    if (scenario == "migration") migration();
    else if (scenario == "interval") interval();
    else if (scenario == "response") response();
    else if (scenario == "retention") retention();
    else if (scenario == "due") due();
    else if (scenario == "apply") apply();
    else { std::cerr << "unknown scenario " << scenario << "\n"; return 2; }
    std::cout << "ok " << scenario << "\n";
    return 0;
}
"""


@unittest.skipUnless(shutil.which("zig"), "zig C++ compiler is required")
class NativeSyncParityHarness(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="mydm-sync-engine-")
        cls.addClassCleanup(cls.temp.cleanup)
        source = pathlib.Path(cls.temp.name) / "sync.cpp"
        cls.exe = pathlib.Path(cls.temp.name) / "sync.exe"
        source.write_text(HARNESS, encoding="utf-8")
        result = subprocess.run(
            ["zig", "c++", "-std=c++17", "-O0", "-I",
             str(ROOT / "native"), str(source), "-o", str(cls.exe)],
            capture_output=True, text=True, timeout=180, check=False)
        if result.returncode:
            raise AssertionError(result.stdout + result.stderr)

    def check(self, scenario):
        result = subprocess.run(
            [str(self.exe), scenario], capture_output=True, text=True,
            timeout=15, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("ok " + scenario, result.stdout)

    def test_migration_mapping_is_idempotent_and_keeps_explicit_kind(self):
        self.check("migration")

    def test_interval_clamp(self):
        self.check("interval")

    def test_response_decisions(self):
        self.check("response")

    def test_completed_sync_retained_ordinary_detached(self):
        self.check("retention")

    def test_due_order_limit_and_no_duplicate_check(self):
        self.check("due")

    def test_apply_changed_and_restart_persistence(self):
        self.check("apply")


class SyncHandler(BaseHTTPRequestHandler):
    requests = []
    mode = "etag304"
    etag = '"v1"'
    error_code = 404

    def do_GET(self):
        type(self).requests.append({
            "path": self.path,
            "range": self.headers.get("Range", ""),
            "if_none_match": self.headers.get("If-None-Match", ""),
            "if_modified_since": self.headers.get("If-Modified-Since", ""),
        })
        if type(self).mode == "error":
            # An error page that lies about identity: a new ETag/Last-Modified
            # and a different Content-Length must NOT be a "changed" verdict.
            body = b"<html>server error page</html>"
            self.send_response(type(self).error_code)
            self.send_header("ETag", '"v9-error"')
            self.send_header("Last-Modified",
                             "Thu, 02 Jan 2025 00:00:00 GMT")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if (type(self).mode == "etag304" and
                self.headers.get("If-None-Match") == type(self).etag):
            self.send_response(304)
            self.send_header("ETag", type(self).etag)
            self.end_headers()
            return
        body = DATA
        self.send_response(206)
        self.send_header("Content-Range", f"bytes 0-0/{len(body)}")
        self.send_header("Content-Length", "1")
        self.send_header("ETag", type(self).etag)
        self.send_header("Last-Modified", LM)
        self.end_headers()
        try:
            self.wfile.write(body[:1])
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, *_args):
        pass


@unittest.skipUnless(os.name == "nt" and EXE.is_file(),
                     "set MYDM_NATIVE_TEST_EXE to an isolated native build")
class NativeSyncEngineExecutableTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="mydm-sync-exec-")
        self.addCleanup(self.temp.cleanup)
        self.root = pathlib.Path(self.temp.name)
        self.env = os.environ.copy()
        for name in ("APPDATA", "LOCALAPPDATA", "USERPROFILE"):
            path = self.root / name
            path.mkdir()
            self.env[name] = str(path)
        self.env["MYDM_NATIVE_ALLOW_PRIVATE_HOSTS"] = "1"
        self.db = self.root / "LOCALAPPDATA" / "MyDM" / "native-preview.sqlite3"
        self.db.parent.mkdir()
        self.downloads = self.root / "USERPROFILE" / "Downloads"
        self.downloads.mkdir()
        SyncHandler.requests = []
        SyncHandler.mode = "etag304"
        SyncHandler.etag = '"v1"'
        SyncHandler.error_code = 404
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), SyncHandler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def url(self, name):
        return f"http://127.0.0.1:{self.server.server_port}/{name}"

    def run_exe(self, *args, timeout=90):
        return subprocess.run((str(EXE),) + args, env=self.env,
                              capture_output=True, timeout=timeout,
                              check=False)

    def query(self, sql, params=()):
        with closing(sqlite3.connect(self.db, timeout=10)) as conn:
            return conn.execute(sql, params).fetchall()

    def execute(self, sql, params=()):
        with closing(sqlite3.connect(self.db, timeout=10)) as conn:
            conn.execute(sql, params)
            conn.commit()

    def create_pre_s6_database(self, sync_path, plain_path):
        """A previous-stage (pre-S6) native database: no kind/check columns."""
        with closing(sqlite3.connect(self.db)) as conn:
            conn.executescript("""
            CREATE TABLE native_jobs(
              id INTEGER PRIMARY KEY, url TEXT NOT NULL, filename TEXT NOT NULL,
              path TEXT NOT NULL, status TEXT NOT NULL,
              size INTEGER NOT NULL DEFAULT 0, done INTEGER NOT NULL DEFAULT 0,
              validator TEXT NOT NULL DEFAULT '',
              capture_id TEXT NOT NULL DEFAULT '',
              origin TEXT NOT NULL DEFAULT 'unknown',
              headers TEXT NOT NULL DEFAULT '',
              speed_limit REAL NOT NULL DEFAULT 0,
              queue TEXT NOT NULL DEFAULT 'Default',
              retry_count INTEGER NOT NULL DEFAULT 0,
              next_retry_at REAL NOT NULL DEFAULT 0,
              threads INTEGER NOT NULL DEFAULT 8,
              queue_position INTEGER,
              resume_override INTEGER NOT NULL DEFAULT 0,
              description TEXT NOT NULL DEFAULT '',
              source_url TEXT NOT NULL DEFAULT '',
              category TEXT NOT NULL DEFAULT 'General',
              created_at REAL NOT NULL DEFAULT 0,
              prompt_kind TEXT NOT NULL DEFAULT '',
              checksum_result TEXT NOT NULL DEFAULT '',
              python_source_id TEXT NOT NULL DEFAULT '',
              started_at REAL NOT NULL DEFAULT 0,
              last_attempt_at REAL NOT NULL DEFAULT 0,
              error_message TEXT NOT NULL DEFAULT '',
              error_code TEXT NOT NULL DEFAULT '');
            CREATE UNIQUE INDEX native_jobs_path ON native_jobs(path);
            CREATE TABLE native_queues(
              name TEXT PRIMARY KEY, max_active INTEGER NOT NULL DEFAULT 3,
              running INTEGER NOT NULL DEFAULT 1,
              max_retries INTEGER NOT NULL DEFAULT 0,
              schedule_json TEXT NOT NULL DEFAULT '{}',
              enabled INTEGER NOT NULL DEFAULT 1,
              manual_stopped INTEGER NOT NULL DEFAULT 0,
              schedule_last_fired_key INTEGER NOT NULL DEFAULT 0,
              schedule_auto_running INTEGER NOT NULL DEFAULT 0);
            """)
            sync_schedule = json.dumps({"sync_enabled": True,
                                        "sync_interval": 3600})
            conn.execute(
                "INSERT INTO native_queues(name,max_active,running,schedule_json)"
                " VALUES('Night',1,1,?)", (sync_schedule,))
            conn.execute(
                "INSERT INTO native_queues(name,max_active,running)"
                " VALUES('Default',1,1)")
            conn.execute(
                "INSERT INTO native_jobs(url,filename,path,status,size,done,"
                "queue,queue_position,origin) VALUES(?,?,?,'completed',5,5,"
                "'Night',0,'manual')",
                (self.url("sync.bin"), sync_path.name, str(sync_path)))
            conn.execute(
                "INSERT INTO native_jobs(url,filename,path,status,size,done,"
                "queue,queue_position,origin) VALUES(?,?,?,'completed',5,5,"
                "'Default',0,'manual')",
                (self.url("plain.bin"), plain_path.name, str(plain_path)))
            conn.commit()

    def sync_job_id(self):
        return self.query(
            "SELECT id FROM native_jobs WHERE queue='Night'")[0][0]

    def job(self, job_id):
        return self.query(
            "SELECT status,queue,queue_position,size,done,etag,last_modified,"
            "next_check,last_checked FROM native_jobs WHERE id=?",
            (job_id,))[0]

    def columns(self, table):
        return {row[1] for row in self.query(f"PRAGMA table_info({table})")}

    def test_migration_idempotence_retention_and_ordinary_detach(self):
        sync_path = self.downloads / "sync.bin"
        sync_path.write_bytes(DATA[:5])
        plain_path = self.downloads / "plain.bin"
        plain_path.write_bytes(DATA[:5])
        self.create_pre_s6_database(sync_path, plain_path)
        result = self.run_exe("--recover", str(self.db))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue({"kind"} <= self.columns("native_queues"))
        self.assertTrue({"etag", "last_modified", "next_check",
                         "last_checked"} <= self.columns("native_jobs"))
        self.assertEqual(
            self.query("SELECT kind FROM native_queues WHERE name='Night'"),
            [("sync",)])
        self.assertEqual(
            self.query("SELECT kind FROM native_queues WHERE name='Default'"),
            [("download",)])
        # Sync members keep queue/position; ordinary completed rows detach.
        kept = self.job(self.sync_job_id())
        self.assertEqual(kept[1], "Night")
        self.assertEqual(kept[2], 0)
        ordinary = self.query(
            "SELECT queue,queue_position FROM native_jobs WHERE queue='' "
            "AND filename='plain.bin'")[0]
        self.assertEqual(ordinary, ("", None))
        # Second open is idempotent and never re-maps an explicit kind.
        self.execute("UPDATE native_queues SET kind='download' WHERE name='Night'")
        result = self.run_exe("--recover", str(self.db))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.query("SELECT kind FROM native_queues WHERE name='Night'"),
            [("download",)])
        self.execute("UPDATE native_queues SET kind='sync' WHERE name='Night'")

    def prepare_check_job(self, etag='"v1"', last_modified=LM, size=5,
                          done=5, interval=3600, sync_path=None):
        sync_path = sync_path or (self.downloads / "sync.bin")
        self.execute(
            "UPDATE native_queues SET kind='sync', schedule_json=? "
            "WHERE name='Night'",
            (json.dumps({"sync_enabled": True,
                         "sync_interval": interval}),))
        self.execute(
            "UPDATE native_jobs SET status='completed',queue='Night',"
            "queue_position=0,etag=?,last_modified=?,size=?,done=?,"
            "next_check=0,validator='' WHERE filename='sync.bin'",
            (etag, last_modified, size, done))

    def test_304_reschedules_keeps_validators_and_clamps_interval(self):
        sync_path = self.downloads / "sync.bin"
        sync_path.write_bytes(DATA[:5])
        plain_path = self.downloads / "plain.bin"
        plain_path.write_bytes(DATA[:5])
        self.create_pre_s6_database(sync_path, plain_path)
        self.assertEqual(self.run_exe("--recover", str(self.db)).returncode, 0)
        job_id = self.sync_job_id()
        self.prepare_check_job(interval=3600)
        before = time.time()
        result = self.run_exe("--sync-check", str(self.db), str(job_id))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(SyncHandler.requests, self.job(job_id))
        request = SyncHandler.requests[-1]
        self.assertEqual(request["range"], "bytes=0-0")
        self.assertEqual(request["if_none_match"], '"v1"')
        self.assertEqual(request["if_modified_since"], LM)
        status, queue, position, size, done, etag, last_modified, next_check, last_checked = \
            self.job(job_id)
        self.assertEqual(status, "completed")
        self.assertEqual((queue, position), ("Night", 0))
        self.assertEqual((size, done), (5, 5))
        self.assertEqual(etag, '"v1"')
        self.assertEqual(last_modified, LM)
        self.assertGreaterEqual(next_check - before, 3500)
        self.assertLessEqual(next_check - before, 3700)
        self.assertEqual(sync_path.read_bytes(), DATA[:5])
        # A one-second configured interval is clamped to one minute.
        self.prepare_check_job(interval=1)
        before = time.time()
        result = self.run_exe("--sync-check", str(self.db), str(job_id))
        self.assertEqual(result.returncode, 0, result.stderr)
        next_check = self.job(job_id)[7]
        self.assertGreaterEqual(next_check - before, 55)
        self.assertLess(next_check - before, 120)

    def test_http_error_status_is_failure_not_changed(self):
        sync_path = self.downloads / "sync.bin"
        sync_path.write_bytes(DATA[:5])
        plain_path = self.downloads / "plain.bin"
        plain_path.write_bytes(DATA[:5])
        self.create_pre_s6_database(sync_path, plain_path)
        self.assertEqual(self.run_exe("--recover", str(self.db)).returncode, 0)
        job_id = self.sync_job_id()
        self.prepare_check_job(size=5, done=5)
        for code in (404, 500):
            SyncHandler.mode = "error"
            SyncHandler.error_code = code
            self.execute("UPDATE native_jobs SET next_check=0 WHERE id=?",
                         (job_id,))
            requests_before = len(SyncHandler.requests)
            before = time.time()
            result = self.run_exe("--sync-check", str(self.db), str(job_id))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertGreater(len(SyncHandler.requests), requests_before)
            status, queue, position, size, done, etag, last_modified, \
                next_check, _last_checked = self.job(job_id)
            # Exactly like a network failure: old file/status/validators and
            # the backoff, never backup+requeue for an error page.
            self.assertEqual(status, "completed")
            self.assertEqual((queue, position), ("Night", 0))
            self.assertEqual((size, done), (5, 5))
            self.assertEqual(etag, '"v1"')
            self.assertEqual(last_modified, LM)
            self.assertGreaterEqual(next_check - before, 550)
            self.assertLessEqual(next_check - before, 700)
            self.assertEqual(sync_path.read_bytes(), DATA[:5])
            self.assertEqual(list(self.downloads.glob("sync.bin.bak-*")), [])

    def test_private_sync_url_requires_manual_provenance(self):
        sync_path = self.downloads / "sync.bin"
        sync_path.write_bytes(DATA[:5])
        plain_path = self.downloads / "plain.bin"
        plain_path.write_bytes(DATA[:5])
        self.create_pre_s6_database(sync_path, plain_path)
        self.assertEqual(self.run_exe("--recover", str(self.db)).returncode, 0)
        job_id = self.sync_job_id()
        # A captured/browser or unknown sync row must stay behind the
        # public-host gate even under the fixture private-host hook: no
        # request reaches the loopback server, the old file and validators
        # are kept, and the check backs off instead of looping or crashing.
        for origin in ("captured", "unknown"):
            with self.subTest(origin=origin):
                self.prepare_check_job(interval=3600)
                self.execute("UPDATE native_jobs SET origin=? WHERE id=?",
                             (origin, job_id))
                before_requests = len(SyncHandler.requests)
                before = time.time()
                result = self.run_exe("--sync-check", str(self.db), str(job_id))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(len(SyncHandler.requests), before_requests,
                                 f"{origin} sync job reached a private host")
                status, queue, position, size, done, etag, last_modified, \
                    next_check, last_checked = self.job(job_id)
                self.assertEqual(status, "completed")
                self.assertEqual((queue, position), ("Night", 0))
                self.assertEqual((size, done), (5, 5))
                self.assertEqual((etag, last_modified), ('"v1"', LM))
                self.assertGreaterEqual(next_check - before, 550)
                self.assertLessEqual(next_check - before, 700)  # 600 s backoff
                self.assertEqual(sync_path.read_bytes(), DATA[:5])
                self.assertEqual(list(self.downloads.glob("sync.bin.bak-*")), [])

    def test_changed_etag_and_size_backup_requeue(self):
        sync_path = self.downloads / "sync.bin"
        original = b"old content"
        sync_path.write_bytes(original)
        plain_path = self.downloads / "plain.bin"
        plain_path.write_bytes(DATA[:5])
        self.create_pre_s6_database(sync_path, plain_path)
        self.assertEqual(self.run_exe("--recover", str(self.db)).returncode, 0)
        job_id = self.sync_job_id()
        self.prepare_check_job(size=len(original), done=len(original))
        self.execute("INSERT INTO native_segments(job_id,idx,start,end,current)"
                     " VALUES(?,0,0,?,?)",
                     (job_id, len(original) - 1, len(original)))
        SyncHandler.mode = "changed"
        SyncHandler.etag = '"v2"'
        result = self.run_exe("--sync-check", str(self.db), str(job_id))
        self.assertEqual(result.returncode, 0, result.stderr)
        status, queue, position, size, done, etag, last_modified, next_check, last_checked = \
            self.job(job_id)
        self.assertEqual(status, "queued")
        self.assertEqual(queue, "Night")
        self.assertEqual(position, 0)
        self.assertEqual((size, done), (0, 0))
        self.assertEqual((etag, last_modified), ("", ""))
        self.assertEqual(next_check, 0)
        self.assertEqual(self.query(
            "SELECT COUNT(*) FROM native_segments WHERE job_id=?",
            (job_id,))[0][0], 0)
        # The original file is never deleted; a dated backup holds the old bytes.
        self.assertTrue(sync_path.exists())
        self.assertEqual(sync_path.read_bytes(), original)
        backups = list(self.downloads.glob("sync.bin.bak-*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), original)
        # Changed size alone (no validators) also triggers a backup+requeue.
        self.prepare_check_job(etag="", last_modified="", size=4, done=4)
        result = self.run_exe("--sync-check", str(self.db), str(job_id))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.job(job_id)[0], "queued")

    def test_failure_keeps_old_file_and_reschedules_backoff(self):
        sync_path = self.downloads / "sync.bin"
        original = b"keep me"
        sync_path.write_bytes(original)
        plain_path = self.downloads / "plain.bin"
        plain_path.write_bytes(DATA[:5])
        self.create_pre_s6_database(sync_path, plain_path)
        self.assertEqual(self.run_exe("--recover", str(self.db)).returncode, 0)
        job_id = self.sync_job_id()
        self.prepare_check_job(size=len(original), done=len(original),
                               interval=3600)
        # Unreachable loopback endpoint: transport failure, not an HTTP error.
        self.execute("UPDATE native_jobs SET url=? WHERE id=?",
                     ("http://127.0.0.1:1/sync.bin", job_id))
        before = time.time()
        result = self.run_exe("--sync-check", str(self.db), str(job_id))
        self.assertEqual(result.returncode, 0, result.stderr)
        status, queue, position, size, done, etag, last_modified, next_check, last_checked = \
            self.job(job_id)
        self.assertEqual(status, "completed")
        self.assertEqual((queue, position), ("Night", 0))
        self.assertEqual((size, done), (len(original), len(original)))
        self.assertEqual(etag, '"v1"')
        self.assertEqual(last_modified, LM)
        self.assertGreaterEqual(next_check - before, 550)
        self.assertLessEqual(next_check - before, 700)  # 600 s backoff
        self.assertEqual(sync_path.read_bytes(), original)
        self.assertEqual(list(self.downloads.glob("sync.bin.bak-*")), [])
        # Restart persistence: the persisted future next_check suppresses a
        # second check without any new HTTP request.
        requests = len(SyncHandler.requests)
        result = self.run_exe("--sync-check", str(self.db), str(job_id))
        self.assertEqual(result.returncode, 3)
        self.assertEqual(len(SyncHandler.requests), requests)


class SourceInvariantTests(unittest.TestCase):
    """Integration hooks the executable build cannot easily reach."""

    @classmethod
    def setUpClass(cls):
        cls.text = MAIN.read_text(encoding="utf-8", errors="replace")

    def test_scheduler_hook_claims_two_before_running_gate(self):
        text = self.text
        hook = text.index("process_sync_checks(app);")
        gate = text.index("if (!app->queue_running || app->shutdown) return;",
                          text.index("void advance_queue(App* app)"))
        self.assertLess(hook, gate)
        self.assertIn("db.sync_due_ids(epoch_seconds(), 2)", text)
        self.assertIn("state->in_progress.insert(id).second", text)
        self.assertIn("state->in_progress.erase(id);", text)

    def test_completion_keeps_sync_member_and_detaches_ordinary(self):
        self.assertIn("if (queue_is_sync(prior_queue)) ok = "
                      "finish_synced_job(id, prior_queue);", self.text)
        self.assertIn("else ok = detach_completed_job(id);", self.text)
        self.assertIn("q.kind='sync'", self.text)

    def test_migration_maps_only_when_kind_was_missing(self):
        self.assertIn("bool kind_was_missing", self.text)
        self.assertIn("plan_sync_kind_mapping(", self.text)
        self.assertIn("WHERE name=? AND kind='download'", self.text)
        self.assertIn("store.set_queue_sync(name, sync)", self.text)

    def test_check_uses_pinned_http_with_conditional_validators(self):
        self.assertIn('extra["If-None-Match"]', self.text)
        self.assertIn('extra["If-Modified-Since"]', self.text)
        self.assertIn('L"bytes=0-0"', self.text)
        self.assertIn("http_fetch_text(", self.text)


if __name__ == "__main__":
    unittest.main()
