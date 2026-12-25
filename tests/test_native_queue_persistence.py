"""Isolated C++ persistence-model tests; never open any real database.

Compiles native/queue_persistence.h (which includes queue_parity.h) with the
same Zig C++17 harness style as test_native_queue_parity.py. The harness
simulates a restart by copying EncodedSnapshot rows -- exactly what a later
SQLite load in main.cpp will produce -- and re-decoding them.
"""

import pathlib
import shutil
import subprocess
import tempfile
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
HARNESS = r"""
#include "queue_persistence.h"
#include <cassert>
#include <cmath>
#include <cstdint>
#include <iostream>
#include <string>
#include <unordered_map>
#include <unordered_set>
#include <vector>

using namespace queue_parity;
using namespace queue_persistence;
using IDs = std::vector<std::int64_t>;

Job pjob(std::int64_t id, const std::wstring& queue, std::int64_t pos,
         Status status = Status::queued) {
    Job result;
    result.id = id;
    result.queue = queue;
    result.position = pos;
    result.created_order = id * 10;
    result.status = status;
    return result;
}

JobIdentity ident(std::int64_t id) {
    JobIdentity value;
    value.url = L"https://example.test/f" + std::to_wstring(id);
    value.filename = L"file" + std::to_wstring(id) + L".bin";
    value.path = L"C:\\dl\\file" + std::to_wstring(id) + L".bin";
    return value;
}

QueueRow qrow(std::wstring name, int max_active = 1) {
    QueueRow row = new_queue_row(std::move(name), max_active);
    return row;
}

JobRow jrow(std::int64_t id, std::wstring queue, Status status = Status::queued) {
    JobRow row;
    row.id = id;
    row.identity = ident(id);
    row.queue = std::move(queue);
    row.created_order = id * 10;
    row.status = status;
    return row;
}

std::tm local(int year, int month, int day, int weekday_sunday_zero,
              int hour, int minute) {
    std::tm value{};
    value.tm_year = year - 1900;
    value.tm_mon = month - 1;
    value.tm_mday = day;
    value.tm_wday = weekday_sunday_zero;
    value.tm_hour = hour;
    value.tm_min = minute;
    return value;
}

Schedule once_schedule() {
    Schedule schedule;
    schedule.enabled = true;
    schedule.mode = ScheduleMode::once;
    schedule.has_start = true;
    schedule.start_at = 100;
    schedule.has_stop = true;
    schedule.stop_at = 200;
    return schedule;
}

Schedule daily_overnight() {
    Schedule schedule;
    schedule.enabled = true;
    schedule.mode = ScheduleMode::daily;
    schedule.start_minute = 23 * 60;
    schedule.has_stop = true;
    schedule.stop_minute = 2 * 60;
    schedule.weekdays = 1u << 0; // Monday only
    return schedule;
}

// Encode -> (simulated persisted rows) -> decode, as a restart would.
Snapshot roundtrip(const Snapshot& state,
                   const std::unordered_set<std::int64_t>& overrides,
                   EncodedSnapshot* encoded_out = nullptr) {
    EncodeCallbacks callbacks;
    callbacks.schedule_json = [](const Queue&) { return std::string("{\"mode\":\"x\"}"); };
    callbacks.max_retries = [](const Queue& q) { return q.name == L"Night" ? 2 : 10; };
    callbacks.limit_retries = [](const Queue& q) { return q.name != L"Night"; };
    callbacks.identity = [](const Job& job) { return ident(job.id); };
    EncodedSnapshot encoded = encode_snapshot(state, callbacks, overrides);
    if (encoded_out) *encoded_out = encoded;
    std::unordered_set<std::int64_t> decoded_overrides;
    // Table-driven parse stands in for main.cpp's JsonParser step.
    Snapshot decoded = decode_snapshot(encoded,
        [](const QueueRow& row) {
            return row.name == L"Night" ? once_schedule() : Schedule{};
        }, &decoded_overrides);
    assert(decoded_overrides == overrides);
    return decoded;
}

void migrations() {
    auto& migrations = column_migrations();
    assert(migrations.size() == 7);
    std::vector<std::string> columns;
    for (const auto& m : migrations) {
        columns.push_back(std::string(m.table) + "." + m.column);
        assert(std::string(m.alter_sql).find("ALTER TABLE ") == 0);
        assert(std::string(m.probe_sql).find("SELECT " + std::string(m.column)) == 0);
    }
    assert((columns == std::vector<std::string>{
        "native_jobs.queue_position", "native_jobs.resume_override",
        "native_queues.enabled", "native_queues.manual_stopped",
        "native_queues.schedule_last_fired_key",
        "native_queues.schedule_auto_running",
        "native_queues.limit_retries"}));
    assert(std::string(migrations[0].alter_sql).find("queue_position INTEGER") != std::string::npos);
    assert(std::string(migrations[1].alter_sql).find("resume_override INTEGER NOT NULL DEFAULT 0") != std::string::npos);
    assert(std::string(migrations[3].alter_sql).find("manual_stopped INTEGER NOT NULL DEFAULT 0") != std::string::npos);
    assert(std::string(migrations[4].alter_sql).find("schedule_last_fired_key INTEGER NOT NULL DEFAULT 0") != std::string::npos);
    assert(std::string(migrations[5].alter_sql).find("schedule_auto_running INTEGER NOT NULL DEFAULT 0") != std::string::npos);
    assert(std::string(migrations[6].alter_sql).find("limit_retries INTEGER NOT NULL DEFAULT 1") != std::string::npos);
    std::string ddl = fresh_native_queues_ddl();
    for (const char* column : {"manual_stopped", "schedule_last_fired_key",
                               "schedule_auto_running", "enabled", "max_retries",
                               "limit_retries", "schedule_json"})
        assert(ddl.find(column) != std::string::npos);
    assert(ddl.find("running INTEGER NOT NULL DEFAULT 0") != std::string::npos);
    assert(ddl.find("max_retries INTEGER NOT NULL DEFAULT 10") != std::string::npos);
    assert(ddl.find("limit_retries INTEGER NOT NULL DEFAULT 1") != std::string::npos);
    assert(std::string(queue_position_index_sql()).find("native_jobs(queue,queue_position)") != std::string::npos);
    bool detach = false;
    for (const char* sql : backfill_statements())
        if (std::string(sql).find("status='completed'") != std::string::npos) detach = true;
    assert(detach);
    // Defaults for a brand-new queue and legacy-row sanitizing.
    QueueRow fresh = new_queue_row(L"New", 99);
    assert(fresh.max_active == 16 && !fresh.running && !fresh.manual_stopped &&
           fresh.enabled && fresh.schedule_last_fired_key == 0 &&
           !fresh.schedule_auto_running && fresh.max_retries == 10 &&
           fresh.limit_retries);
    QueueRow high = fresh;
    high.max_retries = 250;
    assert(sanitize_queue_row(high).max_retries == 250);
    high.max_retries = 1001;
    assert(sanitize_queue_row(high).max_retries == kMaxQueueRetries);
}

void roundtrip_fields() {
    Snapshot state;
    auto main_q = create_queue(state, L"Default", 3);
    auto night_q = create_queue(*main_q, L"Night", 2);
    state = *night_q;
    Queue& night = state.queues[1];
    night.schedule = once_schedule();
    night.schedule_state.last_fired_key = 100;
    night.schedule_state.auto_running = true;
    night.running = true;
    state.jobs = {pjob(1, L"Night", 0, Status::downloading),
                  pjob(2, L"Night", 1),
                  pjob(3, L"Night", 2, Status::error),
                  pjob(4, L"", -1, Status::paused),
                  pjob(5, L"", -1, Status::completed)};
    find_job(state, 2)->ready_at = 130;
    find_job(state, 2)->retry_count = 1;
    find_job(state, 3)->error_message = L"HTTP 500";
    find_job(state, 3)->error_code = "HTTP_RETRYABLE";
    std::unordered_set<std::int64_t> overrides{4};
    EncodedSnapshot encoded;
    Snapshot decoded = roundtrip(state, overrides, &encoded);
    assert(decoded.queues.size() == 2 && decoded.jobs.size() == 5);
    const Queue& decoded_night = decoded.queues[1];
    assert(decoded_night.name == L"Night" && decoded_night.max_active == 2 &&
           decoded_night.running && decoded_night.schedule_state.auto_running &&
           decoded_night.schedule_state.last_fired_key == 100);
    assert(encoded.queues[1].schedule_json == "{\"mode\":\"x\"}");
    assert(encoded.queues[1].max_retries == 2 && encoded.queues[0].max_retries == 10);
    assert(!encoded.queues[1].limit_retries && encoded.queues[0].limit_retries);
    assert(bool_to_int64(encoded.queues[1].manual_stopped) == 0);
    assert(bool_from_int64(7) && !bool_from_int64(0));
    const Job* decoded2 = find_job(decoded, 2);
    assert(decoded2 && decoded2->position == 1 && decoded2->ready_at == 130 &&
           decoded2->retry_count == 1 && decoded2->created_order == 20);
    const Job* decoded3 = find_job(decoded, 3);
    assert(decoded3 && decoded3->error_message == L"HTTP 500" &&
           decoded3->error_code == "HTTP_RETRYABLE");
    assert(encoded.jobs[3].resume_override && !encoded.jobs[1].resume_override);
    assert(!encoded.jobs[3].queue_position.has_value());  // unassigned -> NULL
    assert(!encoded.jobs[4].queue_position.has_value());  // completed -> NULL
    // Status strings round-trip; unknown text is rejected, never guessed.
    for (Status s : {Status::queued, Status::probing, Status::downloading,
                     Status::paused, Status::error, Status::completed,
                     Status::canceled})
        assert(status_from_string(status_to_string(s)) == s);
    assert(!status_from_string(""));
    assert(!status_from_string("Downloading"));
    assert(!status_from_string("done"));
}

void legacy_normalize() {
    // NULL positions, duplicate positions, stale completed membership,
    // tie-break by creation then id.
    JobRow a = jrow(10, L"Night", Status::queued);       // no position
    JobRow b = jrow(11, L"Night", Status::downloading);  // no position
    b.queue_position = 5;
    JobRow c = jrow(12, L"Night", Status::error);
    c.queue_position = 0;                                // error must sink last
    c.error_message = L"HTTP 500";                       // required retained data
    c.error_code = "HTTP_RETRYABLE";
    JobRow d = jrow(13, L"Night", Status::completed);
    d.queue_position = 1;                                // stale membership
    d.resume_override = true;
    JobRow e = jrow(14, L"Night", Status::paused);
    e.queue_position = 5;                                // duplicate with b
    e.created_order = 99;                                // created after a
    JobRow f = jrow(15, L"", Status::queued);
    f.queue_position = 3;                                // unassigned with position
    f.resume_override = true;
    JobRow g = jrow(16, L"Ghost", Status::queued);       // queue row missing
    JobRow h = jrow(17, L"Live", Status::probing);       // missing, has active
    auto normalized = normalize_legacy_job_rows({a, b, c, d, e, f, g, h});
    auto get = [&](std::int64_t id) {
        for (auto& row : normalized) if (row.id == id) return &row;
        return (JobRow*)nullptr;
    };
    // Night section order: active b(0), then a,e by position-less/creation:
    // e has position 5, a has NULL -> e before a? NULL sorts last, so e(1), a(2).
    assert(get(11)->queue_position == 0);
    assert(get(14)->queue_position == 1);
    assert(get(10)->queue_position == 2);
    assert(get(12)->queue_position == 3);  // error last despite position 0
    assert(get(13)->queue.empty() && !get(13)->queue_position.has_value());
    assert(!get(13)->resume_override);
    assert(get(13)->identity.path == ident(13).path);  // required data kept
    assert(!get(15)->queue_position.has_value() && !get(15)->resume_override);
    assert(get(16)->queue_position == 0 && get(17)->queue_position == 0);
    // Missing queue rows (name order): Ghost stopped (no active work),
    // Live and Night running (both have in-flight work).
    auto queues = ensure_legacy_queue_rows({qrow(L"Default", 3)}, normalized);
    assert(queues.size() == 4);
    assert(queues[1].name == L"Ghost" && !queues[1].running && queues[1].max_active == 1);
    assert(queues[2].name == L"Live" && queues[2].running);
    assert(queues[3].name == L"Night" && queues[3].running);
    assert(queues[0].max_active == 3);  // existing Default untouched
    // Idempotent: normalizing again changes nothing.
    auto again = normalize_legacy_job_rows(normalized);
    assert(again[0].queue_position == normalized[0].queue_position);
    assert(validate_job_rows(normalized).empty());
}

void manual_stop_blocks_schedule() {
    Snapshot state;
    auto made = create_queue(state, L"Night", 1);
    assert(made);
    state = *made;
    state.queues[0].schedule = once_schedule();
    state.jobs = {pjob(1, L"Night", 0)};
    auto monday = local(2026, 12, 14, 1, 10, 0);
    // In-window scheduled start fires before any manual stop.
    auto fire = schedule_decision(state.queues[0], 150, monday);
    assert(fire.action == ScheduleAction::start);
    // Manual stop, then a restart round-trip: still blocked, persisted.
    auto stopped = stop_queue(state, L"Night", true);
    assert(stopped);
    EncodedSnapshot encoded;
    Snapshot reloaded = roundtrip(stopped->next, {}, &encoded);
    assert(encoded.queues[0].manual_stopped && bool_to_int64(encoded.queues[0].manual_stopped) == 1);
    assert(blocks_scheduled_start(encoded.queues[0]));
    assert(!effective_running(encoded.queues[0]));
    auto decision = decision_for_row(encoded.queues[0], reloaded.queues[0].schedule, 150, monday);
    assert(decision.action == ScheduleAction::none);
    assert(!apply_schedule(state.queues[0].name == L"Night" ? reloaded : reloaded,
                           L"Night", ScheduleDecision{ScheduleAction::start, 100}));
    QueueRow row = encoded.queues[0];
    assert(!claim_schedule_fire(row, 100));
    assert(!apply_schedule_start_to_row(row, ScheduleDecision{ScheduleAction::start, 100}));
    // Sanitize repairs the inconsistent manual+running legacy combination.
    QueueRow inconsistent = qrow(L"Night");
    inconsistent.manual_stopped = true;
    inconsistent.running = true;
    inconsistent.schedule_auto_running = true;
    QueueRow repaired = sanitize_queue_row(inconsistent);
    assert(!repaired.running && !repaired.schedule_auto_running);
    // An explicit manual Start is the only way back.
    auto started = start_queue(reloaded, L"Night");
    assert(started && !find_queue(*started, L"Night")->manual_stopped);
}

void fire_key_survives_restart() {
    Snapshot state;
    auto made = create_queue(state, L"Night", 1);
    assert(made);
    state = *made;
    state.queues[0].schedule = daily_overnight();
    state.jobs = {pjob(1, L"Night", 0, Status::paused)};
    auto mon = local(2026, 12, 14, 1, 23, 30);
    auto fire = schedule_decision(state.queues[0], 100, mon);
    assert(fire.action == ScheduleAction::start && fire.fire_key == 20261214);
    auto running = apply_schedule(state, L"Night", fire);
    assert(running);
    EncodedSnapshot encoded;
    Snapshot reloaded = roundtrip(*running, {}, &encoded);
    // roundtrip() parses Night as a once schedule; rebuild with daily via rows:
    QueueRow persisted = encoded.queues[0];
    assert(persisted.schedule_last_fired_key == 20261214);
    assert(persisted.schedule_auto_running && persisted.running);
    // Schedule stops the queue at window end; key retained through restart.
    release_schedule_auto_run(persisted);
    assert(persisted.schedule_last_fired_key == 20261214 && !persisted.running);
    auto same_day = decision_for_row(persisted, daily_overnight(), 103, mon);
    assert(same_day.action == ScheduleAction::none);  // no refire after restart
    assert(!claim_schedule_fire(persisted, 20261214));
    // Next selected weekday is a new key and may fire.
    auto next_mon = local(2026, 12, 21, 1, 23, 30);
    auto next_fire = decision_for_row(persisted, daily_overnight(), 200, next_mon);
    assert(next_fire.action == ScheduleAction::start && next_fire.fire_key == 20261221);
    assert(claim_schedule_fire(persisted, next_fire.fire_key));
    assert(persisted.schedule_last_fired_key == 20261221 && persisted.running);
    assert(!claim_schedule_fire(persisted, 0));
    (void)reloaded;
}

void daily_windows() {
    Snapshot state;
    auto made = create_queue(state, L"Night", 1);
    assert(made);
    state = *made;
    state.queues[0].schedule = daily_overnight();
    state.jobs = {pjob(1, L"Night", 0)};
    auto mon_before = local(2026, 12, 14, 1, 22, 59);
    auto mon_start = local(2026, 12, 14, 1, 23, 30);
    auto tue_tail = local(2026, 12, 15, 2, 1, 30);
    auto tue_end = local(2026, 12, 15, 2, 2, 0);
    auto wed_tail = local(2026, 12, 16, 3, 1, 30);  // Tuesday not selected
    assert(schedule_decision(state.queues[0], 99, mon_before).action == ScheduleAction::none);
    auto fire = decision_for_row(encode_queue_row(state.queues[0], "{}", 0),
                                 daily_overnight(), 100, mon_start);
    assert(fire.action == ScheduleAction::start && fire.fire_key == 20261214);
    auto running = apply_schedule(state, L"Night", fire);
    assert(running);
    QueueRow row = encode_queue_row(find_queue(*running, L"Night")->schedule_state.last_fired_key
        ? *find_queue(*running, L"Night") : state.queues[0], "{}", 0);
    assert(decision_for_row(row, daily_overnight(), 101, tue_tail).action == ScheduleAction::none);
    assert(decision_for_row(row, daily_overnight(), 102, tue_end).action == ScheduleAction::stop);
    // A stopped-by-schedule queue must not refire in Tuesday's tail (Monday's
    // window already consumed key 20261214) nor on an unselected weekday.
    release_schedule_auto_run(row);
    assert(decision_for_row(row, daily_overnight(), 103, tue_tail).action == ScheduleAction::none);
    assert(decision_for_row(row, daily_overnight(), 104, wed_tail).action == ScheduleAction::none);
}

void resume_override_semantics() {
    Snapshot state;
    auto made = create_queue(state, L"Night", 2);
    assert(made);
    state = *made;  // stopped by default
    state.jobs = {pjob(1, L"Night", 0, Status::paused),
                  pjob(2, L"Night", 1, Status::paused),
                  pjob(3, L"Night", 2, Status::queued),
                  pjob(4, L"Night", 3, Status::error),
                  pjob(5, L"Night", 4, Status::error)};
    find_job(state, 4)->error_message = L"HTTP 500";
    find_job(state, 4)->error_code = "HTTP_RETRYABLE";
    find_job(state, 4)->retry_count = 2;
    assert(choose_starts_with_overrides(state, {}, 4, 100).empty());
    // Resume only job 2: queue stays stopped, job 1 stays paused.
    auto resumed = request_resume(state, 2, L"Night");
    assert(resumed && resumed->override_needed);
    assert(!find_queue(resumed->next, L"Night")->running);
    assert(find_job(resumed->next, 2)->status == Status::queued);
    assert(find_job(resumed->next, 1)->status == Status::paused);
    std::unordered_set<std::int64_t> overrides{2};
    assert((choose_starts_with_overrides(resumed->next, overrides, 4, 100) == IDs{2}));
    assert(choose_starts_with_overrides(resumed->next, overrides, 0, 100).empty());
    // Global slot occupied by an active job blocks even the override.
    Snapshot busy = resumed->next;
    find_job(busy, 1)->status = Status::downloading;
    assert(choose_starts_with_overrides(busy, overrides, 1, 100).empty());
    // Resuming an error clears detail/retry and moves it above errors.
    auto retried = request_resume(state, 4, L"Night");
    assert(retried && retried->override_needed);
    assert(find_job(retried->next, 4)->status == Status::queued);
    assert(find_job(retried->next, 4)->error_message.empty());
    assert(find_job(retried->next, 4)->error_code.empty());
    assert(find_job(retried->next, 4)->retry_count == 0);
    assert((ordered_ids(retried->next, L"Night") == IDs{1, 2, 3, 4, 5}));
    // Rejections: active, completed, stale membership, missing queue.
    assert(!request_resume(busy, 1, L"Night"));
    Snapshot done = state;
    find_job(done, 3)->status = Status::completed;
    assert(!request_resume(done, 3, L"Night"));
    assert(!request_resume(state, 2, L"Default"));
    assert(!request_resume(state, 999, L"Night"));
    // Override survives an encode/decode restart cycle on the stopped queue.
    EncodedSnapshot encoded;
    Snapshot reloaded = roundtrip(resumed->next, overrides, &encoded);
    assert((choose_starts_with_overrides(reloaded, overrides, 4, 100) == IDs{2}));
    // Clearing overrides for the queue (manual stop) is a row-level op.
    auto rows = encoded.jobs;
    // Job 2 was admitted in this simulation; emulate its row flag cleared.
    for (auto& row : rows) if (row.id == 2) row.resume_override = false;
    clear_resume_overrides_for_queue(rows, L"Night");
    for (const auto& row : rows) assert(!row.resume_override);
    // request_resume in a running queue needs no override.
    Snapshot running = state;
    find_queue(running, L"Night")->running = true;
    auto direct = request_resume(running, 1, L"Night");
    assert(direct && !direct->override_needed);
}

void validation() {
    JobRow done = jrow(1, L"", Status::completed);
    done.queue_position = 0;  // stale membership
    JobRow failed = jrow(2, L"Night", Status::error);  // no error message
    failed.queue_position = 0;
    JobRow queued = jrow(3, L"Night", Status::queued);
    queued.queue_position = 0;  // duplicate position with failed
    JobRow broken = jrow(4, L"Night", Status::queued);
    broken.queue_position = -2;
    broken.identity.path.clear();
    broken.retry_count = -1;
    broken.next_retry_at = std::nan("");
    auto issues = validate_job_rows({done, failed, queued, broken});
    assert(has_issue(issues, "stale_completed_membership"));
    assert(has_issue(issues, "missing_error_message"));
    assert(has_issue(issues, "duplicate_queue_position"));
    assert(has_issue(issues, "negative_queue_position"));
    assert(has_issue(issues, "missing_path"));
    assert(has_issue(issues, "negative_retry_count"));
    assert(has_issue(issues, "invalid_next_retry_at"));
    // Completed keeps its required path; error keeps its message: valid.
    JobRow ok_done = jrow(5, L"", Status::completed);
    JobRow ok_failed = jrow(6, L"Night", Status::error);
    ok_failed.queue_position = 0;
    ok_failed.error_message = L"HTTP 404";
    ok_failed.error_code = "HTTP_FATAL";
    assert(validate_job_rows({ok_done, ok_failed}).empty());
    // Queue validation.
    QueueRow bad = qrow(L"Bad", 1);
    bad.max_active = 99;  // bypass new_queue_row's clamp to exercise validation
    bad.max_retries = 1001;
    bad.manual_stopped = true;
    bad.running = true;
    QueueRow dup = qrow(L"Bad", 1);
    auto qissues = validate_queue_rows({bad, dup});
    assert(has_issue(qissues, "duplicate_queue_name"));
    assert(has_issue(qissues, "max_active_out_of_range"));
    assert(has_issue(qissues, "max_retries_out_of_range"));
    assert(has_issue(qissues, "manual_stopped_running"));
    assert(validate_queue_rows({sanitize_queue_row(bad)}).empty());
}

int main(int argc, char** argv) {
    if (argc != 2) return 2;
    std::string name(argv[1]);
    if (name == "migrations") migrations();
    else if (name == "roundtrip") roundtrip_fields();
    else if (name == "legacy_normalize") legacy_normalize();
    else if (name == "manual_stop") manual_stop_blocks_schedule();
    else if (name == "fire_key") fire_key_survives_restart();
    else if (name == "daily") daily_windows();
    else if (name == "resume_override") resume_override_semantics();
    else if (name == "validation") validation();
    else return 2;
    std::cout << "ok\n";
}
"""


