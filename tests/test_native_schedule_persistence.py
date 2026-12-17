"""Isolated C++ schedule-claim tests; never open any real database.

Compiles native/schedule_persistence.h (queue_persistence.h + queue_parity.h
+ json.h) with the same Zig C++17 harness style as the other native tests.
A restart is simulated by decoding rows to parity objects and re-encoding
them through queue_persistence, exactly the columns main.cpp will persist.
"""

import pathlib
import shutil
import subprocess
import tempfile
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
HARNESS = r"""
#include "schedule_persistence.h"
#include <cassert>
#include <cstdint>
#include <iostream>
#include <string>
#include <unordered_map>
#include <vector>

using namespace queue_parity;
using namespace queue_persistence;
using namespace schedule_persistence;
using IDs = std::vector<std::int64_t>;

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

JobIdentity ident(std::int64_t id) {
    JobIdentity value;
    value.url = L"https://example.test/f" + std::to_wstring(id);
    value.filename = L"file" + std::to_wstring(id) + L".bin";
    value.path = L"C:\\dl\\file" + std::to_wstring(id) + L".bin";
    return value;
}

QueueRow qrow(std::wstring name, const std::string& schedule_json) {
    QueueRow row = new_queue_row(std::move(name), 1);
    row.schedule_json = schedule_json;
    return row;
}

JobRow jrow(std::int64_t id, std::wstring queue, Status status = Status::queued,
            std::int64_t pos = 0) {
    JobRow row;
    row.id = id;
    row.identity = ident(id);
    row.queue = std::move(queue);
    row.queue_position = row.queue.empty() ? std::nullopt : std::optional<std::int64_t>(pos);
    row.created_order = id * 10;
    row.status = status;
    return row;
}

const JobRow* find_row(const std::vector<JobRow>& rows, std::int64_t id) {
    for (const auto& row : rows) if (row.id == id) return &row;
    return nullptr;
}

// Simulated restart: decode through queue_persistence and re-encode the
// persisted columns, as a fresh SQLite load + snapshot build would.
QueueRow restarted_queue(const QueueRow& row) {
    auto queue = decode_queue_row(row, parse_native_schedule(row));
    return encode_queue_row(queue, row.schedule_json, row.max_retries);
}

std::vector<JobRow> restarted_jobs(const std::vector<JobRow>& rows) {
    std::vector<JobRow> out;
    for (const auto& row : rows)
        out.push_back(encode_job_row(decode_job_row(row), row.identity,
                                     row.resume_override));
    return out;
}

bool disabled(const Schedule& s) {
    return !s.enabled && s.mode == ScheduleMode::none;
}

void parse_once() {
    auto s = parse_native_schedule(
        "{\"enabled\":true,\"mode\":\"once\",\"start_at\":100,\"stop_at\":200}");
    assert(s.enabled && s.mode == ScheduleMode::once && s.has_start &&
           s.start_at == 100 && s.has_stop && s.stop_at == 200 &&
           !s.start_on_startup && s.weekdays == 0x7f);
    // Numeric strings are accepted where main.cpp's number_or accepts them.
    s = parse_native_schedule(
        "{\"mode\":\"once\",\"start_at\":\"100\",\"stop_at\":\"200.5\"}");
    assert(s.enabled && s.has_start && s.start_at == 100 && s.has_stop &&
           s.stop_at == 200.5);
    // No enabled field: main.cpp still applies the gate, so enabled=true.
    s = parse_native_schedule("{\"mode\":\"once\",\"start_at\":100}");
    assert(s.enabled && s.has_start && !s.has_stop);
    s = parse_native_schedule(
        "{\"mode\":\"once\",\"start_at\":100,\"start_on_startup\":true}");
    assert(s.start_on_startup);
    // Fail-closed cases.
    assert(disabled(parse_native_schedule(
        "{\"enabled\":false,\"mode\":\"once\",\"start_at\":100}")));
    assert(disabled(parse_native_schedule("{\"enabled\":false}")));
    assert(disabled(parse_native_schedule("{\"mode\":\"once\"}")));  // no start
    assert(disabled(parse_native_schedule(
        "{\"mode\":\"once\",\"start_at\":\"abc\"}")));
    assert(disabled(parse_native_schedule(
        "{\"mode\":\"once\",\"start_at\":0}")));  // 0 = absent in main.cpp
    assert(disabled(parse_native_schedule(
        "{\"mode\":\"once\",\"start_at\":-5}")));
    assert(disabled(parse_native_schedule(
        "{\"mode\":\"once\",\"start_at\":\"inf\"}")));
    assert(disabled(parse_native_schedule(
        "{\"mode\":\"weekly\",\"start_at\":100}")));  // unknown mode
    // Unparseable stop_at falls back to "no stop", mirroring main.cpp.
    s = parse_native_schedule(
        "{\"mode\":\"once\",\"start_at\":100,\"stop_at\":\"soon\"}");
    assert(s.enabled && s.has_start && !s.has_stop);
}

void parse_daily() {
    auto s = parse_native_schedule(
        "{\"mode\":\"daily\",\"time\":\"23:00\",\"stop_time\":\"02:00\","
        "\"days\":[0,2]}");
    assert(s.enabled && s.mode == ScheduleMode::daily &&
           s.start_minute == 23 * 60 && s.has_stop &&
           s.stop_minute == 2 * 60 && s.weekdays == ((1u << 0) | (1u << 2)));
    // Absent/empty days select every day (main.cpp selected[] defaults).
    assert(parse_native_schedule("{\"mode\":\"daily\",\"time\":\"09:05\"}")
               .weekdays == 0x7f);
    assert(parse_native_schedule("{\"mode\":\"daily\",\"time\":\"9:05\",\"days\":[]}")
               .start_minute == 9 * 60 + 5);
    // Fractional days truncate (main.cpp int(strtod)); out-of-range ignored;
    // string entries are ignored exactly as in main.cpp.
    s = parse_native_schedule(
        "{\"mode\":\"daily\",\"time\":\"09:00\",\"days\":[7,-1,2.9,\"1\"]}");
    assert(s.weekdays == (1u << 2));
    // A non-empty days array with no usable entry selects nothing.
    s = parse_native_schedule(
        "{\"mode\":\"daily\",\"time\":\"09:00\",\"days\":[\"1\"]}");
    assert(s.enabled && s.weekdays == 0);
    // Invalid stop_time -> no stop (main.cpp fallback); invalid time -> none.
    s = parse_native_schedule(
        "{\"mode\":\"daily\",\"time\":\"09:00\",\"stop_time\":\"25:00\"}");
    assert(s.enabled && !s.has_stop);
    assert(disabled(parse_native_schedule("{\"mode\":\"daily\"}")));
    assert(disabled(parse_native_schedule("{\"mode\":\"daily\",\"time\":\"24:00\"}")));
    assert(disabled(parse_native_schedule("{\"mode\":\"daily\",\"time\":\"09:60\"}")));
    assert(disabled(parse_native_schedule("{\"mode\":\"daily\",\"time\":900}")));
}

void once_start_no_refire() {
    QueueRow row = qrow(L"Night",
        "{\"enabled\":true,\"mode\":\"once\",\"start_at\":100,\"stop_at\":200}");
    std::vector<JobRow> jobs = {jrow(1, L"Night", Status::paused, 0),
                                jrow(2, L"Night", Status::queued, 1),
                                jrow(3, L"Night", Status::error, 2),
                                jrow(4, L"Other", Status::paused, 0)};
    auto mon = local(2026, 12, 14, 1, 10, 0);
    assert(plan_schedule_fire(row, jobs, 99, mon).action == FireAction::none);
    auto plan = plan_schedule_fire(row, jobs, 150, mon);
    assert(plan.active() && plan.action == FireAction::start &&
           plan.fire_key == 100 && !plan.startup);
    assert(apply_schedule_plan(row, jobs, plan));
    assert(row.running && row.schedule_auto_running && !row.manual_stopped &&
           row.schedule_last_fired_key == 100);
    assert(find_row(jobs, 1)->status == Status::queued);   // paused -> queued
    assert(find_row(jobs, 2)->status == Status::queued);
    assert(find_row(jobs, 3)->status == Status::error);    // untouched
    assert(find_row(jobs, 4)->status == Status::paused);   // other queue
    // While running in-window: no second claim.
    assert(plan_schedule_fire(row, jobs, 151, mon).action == FireAction::none);
    // Simulated restart (encode/decode): consumed key does not refire.
    QueueRow row2 = restarted_queue(row);
    std::vector<JobRow> jobs2 = restarted_jobs(jobs);
    assert(row2.schedule_last_fired_key == 100 && row2.schedule_auto_running &&
           row2.running);
    assert(plan_schedule_fire(row2, jobs2, 150, mon).action == FireAction::none);
    // Even after the schedule stopped it (persisted stopped state), the
    // same window must not fire again on a later restart at the same time.
    auto stopped = plan_schedule_fire(row2, jobs2, 200, mon);
    assert(stopped.action == FireAction::stop);
    assert(apply_schedule_plan(row2, jobs2, stopped));
    QueueRow row3 = restarted_queue(row2);
    std::vector<JobRow> jobs3 = restarted_jobs(jobs2);
    assert(!row3.running && !row3.schedule_auto_running &&
           row3.schedule_last_fired_key == 100);
    assert(plan_schedule_fire(row3, jobs3, 150, mon).action == FireAction::none);
    // A hand-built replay of the consumed claim is refused by apply too.
    ClaimPlan replay;
    replay.action = FireAction::start;
    replay.queue_name = L"Night";
    replay.fire_key = 100;
    assert(!apply_schedule_plan(row3, jobs3, replay) && !row3.running);
}

void once_stop_plan() {
    QueueRow row = qrow(L"Night",
        "{\"mode\":\"once\",\"start_at\":100,\"stop_at\":200}");
    row.running = true;
    row.schedule_auto_running = true;
    row.schedule_last_fired_key = 100;
    std::vector<JobRow> jobs = {jrow(1, L"Night", Status::downloading, 0),
                                jrow(2, L"Night", Status::queued, 1),
                                jrow(3, L"Night", Status::paused, 2),
                                jrow(4, L"Other", Status::downloading, 0)};
    jobs[1].resume_override = true;
    auto mon = local(2026, 12, 14, 1, 10, 0);
    assert(plan_schedule_fire(row, jobs, 150, mon).action == FireAction::none);
    auto plan = plan_schedule_fire(row, jobs, 200, mon);  // at stop_at
    assert(plan.action == FireAction::stop && plan.fire_key == 0 &&
           (plan.pause_ids == IDs{1}));
    assert(apply_schedule_plan(row, jobs, plan));
    assert(!row.running && !row.schedule_auto_running && !row.manual_stopped &&
           row.schedule_last_fired_key == 100);  // key retained
    assert(find_row(jobs, 1)->status == Status::downloading);  // signalled, parity-stop semantics
    assert(find_row(jobs, 2)->status == Status::paused);       // queued -> paused
    assert(!find_row(jobs, 2)->resume_override);               // cleared on stop
    assert(find_row(jobs, 3)->status == Status::paused);
    assert(find_row(jobs, 4)->status == Status::downloading);  // other queue
    assert(plan_schedule_fire(row, jobs, 201, mon).action == FireAction::none);
}

void daily_spillover() {
    QueueRow row = qrow(L"Night",
        "{\"mode\":\"daily\",\"time\":\"23:00\",\"stop_time\":\"02:00\","
        "\"days\":[0]}");
    std::vector<JobRow> jobs = {jrow(1, L"Night", Status::paused, 0),
                                jrow(2, L"Night", Status::downloading, 1)};
    auto mon_before = local(2026, 12, 14, 1, 22, 59);
    auto mon_start = local(2026, 12, 14, 1, 23, 30);
    auto tue_tail = local(2026, 12, 15, 2, 1, 30);
    auto tue_end = local(2026, 12, 15, 2, 2, 0);
    assert(plan_schedule_fire(row, jobs, 99, mon_before).action == FireAction::none);
    auto plan = plan_schedule_fire(row, jobs, 100, mon_start);
    assert(plan.action == FireAction::start && plan.fire_key == 20261214);
    assert(apply_schedule_plan(row, jobs, plan));
    // Inside Tuesday's tail of Monday's window: still running, no stop yet.
    assert(plan_schedule_fire(row, jobs, 101, tue_tail).action == FireAction::none);
    auto stop = plan_schedule_fire(row, jobs, 102, tue_end);
    assert(stop.action == FireAction::stop && (stop.pause_ids == IDs{2}));
    assert(apply_schedule_plan(row, jobs, stop));
    // The tail belongs to Monday's already-consumed key: no refire.
    QueueRow row2 = restarted_queue(row);
    std::vector<JobRow> jobs2 = restarted_jobs(jobs);
    assert(plan_schedule_fire(row2, jobs2, 103, tue_tail).action == FireAction::none);
    // Next Monday is a new key and may fire again.
    auto next = plan_schedule_fire(row2, jobs2, 104, local(2026, 12, 21, 1, 23, 30));
    assert(next.action == FireAction::start && next.fire_key == 20261221);
}

void weekdays_filtering() {
    QueueRow row = qrow(L"Day",
        "{\"mode\":\"daily\",\"time\":\"09:00\",\"stop_time\":\"17:00\","
        "\"days\":[1]}");  // Tuesday only (Monday=0)
    std::vector<JobRow> jobs = {jrow(1, L"Day", Status::paused, 0)};
    auto mon = local(2026, 12, 14, 1, 10, 0);
    auto tue = local(2026, 12, 15, 2, 10, 0);
    assert(plan_schedule_fire(row, jobs, 100, mon).action == FireAction::none);
    auto plan = plan_schedule_fire(row, jobs, 101, tue);
    assert(plan.action == FireAction::start && plan.fire_key == 20261215);
    // Overnight spillover keys to the SELECTED previous day: a fresh row on
    // Tuesday 01:30 fires for Monday's window, Wednesday 01:30 does not.
    QueueRow night = qrow(L"Night",
        "{\"mode\":\"daily\",\"time\":\"23:00\",\"stop_time\":\"02:00\","
        "\"days\":[0]}");
    std::vector<JobRow> njobs = {jrow(1, L"Night", Status::paused, 0)};
    auto tail = plan_schedule_fire(night, njobs, 102, local(2026, 12, 15, 2, 1, 30));
    assert(tail.action == FireAction::start && tail.fire_key == 20261214);
    assert(plan_schedule_fire(night, njobs, 103, local(2026, 12, 16, 3, 1, 30))
               .action == FireAction::none);
}

void manual_stop_blocking() {
    QueueRow row = qrow(L"Night",
        "{\"mode\":\"once\",\"start_at\":100,\"stop_at\":900}");
    std::vector<JobRow> jobs = {jrow(1, L"Night", Status::paused, 0),
                                jrow(2, L"Night", Status::downloading, 1)};
    auto mon = local(2026, 12, 14, 1, 10, 0);
    // Explicit manual Stop blocks the in-window scheduled start...
    assert(apply_manual_stop(row, jobs));
    assert(row.manual_stopped && !row.running && !row.schedule_auto_running);
    assert(plan_schedule_fire(row, jobs, 150, mon).action == FireAction::none);
    ClaimPlan manual;
    manual.action = FireAction::start;
    manual.queue_name = L"Night";
    manual.fire_key = 100;
    assert(!apply_schedule_plan(row, jobs, manual) && !row.running);
    // ...until an explicit manual Start clears manual/auto flags (and only
    // paused members move; the active member is not in any pause list).
    assert(apply_manual_start(row, jobs));
    assert(row.running && !row.manual_stopped && !row.schedule_auto_running);
    assert(find_row(jobs, 1)->status == Status::queued);
    // Manual stop again: pause_ids carry the active member for signalling.
    std::vector<std::int64_t> pause_ids;
    jobs[0].resume_override = true;
    assert(apply_manual_stop(row, jobs, &pause_ids));
    assert((pause_ids == IDs{2}));
    assert(find_row(jobs, 1)->status == Status::paused);
    assert(!find_row(jobs, 1)->resume_override);
    // The block survives a simulated restart.
    QueueRow row2 = restarted_queue(row);
    std::vector<JobRow> jobs2 = restarted_jobs(jobs);
    assert(row2.manual_stopped);
    assert(plan_schedule_fire(row2, jobs2, 151, mon).action == FireAction::none);
}

void invalid_disabled_none() {
    auto mon = local(2026, 12, 14, 1, 10, 0);
    const char* texts[] = {"", "not json", "[]", "{}", "{",
        "{\"mode\":\"once\"}",
        "{\"enabled\":false,\"mode\":\"daily\",\"time\":\"09:00\"}",
        "{\"mode\":\"bogus\",\"time\":\"09:00\"}",
        "{\"mode\":\"daily\",\"time\":\"99:99\"}",
        "{\"mode\":\"daily\",\"time\":\"09:00\",\"days\":[\"1\"]}"};
    for (const char* text : texts) {
        QueueRow row = qrow(L"Night", text);
        std::vector<JobRow> jobs = {jrow(1, L"Night", Status::paused, 0)};
        auto plan = plan_schedule_fire(row, jobs, 150, mon);
        assert(plan.action == FireAction::none && !plan.active());
        assert(!apply_schedule_plan(row, jobs, plan) && !row.running &&
               find_row(jobs, 1)->status == Status::paused);
    }
    // Invalid JSON parses to the same disabled schedule as enabled:false.
    assert(disabled(parse_native_schedule("not json")));
    assert(disabled(parse_native_schedule("[]")));
}

void stop_only_auto() {
    auto mon = local(2026, 12, 14, 1, 10, 0);
    // Manually started queue at/after once stop_at: parity's raw decision
    // says stop, the claim plan must refuse (never stop a manual queue).
    QueueRow manual = qrow(L"Night",
        "{\"mode\":\"once\",\"start_at\":100,\"stop_at\":200}");
    manual.running = true;  // auto_running stays false: user started it
    std::vector<JobRow> jobs = {jrow(1, L"Night", Status::downloading, 0)};
    auto raw = decision_for_row(manual, parse_native_schedule(manual), 250, mon);
    assert(raw.action == ScheduleAction::stop);  // parity alone would stop
    auto plan = plan_schedule_fire(manual, jobs, 250, mon);
    assert(plan.action == FireAction::none);
    assert(!apply_schedule_plan(manual, jobs, plan) && manual.running);
    ClaimPlan hand_stop;
    hand_stop.action = FireAction::stop;
    hand_stop.queue_name = L"Night";
    hand_stop.pause_ids = {1};
    assert(!apply_schedule_plan(manual, jobs, hand_stop) && manual.running);
    // Daily window end likewise leaves a manually started queue alone.
    QueueRow daily = qrow(L"Day",
        "{\"mode\":\"daily\",\"time\":\"09:00\",\"stop_time\":\"17:00\"}");
    daily.running = true;
    auto evening = local(2026, 12, 14, 1, 18, 0);
    assert(plan_schedule_fire(daily, jobs, 100, evening).action == FireAction::none);
    // The same once window DOES stop a schedule-started queue...
    QueueRow auto_row = manual;
    auto_row.schedule_auto_running = true;
    auto_row.schedule_last_fired_key = 100;
    jobs[0].queue = L"Night";
    auto stop = plan_schedule_fire(auto_row, jobs, 250, mon);
    assert(stop.action == FireAction::stop && (stop.pause_ids == IDs{1}));
    // ...and disabling the schedule stops an auto queue (parity/Python),
    // while still never touching a manually started one.
    QueueRow disabled_auto = qrow(L"Night",
        "{\"enabled\":false,\"mode\":\"once\",\"start_at\":100,\"stop_at\":200}");
    disabled_auto.running = true;
    disabled_auto.schedule_auto_running = true;
    assert(plan_schedule_fire(disabled_auto, jobs, 150, mon).action ==
           FireAction::stop);
    QueueRow disabled_manual = disabled_auto;
    disabled_manual.schedule_auto_running = false;
    assert(plan_schedule_fire(disabled_manual, jobs, 150, mon).action ==
           FireAction::none);
}

void startup_only_at_boot() {
    auto mon_morning = local(2026, 12, 14, 1, 10, 0);
    QueueRow row = qrow(L"Night",
        "{\"mode\":\"daily\",\"time\":\"23:00\",\"start_on_startup\":true}");
    std::vector<JobRow> jobs = {jrow(1, L"Night", Status::paused, 0)};
    // Outside the window and not at boot: no fire.
    assert(plan_schedule_fire(row, jobs, 100, mon_morning).action ==
           FireAction::none);
    // At boot (startup=true): fires once with no window key to claim.
    auto plan = plan_schedule_fire(row, jobs, 100, mon_morning, true);
    assert(plan.action == FireAction::start && plan.fire_key == 0 && plan.startup);
    assert(apply_schedule_plan(row, jobs, plan));
    assert(row.running && row.schedule_auto_running &&
           row.schedule_last_fired_key == 0);
    assert(find_row(jobs, 1)->status == Status::queued);
    // Without start_on_startup, startup=true alone never fires.
    QueueRow plain = qrow(L"Night", "{\"mode\":\"daily\",\"time\":\"23:00\"}");
    assert(plan_schedule_fire(plain, jobs, 100, mon_morning, true).action ==
           FireAction::none);
    // start_on_startup never overrides an explicit manual stop.
    QueueRow stopped = row;
    stopped.running = false;
    stopped.schedule_auto_running = false;
    stopped.manual_stopped = true;
    assert(plan_schedule_fire(stopped, jobs, 100, mon_morning, true).action ==
           FireAction::none);
    // Nor an already-expired once window.
    QueueRow expired = qrow(L"Night",
        "{\"mode\":\"once\",\"start_at\":100,\"stop_at\":200,"
        "\"start_on_startup\":true}");
    assert(plan_schedule_fire(expired, jobs, 300, mon_morning, true).action ==
           FireAction::none);
}

int main(int argc, char** argv) {
    if (argc != 2) return 2;
    std::string name(argv[1]);
    if (name == "parse_once") parse_once();
    else if (name == "parse_daily") parse_daily();
    else if (name == "once_start_no_refire") once_start_no_refire();
    else if (name == "once_stop") once_stop_plan();
    else if (name == "daily_spillover") daily_spillover();
    else if (name == "weekdays") weekdays_filtering();
    else if (name == "manual_stop") manual_stop_blocking();
    else if (name == "invalid_disabled") invalid_disabled_none();
    else if (name == "stop_only_auto") stop_only_auto();
    else if (name == "startup") startup_only_at_boot();
    else return 2;
    std::cout << "ok\n";
}
"""


