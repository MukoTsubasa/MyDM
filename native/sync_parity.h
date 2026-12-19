#pragma once

// Periodic synchronization (sync queues), native parity model. Pure C++:
// no SQLite, Win32 or JSON dependency, so a Zig harness can execute every
// decision. main.cpp binds these rows/decisions to native_queues/
// native_jobs and performs the pinned HTTP check.
//
// Python reference: core/downloader.py _process_sync_checks (2096-2103),
// _check_sync_task (2104-2151), _reset_sync_task (2153-2179);
// core/state.py finish_synced_job (551-567), update_sync_check (569-582),
// list_sync_due (584-593), detach_completed_jobs (655-667).
//
// Deliberate deviations, both bounded and documented at the decision:
//  * a failed check reschedules with a capped backoff instead of the full
//    interval (the stage requirement), keeping the old file and status;
//  * a 304 keeps the stored validators even when the response repeats none.

#include "queue_persistence.h"

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <ctime>
#include <cwchar>
#include <functional>
#include <string>
#include <unordered_set>
#include <utility>
#include <vector>

namespace sync_parity {

using JobRow = queue_persistence::JobRow;
using QueueRow = queue_persistence::QueueRow;
using Status = queue_persistence::Status;

// ------------------------------------------------------------------ //
// Queue kind + interval                                              //
// ------------------------------------------------------------------ //

inline const char* kind_download() { return "download"; }
inline const char* kind_sync() { return "sync"; }

inline bool is_sync_kind(const std::string& kind) { return kind == kind_sync(); }
inline bool is_sync_kind(const std::wstring& kind) { return kind == L"sync"; }

inline constexpr int kDefaultInterval = 3600;  // Python 3600 fallback
inline constexpr int kMinInterval = 60;        // Python max(60, ...)
inline constexpr int kFailureBackoff = 600;    // stage backoff cap, seconds

// Python _check_sync_task: interval = max(60, int(sync_interval or 3600));
// TypeError/ValueError => 3600. Only 0/non-finite fall back to the default
// (0 is falsy in Python); a real negative value is truthy there and
// max(60, int(-5)) == 60, so it clamps to the one-minute floor.
inline int clamp_interval(double configured) {
    if (!std::isfinite(configured) || configured == 0) return kDefaultInterval;
    double value = std::floor(configured);
    if (value < kMinInterval) value = kMinInterval;
    if (value > 2147483647.0) value = 2147483647.0;
    return static_cast<int>(value);
}

// One-time mapping of legacy queues: only when the kind column was just
// added (so an explicitly stored kind is never overwritten) a queue whose
// schedule JSON has sync_enabled=true becomes 'sync'. Idempotent by
// construction: a second call with kind_was_missing=false maps nothing.
// `sync_enabled` is supplied by the caller because JSON parsing stays in
// main.cpp (mirrors schedule_persistence.h).
inline std::vector<std::wstring> plan_sync_kind_mapping(
        bool kind_was_missing, const std::vector<QueueRow>& queues,
        const std::function<bool(const QueueRow&)>& sync_enabled) {
    std::vector<std::wstring> names;
    if (!kind_was_missing || !sync_enabled) return names;
    for (const auto& row : queues)
        if (!is_sync_kind(row.kind) && sync_enabled(row))
            names.push_back(row.name);
    return names;
}

// Scheduler dialog apply: an explicit sync_enabled choice persists the
// matching kind, so the engine and the dialog can never disagree.
inline bool apply_sync_kind(QueueRow& row, bool sync_enabled) {
    std::string wanted = sync_enabled ? kind_sync() : kind_download();
    if (row.kind == wanted) return false;
    row.kind = wanted;
    return true;
}

// ------------------------------------------------------------------ //
// Check decision: 304 / unchanged / changed / failure               //
// ------------------------------------------------------------------ //

struct Validators {
    std::string etag;
    std::string last_modified;
};

struct HttpResponse {
    bool transport_ok = false;  // pinned GET completed (any HTTP status)
    unsigned status = 0;
    std::string etag;
    std::string last_modified;
    long long total_size = 0;   // Content-Range total, else Content-Length
    bool total_known = false;
};

// S8 HTTP date parsing (server_file_date). Accepts the three formats
// Python's email.utils.parsedate_to_datetime handles: RFC 1123
// "Sun, 06 Nov 1994 08:49:37 GMT", RFC 850 "Sunday, 06-Nov-94 08:49:37 GMT"
// and asctime "Sun Nov  6 08:49:37 1994". Invalid input is reported, never
// guessed.
struct HttpDate {
    int year = 0, month = 0, day = 0, hour = 0, minute = 0, second = 0;
    bool valid = false;
};

inline int http_month_index(const std::string& name) {
    static const char* const months[] = {"Jan", "Feb", "Mar", "Apr",
        "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"};
    for (int i = 0; i < 12; ++i)
        if (name.size() >= 3 && name.compare(0, 3, months[i]) == 0)
            return i + 1;
    return 0;
}

inline bool http_int(const std::string& text, std::size_t& pos, int& out) {
    while (pos < text.size() &&
           (text[pos] == ' ' || text[pos] == ',' || text[pos] == '-' ||
            text[pos] == ':'))
        ++pos;
    const std::size_t start = pos;
    int value = 0;
    while (pos < text.size() && text[pos] >= '0' && text[pos] <= '9') {
        value = value * 10 + (text[pos] - '0');
        ++pos;
    }
    out = value;
    return pos > start;
}

inline bool http_letters(const std::string& text, std::size_t& pos,
                         std::string& out) {
    while (pos < text.size() &&
           ((text[pos] >= 'A' && text[pos] <= 'Z') ||
            (text[pos] >= 'a' && text[pos] <= 'z')))
        out.push_back(text[pos++]);
    return !out.empty();
}

inline HttpDate parse_http_date(const std::string& text) {
    HttpDate date;
    std::size_t pos = 0;
    std::string month;
    int day = 0, hour = 0, minute = 0, second = 0, year = 0;
    const std::size_t comma = text.find(',');
    if (comma != std::string::npos) {
        // RFC 1123 ("Sun, 06 Nov 1994 ...") or RFC 850 ("Sunday, 06-Nov-94 ...")
        pos = comma + 1;
        if (!http_int(text, pos, day)) return date;
        while (pos < text.size() &&
               (text[pos] == ' ' || text[pos] == '-')) ++pos;
        if (!http_letters(text, pos, month)) return date;
        if (!http_int(text, pos, year) || !http_int(text, pos, hour) ||
            !http_int(text, pos, minute) || !http_int(text, pos, second))
            return date;
        if (year < 100) year += year >= 69 ? 1900 : 2000;
    } else {
        // asctime: "Sun Nov  6 08:49:37 1994"
        std::string weekday;
        if (!http_letters(text, pos, weekday)) return date;
        while (pos < text.size() && text[pos] == ' ') ++pos;
        if (!http_letters(text, pos, month)) return date;
        if (!http_int(text, pos, day) || !http_int(text, pos, hour) ||
            !http_int(text, pos, minute) || !http_int(text, pos, second) ||
            !http_int(text, pos, year))
            return date;
    }
    const int month_index = http_month_index(month);
    if (month_index == 0 || year < 1601 || day < 1 || day > 31 || hour > 23 ||
        minute > 59 || second > 60)
        return date;
    date.year = year;
    date.month = month_index;
    date.day = day;
    date.hour = hour;
    date.minute = minute;
    date.second = second;
    date.valid = true;
    return date;
}

inline bool looks_like_http_date(const std::string& text) {
    return parse_http_date(text).valid;
}

// server_file_date applies only when enabled AND the header parses.
inline bool server_file_date_wanted(bool enabled, const std::string& text) {
    return enabled && parse_http_date(text).valid;
}

struct PriorSyncState {
    Validators validators;
    long long total_size = 0;
    // Python Task.ignore_last_modified (S8: loaded from the setting and
    // honoured by the sync check; ETag/size comparisons are unchanged).
    bool ignore_last_modified = false;
};

enum class CheckAction {
    reschedule,  // keep completed status and the old file
    changed,     // backup + requeue for a normal download
};

struct CheckDecision {
    CheckAction action = CheckAction::reschedule;
    bool unchanged = true;
    bool backup = false;          // make a dated copy of the final file
    bool requeue = false;         // clear segments/size/validators -> queued
    bool keep_validators = true;  // false only on a changed response
    Validators validators;        // validators to persist (merged)
    double next_check = 0;        // absolute epoch seconds
    bool backoff = false;         // network/other failure
};

// "bytes 0-0/1234" -> 1234; a missing or "*" total yields 0 (unknown).
inline long long parse_content_range_total(const std::string& value) {
    const std::size_t slash = value.rfind('/');
    if (slash == std::string::npos || slash + 1 >= value.size()) return 0;
    long long total = 0;
    for (std::size_t i = slash + 1; i < value.size(); ++i) {
        char c = value[i];
        if (c < '0' || c > '9') return 0;
        if (total > (9223372036854775807LL - (c - '0')) / 10) return 0;
        total = total * 10 + (c - '0');
    }
    return total;
}

inline std::string merged_validator(const std::string& previous,
                                    const std::string& response) {
    return response.empty() ? previous : response;
}

// Python _check_sync_task comparison, with the stage's failure handling:
//  * 304 => reschedule and keep validators;
//  * changed ETag / Last-Modified (unless ignored) / known total => changed;
//  * otherwise reschedule, persisting any new validators;
//  * transport failure OR any HTTP status outside 2xx (304 excepted) =>
//    reschedule with capped backoff, validators kept. http_fetch_text
//    reports 4xx/5xx as a completed fetch, so an error page carrying a new
//    ETag/Last-Modified/Content-Length must never be classified changed:
//    no size/validator comparison runs for it.
inline CheckDecision decide_sync_check(const PriorSyncState& prior,
                                       const HttpResponse& response,
                                       double now, int interval) {
    CheckDecision decision;
    decision.validators = prior.validators;
    interval = clamp_interval(interval);
    const bool http_error = response.status < 200 ||
        (response.status >= 300 && response.status != 304);
    if (!response.transport_ok || http_error) {
        decision.backoff = true;
        decision.next_check = now + std::min(interval, kFailureBackoff);
        return decision;
    }
    if (response.status == 304) {
        decision.unchanged = true;
        decision.validators.etag =
            merged_validator(prior.validators.etag, response.etag);
        decision.validators.last_modified =
            merged_validator(prior.validators.last_modified,
                             response.last_modified);
        decision.next_check = now + interval;
        return decision;
    }
    const bool etag_changed = !prior.validators.etag.empty() &&
        !response.etag.empty() && prior.validators.etag != response.etag;
    const bool modified_changed = !prior.ignore_last_modified &&
        !prior.validators.last_modified.empty() &&
        !response.last_modified.empty() &&
        prior.validators.last_modified != response.last_modified;
    const bool size_changed = prior.total_size > 0 && response.total_known &&
        response.total_size > 0 && prior.total_size != response.total_size;
    if (etag_changed || modified_changed || size_changed) {
        decision.action = CheckAction::changed;
        decision.unchanged = false;
        decision.backup = true;
        decision.requeue = true;
        decision.keep_validators = false;
        decision.validators = {};
        decision.next_check = 0;
        return decision;
    }
    decision.validators.etag =
        merged_validator(prior.validators.etag, response.etag);
    decision.validators.last_modified =
        merged_validator(prior.validators.last_modified,
                         response.last_modified);
    decision.next_check = now + interval;
    return decision;
}

// Apply a decision to the persisted row model exactly as the committing
// transaction must:
//  * reschedule: stays completed, keeps queue/position and file, stamps
//    last_checked/next_check and (when kept) merged validators;
//  * changed: status queued, zero progress, validators/retry/error cleared,
//    queue membership and position kept so the normal scheduler re-downloads.
inline void apply_sync_decision(JobRow& job, const CheckDecision& decision,
                                double now) {
    job.last_checked = now;
    if (decision.requeue) {
        job.status = Status::queued;
        job.done = 0;
        job.size = 0;
        job.validator.clear();
        job.etag.clear();
        job.last_modified.clear();
        job.next_check = 0;
        job.retry_count = 0;
        job.next_retry_at = 0;
        job.error_message.clear();
        job.error_code.clear();
        return;
    }
    job.status = Status::completed;
    job.next_check = decision.next_check;
    if (decision.keep_validators) {
        job.etag = decision.validators.etag;
        job.last_modified = decision.validators.last_modified;
    }
}

// Python finish_synced_job: a completed member of a sync queue keeps its
// queue and position and is stamped for the next recheck. Returns false for
// an ordinary queue; its caller must detach exactly as before.
inline bool finish_sync_job(JobRow& job, bool queue_is_sync, double now,
                            int interval) {
    if (!queue_is_sync) return false;
    job.status = Status::completed;
    job.last_checked = now;
    job.next_check = now + clamp_interval(interval);
    return true;
}

// ------------------------------------------------------------------ //
// Due selection + per-job in-progress claim                           //
// ------------------------------------------------------------------ //

// Python list_sync_due + _process_sync_checks: completed members of sync
// queues whose next_check is due (0/NULL counts as due) ordered by
// next_check,id; the SQL LIMIT applies BEFORE the in-progress skip
// (list_sync_due(now)[:2], then `if id in _sync_in_progress: continue`).
// So a busy top entry consumes one of the two slots instead of letting a
// lower entry jump ahead of it.
inline std::vector<std::int64_t> due_sync_job_ids(
        const std::vector<JobRow>& jobs,
        const std::unordered_set<std::wstring>& sync_queues,
        const std::unordered_set<std::int64_t>& in_progress,
        double now, std::size_t limit = 2) {
    std::vector<const JobRow*> due;
    for (const auto& job : jobs) {
        if (job.status != Status::completed) continue;
        if (!sync_queues.count(job.queue)) continue;
        if (job.next_check > now) continue;
        due.push_back(&job);
    }
    std::sort(due.begin(), due.end(), [](const JobRow* a, const JobRow* b) {
        if (a->next_check != b->next_check) return a->next_check < b->next_check;
        return a->id < b->id;
    });
    std::vector<std::int64_t> ids;
    std::size_t considered = 0;
    for (const JobRow* job : due) {
        if (considered >= limit) break;
        ++considered;
        if (in_progress.count(job->id)) continue;
        ids.push_back(job->id);
    }
    return ids;
}

// Python _process_sync_checks claim: at most `limit` (2) ids per tick, each
// inserted into the in-progress set before its worker starts. Calling again
// while a check runs returns nothing for that id; erasing it (worker done)
// makes it selectable again.
inline std::vector<std::int64_t> select_due_checks(
        const std::vector<JobRow>& jobs,
        const std::unordered_set<std::wstring>& sync_queues,
        std::unordered_set<std::int64_t>& in_progress,
        double now, std::size_t limit = 2) {
    std::vector<std::int64_t> ids = due_sync_job_ids(
        jobs, sync_queues, in_progress, now, limit);
    for (std::int64_t id : ids) in_progress.insert(id);
    return ids;
}

// Python _reset_sync_task backup name: "<final path>.bak-YYYYmmdd-HHMMSS"
// (local time). Pure so the format is pinned by the harness.
inline std::wstring backup_path(const std::wstring& final_path,
                                const std::tm& local) {
    if (final_path.empty()) return std::wstring();
    wchar_t stamp[32]{};
    swprintf(stamp, 32, L".bak-%04d%02d%02d-%02d%02d%02d",
             local.tm_year + 1900, local.tm_mon + 1, local.tm_mday,
             local.tm_hour, local.tm_min, local.tm_sec);
    return final_path + stamp;
}

}  // namespace sync_parity
