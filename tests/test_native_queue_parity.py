"""Isolated C++ decision tests; never open the installed or native preview DB.

Compile the header as an ordinary C++17 translation unit (no Win32, SQLite, or
running MyDM executable needed). The harness owns a disposable snapshot only.
"""

import pathlib
import shutil
import subprocess
import tempfile
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
HARNESS = r"""
#include "queue_parity.h"
#include <cassert>
#include <cstdint>
#include <iostream>
#include <string>
#include <vector>

using namespace queue_parity;
using IDs = std::vector<std::int64_t>;

Job job(std::int64_t id, const std::wstring& queue, std::int64_t pos,
        Status status = Status::queued) {
    Job result;
    result.id = id;
    result.queue = queue;
    result.position = pos;
    result.created_order = id;
    result.status = status;
    return result;
}

Snapshot fixture() {
    Snapshot state;
    auto main = create_queue(state, L"Default", 2);
    assert(main && !main->queues[0].running);
    auto other = create_queue(*main, L"Night", 2);
    assert(other && !other->queues[1].running);
    return *other;
}

void stopped() {
    Snapshot state = fixture();
    state.jobs = {job(1, L"Default", 0), job(2, L"Night", 0)};
    assert(choose_starts(state, 4, 100).empty());
    auto reassigned = assign(state, {1}, L"Night");
    assert(reassigned && !find_queue(*reassigned, L"Night")->running);
    assert(choose_starts(*reassigned, 4, 100).empty());
    auto started = start_queue(*reassigned, L"Night");
    assert(started && (choose_starts(*started, 4, 100) == IDs{2, 1}));
    auto stopped = stop_queue(*started, L"Night");
    assert(stopped && stopped->pause_ids.empty());
    assert(find_queue(stopped->next, L"Night")->manual_stopped);
    assert(choose_starts(stopped->next, 4, 100).empty());
    assert(!create_queue(state, L"Night"));
    assert(!assign(state, {1, 1}, L"Night"));
    assert(!assign(state, {999}, L"Night"));
}

void ordering() {
    Snapshot state = fixture();
    state.jobs = {job(1, L"Default", 0, Status::downloading),
                  job(2, L"Default", 1), job(3, L"Default", 2),
                  job(4, L"Default", 3, Status::error),
                  job(5, L"Default", 4, Status::error),
                  job(6, L"Night", 0)};
    assert((ordered_ids(state, L"Default") == IDs{1, 2, 3, 4, 5}));
    auto self = assign(state, {2}, L"Default");
    assert(self && (ordered_ids(*self, L"Default") == IDs{1, 2, 3, 4, 5}));
    assert(!reorder(state, L"Default", {1, 2, 3, 4, 5})); // active ID
    assert(!reorder(state, L"Default", {3, 2, 4, 6}));   // cross queue
    assert(!reorder(state, L"Default", {3, 2, 4, 4}));   // duplicate
    assert(!reorder(state, L"Default", {4, 2, 3, 5}));   // cross section
    auto changed = reorder(state, L"Default", {3, 2, 5, 4});
    assert(changed && (ordered_ids(*changed, L"Default") == IDs{1, 3, 2, 5, 4}));
    for (int i = 0; i < 5; ++i)
        assert(find_job(*changed, ordered_ids(*changed, L"Default")[i])->position == i);
    assert((ordered_ids(state, L"Default") == IDs{1, 2, 3, 4, 5}));
}

void transitions() {
    Snapshot state = fixture();
    state.jobs = {job(1, L"Default", 0, Status::downloading),
                  job(2, L"Default", 1), job(3, L"Default", 2),
                  job(4, L"Default", 3, Status::error)};
    auto failed = fail(state, 1, L"Default", L"HTTP 500", "HTTP_RETRYABLE");
    assert(failed && (ordered_ids(*failed, L"Default") == IDs{2, 3, 4, 1}));
    assert(find_job(*failed, 1)->error_code == "HTTP_RETRYABLE");
    assert(find_job(*failed, 1)->error_message == L"HTTP 500");
    assert(!fail(*failed, 1, L"Default", L"again", "ERROR"));
    assert(!fail(state, 1, L"Night", L"late", "ERROR"));
    auto started = start_queue(*failed, L"Default");
    assert(started && (choose_starts(*started, 1, 100) == IDs{2}));
    assert((choose_starts(*started, 2, 100) == IDs{2, 3}));
    auto retrying = retry(*started, 1, L"Default");
    assert(retrying && (ordered_ids(*retrying, L"Default") == IDs{2, 3, 1, 4}));
    assert(find_job(*retrying, 1)->status == Status::queued);
    assert(find_job(*retrying, 1)->error_code.empty());
    assert(!retry(*retrying, 1, L"Default"));
    assert(!retry_eligible(*find_job(*failed, 1), 0));
    assert(!defer_retry(*failed, 1, L"Default", 2, 100, true));
    auto deferred = defer_retry(*failed, 1, L"Default", 2, 100);
    assert(deferred && find_job(*deferred, 1)->status == Status::queued);
    assert(find_job(*deferred, 1)->ready_at == 130);
    assert(find_job(*deferred, 1)->retry_count == 1);
    assert(find_job(*deferred, 1)->error_code == "HTTP_RETRYABLE");
    assert((choose_starts(*start_queue(*deferred, L"Default"), 2, 129) == IDs{2, 3}));
    assert(!defer_retry(*deferred, 1, L"Default", 2, 200));
    auto fatal = *failed;
    find_job(fatal, 1)->error_code = "HTTP_FATAL";
    assert(!retry_eligible(*find_job(fatal, 1), 10));
    auto finishing = *retrying;
    find_job(finishing, 2)->status = Status::downloading;
    assert(!finish(finishing, 2, L"Night"));
    auto finished = finish(finishing, 2, L"Default");
    assert(finished && find_job(*finished, 2)->status == Status::completed);
    assert(find_job(*finished, 2)->queue.empty());
    auto done_state = *retrying;
    find_job(done_state, 3)->status = Status::completed;
    assert(!complete(done_state, 3, L"Night")); // late stale queue identity
    auto detached = complete(done_state, 3, L"Default");
    assert(detached && find_job(*detached, 3)->queue.empty());
    assert(find_job(*detached, 3)->position == -1);
    assert((ordered_ids(*detached, L"Default") == IDs{2, 1, 4}));
    assert(find_job(*detached, 3)->status == Status::completed);
    assert(!complete(*detached, 3, L"Default"));
    assert(find_job(state, 3)->queue == L"Default");
    assert(!assign(*detached, {3}, L"Night"));
    auto legacy = done_state;
    find_job(legacy, 4)->status = Status::completed;
    auto repaired = normalized(legacy);
    assert(find_job(repaired, 3)->queue.empty());
    assert(find_job(repaired, 4)->queue.empty());
    assert(repaired.jobs.size() == legacy.jobs.size());
}

void limits() {
    Snapshot state = fixture();
    state.queues[0].running = true;
    state.queues[1].running = true;
    state.jobs = {job(1, L"Default", 0, Status::downloading),
                  job(2, L"Default", 1), job(3, L"Default", 2),
                  job(4, L"Night", 0), job(5, L"Night", 1),
                  job(6, L"", -1, Status::downloading),
                  job(7, L"Night", 2, Status::paused),
                  job(8, L"Night", 3, Status::error)};
    find_job(state, 4)->ready_at = 200;
    assert((choose_starts(state, 3, 100) == IDs{2})); // two slots occupied
    assert((choose_starts(state, 4, 100) == IDs{2, 5}));
    assert((choose_starts(state, 4, 201) == IDs{2, 4}));
    state.queues[0].max_active = 1;
    assert((choose_starts(state, 4, 100) == IDs{5}));
    auto stopped = stop_queue(state, L"Default");
    assert(stopped && (stopped->pause_ids == IDs{1}));
    assert(find_job(stopped->next, 1)->status == Status::downloading);
    assert(find_job(stopped->next, 2)->status == Status::paused);
    assert((choose_starts(stopped->next, 4, 100) == IDs{5}));
    state.queues[1].enabled = false;
    assert(choose_starts(state, 4, 100).empty());
}

void requested_start() {
    Snapshot state = fixture();
    state.jobs = {job(1, L"Night", 0, Status::paused),
                  job(2, L"Night", 1, Status::paused),
                  job(3, L"Night", 2),
                  job(4, L"Night", 3, Status::error),
                  job(5, L"Default", 0, Status::downloading)};
    assert(!request_start(state, 5, L"Default")); // active
    assert(!request_start(state, 1, L"Default")); // stale membership
    auto selected = request_start(state, 2, L"Night");
    assert(selected && find_queue(*selected, L"Night")->running);
    assert(find_job(*selected, 1)->status == Status::paused);
    assert((ordered_ids(*selected, L"Night") == IDs{2, 1, 3, 4}));
    assert((choose_starts(*selected, 2, 100) == IDs{2}));
    assert((choose_starts(*selected, 1, 100) == IDs{})); // global slot occupied
    auto reset = request_start(*selected, 4, L"Night");
    assert(reset && (ordered_ids(*reset, L"Night") == IDs{4, 2, 1, 3}));
    assert((choose_starts(*reset, 2, 100) == IDs{4}));
    assert(find_job(state, 4)->status == Status::error);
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

void schedule() {
    Snapshot state = fixture();
    Queue& queue = state.queues[1];
    queue.schedule.enabled = true;
    queue.schedule.mode = ScheduleMode::once;
    queue.schedule.has_start = true;
    queue.schedule.start_at = 100;
    queue.schedule.has_stop = true;
    queue.schedule.stop_at = 200;
    state.jobs = {job(1, L"Night", 0)};
    auto monday = local(2026, 12, 14, 1, 10, 0);
    assert(schedule_decision(queue, 99, monday).action == ScheduleAction::none);
    auto fire = schedule_decision(queue, 100, monday);
    assert(fire.action == ScheduleAction::start && fire.fire_key == 100);
    auto running = apply_schedule(state, L"Night", fire);
    assert(running && find_queue(*running, L"Night")->running);
    assert((choose_starts(*running, 1, 101) == IDs{1}));
    assert(schedule_decision(*find_queue(*running, L"Night"), 150, monday).action ==
           ScheduleAction::none);
    auto expiry = schedule_decision(*find_queue(*running, L"Night"), 200, monday);
    assert(expiry.action == ScheduleAction::stop);
    assert(!apply_schedule(*running, L"Night", expiry)); // cannot lose pause IDs
    auto expired = stop_queue(*running, L"Night", false);
    assert(expired && !find_queue(expired->next, L"Night")->running);
    assert(schedule_decision(*find_queue(expired->next, L"Night"), 201, monday).action ==
           ScheduleAction::none);
    auto manual = stop_queue(state, L"Night");
    assert(manual && schedule_decision(*find_queue(manual->next, L"Night"),
                                      150, monday).action == ScheduleAction::none);
    assert(start_queue(manual->next, L"Night")->queues[1].manual_stopped == false);
}

void daily() {
    Snapshot state = fixture();
    auto& queue = state.queues[1];
    queue.schedule.enabled = true;
    queue.schedule.mode = ScheduleMode::daily;
    queue.schedule.start_minute = 23 * 60;
    queue.schedule.has_stop = true;
    queue.schedule.stop_minute = 2 * 60;
    queue.schedule.weekdays = 1u << 0; // Monday only
    auto mon = local(2026, 12, 14, 1, 23, 30);
    auto tue = local(2026, 12, 15, 2, 1, 30);
    auto later = local(2026, 12, 15, 2, 2, 0);
    auto fire = schedule_decision(queue, 100, mon);
    assert(fire.action == ScheduleAction::start && fire.fire_key == 20261214);
    auto started = apply_schedule(state, L"Night", fire);
    assert(started);
    auto& running = *find_queue(*started, L"Night");
    assert(schedule_decision(running, 101, tue).action == ScheduleAction::none);
    assert(schedule_decision(running, 102, later).action == ScheduleAction::stop);
    auto stopped = stop_queue(*started, L"Night", false);
    assert(stopped);
    assert(schedule_decision(*find_queue(stopped->next, L"Night"), 103, tue).action ==
           ScheduleAction::none); // repeated wall clock after DST fall-back
    assert(schedule_decision(*find_queue(stopped->next, L"Night"), 104,
                             local(2026, 12, 21, 1, 23, 30)).action ==
           ScheduleAction::start);
    auto user_stop = stop_queue(*started, L"Night");
    assert(user_stop && schedule_decision(*find_queue(user_stop->next, L"Night"),
                                         103, mon).action == ScheduleAction::none);
}

void startup_and_commit() {
    Snapshot state = fixture();
    auto& queue = state.queues[0];
    queue.schedule.enabled = true;
    queue.schedule.start_on_startup = true;
    auto morning = local(2026, 12, 14, 1, 10, 0);
    auto decision = schedule_decision(queue, 100, morning, true);
    assert(decision.action == ScheduleAction::start);
    Snapshot disk = state;
    auto proposal = apply_schedule(state, L"Default", decision);
    assert(!commit(state, proposal, [](const Snapshot&, const Snapshot&) {
        return false; // simulated transaction rollback
    }));
    assert(!state.queues[0].running);
    assert(commit(state, proposal, [&](const Snapshot&, const Snapshot& next) {
        disk = next; // simulated atomic commit
        return true;
    }));
    assert(state.queues[0].running && disk.queues[0].running);
    Snapshot reloaded = disk;
    assert(reloaded.queues[0].running); // opening/closing Scheduler is a read only
    auto stopped = stop_queue(reloaded, L"Default");
    assert(stopped && stopped->next.queues[0].manual_stopped);
    assert(schedule_decision(stopped->next.queues[0], 101, morning, true).action ==
           ScheduleAction::none);
}

int main(int argc, char** argv) {
    if (argc != 2) return 2;
    std::string name(argv[1]);
    if (name == "stopped") stopped();
    else if (name == "ordering") ordering();
    else if (name == "transitions") transitions();
    else if (name == "limits") limits();
    else if (name == "requested_start") requested_start();
    else if (name == "schedule") schedule();
    else if (name == "daily") daily();
    else if (name == "startup_and_commit") startup_and_commit();
    else return 2;
    std::cout << "ok\n";
}
"""


@unittest.skipUnless(shutil.which("zig"), "zig C++ compiler is required")
class NativeQueueParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="mydm-queue-parity-")
        cls.addClassCleanup(cls.temp.cleanup)
        source = pathlib.Path(cls.temp.name) / "parity.cpp"
        cls.exe = pathlib.Path(cls.temp.name) / "parity.exe"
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

    def test_stopped_by_default_and_assignment_does_not_start(self):
        self.check("stopped")

    def test_stable_reorder_and_validation(self):
        self.check("ordering")

    def test_completion_failure_and_explicit_retry(self):
        self.check("transitions")

    def test_global_and_queue_file_slots(self):
        self.check("limits")

    def test_selected_start_is_queue_limited_and_does_not_resume_everyone(self):
        self.check("requested_start")

    def test_once_schedule_and_manual_stop(self):
        self.check("schedule")

    def test_overnight_weekdays_and_dst_repeat_guard(self):
        self.check("daily")

    def test_startup_and_transactional_publication(self):
        self.check("startup_and_commit")


if __name__ == "__main__":
    unittest.main()