@unittest.skipUnless(shutil.which("zig"), "zig C++ compiler is required")
class NativeSchedulePersistenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="mydm-schedule-persistence-")
        cls.addClassCleanup(cls.temp.cleanup)
        source = pathlib.Path(cls.temp.name) / "schedule_persistence.cpp"
        cls.exe = pathlib.Path(cls.temp.name) / "schedule_persistence.exe"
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

    def test_parse_once_numeric_and_string_epochs(self):
        self.check("parse_once")

    def test_parse_daily_time_stop_and_days(self):
        self.check("parse_daily")

    def test_once_start_claim_no_refire_after_restart(self):
        self.check("once_start_no_refire")

    def test_once_stop_at_plan(self):
        self.check("once_stop")

    def test_daily_window_and_previous_day_spillover(self):
        self.check("daily_spillover")

    def test_weekdays_filtering(self):
        self.check("weekdays")

    def test_manual_stop_blocks_until_manual_start(self):
        self.check("manual_stop")

    def test_invalid_or_disabled_schedule_is_none(self):
        self.check("invalid_disabled")

    def test_stop_only_when_auto_running(self):
        self.check("stop_only_auto")

    def test_start_on_startup_only_at_boot(self):
        self.check("startup")


if __name__ == "__main__":
    unittest.main()
