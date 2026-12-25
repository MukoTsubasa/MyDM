#pragma once

// Durable queue/job row model for the native preview. SQLite-free and
// Win32-free: main.cpp binds these rows to sqlite3 statements and commits
// every changed row of a transition in ONE transaction before publishing
// the in-memory snapshot (see queue_parity::commit).
//
// Parity sources: core/state.py (assign/reorder/delete/create/update,
// _migrate_queues, _queue_members) and core/downloader.py (start_queue,
// stop_queue, request_resume, _start_queued, _schedule_wants_running,
// _stop_due, _apply_queue_schedules, _reconcile_schedules_on_start).
// Pure decisions live in queue_parity.h; this header adds the persisted
// fields those decisions need but the current native schema lacks:
// native_jobs.queue_position/resume_override and native_queues.enabled/
// manual_stopped/schedule_last_fired_key/schedule_auto_running.

#include "queue_parity.h"
#include "json.h"

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <functional>
#include <limits>
#include <optional>
#include <set>
#include <string>
#include <unordered_map>
#include <unordered_set>
#include <utility>
#include <vector>

namespace queue_persistence {

using Status = queue_parity::Status;
using Schedule = queue_parity::Schedule;
using ScheduleDecision = queue_parity::ScheduleDecision;
using ScheduleAction = queue_parity::ScheduleAction;

// Persisted retry-count cap: the old 0..20 range was too small for a queue
// that should keep retrying a flaky server for a long time. The UI and
// persistence model share this limit; unlimited retries are represented by
// limit_retries == false, independently of the stored count.
inline constexpr int kMaxQueueRetries = 1000;

// Additive completion-action keys carried inside a queue's schedule_json,
// alongside start_on_startup / sync_enabled. Pure: no Win32, no SQLite.
struct CompletionExtras {
    bool exit_when_done = false;
    std::string power_when_done;  // "", "shutdown", "sleep", "hibernate"
    bool force_terminate = false;
    std::string open_file_when_done;
};

// Absent, wrongly typed or unknown values keep the defaults (power names are
// validated). Returns false only when the root is not a JSON object; callers
// treat that as "no extras" exactly like an absent schedule.
inline bool parse_completion_extras(const Json& root, CompletionExtras& out) {
    out = CompletionExtras{};
    if (root.type != Json::Type::object) return false;
    auto boolean = [&](const char* key) {
        const Json* value = root.get(key);
        return value && value->type == Json::Type::boolean &&
               value->text == "true";
    };
    out.exit_when_done = boolean("exit_when_done");
    out.force_terminate = boolean("force_terminate");
    const Json* power = root.get("power_when_done");
    if (power && power->type == Json::Type::string &&
        (power->text == "shutdown" || power->text == "sleep" ||
         power->text == "hibernate"))
        out.power_when_done = power->text;
    const Json* open = root.get("open_file_when_done");
    if (open && open->type == Json::Type::string)
        out.open_file_when_done = open->text;
    return true;
}

// Splice the extras into an existing schedule object text ("{...}"), the
// same way main.cpp appends start_on_startup/sync_enabled.
inline std::string splice_completion_extras(const std::string& schedule_json,
                                            const CompletionExtras& extras) {
    std::string extra;
    if (extras.exit_when_done) extra += ",\"exit_when_done\":true";
    if (!extras.power_when_done.empty())
        extra += ",\"power_when_done\":" + json_quote(extras.power_when_done);
    if (extras.force_terminate) extra += ",\"force_terminate\":true";
    if (!extras.open_file_when_done.empty())
        extra += ",\"open_file_when_done\":" +
                 json_quote(extras.open_file_when_done);
    if (extra.empty() || schedule_json.size() < 2 ||
        schedule_json.back() != '}')
        return schedule_json;
    return schedule_json.substr(0, schedule_json.size() - 1) + extra + "}";
}

// ------------------------------------------------------------------ //
// Schema migration definitions (proposed for Store ctor in main.cpp) //
// ------------------------------------------------------------------ //

struct ColumnMigration {
    const char* table;
    const char* column;
    const char* alter_sql;  // run only when probe_sql fails (existing pattern)
    const char* probe_sql;
};

// Order is stable. Definitions mirror the Python additive migrations in
// state.py: queue_position is nullable (NULL = legacy/unassigned), the
// flags are NOT NULL with a 0/1 default so existing rows need no backfill.
inline const std::vector<ColumnMigration>& column_migrations() {
    static const std::vector<ColumnMigration> migrations = {
        {"native_jobs", "queue_position",
         "ALTER TABLE native_jobs ADD COLUMN queue_position INTEGER",
         "SELECT queue_position FROM native_jobs LIMIT 0"},
        {"native_jobs", "resume_override",
         "ALTER TABLE native_jobs ADD COLUMN resume_override INTEGER NOT NULL DEFAULT 0",
         "SELECT resume_override FROM native_jobs LIMIT 0"},
        {"native_queues", "enabled",
         "ALTER TABLE native_queues ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1",
         "SELECT enabled FROM native_queues LIMIT 0"},
        {"native_queues", "manual_stopped",
         "ALTER TABLE native_queues ADD COLUMN manual_stopped INTEGER NOT NULL DEFAULT 0",
         "SELECT manual_stopped FROM native_queues LIMIT 0"},
        {"native_queues", "schedule_last_fired_key",
         "ALTER TABLE native_queues ADD COLUMN schedule_last_fired_key INTEGER NOT NULL DEFAULT 0",
         "SELECT schedule_last_fired_key FROM native_queues LIMIT 0"},
        {"native_queues", "schedule_auto_running",
         "ALTER TABLE native_queues ADD COLUMN schedule_auto_running INTEGER NOT NULL DEFAULT 0",
         "SELECT schedule_auto_running FROM native_queues LIMIT 0"},
        {"native_queues", "limit_retries",
         "ALTER TABLE native_queues ADD COLUMN limit_retries INTEGER NOT NULL DEFAULT 1",
         "SELECT limit_retries FROM native_queues LIMIT 0"},
    };
    return migrations;
}

// S6 sync queues: kind discriminates periodic recheck queues; the four job
// columns persist the check state (validators, due times). Kept separate
// from column_migrations() so earlier-stage schemas stay frozen.
inline const std::vector<ColumnMigration>& sync_column_migrations() {
    static const std::vector<ColumnMigration> migrations = {
        {"native_queues", "kind",
         "ALTER TABLE native_queues ADD COLUMN kind TEXT NOT NULL DEFAULT 'download'",
         "SELECT kind FROM native_queues LIMIT 0"},
        {"native_jobs", "etag",
         "ALTER TABLE native_jobs ADD COLUMN etag TEXT NOT NULL DEFAULT ''",
         "SELECT etag FROM native_jobs LIMIT 0"},
        {"native_jobs", "last_modified",
         "ALTER TABLE native_jobs ADD COLUMN last_modified TEXT NOT NULL DEFAULT ''",
         "SELECT last_modified FROM native_jobs LIMIT 0"},
        {"native_jobs", "next_check",
         "ALTER TABLE native_jobs ADD COLUMN next_check REAL NOT NULL DEFAULT 0",
         "SELECT next_check FROM native_jobs LIMIT 0"},
        {"native_jobs", "last_checked",
         "ALTER TABLE native_jobs ADD COLUMN last_checked REAL NOT NULL DEFAULT 0",
         "SELECT last_checked FROM native_jobs LIMIT 0"},
    };
    return migrations;
}

// S8 temporary-file identity and disk guard decisions. Header-only so the
// harness tests exercise them without Win32.

// Authoritative work-file path for one job. A persisted identity ALWAYS
// wins: changing temp_dir must never orphan a paused/error job. Without one,
// an existing legacy partial is adopted (resume bytes are never lost) unless
// another row owns it; otherwise each job gets its own folder under
// temp_dir, so two jobs with the same filename in different folders cannot
// collide. With no temp_dir the unique final path is the base.
inline std::wstring choose_partial_path(
        const std::wstring& stored, const std::wstring& temp_dir,
        const std::wstring& job_path, const std::wstring& filename,
        const std::wstring& suffix, std::int64_t id,
        bool legacy_exists, bool legacy_taken) {
    if (!stored.empty()) return stored;
    const std::wstring legacy =
        (temp_dir.empty() ? job_path : temp_dir + L"\\" + filename) +
        suffix + L".part";
    if (legacy_exists && !legacy_taken) return legacy;
    if (temp_dir.empty()) return job_path + suffix + L".part";
    return temp_dir + L"\\mydm-" + std::to_wstring(id) + L"\\" +
           filename + suffix + L".part";
}

// Remaining bytes plus ~5% headroom, overflow-safe.
inline std::uint64_t required_disk_bytes(std::uint64_t remaining) {
    const std::uint64_t headroom = remaining / 20 + (remaining % 20 ? 1 : 0);
    if (remaining > std::numeric_limits<std::uint64_t>::max() - headroom)
        return std::numeric_limits<std::uint64_t>::max();
    return remaining + headroom;
}

// Disk guard decision: the destination volume and, when it is a different
// volume, the temporary volume must both hold the requirement. Unknown
// values are passed as the maximum by the Win32 caller (never block a
// download on a failed query).
inline bool disk_guard_ok(std::uint64_t free_dest, std::uint64_t free_temp,
                          std::uint64_t remaining, bool same_volume) {
    const std::uint64_t required = required_disk_bytes(remaining);
    if (free_dest < required) return false;
    if (!same_volume && free_temp < required) return false;
    return true;
}

// Fresh-database definition including the new columns. Existing databases
// are handled by column_migrations() probes; CREATE TABLE IF NOT EXISTS
// never adds columns to a pre-existing table.
inline const char* fresh_native_queues_ddl() {
    return "CREATE TABLE IF NOT EXISTS native_queues("
           "name TEXT PRIMARY KEY, max_active INTEGER NOT NULL DEFAULT 3,"
           "running INTEGER NOT NULL DEFAULT 0,"
           "max_retries INTEGER NOT NULL DEFAULT 10,"
           "limit_retries INTEGER NOT NULL DEFAULT 1,"
           "schedule_json TEXT NOT NULL DEFAULT '{}',"
           "enabled INTEGER NOT NULL DEFAULT 1,"
           "manual_stopped INTEGER NOT NULL DEFAULT 0,"
           "schedule_last_fired_key INTEGER NOT NULL DEFAULT 0,"
           "schedule_auto_running INTEGER NOT NULL DEFAULT 0,"
           "kind TEXT NOT NULL DEFAULT 'download');";
}

inline const char* queue_position_index_sql() {
    return "CREATE INDEX IF NOT EXISTS native_jobs_queue_position "
           "ON native_jobs(queue,queue_position);";
}

// Idempotent statements safe to run on every startup, in one transaction
// with the ALTERs. Position backfill is deliberately NOT here: contiguous
// section ordering needs normalize_legacy_job_rows() in C++ (below), whose
// result main.cpp writes back in the same transaction.
inline const std::vector<const char*>& backfill_statements() {
    static const std::vector<const char*> statements = {
        // Completed rows keep their path/metadata but never queue membership
        // (state.py detach_completed_jobs); files are untouched.
        "UPDATE native_jobs SET queue='',queue_position=NULL,resume_override=0 "
        "WHERE status='completed' AND (queue<>'' OR queue_position IS NOT NULL "
        "OR resume_override<>0);",
        queue_position_index_sql(),
    };
    return statements;
}

// ------------------------------------------------------------------ //
// Row model: one struct per table row, primitive bind/read types     //
// ------------------------------------------------------------------ //

struct QueueRow {
    std::wstring name;
    int max_active = 1;
    int max_retries = 10;
    bool limit_retries = true;  // false = unlimited automatic retries
    bool enabled = true;
    bool running = false;  // new queues start stopped (parity/Python)
    bool manual_stopped = false;
    std::string schedule_json = "{}";  // opaque; main.cpp JsonParser owns it
    std::int64_t schedule_last_fired_key = 0;  // 0 = never fired
    bool schedule_auto_running = false;  // schedule (not user) started it
    // S6: 'download' (ordinary) or 'sync' (periodic recheck queue).
    std::string kind = "download";
};

struct JobIdentity {
    std::wstring url;
    std::wstring filename;
    std::wstring path;  // reserved output path; retained after completion
};

struct JobRow {
    std::int64_t id = 0;
    JobIdentity identity;
    std::wstring queue;  // empty = unassigned
    std::optional<std::int64_t> queue_position;  // nullopt = NULL in SQL
    std::int64_t created_order = 0;  // 0 falls back to id (native PK order)
    Status status = Status::queued;
    double next_retry_at = 0;  // parity ready_at
    int retry_count = 0;
    std::wstring error_message;
    std::string error_code;
    bool resume_override = false;  // this one job may pass a stopped queue
    // S6 sync state (native_jobs columns). kept is the transfer identity of
    // the completed file; etag/last_modified are the HTTP validators.
    long long done = 0;
    long long size = 0;
    std::wstring validator;
    std::string etag;
    std::string last_modified;
    double next_check = 0;   // 0 = due immediately
    double last_checked = 0;
};

struct EncodedSnapshot {
    std::vector<QueueRow> queues;
    std::vector<JobRow> jobs;
};

inline QueueRow new_queue_row(std::wstring name, int max_active = 1) {
    QueueRow row;
    row.name = std::move(name);
    row.max_active = std::clamp(max_active, 1, 16);
    return row;
}

// Legacy discovery rule from state.py _migrate_queues: a queue that only
// existed as a job's queue_name starts running iff it has in-flight work.
inline QueueRow legacy_queue_row(std::wstring name, bool has_active_member) {
    QueueRow row = new_queue_row(std::move(name), 1);
    row.running = has_active_member;
    return row;
}

// Clamp to the ranges main.cpp enforces and repair flag invariants:
// manual_stopped implies !running and !auto_running; a stopped queue is
// never auto_running. schedule_last_fired_key is never cleared here.
inline QueueRow sanitize_queue_row(QueueRow row) {
    row.max_active = std::clamp(row.max_active, 1, 16);
    row.max_retries = std::clamp(row.max_retries, 0, kMaxQueueRetries);
    if (row.schedule_last_fired_key < 0) row.schedule_last_fired_key = 0;
    if (row.schedule_json.empty()) row.schedule_json = "{}";
    if (row.kind != "sync") row.kind = "download";  // never guess a queue kind
    if (row.manual_stopped) {
        row.running = false;
        row.schedule_auto_running = false;
    }
    if (!row.running) row.schedule_auto_running = false;
    return row;
}

// A manual Stop blocks every scheduled start (parity schedule_decision and
// Python _apply_queue_schedules) until an explicit manual Start. It does
// not block an explicit single-job resume override (see below).
inline bool blocks_scheduled_start(const QueueRow& row) {
    return row.manual_stopped;
}

inline bool effective_running(const QueueRow& row) {
    return row.enabled && row.running && !row.manual_stopped;
}

// ------------------------------------------------------------------ //
// Encoding/decoding                                                  //
// ------------------------------------------------------------------ //

inline const char* status_to_string(Status status) {
    switch (status) {
        case Status::queued: return "queued";
        case Status::probing: return "probing";
        case Status::downloading: return "downloading";
        case Status::paused: return "paused";
        case Status::error: return "error";
        case Status::completed: return "completed";
        case Status::canceled: return "canceled";
    }
    return "queued";
}

inline std::optional<Status> status_from_string(const std::string& text) {
    if (text == "queued") return Status::queued;
    if (text == "probing") return Status::probing;
    if (text == "downloading") return Status::downloading;
    if (text == "paused") return Status::paused;
    if (text == "error") return Status::error;
    if (text == "completed") return Status::completed;
    if (text == "canceled") return Status::canceled;
    return std::nullopt;  // caller decides; never guess a status
}

inline std::int64_t bool_to_int64(bool value) { return value ? 1 : 0; }
inline bool bool_from_int64(std::int64_t value) { return value != 0; }

inline std::int64_t effective_created_order(const JobRow& row) {
    return row.created_order != 0 ? row.created_order : row.id;
}

inline QueueRow encode_queue_row(const queue_parity::Queue& queue,
                                 std::string schedule_json, int max_retries,
                                 bool limit_retries = true) {
    QueueRow row;
    row.name = queue.name;
    row.max_active = queue.max_active;
    row.max_retries = max_retries;
    row.limit_retries = limit_retries;
    row.enabled = queue.enabled;
    row.running = queue.running;
    row.manual_stopped = queue.manual_stopped;
    row.schedule_json = std::move(schedule_json);
    row.schedule_last_fired_key = queue.schedule_state.last_fired_key;
    row.schedule_auto_running = queue.schedule_state.auto_running;
    return sanitize_queue_row(std::move(row));
}

// `schedule` is parsed by the caller from row.schedule_json (main.cpp's
// JsonParser); this header stays JSON-free.
inline queue_parity::Queue decode_queue_row(const QueueRow& row,
                                            Schedule schedule) {
    queue_parity::Queue queue;
    queue.name = row.name;
    queue.max_active = row.max_active;
    queue.enabled = row.enabled;
    queue.running = row.running;
    queue.manual_stopped = row.manual_stopped;
    queue.schedule = std::move(schedule);
    queue.schedule_state.last_fired_key = row.schedule_last_fired_key;
    queue.schedule_state.auto_running = row.schedule_auto_running;
    return queue;
}

inline JobRow encode_job_row(const queue_parity::Job& job,
                             JobIdentity identity, bool resume_override = false) {
    JobRow row;
    row.id = job.id;
    row.identity = std::move(identity);
    row.queue = job.queue;
    if (job.position >= 0) row.queue_position = job.position;
    row.created_order = job.created_order;
    row.status = job.status;
    row.next_retry_at = job.ready_at;
    row.retry_count = job.retry_count;
    row.error_message = job.error_message;
    row.error_code = job.error_code;
    row.resume_override = resume_override;
    return row;
}

inline queue_parity::Job decode_job_row(const JobRow& row) {
    queue_parity::Job job;
    job.id = row.id;
    job.queue = row.queue;
    job.position = row.queue_position.value_or(-1);
    job.created_order = effective_created_order(row);
    job.status = row.status;
    job.ready_at = row.next_retry_at;
    job.retry_count = row.retry_count;
    job.error_message = row.error_message;
    job.error_code = row.error_code;
    return job;
}

struct EncodeCallbacks {
    // Parity Queue has no max_retries/schedule_json; main.cpp supplies the
    // persisted values it already reads from native_queues.
    std::function<std::string(const queue_parity::Queue&)> schedule_json;
    std::function<int(const queue_parity::Queue&)> max_retries;
    std::function<bool(const queue_parity::Queue&)> limit_retries;
    std::function<JobIdentity(const queue_parity::Job&)> identity;
};

inline EncodedSnapshot encode_snapshot(
        const queue_parity::Snapshot& state, const EncodeCallbacks& callbacks,
        const std::unordered_set<std::int64_t>& resume_overrides = {}) {
    EncodedSnapshot encoded;
    for (const auto& queue : state.queues) {
        std::string json = callbacks.schedule_json ? callbacks.schedule_json(queue) : "{}";
        int retries = callbacks.max_retries ? callbacks.max_retries(queue) : 10;
        bool limited = callbacks.limit_retries ? callbacks.limit_retries(queue)
                                               : true;
        encoded.queues.push_back(encode_queue_row(
            queue, std::move(json), retries, limited));
    }
    for (const auto& job : state.jobs) {
        JobIdentity identity = callbacks.identity ? callbacks.identity(job) : JobIdentity{};
        encoded.jobs.push_back(encode_job_row(
            job, std::move(identity), resume_overrides.count(job.id) != 0));
    }
    return encoded;
}

inline queue_parity::Snapshot decode_snapshot(
        const EncodedSnapshot& encoded,
        const std::function<Schedule(const QueueRow&)>& parse_schedule,
        std::unordered_set<std::int64_t>* resume_overrides_out = nullptr) {
    queue_parity::Snapshot state;
    for (const auto& row : encoded.queues)
        state.queues.push_back(decode_queue_row(
            row, parse_schedule ? parse_schedule(row) : Schedule{}));
    for (const auto& row : encoded.jobs) {
        state.jobs.push_back(decode_job_row(row));
        if (resume_overrides_out && row.resume_override)
            resume_overrides_out->insert(row.id);
    }
    return state;
}

// ------------------------------------------------------------------ //
// Legacy normalization                                               //
// ------------------------------------------------------------------ //

// Canonical member order (state.py _queue_members): active first, then
// pending/paused, errors last; within a section by persisted position
// (legacy NULLs last), then creation, then id. Completed rows are detached
// (queue/position/override cleared) but never deleted or altered in any
// other field. Unassigned rows lose override (only queued members matter).
inline std::vector<JobRow> normalize_legacy_job_rows(
        std::vector<JobRow> rows,
        const std::set<std::wstring>* sync_queues = nullptr) {
    for (auto& row : rows) {
        if (row.status == Status::completed) {
            // S6: a completed member of a sync queue keeps its membership
            // (Python detach_completed_jobs excludes sync queues); every
            // ordinary completed row is detached exactly as before.
            if (sync_queues && sync_queues->count(row.queue)) continue;
            row.queue.clear();
            row.queue_position = std::nullopt;
            row.resume_override = false;
        } else if (row.queue.empty()) {
            row.queue_position = std::nullopt;
            row.resume_override = false;
        }
    }
    std::set<std::wstring> queue_names;
    for (const auto& row : rows)
        if (!row.queue.empty() && row.status != Status::completed)
            queue_names.insert(row.queue);
    for (const auto& name : queue_names) {
        std::vector<JobRow*> members;
        for (auto& row : rows)
            if (row.queue == name && row.status != Status::completed)
                members.push_back(&row);
        std::sort(members.begin(), members.end(), [](const JobRow* a, const JobRow* b) {
            int section_a = queue_parity::section(a->status);
            int section_b = queue_parity::section(b->status);
            if (section_a != section_b) return section_a < section_b;
            std::int64_t pos_a = a->queue_position.value_or(
                std::numeric_limits<std::int64_t>::max());
            std::int64_t pos_b = b->queue_position.value_or(
                std::numeric_limits<std::int64_t>::max());
            if (pos_a != pos_b) return pos_a < pos_b;
            std::int64_t created_a = effective_created_order(*a);
            std::int64_t created_b = effective_created_order(*b);
            if (created_a != created_b) return created_a < created_b;
            return a->id < b->id;
        });
        for (std::size_t i = 0; i < members.size(); ++i)
            members[i]->queue_position = static_cast<std::int64_t>(i);
    }
    return rows;
}

// Add a row for every queue name referenced by a (normalized) job but
// missing from native_queues, in name order like state.py _migrate_queues.
// Existing rows are returned sanitized and otherwise untouched, so an
// existing Default keeps its persisted running state on upgrade.
inline std::vector<QueueRow> ensure_legacy_queue_rows(
        std::vector<QueueRow> queues, const std::vector<JobRow>& jobs) {
    std::vector<QueueRow> result;
    std::set<std::wstring> known;
    for (auto& row : queues) {
        row = sanitize_queue_row(row);
        known.insert(row.name);
        result.push_back(std::move(row));
    }
    std::set<std::wstring> missing;
    for (const auto& job : jobs)
        if (!job.queue.empty() && job.status != Status::completed &&
            !known.count(job.queue))
            missing.insert(job.queue);
    for (const auto& name : missing) {
        bool has_active = false;
        for (const auto& job : jobs)
            if (job.queue == name && queue_parity::active(job.status))
                has_active = true;
        result.push_back(legacy_queue_row(name, has_active));
    }
    return result;
}

// Full load-time repair for raw rows read from an older database. Callers
// persist the result in one transaction if anything changed; row counts
// and non-membership fields are preserved exactly.
inline EncodedSnapshot normalize_encoded_snapshot(EncodedSnapshot encoded) {
    encoded.jobs = normalize_legacy_job_rows(std::move(encoded.jobs));
    encoded.queues = ensure_legacy_queue_rows(std::move(encoded.queues), encoded.jobs);
    return encoded;
}

// ------------------------------------------------------------------ //
// Schedule fire keys (persisted; survive restart)                    //
// ------------------------------------------------------------------ //

// Exactly-once claim for a one-time/daily window. Returns false and changes
// nothing when the key was already fired (e.g. reloaded after a restart),
// when key <= 0, or when a manual stop blocks scheduled starts.
inline bool claim_schedule_fire(QueueRow& row, std::int64_t fire_key) {
    if (fire_key <= 0 || blocks_scheduled_start(row) ||
        row.schedule_last_fired_key == fire_key)
        return false;
    row.schedule_last_fired_key = fire_key;
    row.schedule_auto_running = true;
    row.running = true;
    return true;
}

// Scheduled stop: the queue stops but the fired key is retained, so the
// same window (including a DST fall-back repeat) cannot fire again.
inline void release_schedule_auto_run(QueueRow& row) {
    row.schedule_auto_running = false;
    row.running = false;
}

// Row-level view of queue_parity::schedule_decision. Apply a Start via
// apply_schedule_start_to_row (or parity apply_schedule on the snapshot)
// and persist schedule_last_fired_key/auto_running in that transaction.
inline ScheduleDecision decision_for_row(const QueueRow& row, const Schedule& schedule,
                                         double now, const std::tm& local,
                                         bool startup = false) {
    return queue_parity::schedule_decision(
        decode_queue_row(row, schedule), now, local, startup);
}

inline bool apply_schedule_start_to_row(QueueRow& row, ScheduleDecision decision) {
    if (decision.action != ScheduleAction::start || blocks_scheduled_start(row))
        return false;
    row.running = true;
    row.schedule_auto_running = true;
    if (decision.fire_key > 0) row.schedule_last_fired_key = decision.fire_key;
    return true;
}

// ------------------------------------------------------------------ //
// Selected-job resume override (Python request_resume/_start_queued) //
// ------------------------------------------------------------------ //

struct ResumeRequestResult {
    queue_parity::Snapshot next;
    bool override_needed = false;  // persist resume_override=1 for the job
};

// Explicit Resume of ONE job: status becomes queued and any stale
// scheduled/retry time and error detail are cleared; an errored job moves
// above the remaining errors (move_to_pending_bottom). The queue's own
// running/manual_stopped flags are untouched -- unlike
// queue_parity::request_start, which starts the whole queue. When the
// queue is stopped the caller must persist override_needed so this job
// alone can be admitted later; all other members stay as they are.
inline std::optional<ResumeRequestResult> request_resume(
        const queue_parity::Snapshot& state, std::int64_t id,
        const std::wstring& expected_queue) {
    const queue_parity::Job* current = queue_parity::find_job(state, id);
    if (!current || current->queue != expected_queue ||
        queue_parity::active(current->status) ||
        current->status == Status::completed)
        return std::nullopt;
    if (!expected_queue.empty() && !queue_parity::find_queue(state, expected_queue))
        return std::nullopt;
    const bool was_error =
        current->status == Status::error || current->status == Status::canceled;
    ResumeRequestResult result;
    result.next = state;
    queue_parity::Job* job = queue_parity::find_job(result.next, id);
    job->status = Status::queued;
    job->ready_at = 0;
    if (was_error) {
        job->error_message.clear();
        job->error_code.clear();
        job->retry_count = 0;
    }
    if (was_error && !expected_queue.empty()) {
        auto order = queue_parity::ordered_ids(result.next, expected_queue);
        order.erase(std::remove(order.begin(), order.end(), id), order.end());
        auto first_error = std::find_if(order.begin(), order.end(), [&](auto member) {
            return queue_parity::find_job(result.next, member)->status == Status::error;
        });
        order.insert(first_error, id);
        queue_parity::set_positions(result.next, expected_queue, order);
    }
    const queue_parity::Queue* queue =
        expected_queue.empty() ? nullptr : queue_parity::find_queue(state, expected_queue);
    result.override_needed = queue && !queue->running;
    return result;
}

// Admission mirroring _start_queued: running queues admit by position;
// a stopped queue (including manually stopped -- the manual flag blocks
// schedules, not this explicit single-job request) admits ONLY override
// jobs. Paused/error/completed/unassigned jobs never start here. The
// caller clears a job's persisted override when it actually starts it.
inline std::vector<std::int64_t> choose_starts_with_overrides(
        const queue_parity::Snapshot& state,
        const std::unordered_set<std::int64_t>& resume_overrides,
        int global_limit, double now) {
    std::vector<std::int64_t> selected;
    if (global_limit < 1) return selected;
    int total = 0;
    for (const auto& job : state.jobs)
        if (queue_parity::active(job.status)) ++total;
    for (const auto& queue : state.queues) {
        if (!queue.enabled || queue.max_active < 1) continue;
        const bool queue_open = queue.running && !queue.manual_stopped;
        int in_queue = 0;
        for (const auto& job : state.jobs)
            if (job.queue == queue.name && queue_parity::active(job.status))
                ++in_queue;
        for (auto id : queue_parity::ordered_ids(state, queue.name)) {
            if (total >= global_limit || in_queue >= queue.max_active) break;
            const queue_parity::Job* job = queue_parity::find_job(state, id);
            if (job->status != Status::queued || job->ready_at > now) continue;
            if (!queue_open && !resume_overrides.count(id)) continue;
            selected.push_back(id);
            ++total;
            ++in_queue;
        }
        if (total >= global_limit) break;
    }
    return selected;
}

// A manual/scheduled queue stop pauses queued members; their overrides
// must be cleared in the same transaction so a stale flag cannot admit a
// job that is no longer queued after a later unrelated start.
inline void clear_resume_overrides_for_queue(std::vector<JobRow>& rows,
                                             const std::wstring& queue) {
    for (auto& row : rows)
        if (row.queue == queue) row.resume_override = false;
}

// ------------------------------------------------------------------ //
// Validation: completed/error rows must retain required data         //
// ------------------------------------------------------------------ //

struct Issue {
    std::string code;
    std::int64_t id = 0;  // job id, or 0 for queue issues
    std::wstring name;    // queue name when relevant
};

inline bool has_issue(const std::vector<Issue>& issues, const char* code) {
    for (const auto& issue : issues)
        if (issue.code == code) return true;
    return false;
}

inline std::vector<Issue> validate_queue_rows(const std::vector<QueueRow>& rows) {
    std::vector<Issue> issues;
    std::set<std::wstring> seen;
    for (const auto& row : rows) {
        if (row.name.empty()) issues.push_back({"empty_queue_name", 0, row.name});
        if (!seen.insert(row.name).second)
            issues.push_back({"duplicate_queue_name", 0, row.name});
        if (row.max_active < 1 || row.max_active > 16)
            issues.push_back({"max_active_out_of_range", 0, row.name});
        if (row.max_retries < 0 || row.max_retries > kMaxQueueRetries)
            issues.push_back({"max_retries_out_of_range", 0, row.name});
        if (row.manual_stopped && row.running)
            issues.push_back({"manual_stopped_running", 0, row.name});
        if (row.schedule_auto_running && !row.running)
            issues.push_back({"auto_running_not_running", 0, row.name});
        if (row.schedule_last_fired_key < 0)
            issues.push_back({"negative_schedule_fire_key", 0, row.name});
    }
    return issues;
}

inline std::vector<Issue> validate_job_rows(
        const std::vector<JobRow>& rows,
        const std::set<std::wstring>* sync_queues = nullptr) {
    std::vector<Issue> issues;
    std::set<std::int64_t> seen_ids;
    std::set<std::pair<std::wstring, std::int64_t>> seen_positions;
    for (const auto& row : rows) {
        if (!seen_ids.insert(row.id).second)
            issues.push_back({"duplicate_job_id", row.id, row.queue});
        if (row.identity.url.empty())
            issues.push_back({"missing_url", row.id, row.queue});
        if (row.identity.filename.empty())
            issues.push_back({"missing_filename", row.id, row.queue});
        if (row.identity.path.empty())
            issues.push_back({"missing_path", row.id, row.queue});
        if (row.retry_count < 0)
            issues.push_back({"negative_retry_count", row.id, row.queue});
        if (!std::isfinite(row.next_retry_at) || row.next_retry_at < 0)
            issues.push_back({"invalid_next_retry_at", row.id, row.queue});
        if (row.status == Status::completed) {
            // Output path above is the retained required data; membership
            // must already have been detached (normalize repairs this),
            // except for sync-queue members which stay for rechecks.
            const bool synced = sync_queues && sync_queues->count(row.queue);
            if (!synced && (!row.queue.empty() || row.queue_position.has_value() ||
                            row.resume_override))
                issues.push_back({"stale_completed_membership", row.id, row.queue});
            if (synced && row.queue.empty())
                issues.push_back({"sync_member_without_queue", row.id, row.queue});
            continue;
        }
        if (row.status == Status::error && row.error_message.empty())
            issues.push_back({"missing_error_message", row.id, row.queue});
        if (!row.queue.empty() && !row.queue_position.has_value())
            issues.push_back({"missing_queue_position", row.id, row.queue});
        if (row.queue.empty() && row.queue_position.has_value())
            issues.push_back({"position_without_queue", row.id, row.queue});
        if (row.queue_position.has_value() && *row.queue_position < 0)
            issues.push_back({"negative_queue_position", row.id, row.queue});
        if (!row.queue.empty() && row.queue_position.has_value() &&
            !seen_positions.insert({row.queue, *row.queue_position}).second)
            issues.push_back({"duplicate_queue_position", row.id, row.queue});
    }
    return issues;
}

}  // namespace queue_persistence