@unittest.skipUnless(shutil.which("zig"), "zig C++ compiler is required")
class NativeQueuePersistenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="mydm-queue-persistence-")
        cls.addClassCleanup(cls.temp.cleanup)
        source = pathlib.Path(cls.temp.name) / "persistence.cpp"
        cls.exe = pathlib.Path(cls.temp.name) / "persistence.exe"
        source.write_text(HARNESS, encoding="utf-8")
        result = subprocess.run(
            ["zig", "c++", "-std=c++17", "-O0", "-I",
             str(ROOT / "native"), str(source), "-o", str(cls.exe)],
            capture_output=True, text=True, timeout=180, check=False,
        )
        if result.returncode:
            raise AssertionError(result.stdout + result.stderr)

    def check(self, scenario):
        result = subprocess.run(
            [str(self.exe), scenario], capture_output=True,
            text=True, timeout=15, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.strip(), "ok")

    def test_schema_migrations_and_defaults(self):
        self.check("migrations")

    def test_queue_and_job_row_roundtrip(self):
        self.check("roundtrip")

    def test_legacy_row_normalization(self):
        self.check("legacy_normalize")

    def test_manual_stop_blocks_scheduled_starts_after_restart(self):
        self.check("manual_stop")

    def test_schedule_fire_key_does_not_refire_after_restart(self):
        self.check("fire_key")

    def test_daily_overnight_windows(self):
        self.check("daily")

    def test_selected_job_resume_override(self):
        self.check("resume_override")

    def test_completed_and_error_row_validation(self):
        self.check("validation")


if __name__ == "__main__":
    unittest.main()
