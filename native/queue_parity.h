#pragma once

// Pure queue decisions for the native preview. No SQLite/Win32/Python dependency.
// The caller owns persistence: write all changed queue/job fields in ONE
// transaction, and only publish the returned snapshot after that commit.
// In particular, do not use this header as a migration of an existing DB.

#include <algorithm>
#include <cstdint>
#include <ctime>
#include <limits>
#include <optional>
#include <string>
#include <unordered_set>
#include <utility>
#include <vector>

namespace queue_parity {

enum class Status { queued, probing, downloading, paused, error, completed, canceled };
enum class ScheduleMode { none, once, daily };
enum class ScheduleAction { none, start, stop };

struct Schedule {
    bool enabled = false;
    ScheduleMode mode = ScheduleMode::none;
    bool start_on_startup = false;
    double start_at = 0;            // epoch seconds for one-time start
    double stop_at = 0;             // epoch seconds for one-time stop
    int start_minute = 0;           // local HH*60+MM for daily schedules
    int stop_minute = 0;
    bool has_start = false;
    bool has_stop = false;
    unsigned weekdays = 0x7f;      // Monday=bit 0, Sunday=bit 6
};

struct ScheduleState {
    // Persist these alongside the queue if scheduled start must survive restarts
    // and DST fall-back without firing twice. Zero means no window fired yet.
    std::int64_t last_fired_key = 0;
    bool auto_running = false;
};

struct Queue {
    std::wstring name;              // native_queues primary key, not a Python queue ID
    int max_active = 1;             // simultaneous FILES, not HTTP segment threads
    bool enabled = true;
    bool running = false;           // new queues and fresh Main are stopped
    bool manual_stopped = false;    // explicit Stop blocks scheduled auto-start
    Schedule schedule;
    ScheduleState schedule_state;
};

struct Job {
    std::int64_t id = 0;            // stable native_jobs ID; never use filename
    std::wstring queue;             // empty means unassigned
    std::int64_t position = -1;     // persisted native queue position
    std::int64_t created_order = 0; // deterministic fallback for legacy positions
    Status status = Status::queued;
    double ready_at = 0;           // deferred retry / per-job scheduled start
    std::wstring error_message;
    std::string error_code;
    int retry_count = 0;
};

struct Snapshot {
    std::vector<Queue> queues;
    std::vector<Job> jobs;
};

struct StopResult {
    Snapshot next;
    std::vector<std::int64_t> pause_ids; // signal workers, then persist paused status
};

struct ScheduleDecision {
    ScheduleAction action = ScheduleAction::none;
    std::int64_t fire_key = 0;
};

inline bool active(Status status) {
    return status == Status::downloading || status == Status::probing;
}

inline int section(Status status) {
    if (active(status)) return 0;
    if (status == Status::error) return 2;
    return 1;
}

inline const Queue* find_queue(const Snapshot& state, const std::wstring& name) {
    for (const auto& queue : state.queues)
        if (queue.name == name) return &queue;
    return nullptr;
}

inline Queue* find_queue(Snapshot& state, const std::wstring& name) {
    for (auto& queue : state.queues)
        if (queue.name == name) return &queue;
    return nullptr;
}

inline const Job* find_job(const Snapshot& state, std::int64_t id) {
    for (const auto& job : state.jobs)
        if (job.id == id) return &job;
    return nullptr;
}

inline Job* find_job(Snapshot& state, std::int64_t id) {
    for (auto& job : state.jobs)
        if (job.id == id) return &job;
    return nullptr;
}

inline std::int64_t order_position(const Job& job) {
    return job.position < 0 ? std::numeric_limits<std::int64_t>::max() : job.position;
}

inline std::vector<std::int64_t> ordered_ids(const Snapshot& state,
                                               const std::wstring& queue_name) {
    std::vector<const Job*> members;
    for (const auto& job : state.jobs)
        if (job.queue == queue_name && job.status != Status::completed)
            members.push_back(&job);
    std::sort(members.begin(), members.end(), [](const Job* a, const Job* b) {
        if (section(a->status) != section(b->status))
            return section(a->status) < section(b->status);
        if (order_position(*a) != order_position(*b))
            return order_position(*a) < order_position(*b);
        if (a->created_order != b->created_order)
            return a->created_order < b->created_order;
        return a->id < b->id;
    });
    std::vector<std::int64_t> ids;
    for (const auto* member : members) ids.push_back(member->id);
    return ids;
}

inline void set_positions(Snapshot& state, const std::wstring& queue,
                          const std::vector<std::int64_t>& ids) {
    for (std::size_t i = 0; i < ids.size(); ++i)
        if (Job* job = find_job(state, ids[i]); job && job->queue == queue)
            job->position = static_cast<std::int64_t>(i);
}

// Call once on loading legacy/unsorted native rows, and persist its result if
// changed. Never erase completed records, filenames, files, or error details.
inline Snapshot normalized(Snapshot state) {
    for (auto& job : state.jobs)
        if (job.status == Status::completed) {
            job.queue.clear();
            job.position = -1;
        }
    for (const auto& queue : state.queues)
        set_positions(state, queue.name, ordered_ids(state, queue.name));
    return state;
}

inline std::optional<Snapshot> create_queue(const Snapshot& state,
                                            const std::wstring& name, int limit = 1) {
    if (name.empty() || limit < 1 || limit > 16 || find_queue(state, name))
        return std::nullopt;
    Snapshot next = state;
    Queue queue;
    queue.name = name;
    queue.max_active = limit;
    next.queues.push_back(std::move(queue));
    return next;
}

// A reordering is an entire non-active section; active jobs cannot be moved,
// and errors may only be permuted within the bottom section.
inline std::optional<Snapshot> reorder(const Snapshot& state,
                                       const std::wstring& queue,
                                       const std::vector<std::int64_t>& ids) {
    if (!find_queue(state, queue)) return std::nullopt;
    auto current = ordered_ids(state, queue);
    std::vector<std::int64_t> active_ids, movable;
    for (auto id : current) {
        const Job* job = find_job(state, id);
        if (active(job->status)) active_ids.push_back(id);
        else movable.push_back(id);
    }
    if (movable.size() != ids.size()) return std::nullopt;
    std::unordered_set<std::int64_t> allowed(movable.begin(), movable.end());
    bool in_errors = false;
    for (auto id : ids) {
        if (allowed.erase(id) != 1) return std::nullopt;
        const Job* job = find_job(state, id);
        if (job->status == Status::error) in_errors = true;
        else if (in_errors) return std::nullopt;
    }
    if (!allowed.empty()) return std::nullopt;
    active_ids.insert(active_ids.end(), ids.begin(), ids.end());
    Snapshot next = state;
    set_positions(next, queue, active_ids);
    return next;
}

// Assignment is membership only: it never starts a queue or any network work.
inline std::optional<Snapshot> assign(const Snapshot& state,
                                      const std::vector<std::int64_t>& ids,
                                      const std::wstring& destination) {
    if (!find_queue(state, destination) || ids.empty()) return std::nullopt;
    std::unordered_set<std::int64_t> seen;
    for (auto id : ids) {
        const Job* job = find_job(state, id);
        if (!seen.insert(id).second || !job || active(job->status) ||
            job->status == Status::completed) return std::nullopt;
    }
    Snapshot next = state;
    std::vector<std::wstring> sources;
    for (auto id : ids) {
        Job* job = find_job(next, id);
        if (job->queue == destination) continue; // assignment to self is a no-op
        if (!job->queue.empty() && job->queue != destination &&
            std::find(sources.begin(), sources.end(), job->queue) == sources.end())
            sources.push_back(job->queue);
        job->queue = destination;
        job->position = -1;
    }
    for (const auto& source : sources)
        set_positions(next, source, ordered_ids(next, source));
    auto order = ordered_ids(next, destination);
    // Existing positions win; new pending members follow existing pending;
    // errors remain at the bottom and newly assigned errors follow old errors.
    std::vector<std::int64_t> old_pending, old_errors, new_pending, new_errors;
    for (auto id : order) {
        const Job* job = find_job(next, id);
        bool added = seen.count(id) != 0 &&
                     find_job(state, id)->queue != destination;
        auto& group = job->status == Status::error
            ? (added ? new_errors : old_errors)
            : (added ? new_pending : old_pending);
        group.push_back(id);
    }
    old_pending.insert(old_pending.end(), new_pending.begin(), new_pending.end());
    old_pending.insert(old_pending.end(), old_errors.begin(), old_errors.end());
    old_pending.insert(old_pending.end(), new_errors.begin(), new_errors.end());
    set_positions(next, destination, old_pending);
    return next;
}

// Only call after the download has actually completed (and the output exists).
// Expected membership prevents a late worker from detaching a reassigned job.
inline std::optional<Snapshot> complete(const Snapshot& state, std::int64_t id,
                                        const std::wstring& expected_queue) {
    const Job* current = find_job(state, id);
    if (!current || current->status != Status::completed ||
        current->queue != expected_queue) return std::nullopt;
    Snapshot next = state;
    Job* job = find_job(next, id);
    job->queue.clear();
    job->position = -1;
    if (!expected_queue.empty())
        set_positions(next, expected_queue, ordered_ids(next, expected_queue));
    return next;
}

// Worker completion path: persist the completed status and removal of queue
// membership together. `complete` above is for already-completed legacy rows.
inline std::optional<Snapshot> finish(const Snapshot& state, std::int64_t id,
                                      const std::wstring& expected_queue) {
    const Job* current = find_job(state, id);
    if (!current || current->queue != expected_queue ||
        (current->status != Status::completed && !active(current->status)))
        return std::nullopt;
    Snapshot next = state;
    find_job(next, id)->status = Status::completed;
    return complete(next, id, expected_queue);
}

// Persist error status, message, code and reindex together. Repeated failure
// notifications are no-ops, never repeatedly moving an existing error.
inline std::optional<Snapshot> fail(const Snapshot& state, std::int64_t id,
                                    const std::wstring& expected_queue,
                                    std::wstring message, std::string code) {
    const Job* current = find_job(state, id);
    if (!current || current->queue != expected_queue ||
        current->status == Status::error || current->status == Status::completed ||
        current->status == Status::canceled) return std::nullopt;
    Snapshot next = state;
    Job* job = find_job(next, id);
    job->status = Status::error;
    job->error_message = std::move(message);
    job->error_code = std::move(code);
    if (!expected_queue.empty()) {
        auto order = ordered_ids(next, expected_queue);
        order.erase(std::remove(order.begin(), order.end(), id), order.end());
        order.push_back(id);
        set_positions(next, expected_queue, order);
    }
    return next;
}

inline std::optional<Snapshot> retry(const Snapshot& state, std::int64_t id,
                                     const std::wstring& expected_queue) {
    const Job* current = find_job(state, id);
    if (!current || current->status != Status::error ||
        current->queue != expected_queue) return std::nullopt;
    Snapshot next = state;
    Job* job = find_job(next, id);
    job->status = Status::queued;
    job->ready_at = 0;
    job->error_message.clear();
    job->error_code.clear();
    job->retry_count = 0;
    if (!expected_queue.empty()) {
        auto order = ordered_ids(next, expected_queue);
        order.erase(std::remove(order.begin(), order.end(), id), order.end());
        auto first_error = std::find_if(order.begin(), order.end(), [&](auto member) {
            return find_job(next, member)->status == Status::error;
        });
        order.insert(first_error, id);
        set_positions(next, expected_queue, order);
    }
    return next;
}

// Optional configured automatic retries; limit_retries=false keeps retrying
// until the user stops the queue. With limiting on, max_retries<=0 disables
// automatic retries and the count is capped at max_retries.
inline bool retry_eligible(const Job& job, int max_retries,
                           bool cancel_requested = false,
                           bool limit_retries = true) {
    if (cancel_requested || job.status != Status::error) return false;
    if (limit_retries &&
        (max_retries <= 0 || job.retry_count >= max_retries)) return false;
    return job.error_code == "HTTP_RETRYABLE" ||
           job.error_code == "SERVER_BUSY" ||
           job.error_code == "ERROR";
}

inline std::optional<Snapshot> defer_retry(const Snapshot& state,
                                           std::int64_t id,
                                           const std::wstring& expected_queue,
                                           int max_retries, double now,
                                           bool cancel_requested = false,
                                           bool limit_retries = true) {
    const Job* current = find_job(state, id);
    if (!current || current->queue != expected_queue ||
        !retry_eligible(*current, max_retries, cancel_requested,
                        limit_retries))
        return std::nullopt;
    auto proposed = retry(state, id, expected_queue);
    Job* job = find_job(*proposed, id);
    job->retry_count = current->retry_count + 1;
    const int shift = std::min(job->retry_count - 1, 4);
    job->ready_at = now + std::min(300.0, 30.0 * (1 << shift));
    // Keep the reason available until the new attempt begins.
    job->error_message = current->error_message;
    job->error_code = current->error_code;
    return proposed;
}

inline std::optional<Snapshot> start_queue(const Snapshot& state,
                                           const std::wstring& name) {
    Snapshot next = state;
    Queue* queue = find_queue(next, name);
    if (!queue) return std::nullopt;
    queue->running = true;
    queue->manual_stopped = false;
    queue->schedule_state.auto_running = false;
    for (auto& job : next.jobs)
        if (job.queue == name && job.status == Status::paused)
            job.status = Status::queued; // actual admission still uses file limits
    return next;
}

// "Start Download" starts the containing queue explicitly, but releases only
// the requested paused/error job. It moves that job to the front of the
// pending section; choose_starts still enforces both file-slot limits.
inline std::optional<Snapshot> request_start(const Snapshot& state,
                                              std::int64_t id,
                                              const std::wstring& expected_queue) {
    const Job* current = find_job(state, id);
    if (!current || current->queue != expected_queue ||
        current->queue.empty() || !find_queue(state, expected_queue) ||
        (current->status != Status::paused &&
         current->status != Status::queued &&
         current->status != Status::error)) return std::nullopt;
    Snapshot next = state;
    Queue* queue = find_queue(next, expected_queue);
    queue->running = true;
    queue->manual_stopped = false;
    queue->schedule_state.auto_running = false;
    Job* job = find_job(next, id);
    job->status = Status::queued;
    job->ready_at = 0;
    if (current->status == Status::error) {
        job->error_code.clear();
        job->error_message.clear();
        job->retry_count = 0;
    }
    auto order = ordered_ids(next, expected_queue);
    order.erase(std::remove(order.begin(), order.end(), id), order.end());
    auto first_pending = std::find_if(order.begin(), order.end(), [&](auto member) {
        return !active(find_job(next, member)->status);
    });
    order.insert(first_pending, id);
    set_positions(next, expected_queue, order);
    return next;
}

inline std::optional<StopResult> stop_queue(const Snapshot& state,
                                             const std::wstring& name,
                                             bool manual = true) {
    if (!find_queue(state, name)) return std::nullopt;
    StopResult result{state, {}};
    Queue* queue = find_queue(result.next, name);
    queue->running = false;
    queue->manual_stopped = manual || queue->manual_stopped;
    queue->schedule_state.auto_running = false;
    for (auto& job : result.next.jobs) {
        if (job.queue != name) continue;
        if (active(job.status)) result.pause_ids.push_back(job.id);
        else if (job.status == Status::queued) job.status = Status::paused;
    }
    return result;
}

// The chosen IDs are reservations: the caller must atomically check/claim
// slots before spawning workers. Include already-active jobs in the snapshot.
// Paused/error/unassigned/completed jobs never auto-start.
inline std::vector<std::int64_t> choose_starts(const Snapshot& state,
                                                int global_limit, double now) {
    int total = 0;
    for (const auto& job : state.jobs)
        if (active(job.status)) ++total;
    std::vector<std::int64_t> selected;
    if (global_limit < 1) return selected;
    for (const auto& queue : state.queues) {
        if (!queue.enabled || !queue.running || queue.manual_stopped ||
            queue.max_active < 1) continue;
        int in_queue = 0;
        for (const auto& job : state.jobs)
            if (job.queue == queue.name && active(job.status)) ++in_queue;
        for (auto id : ordered_ids(state, queue.name)) {
            if (total >= global_limit || in_queue >= queue.max_active) break;
            const Job* job = find_job(state, id);
            if (job->status != Status::queued || job->ready_at > now) continue;
            selected.push_back(id);
            ++total;
            ++in_queue;
        }
        if (total >= global_limit) break;
    }
    return selected;
}

inline std::int64_t day_key(const std::tm& local) {
    return static_cast<std::int64_t>(local.tm_year + 1900) * 10000 +
           (local.tm_mon + 1) * 100 + local.tm_mday;
}

// Supply the local broken-down time for `now` from the caller (localtime_s on
// Win32); this makes DST/weekday behavior testable without touching TZ globals.
inline ScheduleDecision schedule_decision(const Queue& queue, double now,
                                          const std::tm& local, bool startup = false) {
    const auto& schedule = queue.schedule;
    if (!queue.enabled || !schedule.enabled || queue.manual_stopped)
        return {(!queue.manual_stopped && queue.schedule_state.auto_running &&
                 queue.running) ? ScheduleAction::stop : ScheduleAction::none, 0};
    bool in_window = false;
    std::int64_t key = 0;
    if (schedule.mode == ScheduleMode::once) {
        if (schedule.has_stop && now >= schedule.stop_at)
            return {queue.running ? ScheduleAction::stop : ScheduleAction::none, 0};
        if (schedule.has_start && now >= schedule.start_at) {
            in_window = true;
            key = static_cast<std::int64_t>(schedule.start_at);
            if (key == 0) key = 1;
        }
    } else if (schedule.mode == ScheduleMode::daily &&
               schedule.start_minute >= 0 && schedule.start_minute < 1440 &&
               (!schedule.has_stop ||
                (schedule.stop_minute >= 0 && schedule.stop_minute < 1440))) {
        const int weekday = (local.tm_wday + 6) % 7;
        const int minute = local.tm_hour * 60 + local.tm_min;
        const bool today = (schedule.weekdays & (1u << weekday)) != 0;
        if (!schedule.has_stop || schedule.stop_minute > schedule.start_minute) {
            in_window = today && minute >= schedule.start_minute &&
                (!schedule.has_stop || minute < schedule.stop_minute);
            if (in_window) key = day_key(local);
        } else if (schedule.stop_minute < schedule.start_minute) {
            if (today && minute >= schedule.start_minute) {
                in_window = true;
                key = day_key(local);
            } else if ((schedule.weekdays & (1u << ((weekday + 6) % 7))) &&
                       minute < schedule.stop_minute) {
                // Use yesterday's *calendar* date, not now-86400 (DST).
                std::tm previous = local;
                previous.tm_mday -= 1;
                previous.tm_hour = 12;
                previous.tm_isdst = -1;
                std::mktime(&previous);
                in_window = true;
                key = day_key(previous);
            }
        }
    }
    if (queue.running) {
        if (queue.schedule_state.auto_running && !in_window)
            return {ScheduleAction::stop, 0};
        return {};
    }
    if (in_window && key != queue.schedule_state.last_fired_key)
        return {ScheduleAction::start, key};
    // Explicit start-on-startup works without a time rule; it fires only when
    // invoked once at boot and cannot override an explicit manual Stop.
    if (startup && schedule.start_on_startup &&
        !(schedule.mode == ScheduleMode::once &&
          schedule.has_stop && now >= schedule.stop_at))
        return {ScheduleAction::start, key};
    return {};
}

inline std::optional<Snapshot> apply_schedule(const Snapshot& state,
                                               const std::wstring& name,
                                               ScheduleDecision decision) {
    if (!find_queue(state, name)) return std::nullopt;
    if (decision.action == ScheduleAction::none) return state;
    // For Stop use stop_queue(state, name, false) instead: the caller must
    // signal every active ID in pause_ids. Never silently drop that list.
    if (decision.action == ScheduleAction::stop) return std::nullopt;
    Snapshot next = state;
    Queue* queue = find_queue(next, name);
    if (queue->manual_stopped) return std::nullopt;
    queue->running = true;
    queue->schedule_state.auto_running = true;
    if (decision.fire_key) queue->schedule_state.last_fired_key = decision.fire_key;
    for (auto& job : next.jobs)
        if (job.queue == name && job.status == Status::paused)
            job.status = Status::queued;
    return next;
}

template <typename Persist>
bool commit(Snapshot& live, std::optional<Snapshot> proposed, Persist&& persist) {
    // persist(old, new) MUST commit all changed rows in a single transaction,
    // including queue run state, membership, status, positions and schedule
    // markers. On failure it MUST roll back; no in-memory changes are published.
    if (!proposed || !persist(live, *proposed)) return false;
    live = std::move(*proposed);
    return true;
}

} // namespace queue_parity
