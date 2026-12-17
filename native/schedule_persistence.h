#pragma once

// Native schedule_json -> queue_parity::Schedule conversion and exactly-once
// fire-claim planning over queue_persistence rows. No SQLite/Win32 dependency:
// main.cpp owns the transaction that persists a plan (see the integration
// notes in tests/test_native_schedule_persistence.py).
//
// native/main.cpp schedule_active() only GATES manually running queues. This
// header adds the missing auto-start/auto-stop side: parse the same
// schedule_json schema it accepts, ask queue_parity::schedule_decision, and
// translate the outcome into a ClaimPlan main.cpp can commit atomically.

#include "queue_persistence.h"
#include "json.h"

#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <string>
#include <utility>
#include <vector>

namespace schedule_persistence {

using Schedule = queue_persistence::Schedule;
using ScheduleAction = queue_persistence::ScheduleAction;
using QueueRow = queue_persistence::QueueRow;
using JobRow = queue_persistence::JobRow;
using Status = queue_persistence::Status;

namespace detail {

inline bool bool_is(const Json& root, const char* key, const char* wanted) {
    const Json* value = root.get(key);
    return value && value->type == Json::Type::boolean && value->text == wanted;
}

// Mirrors main.cpp's number_or: a JSON number, or a string fed to strtod
// (trailing junk ignored, no conversion -> absent). Non-finite results
// (e.g. the string "inf") are rejected fail-closed instead of becoming
// has_start/has_stop.
inline bool number_field(const Json& root, const char* key, double& out) {
    const Json* value = root.get(key);
    if (!value || (value->type != Json::Type::number &&
                    value->type != Json::Type::string))
        return false;
    char* end = nullptr;
    double parsed = std::strtod(value->text.c_str(), &end);
    if (end == value->text.c_str() || !std::isfinite(parsed)) return false;
    out = parsed;
    return true;
}

// Mirrors main.cpp's minutes_of (sscanf "%d:%d") plus the range check
// queue_parity::schedule_decision requires: 0<=hour<=23, 0<=minute<=59.
inline bool minutes_field(const std::string& text, int& out) {
    int hour = 0, minute = 0;
    if (std::sscanf(text.c_str(), "%d:%d", &hour, &minute) != 2) return false;
    if (hour < 0 || hour > 23 || minute < 0 || minute > 59) return false;
    out = hour * 60 + minute;
    return true;
}

inline Schedule disabled_schedule() {
    Schedule schedule;  // enabled=false, mode=none
    schedule.enabled = false;
    schedule.mode = queue_parity::ScheduleMode::none;
    return schedule;
}

}  // namespace detail

// Parse the exact schedule_json schema main.cpp schedule_active() accepts:
//   enabled   boolean; only explicit false disables (absent/non-boolean
//             enables, mirroring main.cpp -- e.g. {"mode":"daily",...})
//   mode      "once" (or absent/empty) or "daily"; anything else fails closed
//   once      start_at/stop_at epochs, JSON number or numeric string
//   daily     time/stop_time "HH:MM" strings, days[] numbers (Monday=0)
//   start_on_startup  boolean true only (read by parity/Python, ignored by
//             main.cpp's gate today)
// Fail-closed: invalid JSON, a non-object, a missing/invalid start (once) or
// time (daily), a non-positive epoch, or an unknown mode all yield a
// disabled/none schedule, so it can never auto-start. An invalid stop_time
// means "no stop" and an invalid stop_at means "no stop", both mirroring
// main.cpp's fallbacks. A non-empty days array with no usable entry yields
// weekdays=0 (mirrors main.cpp selecting nothing); absent/empty/non-array
// days yields every day.
inline Schedule parse_native_schedule(const std::string& text) {
    Json root;
    if (text.empty() || !JsonParser(text).parse(root) ||
        root.type != Json::Type::object)
        return detail::disabled_schedule();
    if (detail::bool_is(root, "enabled", "false"))
        return detail::disabled_schedule();

    Schedule schedule;
    schedule.enabled = true;
    schedule.start_on_startup = detail::bool_is(root, "start_on_startup", "true");
    const std::string mode = root.string("mode");

    if (mode.empty() || mode == "once") {
        double start_at = 0, stop_at = 0;
        // main.cpp treats start_at 0/absent as "no start constraint"; for an
        // auto-start claim that must fail closed (and a persisted fire key
        // must be positive), so a usable start requires a finite value > 0.
        if (!detail::number_field(root, "start_at", start_at) || start_at <= 0)
            return detail::disabled_schedule();
        bool has_stop = detail::number_field(root, "stop_at", stop_at) && stop_at > 0;
        if (detail::number_field(root, "stop_at", stop_at) && stop_at < 0)
            return detail::disabled_schedule();
        schedule.mode = queue_parity::ScheduleMode::once;
        schedule.has_start = true;
        schedule.start_at = start_at;
        schedule.has_stop = has_stop;
        schedule.stop_at = has_stop ? stop_at : 0;
        return schedule;
    }
    if (mode != "daily")  // main.cpp would fall through to daily; fail closed
        return detail::disabled_schedule();

    int start_minute = 0;
    if (!detail::minutes_field(root.string("time"), start_minute))
        return detail::disabled_schedule();
    schedule.mode = queue_parity::ScheduleMode::daily;
    schedule.start_minute = start_minute;
    int stop_minute = 0;
    if (detail::minutes_field(root.string("stop_time"), stop_minute)) {
        schedule.has_stop = true;
        schedule.stop_minute = stop_minute;
    }
    schedule.weekdays = 0x7f;
    const Json* days = root.get("days");
    if (days && days->type == Json::Type::array && !days->items.empty()) {
        schedule.weekdays = 0;
        for (const Json& day : days->items) {
            if (day.type != Json::Type::number) continue;  // strings ignored
            double value = std::strtod(day.text.c_str(), nullptr);
            if (!std::isfinite(value) || value <= -1.0 || value >= 7.0) continue;
            int index = static_cast<int>(value);  // truncates, like main.cpp
            if (index >= 0 && index < 7) schedule.weekdays |= (1u << index);
        }
    }
    return schedule;
}

inline Schedule parse_native_schedule(const QueueRow& row) {
    return parse_native_schedule(row.schedule_json);
}

// ------------------------------------------------------------------ //
// Fire-claim planning                                                  //
// ------------------------------------------------------------------ //

enum class FireAction { none, start, stop };

struct ClaimPlan {
    FireAction action = FireAction::none;
    std::wstring queue_name;              // row this plan was built for
    std::int64_t fire_key = 0;            // start: key to persist (0 = startup
                                          // claim with no window key); stop:
                                          // 0, the consumed key is retained
    std::vector<std::int64_t> pause_ids;  // stop only: active member ids the
                                          // caller must signal (pause_job)
    bool startup = false;                 // start came from start_on_startup
    bool active() const { return action != FireAction::none; }
};

inline std::vector<std::int64_t> active_member_ids(const std::vector<JobRow>& jobs,
                                                   const std::wstring& queue) {
    std::vector<std::int64_t> ids;
    for (const auto& job : jobs)
        if (job.queue == queue && queue_parity::active(job.status))
            ids.push_back(job.id);
    return ids;
}

// Run queue_parity::schedule_decision on the row's snapshot state and
// translate it into a claim plan, with two fail-closed guardrails parity
// does not enforce itself:
//  * a Stop is emitted ONLY for a queue the schedule itself started
//    (schedule_auto_running) -- parity's once-stop branch would otherwise
//    stop a manually started queue at stop_at;
//  * a Start whose fire key was already persisted (e.g. the start_on_startup
//    fall-through after a restart consumed the window) degrades to none.
// manual_stopped blocks every start here; start_on_startup is honoured only
// when the caller passes startup=true (once, at boot).
inline ClaimPlan plan_schedule_fire(const QueueRow& row, const Schedule& schedule,
                                    const std::vector<JobRow>& jobs, double now,
                                    const std::tm& local, bool startup = false) {
    ClaimPlan plan;
    plan.queue_name = row.name;
    auto decision = queue_persistence::decision_for_row(row, schedule, now, local, startup);
    if (decision.action == ScheduleAction::start) {
        if (row.manual_stopped || !schedule.enabled || !row.enabled)
            return plan;
        if (decision.fire_key < 0) return plan;
        if (decision.fire_key > 0 &&
            decision.fire_key == row.schedule_last_fired_key)
            return plan;  // already claimed (survives restart)
        plan.action = FireAction::start;
        plan.fire_key = decision.fire_key;
        plan.startup = startup;
        return plan;
    }
    if (decision.action == ScheduleAction::stop) {
        // Never stop a manually started (or manually stopped) queue.
        if (!row.schedule_auto_running || !row.running || row.manual_stopped)
            return plan;
        plan.action = FireAction::stop;
        plan.pause_ids = active_member_ids(jobs, row.name);
        return plan;
    }
    return plan;
}

inline ClaimPlan plan_schedule_fire(const QueueRow& row, const Schedule& schedule,
                                    double now, const std::tm& local,
                                    bool startup = false) {
    static const std::vector<JobRow> no_jobs;
    return plan_schedule_fire(row, schedule, no_jobs, now, local, startup);
}

// Convenience: parse row.schedule_json (main.cpp's stored text) and plan.
inline ClaimPlan plan_schedule_fire(const QueueRow& row,
                                    const std::vector<JobRow>& jobs, double now,
                                    const std::tm& local, bool startup = false) {
    return plan_schedule_fire(row, parse_native_schedule(row), jobs, now, local, startup);
}

// ------------------------------------------------------------------ //
// Pure apply: mutate rows exactly as the committing transaction must //
// ------------------------------------------------------------------ //

// Applies a plan to in-memory rows. Returns true only when a start/stop was
// actually applied; a none plan, a plan for another queue, a start blocked
// by manual_stopped/disabled/already-claimed key, or a stop against a queue
// that is not schedule-auto-running changes nothing and returns false.
// Start: running=1, auto_running=1, manual_stopped=0, last_fired_key claimed,
//        this queue's paused members -> queued (parity apply_schedule).
// Stop:  running=0, auto_running=0, last_fired_key retained, queued members
//        -> paused, resume overrides for the queue cleared; active members
//        keep their status (parity stop_queue) -- the caller signals every
//        id in plan.pause_ids and persists paused when workers unwind.
inline bool apply_schedule_plan(QueueRow& row, std::vector<JobRow>& jobs,
                                const ClaimPlan& plan) {
    if (!plan.queue_name.empty() && plan.queue_name != row.name) return false;
    if (plan.action == FireAction::start) {
        if (row.manual_stopped || !row.enabled) return false;
        if (plan.fire_key < 0) return false;
        if (plan.fire_key > 0 && plan.fire_key == row.schedule_last_fired_key)
            return false;  // consumed: never refire after a restart
        row.running = true;
        row.manual_stopped = false;
        row.schedule_auto_running = true;
        if (plan.fire_key > 0) row.schedule_last_fired_key = plan.fire_key;
        for (auto& job : jobs)
            if (job.queue == row.name && job.status == Status::paused)
                job.status = Status::queued;
        return true;
    }
    if (plan.action == FireAction::stop) {
        if (!row.schedule_auto_running || !row.running || row.manual_stopped)
            return false;  // a schedule stop must never stop a manual queue
        row.running = false;
        row.schedule_auto_running = false;
        for (auto& job : jobs)
            if (job.queue == row.name && job.status == Status::queued)
                job.status = Status::paused;
        queue_persistence::clear_resume_overrides_for_queue(jobs, row.name);
        return true;
    }
    return false;
}

inline bool apply_schedule_plan(QueueRow& row, const ClaimPlan& plan) {
    static std::vector<JobRow> no_jobs;
    return apply_schedule_plan(row, no_jobs, plan);
}

// Explicit manual Start (queue_parity::start_queue row semantics): clears
// manual_stopped and schedule_auto_running, sets running, paused -> queued.
// schedule_last_fired_key is retained, so a window already claimed by the
// schedule will not auto-fire again; a later window still can.
inline bool apply_manual_start(QueueRow& row, std::vector<JobRow>& jobs) {
    if (row.name.empty()) return false;
    row.running = true;
    row.manual_stopped = false;
    row.schedule_auto_running = false;
    for (auto& job : jobs)
        if (job.queue == row.name && job.status == Status::paused)
            job.status = Status::queued;
    return true;
}

// Explicit manual Stop (queue_parity::stop_queue row semantics): sets
// manual_stopped (blocking every later scheduled start until a manual
// Start), clears running/auto_running, queued -> paused, clears the queue's
// resume overrides. Active members stay active; their ids go to
// pause_ids_out for the caller to signal.
inline bool apply_manual_stop(QueueRow& row, std::vector<JobRow>& jobs,
                              std::vector<std::int64_t>* pause_ids_out = nullptr) {
    if (row.name.empty()) return false;
    if (pause_ids_out) *pause_ids_out = active_member_ids(jobs, row.name);
    row.running = false;
    row.manual_stopped = true;
    row.schedule_auto_running = false;
    for (auto& job : jobs)
        if (job.queue == row.name && job.status == Status::queued)
            job.status = Status::paused;
    queue_persistence::clear_resume_overrides_for_queue(jobs, row.name);
    return true;
}

}  // namespace schedule_persistence
