#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <commctrl.h>
#include <commdlg.h>
#include <winhttp.h>
#include <shellapi.h>
#include <shlobj.h>
#include <shobjidl.h>
#include <ole2.h>
#include <winsock2.h>
#include <ws2tcpip.h>
#include <bcrypt.h>
#include <dwmapi.h>
#include <uxtheme.h>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <cwchar>
#include <cwctype>
#include <atomic>
#include <algorithm>
#include <chrono>
#include <cmath>
#include <condition_variable>
#include <ctime>
#include <memory>
#include <mutex>
#include <string>
#include <thread>
#include <tuple>
#include <unordered_map>
#include <unordered_set>
#include <utility>
#include <vector>
#include "json.h"
#include "update_handoff.h"
#include "install_identity.h"
#include "capture_parity.h"
#include "http_parity.h"
#include "link_parity.h"
#include "media_parity.h"
#include "queue_persistence.h"
#include "file_relocation.h"
#include "schedule_persistence.h"
#include "sync_parity.h"
#include "category_parity.h"
#include "ui_parity.h"
#include "native_theme_menus.h"
#include "ui_dialogs.h"
#include "download_redirect.h"
#include "download_pinned_hop.h"
#include "download_proxy_route.h"
#include "pinned_hop_fetch.h"
#include "pinned_probe.h"
#include "capture_prompt_service.h"
#include "refresh_wait.h"
#include "refresh_offer.h"
#include "refresh_swap.h"
#include "ui_windows.h"
#include "ui_dialogs2.h"
#include "grabber_projects.h"
#include "remux.h"
#include "python_migration.h"
#include "updater_service.h"
#include "sounds_checksum.h"
#include "credential_store.h"
#include "toolbar_icons_gdi.h"
#include "dpi_scale.h"
#include "main_window_geometry.h"
#include "toolbar_geometry.h"
#include "dialog_layout.h"
#include "popup_geometry.h"
#include "download_tuning.h"
#include "download_trace.h"
#include "host_profile.h"
#include <functional>
#include <set>
#include <array>

// The SQLite API is loaded from Windows, not from the Python distribution.
struct sqlite3;
struct sqlite3_stmt;
constexpr int SQLITE_OK = 0, SQLITE_ROW = 100, SQLITE_DONE = 101;
constexpr int SQLITE_OPEN_READONLY = 1, SQLITE_OPEN_READWRITE = 2, SQLITE_OPEN_CREATE = 4;
using SqliteDestructor = void (*)(void*);
using ExecCallback = int (*)(void*, int, char**, char**);

struct SQLite {
    HMODULE dll = LoadLibraryW(L"winsqlite3.dll");
#define SQL_FN(name, type) using name##_type = type; name##_type name = \
    dll ? reinterpret_cast<name##_type>(GetProcAddress(dll, #name)) : nullptr
    SQL_FN(sqlite3_open_v2, int (*)(const char*, sqlite3**, int, const char*));
    SQL_FN(sqlite3_close, int (*)(sqlite3*));
    SQL_FN(sqlite3_exec, int (*)(sqlite3*, const char*, ExecCallback, void*, char**));
    SQL_FN(sqlite3_prepare_v2, int (*)(sqlite3*, const char*, int, sqlite3_stmt**, const char**));
    SQL_FN(sqlite3_step, int (*)(sqlite3_stmt*));
    SQL_FN(sqlite3_changes, int (*)(sqlite3*));
    SQL_FN(sqlite3_finalize, int (*)(sqlite3_stmt*));
    SQL_FN(sqlite3_bind_text, int (*)(sqlite3_stmt*, int, const char*, int, SqliteDestructor));
    SQL_FN(sqlite3_bind_int64, int (*)(sqlite3_stmt*, int, long long));
    SQL_FN(sqlite3_bind_double, int (*)(sqlite3_stmt*, int, double));
    SQL_FN(sqlite3_column_text, const unsigned char* (*)(sqlite3_stmt*, int));
    SQL_FN(sqlite3_column_int64, long long (*)(sqlite3_stmt*, int));
    SQL_FN(sqlite3_column_double, double (*)(sqlite3_stmt*, int));
    SQL_FN(sqlite3_column_type, int (*)(sqlite3_stmt*, int));
    SQL_FN(sqlite3_last_insert_rowid, long long (*)(sqlite3*));
#undef SQL_FN
    bool ready() const {
        return dll && sqlite3_open_v2 && sqlite3_close && sqlite3_exec &&
               sqlite3_prepare_v2 && sqlite3_step && sqlite3_changes && sqlite3_finalize &&
               sqlite3_bind_text && sqlite3_bind_int64 && sqlite3_bind_double &&
               sqlite3_column_text && sqlite3_column_int64 && sqlite3_column_double &&
               sqlite3_column_type && sqlite3_last_insert_rowid;
    }
    ~SQLite() { if (dll) FreeLibrary(dll); }
};
SQLite sql;

std::string utf8(const std::wstring& value) {
    if (value.empty()) return {};
    int n = WideCharToMultiByte(CP_UTF8, 0, value.data(), int(value.size()),
                               nullptr, 0, nullptr, nullptr);
    std::string out(n, '\0');
    if (n) WideCharToMultiByte(CP_UTF8, 0, value.data(), int(value.size()),
                               out.data(), n, nullptr, nullptr);
    return out;
}
std::wstring wide(const std::string& value) {
    if (value.empty()) return {};
    int n = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, value.data(),
                                int(value.size()), nullptr, 0);
    if (!n) return L"";
    std::wstring out(n, L'\0');
    MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, value.data(),
                        int(value.size()), out.data(), n);
    return out;
}
double epoch_seconds() {
    return static_cast<double>(std::time(nullptr));
}
std::wstring env(const wchar_t* key) {
    DWORD n = GetEnvironmentVariableW(key, nullptr, 0);
    if (n < 2) return L"";
    std::wstring value(n, L'\0');
    GetEnvironmentVariableW(key, value.data(), n);
    value.resize(n - 1);
    return value;
}
std::string text(sqlite3_stmt* stmt, int col) {
    auto* p = sql.sqlite3_column_text(stmt, col);
    return p ? reinterpret_cast<const char*>(p) : "";
}
void bind_text_value(sqlite3_stmt* stmt, int index, const std::string& value) {
    sql.sqlite3_bind_text(stmt, index, value.c_str(), int(value.size()),
                          reinterpret_cast<SqliteDestructor>(-1));
}

// Thread-safe token bucket, matching core/ratelimit.py: a rate of zero is
// unlimited, capacity is clamped to [256 KiB, 8 MiB], and waits are split into
// 50 ms slices so Stop/pause can interrupt them promptly.
struct TokenBucket {
    std::mutex mutex;
    std::condition_variable wake_cv;
    double rate = 0, capacity = 1, tokens = 1;
    ULONGLONG last = 0;
    unsigned long long generation = 0;

    TokenBucket(double initial = 0) { set_rate(initial); }
    void set_rate(double value) {
        std::lock_guard<std::mutex> lock(mutex);
        rate = std::max(0.0, value);
        capacity = std::min(8.0 * 1024 * 1024, std::max(256.0 * 1024, rate));
        tokens = std::min(tokens, capacity);
        last = GetTickCount64();
        ++generation;
        wake_cv.notify_all();
    }
    void wake() {
        std::lock_guard<std::mutex> lock(mutex);
        ++generation;
        wake_cv.notify_all();
    }
    bool acquire(long long amount, const std::atomic<bool>* stop) {
        if (amount <= 0) return true;
        std::unique_lock<std::mutex> lock(mutex);
        for (;;) {
            if (stop && stop->load()) return false;
            if (rate <= 0) return true;
            ULONGLONG now = GetTickCount64();
            tokens = std::min(capacity,
                tokens + double(now - last) * rate / 1000.0);
            last = now;
            if (tokens >= amount) {
                tokens -= amount;
                return true;
            }
            long long wait = std::max<long long>(1, std::min<long long>(50,
                static_cast<long long>((amount - tokens) * 1000.0 / rate)));
            unsigned long long seen = generation;
            wake_cv.wait_for(lock, std::chrono::milliseconds(wait),
                [&] { return (stop && stop->load()) || generation != seen; });
        }
    }
};

struct RateLimiter {
    TokenBucket global;
    std::mutex jobs_mutex;
    std::unordered_map<long long, std::unique_ptr<TokenBucket>> jobs;

    void set_global(double value) { global.set_rate(value); }
    double global_rate() {
        std::lock_guard<std::mutex> lock(global.mutex);
        return global.rate;
    }
    void wake_global() { global.wake(); }
    void set_job(long long id, double value) {
        std::lock_guard<std::mutex> lock(jobs_mutex);
        auto it = jobs.find(id);
        if (it == jobs.end()) jobs.emplace(id, std::make_unique<TokenBucket>(value));
        else it->second->set_rate(value);
    }
    void remove_job(long long id) {
        std::lock_guard<std::mutex> lock(jobs_mutex);
        jobs.erase(id);
    }
    void wake(long long id) {
        global.wake();
        std::lock_guard<std::mutex> lock(jobs_mutex);
        auto it = jobs.find(id);
        if (it != jobs.end()) it->second->wake();
    }
    bool acquire(long long id, long long amount, const std::atomic<bool>* stop) {
        TokenBucket* bucket = nullptr;
        {
            std::lock_guard<std::mutex> lock(jobs_mutex);
            auto it = jobs.find(id);
            if (it != jobs.end()) bucket = it->second.get();
        }
        if (bucket && !bucket->acquire(amount, stop)) return false;
        return global.acquire(amount, stop);
    }
};

// Terminal failure text stored in native_jobs.error_message/error_code
// (Python downloads.error_message/error_code). Stored text is bounded and
// carries only a filename/reason: never cookies, headers, Authorization,
// signed query strings, response bodies or full credential-bearing URLs.
std::wstring sanitize_error_text(const std::wstring& raw, size_t limit = 240) {
    std::wstring line;
    for (wchar_t ch : raw) {
        if (ch == L'\r' || ch == L'\n') break;  // first line only
        if (ch < 0x20 || ch == 0x7f) {
            if (ch == L'\t') line.push_back(L' ');
            continue;
        }
        line.push_back(ch);
    }
    // Redact every URL down to scheme://host (drop userinfo, path, query and
    // fragment: signed parameters and credentials must never be persisted).
    std::wstring out;
    size_t pos = 0;
    auto url_at = [&](size_t from) -> size_t {
        for (size_t i = from; i < line.size(); ++i) {
            std::wstring head = line.substr(i, 8);
            for (wchar_t& ch : head)
                if (ch >= L'A' && ch <= L'Z') ch = wchar_t(ch - L'A' + L'a');
            if (head.starts_with(L"http://") || head.starts_with(L"https://"))
                return i;
        }
        return std::wstring::npos;
    };
    while (pos < line.size()) {
        size_t start = url_at(pos);
        if (start == std::wstring::npos) {
            out += line.substr(pos);
            break;
        }
        out += line.substr(pos, start - pos);
        size_t scheme_end = line.find(L"://", start) + 3;
        size_t end = line.find_first_of(L" \t\"'<>()[]{};,", scheme_end);
        if (end == std::wstring::npos) end = line.size();
        std::wstring authority = line.substr(scheme_end, end - scheme_end);
        size_t slash = authority.find_first_of(L"/?#");
        if (slash != std::wstring::npos) authority.resize(slash);
        size_t at = authority.rfind(L'@');
        if (at != std::wstring::npos) authority.erase(0, at + 1);
        out += line.substr(start, scheme_end - start) + authority;
        pos = end;
    }
    // Header-shaped secrets that can appear even on a single line.
    std::wstring lowered = out;
    for (wchar_t& ch : lowered)
        if (ch >= L'A' && ch <= L'Z') ch = wchar_t(ch - L'A' + L'a');
    for (const wchar_t* needle : {L"authorization:", L"proxy-authorization:",
                                  L"cookie:", L"set-cookie:", L"x-api-key:",
                                  L"bearer ", L"token=", L"signature=", L"sig="}) {
        size_t found = lowered.find(needle);
        if (found != std::wstring::npos) {
            out.resize(found);
            out += L"[redacted]";
            break;
        }
    }
    size_t first = out.find_first_not_of(L" \t");
    size_t last = out.find_last_not_of(L" \t");
    out = first == std::wstring::npos ? L"" : out.substr(first, last - first + 1);
    if (out.size() > limit) out = out.substr(0, limit) + L"...";
    return out;
}

struct Row {
    long long id = 0;
    std::string legacy_key;
    std::wstring url, filename, path, status, validator, headers, queue;
    // Only explicit user creation paths may opt into LAN and named proxies.
    std::wstring origin = L"unknown";
    // Older databases may not have all the optional display fields.
    std::wstring description, source_url, category = L"General", prompt_kind;
    // Last terminal failure ('' when the job is (re)started or succeeds).
    std::wstring error_message, error_code;
    // S8: durable work-file identity and the persisted Last-Modified value.
    std::wstring partial_path, last_modified;
    double created_at = 0;  // Python history has fractional epoch seconds
    double started_at = 0, last_attempt_at = 0;  // Python Task stamps; 0 = none
    long long size = 0, done = 0;
    double speed_limit = 0;  // bytes/s for this job; 0 means unlimited
    // 0 = caller did not choose; Store::add resolves the configured default
    // (Options "threads", clamped 1..32) instead of relying on a SQL default.
    int threads = 0;
    int retry_count = 0;
    double next_retry_at = 0;
    long long queue_position = -1;  // -1 = NULL/unassigned in SQL
    bool resume_override = false;
    bool legacy = false;
};

struct Segment {
    int index = 0;
    long long start = 0, end = 0, current = 0;
};

// Identity of one capture ROW, not just its id.  SQLite reuses a deleted
// maximum id for the next insert and a File Info placeholder can be replaced
// in place, so refresh-wait bookkeeping is tagged with the row it was decided
// for: a re-created or changed row is evaluated afresh instead of inheriting
// a stale rejection, probe result or "probe running" marker from its id.
struct RefreshIdentity {
    long long id = 0;
    double created_at = 0;
    long long size = 0;
    std::wstring url;
    std::wstring filename;
    bool operator==(const RefreshIdentity& other) const {
        return id == other.id && created_at == other.created_at &&
               size == other.size && url == other.url &&
               filename == other.filename;
    }
};

inline RefreshIdentity refresh_identity(const Row& row) {
    return RefreshIdentity{row.id, row.created_at, row.size, row.url,
                           row.filename};
}

class Store {
    sqlite3* db = nullptr;
public:
    Store(const std::wstring& path, bool readonly = false) {
        if (sql.ready() && sql.sqlite3_open_v2(
                utf8(path).c_str(), &db, readonly ? SQLITE_OPEN_READONLY :
                SQLITE_OPEN_READWRITE | SQLITE_OPEN_CREATE, nullptr) != SQLITE_OK) {
            if (db) sql.sqlite3_close(db);
            db = nullptr;
        }
        if (!db) return;
        if (!readonly) {
            sql.sqlite3_exec(db, "PRAGMA busy_timeout=3000; PRAGMA journal_mode=WAL;"
                "CREATE TABLE IF NOT EXISTS native_jobs("
                "id INTEGER PRIMARY KEY, url TEXT NOT NULL, filename TEXT NOT NULL,"
                "path TEXT NOT NULL, status TEXT NOT NULL, size INTEGER NOT NULL DEFAULT 0,"
                "done INTEGER NOT NULL DEFAULT 0, validator TEXT NOT NULL DEFAULT '',"
                 "capture_id TEXT NOT NULL DEFAULT '',"
                 "origin TEXT NOT NULL DEFAULT 'unknown',"
                 "etag TEXT NOT NULL DEFAULT '',"
                 "last_modified TEXT NOT NULL DEFAULT '',"
                 "next_check REAL NOT NULL DEFAULT 0,"
                 "last_checked REAL NOT NULL DEFAULT 0);",
                nullptr, nullptr, nullptr);
            sql.sqlite3_exec(db,
                "CREATE TABLE IF NOT EXISTS native_segments("
                "job_id INTEGER NOT NULL REFERENCES native_jobs(id) ON DELETE CASCADE,"
                "idx INTEGER NOT NULL, start INTEGER NOT NULL, end INTEGER NOT NULL,"
                "current INTEGER NOT NULL, PRIMARY KEY(job_id,idx));",
                nullptr, nullptr, nullptr);
            sql.sqlite3_exec(db,
                "CREATE TABLE IF NOT EXISTS native_settings("
                "key TEXT PRIMARY KEY, value TEXT NOT NULL);"
                "CREATE TABLE IF NOT EXISTS native_hidden_history("
                "key TEXT PRIMARY KEY NOT NULL);"
                "CREATE TABLE IF NOT EXISTS native_host_profiles("
                "host TEXT PRIMARY KEY, facts TEXT NOT NULL,"
                "updated_at INTEGER NOT NULL DEFAULT 0);",
                nullptr, nullptr, nullptr);
            // An existing preview database may contain duplicates. Keep it
            // untouched if so; new databases get atomic path reservations.
            sql.sqlite3_exec(db,
                "CREATE UNIQUE INDEX IF NOT EXISTS native_jobs_path "
                "ON native_jobs(path);",
                nullptr, nullptr, nullptr);
            // Only migrate if an older native preview lacks the field.
            sqlite3_stmt* check = nullptr;
            if (sql.sqlite3_prepare_v2(db, "SELECT validator FROM native_jobs LIMIT 0",
                                       -1, &check, nullptr) != SQLITE_OK)
                sql.sqlite3_exec(db,
                    "ALTER TABLE native_jobs ADD COLUMN validator TEXT NOT NULL DEFAULT ''",
                    nullptr, nullptr, nullptr);
            if (check) sql.sqlite3_finalize(check);
            check = nullptr;
            if (sql.sqlite3_prepare_v2(db, "SELECT capture_id FROM native_jobs LIMIT 0",
                                       -1, &check, nullptr) != SQLITE_OK)
                sql.sqlite3_exec(db,
                    "ALTER TABLE native_jobs ADD COLUMN capture_id TEXT NOT NULL DEFAULT ''",
                    nullptr, nullptr, nullptr);
            if (check) sql.sqlite3_finalize(check);
            // Only backfill on the first upgrade. Reopening must not change
            // explicitly stored origins (including captures without an ID).
            check = nullptr;
            bool missing_origin = sql.sqlite3_prepare_v2(
                db, "SELECT origin FROM native_jobs LIMIT 0",
                -1, &check, nullptr) != SQLITE_OK;
            if (check) sql.sqlite3_finalize(check);
            if (missing_origin) {
                // Keep ALTER and the legacy capture-ID backfill atomic. A
                // crash between them must not leave unmarked captured jobs.
                if (sql.sqlite3_exec(db, "BEGIN IMMEDIATE", nullptr, nullptr,
                                     nullptr) == SQLITE_OK) {
                    sqlite3_stmt* locked_check = nullptr;
                    bool missing = sql.sqlite3_prepare_v2(db,
                        "SELECT origin FROM native_jobs LIMIT 0", -1,
                        &locked_check, nullptr) != SQLITE_OK;
                    if (locked_check) sql.sqlite3_finalize(locked_check);
                    bool ok = !missing ||
                        (sql.sqlite3_exec(db,
                            "ALTER TABLE native_jobs ADD COLUMN origin TEXT NOT NULL "
                            "DEFAULT 'unknown'", nullptr, nullptr, nullptr) == SQLITE_OK &&
                         sql.sqlite3_exec(db,
                            "UPDATE native_jobs SET origin='captured' "
                            "WHERE capture_id!=''", nullptr, nullptr, nullptr) == SQLITE_OK);
                    sql.sqlite3_exec(db, ok ? "COMMIT" : "ROLLBACK",
                                     nullptr, nullptr, nullptr);
                }
            }
            check = nullptr;
            if (sql.sqlite3_prepare_v2(db, "SELECT headers FROM native_jobs LIMIT 0",
                                       -1, &check, nullptr) != SQLITE_OK)
                sql.sqlite3_exec(db,
                    "ALTER TABLE native_jobs ADD COLUMN headers TEXT NOT NULL DEFAULT ''",
                    nullptr, nullptr, nullptr);
            if (check) sql.sqlite3_finalize(check);
            check = nullptr;
            if (sql.sqlite3_prepare_v2(db, "SELECT speed_limit FROM native_jobs LIMIT 0",
                                       -1, &check, nullptr) != SQLITE_OK)
                sql.sqlite3_exec(db,
                    "ALTER TABLE native_jobs ADD COLUMN speed_limit REAL NOT NULL DEFAULT 0",
                    nullptr, nullptr, nullptr);
            if (check) sql.sqlite3_finalize(check);
            check = nullptr;
            if (sql.sqlite3_prepare_v2(db, "SELECT queue FROM native_jobs LIMIT 0",
                                       -1, &check, nullptr) != SQLITE_OK)
                sql.sqlite3_exec(db,
                    "ALTER TABLE native_jobs ADD COLUMN queue TEXT NOT NULL DEFAULT 'Default'",
                    nullptr, nullptr, nullptr);
            if (check) sql.sqlite3_finalize(check);
            check = nullptr;
            if (sql.sqlite3_prepare_v2(db, "SELECT retry_count FROM native_jobs LIMIT 0",
                                       -1, &check, nullptr) != SQLITE_OK)
                sql.sqlite3_exec(db,
                    "ALTER TABLE native_jobs ADD COLUMN retry_count INTEGER NOT NULL DEFAULT 0",
                    nullptr, nullptr, nullptr);
            if (check) sql.sqlite3_finalize(check);
            check = nullptr;
            if (sql.sqlite3_prepare_v2(db, "SELECT next_retry_at FROM native_jobs LIMIT 0",
                                       -1, &check, nullptr) != SQLITE_OK)
                sql.sqlite3_exec(db,
                    "ALTER TABLE native_jobs ADD COLUMN next_retry_at REAL NOT NULL DEFAULT 0",
                    nullptr, nullptr, nullptr);
            if (check) sql.sqlite3_finalize(check);
            check = nullptr;
            if (sql.sqlite3_prepare_v2(db, "SELECT threads FROM native_jobs LIMIT 0",
                                       -1, &check, nullptr) != SQLITE_OK)
                sql.sqlite3_exec(db,
                    "ALTER TABLE native_jobs ADD COLUMN threads INTEGER NOT NULL DEFAULT 8",
                    nullptr, nullptr, nullptr);
            if (check) sql.sqlite3_finalize(check);
            sql.sqlite3_exec(db,
                "CREATE TABLE IF NOT EXISTS native_queues("
                "name TEXT PRIMARY KEY, max_active INTEGER NOT NULL DEFAULT 3,"
                "running INTEGER NOT NULL DEFAULT 1,"
                "max_retries INTEGER NOT NULL DEFAULT 0,"
                "kind TEXT NOT NULL DEFAULT 'download');"
                "INSERT OR IGNORE INTO native_queues(name,max_active,running) "
                "VALUES('Default',3,1);",
                nullptr, nullptr, nullptr);
            check = nullptr;
            if (sql.sqlite3_prepare_v2(db, "SELECT max_retries FROM native_queues LIMIT 0",
                                       -1, &check, nullptr) != SQLITE_OK)
                sql.sqlite3_exec(db,
                    "ALTER TABLE native_queues ADD COLUMN max_retries INTEGER NOT NULL DEFAULT 0",
                    nullptr, nullptr, nullptr);
            if (check) sql.sqlite3_finalize(check);
            check = nullptr;
            if (sql.sqlite3_prepare_v2(db, "SELECT schedule_json FROM native_queues LIMIT 0",
                                       -1, &check, nullptr) != SQLITE_OK)
                sql.sqlite3_exec(db,
                    "ALTER TABLE native_queues ADD COLUMN schedule_json TEXT NOT NULL DEFAULT '{}'",
                    nullptr, nullptr, nullptr);
            if (check) sql.sqlite3_finalize(check);
            // Durable queue state (queue_persistence.h): positions, persisted
            // one-job resume overrides, manual-stop and schedule-fire markers,
            // plus S6 sync kind/check state. Whether THIS open creates the
            // kind column decides if legacy sync_enabled schedules may claim
            // it; an explicitly stored kind is never overwritten afterwards.
            bool kind_was_missing = true;
            {
                sqlite3_stmt* probe = nullptr;
                kind_was_missing = sql.sqlite3_prepare_v2(db,
                    "SELECT kind FROM native_queues LIMIT 0", -1, &probe,
                    nullptr) != SQLITE_OK;
                if (probe) sql.sqlite3_finalize(probe);
            }
            std::vector<queue_persistence::ColumnMigration> migrations =
                queue_persistence::column_migrations();
            for (const auto& migration : queue_persistence::sync_column_migrations())
                migrations.push_back(migration);
            for (const auto& migration : migrations) {
                sqlite3_stmt* probe = nullptr;
                if (sql.sqlite3_prepare_v2(db, migration.probe_sql, -1,
                                           &probe, nullptr) != SQLITE_OK)
                    sql.sqlite3_exec(db, migration.alter_sql, nullptr, nullptr, nullptr);
                if (probe) sql.sqlite3_finalize(probe);
            }
            if (kind_was_missing &&
                sql.sqlite3_exec(db, "BEGIN IMMEDIATE", nullptr, nullptr,
                                 nullptr) == SQLITE_OK) {
                // One-time legacy mapping: queues whose schedule already had
                // sync_enabled=true become sync. Conditional updates make a
                // concurrent second opener harmless; ordinary queues keep
                // 'download'.
                std::vector<queue_persistence::QueueRow> queue_rows;
                sqlite3_stmt* st = nullptr;
                bool ok = sql.sqlite3_prepare_v2(db,
                    "SELECT name,schedule_json FROM native_queues "
                    "WHERE kind='download'", -1, &st, nullptr) == SQLITE_OK;
                if (ok) {
                    while (sql.sqlite3_step(st) == SQLITE_ROW) {
                        queue_persistence::QueueRow row;
                        row.name = wide(text(st, 0));
                        row.schedule_json = text(st, 1);
                        queue_rows.push_back(std::move(row));
                    }
                }
                if (st) sql.sqlite3_finalize(st);
                auto names = sync_parity::plan_sync_kind_mapping(
                    true, queue_rows,
                    [](const queue_persistence::QueueRow& row) {
                        Json schedule;
                        if (row.schedule_json.empty() ||
                            !JsonParser(row.schedule_json).parse(schedule) ||
                            schedule.type != Json::Type::object) return false;
                        const Json* sync = schedule.get("sync_enabled");
                        return sync && sync->type == Json::Type::boolean &&
                               sync->text == "true";
                    });
                for (const auto& name : names) {
                    if (!ok) break;
                    st = nullptr;
                    ok = sql.sqlite3_prepare_v2(db,
                        "UPDATE native_queues SET kind='sync' "
                        "WHERE name=? AND kind='download'", -1, &st,
                        nullptr) == SQLITE_OK;
                    if (ok) {
                        bind_text_value(st, 1, utf8(name));
                        ok = sql.sqlite3_step(st) == SQLITE_DONE;
                    }
                    if (st) sql.sqlite3_finalize(st);
                }
                sql.sqlite3_exec(db, ok ? "COMMIT" : "ROLLBACK", nullptr,
                                 nullptr, nullptr);
            }
            // File Info prompt columns (capture_prompt_service.h):
            // description/source_url/category/created_at, plus prompt_kind
            // ('' = none, 'file_info' = awaiting a File Info answer). Additive
            // ALTERs only, so existing DBs migrate in place and legacy rows
            // keep ''/'General'/0=unknown.
            {
                std::vector<capture_prompt_service::ColumnMigration> migrations =
                    capture_prompt_service::column_migrations();
                migrations.push_back(
                    {"native_jobs", "prompt_kind",
                     "ALTER TABLE native_jobs ADD COLUMN prompt_kind TEXT NOT NULL DEFAULT ''",
                     "SELECT prompt_kind FROM native_jobs LIMIT 0"});
                for (const auto& migration : migrations) {
                    sqlite3_stmt* probe = nullptr;
                    if (sql.sqlite3_prepare_v2(db, migration.probe_sql, -1,
                                               &probe, nullptr) != SQLITE_OK)
                        sql.sqlite3_exec(db, migration.alter_sql, nullptr, nullptr, nullptr);
                    if (probe) sql.sqlite3_finalize(probe);
                }
            }
            {
                // Stage-L columns: checksum_result (Python "<algo>:<hex>"
                // finalize stamp shown by the completion popup) and
                // python_source_id (migration idempotency identity).
                const char* extra[][2] = {
                    {"partial_path",
                     "ALTER TABLE native_jobs ADD COLUMN partial_path TEXT NOT NULL DEFAULT ''"},
                    {"checksum_result",
                     "ALTER TABLE native_jobs ADD COLUMN checksum_result TEXT NOT NULL DEFAULT ''"},
                    {"python_source_id",
                     "ALTER TABLE native_jobs ADD COLUMN python_source_id TEXT NOT NULL DEFAULT ''"},
                    // Python Task started_at/last_attempt_at (REAL epoch),
                    // displayed as Last Try Date and used to sort by date.
                    {"started_at",
                     "ALTER TABLE native_jobs ADD COLUMN started_at REAL NOT NULL DEFAULT 0"},
                    {"last_attempt_at",
                     "ALTER TABLE native_jobs ADD COLUMN last_attempt_at REAL NOT NULL DEFAULT 0"},
                };
                for (const auto& col : extra) {
                    sqlite3_stmt* probe = nullptr;
                    std::string probe_sql =
                        std::string("SELECT ") + col[0] +
                        " FROM native_jobs LIMIT 0";
                    if (sql.sqlite3_prepare_v2(db, probe_sql.c_str(), -1,
                                               &probe, nullptr) != SQLITE_OK)
                        sql.sqlite3_exec(db, col[1], nullptr, nullptr, nullptr);
                    if (probe) sql.sqlite3_finalize(probe);
                }
            }
            {
                // Terminal failure detail (Python downloads.error_message/
                // error_code). Additive ALTERs only; existing rows default to
                // '' and a later attempt clears both.
                const char* extra[][2] = {
                    {"error_message",
                     "ALTER TABLE native_jobs ADD COLUMN error_message TEXT NOT NULL DEFAULT ''"},
                    {"error_code",
                     "ALTER TABLE native_jobs ADD COLUMN error_code TEXT NOT NULL DEFAULT ''"},
                };
                for (const auto& col : extra) {
                    sqlite3_stmt* probe = nullptr;
                    std::string probe_sql =
                        std::string("SELECT ") + col[0] +
                        " FROM native_jobs LIMIT 0";
                    if (sql.sqlite3_prepare_v2(db, probe_sql.c_str(), -1,
                                               &probe, nullptr) != SQLITE_OK)
                        sql.sqlite3_exec(db, col[1], nullptr, nullptr, nullptr);
                    if (probe) sql.sqlite3_finalize(probe);
                }
            }
            sql.sqlite3_exec(db, queue_persistence::queue_position_index_sql(),
                             nullptr, nullptr, nullptr);
            {
                // Crash recovery and legacy position repair (Python
                // detach_completed_jobs + _detach_completed_members and
                // _queue_members). Probe read-only first: an ordinary launch
                // must not take the write lock or rewrite canonical rows.
                auto any_row = [&](const char* query) {
                    sqlite3_stmt* st = nullptr;
                    bool found = false;
                    if (sql.sqlite3_prepare_v2(db, query, -1, &st, nullptr) == SQLITE_OK)
                        found = sql.sqlite3_step(st) == SQLITE_ROW;
                    if (st) sql.sqlite3_finalize(st);
                    return found;
                };
                // Completed members of sync queues keep their membership for
                // periodic rechecks (Python detach_completed_jobs excludes
                // sync queues); everything else detaches as before.
                bool repair = any_row(
                    "SELECT 1 FROM native_jobs WHERE status='completed' AND "
                    "(queue!='' OR queue_position IS NOT NULL OR "
                    "resume_override!=0) AND NOT EXISTS (SELECT 1 FROM "
                    "native_queues q WHERE q.name=native_jobs.queue AND "
                    "q.kind='sync') LIMIT 1") ||
                    any_row("SELECT 1 FROM native_jobs WHERE queue!='' AND "
                            "status!='completed' AND queue_position IS NULL LIMIT 1");
                if (!repair) {
                    std::vector<std::wstring> names;
                    sqlite3_stmt* st = nullptr;
                    if (sql.sqlite3_prepare_v2(db,
                            "SELECT DISTINCT queue FROM native_jobs "
                            "WHERE queue!='' AND status!='completed'",
                            -1, &st, nullptr) == SQLITE_OK) {
                        while (sql.sqlite3_step(st) == SQLITE_ROW)
                            names.push_back(wide(text(st, 0)));
                    }
                    if (st) sql.sqlite3_finalize(st);
                    for (const auto& name : names)
                        if (!queue_positions_canonical(name)) { repair = true; break; }
                }
                // One idempotent transaction. Every write is conditional and
                // re-checked inside it, so concurrent processes cannot
                // duplicate positions. Any failure rolls back; a busy peer
                // skips repair here and the next open retries.
                if (repair && sql.sqlite3_exec(db, "BEGIN IMMEDIATE", nullptr,
                                              nullptr, nullptr) == SQLITE_OK) {
                    bool ok = sql.sqlite3_exec(db,
                        "UPDATE native_jobs SET queue='',queue_position=NULL,"
                        "resume_override=0 WHERE status='completed' AND "
                        "(queue!='' OR queue_position IS NOT NULL OR "
                        "resume_override!=0) AND NOT EXISTS (SELECT 1 FROM "
                        "native_queues q WHERE q.name=native_jobs.queue AND "
                        "q.kind='sync')", nullptr, nullptr, nullptr) == SQLITE_OK;
                    if (ok) ok = backfill_null_queue_positions();
                    if (ok) ok = normalize_all_queue_positions();
                    if (ok) ok = sql.sqlite3_exec(db, "COMMIT", nullptr,
                                                 nullptr, nullptr) == SQLITE_OK;
                    if (!ok) {
                        // Never continue schema writes on a connection whose
                        // transaction could not be resolved.
                        if (sql.sqlite3_exec(db, "ROLLBACK", nullptr, nullptr,
                                             nullptr) != SQLITE_OK)
                            return;
                    }
                }
            }
            sql.sqlite3_exec(db,
                "CREATE UNIQUE INDEX IF NOT EXISTS native_capture_id "
                "ON native_jobs(capture_id) WHERE capture_id!='';",
                nullptr, nullptr, nullptr);
        }
    }
    ~Store() { if (db) sql.sqlite3_close(db); }
    bool valid() const { return db != nullptr; }
    bool exec(const char* statement) {
        return db && sql.sqlite3_exec(db, statement, nullptr, nullptr, nullptr) == SQLITE_OK;
    }
    bool recover_interrupted() {
        return exec("UPDATE native_jobs SET status='paused' WHERE status='downloading'");
    }
    std::wstring setting(const char* key) {
        if (!db) return L"";
        sqlite3_stmt* st = nullptr;
        if (sql.sqlite3_prepare_v2(db,
                "SELECT value FROM native_settings WHERE key=?", -1,
                &st, nullptr) != SQLITE_OK) return L"";
        bind_text_value(st, 1, key);
        std::wstring value = sql.sqlite3_step(st) == SQLITE_ROW
            ? wide(text(st, 0)) : L"";
        sql.sqlite3_finalize(st);
        return value;
    }
    bool set_setting(const char* key, const std::wstring& value) {
        if (!db) return false;
        sqlite3_stmt* st = nullptr;
        if (sql.sqlite3_prepare_v2(db,
                "INSERT OR REPLACE INTO native_settings(key,value) VALUES(?,?)",
                -1, &st, nullptr) != SQLITE_OK) return false;
        bind_text_value(st, 1, key);
        bind_text_value(st, 2, utf8(value));
        bool ok = sql.sqlite3_step(st) == SQLITE_DONE;
        sql.sqlite3_finalize(st);
        return ok;
    }
    // Learned host facts: hostnames and small counters only, never URLs.
    host_profile::Facts host_profile_for(const std::wstring& host) {
        host_profile::Facts facts;
        if (!db || host.empty()) return facts;
        sqlite3_stmt* st = nullptr;
        if (sql.sqlite3_prepare_v2(db,
                "SELECT facts,updated_at FROM native_host_profiles WHERE host=?",
                -1, &st, nullptr) != SQLITE_OK) return facts;
        bind_text_value(st, 1, utf8(host));
        if (sql.sqlite3_step(st) == SQLITE_ROW) {
            host_profile::parse(std::string(text(st, 0)), facts);
            facts.updated_ms = sql.sqlite3_column_int64(st, 1);
        }
        sql.sqlite3_finalize(st);
        return facts;
    }
    bool save_host_profile(const std::wstring& host,
                           const host_profile::Facts& facts) {
        if (!db || host.empty()) return false;
        sqlite3_stmt* st = nullptr;
        if (sql.sqlite3_prepare_v2(db,
                "INSERT OR REPLACE INTO native_host_profiles(host,facts,updated_at)"
                " VALUES(?,?,?)", -1, &st, nullptr) != SQLITE_OK) return false;
        bind_text_value(st, 1, utf8(host));
        bind_text_value(st, 2, host_profile::serialize(facts));
        sql.sqlite3_bind_int64(st, 3, facts.updated_ms);
        const bool ok = sql.sqlite3_step(st) == SQLITE_DONE;
        sql.sqlite3_finalize(st);
        return ok;
    }
    bool clear_host_profiles() {
        return exec("DELETE FROM native_host_profiles");
    }
    // TTL + row cap keep the table small; entries hold no request detail.
    bool prune_host_profiles(long long now_ms, long long ttl_ms, int cap) {
        if (!db) return false;
        sqlite3_stmt* st = nullptr;
        if (sql.sqlite3_prepare_v2(db,
                "DELETE FROM native_host_profiles WHERE updated_at<=?",
                -1, &st, nullptr) != SQLITE_OK) return false;
        sql.sqlite3_bind_int64(st, 1, now_ms - ttl_ms);
        bool ok = sql.sqlite3_step(st) == SQLITE_DONE;
        sql.sqlite3_finalize(st);
        const std::string keep = "DELETE FROM native_host_profiles WHERE host NOT IN ("
            "SELECT host FROM native_host_profiles ORDER BY updated_at DESC LIMIT " +
            std::to_string(std::max(0, cap)) + ")";
        return ok && exec(keep.c_str());
    }
    bool set_speed_limit(long long id, double bytes_per_second) {
        if (!db) return false;
        sqlite3_stmt* st = nullptr;
        if (sql.sqlite3_prepare_v2(db,
                "UPDATE native_jobs SET speed_limit=? WHERE id=?", -1,
                &st, nullptr) != SQLITE_OK) return false;
        sql.sqlite3_bind_double(st, 1, bytes_per_second);
        sql.sqlite3_bind_int64(st, 2, id);
        bool ok = sql.sqlite3_step(st) == SQLITE_DONE;
        sql.sqlite3_finalize(st);
        return ok;
    }
    enum class UrlSource { local_edit, browser };
    bool update_url(long long id, const std::wstring& url,
                    const std::wstring& headers, UrlSource source) {
        if (!db) return false;
        sqlite3_stmt* st = nullptr;
        // A browser replacement is a new untrusted input, even if the
        // previous URL was entered manually. Commit both changes together.
        if (sql.sqlite3_prepare_v2(db, source == UrlSource::browser
                ? "UPDATE native_jobs SET url=?,headers=?,origin='captured' WHERE id=?"
                : "UPDATE native_jobs SET url=?,headers=? WHERE id=?", -1,
                &st, nullptr) != SQLITE_OK) return false;
        bind_text_value(st, 1, utf8(url));
        bind_text_value(st, 2, utf8(headers));
        sql.sqlite3_bind_int64(st, 3, id);
        bool ok = sql.sqlite3_step(st) == SQLITE_DONE;
        sql.sqlite3_finalize(st);
        return ok;
    }
    bool replace_refreshed_url(long long id, const std::wstring& url,
                               bool restart) {
        if (!db || !exec("BEGIN IMMEDIATE")) return false;
        sqlite3_stmt* st = nullptr;
        bool ok = true;
        if (restart) {
            ok = sql.sqlite3_prepare_v2(db,
                "DELETE FROM native_segments WHERE job_id=?", -1, &st, nullptr) == SQLITE_OK;
            if (ok) {
                sql.sqlite3_bind_int64(st, 1, id);
                ok = sql.sqlite3_step(st) == SQLITE_DONE;
            }
            if (st) sql.sqlite3_finalize(st);
            st = nullptr;
        }
        if (ok) ok = sql.sqlite3_prepare_v2(db,
            restart
                ? "UPDATE native_jobs SET url=?,done=0,size=0,validator='' WHERE id=?"
                : "UPDATE native_jobs SET url=? WHERE id=?",
            -1, &st, nullptr) == SQLITE_OK;
        if (ok) {
            bind_text_value(st, 1, utf8(url));
            sql.sqlite3_bind_int64(st, 2, id);
            ok = sql.sqlite3_step(st) == SQLITE_DONE;
        }
        if (st) sql.sqlite3_finalize(st);
        if (!ok || !exec("COMMIT")) {
            exec("ROLLBACK");
            return false;
        }
        return true;
    }
    // Interactive Refresh Address acceptance: update the EXISTING job and
    // retire the capture row in one transaction.  Any failure rolls back, so
    // the old URL, segments, done/size/validator and capture row all survive
    // together (the caller never reports failure after destroying a partial).
    bool accept_refreshed_capture(long long task_id, long long capture_id,
                                  const std::wstring& url,
                                  const std::wstring& headers) {
        if (!db || task_id == capture_id || !exec("BEGIN IMMEDIATE"))
            return false;
        bool ok = true;
        sqlite3_stmt* st = nullptr;
        ok = sql.sqlite3_prepare_v2(db,
            "UPDATE native_jobs SET url=?1,headers=?2,origin='captured',"
            "done=0,size=0,validator='',status='queued',retry_count=0,"
            "next_retry_at=0,resume_override=1,error_message='',error_code='' "
            "WHERE id=?3 AND status IN ('paused','error','canceled','queued')",
            -1, &st, nullptr) == SQLITE_OK;
        if (ok) {
            bind_text_value(st, 1, utf8(url));
            bind_text_value(st, 2, utf8(headers));
            sql.sqlite3_bind_int64(st, 3, task_id);
            ok = sql.sqlite3_step(st) == SQLITE_DONE &&
                 sql.sqlite3_changes(db) == 1;
        }
        if (st) sql.sqlite3_finalize(st);
        if (ok) ok = exec(("DELETE FROM native_segments WHERE job_id=" +
                          std::to_string(task_id)).c_str());
        if (ok) ok = exec(("DELETE FROM native_segments WHERE job_id=" +
                          std::to_string(capture_id)).c_str());
        if (ok) {
            st = nullptr;
            ok = sql.sqlite3_prepare_v2(db,
                "DELETE FROM native_jobs WHERE id=?", -1, &st, nullptr) ==
                SQLITE_OK;
            if (ok) {
                sql.sqlite3_bind_int64(st, 1, capture_id);
                ok = sql.sqlite3_step(st) == SQLITE_DONE &&
                     sql.sqlite3_changes(db) == 1;
            }
            if (st) sql.sqlite3_finalize(st);
        }
        if (!ok || !exec("COMMIT")) {
            exec("ROLLBACK");
            return false;
        }
        return true;
    }
    // Adopt a capture into an existing job while KEEPING its progress
    // identity (done/size/validator/segments/partial_path).  Used when the
    // refreshed link serves the same bytes under another name.
    bool adopt_refreshed_capture(long long task_id, long long capture_id,
                                 const std::wstring& url,
                                 const std::wstring& headers,
                                 const std::wstring& capture_identity,
                                 const std::wstring& source_url,
                                 bool rename, const std::wstring& filename,
                                 const std::wstring& path) {
        if (!db || task_id == capture_id || !exec("BEGIN IMMEDIATE"))
            return false;
        // The capture-id index is unique: release the capture's identity
        // before the adopting job takes it, all inside this transaction.
        if (!exec(("UPDATE native_jobs SET capture_id='', path=path || "
                   "'.refresh-capture-" + std::to_string(capture_id) +
                   "' WHERE id=" + std::to_string(capture_id)).c_str())) {
            exec("ROLLBACK");
            return false;
        }
        sqlite3_stmt* st = nullptr;
        bool ok = sql.sqlite3_prepare_v2(db,
            "UPDATE native_jobs SET url=?1,headers=?2,origin='captured',"
            "capture_id=CASE WHEN ?4!='' THEN ?4 ELSE capture_id END,"
            "filename=CASE WHEN ?5 THEN ?6 ELSE filename END,"
            "path=CASE WHEN ?5 THEN ?7 ELSE path END,"
            "source_url=CASE WHEN ?8!='' THEN ?8 ELSE source_url END,"
            "status='queued',resume_override=1,retry_count=0,next_retry_at=0,"
            "error_message='',error_code='' "
            "WHERE id=?3 AND status IN ('paused','error','canceled','queued')",
            -1, &st, nullptr) == SQLITE_OK;
        if (ok) {
            bind_text_value(st, 1, utf8(url));
            bind_text_value(st, 2, utf8(headers));
            sql.sqlite3_bind_int64(st, 3, task_id);
            bind_text_value(st, 4, utf8(capture_identity));
            sql.sqlite3_bind_int64(st, 5, rename ? 1 : 0);
            bind_text_value(st, 6, utf8(filename));
            bind_text_value(st, 7, utf8(path));
            bind_text_value(st, 8, utf8(source_url));
            ok = sql.sqlite3_step(st) == SQLITE_DONE &&
                 sql.sqlite3_changes(db) == 1;
        }
        if (st) sql.sqlite3_finalize(st);
        if (ok) ok = exec(("DELETE FROM native_segments WHERE job_id=" +
                          std::to_string(capture_id)).c_str());
        if (ok) ok = exec(("DELETE FROM native_jobs WHERE id=" +
                          std::to_string(capture_id)).c_str());
        if (ok) ok = move_capture_evidence(task_id, capture_id);
        if (!ok || !exec("COMMIT")) {
            exec("ROLLBACK");
            return false;
        }
        return true;
    }
    // Copy the capture's origin evidence to the adopting job and drop the
    // old hint/evidence.  CDN-host cookies stay with a hint, never the job.
    bool move_capture_evidence(long long task_id, long long capture_id) {
        if (!db) return false;
        const std::string task_origin = capture_parity::origin_headers_key(task_id);
        const std::string task_cookies = capture_parity::origin_cookies_key(task_id);
        const std::string cap_origin = capture_parity::origin_headers_key(capture_id);
        const std::string cap_cookies = capture_parity::origin_cookies_key(capture_id);
        const std::string task_hint = capture_parity::signed_hint_key(task_id);
        const std::string task_hint_time = capture_parity::signed_hint_time_key(task_id);
        const std::string cap_hint = capture_parity::signed_hint_key(capture_id);
        const std::string cap_hint_time = capture_parity::signed_hint_time_key(capture_id);
        auto key_list = [](const std::vector<std::string>& keys) {
            std::string out;
            for (const auto& key : keys) {
                if (!out.empty()) out += ",";
                out += "'" + key + "'";
            }
            return out;
        };
        if (!exec(("DELETE FROM native_settings WHERE key IN (" +
                   key_list({task_origin, task_cookies, task_hint,
                             task_hint_time}) + ")").c_str()))
            return false;
        if (!exec(("INSERT OR REPLACE INTO native_settings(key,value) "
                   "SELECT '" + task_origin + "',value FROM native_settings "
                   "WHERE key='" + cap_origin + "'").c_str()))
            return false;
        if (!exec(("INSERT OR REPLACE INTO native_settings(key,value) "
                   "SELECT '" + task_cookies + "',value FROM native_settings "
                   "WHERE key='" + cap_cookies + "'").c_str()))
            return false;
        return exec(("DELETE FROM native_settings WHERE key IN (" +
                     key_list({cap_origin, cap_cookies, cap_hint,
                               cap_hint_time}) + ")").c_str());
    }
    // Swap a capture in as a NEW job at the old job's final path.  The old row
    // is moved to a tombstone path in the same transaction, so the unique path
    // index stays valid and a failure leaves everything untouched.  The caller
    // deletes the old partial and row afterwards (journaled).
    long long swap_in_replacement(long long old_id, Row replacement,
                                  long long capture_id,
                                  const std::wstring& capture_identity,
                                  const std::wstring& source_url) {
        if (!db || old_id == capture_id || !exec("BEGIN IMMEDIATE")) return 0;
        Row old = find(old_id);
        if (old.id != old_id || old.status == L"downloading" ||
            old.path.empty()) {
            exec("ROLLBACK");
            return 0;
        }
        sqlite3_stmt* st = nullptr;
        bool ok = sql.sqlite3_prepare_v2(db,
            "UPDATE native_jobs SET path=?1 WHERE id=?2", -1, &st,
            nullptr) == SQLITE_OK;
        if (ok) {
            bind_text_value(st, 1, utf8(old.path + L".refresh-old-" +
                                        std::to_wstring(old_id)));
            sql.sqlite3_bind_int64(st, 2, old_id);
            ok = sql.sqlite3_step(st) == SQLITE_DONE &&
                 sql.sqlite3_changes(db) == 1;
        }
        if (st) sql.sqlite3_finalize(st);
        if (!exec(("UPDATE native_jobs SET capture_id='', path=path || "
                   "'.refresh-capture-" + std::to_string(capture_id) +
                   "' WHERE id=" + std::to_string(capture_id)).c_str())) {
            exec("ROLLBACK");
            return 0;
        }
        long long new_id = ok ? add(replacement) : 0;
        if (new_id) {
            st = nullptr;
            ok = sql.sqlite3_prepare_v2(db,
                "UPDATE native_jobs SET capture_id=?1,origin='captured',"
                "source_url=CASE WHEN ?2!='' THEN ?2 ELSE source_url END "
                "WHERE id=?3", -1, &st, nullptr) == SQLITE_OK;
            if (ok) {
                bind_text_value(st, 1, utf8(capture_identity));
                bind_text_value(st, 2, utf8(source_url));
                sql.sqlite3_bind_int64(st, 3, new_id);
                ok = sql.sqlite3_step(st) == SQLITE_DONE;
            }
            if (st) sql.sqlite3_finalize(st);
        }
        if (ok && new_id) ok = move_capture_evidence(new_id, capture_id);
        if (ok && new_id)
            ok = exec(("DELETE FROM native_segments WHERE job_id=" +
                       std::to_string(capture_id)).c_str());
        if (ok && new_id)
            ok = exec(("DELETE FROM native_jobs WHERE id=" +
                       std::to_string(capture_id)).c_str());
        // The journal's new id commits with the replacement row itself: a
        // crash can never leave a committed replacement that startup would
        // drop as "never created".
        if (ok && new_id) {
            std::string journal =
                "INSERT OR REPLACE INTO native_settings(key,value) VALUES('";
            journal += refresh_swap::kOldKey;
            journal += "','" + std::to_string(old_id) + "'),('";
            journal += refresh_swap::kNewKey;
            journal += "','" + std::to_string(new_id) + "'),('";
            journal += refresh_swap::kPhaseKey;
            journal += "','1')";
            ok = exec(journal.c_str());
        }
        if (!ok || !new_id || !exec("COMMIT")) {
            exec("ROLLBACK");
            return 0;
        }
        return new_id;
    }
    struct QueueInfo {
        std::wstring name;
        int max_active = 3;
        int max_retries = 0;
        bool running = true;
        std::wstring schedule;
        bool enabled = true;
        bool manual_stopped = false;
        long long schedule_last_fired_key = 0;
        bool schedule_auto_running = false;
    };
    std::vector<QueueInfo> queues() {
        std::vector<QueueInfo> result;
        if (!db) return result;
        sqlite3_stmt* st = nullptr;
        if (sql.sqlite3_prepare_v2(db,
                "SELECT name,max_active,running,max_retries,schedule_json,"
                "enabled,manual_stopped,schedule_last_fired_key,"
                "schedule_auto_running FROM native_queues ORDER BY name",
                -1, &st, nullptr) != SQLITE_OK) return result;
        while (sql.sqlite3_step(st) == SQLITE_ROW) {
            QueueInfo info;
            info.name = wide(text(st, 0));
            info.max_active = int(sql.sqlite3_column_int64(st, 1));
            info.running = sql.sqlite3_column_int64(st, 2) != 0;
            info.max_retries = int(sql.sqlite3_column_int64(st, 3));
            info.schedule = wide(text(st, 4));
            info.enabled = sql.sqlite3_column_int64(st, 5) != 0;
            info.manual_stopped = sql.sqlite3_column_int64(st, 6) != 0;
            info.schedule_last_fired_key = sql.sqlite3_column_int64(st, 7);
            info.schedule_auto_running = sql.sqlite3_column_int64(st, 8) != 0;
            result.push_back(std::move(info));
        }
        sql.sqlite3_finalize(st);
        return result;
    }
    bool save_queue(const std::wstring& name, int max_active, bool running,
                    int max_retries = -1, int manual_stopped = -1) {
        if (!db || name.empty()) return false;
        bool ok = false;
        if (max_retries < 0) {
            // Insert first so a new queue exists, then update it. UPDATE alone
            // succeeds with zero changes when the row is missing.
            sqlite3_stmt* insert = nullptr;
            if (sql.sqlite3_prepare_v2(db,
                    "INSERT OR IGNORE INTO native_queues(name,max_active,running) "
                    "VALUES(?,?,?)", -1, &insert, nullptr) == SQLITE_OK) {
                bind_text_value(insert, 1, utf8(name));
                sql.sqlite3_bind_int64(insert, 2, std::clamp(max_active, 1, 16));
                sql.sqlite3_bind_int64(insert, 3, running ? 1 : 0);
                ok = sql.sqlite3_step(insert) == SQLITE_DONE;
                sql.sqlite3_finalize(insert);
            }
            if (!ok) return false;
            sqlite3_stmt* st = nullptr;
            if (sql.sqlite3_prepare_v2(db,
                    "UPDATE native_queues SET max_active=?1,running=?2,"
                    "manual_stopped=CASE WHEN ?4<0 THEN manual_stopped ELSE ?4 END "
                    "WHERE name=?3",
                    -1, &st, nullptr) != SQLITE_OK) return false;
            sql.sqlite3_bind_int64(st, 1, std::clamp(max_active, 1, 16));
            sql.sqlite3_bind_int64(st, 2, running ? 1 : 0);
            bind_text_value(st, 3, utf8(name));
            sql.sqlite3_bind_int64(st, 4, manual_stopped);
            ok = sql.sqlite3_step(st) == SQLITE_DONE;
            sql.sqlite3_finalize(st);
            return ok;
        }
        // Preserve schedule/fire/manual state: INSERT OR REPLACE would reset
        // those columns to defaults even though only retries are changing.
        std::wstring schedule = L"{}";
        std::wstring kind = L"download";
        long long enabled = 1, old_manual = 0, last_fired = 0, auto_running = 0;
        {
            sqlite3_stmt* read = nullptr;
            if (sql.sqlite3_prepare_v2(db,
                    "SELECT schedule_json,enabled,manual_stopped,"
                    "schedule_last_fired_key,schedule_auto_running,kind "
                    "FROM native_queues WHERE name=?",
                    -1, &read, nullptr) == SQLITE_OK) {
                bind_text_value(read, 1, utf8(name));
                if (sql.sqlite3_step(read) == SQLITE_ROW) {
                    schedule = wide(text(read, 0));
                    enabled = sql.sqlite3_column_int64(read, 1);
                    old_manual = sql.sqlite3_column_int64(read, 2);
                    last_fired = sql.sqlite3_column_int64(read, 3);
                    auto_running = sql.sqlite3_column_int64(read, 4);
                    kind = wide(text(read, 5));
                }
                sql.sqlite3_finalize(read);
            }
        }
        long long manual = manual_stopped >= 0 ? manual_stopped : old_manual;
        sqlite3_stmt* st = nullptr;
        if (sql.sqlite3_prepare_v2(db,
                "INSERT OR REPLACE INTO native_queues"
                "(name,max_active,running,max_retries,schedule_json,enabled,"
                "manual_stopped,schedule_last_fired_key,schedule_auto_running,"
                "kind) VALUES(?,?,?,?,?,?,?,?,?,?)", -1, &st, nullptr) != SQLITE_OK) return false;
        bind_text_value(st, 1, utf8(name));
        sql.sqlite3_bind_int64(st, 2, std::clamp(max_active, 1, 16));
        sql.sqlite3_bind_int64(st, 3, running ? 1 : 0);
        sql.sqlite3_bind_int64(st, 4, ui_windows::clamp_queue_retries(max_retries));
        bind_text_value(st, 5, utf8(schedule));
        sql.sqlite3_bind_int64(st, 6, enabled);
        sql.sqlite3_bind_int64(st, 7, manual);
        sql.sqlite3_bind_int64(st, 8, last_fired);
        sql.sqlite3_bind_int64(st, 9, auto_running);
        bind_text_value(st, 10, utf8(kind));
        ok = sql.sqlite3_step(st) == SQLITE_DONE;
        sql.sqlite3_finalize(st);
        return ok;
    }
    bool set_queue_schedule(const std::wstring& name, const std::wstring& schedule) {
        if (!db || name.empty()) return false;
        sqlite3_stmt* insert = nullptr;
        if (sql.sqlite3_prepare_v2(db,
                "INSERT OR IGNORE INTO native_queues(name,max_active,running) "
                "VALUES(?,3,1)", -1, &insert, nullptr) != SQLITE_OK) return false;
        bind_text_value(insert, 1, utf8(name));
        sql.sqlite3_step(insert);
        sql.sqlite3_finalize(insert);
        sqlite3_stmt* st = nullptr;
        if (sql.sqlite3_prepare_v2(db,
                "UPDATE native_queues SET schedule_json=? WHERE name=?", -1,
                &st, nullptr) != SQLITE_OK) return false;
        bind_text_value(st, 1, utf8(schedule));
        bind_text_value(st, 2, utf8(name));
        bool ok = sql.sqlite3_step(st) == SQLITE_DONE;
        sql.sqlite3_finalize(st);
        return ok;
    }
    // S6 queue kind (Python set_queue_kind): 'sync' opts the queue into
    // periodic rechecks; anything else is an ordinary download queue.
    bool queue_is_sync(const std::wstring& name) {
        if (!db || name.empty()) return false;
        sqlite3_stmt* st = nullptr;
        if (sql.sqlite3_prepare_v2(db,
                "SELECT kind FROM native_queues WHERE name=?", -1, &st,
                nullptr) != SQLITE_OK) return false;
        bind_text_value(st, 1, utf8(name));
        bool sync = sql.sqlite3_step(st) == SQLITE_ROW &&
                    sync_parity::is_sync_kind(text(st, 0));
        sql.sqlite3_finalize(st);
        return sync;
    }
    bool set_queue_sync(const std::wstring& name, bool sync) {
        if (!db || name.empty()) return false;
        sqlite3_stmt* insert = nullptr;
        if (sql.sqlite3_prepare_v2(db,
                "INSERT OR IGNORE INTO native_queues(name,max_active,running) "
                "VALUES(?,3,1)", -1, &insert, nullptr) != SQLITE_OK) return false;
        bind_text_value(insert, 1, utf8(name));
        sql.sqlite3_step(insert);
        sql.sqlite3_finalize(insert);
        sqlite3_stmt* st = nullptr;
        if (sql.sqlite3_prepare_v2(db,
                "UPDATE native_queues SET kind=? WHERE name=?", -1, &st,
                nullptr) != SQLITE_OK) return false;
        bind_text_value(st, 1, sync ? sync_parity::kind_sync()
                                    : sync_parity::kind_download());
        bind_text_value(st, 2, utf8(name));
        bool ok = sql.sqlite3_step(st) == SQLITE_DONE;
        sql.sqlite3_finalize(st);
        return ok;
    }
    int queue_sync_interval(const std::wstring& name) {
        if (!db || name.empty()) return sync_parity::kDefaultInterval;
        sqlite3_stmt* st = nullptr;
        if (sql.sqlite3_prepare_v2(db,
                "SELECT schedule_json FROM native_queues WHERE name=?", -1,
                &st, nullptr) != SQLITE_OK)
            return sync_parity::kDefaultInterval;
        bind_text_value(st, 1, utf8(name));
        std::string json;
        if (sql.sqlite3_step(st) == SQLITE_ROW) json = text(st, 0);
        sql.sqlite3_finalize(st);
        Json schedule;
        if (json.empty() || !JsonParser(json).parse(schedule) ||
            schedule.type != Json::Type::object)
            return sync_parity::kDefaultInterval;
        const Json* interval = schedule.get("sync_interval");
        if (!interval || (interval->type != Json::Type::number &&
                          interval->type != Json::Type::string))
            return sync_parity::kDefaultInterval;
        return sync_parity::clamp_interval(
            std::strtod(interval->text.c_str(), nullptr));
    }
    // Transactional schedule-fire claim: persist running/auto/fire-key and
    // move paused members to queued in one commit, re-checked under the
    // write lock so a consumed key or manual stop can never be overridden.
    bool apply_schedule_start(const std::wstring& name, long long fire_key) {
        if (!db || !exec("BEGIN IMMEDIATE")) return false;
        long long manual = 0, fired = 0;
        bool found = false;
        sqlite3_stmt* read = nullptr;
        if (sql.sqlite3_prepare_v2(db,
                "SELECT manual_stopped,schedule_last_fired_key "
                "FROM native_queues WHERE name=?", -1, &read, nullptr) == SQLITE_OK) {
            bind_text_value(read, 1, utf8(name));
            if (sql.sqlite3_step(read) == SQLITE_ROW) {
                found = true;
                manual = sql.sqlite3_column_int64(read, 0);
                fired = sql.sqlite3_column_int64(read, 1);
            }
        }
        if (read) sql.sqlite3_finalize(read);
        // fire_key 0 is the one-shot start_on_startup claim: it carries no
        // window key, so there is nothing to compare against the persisted
        // key (same guard as apply_schedule_plan's in-memory check).
        if (!found || manual ||
            (fire_key > 0 && fired == fire_key)) {
            exec("ROLLBACK");
            return false;
        }
        sqlite3_stmt* st = nullptr;
        bool ok = sql.sqlite3_prepare_v2(db,
            "UPDATE native_queues SET running=1,schedule_auto_running=1,"
            "manual_stopped=0,schedule_last_fired_key=? WHERE name=?",
            -1, &st, nullptr) == SQLITE_OK;
        if (ok) {
            sql.sqlite3_bind_int64(st, 1, fire_key);
            bind_text_value(st, 2, utf8(name));
            ok = sql.sqlite3_step(st) == SQLITE_DONE;
        }
        if (st) sql.sqlite3_finalize(st);
        if (ok) {
            sqlite3_stmt* st = nullptr;
            ok = sql.sqlite3_prepare_v2(db,
                "UPDATE native_jobs SET status='queued' "
                "WHERE queue=? AND status='paused'", -1, &st, nullptr) == SQLITE_OK;
            if (ok) {
                bind_text_value(st, 1, utf8(name));
                ok = sql.sqlite3_step(st) == SQLITE_DONE;
            }
            if (st) sql.sqlite3_finalize(st);
        }
        if (!ok || !exec("COMMIT")) { exec("ROLLBACK"); return false; }
        return true;
    }
    // Transactional schedule stop: only an auto-running queue stops; active
    // members are reported for the caller to signal (workers persist paused).
    bool apply_schedule_stop(const std::wstring& name,
                             std::vector<long long>& pause_ids) {
        if (!db || !exec("BEGIN IMMEDIATE")) return false;
        long long auto_running = 0;
        bool found = false;
        sqlite3_stmt* read = nullptr;
        if (sql.sqlite3_prepare_v2(db,
                "SELECT schedule_auto_running FROM native_queues WHERE name=?",
                -1, &read, nullptr) == SQLITE_OK) {
            bind_text_value(read, 1, utf8(name));
            if (sql.sqlite3_step(read) == SQLITE_ROW) {
                found = true;
                auto_running = sql.sqlite3_column_int64(read, 0);
            }
        }
        if (read) sql.sqlite3_finalize(read);
        if (!found || !auto_running) { exec("ROLLBACK"); return false; }
        pause_ids.clear();
        sqlite3_stmt* sel = nullptr;
        if (sql.sqlite3_prepare_v2(db,
                "SELECT id FROM native_jobs WHERE queue=? "
                "AND status IN ('downloading','probing')",
                -1, &sel, nullptr) == SQLITE_OK) {
            bind_text_value(sel, 1, utf8(name));
            while (sql.sqlite3_step(sel) == SQLITE_ROW)
                pause_ids.push_back(sql.sqlite3_column_int64(sel, 0));
        }
        if (sel) sql.sqlite3_finalize(sel);
        bool ok = true;
        sqlite3_stmt* st = nullptr;
        ok = sql.sqlite3_prepare_v2(db,
            "UPDATE native_queues SET running=0,schedule_auto_running=0 WHERE name=?",
            -1, &st, nullptr) == SQLITE_OK;
        if (ok) {
            bind_text_value(st, 1, utf8(name));
            ok = sql.sqlite3_step(st) == SQLITE_DONE;
        }
        if (st) sql.sqlite3_finalize(st);
        if (ok) {
            st = nullptr;
            ok = sql.sqlite3_prepare_v2(db,
                "UPDATE native_jobs SET status='paused',resume_override=0 "
                "WHERE queue=? AND status='queued'", -1, &st, nullptr) == SQLITE_OK;
            if (ok) {
                bind_text_value(st, 1, utf8(name));
                ok = sql.sqlite3_step(st) == SQLITE_DONE;
            }
            if (st) sql.sqlite3_finalize(st);
        }
        if (!ok || !exec("COMMIT")) { exec("ROLLBACK"); pause_ids.clear(); return false; }
        return true;
    }
    // Manual queue start/stop in one transaction: explicit Start clears
    // manual-stop and auto-running flags and queues paused members; explicit
    // Stop sets manual-stop, parks queued members, and reports active ids
    // for the caller to signal.
    bool apply_manual_queue_state(const std::wstring& name, bool running,
                                  std::vector<long long>& pause_ids) {
        pause_ids.clear();
        if (!db || !exec("BEGIN IMMEDIATE")) return false;
        if (!running) {
            sqlite3_stmt* sel = nullptr;
            if (sql.sqlite3_prepare_v2(db,
                    "SELECT id FROM native_jobs WHERE queue=? "
                    "AND status IN ('downloading','probing')",
                    -1, &sel, nullptr) == SQLITE_OK) {
                bind_text_value(sel, 1, utf8(name));
                while (sql.sqlite3_step(sel) == SQLITE_ROW)
                    pause_ids.push_back(sql.sqlite3_column_int64(sel, 0));
            }
            if (sel) sql.sqlite3_finalize(sel);
        }
        bool ok = true;
        sqlite3_stmt* st = nullptr;
        ok = sql.sqlite3_prepare_v2(db,
            "UPDATE native_queues SET running=?1,manual_stopped=?2,"
            "schedule_auto_running=0 WHERE name=?3",
            -1, &st, nullptr) == SQLITE_OK;
        if (ok) {
            sql.sqlite3_bind_int64(st, 1, running ? 1 : 0);
            sql.sqlite3_bind_int64(st, 2, running ? 0 : 1);
            bind_text_value(st, 3, utf8(name));
            ok = sql.sqlite3_step(st) == SQLITE_DONE;
        }
        if (st) sql.sqlite3_finalize(st);
        if (ok) {
            st = nullptr;
            const char* job_sql = running
                ? "UPDATE native_jobs SET status='queued' WHERE queue=? AND status='paused'"
                : "UPDATE native_jobs SET status='paused',resume_override=0 "
                  "WHERE queue=? AND status='queued'";
            ok = sql.sqlite3_prepare_v2(db, job_sql, -1, &st, nullptr) == SQLITE_OK;
            if (ok) {
                bind_text_value(st, 1, utf8(name));
                ok = sql.sqlite3_step(st) == SQLITE_DONE;
            }
            if (st) sql.sqlite3_finalize(st);
        }
        if (!ok || !exec("COMMIT")) {
            exec("ROLLBACK");
            pause_ids.clear();
            return false;
        }
        return true;
    }
    bool record_retry(long long id, int count, double next_at) {
        if (!db) return false;
        sqlite3_stmt* st = nullptr;
        if (sql.sqlite3_prepare_v2(db,
                "UPDATE native_jobs SET status='queued',retry_count=?,next_retry_at=?,"
                "last_attempt_at=?,error_message='',error_code='' WHERE id=?",
                -1, &st, nullptr) != SQLITE_OK) return false;
        sql.sqlite3_bind_int64(st, 1, count);
        sql.sqlite3_bind_double(st, 2, next_at);
        sql.sqlite3_bind_double(st, 3, epoch_seconds());
        sql.sqlite3_bind_int64(st, 4, id);
        bool ok = sql.sqlite3_step(st) == SQLITE_DONE;
        sql.sqlite3_finalize(st);
        return ok;
    }
    void reset_retry(long long id) {
        std::string statement =
            "UPDATE native_jobs SET retry_count=0,next_retry_at=0,"
            "error_message='',error_code='' WHERE id=" +
            std::to_string(id);
        exec(statement.c_str());
    }
    // Path and filename must stay consistent: every caller hands in the
    // final file location (category routing, remux output), so the display
    // name is derived from it instead of keeping a stale original.
    bool update_path(long long id, const std::wstring& path) {
        if (!db) return false;
        const size_t slash = path.find_last_of(L"\\/");
        const std::wstring filename =
            slash == std::wstring::npos ? path : path.substr(slash + 1);
        sqlite3_stmt* st = nullptr;
        if (sql.sqlite3_prepare_v2(db,
                "UPDATE native_jobs SET path=?1,filename=?2 WHERE id=?3", -1,
                &st, nullptr) != SQLITE_OK) return false;
        bind_text_value(st, 1, utf8(path));
        bind_text_value(st, 2, utf8(filename));
        sql.sqlite3_bind_int64(st, 3, id);
        bool ok = sql.sqlite3_step(st) == SQLITE_DONE;
        sql.sqlite3_finalize(st);
        return ok;
    }
    // S10b: Explorer already moved a completed file during a drag; record the
    // adopted location in ONE guarded transaction. The row must still be the
    // same completed job at the original path, and only path+filename change:
    // status, queue, category, done/size, validators and timestamps are
    // preserved. The file itself is never moved or deleted here.
    bool adopt_moved_file(long long id, const std::wstring& source,
                          const std::wstring& destination) {
        if (!db || id <= 0 || source.empty() || destination.empty())
            return false;
        // Python adopt_moved_file refuses unless the source vanished and the
        // destination is the existing file; re-check so a stale pair can
        // never rewrite a row.
        const DWORD source_attributes = GetFileAttributesW(source.c_str());
        const DWORD destination_attributes =
            GetFileAttributesW(destination.c_str());
        if (source_attributes != INVALID_FILE_ATTRIBUTES ||
            destination_attributes == INVALID_FILE_ATTRIBUTES ||
            (destination_attributes & FILE_ATTRIBUTE_DIRECTORY))
            return false;
        const std::wstring filename = file_relocation::filename_of(destination);
        if (filename.empty()) return false;
        if (!exec("BEGIN IMMEDIATE")) return false;
        bool ok = false;
        std::wstring stored_path;
        sqlite3_stmt* st = nullptr;
        if (sql.sqlite3_prepare_v2(db,
                "SELECT status,path FROM native_jobs WHERE id=?", -1,
                &st, nullptr) == SQLITE_OK) {
            sql.sqlite3_bind_int64(st, 1, id);
            if (sql.sqlite3_step(st) == SQLITE_ROW) {
                stored_path = wide(text(st, 1));
                ok = wide(text(st, 0)) == L"completed" &&
                     file_relocation::same_path(stored_path, source);
            }
        }
        if (st) sql.sqlite3_finalize(st);
        st = nullptr;
        if (ok && sql.sqlite3_prepare_v2(db,
                "UPDATE native_jobs SET path=?1,filename=?2 "
                "WHERE id=?3 AND path=?4 AND status='completed'", -1,
                &st, nullptr) == SQLITE_OK) {
            bind_text_value(st, 1, utf8(destination));
            bind_text_value(st, 2, utf8(filename));
            sql.sqlite3_bind_int64(st, 3, id);
            bind_text_value(st, 4, utf8(stored_path));
            ok = sql.sqlite3_step(st) == SQLITE_DONE &&
                 sql.sqlite3_changes(db) == 1;
        } else {
            ok = false;
        }
        if (st) sql.sqlite3_finalize(st);
        if (!ok) {
            exec("ROLLBACK");
            return false;
        }
        if (!exec("COMMIT")) {
            exec("ROLLBACK");
            return false;
        }
        return true;
    }
    // Transfer preparation (Python DownloadTask.prepare) may adopt the
    // server's name and a probed total before the first byte. Both writes are
    // guarded on an untouched row: once any byte, validator or checkpoint
    // exists the partial file keeps its identity and its resume state.
    bool set_prepared_identity(long long id, const std::wstring& filename,
                               const std::wstring& path, long long size) {
        if (!db) return false;
        sqlite3_stmt* st = nullptr;
        if (sql.sqlite3_prepare_v2(db,
                "UPDATE native_jobs SET filename=?1,path=?2,"
                "size=CASE WHEN ?3>0 AND size=0 THEN ?3 ELSE size END "
                "WHERE id=?4 AND done=0 AND validator='' "
                "AND status!='completed'", -1,
                &st, nullptr) != SQLITE_OK) return false;
        bind_text_value(st, 1, utf8(filename));
        bind_text_value(st, 2, utf8(path));
        sql.sqlite3_bind_int64(st, 3, size > 0 ? size : 0);
        sql.sqlite3_bind_int64(st, 4, id);
        bool ok = sql.sqlite3_step(st) == SQLITE_DONE &&
                  sql.sqlite3_changes(db) == 1;
        sql.sqlite3_finalize(st);
        return ok;
    }
    bool set_known_size(long long id, long long size) {
        if (!db || size <= 0) return false;
        sqlite3_stmt* st = nullptr;
        if (sql.sqlite3_prepare_v2(db,
                "UPDATE native_jobs SET size=? WHERE id=? AND size=0 "
                "AND done=0 AND validator='' AND status!='completed'", -1,
                &st, nullptr) != SQLITE_OK)
            return false;
        sql.sqlite3_bind_int64(st, 1, size);
        sql.sqlite3_bind_int64(st, 2, id);
        bool ok = sql.sqlite3_step(st) == SQLITE_DONE &&
                  sql.sqlite3_changes(db) == 1;
        sql.sqlite3_finalize(st);
        return ok;
    }
    // S8 durable work-file identity. set_partial_path runs BEFORE the
    // partial file is created, so a crash never leaves bytes at a path the
    // job does not own.
    bool set_partial_path(long long id, const std::wstring& path) {
        if (!db) return false;
        sqlite3_stmt* st = nullptr;
        if (sql.sqlite3_prepare_v2(db,
                "UPDATE native_jobs SET partial_path=?1 WHERE id=?2", -1,
                &st, nullptr) != SQLITE_OK) return false;
        bind_text_value(st, 1, utf8(path));
        sql.sqlite3_bind_int64(st, 2, id);
        bool ok = sql.sqlite3_step(st) == SQLITE_DONE;
        sql.sqlite3_finalize(st);
        return ok;
    }
    bool partial_path_taken(long long id, const std::wstring& path) {
        if (!db || path.empty()) return false;
        sqlite3_stmt* st = nullptr;
        if (sql.sqlite3_prepare_v2(db,
                "SELECT 1 FROM native_jobs WHERE partial_path=?1 AND id!=?2 "
                "LIMIT 1", -1, &st, nullptr) != SQLITE_OK) return false;
        bind_text_value(st, 1, utf8(path));
        sql.sqlite3_bind_int64(st, 2, id);
        bool taken = sql.sqlite3_step(st) == SQLITE_ROW;
        sql.sqlite3_finalize(st);
        return taken;
    }
    bool set_last_modified(long long id, const std::wstring& value) {
        if (!db) return false;
        sqlite3_stmt* st = nullptr;
        if (sql.sqlite3_prepare_v2(db,
                "UPDATE native_jobs SET last_modified=?1 WHERE id=?2", -1,
                &st, nullptr) != SQLITE_OK) return false;
        bind_text_value(st, 1, utf8(value));
        sql.sqlite3_bind_int64(st, 2, id);
        bool ok = sql.sqlite3_step(st) == SQLITE_DONE;
        sql.sqlite3_finalize(st);
        return ok;
    }
    bool assign_queue(long long id, const std::wstring& name) {
        if (!db || name.empty()) return false;
        sqlite3_stmt* st = nullptr;
        if (sql.sqlite3_prepare_v2(db,
                "UPDATE native_jobs SET queue=?1,resume_override=0,"
                "queue_position=COALESCE((SELECT MAX(queue_position) "
                "FROM native_jobs WHERE queue=?1 AND status!='completed'),-1)+1 "
                "WHERE id=?2", -1,
                &st, nullptr) != SQLITE_OK) return false;
        bind_text_value(st, 1, utf8(name));
        sql.sqlite3_bind_int64(st, 2, id);
        bool ok = sql.sqlite3_step(st) == SQLITE_DONE;
        sql.sqlite3_finalize(st);
        return ok;
    }
    // Selective Start is a queue request, not an unrestricted worker launch:
    // claim only this job. A stopped queue remains stopped; the UI keeps a
    // one-job override until it can enter a free scheduler slot.
    bool request_start(long long id) {
        if (!db || !exec("BEGIN IMMEDIATE")) return false;
        Row row = find(id);
        if (row.id != id || (row.status != L"paused" &&
                              row.status != L"error" &&
                              row.status != L"awaiting" &&
                              row.status != L"canceled" &&
                              row.status != L"queued")) {
            exec("ROLLBACK");
            return false;
        }
        sqlite3_stmt* st = nullptr;
        bool ok = sql.sqlite3_prepare_v2(db,
            "UPDATE native_jobs SET status='queued',retry_count=0,"
            "next_retry_at=0,resume_override=1,error_message='',error_code='' "
            "WHERE id=? AND status IN ('paused','error','awaiting','canceled','queued')",
            -1, &st, nullptr) == SQLITE_OK;
        if (ok) {
            sql.sqlite3_bind_int64(st, 1, id);
            ok = sql.sqlite3_step(st) == SQLITE_DONE;
        }
        if (st) sql.sqlite3_finalize(st);
        if (!ok || !exec("COMMIT")) {
            exec("ROLLBACK");
            return false;
        }
        return true;
    }
    // Redownload starts the SAME job over: segment checkpoints, resume
    // identity and stale error/retry state are discarded and the job is
    // queued again.  The known size/filename are kept as identity so a
    // refreshed link can still be checked against the expected file.  The
    // caller owns the filesystem side (partial and old target file).
    bool restart_from_scratch(long long id) {
        if (!db || !exec("BEGIN IMMEDIATE")) return false;
        Row row = find(id);
        if (row.id != id || row.status == L"downloading") {
            exec("ROLLBACK");
            return false;
        }
        sqlite3_stmt* st = nullptr;
        bool ok = sql.sqlite3_prepare_v2(db,
            "UPDATE native_jobs SET status='queued',done=0,validator='',"
            "error_message='',error_code='',retry_count=0,next_retry_at=0,"
            "resume_override=1,partial_path='',started_at=0,"
            "last_attempt_at=0,prompt_kind='' "
            "WHERE id=? AND status!='downloading'", -1, &st, nullptr) == SQLITE_OK;
        if (ok) {
            sql.sqlite3_bind_int64(st, 1, id);
            ok = sql.sqlite3_step(st) == SQLITE_DONE &&
                 sql.sqlite3_changes(db) == 1;
        }
        if (st) sql.sqlite3_finalize(st);
        st = nullptr;
        if (ok) ok = sql.sqlite3_prepare_v2(db,
            "DELETE FROM native_segments WHERE job_id=?", -1, &st,
            nullptr) == SQLITE_OK;
        if (ok) {
            sql.sqlite3_bind_int64(st, 1, id);
            ok = sql.sqlite3_step(st) == SQLITE_DONE;
        }
        if (st) sql.sqlite3_finalize(st);
        if (!ok) { exec("ROLLBACK"); return false; }
        if (!exec("COMMIT")) { exec("ROLLBACK"); return false; }
        return true;
    }
    // Persisted one-job resume overrides for stopped queues, in queue order.
    std::vector<long long> override_ids() {
        std::vector<long long> ids;
        if (!db) return ids;
        sqlite3_stmt* st = nullptr;
        if (sql.sqlite3_prepare_v2(db,
                "SELECT id FROM native_jobs WHERE status='queued' "
                "AND resume_override=1 AND next_retry_at<=? ORDER BY "
                "CASE WHEN queue_position IS NULL THEN 9223372036854775807 "
                "ELSE queue_position END,id LIMIT 64",
                -1, &st, nullptr) != SQLITE_OK) return ids;
        sql.sqlite3_bind_double(st, 1, epoch_seconds());
        while (sql.sqlite3_step(st) == SQLITE_ROW)
            ids.push_back(sql.sqlite3_column_int64(st, 0));
        sql.sqlite3_finalize(st);
        return ids;
    }
    void clear_resume_override(long long id) {
        if (!db) return;
        sqlite3_stmt* st = nullptr;
        if (sql.sqlite3_prepare_v2(db,
                "UPDATE native_jobs SET resume_override=0 WHERE id=?",
                -1, &st, nullptr) == SQLITE_OK) {
            sql.sqlite3_bind_int64(st, 1, id);
            sql.sqlite3_step(st);
        }
        if (st) sql.sqlite3_finalize(st);
    }
    void clear_all_resume_overrides() {
        exec("UPDATE native_jobs SET resume_override=0 WHERE resume_override!=0 "
             "AND status IN ('queued','paused')");
    }
    // Configured default connection count (Options "threads"), clamped
    // 1..32. Every row-creating path persists this unless a dialog supplied
    // an explicit value; no insert may fall through to a column default.
    int default_threads() {
        long long value = std::wcstoll(setting("threads").c_str(), nullptr, 10);
        return value > 0 ? int(std::clamp(value, 1LL, 32LL)) : 8;
    }
    long long add(const Row& row) {
        if (!db) return 0;
        sqlite3_stmt* st = nullptr;
        if (sql.sqlite3_prepare_v2(db,
                "INSERT INTO native_jobs(url,filename,path,status,headers,"
                "queue,speed_limit,threads,queue_position,"
                 "description,source_url,category,created_at,prompt_kind,origin,size) "
                "VALUES(?1,?2,?3,'paused',?4,?5,?6,?7,"
                "COALESCE((SELECT MAX(queue_position) FROM native_jobs "
                "WHERE queue=?5 AND status!='completed'),-1)+1,"
                 "?8,?9,?10,?11,?12,?13,?14)",
                 -1, &st, nullptr) != SQLITE_OK) return 0;
        bind_text_value(st, 1, utf8(row.url));
        bind_text_value(st, 2, utf8(row.filename));
        bind_text_value(st, 3, utf8(row.path));
        bind_text_value(st, 4, utf8(row.headers));
        bind_text_value(st, 5, utf8(row.queue.empty() ? L"Default" : row.queue));
        sql.sqlite3_bind_double(st, 6, row.speed_limit);
        sql.sqlite3_bind_int64(st, 7, row.threads > 0
            ? std::clamp(row.threads, 1, 32) : default_threads());
        bind_text_value(st, 8, utf8(row.description));
        bind_text_value(st, 9, utf8(row.source_url));
        bind_text_value(st, 10, utf8(row.category.empty() ? L"General" : row.category));
        sql.sqlite3_bind_int64(st, 11, row.created_at > 0
            ? row.created_at : static_cast<long long>(epoch_seconds()));
        bind_text_value(st, 12, utf8(row.prompt_kind));
        bind_text_value(st, 13, utf8(row.origin));
        sql.sqlite3_bind_int64(st, 14, row.size > 0 ? row.size : 0);
        bool ok = sql.sqlite3_step(st) == SQLITE_DONE;
        sql.sqlite3_finalize(st);
        return ok ? sql.sqlite3_last_insert_rowid(db) : 0;
    }
    // Capture identity stored on a job ('' when it was never captured).
    std::wstring capture_id_of(long long id) {
        if (!db) return L"";
        sqlite3_stmt* st = nullptr;
        if (sql.sqlite3_prepare_v2(db,
                "SELECT capture_id FROM native_jobs WHERE id=?", -1, &st,
                nullptr) != SQLITE_OK) return L"";
        sql.sqlite3_bind_int64(st, 1, id);
        std::wstring value;
        if (sql.sqlite3_step(st) == SQLITE_ROW) value = wide(text(st, 0));
        sql.sqlite3_finalize(st);
        return value;
    }
    long long find_capture(const std::string& capture_id, const std::wstring& url) {
        if (!db || capture_id.empty()) return 0;
        sqlite3_stmt* st = nullptr;
        if (sql.sqlite3_prepare_v2(db,
                "SELECT id,url FROM native_jobs WHERE capture_id=?", -1,
                &st, nullptr) != SQLITE_OK) return 0;
        bind_text_value(st, 1, capture_id);
        long long id = 0;
        if (sql.sqlite3_step(st) == SQLITE_ROW &&
            wide(text(st, 1)) == url) id = sql.sqlite3_column_int64(st, 0);
        sql.sqlite3_finalize(st);
        return id;
    }
    // status is 'queued' for direct enqueue, or 'awaiting' (with
    // row.prompt_kind='file_info') for a persisted File Info placeholder:
    // committed BEFORE the host ack, never auto-started by the scheduler.
    long long add_capture(const Row& row, const std::string& capture_id,
                          const std::wstring& status = L"queued") {
        if (!db || !exec("BEGIN IMMEDIATE")) return 0;
        if (!capture_id.empty()) {
            long long existing = find_capture(capture_id, row.url);
            if (existing) {
                sqlite3_stmt* mark = nullptr;
                bool marked = sql.sqlite3_prepare_v2(db,
                    "UPDATE native_jobs SET origin='captured' WHERE id=?",
                    -1, &mark, nullptr) == SQLITE_OK;
                if (marked) {
                    sql.sqlite3_bind_int64(mark, 1, existing);
                    marked = sql.sqlite3_step(mark) == SQLITE_DONE;
                }
                if (mark) sql.sqlite3_finalize(mark);
                if (!marked || !exec("COMMIT")) {
                    exec("ROLLBACK");
                    return 0;
                }
                return existing;
            }
            sqlite3_stmt* check = nullptr;
            bool conflict = false;
            if (sql.sqlite3_prepare_v2(db,
                    "SELECT 1 FROM native_jobs WHERE capture_id=?", -1,
                    &check, nullptr) != SQLITE_OK) {
                exec("ROLLBACK");
                return 0;
            }
            bind_text_value(check, 1, capture_id);
            conflict = sql.sqlite3_step(check) == SQLITE_ROW;
            sql.sqlite3_finalize(check);
            if (conflict) { exec("ROLLBACK"); return 0; }
        }
        // URL-level coalescing for File Info placeholders: a second prompt
        // request for the same URL (double click, retried message, or an older
        // extension without a deterministic captureId) reuses the pending
        // placeholder instead of creating a second row / showing a second
        // dialog.
        if (status == L"awaiting") {
            sqlite3_stmt* pending_row = nullptr;
            long long existing_url = 0;
            if (sql.sqlite3_prepare_v2(db,
                    "SELECT id FROM native_jobs WHERE url=? AND status='awaiting' "
                    "AND prompt_kind='file_info' ORDER BY id LIMIT 1",
                    -1, &pending_row, nullptr) == SQLITE_OK) {
                bind_text_value(pending_row, 1, utf8(row.url));
                if (sql.sqlite3_step(pending_row) == SQLITE_ROW)
                    existing_url = sql.sqlite3_column_int64(pending_row, 0);
                sql.sqlite3_finalize(pending_row);
            }
            if (existing_url) {
                if (!exec("COMMIT")) { exec("ROLLBACK"); return 0; }
                return existing_url;
            }
        }
        sqlite3_stmt* st = nullptr;
        if (sql.sqlite3_prepare_v2(db,
                "INSERT INTO native_jobs(url,filename,path,status,capture_id,headers,"
                 "queue_position,description,source_url,category,created_at,prompt_kind,"
                 "origin,size,threads) "
                "VALUES(?1,?2,?3,?6,?4,?5,"
                "COALESCE((SELECT MAX(queue_position) FROM native_jobs "
                "WHERE queue='Default' AND status!='completed'),-1)+1,"
                 "?7,?8,?9,?10,?11,'captured',?12,?13)",
                -1, &st, nullptr) != SQLITE_OK) {
            exec("ROLLBACK");
            return 0;
        }
        bind_text_value(st, 1, utf8(row.url));
        bind_text_value(st, 2, utf8(row.filename));
        bind_text_value(st, 3, utf8(row.path));
        bind_text_value(st, 4, capture_id);
        bind_text_value(st, 5, utf8(row.headers));
        bind_text_value(st, 6, utf8(status.empty() ? L"queued" : status));
        bind_text_value(st, 7, utf8(row.description));
        bind_text_value(st, 8, utf8(row.source_url));
        bind_text_value(st, 9, utf8(row.category.empty() ? L"General" : row.category));
        sql.sqlite3_bind_int64(st, 10, row.created_at > 0
            ? row.created_at : static_cast<long long>(epoch_seconds()));
        bind_text_value(st, 11, utf8(row.prompt_kind));
        sql.sqlite3_bind_int64(st, 12, row.size);
        sql.sqlite3_bind_int64(st, 13, row.threads > 0
            ? std::clamp(row.threads, 1, 32) : default_threads());
        bool ok = sql.sqlite3_step(st) == SQLITE_DONE;
        sql.sqlite3_finalize(st);
        long long id = ok ? sql.sqlite3_last_insert_rowid(db) : 0;
        if (!ok || !exec("COMMIT")) { exec("ROLLBACK"); return 0; }
        return id;
    }
    // Canonical member order of ONE queue (state.py _queue_members): active
    // first, pending/paused next, errors last; within a section by persisted
    // position (legacy NULLs last), then creation, then id. Completed rows are
    // never members. Read-only and bounded to the named queue.
    std::vector<long long> queue_member_ids(
            const std::wstring& queue,
            std::vector<long long>* positions = nullptr) {
        std::vector<long long> ids;
        if (!db || queue.empty()) return ids;
        sqlite3_stmt* st = nullptr;
        if (sql.sqlite3_prepare_v2(db,
                "SELECT id,queue_position FROM native_jobs WHERE queue=? "
                "AND status!='completed' "
                "ORDER BY CASE WHEN status IN ('downloading','probing') THEN 0 "
                "WHEN status='error' THEN 2 ELSE 1 END,"
                "CASE WHEN queue_position IS NULL THEN 9223372036854775807 "
                "ELSE queue_position END,created_at,id", -1, &st, nullptr) != SQLITE_OK)
            return ids;
        bind_text_value(st, 1, utf8(queue));
        while (sql.sqlite3_step(st) == SQLITE_ROW) {
            ids.push_back(sql.sqlite3_column_int64(st, 0));
            if (positions)
                positions->push_back(sql.sqlite3_column_type(st, 1) == 5  // SQLITE_NULL
                    ? -1 : sql.sqlite3_column_int64(st, 1));
        }
        sql.sqlite3_finalize(st);
        return ids;
    }
    // Read-only: true when every member already has its contiguous canonical
    // position, so an ordinary launch never opens a write transaction.
    bool queue_positions_canonical(const std::wstring& queue) {
        std::vector<long long> positions;
        queue_member_ids(queue, &positions);
        for (size_t i = 0; i < positions.size(); ++i)
            if (positions[i] != static_cast<long long>(i)) return false;
        return true;
    }
    // Contiguous positions for exactly the given persisted order. Scoped to
    // one queue by both id and queue, so a reassigned row is never touched.
    bool set_queue_positions(const std::wstring& queue,
                             const std::vector<long long>& ids) {
        if (!db || queue.empty()) return true;
        for (size_t i = 0; i < ids.size(); ++i) {
            sqlite3_stmt* st = nullptr;
            bool ok = sql.sqlite3_prepare_v2(db,
                "UPDATE native_jobs SET queue_position=? WHERE id=? AND queue=?",
                -1, &st, nullptr) == SQLITE_OK;
            if (ok) {
                sql.sqlite3_bind_int64(st, 1, static_cast<long long>(i));
                sql.sqlite3_bind_int64(st, 2, ids[i]);
                bind_text_value(st, 3, utf8(queue));
                ok = sql.sqlite3_step(st) == SQLITE_DONE;
            }
            if (st) sql.sqlite3_finalize(st);
            if (!ok) return false;
        }
        return true;
    }
    bool normalize_queue_positions(const std::wstring& queue) {
        if (queue.empty()) return true;
        std::vector<long long> positions;
        std::vector<long long> ids = queue_member_ids(queue, &positions);
        bool canonical = true;
        for (size_t i = 0; i < positions.size(); ++i)
            if (positions[i] != static_cast<long long>(i)) { canonical = false; break; }
        if (canonical) return true;
        return set_queue_positions(queue, ids);
    }
    // Legacy NULL positions append after persisted ones, in id order, but are
    // re-read under the caller's write transaction so two processes cannot
    // hand out the same position.
    bool backfill_null_queue_positions() {
        std::vector<std::pair<long long, std::wstring>> pending;
        sqlite3_stmt* st = nullptr;
        if (sql.sqlite3_prepare_v2(db,
                "SELECT id,queue FROM native_jobs "
                "WHERE queue!='' AND status!='completed' AND queue_position IS NULL "
                "ORDER BY id", -1, &st, nullptr) != SQLITE_OK) return false;
        while (sql.sqlite3_step(st) == SQLITE_ROW)
            pending.push_back({sql.sqlite3_column_int64(st, 0),
                               wide(text(st, 1))});
        sql.sqlite3_finalize(st);
        std::unordered_map<std::wstring, long long> next_pos;
        for (const auto& [id, queue] : pending) {
            auto it = next_pos.find(queue);
            if (it == next_pos.end()) {
                long long base = -1;
                sqlite3_stmt* mx = nullptr;
                if (sql.sqlite3_prepare_v2(db,
                        "SELECT COALESCE(MAX(queue_position),-1) "
                        "FROM native_jobs WHERE queue=?", -1, &mx,
                        nullptr) != SQLITE_OK) return false;
                bind_text_value(mx, 1, utf8(queue));
                if (sql.sqlite3_step(mx) == SQLITE_ROW)
                    base = sql.sqlite3_column_int64(mx, 0);
                sql.sqlite3_finalize(mx);
                it = next_pos.emplace(queue, base + 1).first;
            }
            sqlite3_stmt* upd = nullptr;
            if (sql.sqlite3_prepare_v2(db,
                    "UPDATE native_jobs SET queue_position=? WHERE id=? AND "
                    "queue_position IS NULL", -1, &upd, nullptr) != SQLITE_OK)
                return false;
            sql.sqlite3_bind_int64(upd, 1, it->second);
            sql.sqlite3_bind_int64(upd, 2, id);
            bool ok = sql.sqlite3_step(upd) == SQLITE_DONE;
            sql.sqlite3_finalize(upd);
            if (!ok) return false;
            ++it->second;
        }
        return true;
    }
    bool normalize_all_queue_positions() {
        std::vector<std::wstring> names;
        sqlite3_stmt* st = nullptr;
        if (sql.sqlite3_prepare_v2(db,
                "SELECT DISTINCT queue FROM native_jobs "
                "WHERE queue!='' AND status!='completed'",
                -1, &st, nullptr) != SQLITE_OK) return false;
        while (sql.sqlite3_step(st) == SQLITE_ROW)
            names.push_back(wide(text(st, 0)));
        sql.sqlite3_finalize(st);
        for (const auto& name : names)
            if (!normalize_queue_positions(name)) return false;
        return true;
    }
    // Python finish_queued_job/detach_completed_jobs: a completed row keeps
    // its record, output and error detail but never queue membership, a
    // position or a resume override. The queue's remaining order is compacted.
    bool detach_completed_job(long long id) {
        std::wstring queue;
        sqlite3_stmt* st = nullptr;
        if (sql.sqlite3_prepare_v2(db, "SELECT queue FROM native_jobs WHERE id=?",
                                   -1, &st, nullptr) == SQLITE_OK) {
            sql.sqlite3_bind_int64(st, 1, id);
            if (sql.sqlite3_step(st) == SQLITE_ROW) queue = wide(text(st, 0));
        }
        if (st) sql.sqlite3_finalize(st);
        st = nullptr;
        bool ok = sql.sqlite3_prepare_v2(db,
            "UPDATE native_jobs SET queue='',queue_position=NULL,"
            "resume_override=0 WHERE id=? AND status='completed'",
            -1, &st, nullptr) == SQLITE_OK;
        if (ok) {
            sql.sqlite3_bind_int64(st, 1, id);
            ok = sql.sqlite3_step(st) == SQLITE_DONE;
        }
        if (st) sql.sqlite3_finalize(st);
        return ok && normalize_queue_positions(queue);
    }
    // S6 finish_synced_job (state.py 551-567): a completed member of a sync
    // queue keeps its queue/position and is stamped for the next recheck.
    // Runs inside the caller's terminal-status transaction.
    bool finish_synced_job(long long id, const std::wstring& queue) {
        if (!db) return false;
        const double now = epoch_seconds();
        const int interval = queue_sync_interval(queue);
        sqlite3_stmt* st = nullptr;
        if (sql.sqlite3_prepare_v2(db,
                "UPDATE native_jobs SET status='completed',last_checked=?,"
                "next_check=? WHERE id=? AND status='completed' AND queue=?",
                -1, &st, nullptr) != SQLITE_OK) return false;
        sql.sqlite3_bind_double(st, 1, now);
        sql.sqlite3_bind_double(st, 2, now + interval);
        sql.sqlite3_bind_int64(st, 3, id);
        bind_text_value(st, 4, utf8(queue));
        bool ok = sql.sqlite3_step(st) == SQLITE_DONE &&
                  sql.sqlite3_changes(db) == 1;
        sql.sqlite3_finalize(st);
        return ok;
    }
    struct SyncJob {
        long long id = 0;
        std::wstring url, path, queue, origin;
        long long size = 0;
        std::string etag, last_modified;
        double next_check = 0;
        bool valid = false;
    };
    SyncJob sync_job(long long id) {
        SyncJob job;
        if (!db) return job;
        sqlite3_stmt* st = nullptr;
        if (sql.sqlite3_prepare_v2(db,
                "SELECT url,path,queue,size,etag,last_modified,next_check,"
                "origin FROM native_jobs WHERE id=? AND status='completed'",
                -1, &st, nullptr) != SQLITE_OK) return job;
        sql.sqlite3_bind_int64(st, 1, id);
        if (sql.sqlite3_step(st) == SQLITE_ROW) {
            job.id = id;
            job.url = wide(text(st, 0));
            job.path = wide(text(st, 1));
            job.queue = wide(text(st, 2));
            job.size = sql.sqlite3_column_int64(st, 3);
            job.etag = text(st, 4);
            job.last_modified = text(st, 5);
            job.next_check = sql.sqlite3_column_double(st, 6);
            job.origin = wide(text(st, 7));
            job.valid = true;
        }
        sql.sqlite3_finalize(st);
        return job;
    }
    // Python list_sync_due: completed sync members due for a recheck.
    std::vector<long long> sync_due_ids(double now, int limit = 2) {
        std::vector<long long> ids;
        if (!db) return ids;
        sqlite3_stmt* st = nullptr;
        if (sql.sqlite3_prepare_v2(db,
                "SELECT j.id FROM native_jobs j JOIN native_queues q "
                "ON q.name=j.queue WHERE q.kind='sync' AND "
                "j.status='completed' AND j.next_check<=? "
                "ORDER BY j.next_check,j.id LIMIT ?", -1, &st, nullptr) != SQLITE_OK)
            return ids;
        sql.sqlite3_bind_double(st, 1, now);
        sql.sqlite3_bind_int64(st, 2, limit);
        while (sql.sqlite3_step(st) == SQLITE_ROW)
            ids.push_back(sql.sqlite3_column_int64(st, 0));
        sql.sqlite3_finalize(st);
        return ids;
    }
    // Persist one check decision atomically. Re-checked under the write lock:
    // a row that stopped being a completed sync member is left untouched.
    bool apply_sync_decision(long long id,
                             const sync_parity::CheckDecision& decision,
                             double now) {
        if (!db || !exec("BEGIN IMMEDIATE")) return false;
        bool ok = true;
        sqlite3_stmt* st = nullptr;
        if (decision.requeue) {
            ok = sql.sqlite3_prepare_v2(db,
                "DELETE FROM native_segments WHERE job_id=?", -1, &st,
                nullptr) == SQLITE_OK;
            if (ok) {
                sql.sqlite3_bind_int64(st, 1, id);
                ok = sql.sqlite3_step(st) == SQLITE_DONE;
            }
            if (st) sql.sqlite3_finalize(st);
            st = nullptr;
            if (ok) ok = sql.sqlite3_prepare_v2(db,
                "UPDATE native_jobs SET status='queued',done=0,size=0,"
                "validator='',etag='',last_modified='',next_check=0,"
                "last_checked=?,error_message='',error_code='',retry_count=0,"
                "next_retry_at=0 WHERE id=? AND status='completed' AND "
                "queue IN (SELECT name FROM native_queues WHERE kind='sync')",
                -1, &st, nullptr) == SQLITE_OK;
            if (ok) {
                sql.sqlite3_bind_double(st, 1, now);
                sql.sqlite3_bind_int64(st, 2, id);
                ok = sql.sqlite3_step(st) == SQLITE_DONE &&
                     sql.sqlite3_changes(db) == 1;
            }
            if (st) sql.sqlite3_finalize(st);
        } else {
            ok = sql.sqlite3_prepare_v2(db,
                "UPDATE native_jobs SET last_checked=?,next_check=?,"
                "etag=CASE WHEN ?<>'' THEN ? ELSE etag END,"
                "last_modified=CASE WHEN ?<>'' THEN ? ELSE last_modified END "
                "WHERE id=? AND status='completed'", -1, &st, nullptr) == SQLITE_OK;
            if (ok) {
                sql.sqlite3_bind_double(st, 1, now);
                sql.sqlite3_bind_double(st, 2, decision.next_check);
                bind_text_value(st, 3, decision.validators.etag);
                bind_text_value(st, 4, decision.validators.etag);
                bind_text_value(st, 5, decision.validators.last_modified);
                bind_text_value(st, 6, decision.validators.last_modified);
                sql.sqlite3_bind_int64(st, 7, id);
                ok = sql.sqlite3_step(st) == SQLITE_DONE &&
                     sql.sqlite3_changes(db) == 1;
            }
            if (st) sql.sqlite3_finalize(st);
        }
        if (ok) ok = exec("COMMIT");
        if (!ok) exec("ROLLBACK");
        return ok;
    }
    // Python sink_failed_job: a new error keeps active/pending order intact
    // and moves to the bottom of the error section. Repeat failure notices
    // are no-ops (the caller checks the prior status), never re-sinking.
    bool sink_failed_job(long long id, const std::wstring& queue) {
        if (queue.empty()) return true;
        std::vector<long long> ids = queue_member_ids(queue);
        ids.erase(std::remove(ids.begin(), ids.end(), id), ids.end());
        ids.push_back(id);
        return set_queue_positions(queue, ids);
    }
    bool update(long long id, const char* status, long long done, long long size,
                const std::wstring* new_validator = nullptr,
                const std::wstring* error_message = nullptr,
                const std::wstring* error_code = nullptr) {
        if (!db) return false;
        const std::string target(status);
        const bool terminal = target == "completed" || target == "error";
        // Terminal membership repair (completion detach, failure section)
        // commits with the status row itself. Ordinary progress ticks keep
        // their single implicit statement. If the write transaction cannot be
        // opened, fail before any status write: never fall through to a
        // non-transactional terminal update.
        if (terminal && !exec("BEGIN IMMEDIATE")) return false;
        std::wstring prior_status, prior_queue;
        if (terminal) {
            sqlite3_stmt* read = nullptr;
            if (sql.sqlite3_prepare_v2(db,
                    "SELECT status,queue FROM native_jobs WHERE id=?", -1,
                    &read, nullptr) == SQLITE_OK) {
                sql.sqlite3_bind_int64(read, 1, id);
                if (sql.sqlite3_step(read) == SQLITE_ROW) {
                    prior_status = wide(text(read, 0));
                    prior_queue = wide(text(read, 1));
                }
                sql.sqlite3_finalize(read);
            }
        }
        // Python stamps started_at/last_attempt_at when an attempt begins
        // (transition into downloading), not on every progress tick.
        bool stamp = false;
        if (std::string(status) == "downloading") {
            sqlite3_stmt* read = nullptr;
            if (sql.sqlite3_prepare_v2(db,
                    "SELECT status FROM native_jobs WHERE id=?", -1,
                    &read, nullptr) == SQLITE_OK) {
                sql.sqlite3_bind_int64(read, 1, id);
                if (sql.sqlite3_step(read) == SQLITE_ROW)
                    stamp = wide(text(read, 0)) != L"downloading";
                sql.sqlite3_finalize(read);
            }
        }
        const bool failed = std::string(status) == "error";
        sqlite3_stmt* st = nullptr;
        // The optional binding is NULL for ordinary progress ticks. A new
        // representation commits its identity and zero offset atomically.
        // error_message/error_code are written only for a terminal failure;
        // every other transition (start/retry/pause/success) clears them.
        const char* sql_text = stamp
            ? (failed
                ? "UPDATE native_jobs SET status=?1,done=?2,size=?3,started_at=?4,"
                  "last_attempt_at=?4,validator=COALESCE(?6,validator),"
                  "error_message=COALESCE(?7,''),error_code=COALESCE(?8,'') WHERE id=?5"
                : "UPDATE native_jobs SET status=?1,done=?2,size=?3,started_at=?4,"
                  "last_attempt_at=?4,validator=COALESCE(?6,validator),"
                  "error_message='',error_code='' WHERE id=?5")
            : (failed
                ? "UPDATE native_jobs SET status=?1,done=?2,size=?3,"
                  "validator=COALESCE(?6,validator),"
                  "error_message=COALESCE(?7,''),error_code=COALESCE(?8,'') WHERE id=?5"
                : "UPDATE native_jobs SET status=?1,done=?2,size=?3,"
                  "validator=COALESCE(?6,validator),"
                  "error_message='',error_code='' WHERE id=?5");
        if (sql.sqlite3_prepare_v2(db, sql_text,
                -1, &st, nullptr) != SQLITE_OK) {
            if (terminal) exec("ROLLBACK");
            return false;
        }
        bind_text_value(st, 1, status);
        sql.sqlite3_bind_int64(st, 2, done);
        sql.sqlite3_bind_int64(st, 3, size);
        if (stamp) sql.sqlite3_bind_double(st, 4, epoch_seconds());
        sql.sqlite3_bind_int64(st, 5, id);
        if (new_validator) bind_text_value(st, 6, utf8(*new_validator));
        if (failed) {
            if (error_message) bind_text_value(st, 7, utf8(*error_message));
            if (error_code) bind_text_value(st, 8, utf8(*error_code));
        }
        bool ok = sql.sqlite3_step(st) == SQLITE_DONE && sql.sqlite3_changes(db) == 1;
        sql.sqlite3_finalize(st);
        // S6: completed members of sync queues stay in the queue for
        // periodic rechecks (Python finish_synced_job); every ordinary
        // completed row still detaches exactly as before.
        if (ok && target == "completed") {
            if (queue_is_sync(prior_queue)) ok = finish_synced_job(id, prior_queue);
            else ok = detach_completed_job(id);
        }
        else if (ok && target == "error" && prior_status != L"error")
            ok = sink_failed_job(id, prior_queue);
        if (terminal) {
            if (ok) ok = exec("COMMIT");
            if (!ok) exec("ROLLBACK");
        }
        return ok;
    }
    // Terminal failure transition: always bounded/sanitized text (never a raw
    // exception, URL, header or body).
    bool fail(long long id, long long done, long long size,
              const std::wstring& reason, const std::wstring& code) {
        std::wstring safe_reason = sanitize_error_text(reason);
        std::wstring safe_code = sanitize_error_text(code, 48);
        if (safe_reason.empty()) safe_reason = L"download failed";
        if (safe_code.empty()) safe_code = L"ERROR";
        return update(id, "error", done, size, nullptr,
                      &safe_reason, &safe_code);
    }
    std::vector<Segment> segments(long long id) {
        std::vector<Segment> result;
        if (!db) return result;
        sqlite3_stmt* st = nullptr;
        if (sql.sqlite3_prepare_v2(db,
                // idx order is identity/display order only. After a dynamic
                // handoff a tail row has a higher idx than the range that
                // precedes it, so consumers must order by start (see
                // segment_layout); done accounting is a SUM and is unaffected.
                "SELECT idx,start,end,current FROM native_segments "
                "WHERE job_id=? ORDER BY idx", -1, &st, nullptr) != SQLITE_OK) return result;
        sql.sqlite3_bind_int64(st, 1, id);
        while (sql.sqlite3_step(st) == SQLITE_ROW) {
            Segment part;
            part.index = int(sql.sqlite3_column_int64(st, 0));
            part.start = sql.sqlite3_column_int64(st, 1);
            part.end = sql.sqlite3_column_int64(st, 2);
            part.current = sql.sqlite3_column_int64(st, 3);
            result.push_back(part);
        }
        sql.sqlite3_finalize(st);
        return result;
    }
    bool create_segments(long long id, long long size, int count,
                         const std::wstring& validator) {
        if (!db || count < 2 || !exec("BEGIN IMMEDIATE")) return false;
        bool ok = true;
        sqlite3_stmt* st = nullptr;
        ok = sql.sqlite3_prepare_v2(db,
            "DELETE FROM native_segments WHERE job_id=?", -1, &st, nullptr) == SQLITE_OK;
        if (ok) {
            sql.sqlite3_bind_int64(st, 1, id);
            ok = sql.sqlite3_step(st) == SQLITE_DONE;
        }
        if (st) sql.sqlite3_finalize(st);
        st = nullptr;
        if (ok) ok = sql.sqlite3_prepare_v2(db,
            "INSERT INTO native_segments(job_id,idx,start,end,current) VALUES(?,?,?,?,?)",
            -1, &st, nullptr) == SQLITE_OK;
        for (int i = 0; ok && i < count; ++i) {
            long long start = size * i / count;
            long long end = size * (i + 1) / count - 1;
            sql.sqlite3_bind_int64(st, 1, id);
            sql.sqlite3_bind_int64(st, 2, i);
            sql.sqlite3_bind_int64(st, 3, start);
            sql.sqlite3_bind_int64(st, 4, end);
            sql.sqlite3_bind_int64(st, 5, start);
            ok = sql.sqlite3_step(st) == SQLITE_DONE;
            sql.sqlite3_finalize(st);
            st = nullptr;
            if (ok && i + 1 < count) ok = sql.sqlite3_prepare_v2(db,
                "INSERT INTO native_segments(job_id,idx,start,end,current) VALUES(?,?,?,?,?)",
                -1, &st, nullptr) == SQLITE_OK;
        }
        if (st) sql.sqlite3_finalize(st);
        st = nullptr;
        if (ok) ok = sql.sqlite3_prepare_v2(db,
            "UPDATE native_jobs SET size=?,done=0,validator=? WHERE id=?",
            -1, &st, nullptr) == SQLITE_OK;
        if (ok) {
            sql.sqlite3_bind_int64(st, 1, size);
            bind_text_value(st, 2, utf8(validator));
            sql.sqlite3_bind_int64(st, 3, id);
            ok = sql.sqlite3_step(st) == SQLITE_DONE && sql.sqlite3_changes(db) == 1;
        }
        if (st) sql.sqlite3_finalize(st);
        if (!ok) { exec("ROLLBACK"); return false; }
        if (!exec("COMMIT")) { exec("ROLLBACK"); return false; }
        return true;
    }
    bool reset_segments(long long id, const std::wstring& validator) {
        if (!db || !exec("BEGIN IMMEDIATE")) return false;
        sqlite3_stmt* st = nullptr;
        bool ok = sql.sqlite3_prepare_v2(db,
            "UPDATE native_segments SET current=start WHERE job_id=?",
            -1, &st, nullptr) == SQLITE_OK;
        if (ok) {
            sql.sqlite3_bind_int64(st, 1, id);
            ok = sql.sqlite3_step(st) == SQLITE_DONE && sql.sqlite3_changes(db) > 0;
        }
        if (st) sql.sqlite3_finalize(st);
        st = nullptr;
        if (ok) ok = sql.sqlite3_prepare_v2(db,
            "UPDATE native_jobs SET done=0,validator=?2 WHERE id=?1", -1, &st, nullptr) == SQLITE_OK;
        if (ok) {
            sql.sqlite3_bind_int64(st, 1, id);
            bind_text_value(st, 2, utf8(validator));
            ok = sql.sqlite3_step(st) == SQLITE_DONE && sql.sqlite3_changes(db) == 1;
        }
        if (st) sql.sqlite3_finalize(st);
        if (!ok) { exec("ROLLBACK"); return false; }
        if (!exec("COMMIT")) { exec("ROLLBACK"); return false; }
        return true;
    }
    bool checkpoint(long long id, int index, long long current) {
        if (!db || !exec("BEGIN IMMEDIATE")) return false;
        sqlite3_stmt* st = nullptr;
        bool ok = sql.sqlite3_prepare_v2(db,
            "UPDATE native_segments SET current=?1 WHERE job_id=?2 AND idx=?3 "
            "AND current<=?1 AND ?1 BETWEEN start AND end+1",
            -1, &st, nullptr) == SQLITE_OK;
        if (ok) {
            sql.sqlite3_bind_int64(st, 1, current);
            sql.sqlite3_bind_int64(st, 2, id);
            sql.sqlite3_bind_int64(st, 3, index);
            ok = sql.sqlite3_step(st) == SQLITE_DONE && sql.sqlite3_changes(db) == 1;
        }
        if (st) sql.sqlite3_finalize(st);
        st = nullptr;
        if (ok) ok = sql.sqlite3_prepare_v2(db,
            "UPDATE native_jobs SET done=COALESCE(("
            "SELECT SUM(current-start) FROM native_segments WHERE job_id=?),0)"
            " WHERE id=?", -1, &st, nullptr) == SQLITE_OK;
        if (ok) {
            sql.sqlite3_bind_int64(st, 1, id);
            sql.sqlite3_bind_int64(st, 2, id);
            ok = sql.sqlite3_step(st) == SQLITE_DONE && sql.sqlite3_changes(db) == 1;
        }
        if (st) sql.sqlite3_finalize(st);
        if (!ok) { exec("ROLLBACK"); return false; }
        if (!exec("COMMIT")) { exec("ROLLBACK"); return false; }
        return true;
    }
    // Group commit: persist every worker's committed cursor in one
    // transaction. A cursor already at or beyond the snapshot is not an
    // error (a forced flush may have saved it first), so the row guard is
    // the same monotonic one as checkpoint().
    bool checkpoint_many(long long id,
                         const std::vector<std::pair<int, long long>>& cursors) {
        if (cursors.empty()) return true;
        if (!db || !exec("BEGIN IMMEDIATE")) return false;
        sqlite3_stmt* st = nullptr;
        bool ok = true;
        for (const auto& [index, current] : cursors) {
            if (!ok) break;
            st = nullptr;
            ok = sql.sqlite3_prepare_v2(db,
                "UPDATE native_segments SET current=?1 WHERE job_id=?2 AND idx=?3 "
                "AND current<=?1 AND ?1 BETWEEN start AND end+1",
                -1, &st, nullptr) == SQLITE_OK;
            if (ok) {
                sql.sqlite3_bind_int64(st, 1, current);
                sql.sqlite3_bind_int64(st, 2, id);
                sql.sqlite3_bind_int64(st, 3, index);
                ok = sql.sqlite3_step(st) == SQLITE_DONE;
            }
            if (st) sql.sqlite3_finalize(st);
        }
        st = nullptr;
        if (ok) ok = sql.sqlite3_prepare_v2(db,
            "UPDATE native_jobs SET done=COALESCE(("
            "SELECT SUM(current-start) FROM native_segments WHERE job_id=?),0)"
            " WHERE id=?", -1, &st, nullptr) == SQLITE_OK;
        if (ok) {
            sql.sqlite3_bind_int64(st, 1, id);
            sql.sqlite3_bind_int64(st, 2, id);
            ok = sql.sqlite3_step(st) == SQLITE_DONE && sql.sqlite3_changes(db) == 1;
        }
        if (st) sql.sqlite3_finalize(st);
        if (!ok) { exec("ROLLBACK"); return false; }
        if (!exec("COMMIT")) { exec("ROLLBACK"); return false; }
        return true;
    }
    // S7 range handoff: shrink a donor row to end at cursor-1 and append the
    // yielded tail as a fresh row in ONE transaction. The donor must already
    // have committed current==cursor and end==old_end (compare-and-swap), so a
    // stale or racing handoff rolls back untouched. current-start sums are
    // unchanged, hence native_jobs.done stays correct without an update.
    bool split_segment(long long id, int donor_index, long long old_end,
                       long long cursor, int& new_index) {
        new_index = -1;
        if (!db || cursor <= 0 || cursor > old_end || !exec("BEGIN IMMEDIATE"))
            return false;
        sqlite3_stmt* st = nullptr;
        bool ok = sql.sqlite3_prepare_v2(db,
            "UPDATE native_segments SET end=?1-1 WHERE job_id=?2 AND idx=?3 "
            "AND end=?4 AND current=?1 AND ?1>start",
            -1, &st, nullptr) == SQLITE_OK;
        if (ok) {
            sql.sqlite3_bind_int64(st, 1, cursor);
            sql.sqlite3_bind_int64(st, 2, id);
            sql.sqlite3_bind_int64(st, 3, donor_index);
            sql.sqlite3_bind_int64(st, 4, old_end);
            ok = sql.sqlite3_step(st) == SQLITE_DONE &&
                 sql.sqlite3_changes(db) == 1;
        }
        if (st) sql.sqlite3_finalize(st);
        st = nullptr;
        int index = -1;
        if (ok) {
            ok = sql.sqlite3_prepare_v2(db,
                "SELECT COALESCE(MAX(idx),-1)+1 FROM native_segments "
                "WHERE job_id=?", -1, &st, nullptr) == SQLITE_OK;
            if (ok) {
                sql.sqlite3_bind_int64(st, 1, id);
                if (sql.sqlite3_step(st) == SQLITE_ROW)
                    index = int(sql.sqlite3_column_int64(st, 0));
                else
                    ok = false;
            }
        }
        if (st) sql.sqlite3_finalize(st);
        st = nullptr;
        ok = ok && index >= 0 && sql.sqlite3_prepare_v2(db,
            "INSERT INTO native_segments(job_id,idx,start,end,current) "
            "VALUES(?,?,?,?,?)", -1, &st, nullptr) == SQLITE_OK;
        if (ok) {
            sql.sqlite3_bind_int64(st, 1, id);
            sql.sqlite3_bind_int64(st, 2, index);
            sql.sqlite3_bind_int64(st, 3, cursor);
            sql.sqlite3_bind_int64(st, 4, old_end);
            sql.sqlite3_bind_int64(st, 5, cursor);
            ok = sql.sqlite3_step(st) == SQLITE_DONE;
        }
        if (st) sql.sqlite3_finalize(st);
        if (!ok) { exec("ROLLBACK"); return false; }
        if (!exec("COMMIT")) { exec("ROLLBACK"); return false; }
        new_index = index;
        return true;
    }
    bool remove(long long id, bool hide_python_history = false) {
        if (!db || !id || !exec("BEGIN IMMEDIATE")) return false;
        Row row = find(id);
        if (row.id != id || row.status == L"downloading") {
            exec("ROLLBACK");
            return false;
        }
        if (hide_python_history && !row.legacy_key.empty() &&
            !hide_history_entry(row.legacy_key)) {
            exec("ROLLBACK");
            return false;
        }
        sqlite3_stmt* st = nullptr;
        bool ok = sql.sqlite3_prepare_v2(db,
            "DELETE FROM native_segments WHERE job_id=?", -1, &st, nullptr) == SQLITE_OK;
        if (ok) {
            sql.sqlite3_bind_int64(st, 1, id);
            ok = sql.sqlite3_step(st) == SQLITE_DONE;
        }
        if (st) sql.sqlite3_finalize(st);
        st = nullptr;
        if (ok) ok = sql.sqlite3_prepare_v2(db,
            "DELETE FROM native_jobs WHERE id=? AND status!='downloading'",
            -1, &st, nullptr) == SQLITE_OK;
        if (ok) {
            sql.sqlite3_bind_int64(st, 1, id);
            ok = sql.sqlite3_step(st) == SQLITE_DONE;
        }
        if (st) sql.sqlite3_finalize(st);
        // Per-job metadata (signed hint + origin evidence) goes with the job.
        if (ok) {
            sqlite3_stmt* cleanup = nullptr;
            ok = sql.sqlite3_prepare_v2(db,
                "DELETE FROM native_settings WHERE key IN (?,?,?,?)", -1,
                &cleanup, nullptr) == SQLITE_OK;
            if (ok) {
                bind_text_value(cleanup, 1, capture_parity::signed_hint_key(id));
                bind_text_value(cleanup, 2, capture_parity::signed_hint_time_key(id));
                bind_text_value(cleanup, 3, capture_parity::origin_headers_key(id));
                bind_text_value(cleanup, 4, capture_parity::origin_cookies_key(id));
                ok = sql.sqlite3_step(cleanup) == SQLITE_DONE;
            }
            if (cleanup) sql.sqlite3_finalize(cleanup);
        }
        if (!ok) { exec("ROLLBACK"); return false; }
        if (!exec("COMMIT")) { exec("ROLLBACK"); return false; }
        return true;
    }
    std::vector<long long> queued_ids(const std::wstring* queue = nullptr) {
        std::vector<long long> ids;
        if (!db) return ids;
        sqlite3_stmt* st = nullptr;
        if (queue) {
            if (sql.sqlite3_prepare_v2(db,
                    "SELECT id FROM native_jobs WHERE status='queued' AND queue=? "
                    "AND next_retry_at<=? ORDER BY CASE WHEN queue_position IS NULL "
                    "THEN 9223372036854775807 ELSE queue_position END,id LIMIT 64", -1, &st, nullptr) != SQLITE_OK)
                return ids;
            bind_text_value(st, 1, utf8(*queue));
            sql.sqlite3_bind_double(st, 2, epoch_seconds());
        } else if (sql.sqlite3_prepare_v2(db,
                "SELECT id FROM native_jobs WHERE status='queued' "
                "AND next_retry_at<=? ORDER BY CASE WHEN queue_position IS NULL "
                "THEN 9223372036854775807 ELSE queue_position END,id LIMIT 64", -1, &st, nullptr) != SQLITE_OK) {
            return ids;
        } else {
            sql.sqlite3_bind_double(st, 1, epoch_seconds());
        }
        while (sql.sqlite3_step(st) == SQLITE_ROW)
            ids.push_back(sql.sqlite3_column_int64(st, 0));
        sql.sqlite3_finalize(st);
        return ids;
    }
    bool hide_history_entry(const std::string& key) {
        if (!db || key.empty()) return false;
        sqlite3_stmt* st = nullptr;
        bool ok = sql.sqlite3_prepare_v2(db,
            "INSERT OR IGNORE INTO native_hidden_history(key) VALUES(?)",
            -1, &st, nullptr) == SQLITE_OK;
        if (ok) {
            bind_text_value(st, 1, key);
            ok = sql.sqlite3_step(st) == SQLITE_DONE;
        }
        if (st) sql.sqlite3_finalize(st);
        return ok;
    }
    std::unordered_set<std::string> hidden_history() {
        std::unordered_set<std::string> keys;
        sqlite3_stmt* st = nullptr;
        if (db && sql.sqlite3_prepare_v2(db,
                "SELECT key FROM native_hidden_history UNION ALL "
                "SELECT 'id:' || python_source_id FROM native_jobs WHERE python_source_id!=''",
                -1, &st, nullptr) == SQLITE_OK) {
            while (sql.sqlite3_step(st) == SQLITE_ROW) keys.insert(text(st, 0));
        }
        if (st) sql.sqlite3_finalize(st);
        return keys;
    }
    bool remove_completed(const std::vector<std::string>& legacy_keys = {}) {
        if (!db || !exec("BEGIN IMMEDIATE")) return false;
        bool ok = exec("INSERT OR IGNORE INTO native_hidden_history(key) "
                       "SELECT 'id:' || python_source_id FROM native_jobs "
                       "WHERE status='completed' AND python_source_id!=''");
        for (const auto& key : legacy_keys) {
            if (!ok) break;
            ok = hide_history_entry(key);
        }
        if (ok) ok = exec(
            "DELETE FROM native_segments WHERE job_id IN "
            "(SELECT id FROM native_jobs WHERE status='completed')");
        if (ok) ok = exec("DELETE FROM native_jobs WHERE status='completed'");
        if (!ok) { exec("ROLLBACK"); return false; }
        if (!exec("COMMIT")) { exec("ROLLBACK"); return false; }
        return true;
    }
    bool path_in_use(const std::wstring& path) {
        if (!db) return true;
        sqlite3_stmt* st = nullptr;
        if (sql.sqlite3_prepare_v2(db,
                "SELECT 1 FROM native_jobs WHERE path=? LIMIT 1",
                -1, &st, nullptr) != SQLITE_OK) return true;
        bind_text_value(st, 1, utf8(path));
        bool used = sql.sqlite3_step(st) == SQLITE_ROW;
        sql.sqlite3_finalize(st);
        return used;
    }
    long long id_for_path(const std::wstring& path) {
        if (!db) return 0;
        sqlite3_stmt* st = nullptr;
        if (sql.sqlite3_prepare_v2(db,
                "SELECT id FROM native_jobs WHERE path=? LIMIT 1", -1, &st,
                nullptr) != SQLITE_OK) return 0;
        bind_text_value(st, 1, utf8(path));
        long long id = 0;
        if (sql.sqlite3_step(st) == SQLITE_ROW)
            id = sql.sqlite3_column_int64(st, 0);
        sql.sqlite3_finalize(st);
        return id;
    }
    std::set<std::string> python_download_columns() {
        std::set<std::string> fields;
        sqlite3_stmt* st = nullptr;
        if (db && sql.sqlite3_prepare_v2(db, "PRAGMA table_info(downloads)", -1,
                                       &st, nullptr) == SQLITE_OK) {
            int rc;
            while ((rc = sql.sqlite3_step(st)) == SQLITE_ROW) fields.insert(text(st, 1));
            if (rc != SQLITE_DONE) fields.clear();
        }
        if (st) sql.sqlite3_finalize(st);
        return fields;
    }
    std::vector<Row> rows(bool legacy = false) {
        std::vector<Row> result;
        if (!db) return result;
        const char* query =
            "SELECT id,url,filename,path,status,size,done,validator,headers,"
            "speed_limit,queue,retry_count,next_retry_at,threads,"
            "queue_position,resume_override,"
            "description,source_url,category,created_at,prompt_kind,"
             "started_at,last_attempt_at,origin,python_source_id,"
             "error_message,error_code,partial_path,last_modified "
            "FROM native_jobs ORDER BY id DESC LIMIT 2000";
        sqlite3_stmt* st = nullptr;
        std::string history;
        if (legacy) {
            // Read the sort/filter fields that exist in this Python database.
            // Older versions only have the first six columns below.
            auto fields = python_download_columns();
            if (fields.empty()) return result;
            history = "SELECT filename,final_path,status,total_size,bytes_downloaded,created_at";
            for (const char* name : {"category", "description", "queue_name",
                                     "source_url", "headers_json", "last_attempt_at", "url"}) {
                history += ",";
                history += fields.count(name) ? name : "NULL";
            }
            history += fields.count("id") ? ",id,rowid" : ",NULL,rowid";
            history += " FROM downloads ORDER BY created_at DESC, rowid DESC LIMIT 2000";
            query = history.c_str();
        }
        if (sql.sqlite3_prepare_v2(db, query, -1, &st, nullptr) != SQLITE_OK) return result;
        while (sql.sqlite3_step(st) == SQLITE_ROW) {
            Row r;
            r.legacy = legacy;
            int offset = legacy ? 0 : 2;
            if (!legacy) {
                r.id = sql.sqlite3_column_int64(st, 0);
                r.url = wide(text(st, 1));
            }
            r.filename = wide(text(st, offset));
            r.path = wide(text(st, offset + 1));
            r.status = wide(text(st, offset + 2));
            r.size = sql.sqlite3_column_int64(st, offset + 3);
            r.done = sql.sqlite3_column_int64(st, offset + 4);
            if (legacy) {
                r.created_at = sql.sqlite3_column_double(st, 5);
                r.category = wide(text(st, 6));
                if (r.category.empty()) r.category = L"General";
                r.description = wide(text(st, 7));
                r.queue = wide(text(st, 8));
                r.source_url = wide(text(st, 9));
                // Python stores a JSON object, not native CRLF header lines.
                // Keep only the field used by Arrange Files → By Referer.
                std::string raw = text(st, 10);
                Json headers;
                if (!raw.empty() && JsonParser(raw).parse(headers)) {
                    for (const auto& [name, value] : headers.fields) {
                        if (_stricmp(name.c_str(), "referer") == 0 &&
                            value.type == Json::Type::string) {
                            r.headers = L"Referer: " + wide(value.text);
                            break;
                        }
                    }
                }
                r.last_attempt_at = sql.sqlite3_column_double(st, 11);
                r.url = wide(text(st, 12));
                auto source_id = text(st, 13);
                r.legacy_key = source_id.empty()
                    ? "rowid:" + text(st, 14) : "id:" + source_id;
            } else {
                r.validator = wide(text(st, 7));
                r.headers = wide(text(st, 8));
                r.speed_limit = sql.sqlite3_column_double(st, 9);
                r.queue = wide(text(st, 10));
                r.retry_count = int(sql.sqlite3_column_int64(st, 11));
                r.next_retry_at = sql.sqlite3_column_double(st, 12);
                r.threads = int(sql.sqlite3_column_int64(st, 13));
                r.queue_position = sql.sqlite3_column_type(st, 14) == 5  // SQLITE_NULL
                    ? -1 : sql.sqlite3_column_int64(st, 14);
                r.resume_override = sql.sqlite3_column_int64(st, 15) != 0;
                r.description = wide(text(st, 16));
                r.source_url = wide(text(st, 17));
                r.category = wide(text(st, 18));
                if (r.category.empty()) r.category = L"General";
                r.created_at = sql.sqlite3_column_double(st, 19);
                r.prompt_kind = wide(text(st, 20));
                r.started_at = sql.sqlite3_column_double(st, 21);
                r.last_attempt_at = sql.sqlite3_column_double(st, 22);
                r.origin = wide(text(st, 23));
                auto source_id = text(st, 24);
                if (!source_id.empty()) r.legacy_key = "id:" + source_id;
                r.error_message = wide(text(st, 25));
                r.error_code = wide(text(st, 26));
                r.partial_path = wide(text(st, 27));
                r.last_modified = wide(text(st, 28));
            }
            result.push_back(std::move(r));
        }
        sql.sqlite3_finalize(st);
        return result;
    }
    Row find(long long id) {
        Row row;
        if (!db) return row;
        sqlite3_stmt* st = nullptr;
        if (sql.sqlite3_prepare_v2(db,
                "SELECT id,url,filename,path,status,size,done,validator,headers,"
                 "speed_limit,queue,retry_count,next_retry_at,threads,"
                 "queue_position,resume_override,"
                 "description,source_url,category,created_at,prompt_kind,"
                   "started_at,last_attempt_at,python_source_id,origin,"
                   "error_message,error_code,partial_path,last_modified "
                 "FROM native_jobs WHERE id=?", -1, &st, nullptr) != SQLITE_OK)
            return row;
        sql.sqlite3_bind_int64(st, 1, id);
        if (sql.sqlite3_step(st) == SQLITE_ROW) {
            row.id = sql.sqlite3_column_int64(st, 0);
            row.url = wide(text(st, 1));
            row.filename = wide(text(st, 2));
            row.path = wide(text(st, 3));
            row.status = wide(text(st, 4));
            row.size = sql.sqlite3_column_int64(st, 5);
            row.done = sql.sqlite3_column_int64(st, 6);
            row.validator = wide(text(st, 7));
            row.headers = wide(text(st, 8));
            row.speed_limit = sql.sqlite3_column_double(st, 9);
            row.queue = wide(text(st, 10));
            row.retry_count = int(sql.sqlite3_column_int64(st, 11));
            row.next_retry_at = sql.sqlite3_column_double(st, 12);
            row.threads = int(sql.sqlite3_column_int64(st, 13));
            row.queue_position = sql.sqlite3_column_type(st, 14) == 5  // SQLITE_NULL
                ? -1 : sql.sqlite3_column_int64(st, 14);
            row.resume_override = sql.sqlite3_column_int64(st, 15) != 0;
            row.description = wide(text(st, 16));
            row.source_url = wide(text(st, 17));
            row.category = wide(text(st, 18));
            if (row.category.empty()) row.category = L"General";
            row.created_at = sql.sqlite3_column_int64(st, 19);
            row.prompt_kind = wide(text(st, 20));
            row.started_at = sql.sqlite3_column_double(st, 21);
            row.last_attempt_at = sql.sqlite3_column_double(st, 22);
            auto source_id = text(st, 23);
            if (!source_id.empty()) row.legacy_key = "id:" + source_id;
            row.origin = wide(text(st, 24));
            row.error_message = wide(text(st, 25));
            row.error_code = wide(text(st, 26));
            row.partial_path = wide(text(st, 27));
            row.last_modified = wide(text(st, 28));
        }
        sql.sqlite3_finalize(st);
        return row;
    }
    // Persist File Info fields + (optionally) a new status/filename/path/
    // queue in one UPDATE. Empty status keeps the current status; empty
    // filename/path/queue keep those columns. prompt_kind is always set to
    // the supplied value ('' clears a resolved prompt) so a 'later' answer
    // can never re-prompt on the next GUI poll. A positive created_at is
    // written; 0/negative leaves the stored value (never invents a time).
    bool set_job_info(long long id, const std::wstring& description,
                      const std::wstring& source_url,
                      const std::wstring& category,
                      long long created_at, const std::wstring& status,
                      const std::wstring& filename, const std::wstring& path,
                      const std::wstring& queue,
                      const std::wstring& prompt_kind) {
        if (!db) return false;
        sqlite3_stmt* st = nullptr;
        if (sql.sqlite3_prepare_v2(db,
                "UPDATE native_jobs SET description=?1,source_url=?2,"
                "category=?3,created_at=CASE WHEN ?4>0 THEN ?4 ELSE created_at END,"
                "status=CASE WHEN ?5='' THEN status ELSE ?5 END,"
                "filename=CASE WHEN ?6='' THEN filename ELSE ?6 END,"
                "path=CASE WHEN ?7='' THEN path ELSE ?7 END,"
                "queue=CASE WHEN ?8='' THEN queue ELSE ?8 END,"
                "prompt_kind=?9 WHERE id=?10", -1, &st, nullptr) != SQLITE_OK)
            return false;
        bind_text_value(st, 1, utf8(description));
        bind_text_value(st, 2, utf8(source_url));
        bind_text_value(st, 3, utf8(category.empty() ? L"General" : category));
        sql.sqlite3_bind_int64(st, 4, created_at);
        bind_text_value(st, 5, utf8(status));
        bind_text_value(st, 6, utf8(filename));
        bind_text_value(st, 7, utf8(path));
        bind_text_value(st, 8, utf8(queue));
        bind_text_value(st, 9, utf8(prompt_kind));
        sql.sqlite3_bind_int64(st, 10, id);
        bool ok = sql.sqlite3_step(st) == SQLITE_DONE;
        sql.sqlite3_finalize(st);
        return ok;
    }
    // Awaiting File Info placeholders, oldest first (GUI poll source).
    std::vector<Row> awaiting_prompt_rows() {
        std::vector<Row> out;
        if (!db) return out;
        sqlite3_stmt* st = nullptr;
        if (sql.sqlite3_prepare_v2(db,
                "SELECT id FROM native_jobs "
                "WHERE status='awaiting' AND prompt_kind='file_info' ORDER BY id",
                -1, &st, nullptr) != SQLITE_OK) return out;
        std::vector<long long> ids;
        while (sql.sqlite3_step(st) == SQLITE_ROW)
            ids.push_back(sql.sqlite3_column_int64(st, 0));
        sql.sqlite3_finalize(st);
        for (long long id : ids) {
            Row row = find(id);
            if (row.id == id) out.push_back(std::move(row));
        }
        return out;
    }
    // --- Queues manager / Scheduler store methods (Task 6) -----------------
    bool rename_queue(const std::wstring& old_name,
                      const std::wstring& new_name) {
        if (!db || old_name.empty() || new_name.empty() ||
            old_name == L"Default" || old_name == new_name) return false;
        if (!exec("BEGIN IMMEDIATE")) return false;
        bool ok = true;
        sqlite3_stmt* st = nullptr;
        // Case-insensitive duplicate refusal (QueueDialog).
        if (ok) ok = sql.sqlite3_prepare_v2(db,
            "SELECT 1 FROM native_queues "
            "WHERE lower(name)=lower(?)", -1, &st, nullptr) == SQLITE_OK;
        if (ok && sql.sqlite3_step(st) == SQLITE_ROW) ok = false;
        if (st) sql.sqlite3_finalize(st);
        st = nullptr;
        if (ok) ok = sql.sqlite3_prepare_v2(db,
            "UPDATE native_queues SET name=?1 WHERE name=?2",
            -1, &st, nullptr) == SQLITE_OK;
        if (ok) {
            bind_text_value(st, 1, utf8(new_name));
            bind_text_value(st, 2, utf8(old_name));
            ok = sql.sqlite3_step(st) == SQLITE_DONE;
        }
        if (st) sql.sqlite3_finalize(st);
        st = nullptr;
        if (ok) ok = sql.sqlite3_prepare_v2(db,
            "UPDATE native_jobs SET queue=?1 WHERE queue=?2",
            -1, &st, nullptr) == SQLITE_OK;
        if (ok) {
            bind_text_value(st, 1, utf8(new_name));
            bind_text_value(st, 2, utf8(old_name));
            ok = sql.sqlite3_step(st) == SQLITE_DONE;
        }
        if (st) sql.sqlite3_finalize(st);
        if (!ok || !exec("COMMIT")) { exec("ROLLBACK"); return false; }
        return true;
    }
    // delete_queue(name, move_to): move_to non-empty moves members there
    // (fresh positions at the target tail); empty leaves them paused and
    // unassigned (empty queue, no position or resume override).
    bool delete_queue(const std::wstring& name,
                      const std::wstring& move_to) {
        if (!db || name.empty() || name == L"Default") return false;
        if (!exec("BEGIN IMMEDIATE")) return false;
        bool ok = true;
        sqlite3_stmt* st = nullptr;
        const auto& target = move_to;
        if (!move_to.empty()) {
            if (sql.sqlite3_prepare_v2(db,
                    "INSERT OR IGNORE INTO native_queues(name,max_active,running) "
                    "VALUES(?1,3,1)", -1, &st, nullptr) == SQLITE_OK) {
                bind_text_value(st, 1, utf8(target));
                sql.sqlite3_step(st);
            }
            if (st) sql.sqlite3_finalize(st);
            st = nullptr;
        }
        std::string members_sql =
            "UPDATE native_jobs SET queue=?1,resume_override=0,"
            + std::string(move_to.empty()
                ? "status=CASE WHEN status='queued' THEN 'paused' ELSE status END,"
                  "queue_position=NULL "
                : "queue_position=COALESCE((SELECT MAX(queue_position) FROM native_jobs "
                  "WHERE queue=?1 AND status!='completed'),-1)+1 ")
            + "WHERE queue=?2";
        if (ok) ok = sql.sqlite3_prepare_v2(db, members_sql.c_str(),
            -1, &st, nullptr) == SQLITE_OK;
        if (ok) {
            bind_text_value(st, 1, utf8(target));
            bind_text_value(st, 2, utf8(name));
            ok = sql.sqlite3_step(st) == SQLITE_DONE;
        }
        if (st) sql.sqlite3_finalize(st);
        st = nullptr;
        if (ok) ok = sql.sqlite3_prepare_v2(db,
            "DELETE FROM native_queues WHERE name=? AND name!='Default'",
            -1, &st, nullptr) == SQLITE_OK;
        if (ok) {
            bind_text_value(st, 1, utf8(name));
            ok = sql.sqlite3_step(st) == SQLITE_DONE;
        }
        if (st) sql.sqlite3_finalize(st);
        if (!ok || !exec("COMMIT")) { exec("ROLLBACK"); return false; }
        return true;
    }
    // reorder_jobs(queue, ids): ids must be EXACTLY the movable set of the
    // queue (non-active, non-completed members), each once; active rows stay
    // pinned. Persisted order: pending ids in the given order first, then
    // error rows (ui_windows::reorderable_job_ids order) -- re-derived here
    // from stored statuses so a stale caller list cannot interleave errors.
    bool reorder_jobs(const std::wstring& queue,
                      const std::vector<long long>& ids) {
        if (!db || queue.empty()) return false;
        if (!exec("BEGIN IMMEDIATE")) return false;
        std::vector<Row> members;
        {
            sqlite3_stmt* st = nullptr;
            if (sql.sqlite3_prepare_v2(db,
                    "SELECT id,status FROM native_jobs WHERE queue=? "
                    "ORDER BY CASE WHEN queue_position IS NULL "
                    "THEN 9223372036854775807 ELSE queue_position END,id",
                    -1, &st, nullptr) == SQLITE_OK) {
                bind_text_value(st, 1, utf8(queue));
                while (sql.sqlite3_step(st) == SQLITE_ROW) {
                    Row r;
                    r.id = sql.sqlite3_column_int64(st, 0);
                    r.status = wide(text(st, 1));
                    members.push_back(std::move(r));
                }
            }
            if (st) sql.sqlite3_finalize(st);
        }
        auto is_active = [](const std::wstring& s) {
            return s == L"downloading" || s == L"probing";
        };
        std::unordered_set<long long> movable;
        std::unordered_set<long long> error_ids;
        for (const Row& r : members) {
            if (is_active(r.status) || r.status == L"completed") continue;
            movable.insert(r.id);
            if (r.status == L"error") error_ids.insert(r.id);
        }
        std::unordered_set<long long> given(ids.begin(), ids.end());
        if (given.size() != ids.size() || given != movable) {
            exec("ROLLBACK");
            return false;
        }
        std::vector<long long> ordered;
        for (long long id : ids)
            if (!error_ids.count(id)) ordered.push_back(id);
        for (long long id : ids)
            if (error_ids.count(id)) ordered.push_back(id);
        bool ok = true;
        // Active/completed keep positions relative to the head: movable rows
        // take positions after the pinned head count in persisted order.
        long long head = 0;
        for (const Row& r : members)
            if (is_active(r.status) || r.status == L"completed") ++head;
        else break;
        long long pos = head;
        for (long long id : ordered) {
            sqlite3_stmt* st = nullptr;
            ok = sql.sqlite3_prepare_v2(db,
                "UPDATE native_jobs SET queue_position=? WHERE id=?",
                -1, &st, nullptr) == SQLITE_OK;
            if (ok) {
                sql.sqlite3_bind_int64(st, 1, pos++);
                sql.sqlite3_bind_int64(st, 2, id);
                ok = sql.sqlite3_step(st) == SQLITE_DONE;
            }
            if (st) sql.sqlite3_finalize(st);
            if (!ok) break;
        }
        if (!ok || !exec("COMMIT")) { exec("ROLLBACK"); return false; }
        return true;
    }
    bool remove_jobs_from_queue(const std::wstring& name,
                                const std::vector<long long>& ids) {
        if (!db || name.empty() || ids.empty()) return false;
        if (!exec("BEGIN IMMEDIATE")) return false;
        bool ok = true;
        for (long long id : ids) {
            // A refresh or confirmation may have raced a move or a start.
            Row job = find(id);
            if (job.id != id || job.queue != name || job.status == L"completed" ||
                job.status == L"downloading" || job.status == L"probing") {
                ok = false;
                break;
            }
            sqlite3_stmt* st = nullptr;
            ok = sql.sqlite3_prepare_v2(db,
                "UPDATE native_jobs SET queue='',resume_override=0,"
                "queue_position=NULL WHERE id=?",
                -1, &st, nullptr) == SQLITE_OK;
            if (ok) {
                sql.sqlite3_bind_int64(st, 1, id);
                ok = sql.sqlite3_step(st) == SQLITE_DONE;
            }
            if (st) sql.sqlite3_finalize(st);
            if (!ok) break;
        }
        if (!ok || !exec("COMMIT")) { exec("ROLLBACK"); return false; }
        return true;
    }
    // --- Stage-L: checksum stamp, migration sink, Python row reader -------
    bool set_checksum_result(long long id, const std::wstring& value) {
        if (!db) return false;
        sqlite3_stmt* st = nullptr;
        if (sql.sqlite3_prepare_v2(db,
                "UPDATE native_jobs SET checksum_result=? WHERE id=?",
                -1, &st, nullptr) != SQLITE_OK) return false;
        bind_text_value(st, 1, utf8(value));
        sql.sqlite3_bind_int64(st, 2, id);
        bool ok = sql.sqlite3_step(st) == SQLITE_DONE;
        sql.sqlite3_finalize(st);
        return ok;
    }
    std::wstring checksum_result(long long id) {
        if (!db) return L"";
        sqlite3_stmt* st = nullptr;
        if (sql.sqlite3_prepare_v2(db,
                "SELECT checksum_result FROM native_jobs WHERE id=?",
                -1, &st, nullptr) != SQLITE_OK) return L"";
        sql.sqlite3_bind_int64(st, 1, id);
        std::wstring value = sql.sqlite3_step(st) == SQLITE_ROW
            ? wide(text(st, 0)) : L"";
        sql.sqlite3_finalize(st);
        return value;
    }
    std::set<std::string> existing_identity_keys() {
        std::set<std::string> keys;
        if (!db) return keys;
        sqlite3_stmt* st = nullptr;
        if (sql.sqlite3_prepare_v2(db,
                "SELECT capture_id,python_source_id FROM native_jobs",
                -1, &st, nullptr) != SQLITE_OK) return keys;
        while (sql.sqlite3_step(st) == SQLITE_ROW) {
            std::string capture = text(st, 0);
            std::string source = text(st, 1);
            if (!capture.empty()) keys.insert("capture:" + capture);
            else if (!source.empty()) keys.insert("id:" + source);
        }
        sql.sqlite3_finalize(st);
        return keys;
    }
    std::set<std::string> existing_paths() {
        std::set<std::string> paths;
        if (!db) return paths;
        sqlite3_stmt* st = nullptr;
        if (sql.sqlite3_prepare_v2(db, "SELECT path FROM native_jobs",
                                  -1, &st, nullptr) != SQLITE_OK) return paths;
        while (sql.sqlite3_step(st) == SQLITE_ROW) paths.insert(text(st, 0));
        sql.sqlite3_finalize(st);
        return paths;
    }
    bool insert_queue_ignore(const std::string& name, int max_active,
                             bool running) {
        if (!db || name.empty()) return false;
        sqlite3_stmt* st = nullptr;
        if (sql.sqlite3_prepare_v2(db,
                "INSERT OR IGNORE INTO native_queues(name,max_active,running) "
                "VALUES(?,?,?)", -1, &st, nullptr) != SQLITE_OK) return false;
        bind_text_value(st, 1, name);
        sql.sqlite3_bind_int64(st, 2, std::clamp(max_active, 1, 16));
        sql.sqlite3_bind_int64(st, 3, running ? 1 : 0);
        bool ok = sql.sqlite3_step(st) == SQLITE_DONE;
        sql.sqlite3_finalize(st);
        return ok;
    }
    // Extended migrated-job insert (python_migration DownloadInsertPlan).
    // Caller owns the transaction. Never infer a native checkpoint from
    // the length of a Python file (which may contain disjoint ranges).
    long long insert_migrated_job(
            const python_migration::DownloadInsertPlan& plan) {
        if (!db) return 0;
        sqlite3_stmt* st = nullptr;
        long long position = plan.has_queue_position ? plan.queue_position : -1;
        if (sql.sqlite3_prepare_v2(db,
                "INSERT INTO native_jobs(url,filename,path,status,size,done,"
                "validator,capture_id,headers,queue,threads,retry_count,"
                "next_retry_at,queue_position,description,source_url,category,"
                 "created_at,prompt_kind,python_source_id,speed_limit,origin) "
                 "VALUES(?1,?2,?3,?4,?5,?6,?7,?8,?9,?10,?11,?12,?13,"
                 "CASE WHEN ?14<0 THEN NULL ELSE ?14 END,?15,?16,?17,?18,'',?19,0,"
                  "CASE WHEN ?8!='' THEN 'captured' ELSE 'unknown' END)",
                -1, &st, nullptr) != SQLITE_OK) return 0;
        bind_text_value(st, 1, plan.url);
        bind_text_value(st, 2, plan.filename);
        bind_text_value(st, 3, plan.path);
        bind_text_value(st, 4, plan.status);
        sql.sqlite3_bind_int64(st, 5, plan.size);
        sql.sqlite3_bind_int64(st, 6, plan.done);
        bind_text_value(st, 7, plan.validator);
        bind_text_value(st, 8, plan.capture_id);
        bind_text_value(st, 9, plan.headers);
        bind_text_value(st, 10, plan.queue.empty() ? "Default" : plan.queue);
        sql.sqlite3_bind_int64(st, 11, std::clamp(plan.threads, 1, 32));
        sql.sqlite3_bind_int64(st, 12, plan.retry_count);
        sql.sqlite3_bind_double(st, 13, plan.next_retry_at);
        sql.sqlite3_bind_int64(st, 14, position);
        bind_text_value(st, 15, plan.description);
        bind_text_value(st, 16, plan.source_url);
        bind_text_value(st, 17, plan.category.empty() ? "General" : plan.category);
        sql.sqlite3_bind_int64(st, 18, plan.created_at > 0
            ? static_cast<long long>(plan.created_at + 0.5)
            : static_cast<long long>(epoch_seconds()));
        bind_text_value(st, 19, plan.source_id.empty() ? plan.identity_key : plan.source_id);
        bool ok = sql.sqlite3_step(st) == SQLITE_DONE;
        sql.sqlite3_finalize(st);
        return ok ? sql.sqlite3_last_insert_rowid(db) : 0;
    }
    // Read Python `downloads` rows (core/state.py column names) from a
    // read-only Store. NULL columns are absent keys in the row map.
    std::optional<std::vector<python_migration::PythonDownloadRow>> python_rows() {
        std::vector<python_migration::PythonDownloadRow> out;
        auto fields = python_download_columns();
        if (!fields.count("id") || !fields.count("url") || !fields.count("filename"))
            return std::nullopt;
        std::string sql_text = "SELECT ";
        const auto& mappings = python_migration::download_field_mappings();
        bool first = true;
        for (const auto& mapping : mappings) {
            if (!first) sql_text += ",";
            first = false;
            if (fields.count(mapping.python)) {
                sql_text += "[";
                sql_text += mapping.python;
                sql_text += "]";
            } else {
                // Older Python databases do not have every optional field.
                sql_text += "NULL";
            }
        }
        sql_text += " FROM downloads";
        sqlite3_stmt* st = nullptr;
        if (sql.sqlite3_prepare_v2(db, sql_text.c_str(), -1, &st,
                                    nullptr) != SQLITE_OK) return std::nullopt;
        int count = int(mappings.size());
        int rc;
        while ((rc = sql.sqlite3_step(st)) == SQLITE_ROW) {
            python_migration::PythonDownloadRow row;
            for (int i = 0; i < count; ++i) {
                if (sql.sqlite3_column_type(st, i) == 5) continue;  // NULL
                row[mappings[size_t(i)].python] = text(st, i);
            }
            out.push_back(std::move(row));
        }
        sql.sqlite3_finalize(st);
        if (rc != SQLITE_DONE) return std::nullopt;
        return out;
    }
};

std::wstring safe_download_name(std::wstring part) {
    size_t separator = part.find_last_of(L"/\\");
    if (separator != std::wstring::npos) part.erase(0, separator + 1);
    for (auto& ch : part)
        if (ch < 32 || wcschr(L"<>:\"/\\|?*%", ch)) ch = L'_';
    while (!part.empty() && (part.back() == L'.' || part.back() == L' ')) part.pop_back();
    if (part.empty() || part == L"." || part == L"..") part = L"download.bin";
    std::wstring stem = part.substr(0, part.find(L'.'));
    for (auto& ch : stem) if (ch >= L'a' && ch <= L'z') ch -= 32;
    if (stem == L"CON" || stem == L"PRN" || stem == L"AUX" || stem == L"NUL" ||
        (stem.size() == 4 && (stem.substr(0, 3) == L"COM" ||
                              stem.substr(0, 3) == L"LPT") &&
         stem[3] >= L'1' && stem[3] <= L'9')) part.insert(0, L"_");
    if (part.size() > 180) part.resize(180);
    return part;
}
std::wstring decode_url_name(const std::wstring& text) {
    std::string bytes;
    std::string encoded = utf8(text);
    for (size_t i = 0; i < encoded.size(); ++i) {
        if (encoded[i] == '%' && i + 2 < encoded.size()) {
            auto hex = [](char ch) {
                if (ch >= '0' && ch <= '9') return int(ch - '0');
                if (ch >= 'a' && ch <= 'f') return int(ch - 'a' + 10);
                if (ch >= 'A' && ch <= 'F') return int(ch - 'A' + 10);
                return -1;
            };
            int a = hex(encoded[i + 1]), b = hex(encoded[i + 2]);
            if (a >= 0 && b >= 0) {
                bytes.push_back(char(a * 16 + b));
                i += 2;
                continue;
            }
        }
        bytes.push_back(encoded[i]);
    }
    std::wstring decoded = wide(bytes);
    return decoded.empty() ? text : decoded;
}
std::wstring filename_from_url(const std::wstring& url) {
    size_t start = url.find(L'/', url.find(L"://") == std::wstring::npos
        ? 0 : url.find(L"://") + 3);
    std::wstring part = start == std::wstring::npos ? L"" : url.substr(start + 1);
    size_t end = part.find_first_of(L"?#");
    if (end != std::wstring::npos) part.resize(end);
    // A trailing slash (signed links often end ".../<name>.mp4/?token=...")
    // must not erase the last segment: link_parity::filename_from_url
    // already trims it, and the preparation placeholder check compares
    // against this function's result.
    while (!part.empty() && part.back() == L'/') part.pop_back();
    size_t slash = part.find_last_of(L'/');
    if (slash != std::wstring::npos) part.erase(0, slash + 1);
    return safe_download_name(decode_url_name(part));
}
bool valid_url(const std::wstring& url) {
    if (url.size() > 4096 || url.find_first_of(L"\r\n\0", 0, 3) != std::wstring::npos ||
        (!url.starts_with(L"https://") && !url.starts_with(L"http://"))) return false;
    URL_COMPONENTS parsed{};
    parsed.dwStructSize = sizeof(parsed);
    parsed.dwHostNameLength = DWORD(-1);
    return WinHttpCrackUrl(url.c_str(), DWORD(url.size()), 0, &parsed) &&
           parsed.dwHostNameLength > 0;
}
std::wstring unique_output(Store& store, const std::wstring& folder,
                           const std::wstring& filename) {
    std::wstring base = folder + L"\\" + filename;
    if (GetFileAttributesW(base.c_str()) == INVALID_FILE_ATTRIBUTES &&
        GetFileAttributesW((base + L".part").c_str()) == INVALID_FILE_ATTRIBUTES &&
        !store.path_in_use(base))
        return base;
    size_t dot = filename.find_last_of(L'.');
    for (int i = 1; i < 10000; ++i) {
        std::wstring candidate = folder + L"\\" +
            filename.substr(0, dot) + L" (" + std::to_wstring(i) + L")" +
            (dot == std::wstring::npos ? L"" : filename.substr(dot));
        if (GetFileAttributesW(candidate.c_str()) == INVALID_FILE_ATTRIBUTES &&
            GetFileAttributesW((candidate + L".part").c_str()) == INVALID_FILE_ATTRIBUTES &&
            !store.path_in_use(candidate))
            return candidate;
    }
    return L"";
}

// Source page stored as a "Referer: ..." header line (submit_link and the
// capture path write headers that way); used only for the duplicate
// dialog's Source row, mirroring Python's source_url-or-url display.
std::wstring referer_from_headers(const std::wstring& headers) {
    std::wstring lower = headers;
    for (auto& ch : lower)
        if (ch >= L'A' && ch <= L'Z') ch = wchar_t(ch - L'A' + L'a');
    const std::wstring needle = L"referer:";
    size_t pos = lower.find(needle);
    if (pos == std::wstring::npos) return L"";
    pos += needle.size();
    size_t end = headers.find_first_of(L"\r\n", pos);
    std::wstring found =
        headers.substr(pos, end == std::wstring::npos ? end : end - pos);
    size_t first = found.find_first_not_of(L" \t");
    if (first == std::wstring::npos) return L"";
    size_t last = found.find_last_not_of(L" \t");
    return found.substr(first, last - first + 1);
}

// One snapshot of persisted native rows for the shared duplicate
// classifier (capture, manual Add, File Info, grabber). `exclude_id` drops
// the candidate's own placeholder row; legacy Python rows are not native
// matches (the manual path has always classified native rows only).
std::vector<ui_parity::ExistingDownload> duplicate_rows(
        Store& store, long long exclude_id = 0) {
    std::vector<ui_parity::ExistingDownload> existing;
    for (const Row& row : store.rows()) {
        if (row.legacy || !row.id || row.id == exclude_id) continue;
        ui_parity::ExistingDownload entry;
        entry.id = row.id;
        entry.url = utf8(row.url);
        entry.filename = utf8(row.filename);
        entry.path = utf8(row.path);
        entry.dest_dir = ui_parity::dirname_of(entry.path);
        entry.status = utf8(row.status);
        entry.total_size = row.size;
        entry.source_url = utf8(!row.source_url.empty()
            ? row.source_url : referer_from_headers(row.headers));
        existing.push_back(std::move(entry));
    }
    return existing;
}

// The single pure classification step. `folder` must be the FINAL
// destination directory (category-routed), never the download root.
ui_parity::DuplicateDecision classify_duplicate_output(
        const std::vector<ui_parity::ExistingDownload>& existing,
        const std::wstring& folder, const std::wstring& filename,
        const std::wstring& url,
        const std::vector<std::string>& extra_taken_paths = {}) {
    ui_parity::DuplicateCandidate candidate;
    candidate.url = utf8(url);
    candidate.filename = utf8(filename);
    candidate.dest_dir = utf8(folder);
    candidate.path = utf8(folder + L"\\" + filename);
    const bool on_disk =
        GetFileAttributesW((folder + L"\\" + filename).c_str()) !=
        INVALID_FILE_ATTRIBUTES;
    return ui_parity::classify_duplicate(existing, candidate, on_disk,
                                        extra_taken_paths);
}
ui_parity::DuplicateDecision classify_output(
        Store& store, const std::wstring& folder, const std::wstring& filename,
        const std::wstring& url, long long exclude_id = 0,
        const std::vector<std::string>& extra_taken_paths = {}) {
    return classify_duplicate_output(duplicate_rows(store, exclude_id), folder,
                                     filename, url, extra_taken_paths);
}

// Non-interactive output choice (capture, media, batch host paths): the same
// classifier as the manual/File Info paths, but numbered instead of
// prompted, matching Python unique_path. unique_output stays as the final
// on-disk/.part/path reservation safety net, so an existing file is never
// overwritten.
std::wstring automatic_output(Store& store, const std::wstring& folder,
                              const std::wstring& filename,
                              const std::wstring& url) {
    ui_parity::DuplicateDecision decision =
        classify_output(store, folder, filename, url);
    std::wstring chosen = filename;
    if (decision.kind != ui_parity::DuplicateKind::none) {
        chosen = wide(decision.suggested_numbered_filename);
        if (chosen.empty()) chosen = filename;
    }
    return unique_output(store, folder, chosen);
}

// Resolve the output path for a UI-thread manual add (add_from_input /
// submit_link), mirroring Python App._check_duplicate
// (app/main.py:2848-2882): classify against the native rows only, prompt
// ONLY for an in-list duplicate (same destination dir + case-insensitive
// filename), and keep unique_output's silent auto-numbering for
// none/on-disk-only conflicts. Cancel aborts (returns false, no row is
// added); Numbered uses the suggested numbered filename through
// unique_output's safety checks; Overwrite removes every matching row,
// deletes each match's on-disk file, then still passes the candidate
// name through unique_output so a file that remains (e.g. a non-list file
// or a row Store::remove refused) is numbered instead of clobbered.
// Returns false when the add must abort or no free output name exists.
// The pipe-thread native-host enqueue path (enqueue_capture) and the CLI
// paths deliberately do NOT call this: they have no UI thread to show a
// modal on, and a prompt there needs a posted placeholder-row follow-up.
bool resolve_manual_add_output(HWND parent, Store& store,
                               const std::wstring& folder,
                               const std::wstring& filename,
                               const std::wstring& url,
                               std::wstring& output,
                               long long exclude_id = 0,
                               const std::vector<std::string>& extra_taken_paths = {}) {
    output.clear();
    const std::vector<ui_parity::ExistingDownload> existing =
        duplicate_rows(store, exclude_id);
    std::unordered_map<long long, std::wstring> path_by_id;
    for (const auto& entry : existing) path_by_id[entry.id] = wide(entry.path);
    // File Info placeholder: never classify the candidate against itself;
    // its reserved path is re-usable through pick_output.
    const std::wstring excluded_path =
        exclude_id ? store.find(exclude_id).path : std::wstring();
    // unique_output safety (.part / path_in_use) with one exception: the
    // excluded placeholder's own reserved path may be handed back to itself.
    auto pick_output = [&](const std::wstring& name) {
        std::wstring candidate = folder + L"\\" + name;
        if (!excluded_path.empty() && candidate == excluded_path &&
            GetFileAttributesW(candidate.c_str()) == INVALID_FILE_ATTRIBUTES &&
            GetFileAttributesW((candidate + L".part").c_str()) ==
                INVALID_FILE_ATTRIBUTES)
            return candidate;
        return unique_output(store, folder, name);
    };
    const ui_parity::DuplicateDecision decision =
        classify_duplicate_output(existing, folder, filename, url,
                                  extra_taken_paths);
    if (decision.kind != ui_parity::DuplicateKind::in_list_duplicate) {
        output = pick_output(filename);
        return !output.empty();
    }
    const ui_parity::DuplicateChoice choice =
        ui_dialogs::show_duplicate_dialog(parent, decision);
    const ui_parity::DuplicateOutcome outcome =
        ui_parity::apply_duplicate_choice(decision, choice);
    if (!outcome.proceed) return false;
    for (long long match_id : outcome.remove_ids) {
        auto found = path_by_id.find(match_id);
        // Spec order: remove the row, then delete its on-disk file.
        // Store::remove refuses a still-downloading row, so
        // unique_output below may still number the new download when
        // that path remains in use or a non-list file remains there.
        store.remove(match_id);
        if (found != path_by_id.end() && !found->second.empty())
            DeleteFileW(found->second.c_str());
    }
    std::wstring final_filename = wide(outcome.final_filename);
    if (final_filename.empty()) final_filename = filename;
    output = pick_output(final_filename);
    return !output.empty();
}

struct HttpHandle {
    HINTERNET h = nullptr;
    ~HttpHandle() { if (h) WinHttpCloseHandle(h); }
};
struct FileHandle {
    HANDLE h = INVALID_HANDLE_VALUE;
    ~FileHandle() { if (h != INVALID_HANDLE_VALUE) CloseHandle(h); }
};
std::wstring header(HINTERNET request, DWORD kind) {
    DWORD bytes = 0;
    WinHttpQueryHeaders(request, kind, WINHTTP_HEADER_NAME_BY_INDEX,
                        nullptr, &bytes, WINHTTP_NO_HEADER_INDEX);
    if (!bytes || bytes > 4096) return L"";
    std::wstring value(bytes / sizeof(wchar_t), L'\0');
    if (!WinHttpQueryHeaders(request, kind, WINHTTP_HEADER_NAME_BY_INDEX,
                            value.data(), &bytes, WINHTTP_NO_HEADER_INDEX)) return L"";
    value.resize(wcslen(value.c_str()));
    return value;
}
long long number(const std::wstring& value) {
    if (value.empty()) return 0;
    wchar_t* end = nullptr;
    long long n = wcstoll(value.c_str(), &end, 10);
    return end && *end == L'\0' ? n : 0;
}

constexpr UINT WM_UPDATED = WM_APP + 1;
constexpr UINT WM_TRAY = WM_APP + 2;
constexpr int ID_URL = 101, ID_ADD = 102, ID_LIST = 103, ID_RESUME = 104,
              ID_PAUSE = 105, ID_TREE = 106, ID_DETAILS = 107, ID_STATUS = 108,
              ID_OPEN = 109, ID_FOLDER = 110, ID_REMOVE = 111, ID_HELP = 112,
              ID_START_QUEUE = 113, ID_STOP_QUEUE = 114, ID_SAVE_AS = 115,
              ID_DOWNLOAD_FOLDER = 116, ID_CLEAR_COMPLETED = 117,
              ID_STOP_ALL = 118,
              ID_FIND = 119, ID_SEARCH = 130,
              ID_CONCURRENCY_FIRST = 120, ID_CONCURRENCY_LAST = 127,
              ID_TRAY_RESTORE = 131, ID_TRAY_EXIT = 132,
              ID_COMPLETION_NOTIFICATIONS = 133,
              ID_GLOBAL_SPEED = 134, ID_JOB_SPEED = 135,
              ID_HOST_THREADS = 136, ID_QUEUE_SCHEDULE = 137,
              ID_NEW_QUEUE = 180, ID_QUEUE_LIMIT = 181,
              ID_QUEUE_RETRIES = 200,
              ID_START_QUEUE_FIRST = 140, ID_START_QUEUE_LAST = 159,
              ID_STOP_QUEUE_FIRST = 160, ID_STOP_QUEUE_LAST = 179,
              ID_START_QUEUE_PICKER = 266, ID_STOP_QUEUE_PICKER = 267,
              ID_QUEUE_REMOVE_MENU = 268, ID_TOGGLE_CATEGORIES = 269,
              ID_DETAILS_TOGGLE = 270,
              ID_ARRANGE_FIRST = 272, ID_ARRANGE_LAST = 283,
              ID_ARRANGE_DESCENDING = 284,
              // Sidebar queue/project context menu (Python
              // _queue_context_menu, app/main.py:2040-2078).
              ID_SIDEBAR_START_QUEUE = 285, ID_SIDEBAR_STOP_QUEUE = 286,
              ID_SIDEBAR_SCHEDULER = 287, ID_SIDEBAR_REMOVE_QUEUE = 288,
              ID_SIDEBAR_OPEN_PROJECT = 289, ID_SIDEBAR_DELETE_PROJECT = 290,
              ID_ASSIGN_QUEUE_FIRST = 182, ID_ASSIGN_QUEUE_LAST = 199,
              ID_PROMPT_EDIT = 201, ID_PROMPT_OK = 202, ID_PROMPT_CANCEL = 203,
              ID_DONE_OPEN = 301, ID_DONE_FOLDER = 302,
              ID_DONE_DONTSHOW = 303, ID_DONE_CLOSE = 304, ID_DONE_VERIFY = 305,
              ID_CLEAR_HOST_PROFILES = 306,
              ID_THEME_DARK = 138,
              ID_COL_RATE = 210, ID_COL_ETA = 211, ID_COL_CATEGORY = 212,
              ID_SPEED_LIMITER_ON = 213, ID_SPEED_LIMITER_OFF = 214,
              ID_OPEN_WITH = 215, ID_REMOVE_FROM_QUEUE = 216,
              ID_OPTIONS = 217, ID_SCHEDULER = 218, ID_QUEUES_MANAGER = 219,
              ID_FIND_NEXT = 220, ID_REDOWLOAD = 221,
              ID_REFRESH_ADDRESS = 222, ID_MOVE_RENAME = 223,
              ID_DBLCLICK_FIRST = 224, ID_DBLCLICK_LAST = 227,
              ID_PROPERTIES = 228,
              // Stage-L (ui_dialogs2/grabber/updater wiring). 217-228 were
              // taken in stage K, so this wave starts at 240.
              ID_BATCH = 240, ID_BATCH_CLIPBOARD = 241, ID_DROP_TARGET = 242,
              ID_EXPORT_TEXT = 243, ID_EXPORT_JSON = 244,
              ID_IMPORT_TEXT = 245, ID_IMPORT_JSON = 246,
              ID_PROGRESS_SHOW = 247, ID_COLUMNS = 248,
              ID_TOOLBAR_CUSTOMIZE = 249, ID_TOOLBAR_LARGE = 250,
              ID_TOOLBAR_SMALL = 251, ID_TOOLBAR_DEFAULT = 252,
              ID_CATEGORIES = 253, ID_FONT_CHOOSE = 254, ID_FONT_RESET = 255,
              ID_CHECK_UPDATES = 256,
              ID_HELP_FIRST = 257, ID_HELP_LAST = 265,
              ID_GRABBER = 139;
constexpr UINT WM_UPDATE_OFFER = WM_APP + 30;
constexpr UINT WM_UPDATE_STAGE_DONE = WM_APP + 31;
constexpr UINT WM_REFRESH_DONE = WM_APP + 32;
constexpr UINT WM_REFRESH_RECEIPT_DONE = WM_APP + 33;
// Keep the filter identity separate from the displayed label (queue and
// project counts change, and a category may have the same name as a root).
struct SidebarFilter {
    enum class Kind { all, category, unfinished, finished,
                      grabber_projects, queues, queue, project };
    Kind kind = Kind::all;
    std::wstring name;  // category, queue or project name
    bool operator==(const SidebarFilter&) const = default;
};
struct SidebarEntry {
    SidebarFilter filter;
    std::wstring label;
    int image;
    bool operator==(const SidebarEntry&) const = default;
};
struct SidebarCategories {
    struct Rule {
        std::wstring name;
        std::set<std::wstring> extensions;
        std::vector<std::wstring> domains;
        long long min_size, max_size;
    };
    std::wstring setting;
    std::vector<std::wstring> names;
    std::vector<Rule> rules;
    void load(const std::wstring& value);
    std::wstring for_row(const Row& row) const;
};
bool visible_in(const Row& row, const SidebarFilter& filter,
                const SidebarCategories& categories) {
    using Kind = SidebarFilter::Kind;
    switch (filter.kind) {
        case Kind::all:
        case Kind::queues:
            return true;
        case Kind::unfinished:
            return row.status == L"queued" || row.status == L"downloading" ||
                   row.status == L"paused" || row.status == L"error" ||
                   row.status == L"canceled";
        case Kind::finished:
            return row.status == L"completed";
        case Kind::grabber_projects:
        case Kind::project:
            return false;  // projects are separate data, not download rows
        case Kind::category:
            return categories.for_row(row) == filter.name;
        case Kind::queue:
            return row.queue == filter.name;
    }
    return true;
}
std::wstring sidebar_filter_label(const SidebarFilter& filter) {
    using Kind = SidebarFilter::Kind;
    switch (filter.kind) {
        case Kind::all: return L"All Downloads";
        case Kind::unfinished: return L"Unfinished";
        case Kind::finished: return L"Finished";
        case Kind::grabber_projects: return L"Grabber projects";
        case Kind::queues: return L"Queues";
        case Kind::category:
        case Kind::queue:
        case Kind::project:
            return filter.name.empty() ? L"All Downloads" : filter.name;
    }
    return L"All Downloads";
}
// Sidebar category names: the configured categories when present,
// otherwise Python's five defaults (app/main.py:1724-1729). The native
// categories setting is a JSON array of {name,...} rules (or, before
// first conversion, a Python-shaped object keyed by category name).
void SidebarCategories::load(const std::wstring& value) {
    setting = value;
    names.clear();
    auto add = [&](const std::string& raw) {
        auto name = wide(ui_parity::map_archives_category(ui_parity::trim(raw)));
        if (!name.empty() && std::find(names.begin(), names.end(), name) == names.end())
            names.push_back(name);
    };
    Json parsed;
    std::string text = utf8(value);
    // Manual-only categories belong in the tree even when normalization
    // drops them from the automatic routing rules.
    if (JsonParser(text).parse(parsed)) {
        if (parsed.type == Json::Type::array) {
            for (const auto& item : parsed.items) add(item.string("name"));
        } else if (parsed.type == Json::Type::object) {
            for (const auto& key : category_parity::detail::top_level_key_order(text))
                add(key);
        }
    }
    if (names.empty()) {
        // An empty configuration still displays the five default filters;
        // give them matching type rules even if folder routing was disabled.
        for (const auto* name : ui_dialogs2::default_category_names()) add(name);
        text.clear();
    }
    auto converted = !text.empty() && parsed.type == Json::Type::array
        ? category_parity::normalize_native_categories(text)
        : category_parity::convert_python_categories(text);
    if (!converted.ok) converted = category_parity::convert_python_categories("");
    rules.clear();
    for (const auto& source : converted.categories) {
        // As in category_folder, no response MIME is available on a Row.
        if (!source.mime.empty()) continue;
        Rule rule;
        rule.name = wide(ui_parity::map_archives_category(source.name));
        rule.min_size = source.min_size.value_or(0);
        rule.max_size = source.max_size.value_or(0);
        for (const auto& token : ui_parity::split_tokens(source.extensions))
            rule.extensions.insert(L"." + wide(token));
        for (auto token : ui_parity::split_tokens(source.domains)) {
            if (token.starts_with("*.")) token.erase(0, 2);
            rule.domains.push_back(wide(ui_parity::lower_ascii(token)));
        }
        rules.push_back(std::move(rule));
    }
}
std::wstring folded(std::wstring value) {
    for (auto& ch : value) ch = towlower(ch);
    return value;
}
// The find box filters the list the way the Python app's Find command does,
// matching a filename, URL or status substring.
bool matches_query(const Row& row, const std::wstring& query) {
    if (query.empty()) return true;
    std::wstring needle = folded(query);
    return folded(row.filename).find(needle) != std::wstring::npos ||
           folded(row.url).find(needle) != std::wstring::npos ||
           folded(row.status).find(needle) != std::wstring::npos;
}
std::wstring format_bytes(long long size) {
    if (size < 0) return L"—";
    if (size < 1024) return std::to_wstring(size) + L" B";
    double value = double(size);
    const wchar_t* units[] = {L"B", L"KiB", L"MiB", L"GiB", L"TiB"};
    size_t unit = 0;
    while (value >= 1024 && unit < 4) { value /= 1024; ++unit; }
    wchar_t buffer[64];
    swprintf(buffer, 64, L"%.1f %s", value, units[unit]);
    return buffer;
}
std::wstring format_eta(long long seconds) {
    if (seconds < 0 || seconds > 7 * 24 * 3600) return L"—";
    wchar_t buffer[32];
    if (seconds >= 3600)
        swprintf(buffer, 32, L"%lld:%02lld:%02lld",
                 seconds / 3600, seconds / 60 % 60, seconds % 60);
    else
        swprintf(buffer, 32, L"%lld:%02lld", seconds / 60, seconds % 60);
    return buffer;
}
// Python list-cell formats (core/utils.py format_size/format_speed/
// format_eta): KB units with %.2f, word ETA, never a dash.
std::wstring format_size_py(long long value) {
    if (value <= 0) return L"0 B";
    const wchar_t* units[] = {L"B", L"KB", L"MB", L"GB", L"TB"};
    double v = double(value);
    int unit = 0;
    while (v >= 1024 && unit < 4) { v /= 1024; ++unit; }
    wchar_t buffer[64];
    if (unit == 0) swprintf(buffer, 64, L"%.0f %s", v, units[unit]);
    else swprintf(buffer, 64, L"%.2f %s", v, units[unit]);
    return buffer;
}
std::wstring format_eta_py(long long seconds) {
    if (seconds <= 0) return L"0 sec";
    long long h = seconds / 3600, m = seconds % 3600 / 60, s = seconds % 60;
    std::wstring out;
    if (h) out += std::to_wstring(h) + L" h";
    if (m) { if (!out.empty()) out += L" "; out += std::to_wstring(m) + L" min"; }
    if (s || out.empty()) {
        if (!out.empty()) out += L" ";
        out += std::to_wstring(s) + L" sec";
    }
    return out;
}
// Python download-list columns (app/main.py:66-75): keys, headings and
// logical widths. Index order is the canonical key order.
const wchar_t* python_column_keys[7] = {
    L"name", L"size", L"status", L"eta", L"rate", L"date", L"desc"};
const wchar_t* python_column_headings[7] = {
    L"File Name", L"Size", L"Status", L"Time left", L"Transfer rate",
    L"Last Try Date", L"Description"};
int python_column_key_index(const std::wstring& key) {
    for (int i = 0; i < 7; ++i)
        if (key == python_column_keys[i]) return i;
    return -1;
}
struct App;
void refresh_sidebar_dynamic(App* app, Store& store, const std::vector<Row>& rows);
void install_header_theme(App* app);
void refresh_icon_lists(App* app);
int row_icon_index(App* app, const Row& row);
void progress_toggle_pause(void* ctx, const std::string& task_id);
void progress_info_box(void* ctx, const std::string& title,
                       const std::string& body);
void progress_cancel(void* ctx, const std::string& task_id);
// One-time terminal-error presentation (Python _show_download_error).
void show_download_error(App* app, const Row& row);

// S6 sync checks run on detached workers (Python daemon threads): the set
// prevents two checks of the same job. Shared ownership keeps it alive even
// if the app exits while a check is in flight.
struct SyncCheckState {
    std::mutex mutex;
    std::unordered_set<long long> in_progress;
};

// S10b: one file offered to an Explorer drag-out. The handle stays open from
// drag start to drag end so the post-drop path can be read from it even after
// the original name is gone (Python app/windows_drag.py FileLocation).
struct DraggedFile {
    long long id = 0;
    std::wstring source;
    HANDLE handle = INVALID_HANDLE_VALUE;
};

// --- Phase 0 download diagnostic trace --------------------------------------
// Opt-in (MYDM_DOWNLOAD_TRACE=1) and bounded. Lines carry only numeric job
// state, status classes and phase names: never a URL, path, header or token.
namespace trace_io {
constexpr unsigned long long kMaxTraceBytes = 4ull * 1024 * 1024;
std::mutex mutex;
HANDLE file = INVALID_HANDLE_VALUE;
std::wstring open_path;
std::atomic<long long> ui_posts{0};
std::atomic<long long> host_step_downs{0}, host_step_ups{0};
std::atomic<long long> mid_run_refreshes{0};

bool enabled() {
    static const bool on = [] {
        const std::wstring value = env(L"MYDM_DOWNLOAD_TRACE");
        return !value.empty() && value != L"0";
    }();
    return on;
}

std::wstring directory() {
    std::wstring dir = env(L"MYDM_DOWNLOAD_TRACE_DIR");
    if (dir.empty()) dir = env(L"LOCALAPPDATA") + L"\\MyDM";
    return dir;
}

void append(const std::string& line) {
    if (!enabled()) return;
    std::lock_guard<std::mutex> lock(mutex);
    if (file == INVALID_HANDLE_VALUE) {
        open_path = directory() + L"\\download-trace.log";
        CreateDirectoryW(directory().c_str(), nullptr);
        file = CreateFileW(open_path.c_str(), FILE_APPEND_DATA,
                           FILE_SHARE_READ | FILE_SHARE_WRITE, nullptr,
                           OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
        if (file == INVALID_HANDLE_VALUE) return;
    }
    LARGE_INTEGER size{};
    if (GetFileSizeEx(file, &size) &&
        static_cast<unsigned long long>(size.QuadPart) + line.size() >
            kMaxTraceBytes) {
        CloseHandle(file);
        file = INVALID_HANDLE_VALUE;
        MoveFileExW(open_path.c_str(), (open_path + L".1").c_str(),
                    MOVEFILE_REPLACE_EXISTING);
        file = CreateFileW(open_path.c_str(), FILE_APPEND_DATA,
                           FILE_SHARE_READ | FILE_SHARE_WRITE, nullptr,
                           OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
        if (file == INVALID_HANDLE_VALUE) return;
    }
    DWORD written = 0;
    WriteFile(file, line.data(), DWORD(line.size()), &written, nullptr);
}
} // namespace trace_io

struct JobTrace {
    static constexpr int kMaxWorkers = 32;
    long long job = 0;
    ULONGLONG started = 0;
    std::function<long long()> read_bytes;
    std::atomic<long long> live_bytes{-1};
    std::atomic<int> worker_count{0};
    std::array<std::atomic<long long>, kMaxWorkers> worker_bytes{};
    std::atomic<long long> mutex_wait_ms{0};
    std::atomic<long long> flush_ms{0}, flush_count{0};
    std::atomic<long long> checkpoint_ms{0}, checkpoint_count{0};
    std::atomic<long long> connects{0}, splits{0};
    std::atomic<long long> buffered_peak{0};
    std::atomic<unsigned long long> last_commit{0};
    std::atomic<long long> max_commit_gap_ms{0};
    std::array<std::atomic<long long>, 7> statuses{};
    std::atomic<int> phase{0}, attempt{0};
    std::mutex durations_mutex;
    std::vector<unsigned long long> flush_durations, checkpoint_durations;

    std::mutex wait_mutex;
    std::condition_variable wait_cv;
    bool running = true;
    std::thread sampler;
    std::vector<download_trace::Sample> samples;

    JobTrace(long long id, std::function<long long()> bytes)
        : job(id), started(GetTickCount64()), read_bytes(std::move(bytes)) {
        for (auto& value : worker_bytes) value.store(0);
        for (auto& value : statuses) value.store(0);
        sampler = std::thread([this] { sample_loop(); });
    }
    ~JobTrace() { finish(); }
    JobTrace(const JobTrace&) = delete;
    JobTrace& operator=(const JobTrace&) = delete;

    long long bytes_now() {
        const long long live = live_bytes.load();
        if (live >= 0) return live;
        return read_bytes ? read_bytes() : 0;
    }
    void begin_live(long long done) {
        live_bytes.store(done);
        last_commit.store(GetTickCount64());
    }
    void add_live(long long count) {
        if (live_bytes.load() >= 0) live_bytes.fetch_add(count);
    }
    void reset_live() { live_bytes.store(0); }
    void record_flush(unsigned long long duration) {
        flush_ms.fetch_add(static_cast<long long>(duration));
        flush_count.fetch_add(1);
        std::lock_guard<std::mutex> lock(durations_mutex);
        if (flush_durations.size() < 65536) flush_durations.push_back(duration);
    }
    void record_checkpoint(unsigned long long duration) {
        checkpoint_ms.fetch_add(static_cast<long long>(duration));
        checkpoint_count.fetch_add(1);
        std::lock_guard<std::mutex> lock(durations_mutex);
        if (checkpoint_durations.size() < 65536)
            checkpoint_durations.push_back(duration);
    }
    void record_status(int http_status, unsigned long win32_error) {
        const auto cls = download_trace::classify_status(http_status, win32_error);
        statuses[static_cast<int>(cls)].fetch_add(1);
    }
    void set_phase(int kind, int number) { phase.store(kind); attempt.store(number); }
    static void raise(std::atomic<long long>& target, long long value) {
        long long seen = target.load();
        while (value > seen &&
               !target.compare_exchange_weak(seen, value)) {}
    }
    void note_buffered(long long value) { raise(buffered_peak, value); }
    void note_commit(unsigned long long now) {
        unsigned long long previous = last_commit.load();
        if (previous == 0) {
            last_commit.store(now);
            return;
        }
        const long long gap = static_cast<long long>(now - previous);
        raise(max_commit_gap_ms, gap);
        last_commit.store(now);
    }

    std::string delta_line(ULONGLONG now, std::array<long long, kMaxWorkers>& last,
                           long long& last_mutex, long long& last_flush,
                           long long& last_flush_n, long long& last_ckpt,
                           long long& last_ckpt_n, long long& last_ui) {
        const long long bytes = bytes_now();
        const int workers = worker_count.load();
        std::string line = "sample job=" + std::to_string(job) +
            " t=" + std::to_string(now - started) +
            " bytes=" + std::to_string(bytes) + " dw=";
        for (int i = 0; i < workers && i < kMaxWorkers; ++i) {
            const long long value = worker_bytes[i].load();
            if (i) line += ",";
            line += std::to_string(value - last[i]);
            last[i] = value;
        }
        line += " workers=" + std::to_string(workers);
        const long long mutex = mutex_wait_ms.load();
        const long long flush = flush_ms.load(), flush_n = flush_count.load();
        const long long ckpt = checkpoint_ms.load(), ckpt_n = checkpoint_count.load();
        const long long ui = trace_io::ui_posts.load();
        line += " mutex_ms=" + std::to_string(mutex - last_mutex);
        line += " flush_ms=" + std::to_string(flush - last_flush) +
                " flush_n=" + std::to_string(flush_n - last_flush_n);
        line += " ckpt_ms=" + std::to_string(ckpt - last_ckpt) +
                " ckpt_n=" + std::to_string(ckpt_n - last_ckpt_n);
        line += " conn=" + std::to_string(connects.load());
        line += " split=" + std::to_string(splits.load());
        line += " phase=" + std::to_string(phase.load()) +
                " attempt=" + std::to_string(attempt.load());
        for (int i = 0; i < 7; ++i)
            if (statuses[i].load())
                line += std::string(" s_") +
                    download_trace::status_class_name(
                        static_cast<download_trace::StatusClass>(i)) +
                    "=" + std::to_string(statuses[i].load());
        line += " step_down=" + std::to_string(trace_io::host_step_downs.load()) +
                " step_up=" + std::to_string(trace_io::host_step_ups.load());
        line += " mid_refresh=" +
                std::to_string(trace_io::mid_run_refreshes.load());
        line += " ui=" + std::to_string(ui - last_ui) + "\n";
        last_mutex = mutex;
        last_flush = flush;
        last_flush_n = flush_n;
        last_ckpt = ckpt;
        last_ckpt_n = ckpt_n;
        last_ui = ui;
        return line;
    }

    void sample_loop() {
        std::array<long long, kMaxWorkers> last{};
        for (int i = 0; i < kMaxWorkers; ++i)
            last[i] = worker_bytes[i].load();
        long long last_mutex = mutex_wait_ms.load();
        long long last_flush = flush_ms.load(), last_flush_n = flush_count.load();
        long long last_ckpt = checkpoint_ms.load();
        long long last_ckpt_n = checkpoint_count.load();
        long long last_ui = trace_io::ui_posts.load();
        std::unique_lock<std::mutex> lock(wait_mutex);
        while (running) {
            if (wait_cv.wait_for(lock, std::chrono::milliseconds(250),
                                 [this] { return !running; }))
                break;
            lock.unlock();
            const ULONGLONG now = GetTickCount64();
            const long long bytes = bytes_now();
            samples.push_back({now - started, static_cast<unsigned long long>(std::max(0LL, bytes))});
            trace_io::append(delta_line(now, last, last_mutex, last_flush,
                                        last_flush_n, last_ckpt, last_ckpt_n,
                                        last_ui));
            lock.lock();
        }
    }

    void finish() {
        {
            std::lock_guard<std::mutex> lock(wait_mutex);
            if (!running) return;
            running = false;
        }
        wait_cv.notify_all();
        if (sampler.joinable()) sampler.join();
        const ULONGLONG now = GetTickCount64();
        const ULONGLONG elapsed = now - started;
        if (last_commit.load() != 0)
            raise(max_commit_gap_ms,
                  static_cast<long long>(now - last_commit.load()));
        const long long bytes = std::max(0LL, bytes_now());
        const auto stalls = download_trace::stall_stats(samples, 500);
        std::vector<unsigned long long> flushes, ckpts;
        {
            std::lock_guard<std::mutex> lock(durations_mutex);
            flushes = flush_durations;
            ckpts = checkpoint_durations;
        }
        std::string line = "summary job=" + std::to_string(job) +
            " ms=" + std::to_string(elapsed) +
            " bytes=" + std::to_string(bytes) +
            " bps=" + std::to_string(static_cast<long long>(
                download_trace::average_speed(static_cast<unsigned long long>(bytes),
                                             elapsed))) +
            " stalls=" + std::to_string(stalls.stalls) +
            " stalled_ms=" + std::to_string(stalls.stalled_ms) +
            " conn=" + std::to_string(connects.load()) +
            " split=" + std::to_string(splits.load()) +
            " buffered_peak=" + std::to_string(buffered_peak.load()) +
            " max_commit_gap_ms=" + std::to_string(max_commit_gap_ms.load()) +
            " flush_p50=" + std::to_string(download_trace::percentile(flushes, 50)) +
            " flush_p95=" + std::to_string(download_trace::percentile(flushes, 95)) +
            " flush_max=" + std::to_string(download_trace::percentile(flushes, 100)) +
            " ckpt_p95=" + std::to_string(download_trace::percentile(ckpts, 95)) +
            " mid_refresh=" +
                std::to_string(trace_io::mid_run_refreshes.load());
        for (int i = 0; i < 7; ++i) {
            const auto cls = static_cast<download_trace::StatusClass>(i);
            if (cls != download_trace::StatusClass::s4xx &&
                cls != download_trace::StatusClass::s5xx &&
                cls != download_trace::StatusClass::network)
                continue;
            if (statuses[i].load())
                line += std::string(" failed_") +
                    download_trace::status_class_name(cls) +
                    "=" + std::to_string(statuses[i].load());
        }
        line += "\n";
        trace_io::append(line);
    }
};

std::wstring url_host(const std::wstring& url);

// Result of the one bounded probe a waiting refresh runs for a capture.  It
// carries only the decision and the display facts the prompts show.
struct RefreshProbeResult {
    long long capture_id = 0;
    // The exact row version this probe was run for.  A result is applied only
    // while the row still has this identity.
    RefreshIdentity identity;
    long long wait_task = 0;
    refresh_offer::Decision decision;
    std::wstring server_name;
    std::wstring job_name;
    long long capture_size = -1;
    long long job_size = 0;
    long long job_done = 0;
    std::wstring content_type;
    std::wstring job_extension;
    std::wstring capture_extension;
};

struct App;

bool open_progress_window_for_job(App* app, Store& native, const Row& row,
                                  bool activate, bool minimized = false);
void present_progress_window(App* app, long long task_id);

struct App {
    HWND window = nullptr, list = nullptr, input = nullptr, add = nullptr,
          resume = nullptr, pause = nullptr, tree = nullptr, details = nullptr,
          status = nullptr, open = nullptr, folder_button = nullptr, remove = nullptr,
          start_queue = nullptr, stop_queue = nullptr, stop_all_button = nullptr,
          search = nullptr, search_label = nullptr,
           clear_button = nullptr, grabber_button = nullptr,
           options_button = nullptr, scheduler_button = nullptr,
           friend_button = nullptr, hovered_toolbar_button = nullptr;
    bool header_subclassed = false;
    HWND header_hwnd = nullptr;
    HMENU concurrency_menu = nullptr, queue_menu = nullptr;
    HMENU start_queue_menu = nullptr, stop_queue_menu = nullptr,
          arrange_menu = nullptr;
    // Named targets captured when a Start/Stop queue popup is populated, so a
    // menu command cannot retarget a different queue if the queue list changes
    // while the menu is open (Python closes over the queue name).
    std::vector<std::wstring> queue_menu_targets;
    // Target captured by the sidebar context menu (Python binds the clicked
    // queue/project name into each command closure).
    std::wstring sidebar_menu_target;
    SidebarFilter::Kind sidebar_menu_kind = SidebarFilter::Kind::all;
    HWND start_queue_picker = nullptr, stop_queue_picker = nullptr,
         categories_label = nullptr;
    std::wstring active_queue;
    bool show_categories = true;
    bool show_details = false;
    int queue_picker_width = 16;
    std::wstring native_path, legacy_path, folder, query, find_term;
    std::wstring last_details, last_status;
    // Notification-area icon. The main window receives the callback messages,
    // so no extra thread or hidden window is needed. Jobs already completed at
    // startup are pre-seeded so they are not announced again on every launch.
    NOTIFYICONDATAW tray{};
    std::unordered_set<long long> notified;
    bool completion_notifications = true;
    bool tray_ok = false;
    bool exiting = false;
    bool dark_theme = true;
    struct ThemeBrushes {
        HBRUSH bg = nullptr, header = nullptr, row = nullptr;
        HBRUSH toolbar = nullptr, edge = nullptr;
        void clear() {
            for (HBRUSH* brush : {&bg, &header, &row, &toolbar, &edge}) {
                if (*brush) DeleteObject(*brush);
                *brush = nullptr;
            }
        }
        ~ThemeBrushes() { clear(); }
    } brushes;
    std::vector<HWND> done_windows;
    HWND grabber_window = nullptr;
    HWND refresh_wait_window = nullptr;
    HWND refresh_received_window = nullptr;
    bool refresh_offer_active = false;
    // Interactive Refresh Address wait (S4, Python RefreshWait): one active
    // wait at a time.  The mutex guards it because the capture host pipe
    // thread consults it; the same state is mirrored into native_settings
    // for the separate host process.
    std::mutex refresh_wait_mutex;
    refresh_wait::Wait refresh_wait;
    bool refresh_wait_scanning = false;
    // Keyed by row id, valued by the row version the entry was decided for.
    std::unordered_map<long long, RefreshIdentity> refresh_rejected;
    // One bounded classification probe per capture, off the UI thread.
    std::mutex refresh_probe_mutex;
    std::unordered_map<long long, RefreshIdentity> refresh_probing;
    std::unordered_map<long long, RefreshProbeResult> refresh_probe_results;
    HWND add_dialog_window = nullptr;
    // Stage-L: per-task progress windows, drop target, site logins (DPAPI),
    // toolbar customization and update-check state.
    std::map<long long, ui_dialogs2::ProgressWindow> progress_windows;
    // Jobs whose progress window auto-open is held back until the user
    // dismisses the "New link received" receipt.
    std::unordered_set<long long> deferred_progress;
    // Taskbar progress for each open progress window. The window's own
    // taskbar button carries the bar, so it disappears with the window.
    ITaskbarList3* taskbar = nullptr;
    ITaskbarList3* taskbar_list() {
        if (!taskbar && SUCCEEDED(CoCreateInstance(
                CLSID_TaskbarList, nullptr, CLSCTX_INPROC_SERVER,
                IID_ITaskbarList3, reinterpret_cast<void**>(&taskbar)))) {
            if (FAILED(taskbar->HrInit())) {
                taskbar->Release();
                taskbar = nullptr;
            }
        }
        return taskbar;
    }
    void set_taskbar_progress(HWND hwnd, double percent, bool paused,
                              bool finished) {
        if (!hwnd || !IsWindow(hwnd)) return;
        ITaskbarList3* list = taskbar_list();
        if (!list) return;
        if (finished) {
            list->SetProgressState(hwnd, TBPF_NOPROGRESS);
            return;
        }
        list->SetProgressState(hwnd, paused ? TBPF_PAUSED : TBPF_NORMAL);
        int value = static_cast<int>(std::clamp(percent, 0.0, 100.0) * 100.0);
        list->SetProgressValue(hwnd, static_cast<ULONGLONG>(value), 10000);
    }
    // In-memory Connecting / Send GET overlay (never persisted). kind: 0 none,
    // 1 connecting, 2 send_get. baseline is row.done when the attempt began, so
    // the overlay hides once payload bytes arrive.
    struct ConnectPhase { int kind = 0; int attempt = 0; int max = 0; long long baseline = 0; };
    std::mutex connect_phase_mutex;
    std::map<long long, ConnectPhase> connect_phases;
    void set_connect_phase(long long id, int kind, int attempt = 0, int max = 0,
                           long long baseline = -1) {
        std::lock_guard<std::mutex> lock(connect_phase_mutex);
        auto it = connect_phases.find(id);
        ConnectPhase next{kind, attempt, max,
            baseline >= 0 ? baseline : (it != connect_phases.end() ? it->second.baseline : 0)};
        if (it != connect_phases.end() && it->second.kind == next.kind &&
            it->second.attempt == next.attempt && it->second.max == next.max &&
            it->second.baseline == next.baseline)
            return;
        if (kind == 0) connect_phases.erase(id); else connect_phases[id] = next;
        post_updated();
    }
    ConnectPhase connect_phase(long long id) {
        std::lock_guard<std::mutex> lock(connect_phase_mutex);
        auto it = connect_phases.find(id);
        return it == connect_phases.end() ? ConnectPhase{} : it->second;
    }
    static std::wstring connect_phase_text(const ConnectPhase& phase) {
        if (phase.kind == 1) return L"Connecting\u2026";
        if (phase.kind == 2) {
            if (phase.attempt <= 1) return L"Send GET";
            std::wstring text = L"Send GET (" + std::to_wstring(phase.attempt) +
                                L"/" + std::to_wstring(phase.max) + L")";
            return text;
        }
        if (phase.kind == 3) return L"Refreshing link\u2026";
        if (phase.kind == 4)
            return L"Waiting (server busy) - retrying in " +
                   std::to_wstring(phase.attempt) + L" s";
        return L"";
    }
    ui_dialogs2::DropTargetWindow drop_window;
    std::vector<credential_store::CredentialEntry> site_logins;
    std::vector<std::wstring> toolbar_order;
    std::vector<std::wstring> toolbar_visible;
    double toolbar_scale = 1.0;
    bool update_check_started = false;
    std::unordered_map<long long, std::wstring> last_statuses;
    // Terminal-error popup bookkeeping (Python _error_shown/_resumed_for_error):
    // one popup per failed attempt, and a refresh offer only when the user
    // explicitly resumed this job.
    std::unordered_set<long long> error_shown;
    std::unordered_set<long long> resumed_for_error;
    // Error prompts are shown from WM_UPDATED after refresh()/advance_queue()
    // finish, never from inside refresh_progress() (a prompt may open another
    // refresh through the Refresh Address command).
    std::vector<long long> pending_error_prompts;
    // The first progress tick seeds error_shown for rows already in error
    // at startup so they never pop a dialog unbidden.
    bool error_rows_seeded = false;
    bool ui_test_mode = false;
    RateLimiter limiter;
    // Phase 0 trace registry: one JobTrace per running job, only when the
    // MYDM_DOWNLOAD_TRACE switch is on. Workers look it up by job id.
    std::mutex trace_mutex;
    std::unordered_map<long long, std::shared_ptr<JobTrace>> traces;
    std::shared_ptr<JobTrace> start_trace(long long id) {
        if (!trace_io::enabled()) return {};
        auto trace = std::make_shared<JobTrace>(id, [this, id] {
            Store db(native_path);
            Row row = db.find(id);
            return row.id == id ? row.done : 0;
        });
        std::lock_guard<std::mutex> lock(trace_mutex);
        traces[id] = trace;
        return trace;
    }
    void stop_trace(long long id) {
        std::shared_ptr<JobTrace> trace;
        {
            std::lock_guard<std::mutex> lock(trace_mutex);
            auto it = traces.find(id);
            if (it == traces.end()) return;
            trace = std::move(it->second);
            traces.erase(it);
        }
        trace->finish();
    }
    JobTrace* trace_for(long long id) {
        if (!trace_io::enabled()) return nullptr;
        std::lock_guard<std::mutex> lock(trace_mutex);
        auto it = traces.find(id);
        return it == traces.end() ? nullptr : it->second.get();
    }
    // H5 session pressure history: counts and timestamps per host only.
    std::mutex host_limit_mutex;
    std::unordered_map<std::wstring, download_tuning::HostPressure> host_pressure;
    int adaptive_host_limit(const std::wstring& host) {
        std::lock_guard<std::mutex> lock(host_limit_mutex);
        auto it = host_pressure.find(host);
        return it == host_pressure.end() ? 0 : it->second.ceiling;
    }
    void note_host_pressure(const std::wstring& url, int http_status,
                            unsigned long win32_error, bool server_busy,
                            bool expiry_class, int active, int configured) {
        const std::wstring host = url_host(url);
        if (host.empty()) return;
        const auto kind = download_tuning::classify_pressure(
            http_status, server_busy, expiry_class, win32_error);
        std::lock_guard<std::mutex> lock(host_limit_mutex);
        auto& state = host_pressure[host];
        const int before = state.ceiling;
        const int after = download_tuning::apply_connection_event(
            state, configured, active, kind, GetTickCount64());
        if (after < (before > 0 ? before : configured))
            trace_io::host_step_downs.fetch_add(1);
        else if (before > 0 && after > before)
            trace_io::host_step_ups.fetch_add(1);
    }
    // H4/Part 4: a host that answers two probes with the same total but a
    // different validator is remembered as unstable for this session only.
    std::mutex validator_host_mutex;
    std::unordered_map<std::wstring, std::wstring> host_validators;
    std::unordered_set<std::wstring> unstable_validator_hosts;
    void remember_host_validator(const std::wstring& host,
                                 const std::wstring& validator) {
        if (host.empty() || validator.empty()) return;
        std::lock_guard<std::mutex> lock(validator_host_mutex);
        auto it = host_validators.find(host);
        if (it == host_validators.end()) host_validators[host] = validator;
        else if (it->second != validator) unstable_validator_hosts.insert(host);
    }
    bool validators_unstable(const std::wstring& host) {
        std::lock_guard<std::mutex> lock(validator_host_mutex);
        return unstable_validator_hosts.count(host) != 0;
    }
    // An adopted link is a fresh session for that host: drop its remembered
    // validator/no-range evidence so the next resume probes honestly.
    void forget_host_memory(const std::wstring& host) {
        if (host.empty()) return;
        std::lock_guard<std::mutex> lock(validator_host_mutex);
        host_validators.erase(host);
        unstable_validator_hosts.erase(host);
    }
    // Periodic recovery: called from the UI refresh, steps a host back up
    // after a quiet period and drops fully recovered entries.
    void decay_host_limits() {
        std::lock_guard<std::mutex> lock(host_limit_mutex);
        const ULONGLONG now = GetTickCount64();
        for (auto it = host_pressure.begin(); it != host_pressure.end();) {
            auto& state = it->second;
            if (state.configured <= 0) { ++it; continue; }
            const int before = state.ceiling;
            download_tuning::apply_connection_event(
                state, state.configured, 0, download_tuning::PressureKind::none,
                now);
            if (before > 0 && state.ceiling > before)
                trace_io::host_step_ups.fetch_add(1);
            if (state.ceiling == 0) it = host_pressure.erase(it);
            else ++it;
        }
    }
    // C1: mid-download refresh gate, one entry per job, in memory only.
    // Entries are dropped when the job completes or is deleted, so a restart
    // (empty map) allows one refresh again.
    std::mutex refresh_gate_mutex;
    std::unordered_map<long long, download_tuning::RefreshGate> refresh_gates;
    bool allow_refresh(long long id, long long done) {
        std::lock_guard<std::mutex> lock(refresh_gate_mutex);
        return download_tuning::refresh_allowed(refresh_gates[id], done,
                                                GetTickCount64());
    }
    void note_refresh(long long id, long long done) {
        std::lock_guard<std::mutex> lock(refresh_gate_mutex);
        download_tuning::note_refresh(refresh_gates[id], done,
                                      GetTickCount64());
    }
    void forget_refresh(long long id) {
        std::lock_guard<std::mutex> lock(refresh_gate_mutex);
        refresh_gates.erase(id);
    }
    // H7: coalesce WM_UPDATED app-wide. Terminal transitions pass force=true
    // so the final state is never dropped; the 10 s UI timer is the backstop.
    std::atomic<ULONGLONG> last_updated_post{0};
    void post_updated(bool force = false) {
        if (!window) return;
        const ULONGLONG now = GetTickCount64();
        ULONGLONG seen = last_updated_post.load();
        for (;;) {
            if (!force && seen != 0 &&
                now - seen < download_tuning::kUiUpdateCoalesceMs)
                return;
            if (last_updated_post.compare_exchange_weak(seen, now)) break;
        }
        trace_io::ui_posts.fetch_add(1);
        PostMessageW(window, WM_UPDATED, 0, 0);
    }
    std::vector<Store::QueueInfo> queues;
    std::shared_ptr<SyncCheckState> sync_state = std::make_shared<SyncCheckState>();
    std::unordered_set<long long> resume_override;
    std::map<long long, bool> pending_removals;
    bool finishing_removals = false;
    // File Info prompt protocol (capture_prompt_service.h): the host process
    // persists 'awaiting' placeholder rows in the shared DB; this UI process
    // polls for them, posts each to the local PromptRequestQueue, drains one
    // at a time and shows ui_dialogs::show_file_info_dialog on the UI thread.
    capture_prompt_service::PromptRequestQueue prompt_queue;
    bool prompting_file_info = false;
    std::unordered_set<long long> prompting_ids;
    std::wstring user_agent = L"MyDM Native Preview/0.1";
    std::wstring proxy_url, proxy_bypass, temp_dir;
    // Python server_file_date / ignore_last_modified (app/main.py:3309-3344).
    bool use_server_date = false;
    bool ignore_last_modified = false;
    std::wstring sort_key = L"added";  // Python sort keys (12)
    bool sort_ascending = true;
    // Python 7-column model (app/main.py COLUMNS): col_order holds key
    // indexes in stored order (name forced first, desc forced last);
    // col_visible is the stored visibility (desc display is forced on,
    // replicating Python's _layout_columns quirk).
    int col_order[7] = {0, 1, 2, 3, 4, 5, 6};
    int col_widths[7] = {210, 65, 60, 60, 75, 80, 180};
    bool col_visible[7] = {true, true, true, true, true, true, true};
    std::unordered_map<long long, std::wstring> held_size, held_rate, held_eta;
    std::vector<Row> shown;
    // S10b: files currently offered to an Explorer drag-out (empty outside a
    // synchronous DoDragDrop call).
    std::vector<DraggedFile> dragged_files;
    struct Sample { long long done = 0, rate = 0; ULONGLONG tick = 0; };
    std::unordered_map<long long, Sample> samples;
    SidebarFilter filter;
    SidebarCategories sidebar_categories;
    std::vector<SidebarEntry> sidebar_entries;
    bool sidebar_rebuilding = false;
    HIMAGELIST tree_images = nullptr, list_images = nullptr;
    int icon_pixel_size = 0;
    int dpi = 96;
    std::unordered_map<std::wstring, int> row_icon_cache;
    bool queue_running = false;
    bool schedule_startup_pending = true;  // one-shot start_on_startup pass
    int max_concurrent = 3;
    int default_threads = 8;  // Options "threads" for newly added jobs
    // Python double_click_action (default "properties"); native historically
    // opened the file, so "file" is also accepted from persisted settings.
    std::wstring double_click_action = L"properties";
    // Every active job owns a thread and a stop token. Jobs are detached from
    // the UI only after they report completion, so closing the window cannot
    // leave a worker writing into a destroyed App.
    struct Job {
        std::thread thread;
        std::shared_ptr<std::atomic<bool>> stop =
            std::make_shared<std::atomic<bool>>(false);
        std::atomic<bool> done{false};
        std::wstring queue;
        int max_retries = 0;
    };
    std::mutex jobs_mutex;
    std::unordered_map<long long, std::unique_ptr<Job>> jobs;
    std::atomic<int> active{0};
    std::atomic<bool> shutdown{false};
    ~App() {
        shutdown = true;
        stop_all();
        join_all();
        if (taskbar) {
            taskbar->Release();
            taskbar = nullptr;
        }
    }
    bool busy() const { return active.load() > 0; }
    int active_in_queue(const std::wstring& name) {
        std::lock_guard<std::mutex> lock(jobs_mutex);
        int count = 0;
        for (const auto& entry : jobs)
            if (entry.second->queue == name) ++count;
        return count;
    }
    bool is_running(long long id) {
        std::lock_guard<std::mutex> lock(jobs_mutex);
        return jobs.count(id) != 0;
    }
    void stop_all() {
        std::lock_guard<std::mutex> lock(jobs_mutex);
        for (auto& entry : jobs) entry.second->stop->store(true);
    }
    // Stops one job without touching the queue: the other workers continue and
    // the scheduler may fill the freed slot with the next queued job.
    bool pause_job(long long id) {
        std::lock_guard<std::mutex> lock(jobs_mutex);
        auto it = jobs.find(id);
        if (it == jobs.end()) return false;
        it->second->stop->store(true);
        return true;
    }
    void reap() {
        std::vector<std::unique_ptr<Job>> finished;
        {
            std::lock_guard<std::mutex> lock(jobs_mutex);
            for (auto it = jobs.begin(); it != jobs.end();) {
                if (it->second->done.load()) {
                    finished.push_back(std::move(it->second));
                    it = jobs.erase(it);
                } else {
                    ++it;
                }
            }
        }
        for (auto& job : finished)
            if (job->thread.joinable()) job->thread.join();
    }
    void join_all() {
        std::vector<std::unique_ptr<Job>> all;
        {
            std::lock_guard<std::mutex> lock(jobs_mutex);
            for (auto& entry : jobs) all.push_back(std::move(entry.second));
            jobs.clear();
        }
        for (auto& job : all)
            if (job->thread.joinable()) job->thread.join();
    }
    std::wstring work_suffix(const Row& row) const {
        // Never truncate, rename or delete the Python app's .part/.media
        // during an imported job's first start or a later native resume.
        return row.legacy_key.empty() ? L"" : L".mydm-native-" + std::to_wstring(row.id);
    }
    // Legacy Python-style work-file path (temp_dir + filename). Kept for
    // ADOPTION of pre-S8 partials and for display when no identity is stored.
    std::wstring legacy_partial_path(const Row& row) const {
        auto base = temp_dir.empty() ? row.path : temp_dir + L"\\" + row.filename;
        return base + work_suffix(row) + L".part";
    }
    // Authoritative work-file path: a persisted identity always wins, so a
    // temp_dir change can never orphan a paused/error job.
    std::wstring partial_path(const Row& row) const {
        // Read-only/display resolution: a stored identity always wins. With
        // temp_dir set an unstored row must NOT resolve to the shared legacy
        // name -- another job with the same filename may own that file, and
        // destructive callers would recycle/delete it. Destructive flows use
        // row.partial_path directly; ensure_partial_path() adopts legacy
        // bytes only after the ownership checks.
        if (!row.partial_path.empty()) return row.partial_path;
        if (!temp_dir.empty()) return L"";
        return legacy_partial_path(row);  // row.path is unique per job
    }
    // Persist the identity BEFORE creating the file: adopt an existing
    // legacy partial when nobody else owns it (never lose resume bytes),
    // otherwise use a unique per-job folder so equal filenames in different
    // folders cannot collide.
    bool ensure_partial_path(Row& row, Store& db) {
        if (!row.partial_path.empty()) {
            const size_t slash = row.partial_path.find_last_of(L"\\/");
            if (slash != std::wstring::npos)
                CreateDirectoryW(row.partial_path.substr(0, slash).c_str(),
                                 nullptr);
            return true;
        }
        const std::wstring legacy = legacy_partial_path(row);
        const bool legacy_exists =
            GetFileAttributesW(legacy.c_str()) != INVALID_FILE_ATTRIBUTES;
        const std::wstring chosen = queue_persistence::choose_partial_path(
            row.partial_path, temp_dir, row.path, row.filename,
            work_suffix(row), row.id, legacy_exists,
            db.partial_path_taken(row.id, legacy));
        if (!db.set_partial_path(row.id, chosen)) return false;
        row.partial_path = chosen;
        const size_t slash = chosen.find_last_of(L"\\/");
        if (slash != std::wstring::npos)
            CreateDirectoryW(chosen.substr(0, slash).c_str(), nullptr);
        return true;
    }
    const Row* selected() const {
        int index = ListView_GetNextItem(list, -1, LVNI_SELECTED);
        return index >= 0 && size_t(index) < shown.size()
            ? &shown[size_t(index)] : nullptr;
    }
    // Python _queue_target (app/main.py:3291-3297): the sidebar-selected
    // queue, then the selected job's queue, then Default.
    std::wstring queue_target() const {
        if (!active_queue.empty()) return active_queue;
        if (const Row* row = selected())
            if (!row->queue.empty()) return row->queue;
        return L"Default";
    }
    bool queue_is_running(const std::wstring& name) const {
        for (const auto& info : queues)
            if (info.name == name) return info.running;
        return false;
    }
    // All selected native (non-legacy) job ids, in list order (Task 7
    // multi-select). Falls back to the single selected row's id.
    std::vector<long long> selected_ids() const {
        std::vector<long long> ids;
        for (int index = ListView_GetNextItem(list, -1, LVNI_SELECTED);
             index >= 0;
             index = ListView_GetNextItem(list, index, LVNI_SELECTED)) {
            if (size_t(index) < shown.size() && !shown[index].legacy &&
                shown[index].id)
                ids.push_back(shown[index].id);
        }
        if (ids.empty()) {
            if (const Row* row = selected())
                if (!row->legacy && row->id) ids.push_back(row->id);
        }
        return ids;
    }
    bool can_remove_selection() const {
        for (int i = ListView_GetNextItem(list, -1, LVNI_SELECTED); i >= 0;
             i = ListView_GetNextItem(list, i, LVNI_SELECTED)) {
            if (size_t(i) >= shown.size()) continue;
            const auto& row = shown[i];
            if (row.legacy ? !row.legacy_key.empty()
                           : row.id && !pending_removals.count(row.id)) return true;
        }
        return false;
    }
    void selection_changed() {
        const Row* row = selected();
        std::wstring info = row
            ? row->filename + L"  |  " + row->status + L"  |  " +
              format_bytes(row->done) + L" / " +
              (row->size ? format_bytes(row->size) : L"unknown") +
              L"\r\n" + (row->legacy ? L"Existing app (read-only)" : L"Native preview") +
              L"  |  " + row->path +
              (row->legacy ? L"" : L"\r\n" + row->url)
            : L"Select a download to see its details. Existing app records are read-only.";
        if (info != last_details) {
            SetWindowTextW(details, info.c_str());
            last_details = info;
        }
        bool running = row && !row->legacy && is_running(row->id);
        EnableWindow(open, row && row->status == L"completed");
        EnableWindow(folder_button, row != nullptr);
        EnableWindow(remove, can_remove_selection());
        EnableWindow(pause, running);
        EnableWindow(resume, row && !row->legacy && !running &&
            (row->status == L"paused" || row->status == L"error") &&
            active.load() < max_concurrent);
    }
    void refresh() {
        decay_host_limits();
        std::unordered_set<long long> selected_native;
        std::unordered_set<std::string> selected_history;
        int focus_index = ListView_GetNextItem(list, -1, LVNI_FOCUSED);
        for (int i = ListView_GetNextItem(list, -1, LVNI_SELECTED); i >= 0;
             i = ListView_GetNextItem(list, i, LVNI_SELECTED)) {
            if (size_t(i) >= shown.size()) continue;
            const auto& row = shown[i];
            if (row.legacy) selected_history.insert(row.legacy_key);
            else selected_native.insert(row.id);
        }
        std::vector<Row> previous = std::move(shown);
        Store native(native_path), legacy(legacy_path, true);
        queues = native.queues();
        if (queues.empty()) queues.push_back({L"Default", max_concurrent, 0, true, L""});
        auto all = native.rows();
        auto old = legacy.rows(true);
        if (!old.empty()) {
            auto hidden = native.hidden_history();
            std::erase_if(old, [&](const Row& row) {
                return hidden.count(row.legacy_key) != 0;
            });
        }
        refresh_sidebar_dynamic(this, native, all);
        // Legacy rows have no native job ID. Feed them to the stable sort
        // oldest first so identical timestamps retain insertion order.
        all.insert(all.end(), old.rbegin(), old.rend());
        // A category changes the list, not the lifetime of a download's
        // progress window. Process both against the unfiltered snapshot.
        check_completions(all);
        refresh_progress(native, all);
        int total_rows = int(all.size());
        std::vector<long long> downloading_ids;
        for (const auto& row : all)
            if (row.status == L"downloading") downloading_ids.push_back(row.id);
        shown.clear();
        for (auto& row : all)
            if (visible_in(row, filter, sidebar_categories) && matches_query(row, query))
                shown.push_back(std::move(row));
        // Python _sorted_tasks (app/main.py:3603-3623): 12 keys, text
        // compared lowercased, stable ascending sort reversed when
        // descending (ties flip too).
        auto rate_of = [&](const Row& r) -> long long {
            return samples.count(r.id) ? samples[r.id].rate : 0;
        };
        auto eta_of = [&](const Row& r) -> long long {
            long long rate = rate_of(r);
            if (rate <= 0) return -1;
            if (r.size <= r.done) return 0;
            return (r.size - r.done) / rate;
        };
        auto date_of = [](const Row& r) -> double {
            return r.last_attempt_at > 0 ? r.last_attempt_at
                 : r.started_at > 0 ? r.started_at : 0;
        };
        std::stable_sort(shown.begin(), shown.end(),
            [&](const Row& a, const Row& b) {
            int result = 0;
            if (sort_key == L"added") {
                result = a.created_at < b.created_at ? -1 :
                         a.created_at > b.created_at ? 1 :
                         (a.id < b.id ? -1 : a.id > b.id ? 1 : 0);
            } else if (sort_key == L"name") {
                result = folded(a.filename).compare(folded(b.filename));
            } else if (sort_key == L"size") {
                result = a.size < b.size ? -1 : a.size > b.size ? 1 : 0;
            } else if (sort_key == L"status") {
                result = folded(a.status).compare(folded(b.status));
            } else if (sort_key == L"eta") {
                long long ea = eta_of(a), eb = eta_of(b);
                result = ea < eb ? -1 : ea > eb ? 1 : 0;
            } else if (sort_key == L"rate") {
                long long ra = rate_of(a), rb = rate_of(b);
                result = ra < rb ? -1 : ra > rb ? 1 : 0;
            } else if (sort_key == L"date") {
                double da = date_of(a), db = date_of(b);
                result = da < db ? -1 : da > db ? 1 : 0;
            } else if (sort_key == L"desc") {
                result = folded(a.description).compare(folded(b.description));
            } else if (sort_key == L"queue") {
                std::wstring qa = a.queue.empty() ? L"Default" : a.queue;
                std::wstring qb = b.queue.empty() ? L"Default" : b.queue;
                result = folded(qa).compare(folded(qb));
            } else if (sort_key == L"path") {
                result = folded(a.path).compare(folded(b.path));
            } else if (sort_key == L"referer") {
                result = folded(referer_from_headers(a.headers)).compare(
                    folded(referer_from_headers(b.headers)));
            } else if (sort_key == L"parent") {
                result = folded(a.source_url).compare(folded(b.source_url));
            }
            return result < 0;
        });
        if (!sort_ascending)
            std::reverse(shown.begin(), shown.end());
        bool rebuild = previous.size() != shown.size() ||
            ListView_GetItemCount(list) != int(shown.size());
        if (!rebuild)
            for (size_t i = 0; i < shown.size(); ++i)
                if (previous[i].id != shown[i].id ||
                    previous[i].legacy != shown[i].legacy ||
                    previous[i].legacy_key != shown[i].legacy_key ||
                    previous[i].path != shown[i].path ||
                    previous[i].filename != shown[i].filename) {
                    rebuild = true;
                    break;
                }
        if (rebuild) ListView_DeleteAllItems(list);
        auto set_cell = [&](int row_index, int column, const std::wstring& value) {
            if (!rebuild) {
                wchar_t current[2048]{};
                ListView_GetItemText(list, row_index, column, current, 2048);
                if (value == current) return;
            }
            ListView_SetItemText(list, row_index, column,
                                 const_cast<wchar_t*>(value.c_str()));
        };
        int index = 0;
        const Row* focused = focus_index >= 0 && size_t(focus_index) < previous.size()
            ? &previous[focus_index] : nullptr;
        // Subitem indexes are the original column indexes: the header order
        // array only changes display position, so cells are written by key
        // index (name=0, size=1, status=2, eta=3, rate=4, date=5, desc=6).
        ULONGLONG now = GetTickCount64();
        for (const auto& row : shown) {
            LVITEMW item{};
            item.mask = LVIF_TEXT | LVIF_PARAM | LVIF_IMAGE;
            item.iItem = index;
            item.pszText = const_cast<wchar_t*>(row.filename.c_str());
            item.lParam = index;
            item.iImage = row_icon_index(this, row);
            if (rebuild) ListView_InsertItem(list, &item);
            else set_cell(index, 0, row.filename);
            // Python _refresh_once cell values (app/main.py:2708-2759):
            // size held-last/blank, status percent while downloading or
            // paused, word ETA, held rate, "%b %d %H:%M" date from the
            // last attempt (falling back to started/created), stored
            // description.
            std::wstring size_text;
            if (row.size > 0) {
                size_text = format_size_py(row.size);
                held_size[row.id] = size_text;
            } else if (held_size.count(row.id)) {
                size_text = held_size[row.id];
            }
            set_cell(index, 1, size_text);
            std::wstring status_text = row.status;
            if (row.status == L"downloading" || row.status == L"paused") {
                double pct = row.size > 0
                    ? std::min(100.0, double(row.done) * 100.0 / double(row.size))
                    : 0.0;
                wchar_t buf[32];
                swprintf(buf, 32, L"%.2f%%", pct);
                status_text = buf;
            }
            // Connecting / Send GET overlay masks the status (and the transient
            // 'error' written between loop passes) until payload bytes arrive.
            if (!row.legacy) {
                ConnectPhase phase = connect_phase(row.id);
                if (phase.kind != 0 && row.status != L"completed" &&
                    (row.done <= phase.baseline || row.status == L"error"))
                    status_text = connect_phase_text(phase);
            }
            if (!row.legacy && pending_removals.count(row.id))
                status_text = L"Removing…";
            set_cell(index, 2, status_text);
            long long rate = 0;
            if (!row.legacy && row.status == L"downloading") {
                Sample& sample = samples[row.id];
                if (sample.tick && row.done > sample.done && now > sample.tick)
                    sample.rate = (row.done - sample.done) * 1000 /
                                  static_cast<long long>(now - sample.tick);
                if (row.done > sample.done || !sample.tick) {
                    sample.done = row.done;
                    sample.tick = now;
                }
                rate = now - sample.tick < 2000 ? sample.rate : 0;
            }
            std::wstring rate_text;
            if (!row.legacy && (row.status == L"downloading" ||
                                row.status == L"paused")) {
                if (rate > 0) {
                    rate_text = format_size_py(rate) + L"/s";
                    held_rate[row.id] = rate_text;
                } else if (held_rate.count(row.id)) {
                    rate_text = held_rate[row.id];
                }
            }
            set_cell(index, 4, rate_text);
            std::wstring eta_text;
            if (!row.legacy && row.status == L"downloading") {
                if (rate > 0 && row.size > row.done) {
                    eta_text = format_eta_py((row.size - row.done) / rate);
                    held_eta[row.id] = eta_text;
                } else if (held_eta.count(row.id)) {
                    eta_text = held_eta[row.id];
                } else {
                    eta_text = L"0 sec";
                }
            } else if (!row.legacy && row.status == L"paused" &&
                       held_eta.count(row.id)) {
                eta_text = held_eta[row.id];
            }
            set_cell(index, 3, eta_text);
            std::wstring date_text;
            {
                // Last Try Date: the persisted last-attempt stamp, falling
                // back to the started/created time for rows that never ran
                // (Python stamps last_attempt_at at attempt start and sorts
                // "date" by it, main.py:3603-3618).
                double stamp = row.last_attempt_at > 0 ? row.last_attempt_at
                               : row.started_at > 0 ? row.started_at
                               : double(row.created_at);
                if (stamp > 0) {
                    std::time_t moment = static_cast<std::time_t>(stamp);
                    std::tm local{};
                    if (localtime_s(&local, &moment) == 0) {
                        wchar_t buf[32];
                        if (wcsftime(buf, 32, L"%b %d %H:%M", &local))
                            date_text = buf;
                    }
                }
            }
            set_cell(index, 5, date_text);
            set_cell(index, 6, row.description);
            if (rebuild && (row.legacy ? selected_history.count(row.legacy_key)
                                       : selected_native.count(row.id)))
                ListView_SetItemState(list, index, LVIS_SELECTED, LVIS_SELECTED);
            if (rebuild && focused && focused->legacy == row.legacy &&
                (row.legacy ? focused->legacy_key == row.legacy_key : focused->id == row.id))
                ListView_SetItemState(list, index, LVIS_FOCUSED, LVIS_FOCUSED);
            ++index;
        }
        // Python status bar (app/main.py:2834-2840): totals over all
        // tasks, summed live speed, global limit when set, capture state.
        // The preview runs no capture IPC, so it honestly reports offline.
        int active_count = int(downloading_ids.size());
        long long speed_sum = 0;
        for (long long id : downloading_ids) {
            auto sample = samples.find(id);
            if (sample != samples.end()) speed_sum += sample->second.rate;
        }
        std::wstring summary =
            std::to_wstring(total_rows) + L" download(s) · " +
            std::to_wstring(active_count) + L" active · " +
            format_size_py(speed_sum) + L"/s";
        if (double limit = limiter.global_rate(); limit > 0)
            summary += L" of " + format_size_py((long long)limit) + L"/s limit";
        summary += L" · Browser capture offline";
        if (summary != last_status) {
            SetWindowTextW(status, summary.c_str());
            last_status = summary;
        }
        // Python queue tiles are always enabled (their popup items carry
        // the per-queue running-state gating instead).
        EnableWindow(start_queue, TRUE);
        EnableWindow(stop_queue, TRUE);
        EnableWindow(stop_all_button, busy());
        selection_changed();
    }
    void refresh_progress(Store& native, const std::vector<Row>& jobs) {
        // Stage-L progress windows: feed every open window per tick and
        // auto-open for running jobs per the progress_view setting
        // ("normal" shows, "minimized" opens hidden, "none" never).
        {
            std::wstring view_setting = native.setting("progress_view");
            bool auto_open = view_setting.empty() || view_setting == L"normal";
            bool minimized = view_setting == L"minimized";
            for (auto it = progress_windows.begin();
                 it != progress_windows.end();) {
                bool found = false;
                for (const Row& row : jobs)
                    if (!row.legacy && row.id == it->first) found = true;
                if (found) ++it;
                else {
                    set_taskbar_progress(it->second.hwnd, 0, false, true);
                    ui_dialogs2::close_progress_window(it->second);
                    it = progress_windows.erase(it);
                }
            }
            // Rows already in error at startup are seeded once so they never
            // pop a dialog unbidden; a user resume/redownload clears the seed.
            if (!error_rows_seeded) {
                error_rows_seeded = true;
                for (const Row& row : jobs)
                    if (!row.legacy && row.id && row.status == L"error" &&
                        !resumed_for_error.count(row.id))
                        error_shown.insert(row.id);
            }
            for (const Row& row : jobs) {
                if (row.legacy || !row.id) continue;
                bool running = is_running(row.id) ||
                    row.status == L"downloading" || row.status == L"probing";
                auto existing = progress_windows.find(row.id);
                if (deferred_progress.count(row.id)) {
                    // The download continues in the background while the
                    // "New link received" receipt is open; its progress window
                    // opens once the user dismisses the receipt.
                    if (existing != progress_windows.end() &&
                        existing->second.hwnd &&
                        IsWindow(existing->second.hwnd)) {
                        ShowWindow(existing->second.hwnd, SW_HIDE);
                        existing->second.visible = false;
                    }
                    continue;
                }
                if (row.status == L"error") {
                    // Python refresh loop: close the progress window if one is
                    // open, then announce the failure exactly once per attempt
                    // even when no window exists (progress_view=none, a closed
                    // window, or an error before the first running tick). The
                    // error_shown marker (cleared on retry/start) dedupes the
                    // popup across every refresh tick. A live worker may still
                    // be running the initial refresh/retry, so only close the
                    // window once that worker has finished and the error
                    // prompt can actually be presented.
                    if (existing != progress_windows.end() && !is_running(row.id)) {
                        set_taskbar_progress(existing->second.hwnd, 0, false, true);
                        ui_dialogs2::close_progress_window(existing->second);
                        progress_windows.erase(existing);
                    }
                    // Defer presentation: a prompt may call back into
                    // refresh() through the Refresh Address command, so it
                    // must run after this refresh pass has finished.
                    if (!is_running(row.id) && !error_shown.count(row.id) &&
                        std::find(pending_error_prompts.begin(),
                                  pending_error_prompts.end(), row.id) ==
                            pending_error_prompts.end())
                        pending_error_prompts.push_back(row.id);
                    continue;
                }
                if (existing == progress_windows.end()) {
                    if (!auto_open || !running) continue;
                    open_progress_window_for_job(this, native, row, false,
                                                 minimized);
                    continue;
                }
                ui_dialogs2::ProgressSnapshot snap;
                snap.url = utf8(row.url);
                snap.filename = utf8(row.filename);
                snap.status = utf8(row.status);
                snap.size = row.size;
                snap.downloaded = row.done;
                snap.progress = row.size > 0
                    ? double(std::min(row.done, row.size)) / double(row.size)
                    : 0.0;
                long long rate = samples.count(row.id)
                    ? samples[row.id].rate : 0;
                snap.speed = double(rate);
                snap.eta = rate > 0 && row.size > row.done
                    ? double(row.size - row.done) / double(rate) : 0.0;
                snap.threads = row.threads > 0 ? row.threads : 1;
                for (const Segment& seg : native.segments(row.id)) {
                    ui_dialogs2::ProgressSegmentInfo info;
                    info.index = seg.index;
                    info.start = seg.start;
                    info.current = seg.current;
                    info.status = seg.current > seg.end ? "done"
                        : (seg.current > seg.start ? "active" : "pending");
                    snap.segments.push_back(std::move(info));
                }
                snap.ranges = !snap.segments.empty();
                ui_dialogs2::refresh_progress_window(existing->second, snap);
                set_taskbar_progress(existing->second.hwnd,
                                     snap.progress * 100.0,
                                     row.status == L"paused", false);
            }
            // A retried/started job loses its marker so a later failure is
            // announced again (Python main.py:2816-2818); a successful
            // completion also ends the resumed-for-error offer.
            for (const Row& row : jobs) {
                if (row.legacy) continue;
                if (row.status != L"error") error_shown.erase(row.id);
                if (row.status == L"completed") resumed_for_error.erase(row.id);
            }
        }
    }
    bool start(long long id);
    void check_completions(const std::vector<Row>& rows);
};

struct Palette {
    COLORREF bg, header, row, row_odd, toolbar, hover, edge;
    COLORREF fg, muted, disabled, accent, blue, selected;
};
Palette palette_for(bool dark) {
    // Live app/theme.py is authoritative; the attached guide uses these
    // values, but its older App/command handlers are not drop-in code.
    return dark
        ? Palette{RGB(0x22, 0x22, 0x22), RGB(0x1d, 0x1d, 0x1d),
                  RGB(0x25, 0x25, 0x25), RGB(0x29, 0x29, 0x29),
                  RGB(0x30, 0x30, 0x30), RGB(0x3d, 0x3d, 0x3d),
                  RGB(0x45, 0x45, 0x45), RGB(0xee, 0xee, 0xee),
                  RGB(0xaa, 0xaa, 0xaa), RGB(0x66, 0x66, 0x66),
                  RGB(0x69, 0xc9, 0x77), RGB(0x4a, 0x9a, 0xd6),
                  RGB(0x2f, 0x6f, 0xb5)}
        : Palette{RGB(0xf8, 0xf8, 0xf8), RGB(0xef, 0xef, 0xef),
                  RGB(0xff, 0xff, 0xff), RGB(0xf4, 0xf5, 0xf7),
                  RGB(0xe4, 0xe4, 0xe4), RGB(0xd8, 0xd8, 0xd8),
                  RGB(0xcf, 0xcf, 0xcf), RGB(0x1e, 0x1e, 0x1e),
                  RGB(0x5e, 0x5e, 0x5e), RGB(0xa3, 0xa3, 0xa3),
                  RGB(0x2e, 0x8b, 0x57), RGB(0x23, 0x74, 0xb8),
                  RGB(0x2b, 0x74, 0xc7)};
}
HFONT ui_font(bool bold = false, int dpi = 0);
void install_header_theme(App* app);
void update_header_sort_indicator(App* app);
LRESULT CALLBACK flat_border_proc(HWND hwnd, UINT message, WPARAM wparam,
                                  LPARAM lparam, UINT_PTR id,
                                  DWORD_PTR data) {
    if (message == WM_NCDESTROY)
        RemoveWindowSubclass(hwnd, flat_border_proc, id);
    LRESULT result = DefSubclassProc(hwnd, message, wparam, lparam);
    if (message != WM_NCPAINT) return result;
    auto* app = reinterpret_cast<App*>(data);
    if (!app) return result;
    RECT window{};
    if (!GetWindowRect(hwnd, &window)) return result;
    OffsetRect(&window, -window.left, -window.top);
    if (window.right < 4 || window.bottom < 4) return result;
    HDC dc = GetWindowDC(hwnd);
    if (!dc) return result;
    Palette colors = palette_for(app->dark_theme);
    HBRUSH edge = CreateSolidBrush(colors.edge);
    HBRUSH inner = CreateSolidBrush(colors.row);
    FrameRect(dc, &window, edge);
    InflateRect(&window, -1, -1);
    FrameRect(dc, &window, inner);
    DeleteObject(inner);
    DeleteObject(edge);
    ReleaseDC(hwnd, dc);
    return result;
}
void apply_flat_border(App* app, HWND control) {
    if (!control || !IsWindow(control)) return;
    if (!(GetWindowLongPtrW(control, GWL_EXSTYLE) & WS_EX_CLIENTEDGE)) return;
    if (!SetWindowSubclass(control, flat_border_proc, 5,
                           reinterpret_cast<DWORD_PTR>(app))) return;
    SetWindowPos(control, nullptr, 0, 0, 0, 0,
                 SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER |
                 SWP_NOACTIVATE | SWP_FRAMECHANGED);
    RedrawWindow(control, nullptr, nullptr, RDW_FRAME | RDW_INVALIDATE);
}
void theme_popup(HWND hwnd, bool dark) {
    if (!hwnd || !IsWindow(hwnd)) return;
    BOOL enabled = dark ? TRUE : FALSE;
    if (DwmSetWindowAttribute(hwnd, 20, &enabled, sizeof(enabled)) != S_OK)
        DwmSetWindowAttribute(hwnd, 19, &enabled, sizeof(enabled));
    EnumChildWindows(hwnd, [](HWND child, LPARAM mode) -> BOOL {
        wchar_t klass[64]{};
        GetClassNameW(child, klass, 64);
        if (_wcsicmp(klass, WC_LISTVIEWW) == 0 ||
            _wcsicmp(klass, WC_TREEVIEWW) == 0 ||
            _wcsicmp(klass, WC_HEADERW) == 0) {
            SetWindowTheme(child, mode ? L"DarkMode_Explorer" : L"Explorer",
                           nullptr);
        }
        return TRUE;
    }, dark ? 1 : 0);
    wchar_t klass[64]{};
    GetClassNameW(hwnd, klass, 64);
    native_theme_controls::apply(hwnd, dark,
        _wcsicmp(klass, L"MyDMNativeDone") == 0);
    RedrawWindow(hwnd, nullptr, nullptr,
                  RDW_INVALIDATE | RDW_ERASE | RDW_ALLCHILDREN);
}
void apply_theme(App* app) {
    if (!app->window) return;
    Palette colors = palette_for(app->dark_theme);
    BOOL dark = app->dark_theme ? TRUE : FALSE;
    SetPropW(app->window, L"MyDMThemeDark",
             reinterpret_cast<HANDLE>(app->dark_theme ? UINT_PTR(2) : UINT_PTR(1)));
    // DWMWA_USE_IMMERSIVE_DARK_MODE is 20 on current Windows, 19 on older ones.
    if (DwmSetWindowAttribute(app->window, 20, &dark, sizeof(dark)) != S_OK)
        DwmSetWindowAttribute(app->window, 19, &dark, sizeof(dark));
    app->brushes.clear();
    app->brushes.bg = CreateSolidBrush(colors.bg);
    app->brushes.header = CreateSolidBrush(colors.header);
    app->brushes.row = CreateSolidBrush(colors.row);
    app->brushes.toolbar = CreateSolidBrush(colors.toolbar);
    app->brushes.edge = CreateSolidBrush(colors.edge);
    if (app->list) {
        ListView_SetBkColor(app->list, colors.row);
        ListView_SetTextBkColor(app->list, colors.row);
        ListView_SetTextColor(app->list, colors.fg);
        SetWindowTheme(app->list, app->dark_theme ? L"DarkMode_Explorer" : L"Explorer", nullptr);
        if (HWND header = ListView_GetHeader(app->list)) {
            SetWindowTheme(header, L"", L"");
            install_header_theme(app);
            update_header_sort_indicator(app);
            InvalidateRect(header, nullptr, FALSE);
        }
    }
    if (app->tree) {
        TreeView_SetBkColor(app->tree, colors.row);
        TreeView_SetTextColor(app->tree, colors.fg);
        TreeView_SetLineColor(app->tree, colors.edge);
        SetWindowTheme(app->tree, app->dark_theme ? L"DarkMode_Explorer" : L"Explorer", nullptr);
    }
    for (HWND control : {app->list, app->tree, app->search, app->details})
        apply_flat_border(app, control);
    if (HMENU menu = GetMenu(app->window)) {
        native_theme_menus::prepare(menu, app->dark_theme, true);
        DrawMenuBar(app->window);
    }
    for (HWND popup : app->done_windows)
        theme_popup(popup, app->dark_theme);
    theme_popup(app->add_dialog_window, app->dark_theme);
    theme_popup(app->grabber_window, app->dark_theme);
    for (auto& entry : app->progress_windows)
        theme_popup(entry.second.hwnd, app->dark_theme);
    theme_popup(app->drop_window.hwnd, app->dark_theme);
    // Modal dialogs from ui_windows.h/ui_dialogs*.h apply their theme at
    // creation but are not tracked by App. Retheme only same-process
    // top-level windows that already carry our theme marker; this keeps
    // color policy in native_theme_controls and leaves system dialogs alone.
    {
        struct ThemedWindowContext {
            DWORD pid;
            HWND main;
            std::vector<HWND>* windows;
        } context{GetCurrentProcessId(), app->window, nullptr};
        std::vector<HWND> themed_windows;
        context.windows = &themed_windows;
        EnumWindows([](HWND top, LPARAM argument) -> BOOL {
            auto* context = reinterpret_cast<ThemedWindowContext*>(argument);
            DWORD pid = 0;
            GetWindowThreadProcessId(top, &pid);
            if (pid == context->pid && top != context->main &&
                IsWindowVisible(top) &&
                GetPropW(top, L"MyDMThemeDark"))
                context->windows->push_back(top);
            return TRUE;
        }, reinterpret_cast<LPARAM>(&context));
        for (HWND popup : themed_windows)
            theme_popup(popup, app->dark_theme);
    }
    RedrawWindow(app->window, nullptr, nullptr,
                 RDW_INVALIDATE | RDW_ERASE | RDW_ALLCHILDREN);
}

LRESULT theme_control_color(App* app, UINT msg, WPARAM wparam, LPARAM lparam) {
    if (!app) return 0;
    Palette colors = palette_for(app->dark_theme);
    HDC dc = reinterpret_cast<HDC>(wparam);
    HWND control = reinterpret_cast<HWND>(lparam);
    bool edit = msg == WM_CTLCOLOREDIT || msg == WM_CTLCOLORLISTBOX;
    bool header = control == app->status || control == app->search_label;
    COLORREF surface = edit ? colors.row : header ? colors.header : colors.bg;
    HBRUSH* brush = edit ? &app->brushes.row
                        : header ? &app->brushes.header : &app->brushes.bg;
    SetTextColor(dc, header ? colors.muted : colors.fg);
    SetBkColor(dc, surface);
    if (!*brush) *brush = CreateSolidBrush(surface);
    return reinterpret_cast<LRESULT>(*brush);
}

LRESULT theme_popup_message(App* app, HWND hwnd, UINT msg,
                             WPARAM wparam, LPARAM lparam) {
    if (msg == WM_ERASEBKGND) {
        Palette colors = palette_for(app->dark_theme);
        if (!app->brushes.bg)
            app->brushes.bg = CreateSolidBrush(colors.bg);
        RECT area{};
        GetClientRect(hwnd, &area);
        FillRect(reinterpret_cast<HDC>(wparam), &area, app->brushes.bg);
        return 1;
    }
    return theme_control_color(app, msg, wparam, lparam);
}

void paint_main_client(App* app, HWND hwnd, HDC dc) {
    RECT area{};
    GetClientRect(hwnd, &area);
    Palette colors = palette_for(app->dark_theme);
    HBRUSH bg = app->brushes.bg ? app->brushes.bg : CreateSolidBrush(colors.bg);
    HBRUSH header = app->brushes.header ? app->brushes.header
                                       : CreateSolidBrush(colors.header);
    HBRUSH edge = app->brushes.edge ? app->brushes.edge : CreateSolidBrush(colors.edge);
    FillRect(dc, &area, bg);
    LONG band = toolbar_geometry::band(app->dpi);
    RECT toolbar{0, 0, area.right, std::min(area.bottom, band)};
    if (toolbar.bottom > 0) FillRect(dc, &toolbar, header);
    RECT separator{0, band, area.right, band + 1};
    if (area.bottom > band) FillRect(dc, &separator, edge);
    if (bg != app->brushes.bg) DeleteObject(bg);
    if (header != app->brushes.header) DeleteObject(header);
    if (edge != app->brushes.edge) DeleteObject(edge);
}

LRESULT draw_task_row(App* app, const NMLVCUSTOMDRAW* draw) {
    switch (draw->nmcd.dwDrawStage) {
        case CDDS_PREPAINT:
            return CDRF_NOTIFYITEMDRAW;
        case CDDS_ITEMPREPAINT: {
            Palette colors = palette_for(app->dark_theme);
            int row = static_cast<int>(draw->nmcd.dwItemSpec);
            bool selected = ListView_GetItemState(
                app->list, row, LVIS_SELECTED) != 0;
            auto* mutable_draw = const_cast<NMLVCUSTOMDRAW*>(draw);
            mutable_draw->clrText = selected ? RGB(0xff, 0xff, 0xff) : colors.fg;
            mutable_draw->clrTextBk = selected ? colors.selected :
                (row % 2 ? colors.row_odd : colors.row);
            return CDRF_NEWFONT;
        }
    }
    return CDRF_DODEFAULT;
}

LRESULT draw_task_header(App* app, const NMCUSTOMDRAW* draw) {
    switch (draw->dwDrawStage) {
        case CDDS_PREPAINT: {
            RECT area{};
            GetClientRect(draw->hdr.hwndFrom, &area);
            if (app->brushes.toolbar)
                FillRect(draw->hdc, &area, app->brushes.toolbar);
            if (app->brushes.edge && area.bottom > area.top) {
                RECT line{area.left, area.bottom - 1, area.right, area.bottom};
                FillRect(draw->hdc, &line, app->brushes.edge);
            }
            return CDRF_NOTIFYITEMDRAW;
        }
        case CDDS_ITEMPREPAINT: {
            Palette colors = palette_for(app->dark_theme);
            HBRUSH hover = nullptr;
            HBRUSH fill = app->brushes.toolbar;
            if (draw->uItemState & CDIS_HOT) {
                hover = CreateSolidBrush(colors.hover);
                fill = hover;
            }
            if (fill) FillRect(draw->hdc, &draw->rc, fill);
            if (hover) DeleteObject(hover);
            if (app->brushes.edge) {
                RECT separator{draw->rc.right - 1, draw->rc.top,
                               draw->rc.right, draw->rc.bottom};
                FillRect(draw->hdc, &separator, app->brushes.edge);
            }
            wchar_t text[128]{};
            HDITEMW item{};
            item.mask = HDI_TEXT | HDI_FORMAT;
            item.pszText = text;
            item.cchTextMax = 128;
            if (Header_GetItem(draw->hdr.hwndFrom,
                               static_cast<int>(draw->dwItemSpec), &item)) {
                RECT label = draw->rc;
                label.left += 6;
                label.right -= 6;
                if (item.fmt & (HDF_SORTUP | HDF_SORTDOWN)) {
                    label.right -= 14;
                    RECT arrow = draw->rc;
                    arrow.left = label.right;
                    arrow.right -= 4;
                    SetBkMode(draw->hdc, TRANSPARENT);
                    SetTextColor(draw->hdc, colors.fg);
                    DrawTextW(draw->hdc, item.fmt & HDF_SORTUP ? L"\x2191" : L"\x2193",
                              -1, &arrow, DT_CENTER | DT_VCENTER | DT_SINGLELINE);
                }
                SetBkMode(draw->hdc, TRANSPARENT);
                SetTextColor(draw->hdc, colors.fg);
                HGDIOBJ previous = SelectObject(draw->hdc, ui_font(true));
                DrawTextW(draw->hdc, text, -1, &label,
                          DT_LEFT | DT_VCENTER | DT_SINGLELINE | DT_END_ELLIPSIS);
                SelectObject(draw->hdc, previous);
            }
            return CDRF_SKIPDEFAULT;
        }
    }
    return CDRF_DODEFAULT;
}

// The ListView header's NM_CUSTOMDRAW is addressed to the ListView (its
// parent), and the common control does not reliably forward it to this
// window, so the header kept its classic #f0f0f0 face. Subclass the header
// itself and overpaint after its default WM_PAINT with the palette toolbar
// surface (Python Treeview.Heading: TOOLBAR_BG, bold FG text, HOVER_BG when
// active), per-item edge separators and the sort arrow.
LRESULT CALLBACK header_theme_proc(HWND hwnd, UINT message, WPARAM wparam,
                                   LPARAM lparam, UINT_PTR id,
                                   DWORD_PTR data) {
    auto* app = reinterpret_cast<App*>(data);
    if (message == WM_NCDESTROY) {
        if (app) {
            app->header_subclassed = false;
            if (app->header_hwnd == hwnd) app->header_hwnd = nullptr;
        }
        RemoveWindowSubclass(hwnd, header_theme_proc, id);
    }
    if (message == WM_ERASEBKGND) return 1;
    if (message == WM_SIZE) {
        // The ListView may resize the header (font DPI change) after a
        // paint without invalidating the retained area; force a full
        // repaint at the new height so the bottom edge line lands right.
        InvalidateRect(hwnd, nullptr, FALSE);
    }
    if (message == WM_MOUSEMOVE) {
        TRACKMOUSEEVENT tracking{sizeof(tracking), TME_LEAVE, hwnd, 0};
        TrackMouseEvent(&tracking);
        InvalidateRect(hwnd, nullptr, FALSE);
    } else if (message == WM_MOUSELEAVE) {
        InvalidateRect(hwnd, nullptr, FALSE);
    }
    // Own the paint (no classic flash), except while the header holds
    // capture for a drag/resize, when the default feedback must show.
    if (message == WM_PAINT && app && GetCapture() != hwnd) {
        PAINTSTRUCT paint{};
        HDC dc = BeginPaint(hwnd, &paint);
        if (!dc) return 0;
    Palette colors = palette_for(app->dark_theme);
    RECT area{};
    GetClientRect(hwnd, &area);
    HBRUSH toolbar = CreateSolidBrush(colors.toolbar);
    HBRUSH hover = CreateSolidBrush(colors.hover);
    HBRUSH edge = CreateSolidBrush(colors.edge);
    FillRect(dc, &area, toolbar);
    POINT cursor{};
    bool have_cursor = GetCursorPos(&cursor) && ScreenToClient(hwnd, &cursor);
    const int count = Header_GetItemCount(hwnd);
    HFONT old_font = reinterpret_cast<HFONT>(SelectObject(dc, ui_font(true)));
    SetBkMode(dc, TRANSPARENT);
    SetTextColor(dc, colors.fg);
    for (int i = 0; i < count; ++i) {
        RECT item_rect{};
        if (!Header_GetItemRect(hwnd, i, &item_rect)) continue;
        bool hot = have_cursor && cursor.x >= item_rect.left &&
                   cursor.x < item_rect.right && cursor.y >= item_rect.top &&
                   cursor.y < item_rect.bottom;
        FillRect(dc, &item_rect, hot ? hover : toolbar);
        wchar_t text[128]{};
        HDITEMW item{};
        item.mask = HDI_TEXT | HDI_FORMAT;
        item.pszText = text;
        item.cchTextMax = 128;
        RECT label = item_rect;
        label.left += 6;
        label.right -= 6;
        if (Header_GetItem(hwnd, i, &item)) {
            if (item.fmt & (HDF_SORTUP | HDF_SORTDOWN)) {
                label.right -= 14;
                RECT arrow = item_rect;
                arrow.left = label.right;
                arrow.right -= 4;
                DrawTextW(dc, item.fmt & HDF_SORTUP ? L"\x2191" : L"\x2193",
                          -1, &arrow, DT_CENTER | DT_VCENTER | DT_SINGLELINE);
            }
            DrawTextW(dc, text, -1, &label,
                      DT_LEFT | DT_VCENTER | DT_SINGLELINE | DT_END_ELLIPSIS);
        }
        RECT separator{item_rect.right - 1, item_rect.top,
                       item_rect.right, item_rect.bottom};
        FillRect(dc, &separator, edge);
    }
    if (area.bottom > area.top) {
        RECT line{area.left, area.bottom - 1, area.right, area.bottom};
        FillRect(dc, &line, edge);
    }
    SelectObject(dc, old_font);
    DeleteObject(edge);
    DeleteObject(hover);
    DeleteObject(toolbar);
    EndPaint(hwnd, &paint);
    return 0;
    }
    return DefSubclassProc(hwnd, message, wparam, lparam);
}

void install_header_theme(App* app) {
    if (!app->list) return;
    HWND header = ListView_GetHeader(app->list);
    if (!header) return;
    // Heal if the ListView recreated its header (subclass died with it).
    if (app->header_subclassed && app->header_hwnd == header) return;
    if (SetWindowSubclass(header, header_theme_proc, 7,
                          reinterpret_cast<DWORD_PTR>(app))) {
        app->header_subclassed = true;
        app->header_hwnd = header;
        // NOTE: deliberately not WM_SETFONT-ing the header with the bold
        // font: under PerMonitorV2 the ListView recreates its header when
        // the font height changes after first paint, dropping the
        // subclass. Header text is drawn bold by header_theme_proc.
        InvalidateRect(header, nullptr, FALSE);
    }
}

void update_header_sort_indicator(App* app) {
    if (!app->list) return;
    HWND header = ListView_GetHeader(app->list);
    if (!header) return;
    int sorted_key = python_column_key_index(app->sort_key);
    // Header items are indexed by their original column index; the order
    // array only changes display position, so the indicator belongs on
    // sorted_key itself (not on its display slot).
    const int count = Header_GetItemCount(header);
    for (int i = 0; i < count; ++i) {
        HDITEMW item{};
        item.mask = HDI_FORMAT;
        if (!Header_GetItem(header, i, &item)) continue;
        UINT fmt = item.fmt & ~(HDF_SORTUP | HDF_SORTDOWN);
        if (i == sorted_key)
            fmt |= app->sort_ascending ? HDF_SORTUP : HDF_SORTDOWN;
        if (fmt == item.fmt) continue;
        item.fmt = fmt;
        Header_SetItem(header, i, &item);
    }
    InvalidateRect(header, nullptr, FALSE);
}

// Arrange-files menu order (Python main.py:1898-1904) as sort keys.
const wchar_t* arrange_sort_keys[12] = {
    L"added", L"name", L"size", L"status", L"eta", L"rate", L"date",
    L"desc", L"queue", L"path", L"referer", L"parent"};
std::wstring arrange_sort_key(int menu_index) {
    return menu_index >= 0 && menu_index < 12 ? arrange_sort_keys[menu_index]
                                              : L"added";
}
int arrange_menu_index(const std::wstring& key) {
    for (int i = 0; i < 12; ++i)
        if (key == arrange_sort_keys[i]) return i;
    return -1;
}

// Arrange Files and the list header share a direction. A new key starts
// ascending; choosing the active key again reverses the displayed order.
void toggle_download_sort(App* app, const std::wstring& key) {
    app->sort_ascending = key != app->sort_key || !app->sort_ascending;
    app->sort_key = key;
    Store native(app->native_path);
    native.set_setting("sort_column", app->sort_key);
    native.set_setting("sort_ascending", app->sort_ascending ? L"1" : L"0");
    update_header_sort_indicator(app);
    app->refresh();
}

bool toolbar_glyph(int id, toolbar_icons_gdi::Glyph& glyph) {
    using Glyph = toolbar_icons_gdi::Glyph;
    switch (id) {
        case ID_ADD: glyph = Glyph::add; break;
        case ID_RESUME: glyph = Glyph::resume; break;
        case ID_PAUSE: glyph = Glyph::stop; break;
        case ID_STOP_ALL: glyph = Glyph::stop_all; break;
        case ID_REMOVE: glyph = Glyph::remove; break;
        case ID_CLEAR_COMPLETED: glyph = Glyph::clear_done; break;
        case ID_OPTIONS: glyph = Glyph::options; break;
        case ID_SCHEDULER: glyph = Glyph::scheduler; break;
        case ID_START_QUEUE: glyph = Glyph::start_queue; break;
        case ID_STOP_QUEUE: glyph = Glyph::stop_queue; break;
        case ID_GRABBER: glyph = Glyph::grabber; break;
        case ID_HELP_FIRST + 8: glyph = Glyph::friend_icon; break;
        default: return false;
    }
    return true;
}

bool draw_toolbar_button(App* app, const DRAWITEMSTRUCT* item) {
    if (!app || !item || item->CtlType != ODT_BUTTON) return false;
    bool picker = item->CtlID == ID_START_QUEUE_PICKER ||
                  item->CtlID == ID_STOP_QUEUE_PICKER;
    toolbar_icons_gdi::Glyph glyph{};
    if (!picker && !toolbar_glyph(static_cast<int>(item->CtlID), glyph)) return false;
    Palette colors = palette_for(app->dark_theme);
    bool enabled = (item->itemState & ODS_DISABLED) == 0;
    bool pressed = (item->itemState & ODS_SELECTED) != 0;
    bool hovered = item->hwndItem == app->hovered_toolbar_button ||
                   (item->itemState & ODS_HOTLIGHT) != 0 ||
                   (picker && (item->itemState & (ODS_FOCUS | ODS_NOFOCUSRECT)) == ODS_FOCUS);
    // Accent the Stop button while the selected download is active, so the
    // action that matters is visually obvious.
    bool stop_accent = enabled && item->CtlID == ID_PAUSE;
    if (stop_accent) {
        const Row* row = app->selected();
        stop_accent = row && (row->status == L"downloading" ||
                              row->status == L"queued");
    }
    // The accent is color-only: no hover/pressed fill unless the pointer is
    // actually over the tile.
    COLORREF background = enabled && pressed ? colors.hover :
                          enabled && hovered ? colors.toolbar : colors.header;
    HBRUSH brush = CreateSolidBrush(background);
    FillRect(item->hDC, &item->rcItem, brush);
    DeleteObject(brush);
    int width = item->rcItem.right - item->rcItem.left;
    int height = item->rcItem.bottom - item->rcItem.top;
    int btn_dpi = dpi_for_window(item->hwndItem);
    if (picker) {
        // Keep the full, separate hit target, but draw only a small caret.
        int shift = enabled && pressed ? px_at(1, btn_dpi) : 0;
        int cx = item->rcItem.left + width / 2 + shift;
        int cy = item->rcItem.top + height / 2 + shift;
        int dx = px_at(3, btn_dpi), dy = px_at(2, btn_dpi);
        POINT points[] = {{cx - dx, cy - dy}, {cx + dx, cy - dy}, {cx, cy + dy}};
        HGDIOBJ old_brush = SelectObject(item->hDC, GetStockObject(BLACK_BRUSH));
        HGDIOBJ old_pen = SelectObject(item->hDC, GetStockObject(NULL_PEN));
        Polygon(item->hDC, points, 3);
        SelectObject(item->hDC, old_pen);
        SelectObject(item->hDC, old_brush);
        return true;
    }
    int icon_size = std::clamp(height - px_at(24, btn_dpi),
                               px_at(18, btn_dpi), px_at(30, btn_dpi));
    // The queue pickers are separate sibling windows beside these tiles
    // (layout_toolbar), so the tile's own rect is the whole body: icon
    // and caption center in it and no strip is reserved/overpainted.
    int body_width = width;
    int center = item->rcItem.left + body_width / 2;
    RECT icon{center - icon_size / 2, item->rcItem.top + 2,
              center + (icon_size + 1) / 2,
              item->rcItem.top + 2 + icon_size};
    toolbar_icons_gdi::draw(item->hDC, icon, glyph,
        stop_accent ? colors.blue
                    : enabled ? toolbar_icons_gdi::ink_for(glyph, app->dark_theme)
                              : colors.disabled, background);
    wchar_t caption[80]{};
    GetWindowTextW(item->hwndItem, caption, 80);
    RECT label{item->rcItem.left + 2, icon.bottom + 2,
               item->rcItem.left + body_width - 2, item->rcItem.bottom - 2};
    SetBkMode(item->hDC, TRANSPARENT);
    SetTextColor(item->hDC,
                 stop_accent ? colors.blue
                             : enabled ? colors.fg : colors.disabled);
    HGDIOBJ old_font = SelectObject(item->hDC, ui_font(false));
    DrawTextW(item->hDC, caption, -1, &label,
              DT_CENTER | DT_TOP | DT_SINGLELINE | DT_END_ELLIPSIS);
    SelectObject(item->hDC, old_font);
    if (item->itemState & ODS_FOCUS) {
        RECT focus = item->rcItem;
        InflateRect(&focus, -2, -2);
        DrawFocusRect(item->hDC, &focus);
    }
    return true;
}

LRESULT CALLBACK toolbar_button_proc(HWND hwnd, UINT message, WPARAM wparam,
                                     LPARAM lparam, UINT_PTR id, DWORD_PTR data) {
    App* app = reinterpret_cast<App*>(data);
    if (message == WM_MOUSEMOVE && app &&
        app->hovered_toolbar_button != hwnd) {
        HWND previous = app->hovered_toolbar_button;
        app->hovered_toolbar_button = hwnd;
        TRACKMOUSEEVENT tracking{sizeof(tracking), TME_LEAVE, hwnd, 0};
        TrackMouseEvent(&tracking);
        if (previous && IsWindow(previous)) InvalidateRect(previous, nullptr, TRUE);
        InvalidateRect(hwnd, nullptr, TRUE);
    } else if ((message == WM_MOUSELEAVE || message == WM_NCDESTROY) && app) {
        if (app->hovered_toolbar_button == hwnd)
            app->hovered_toolbar_button = nullptr;
        if (message == WM_MOUSELEAVE) InvalidateRect(hwnd, nullptr, TRUE);
    }
    if (message == WM_NCDESTROY)
        RemoveWindowSubclass(hwnd, toolbar_button_proc, id);
    return DefSubclassProc(hwnd, message, wparam, lparam);
}

// An optional log makes tray activity observable to the UI tests without
// adding any background work to the normal run.
void tray_log(const App* app, const wchar_t* message) {
    if (!app) return;
    std::wstring path = env(L"MYDM_NATIVE_TRAY_LOG");
    if (path.empty()) return;
    FILE* log = _wfopen(path.c_str(), L"a");
    if (!log) return;
    fwprintf(log, L"%s\n", message);
    fclose(log);
}

// Python _style() (app/main.py:1376) sets TkDefaultFont to Tahoma 8pt;
// the named bold variant (MyDMBoldFont/MyDMTitleFont, 1388-1389) is the
// same family at a larger size for headings. Mirror that here instead of
// the stock GUI font. Created once and intentionally leaked for the
// process lifetime, like the stock objects it replaces.
// Stage-L UI font (Python config "ui_font" {family,size}, app/main.py:3749).
// Globals let apply_ui_font() swap family/point size at runtime; cached
// HFONTs are recreated (old ones leaked) when the globals change.
std::wstring g_ui_font_family = L"Tahoma";
int g_ui_font_size = 8;
HFONT ui_font(bool bold, int dpi) {
    if (dpi <= 0) dpi = dpi_system();
    static std::map<int, HFONT[2]> fonts_by_dpi;
    static std::wstring cached_family;
    static int cached_size = -1;
    int slot = bold ? 1 : 0;
    if (cached_size != g_ui_font_size || cached_family != g_ui_font_family) {
        cached_family = g_ui_font_family;
        cached_size = g_ui_font_size;
        fonts_by_dpi.clear();  // old HFONTs leak on family/size change (process-lifetime)
    }
    HFONT& cached = fonts_by_dpi[dpi][slot];
    if (cached) return cached;
    int height = -MulDiv(g_ui_font_size, dpi, 72);
    cached = CreateFontW(height, 0, 0, 0, bold ? FW_BOLD : FW_NORMAL,
        FALSE, FALSE, FALSE, DEFAULT_CHARSET, OUT_DEFAULT_PRECIS,
        CLIP_DEFAULT_PRECIS, DEFAULT_QUALITY, DEFAULT_PITCH | FF_SWISS,
        g_ui_font_family.c_str());
    if (!cached)
        cached = static_cast<HFONT>(GetStockObject(DEFAULT_GUI_FONT));
    return cached;
}
BOOL CALLBACK set_font_proc(HWND child, LPARAM value) {
    SendMessageW(child, WM_SETFONT, value, TRUE);
    return TRUE;
}
void apply_ui_font(App* app) {
    if (!app || !app->window) return;
    EnumChildWindows(app->window, set_font_proc,
                     reinterpret_cast<LPARAM>(ui_font(false, app->dpi)));
}

struct DoneState {
    App* app;
    std::wstring path, filename, size_text;
    std::wstring url;             // source address shown in the framed field
    std::wstring downloaded_line; // "Downloaded <size> (<bytes> Bytes)"
    std::wstring checksum_result;  // "<algo>:<hex>" stamp, may be empty
    HICON icon = nullptr;          // shell file/folder icon, destroyed on exit
    int dpi = 96;                  // per-monitor DPI used to lay out the popup
};

LRESULT CALLBACK done_proc(HWND hwnd, UINT msg, WPARAM wparam, LPARAM lparam) {
    auto* state = reinterpret_cast<DoneState*>(
        GetWindowLongPtrW(hwnd, GWLP_USERDATA));
    if (state && (msg == WM_ERASEBKGND || msg == WM_CTLCOLOREDIT ||
                  msg == WM_CTLCOLORLISTBOX || msg == WM_CTLCOLORSTATIC ||
                  msg == WM_CTLCOLORBTN))
        return theme_popup_message(state->app, hwnd, msg, wparam, lparam);
    if (msg == WM_CREATE) {
        state = reinterpret_cast<DoneState*>(
            reinterpret_cast<CREATESTRUCTW*>(lparam)->lpCreateParams);
        SetWindowLongPtrW(hwnd, GWLP_USERDATA, reinterpret_cast<LONG_PTR>(state));
        HFONT font = ui_font();
        HFONT bold = ui_font(true);
        const int dpi = state ? state->dpi : dpi_for_window(hwnd);
        auto px = [dpi](int n) { return px_at(n, dpi); };
        auto add = [&](const wchar_t* klass, const wchar_t* text, DWORD style,
                       int x, int y, int w, int h, int id, HFONT use,
                       DWORD ex = 0) {
            HWND control = CreateWindowExW(ex, klass, text,
                WS_CHILD | WS_VISIBLE | style, px(x), px(y), px(w), px(h),
                hwnd, reinterpret_cast<HMENU>(static_cast<INT_PTR>(id)),
                nullptr, nullptr);
            if (control && use)
                SendMessageW(control, WM_SETFONT,
                             reinterpret_cast<WPARAM>(use), TRUE);
            return control;
        };
        // 40x40 shell file icon beside the two stacked header lines.
        HWND icon = add(L"STATIC", L"", SS_ICON, 14, 14, 40, 40, 0, nullptr);
        if (icon) {
            SHFILEINFOW info{};
            if (SHGetFileInfoW(state->path.c_str(), 0, &info, sizeof(info),
                               SHGFI_ICON | SHGFI_LARGEICON) && info.hIcon) {
                state->icon = info.hIcon;
                SendMessageW(icon, STM_SETICON,
                             reinterpret_cast<WPARAM>(info.hIcon), 0);
            }
        }
        add(L"STATIC", L"Download complete", SS_LEFT, 64, 16, 380, 20, 0,
            bold);
        add(L"STATIC", state->downloaded_line.c_str(), SS_LEFT, 64, 38, 380,
            18, 0, font);
        add(L"STATIC", L"Address:", SS_LEFT, 14, 74, 56, 18, 0, font);
        add(L"EDIT", state->url.c_str(),
            WS_TABSTOP | ES_READONLY | ES_AUTOHSCROLL, 74, 72, 392, 22, 0,
            font, WS_EX_CLIENTEDGE);
        add(L"STATIC", L"Saved as:", SS_LEFT, 14, 104, 56, 18, 0, font);
        add(L"EDIT", state->path.c_str(),
            WS_TABSTOP | ES_READONLY | ES_AUTOHSCROLL, 74, 102, 392, 22, 0,
            font, WS_EX_CLIENTEDGE);
        const struct { const wchar_t* label; int id; } actions[] = {
            {L"Open", ID_DONE_OPEN}, {L"Open with...", ID_OPEN_WITH},
            {L"Open folder", ID_DONE_FOLDER}, {L"Close", ID_DONE_CLOSE}};
        for (int i = 0; i < 4; ++i)
            add(L"BUTTON", actions[i].label, WS_TABSTOP, 14 + i * 116, 150,
                104, 28, actions[i].id, font);
        add(L"BUTTON", L"Don't show this dialog again",
            WS_TABSTOP | BS_AUTOCHECKBOX, 14, 194, 240, 22,
            ID_DONE_DONTSHOW, font);
        // Python shows "Verify checksum" only when a stored result exists
        // (app/main.py:716-718); the handler is display-only (759-762).
        if (!state->checksum_result.empty())
            add(L"BUTTON", L"Verify checksum", WS_TABSTOP, 270, 192, 120, 24,
                ID_DONE_VERIFY, font);
        // No auto-close timer: the completion popup stays until the user acts
        // (open, don't-show-again, verify, or close), so a finished download is
        // never dismissed before it can be read.
        return 0;
    }
    if (!state) return DefWindowProcW(hwnd, msg, wparam, lparam);
    auto remember_dont_show = [&]() {
        if (SendMessageW(GetDlgItem(hwnd, ID_DONE_DONTSHOW), BM_GETCHECK, 0, 0)
            != BST_CHECKED) return;
        state->app->completion_notifications = false;
        Store native(state->app->native_path);
        native.set_setting("show_completion_notifications", L"0");
        CheckMenuItem(GetMenu(state->app->window),
                      ID_COMPLETION_NOTIFICATIONS,
                      MF_BYCOMMAND | MF_UNCHECKED);
    };
    switch (msg) {
        case WM_COMMAND:
            if (LOWORD(wparam) == ID_DONE_OPEN) {
                ShellExecuteW(hwnd, L"open", state->path.c_str(), nullptr, nullptr,
                              SW_SHOWNORMAL);
                DestroyWindow(hwnd);
            } else if (LOWORD(wparam) == ID_OPEN_WITH) {
                ShellExecuteW(hwnd, L"openas", state->path.c_str(), nullptr,
                              nullptr, SW_SHOWNORMAL);
                DestroyWindow(hwnd);
            } else if (LOWORD(wparam) == ID_DONE_FOLDER) {
                std::wstring folder = state->path.substr(
                    0, state->path.find_last_of(L'\\'));
                ShellExecuteW(hwnd, L"open", folder.c_str(), nullptr, nullptr,
                              SW_SHOWNORMAL);
                DestroyWindow(hwnd);
            } else if (LOWORD(wparam) == ID_DONE_DONTSHOW) {
                // Footer checkbox: the choice is applied when the popup closes.
            } else if (LOWORD(wparam) == ID_DONE_VERIFY) {
                std::wstring text = sounds_checksum::checksum_verified_text_wide(
                    utf8(state->checksum_result));
                MessageBoxW(hwnd, text.c_str(), L"MyDM",
                            MB_OK | MB_ICONINFORMATION);
                DestroyWindow(hwnd);
            } else if (LOWORD(wparam) == ID_DONE_CLOSE) {
                remember_dont_show();
                DestroyWindow(hwnd);
            }
            return 0;
        case WM_CLOSE:
            remember_dont_show();
            DestroyWindow(hwnd);
            return 0;
        case WM_DESTROY: {
            KillTimer(hwnd, 1);
            if (state->icon) {
                DestroyIcon(state->icon);
                state->icon = nullptr;
            }
            auto& windows = state->app->done_windows;
            windows.erase(std::remove(windows.begin(), windows.end(), hwnd),
                          windows.end());
            delete state;
            return 0;
        }
    }
    return DefWindowProcW(hwnd, msg, wparam, lparam);
}

bool show_completion_window(App* app, const Row& row) {
    static bool registered = [] {
        WNDCLASSW klass{};
        klass.lpfnWndProc = done_proc;
        klass.hInstance = GetModuleHandleW(nullptr);
        klass.hCursor = LoadCursorW(nullptr, IDC_ARROW);
        klass.hbrBackground = reinterpret_cast<HBRUSH>(COLOR_WINDOW + 1);
        klass.lpszClassName = L"MyDMNativeDone";
        return RegisterClassW(&klass) != 0;
    }();
    if (!registered) return false;
    auto* state = new DoneState();
    state->app = app;
    state->path = row.path;
    state->filename = row.filename;
    state->url = row.url;
    state->downloaded_line = row.size > 0
        ? L"Downloaded " + format_bytes(row.size) + L" (" +
              std::to_wstring(row.size) + L" Bytes)"
        : L"Downloaded " + format_size_py(0);
    // Python shows "{size}   ·   {category}" (app/main.py:702). Use the
    // persisted category when it is explicit; only legacy General/empty rows
    // fall back to the deterministic extension/rule resolution used by the
    // sidebar (SidebarCategories::for_row never writes the job).
    std::wstring category = app->sidebar_categories.for_row(row);
    state->size_text = row.size > 0
        ? format_bytes(row.size) + L"   ·   " +
              (category.empty() ? L"General" : category)
        : format_size_py(0);
    {
        Store native(app->native_path);
        state->checksum_result = native.checksum_result(row.id);
    }
    MONITORINFO monitor{};
    monitor.cbSize = sizeof(monitor);
    RECT work{0, 0, GetSystemMetrics(SM_CXSCREEN), GetSystemMetrics(SM_CYSCREEN)};
    if (GetMonitorInfoW(MonitorFromWindow(app->window, MONITOR_DEFAULTTONEAREST),
                        &monitor))
        work = monitor.rcWork;
    // Per-monitor DPI of the owner/monitor, not the system DPI: the popup is
    // centered in that monitor's work area and stacked around its center.
    const int dpi = dpi_for_window(app->window);
    state->dpi = dpi;
    int stacked = 0;
    for (HWND existing_window : app->done_windows)
        if (IsWindow(existing_window)) ++stacked;
    const popup_geometry::Placement placement = popup_geometry::completion_popup(
        {work.left, work.top, work.right, work.bottom}, dpi, stacked);
    HWND popup = CreateWindowExW(WS_EX_TOPMOST | WS_EX_TOOLWINDOW, L"MyDMNativeDone",
        L"Download complete", WS_POPUP | WS_CLIPSIBLINGS, placement.x,
        placement.y, placement.width, placement.height, app->window, nullptr,
        GetModuleHandleW(nullptr), state);
    if (!popup) {
        delete state;
        return false;
    }
    app->done_windows.push_back(popup);
    dialog_layout::fit(popup, nullptr, 480, 265, dpi);
    theme_popup(popup, app->dark_theme);
    ShowWindow(popup, SW_SHOWNOACTIVATE);
    return true;
}

void show_completion(App* app, const Row& row) {
    // Visible window: the always-on-top completion popup (never steals focus).
    // Hidden to tray: fall back to a notification-area balloon.
    if (app->window && IsWindowVisible(app->window) &&
        show_completion_window(app, row)) {
        std::wstring entry = std::wstring(L"window ") + row.filename;
        tray_log(app, entry.c_str());
        return;
    }
    if (!app->tray.hWnd) return;
    NOTIFYICONDATAW notice = app->tray;
    notice.uFlags = NIF_INFO;
    notice.dwInfoFlags = NIIF_INFO;
    wcscpy_s(notice.szInfoTitle, L"MyDM");
    std::wstring text = row.filename + L" finished downloading";
    wcsncpy_s(notice.szInfo, text.c_str(), _TRUNCATE);
    Shell_NotifyIconW(NIM_MODIFY, &notice);
    std::wstring entry = std::wstring(L"notify ") + row.filename;
    tray_log(app, entry.c_str());
}

// Sound settings precedence (wave-1 keys first, "sounds" JSON fallback;
// sounds_checksum.h): wave-1 sound_completed/sound_error win when
// non-empty, otherwise the Python/migration "sounds" object is used.
sounds_checksum::SoundSettings resolve_sound_settings(Store& store) {
    sounds_checksum::SoundSettings from_pair =
        sounds_checksum::sound_settings_from_pair(
            utf8(store.setting("sound_completed")),
            utf8(store.setting("sound_error")));
    if (!from_pair.completed.empty() || !from_pair.error.empty())
        return from_pair;
    auto parsed = sounds_checksum::parse_sounds_value_json(
        utf8(store.setting("sounds")));
    return parsed.ok ? parsed.settings : from_pair;
}

// S8 server_file_date (Python _finalize: os.utime from Last-Modified):
// after successful publication set the final file's write time from the
// persisted header. Disabled or unparsable leaves the normal time.
void s8_apply_server_file_date(Store& db, long long id,
                               const std::wstring& path, bool enabled) {
    if (!enabled || path.empty()) return;
    const Row row = db.find(id);
    const sync_parity::HttpDate date =
        sync_parity::parse_http_date(utf8(row.last_modified));
    if (!date.valid) return;
    SYSTEMTIME stamp{};
    stamp.wYear = WORD(date.year);
    stamp.wMonth = WORD(date.month);
    stamp.wDay = WORD(date.day);
    stamp.wHour = WORD(date.hour);
    stamp.wMinute = WORD(date.minute);
    stamp.wSecond = WORD(date.second);
    FILETIME file_time{};
    if (!SystemTimeToFileTime(&stamp, &file_time)) return;
    HANDLE handle = CreateFileW(path.c_str(), FILE_WRITE_ATTRIBUTES,
        FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, nullptr,
        OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (handle == INVALID_HANDLE_VALUE) return;
    SetFileTime(handle, nullptr, nullptr, &file_time);
    CloseHandle(handle);
}

// S8 expected-checksum reachability: Python's DownloadTask.checksum is an
// in-memory dict only (core/downloader.py:159/193, passed along by
// add_download at 2205/2244 and main.py:2565 on redownload). It is never
// persisted in the state database, and the native schema has no
// expected-checksum column either. There is no reachable expected value for
// native jobs to verify before publication, so only the computed
// checksum_result stamp below exists (display/verify-on-click); no UI is
// invented for a value that cannot arrive.
// Python _finalize checksum stamp (core/downloader.py:1160-1168): compute
// SHA-256 of the finished file and store "sha256:<lowerhex>". Display-only
// in the completion popup (no recompute-on-click); see DoneState handler.
void stamp_finalize_checksum(Store& db, long long id,
                             const std::wstring& final_path) {
    auto hashed = sounds_checksum::compute_file_sha256(final_path);
    if (!hashed.ok) return;
    db.set_checksum_result(id,
        wide(sounds_checksum::format_sha256_result(hashed.hex)));
}

// Site logins (credential_store.h): site_logins_v1 carries DPAPI blobs;
// fall back to legacy url/user-only site_logins rows (blob-less).
std::vector<credential_store::CredentialEntry> load_site_logins(Store& store) {
    std::string blob = utf8(store.setting(credential_store::kSettingsKey));
    if (blob.empty()) blob = utf8(store.setting("site_logins"));
    if (blob.empty()) return {};
    auto parsed = credential_store::decode_entries_blob(blob);
    return parsed.ok() ? parsed.entries
                     : std::vector<credential_store::CredentialEntry>{};
}

void App::check_completions(const std::vector<Row>& rows) {
    Store sounds_db(native_path);
    sounds_checksum::SoundSettings sounds = resolve_sound_settings(sounds_db);
    auto hooks = sounds_checksum::make_default_hooks();
    for (const Row& row : rows) {
        if (row.legacy || !row.id) continue;
        auto previous = last_statuses.find(row.id);
        std::optional<std::wstring_view> prev =
            previous == last_statuses.end()
                ? std::nullopt
                : std::optional<std::wstring_view>(previous->second);
        sounds_checksum::handle_status_transition(
            hooks, prev, row.status, row.path, sounds);
        last_statuses[row.id] = row.status;
        if (row.status != L"completed" || notified.count(row.id))
            continue;
        notified.insert(row.id);
        if (completion_notifications) show_completion(this, row);
    }
}

std::wstring response_validator(HINTERNET request) {
    std::wstring etag = header(request, WINHTTP_QUERY_ETAG);
    std::wstring modified = header(request, WINHTTP_QUERY_LAST_MODIFIED);
    return http_parity::select_validator(
        std::wstring_view(etag), std::wstring_view(modified)).value;
}

// Captured headers are stored as CRLF-delimited lines and replayed verbatim.
// WinHTTP's own defaults are replaced so a captured User-Agent wins.
bool replay_headers(HINTERNET request, const std::wstring& headers) {
    if (headers.empty()) return true;
    return WinHttpAddRequestHeaders(
        request, headers.c_str(), DWORD(headers.size()),
        WINHTTP_ADDREQ_FLAG_ADD | WINHTTP_ADDREQ_FLAG_REPLACE);
}
// HTTP field names are case-insensitive. Merge under the first spelling
// seen so "Cookie"/"cookie" (or "Authorization"/"authorization") can never
// coexist; a later value replaces the earlier one.
void merge_header_case_insensitive(std::map<std::string, std::string>& map,
                                   const std::string& name,
                                   const std::string& value) {
    const std::string folded = pinned_probe::lower_ascii(name);
    for (auto& entry : map) {
        if (pinned_probe::lower_ascii(entry.first) == folded) {
            entry.second = value;
            return;
        }
    }
    map.emplace(name, value);
}

// Site-login injection after replayed capture headers (credential_store.h
// mirrors core/downloader.py:303-313: Basic only when no Authorization is
// already present; a captured Authorization wins). `url` is the request
// URL being fetched. Passwords never enter settings or logs: the DPAPI
// blob stays in site_logins_v1 and only the Basic value reaches WinHTTP.
std::wstring headers_with_site_login(const App* app, const std::wstring& url,
                                     const std::wstring& headers) {
    std::map<std::string, std::string> map;
    size_t pos = 0;
    while (pos <= headers.size()) {
        size_t end = headers.find_first_of(L"\r\n", pos);
        std::wstring line = headers.substr(
            pos, end == std::wstring::npos ? std::wstring::npos : end - pos);
        size_t colon = line.find(L':');
        if (colon != std::wstring::npos) {
            std::wstring name = line.substr(0, colon);
            std::wstring value = line.substr(colon + 1);
            while (!name.empty() && (name.back() == L' ' || name.back() == L'\t'))
                name.pop_back();
            size_t first = value.find_first_not_of(L" \t");
            size_t last = value.find_last_not_of(L" \t");
            value = first == std::wstring::npos ? L""
                : value.substr(first, last - first + 1);
            if (!name.empty())
                merge_header_case_insensitive(map, utf8(name), utf8(value));
        }
        if (end == std::wstring::npos) break;
        pos = end + 1;
        if (headers[end] == L'\r' && pos < headers.size() &&
            headers[pos] == L'\n') ++pos;
    }
    if (app) credential_store::apply_to_headers(app->site_logins, utf8(url), map);
    std::wstring out;
    for (const auto& entry : map) {
        out += wide(entry.first) + L": " + wide(entry.second) + L"\r\n";
    }
    return out;
}
std::vector<std::pair<std::wstring, std::wstring>> headers_with_site_login(
        const App* app, const std::wstring& url,
        const std::vector<std::pair<std::wstring, std::wstring>>& parsed) {
    std::map<std::string, std::string> map;
    for (const auto& entry : parsed)
        merge_header_case_insensitive(map, utf8(entry.first), utf8(entry.second));
    if (app) credential_store::apply_to_headers(app->site_logins, utf8(url), map);
    std::vector<std::pair<std::wstring, std::wstring>> out;
    for (const auto& entry : map)
        out.emplace_back(wide(entry.first), wide(entry.second));
    return out;
}
bool apply_proxy(HINTERNET session, const std::wstring& proxy_url,
                 const std::wstring& proxy_bypass) {
    if (proxy_url.empty()) return true;
    WINHTTP_PROXY_INFO info{};
    info.dwAccessType = WINHTTP_ACCESS_TYPE_NAMED_PROXY;
    info.lpszProxy = const_cast<wchar_t*>(proxy_url.c_str());
    info.lpszProxyBypass = proxy_bypass.empty()
        ? const_cast<wchar_t*>(L"")
        : const_cast<wchar_t*>(proxy_bypass.c_str());
    return WinHttpSetOption(session, WINHTTP_OPTION_PROXY,
                            &info, sizeof(info)) != FALSE;
}
bool apply_proxy(HINTERNET session, const App* app) {
    return apply_proxy(session, app->proxy_url, app->proxy_bypass);
}

// Returns the folder (relative to the download directory) that a finished
// file should move into, matching core/categories.py DEFAULT_RULES. Custom
// rules live in native_settings.categories as a JSON array of objects.
// Store-only so every creation path (capture, File Info, manual add,
// grabber) can share the same policy.
std::wstring category_folder(Store& category_store, const Row& row) {
    const std::wstring& filename = row.filename;
    size_t dot = filename.find_last_of(L'.');
    std::wstring ext = dot == std::wstring::npos ? L"" : filename.substr(dot + 1);
    for (wchar_t& ch : ext) ch = towlower(ch);
    auto matches = [&](const std::wstring& list) {
        size_t pos = 0;
        while (pos < list.size()) {
            size_t end = list.find_first_of(L" \t", pos);
            std::wstring token = list.substr(pos, end == std::wstring::npos
                ? std::wstring::npos : end - pos);
            for (wchar_t& ch : token) ch = towlower(ch);
            if (!token.empty() && token.front() == L'.') token.erase(0, 1);
            if (!token.empty() && token == ext) return true;
            pos = end == std::wstring::npos ? list.size() : end + 1;
        }
        return false;
    };
    std::string custom = utf8(category_store.setting("categories"));
    {
        // Python-shaped dict config migrates to the native array shape once
        // and is persisted back; arrays are normalized in place as well.
        size_t first = custom.find_first_not_of(" \t\r\n");
        if (first != std::string::npos && custom[first] == '{') {
            auto converted = category_parity::convert_python_categories(custom);
            if (converted.ok) {
                custom = converted.json;
                category_store.set_setting("categories", wide(custom));
            } else {
                custom.clear();  // fall back to the default rules below
            }
        }
        // Native array text is used as authored (route_output guards unsafe
        // folders); normalization is available via category_parity for the
        // future Options dialog but must not silently rewrite stored rules.
    }
    if (!custom.empty()) {
        Json rules;
        if (JsonParser(custom).parse(rules) && rules.type == Json::Type::array) {
            URL_COMPONENTS parsed{};
            parsed.dwStructSize = sizeof(parsed);
            parsed.dwHostNameLength = DWORD(-1);
            std::wstring host;
            if (WinHttpCrackUrl(row.url.c_str(), DWORD(row.url.size()), 0, &parsed))
                host = folded(std::wstring(parsed.lpszHostName, parsed.dwHostNameLength));
            auto tokens = [](std::wstring text) {
                std::vector<std::wstring> result;
                size_t start = 0;
                while (start < text.size()) {
                    start = text.find_first_not_of(L" \t\r\n,", start);
                    if (start == std::wstring::npos) break;
                    size_t end = text.find_first_of(L" \t\r\n,", start);
                    result.push_back(folded(text.substr(start,
                        end == std::wstring::npos ? end : end - start)));
                    start = end == std::wstring::npos ? text.size() : end + 1;
                }
                return result;
            };
            for (const Json& rule : rules.items) {
                if (rule.type != Json::Type::object) continue;
                std::wstring folder = wide(rule.string("folder"));
                std::wstring extensions = wide(rule.string("extensions"));
                std::wstring domains = wide(rule.string("domains"));
                std::wstring mimes = wide(rule.string("mime"));
                const Json* minimum = rule.get("min_size");
                const Json* maximum = rule.get("max_size");
                auto limit = [](const Json* value) -> long long {
                    return value ? std::strtoll(value->text.c_str(), nullptr, 10) : 0;
                };
                long long min_bytes = limit(minimum), max_bytes = limit(maximum);
                if (extensions.empty() && domains.empty() && mimes.empty() &&
                    min_bytes <= 0 && max_bytes <= 0) continue;
                if (!extensions.empty() && !matches(extensions)) continue;
                if (min_bytes > 0 && row.size < min_bytes) continue;
                if (max_bytes > 0 && row.size > max_bytes) continue;
                if (!domains.empty()) {
                    bool found = false;
                    for (std::wstring pattern : tokens(domains)) {
                        if (pattern.starts_with(L"*.")) pattern.erase(0, 2);
                        if (host == pattern ||
                            (host.size() > pattern.size() &&
                             host.ends_with(L"." + pattern))) {
                            found = true;
                            break;
                        }
                    }
                    if (!found) continue;
                }
                // MIME-only custom rules require a persisted response type;
                // until one is available, never guess based on the extension.
                if (!mimes.empty()) continue;
                if (folder.empty()) return L"";
                std::wstring name = wide(rule.string("name"));
                size_t tag = 0;
                while ((tag = folder.find(L"{category}", tag)) != std::wstring::npos) {
                    folder.replace(tag, 10, name);
                    tag += name.size();
                }
                return folder;
            }
            return L""; // A supplied custom list replaces the default rules.
        }
    }
    static const std::pair<const wchar_t*, const wchar_t*> defaults[] = {
        {L"mp4 mkv webm avi mov flv wmv m4v ts m3u8 mpd", L"Video"},
        {L"mp3 flac wav ogg m4a aac opus", L"Music"},
        {L"zip rar 7z tar gz bz2 xz zst iso", L"Compressed"},
        {L"exe msi apk deb rpm dmg appimage", L"Programs"},
        {L"pdf doc docx xls xlsx ppt pptx csv txt odt rtf epub", L"Documents"},
        {L"jpg jpeg png gif webp bmp svg tiff", L"Images"},
    };
    for (const auto& rule : defaults)
        if (matches(rule.first)) return rule.second;
    return L"";
}
// Case-insensitive, separator-safe containment, mirroring Python
// destination_for's os.path.commonpath check (core/downloader.py:2271-2279).
// Both sides are made absolute first so ".", "..", mixed separators or a
// drive-relative name cannot escape the download root. `resolved` returns the
// normalized target; `relative` returns its root-relative remainder.
bool path_under_root(const std::wstring& root, const std::wstring& target,
                     std::wstring* resolved = nullptr,
                     std::wstring* relative = nullptr) {
    auto full_path = [](const std::wstring& value) {
        std::vector<wchar_t> buffer(32768);
        DWORD length = GetFullPathNameW(value.c_str(), DWORD(buffer.size()),
                                       buffer.data(), nullptr);
        std::wstring out = length > 0 && length < buffer.size()
            ? std::wstring(buffer.data(), length) : value;
        for (wchar_t& ch : out)
            if (ch == L'/') ch = L'\\';
        while (out.size() > 3 && out.back() == L'\\') out.pop_back();
        return out;
    };
    const std::wstring base_full = full_path(root);
    const std::wstring target_full = full_path(target);
    if (resolved) *resolved = target_full;
    if (relative) relative->clear();
    if (base_full.empty()) return false;
    const std::wstring base = folded(base_full);
    const std::wstring path = folded(target_full);
    bool inside = path == base;
    if (!inside && path.size() > base.size() && path.starts_with(base))
        inside = base.back() == L'\\' || path[base.size()] == L'\\';
    if (inside && relative) {
        std::wstring rest = target_full.substr(base_full.size());
        while (!rest.empty() && rest.front() == L'\\') rest.erase(0, 1);
        *relative = rest;
    }
    return inside;
}
// Rule folder for an explicit category name (Python destination_for's
// rule-by-name lookup): custom rule folder (with {category}) first, then the
// built-in folder names. "Archives" is the legacy spelling of "Compressed".
std::wstring category_named_folder(Store& store, const std::wstring& category) {
    if (category.empty() || category == L"General") return L"";
    const std::wstring selected =
        category == L"Archives" ? L"Compressed" : category;
    std::string text = utf8(store.setting("categories"));
    std::vector<ui_parity::NormalizedCategory> rules;
    size_t first = text.find_first_not_of(" \t\r\n");
    if (first != std::string::npos && text[first] == '{') {
        auto converted = category_parity::convert_python_categories(text);
        if (converted.ok) {
            rules = converted.categories;
            store.set_setting("categories", wide(converted.json));
        }
    } else if (!text.empty()) {
        auto normalized = category_parity::normalize_native_categories(text);
        if (normalized.ok) rules = normalized.categories;
    }
    for (const auto& rule : rules) {
        if (wide(rule.name) != selected) continue;
        // Python destination_for joins the rule folder verbatim: {category}
        // is substituted only by the final route (category_folder), never by
        // the by-name lookup.
        return wide(rule.folder);
    }
    static const std::pair<const wchar_t*, const wchar_t*> defaults[] = {
        {L"Video", L"Video"}, {L"Music", L"Music"},
        {L"Compressed", L"Compressed"}, {L"Programs", L"Programs"},
        {L"Documents", L"Documents"}, {L"Images", L"Images"}};
    for (const auto& rule : defaults)
        if (selected == rule.first) return rule.second;
    return L"";
}

// Python destination_for: an explicit non-General category selects the rule
// by name; otherwise the extension/domain inference decides.
std::wstring destination_subfolder(Store& store, const Row& row) {
    if (!row.category.empty() && row.category != L"General")
        return category_named_folder(store, row.category);
    return category_folder(store, row);
}

// The one destination policy for every row-creating path (manual Add, File
// Info placeholder, automatic capture, grabber, batch). Python add_url /
// show_file_info call destination_for and then os.makedirs BEFORE the
// duplicate check (core/downloader.py:2257-2280, app/main.py:3006-3012).
// A category folder is only accepted when it stays under `base`
// (case-insensitive, separator-safe); otherwise the download root is used.
// Returns false when `base` is empty or the folder cannot be created.
bool category_destination(Store& store, const std::wstring& base,
                          const std::wstring& filename,
                          const std::wstring& category,
                          const std::wstring& url, long long size,
                          std::wstring& folder) {
    folder = base;
    if (base.empty()) return false;
    Row row;
    row.filename = filename.empty() ? filename_from_url(url) : filename;
    row.url = url;
    row.size = size;
    row.category = category;
    const std::wstring sub = destination_subfolder(store, row);
    if (!sub.empty()) {
        const bool absolute = (sub.size() > 2 && sub[1] == L':' &&
                               (sub[2] == L'\\' || sub[2] == L'/')) ||
                              sub.starts_with(L"\\\\");
        std::wstring resolved;
        if (path_under_root(base, absolute ? sub : base + L"\\" + sub, &resolved))
            folder = resolved;
        // Else Python destination_for falls back to the download root: an
        // absolute (or ".."-escaping) category folder is not ours to use.
    }
    // Python os.makedirs(dest_dir, exist_ok=True) runs before the duplicate
    // check; a failed create must abort the add instead of starting a job
    // that can never write its partial file. SHCreateDirectoryExW returns
    // ERROR_ALREADY_EXISTS both for an existing directory and (on some
    // systems) for a plain file, so verify the result is a real directory.
    const int created = SHCreateDirectoryExW(nullptr, folder.c_str(), nullptr);
    if (created != ERROR_SUCCESS && created != ERROR_ALREADY_EXISTS)
        return false;
    const DWORD attributes = GetFileAttributesW(folder.c_str());
    return attributes != INVALID_FILE_ATTRIBUTES &&
           (attributes & FILE_ATTRIBUTE_DIRECTORY) != 0;
}

// Full destination for a manual add. Python add_url calls
// engine.destination_for(name, url=...) BEFORE _check_duplicate
// (app/main.py:3006-3012, core/downloader.py:2257-2280), so a same-name job
// already living in its category folder is found. Classifying against the
// download root instead would check duplicates in the wrong folder.
bool manual_destination(const App* app, const std::wstring& filename,
                        const std::wstring& url, long long size,
                        std::wstring& folder) {
    Store store(app->native_path);
    return category_destination(store, app->folder, filename, L"General",
                                url, size, folder);
}
std::wstring route_output(App* app, Store& db, long long id,
                           const std::wstring& folder,
                           const std::wstring& filename,
                           long long completed_size = 0) {
    Row row = db.find(id);
    row.filename = filename;
    if (completed_size > 0) row.size = completed_size;
    std::wstring sub = category_folder(db, row);
    if (sub.empty()) return folder;
    // Python DownloadTask._finalize re-resolves the category only while the
    // task still sits in the router's base directory (downloader.py:
    // 1171-1186). A job already inside a category -- or any other subfolder --
    // keeps its path: never nest Video\Music and never rename the completed
    // job itself. With a real configured root the test is root-relative, not
    // a suffix match, so a download root itself named "Video" still routes
    // into <root>\Video.
    if (app->folder.empty()) {
        // No configured download root: `folder` is just the row's own parent
        // (CLI --resume). Re-routing from it appended the category a second
        // time (Downloads\Video\Video). Only skip when that parent already is
        // the category destination; otherwise the historical append stands.
        auto folder_is_category_destination =
            [](std::wstring path, std::wstring want) {
            for (wchar_t& ch : path) {
                if (ch == L'/') ch = L'\\';
                ch = towlower(ch);
            }
            for (wchar_t& ch : want) {
                if (ch == L'/') ch = L'\\';
                ch = towlower(ch);
            }
            while (path.size() > 1 && path.back() == L'\\') path.pop_back();
            while (!want.empty() && want.back() == L'\\') want.pop_back();
            if (want.empty() || path.size() < want.size()) return false;
            if (path.compare(path.size() - want.size(), want.size(), want) != 0)
                return false;
            return path.size() == want.size() ||
                   path[path.size() - want.size() - 1] == L'\\';
        };
        if (folder_is_category_destination(folder, sub)) return folder;
    } else {
        std::wstring relative;
        if (!path_under_root(app->folder, folder, nullptr, &relative))
            return folder;
        if (!relative.empty()) return folder;
    }
    bool absolute = (sub.size() > 2 && sub[1] == L':' &&
                     (sub[2] == L'\\' || sub[2] == L'/')) ||
                    sub.starts_with(L"\\\\");
    if (!absolute) {
        // A configured relative subfolder must not escape the download root.
        std::wstring normalized = sub;
        for (wchar_t& ch : normalized) if (ch == L'/') ch = L'\\';
        size_t start = 0;
        while (start <= normalized.size()) {
            size_t end = normalized.find(L'\\', start);
            if (normalized.substr(start, end == std::wstring::npos
                    ? end : end - start) == L"..") return folder;
            if (end == std::wstring::npos) break;
            start = end + 1;
        }
    }
    std::wstring target_folder = absolute ? sub : folder + L"\\" + sub;
    if (!app->folder.empty()) {
        // Same containment as destination_for: an absolute category folder
        // must not redirect a finished download outside the root either.
        std::wstring resolved;
        if (!path_under_root(app->folder, target_folder, &resolved))
            return folder;
        target_folder = resolved;
    }
    int created = SHCreateDirectoryExW(nullptr, target_folder.c_str(), nullptr);
    if (created != ERROR_SUCCESS && created != ERROR_ALREADY_EXISTS &&
        created != ERROR_FILE_EXISTS) return folder;
    std::wstring candidate = target_folder + L"\\" + filename;
    if (GetFileAttributesW(candidate.c_str()) == INVALID_FILE_ATTRIBUTES)
        return candidate;
    // Never number the job's own file: it was just moved here.
    if (folded(candidate) == folded(row.path)) return candidate;
    for (int index = 1; index < 1000; ++index) {
        size_t dot = filename.find_last_of(L'.');
        std::wstring alternate = dot == std::wstring::npos
            ? filename + L" (" + std::to_wstring(index) + L")"
            : filename.substr(0, dot) + L" (" + std::to_wstring(index) + L")" +
              filename.substr(dot);
        std::wstring path = target_folder + L"\\" + alternate;
        if (GetFileAttributesW(path.c_str()) == INVALID_FILE_ATTRIBUTES) return path;
    }
    return folder;
}

// Win32 Ops for file_relocation::move_across_volumes. move() keeps the
// no-overwrite contract (flag 0); the cross-volume fallback copies into the
// destination directory, flushes, then renames atomically.
struct Win32MoveOps {
    unsigned long error = 0;
    bool move(const std::wstring& src, const std::wstring& dst) {
        if (MoveFileExW(src.c_str(), dst.c_str(), 0)) return true;
        error = GetLastError();
        return false;
    }
    bool copy(const std::wstring& src, const std::wstring& dst) {
        if (CopyFileExW(src.c_str(), dst.c_str(), nullptr, nullptr, nullptr,
                        COPY_FILE_FAIL_IF_EXISTS))
            return true;
        error = GetLastError();
        return false;
    }
    bool flush(const std::wstring& path) {
        HANDLE handle = CreateFileW(path.c_str(), GENERIC_WRITE, FILE_SHARE_READ,
                                   nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL,
                                   nullptr);
        if (handle == INVALID_HANDLE_VALUE) { error = GetLastError(); return false; }
        bool ok = FlushFileBuffers(handle) != FALSE;
        if (!ok) error = GetLastError();
        CloseHandle(handle);
        return ok;
    }
    bool exists(const std::wstring& path) {
        return GetFileAttributesW(path.c_str()) != INVALID_FILE_ATTRIBUTES;
    }
    unsigned long long size(const std::wstring& path) {
        WIN32_FILE_ATTRIBUTE_DATA data{};
        if (!GetFileAttributesExW(path.c_str(), GetFileExInfoStandard, &data)) {
            error = GetLastError();
            return 0;
        }
        return (static_cast<unsigned long long>(data.nFileSizeHigh) << 32) |
               data.nFileSizeLow;
    }
    bool remove(const std::wstring& path) { return DeleteFileW(path.c_str()) != FALSE; }
    unsigned long last_error() const { return error; }
};

// No-overwrite move that survives a volume change. `code` (when given) is
// L"DISK" for a full destination or L"IO" otherwise.
bool move_file_across_volumes(const std::wstring& src, const std::wstring& dst,
                             std::wstring& detail, std::wstring* code = nullptr) {
    Win32MoveOps ops;
    const file_relocation::MoveReport report =
        file_relocation::move_across_volumes(src, dst, ops);
    if (report.result != file_relocation::MoveResult::failed) {
        detail.clear();
        if (code) code->clear();
        return true;
    }
    detail = file_relocation::move_failure_message(report.error, report.win32_error);
    if (code) *code = file_relocation::move_error_code(report.error);
    return false;
}

// Publish a completed partial at its final path without ever overwriting an
// existing file. MoveFileEx without MOVEFILE_REPLACE_EXISTING refuses an
// existing target, which made resuming an already-complete transfer fail with
// a bogus IO error. A cross-volume temp folder is handled by
// move_file_across_volumes. If the target already holds the same bytes (size
// then SHA-256), the partial is redundant: keep the target and drop the
// partial. Anything else keeps BOTH files and reports a bounded reason (no
// paths). `code`, when given, receives L"DISK" or L"IO" on failure.
bool publish_completed_partial(const std::wstring& partial,
                               const std::wstring& target,
                               std::wstring& detail,
                               std::wstring* code = nullptr) {
    detail.clear();
    if (code) code->clear();
    if (partial.empty() || target.empty()) {
        detail = L"could not move the finished file into place";
        if (code) *code = L"IO";
        return false;
    }
    std::wstring move_detail, move_code;
    if (move_file_across_volumes(partial, target, move_detail, &move_code))
        return true;
    const DWORD attributes = GetFileAttributesW(target.c_str());
    if (attributes == INVALID_FILE_ATTRIBUTES ||
        (attributes & FILE_ATTRIBUTE_DIRECTORY) != 0) {
        detail = move_detail;
        if (code) *code = move_code.empty() ? L"IO" : move_code;
        return false;
    }
    if (code) *code = L"IO";
    // Hash only after the cheap size-independent existence checks; the
    // finalize stamp hashes the result anyway, so this stays bounded work.
    const auto partial_hash = sounds_checksum::compute_file_sha256(partial);
    const auto target_hash = sounds_checksum::compute_file_sha256(target);
    if (!partial_hash.ok || !target_hash.ok) {
        detail = L"the finished file already exists and its content could not "
                 L"be verified";
        return false;
    }
    if (partial_hash.bytes != target_hash.bytes ||
        partial_hash.hex != target_hash.hex) {
        detail = L"the finished file already exists with different content "
                 L"(target " + std::to_wstring(target_hash.bytes) +
                 L" bytes, partial " + std::to_wstring(partial_hash.bytes) +
                 L" bytes)";
        return false;
    }
    // Identical copy already in place. Removal is best-effort cleanup: the
    // verified target is the published file either way.
    DeleteFileW(partial.c_str());
    return true;
}

bool host_pattern_match(const std::wstring& host, const std::wstring& pattern) {
    // Minimal fnmatch: '*' matches any run, '?' one character.
    size_t h = 0, p = 0, star = std::wstring::npos, mark = 0;
    while (h < host.size()) {
        if (p < pattern.size() && (pattern[p] == L'?' || pattern[p] == host[h])) {
            ++h; ++p;
        } else if (p < pattern.size() && pattern[p] == L'*') {
            star = p++;
            mark = h;
        } else if (star != std::wstring::npos) {
            p = star + 1;
            h = ++mark;
        } else return false;
    }
    while (p < pattern.size() && pattern[p] == L'*') ++p;
    return p == pattern.size();
}
std::wstring url_host(const std::wstring& url) {
    URL_COMPONENTS parsed{};
    parsed.dwStructSize = sizeof(parsed);
    parsed.dwHostNameLength = DWORD(-1);
    if (!WinHttpCrackUrl(url.c_str(), DWORD(url.size()), 0, &parsed)) return L"";
    std::wstring host(parsed.lpszHostName, parsed.dwHostNameLength);
    for (wchar_t& ch : host) ch = towlower(ch);
    return host;
}
// Per-host segment-worker limit from native_settings.host_threads, a JSON
// object of host pattern -> connections, mirroring core/policy.py.
int host_thread_limit(Store& db, const std::wstring& url, int fallback = 4,
                      App* app = nullptr) {
    const std::wstring host = url_host(url);
    auto effective = [&](int base) {
        int limit = std::max(1, base);
        const int adaptive = app ? app->adaptive_host_limit(host) : 0;
        if (adaptive > 0) limit = std::min(limit, adaptive);
        return limit;
    };
    std::string text = utf8(db.setting("host_threads"));
    if (text.empty()) return effective(fallback);
    Json rules;
    if (!JsonParser(text).parse(rules) || rules.type != Json::Type::object)
        return effective(fallback);
    for (const auto& field : rules.fields) {
        std::wstring pattern = wide(field.first);
        for (wchar_t& ch : pattern) ch = towlower(ch);
        if (!host_pattern_match(host, pattern)) continue;
        double value = 0;
        if (field.second.type == Json::Type::number ||
            field.second.type == Json::Type::string)
            value = std::strtod(field.second.text.c_str(), nullptr);
        if (value <= 0) return effective(fallback);
        return effective(int(std::min(32.0, std::max(1.0, value))));
    }
    return effective(fallback);
}

// S7: rows are an exact contiguous partition of [0,total) with unique,
// non-negative idx values. idx order is NOT significant: a handoff appends a
// yielded tail under a fresh idx while the ranges stay a partition, so every
// consumer (resume, reset, checkpoint sums, completion) must use start-based
// ordering. This is the one layout invariant the dynamic engine maintains.
bool segment_layout(const std::vector<Segment>& parts, long long total) {
    if (parts.size() < 2 || parts.size() > 32 || total < 1) return false;
    std::vector<Segment> ordered = parts;
    std::sort(ordered.begin(), ordered.end(),
              [](const Segment& a, const Segment& b) { return a.start < b.start; });
    std::unordered_set<int> indices;
    long long next = 0;
    for (const auto& part : ordered) {
        if (part.index < 0 || !indices.insert(part.index).second ||
            part.start != next || part.end < part.start ||
            part.end >= total || part.current < part.start ||
            part.current > part.end + 1) return false;
        next = part.end + 1;
    }
    return next == total;
}

enum class SegmentResult { done, paused, error, refresh };

// Complete per-URL route: direct (pinned dialer), named proxy (separate
// CONNECT/forward transport), or unsupported (refuse; no fallback).
download_proxy_policy::RoutePlan download_route(
        HINTERNET session, const std::wstring& url,
        const std::wstring& proxy_url, const std::wstring& proxy_bypass) {
    const auto decision = download_proxy_route::select(
        session, url, WINHTTP_ACCESS_TYPE_DEFAULT_PROXY,
        proxy_url, proxy_url.empty() ? std::wstring_view{}
                                     : std::wstring_view(proxy_bypass));
    return download_proxy_policy::plan(utf8(url), decision);
}
download_proxy_policy::RoutePlan download_route(
        HINTERNET session, const std::wstring& url, const App* app) {
    return download_route(session, url, app->proxy_url, app->proxy_bypass);
}

bool probe_segment_source(const App* app, const Row& row, long long& total,
                           std::wstring& validator,
                           int* status_out = nullptr,
                           std::wstring* validator_out = nullptr,
                           std::wstring* last_modified_out = nullptr,
                           std::wstring* content_type_out = nullptr,
                           std::wstring* content_disposition_out = nullptr,
                           std::wstring* final_url_out = nullptr,
                           bool* accept_ranges_out = nullptr);

// --- download_redirect wiring helpers (Tasks 2) ---------------------------
// Stored captured headers are CRLF-delimited "Name: value" lines; the
// adapter wants name/value pairs (it drops Range/If-Range/Host/etc).
std::vector<std::pair<std::wstring, std::wstring>> parse_replay_headers(
        const std::wstring& headers) {
    std::vector<std::pair<std::wstring, std::wstring>> out;
    size_t pos = 0;
    while (pos <= headers.size()) {
        size_t end = headers.find_first_of(L"\r\n", pos);
        std::wstring line = headers.substr(
            pos, end == std::wstring::npos ? std::wstring::npos : end - pos);
        size_t colon = line.find(L':');
        if (colon != std::wstring::npos) {
            std::wstring name = line.substr(0, colon);
            std::wstring value = line.substr(colon + 1);
            while (!name.empty() && (name.back() == L' ' || name.back() == L'\t'))
                name.pop_back();
            size_t first = value.find_first_not_of(L" \t");
            size_t last = value.find_last_not_of(L" \t");
            value = first == std::wstring::npos ? L""
                : value.substr(first, last - first + 1);
            if (!name.empty()) out.emplace_back(std::move(name), std::move(value));
        }
        if (end == std::wstring::npos) break;
        pos = end + 1;
        if (headers[end] == L'\r' && pos < headers.size() &&
            headers[pos] == L'\n') ++pos;
    }
    return out;
}

// Overlay the durable origin leg's captured replay headers and dedicated
// cookies onto a local row copy. The row itself stores final-leg evidence;
// origin evidence lives in per-job settings and is never persisted onto it.
void apply_origin_leg_headers(Row& row, const std::wstring& stored,
                              const std::wstring& cookies) {
    if (stored.empty() && cookies.empty()) return;
    row.headers = stored;
    if (!cookies.empty() && cookies.size() <= 8192 &&
        cookies.find_first_of(L"\r\n") == std::wstring::npos &&
        cookies.find(L'\0') == std::wstring::npos)
        row.headers += L"Cookie: " + cookies + L"\r\n";
}

void replay_origin_leg_evidence(Store& db, Row& row) {
    apply_origin_leg_headers(
        row,
        db.setting(capture_parity::origin_headers_key(row.id).c_str()),
        db.setting(capture_parity::origin_cookies_key(row.id).c_str()));
}

// Captured request identity a probe may replay on same-origin hops only:
// stored headers (Referer/Cookie included) filtered through the transfer's
// own drop rules plus the matching site-login Basic value. Callers decide the
// origin boundary; probe_hop_fetch re-checks it on every hop.
using ProbeReplay = std::vector<std::pair<std::wstring, std::wstring>>;
ProbeReplay probe_replay_headers(const App* app, const std::wstring& url,
                                 const std::wstring& stored_headers) {
    ProbeReplay out;
    for (const auto& [name, value] : headers_with_site_login(
             app, url, parse_replay_headers(stored_headers))) {
        if (!download_redirect::detail::droppable_header(name) &&
            download_redirect::detail::ascii_lower(name) != L"accept-encoding" &&
            download_redirect::detail::header_token_ok(name, value))
            out.emplace_back(name, value);
    }
    return out;
}

struct ProbeHopResult {
    unsigned status = 0;
    std::wstring final_url;
    std::map<std::string, std::string> fields;
    std::string body;
};

// Shared bounded probe loop for preparation metadata and the File Info size
// probe. Manual redirects keep the same origin boundary as the transfer:
// `replay_for` is consulted while the hop is same-origin with `original`;
// on a cross-origin hop the SAME cross-origin filter as the download path
// is applied (browser-neutral fields kept, Referer reduced to its origin,
// credentials/session dropped) instead of sending nothing -- a signed CDN
// leg commonly rejects a headerless request outright. An https->http
// downgrade is refused. `range` is the probe's own Range and is the only
// Range ever sent; captured Range / If-Range / Host / framing headers were
// already dropped by the replay filter (and download_pinned_hop refuses
// unsafe overrides again).
bool probe_hop_fetch(
        const std::wstring& original,
        const std::function<ProbeReplay(const std::wstring&)>& replay_for,
        const std::wstring& user_agent, const std::wstring& proxy_url,
        const std::wstring& proxy_bypass, bool trusted_manual,
        const std::wstring& range, std::size_t max_body,
        const std::atomic<bool>* stop,
        const std::function<bool(
            unsigned, const std::map<std::string, std::string>&)>& accept,
        ProbeHopResult& out) {
    std::wstring current = original;
    for (std::size_t hop = 0; hop <= http_parity::kMaxDownloadRedirectHops;
         ++hop) {
        if (stop && *stop) return false;
        if (!valid_url(current)) return false;
        download_pinned_hop::Request req;
        req.url = current;
        req.trusted_manual = trusted_manual;
        req.user_agent = user_agent;
        req.configure_session = [&](HINTERNET session) {
            return apply_proxy(session, proxy_url, proxy_bypass);
        };
        req.proxy_route = [&](HINTERNET session, const std::wstring& target) {
            return download_route(session, target, proxy_url, proxy_bypass);
        };
        req.headers = {{L"Range", range}};
        if (capture_parity::same_origin(utf8(original), utf8(current))) {
            for (const auto& entry : replay_for(current))
                req.headers.push_back(entry);
        } else {
            // Captured replay: keep browser-neutral fields and reduce Referer
            // to its origin on the new origin; drop credentials/session data.
            ProbeReplay replay = replay_for(current);
            std::wstring captured_referer;
            for (const auto& [name, value] : replay)
                if (download_redirect::detail::ascii_lower(name) == L"referer")
                    captured_referer = value;
            for (const auto& entry :
                 capture_parity::filter_headers_for_cross_origin_hop(
                     replay, captured_referer))
                req.headers.push_back(entry);
        }
        req.options.stop_flag = stop;
        req.options.timeouts = {5000, 5000, 10000};
        req.options.max_body_bytes = std::numeric_limits<std::size_t>::max();
        unsigned status = 0;
        std::map<std::string, std::string> fields;
        bool accepted = false;
        req.on_headers = [&](unsigned code, const auto& headers) {
            status = code;
            fields = headers;
            if (!accept(code, headers)) return false;
            accepted = true;
            return true;
        };
        std::string body;
        req.on_body = [&](const char* data, std::size_t count) {
            std::size_t room = max_body - body.size();
            body.append(data, count < room ? count : room);
            return body.size() < max_body;
        };
        auto response = download_pinned_hop::fetch(req);
        if (!response.refusal.empty()) return false;
        if (status == 301 || status == 302 || status == 303 ||
            status == 307 || status == 308) {
            if (hop == http_parity::kMaxDownloadRedirectHops) return false;
            auto location = fields.find("location");
            if (location == fields.end()) return false;
            auto resolved = capture_parity::resolve_redirect_target(
                utf8(current), location->second);
            if (!resolved.ok) return false;
            const std::string from = capture_parity::lower(utf8(current));
            const std::string to = capture_parity::lower(resolved.url);
            if (from.rfind("https://", 0) == 0 &&
                to.rfind("http://", 0) == 0)
                return false;
            current = wide(resolved.url);
            continue;
        }
        if (!accepted) return false;
        out.status = status;
        out.final_url = current;
        out.fields = std::move(fields);
        out.body = std::move(body);
        return true;
    }
    return false;
}

bool allow_private_validation_skip() {
#ifdef MYDM_PRIVATE_HOST_FIXTURES
    return env(L"MYDM_NATIVE_ALLOW_PRIVATE_HOSTS") == L"1";
#else
    // A browser or another process can supply an inherited environment.
    // The standalone preview must never accept that as trusted provenance.
    return false;
#endif
}

// Redirect-target reprobes of migrated transfers must never use the old
// hostname WinHTTP probe. Every probe hop gets its own direct route check,
// complete DNS validation, literal connect and original-name TLS handshake.
bool pinned_transfer_probe(const App* app, const Row& row,
                            const std::wstring& target, long long& total,
                            std::wstring& validator, int* status_out = nullptr,
                            std::wstring* validator_out = nullptr,
                            bool replay_same_origin_headers = false,
                            std::wstring* last_modified_out = nullptr,
                            long long probe_start = 0, long long probe_length = 1,
                            std::vector<char>* probe_body = nullptr,
                            std::wstring* retry_after_out = nullptr,
                            std::wstring* content_type_out = nullptr,
                            std::wstring* content_disposition_out = nullptr,
                            std::wstring* final_url_out = nullptr,
                            bool* accept_ranges_out = nullptr) {
    std::wstring current = target;
    for (std::size_t hop = 0; hop <= http_parity::kMaxDownloadRedirectHops; ++hop) {
        unsigned status = 0;
        std::map<std::string, std::string> fields;
        download_pinned_hop::Request req;
        req.url = current;
        req.trusted_manual = row.origin == L"manual" ||
                             allow_private_validation_skip();
        req.user_agent = app->user_agent;
        req.configure_session = [&](HINTERNET session) {
            return apply_proxy(session, app);
        };
        req.proxy_route = [&](HINTERNET session, const std::wstring& url) {
            return download_route(session, url, app);
        };
        if (probe_length <= 0) return false;
        req.headers = {{L"Range", L"bytes=" + std::to_wstring(probe_start) +
                               L"-" + std::to_wstring(
                                   probe_start + probe_length - 1)}};
        // Eligibility probes retain the capture's safe request headers.
        // Same-origin hops replay them as-is; cross-origin hops reuse the
        // download path's filter (credentials/session/framing dropped, Referer
        // reduced to its origin, browser-neutral fields kept). Range comes
        // from this probe, never from the capture; If-Range would hide a
        // changed representation.
        if (replay_same_origin_headers) {
            std::vector<std::pair<std::wstring, std::wstring>> safe;
            std::wstring captured_referer;
            for (const auto& [name, value] : parse_replay_headers(row.headers)) {
                if (download_redirect::detail::droppable_header(name) ||
                    !download_redirect::detail::header_token_ok(name, value) ||
                    download_redirect::detail::ascii_lower(name) == L"accept-encoding")
                    continue;
                if (download_redirect::detail::ascii_lower(name) == L"referer")
                    captured_referer = value;
                safe.emplace_back(name, value);
            }
            if (capture_parity::same_origin(utf8(row.url), utf8(current))) {
                for (const auto& header : safe) req.headers.emplace_back(header);
            } else {
                for (const auto& header :
                     capture_parity::filter_headers_for_cross_origin_hop(
                         safe, captured_referer))
                    req.headers.emplace_back(header);
            }
        }
        // A range-ignoring 200 may declare a large Content-Length. Keep
        // the cap unrestrictive for its HEADERS, then refuse its body in
        // on_headers; only a genuine one-byte 206 is read below.
        req.options.max_body_bytes = std::numeric_limits<std::size_t>::max();
        req.options.timeouts = {5000, 5000, 5000};
        req.on_headers = [&](unsigned code,
                             const std::map<std::string, std::string>& h) {
            status = code;
            fields = h;
            return code == 206; // redirect/200: no body required for assessment
        };
        std::size_t received = 0;
        req.on_body = [&](const char* data, std::size_t count) {
            if (probe_body) {
                if (count > std::size_t(probe_length) - received) return false;
                probe_body->insert(probe_body->end(), data, data + count);
            } else if (count > 1 - received) {
                return false;
            }
            received += count;
            return true;
        };
        auto response = download_pinned_hop::fetch(req);
        if (!response.refusal.empty()) return false;
        if (status == 301 || status == 302 || status == 303 ||
            status == 307 || status == 308) {
            if (hop == http_parity::kMaxDownloadRedirectHops) return false;
            auto location = fields.find("location");
            if (location == fields.end()) return false;
            auto resolved = capture_parity::resolve_redirect_target(
                utf8(current), location->second);
            if (!resolved.ok) return false;
            const std::string from = capture_parity::lower(utf8(current));
            const std::string to = capture_parity::lower(resolved.url);
            if (from.rfind("https://", 0) == 0 && to.rfind("http://", 0) == 0)
                return false;
            current = wide(resolved.url);
            continue;
        }
        if (status_out) *status_out = int(status);
        if (final_url_out) *final_url_out = current;
        auto get = [&](const char* name) {
            auto it = fields.find(name);
            return it == fields.end() ? std::wstring{} : wide(it->second);
        };
        if (retry_after_out) *retry_after_out = get("retry-after");
        if (content_type_out) *content_type_out = get("content-type");
        if (content_disposition_out)
            *content_disposition_out = get("content-disposition");
        if (accept_ranges_out) *accept_ranges_out = !get("accept-ranges").empty();
        validator = http_parity::select_validator(
            std::wstring_view(get("etag")),
            std::wstring_view(get("last-modified"))).value;
        if (validator_out) *validator_out = validator;
        if (last_modified_out) *last_modified_out = get("last-modified");
        // A range-ignoring 200 is a valid answer to the reprobe: the caller's
        // redirect policy restarts from zero (and the partial is discarded
        // only through the gated reset). Do not read its body.
        if (status == 200) {
            auto length = http_parity::parse_content_length(
                std::wstring_view(get("content-length")));
            total = length ? static_cast<long long>(*length) : 0;
            return total > 0;
        }
        if (status != 206 || !response.transport.ok() ||
            received != std::size_t(probe_length))
            return false;
        auto range = http_parity::parse_content_range(
            std::wstring_view(get("content-range")));
        if (!range || range->first != std::uint64_t(probe_start) ||
            range->last != std::uint64_t(probe_start + probe_length - 1) ||
            get("content-length") != std::to_wstring(probe_length))
            return false;
        total = static_cast<long long>(range->total);
        if (total <= 0) return false;
        if (probe_body) return true; // exact bytes were collected above
        if (!validator.empty()) return true;
        // Captured jobs whose CDN sends no ETag/Last-Modified still resume:
        // a clean one-byte 206 with a valid total yields a synthetic size
        // validator. Manual jobs keep the strict validator requirement.
        if (row.origin == L"captured") {
            validator = http_parity::synthetic_size_validator<wchar_t>(
                std::uint64_t(total));
            if (validator_out) *validator_out = validator;
            return true;
        }
        return false;
    }
    return false;
}

bool probe_segment_source(const App* app, const Row& row, long long& total,
                           std::wstring& validator, int* status_out,
                           std::wstring* validator_out,
                           std::wstring* last_modified_out,
                           std::wstring* content_type_out,
                           std::wstring* content_disposition_out,
                           std::wstring* final_url_out,
                           bool* accept_ranges_out) {
    // An eligibility GET is a network request, not a harmless header check.
    // Reuse the same per-hop route attestation, full DNS validation, literal
    // dial and original-name TLS/Host as redirect-target reprobes. No
    // hostname-based fallback is permitted, even on a rejected 200/redirect.
    return pinned_transfer_probe(app, row, row.url, total, validator,
                                 status_out, validator_out, true,
                                 last_modified_out, 0, 1, nullptr, nullptr,
                                 content_type_out, content_disposition_out,
                                 final_url_out, accept_ranges_out);
}

// Structured form of the eligibility probe. A failed probe says nothing about
// the source's identity, so callers must not report it as a change.
struct SourceProbeResult {
    bool ok = false;
    int http_status = 0;
    bool transport_error = false;
    long long total = 0;
    std::wstring validator;
    std::wstring last_modified;
    std::wstring content_type;
    std::wstring content_disposition;
    std::wstring final_url;
    bool accept_ranges = false;
};

SourceProbeResult probe_segment_source_result(const App* app, const Row& row) {
    SourceProbeResult result;
    std::wstring validator, last_modified;
    result.ok = probe_segment_source(app, row, result.total, validator,
                                     &result.http_status, &validator,
                                     &last_modified, &result.content_type,
                                     &result.content_disposition,
                                     &result.final_url, &result.accept_ranges);
    result.validator = std::move(validator);
    result.last_modified = std::move(last_modified);
    result.transport_error = !result.ok && result.http_status == 0;
    return result;
}

// Restart-zero guard for the non-redirect (no reprobe hint) reset path: the
// pre-adapter single-stream/segment code rejected a 206 whose live
// validator was missing (saved bytes stay unverifiable -- keep the partial
// and fail) while accepting a fresh start when the server ignored the
// range (200) or presented a different live validator (changed resource).
// The adapter conflates those into one reset callback, so re-probe here
// BEFORE truncating anything: only a 200, or a probe with a non-empty live
// validator, may restart; anything else refuses the reset and the partial
// is preserved untouched.
bool reset_restart_allowed(const App* app, const Row& row) {
    long long total = 0;
    std::wstring validator, live;
    int status = 0;
    // Replay like the eligibility probe: a hotlink-protected origin rejects
    // a headerless re-probe, and the CDN leg needs the reduced Referer.
    pinned_transfer_probe(app, row, row.url, total, validator, &status, &live,
                          true);
    return status == 200 || !live.empty();
}

download_redirect::ReprobeResult reprobe_target(
        const App* app, const Row& row, const std::wstring& target) {
    download_redirect::ReprobeResult result;
    int status = 0;
    long long total = 0;
    std::wstring validator, retry_after;
    // The redirect target is exactly where the transfer's own headers were
    // filtered for the cross-origin hop; the reprobe must replay the same
    // filtered set (origin Referer, no credentials). A headerless reprobe
    // is rejected by such CDNs as 403 and surfaced as a fatal
    // `reprobe_failed`, so it must never be anonymous.
    if (pinned_transfer_probe(app, row, target, total, validator,
                              &status, nullptr, true, nullptr, 0, 1,
                              nullptr, &retry_after)) {
        result.ok = true;
        result.total = total > 0 ? std::uint64_t(total) : 0;
        result.validator = std::move(validator);
    }
    result.http_status = status;
    result.retry_after = std::move(retry_after);
    return result;
}

// Terminal failure detail persisted to native_jobs.error_message/error_code.
// Code and reason are short machine/display strings only; Store::fail()
// sanitizes and bounds them again before they reach SQLite.
struct FailureInfo {
    std::wstring code;
    std::wstring reason;
    bool empty() const { return code.empty() && reason.empty(); }
};

// Adapts Python's DownloadTask._classify_error / Segment.error_code using the
// existing http_parity classification and the transfer adapter's FetchResult.
// `peer_progress` is the native equivalent of _classify_refusal(): another
// segment moved bytes while this attempt was in flight, so 403/410 means the
// server's connection limit (SERVER_BUSY), not an expired link.
FailureInfo classify_transfer_failure(
        const download_redirect::TransferOutcome& out, bool peer_progress) {
    FailureInfo info;
    const int status = out.fetch.http_status;
    const DWORD win32 = out.fetch.win32_error;
    if (win32 == ERROR_DISK_FULL || win32 == ERROR_HANDLE_DISK_FULL) {
        info.code = L"DISK";
        info.reason = L"not enough free disk space";
    } else if (out.fetch_outcome == download_redirect::FetchOutcome::callback_failed ||
               win32 == ERROR_ACCESS_DENIED || win32 == ERROR_WRITE_FAULT ||
               win32 == ERROR_READ_FAULT) {
        info.code = L"IO";
        info.reason = L"could not write the downloaded data to disk";
        if (win32) info.reason += L" (error " + std::to_wstring(win32) + L")";
    } else if (status >= 100) {
        auto disposition = http_parity::classify_http(status, peer_progress);
        std::string code(http_parity::error_code(disposition));
        if (!code.empty()) {
            info.code = wide(code);
            info.reason = L"HTTP " + std::to_wstring(status);
            std::string detail = !out.fetch.reject_reason.empty()
                ? out.fetch.reject_reason : out.reason;
            if (!detail.empty())
                info.reason += L" (" + wide(detail) + L")";
            else if (out.outcome == download_redirect::CallerOutcome::retryable)
                info.reason += L" (retries exhausted)";
        }
    }
    if (info.code.empty()) {
        if (out.outcome == download_redirect::CallerOutcome::retryable) {
            info.code = L"HTTP_RETRYABLE";
            info.reason = L"network transfer failed after retries";
        } else {
            info.code = L"ERROR";
            std::string detail = !out.reason.empty() ? out.reason
                : download_redirect::fetch_outcome_name(out.fetch_outcome);
            info.reason = detail.empty() ? L"download failed" : wide(detail);
        }
    }
    return info;
}

// --- S7 dynamic segmentation ------------------------------------------------
// ONE synchronization primitive: DynamicPlan::mutex guards the in-memory
// segment table and every range handoff of a segmented attempt. Persisted
// table changes happen only in Store::split_segment's single transaction.
// A donor yields its tail only after pausing at a committed cursor: its sink
// writes while holding the mutex, flushes and checkpoints, and only then
// acknowledges. The tail starts at that exact cursor, so every byte is written
// by exactly one worker (no overlap, no hole). idx stays a stable identity
// rather than an ordering key, so no row is ever renumbered.
constexpr size_t kMaxSegments = 32;

enum class Handoff { none, requested, acked, done, failed };

struct DynamicSlot {
    Segment seg;              // committed layout row (start/end/current)
    long long live = 0;       // owner's in-memory cursor (>= seg.current)
    long long committed = 0;  // last cursor actually written to the file
    long long no_steal_through = -1;  // failed handoff cursor: wait for progress
    int owner = -1;           // worker id, -1 when unowned
    bool complete = false;    // no bytes left
    Handoff handoff = Handoff::none;
    unsigned long long handoff_epoch = 0;  // plan epoch when the pause began
    long long ack = -1;       // committed cursor reported by the donor
    bool fetch_closed = false;  // donor's transfer returned (connection done)
};

struct DynamicPlan {
    std::mutex mutex;
    std::condition_variable cv;
    std::vector<DynamicSlot> slots;
    // Bumped by reset_ex while holding the mutex. Any pause, ack or split that
    // captured an older epoch is refused, so a stale donor can never re-commit
    // an old-representation cursor or mark its prefix complete.
    unsigned long long epoch = 0;
    std::atomic<bool> abort{false};
    // H1 group commit: one flusher per interval snapshots every slot's
    // committed cursor, then persists them in one transaction.
    ULONGLONG last_flush = 0;
    // H4 split gate, guarded by mutex: rate estimate since the last split.
    ULONGLONG last_split_tick = 0;
    long long last_split_bytes = 0;
    // H5 effective counts for this attempt (configured without the session
    // override, and the effective value after it).
    int host_configured = 0;
    int host_ceiling = 0;
    // A1: whole-download stall clock shared by every worker, and the number
    // of workers currently reading a response (a refused connection is
    // not reading).
    download_tuning::DownloadClock clock;
    std::atomic<int> readers{0};
    // B3: at most one If-Range 200 resolution per run, and the adopted
    // identity (guarded by mutex) so peers can reload instead of restarting.
    std::atomic<bool> if_range_resolved{false};
    std::wstring adopted_validator;
    // C2: a worker saw an expiry-class refusal; the owner refreshes and
    // continues this run instead of failing the job outright.
    std::atomic<bool> refresh_requested{false};
};

// Defined with the resume sampling helpers below; used by transfer_segment to
// resolve a 200 answer to a bounded If-Range request without splicing bytes.
enum class SampleVerdict { verified, mismatch, unverifiable };
SampleVerdict verify_saved_bytes(const App* app, const Row& row,
                                 const std::wstring& partial,
                                 const std::vector<Segment>& parts,
                                 std::wstring* validator_out = nullptr);

SegmentResult transfer_segment(App* app, Row row, Segment part,
                               std::atomic<bool>& abort, std::atomic<bool>& stop,
                               std::atomic<long long>& progress_counter,
                               std::atomic<long long>& received_counter,
                               download_redirect::ResetBarrier* barrier,
                               FailureInfo* failure,
                               std::atomic<unsigned long long>* peer_epoch,
                               DynamicPlan* plan, int slot) {
    Store db(app->native_path);
    FileHandle file;
    file.h = CreateFileW(app->partial_path(row).c_str(), GENERIC_WRITE,
                         FILE_SHARE_READ | FILE_SHARE_WRITE, nullptr,
                         OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (file.h == INVALID_HANDLE_VALUE) return SegmentResult::error;
    // Epoch of the representation this worker's local part belongs to, set
    // after every reload. reset_ex bumps DynamicPlan::epoch so stale sinks,
    // acks and splits are refused even when they race the reset.
    unsigned long long part_epoch = 0;
    JobTrace* trace = app->trace_for(row.id);
    // Committed-cursor save. The epoch check and the SQLite write share the
    // plan mutex, so a reset can never be overwritten by a stale checkpoint.
    // Group commit (H1): a normal save flushes at most once per job interval;
    // pause, handoff, finish and shutdown force one. The cursor is captured
    // BEFORE the flush, and a skipped flush persists nothing, so SQLite can
    // never record bytes that are not durable.
    auto checkpoint = [&](bool force = false) {
        if (force) {
            // Per-worker forced save: only this worker's cursor is published.
            const long long cursor = part.current;
            const ULONGLONG flush_start = trace ? GetTickCount64() : 0;
            if (!FlushFileBuffers(file.h)) return false;
            if (trace)
                trace->record_flush(GetTickCount64() - flush_start);
            std::lock_guard<std::mutex> lock(plan->mutex);
            if (plan->epoch != part_epoch) return false;
            const ULONGLONG checkpoint_start = trace ? GetTickCount64() : 0;
            const bool ok = db.checkpoint(row.id, part.index, cursor);
            if (trace)
                trace->record_checkpoint(GetTickCount64() - checkpoint_start);
            return ok;
        }
        // Group commit: one worker per interval snapshots every slot's
        // COMMITTED cursor, flushes once, then persists the snapshots in one
        // transaction. Buffered bytes are never in this snapshot.
        std::vector<std::pair<int, long long>> snapshot;
        unsigned long long snapshot_epoch = 0;
        {
            std::lock_guard<std::mutex> lock(plan->mutex);
            const ULONGLONG now = GetTickCount64();
            if (!download_tuning::group_commit_due(now, plan->last_flush))
                return true;
            plan->last_flush = now;
            snapshot_epoch = plan->epoch;
            for (const DynamicSlot& state : plan->slots)
                if (!state.complete && state.committed >= state.seg.start)
                    snapshot.push_back({state.seg.index, state.committed});
        }
        if (snapshot.empty()) return true;
        const ULONGLONG flush_start = trace ? GetTickCount64() : 0;
        if (!FlushFileBuffers(file.h)) return false;
        if (trace) trace->record_flush(GetTickCount64() - flush_start);
        std::lock_guard<std::mutex> lock(plan->mutex);
        // A reset during the flush invalidates the snapshot; abort the
        // persist rather than overwriting the new representation.
        if (!download_tuning::snapshot_still_current(snapshot_epoch,
                                                     plan->epoch))
            return true;
        const ULONGLONG checkpoint_start = trace ? GetTickCount64() : 0;
        const bool ok = db.checkpoint_many(row.id, snapshot);
        if (trace)
            trace->record_checkpoint(GetTickCount64() - checkpoint_start);
        return ok;
    };
    // The attempt's request identity can be local-only: durable origin-leg
    // replay headers (never persisted on the row) or the signed-link URL
    // override. reload_state refreshes mutable transfer state from the store,
    // so keep that attempt context instead of restoring the persisted final
    // leg over it.
    const std::wstring attempt_url = row.url;
    const std::wstring attempt_headers = row.headers;
    // Reload on each attempt. A stale attempt must never checkpoint after
    // leaving the barrier, even when pause or retry races a reset.
    auto reload_state = [&]() {
        Row fresh = db.find(row.id);
        if (fresh.id != row.id) return false;
        fresh.url = attempt_url;
        fresh.headers = attempt_headers;
        row = std::move(fresh);
        for (const Segment& seg : db.segments(row.id))
            if (seg.index == part.index) { part = seg; return true; }
        return false;
    };
    if (part.current > part.end) {
        {
            std::lock_guard<std::mutex> lock(plan->mutex);
            if (plan->epoch == part_epoch) {
                plan->slots[slot].seg = part;
                plan->slots[slot].complete = true;
            }
        }
        return SegmentResult::done;
    }

    enum class AttemptOutcome { done, retry, fatal, paused, refresh };
    std::wstring retry_after;
    FailureInfo attempt_failure;
    bool attempt_reset_aborted = false;
    int attempts_without_progress = 0;
    // 403/410 refusals classified SERVER_BUSY because peers kept moving.
    // Bounded independently: peer progress must not keep this worker alive
    // forever, while this segment's own progress proves the slot works again.
    int busy_attempts = 0;
    while (!stop && !abort) {
        // S7: honour a pending range handoff before starting another attempt.
        if (plan) {
            Handoff state;
            {
                std::lock_guard<std::mutex> lock(plan->mutex);
                state = plan->slots[slot].handoff;
            }
            if (state == Handoff::acked || state == Handoff::done ||
                state == Handoff::failed)
                return SegmentResult::done;
            if (state == Handoff::requested) {
                // Pause between attempts at a committed cursor. The ack is
                // refused when a reset changed the epoch since the request.
                if (!checkpoint(true)) {
                    std::lock_guard<std::mutex> lock(plan->mutex);
                    DynamicSlot& now = plan->slots[slot];
                    const bool stale = plan->epoch != part_epoch ||
                                       now.handoff_epoch != plan->epoch;
                    if (now.handoff == Handoff::requested)
                        now.handoff = Handoff::failed;
                    plan->cv.notify_all();
                    return stale ? SegmentResult::done : SegmentResult::error;
                }
                std::lock_guard<std::mutex> lock(plan->mutex);
                DynamicSlot& state_now = plan->slots[slot];
                if (state_now.handoff == Handoff::requested &&
                    plan->epoch == part_epoch &&
                    state_now.handoff_epoch == plan->epoch) {
                    state_now.ack = part.current;
                    state_now.seg.current = part.current;
                    state_now.handoff = Handoff::acked;
                } else if (state_now.handoff == Handoff::requested) {
                    state_now.handoff = Handoff::failed;
                }
                plan->cv.notify_all();
                return SegmentResult::done;
            }
        }
        // Generation captured BEFORE reloading segment/row state for this
        // attempt's snapshot (download_redirect splice step).
        const std::uint64_t expected_generation = barrier
            ? barrier->generation()
            : download_redirect::ResetBarrier::kInvalidGeneration;
        if (barrier && !barrier->accepting_workers()) {
            if (!barrier->wait_until_accepting([&] { return stop || abort; }, 60000))
                return stop ? SegmentResult::paused : SegmentResult::error;
            continue;
        }
        unsigned long long epoch_before = 0;
        {
            std::lock_guard<std::mutex> lock(plan->mutex);
            epoch_before = plan->epoch;
        }
        if (!reload_state()) return SegmentResult::error;
        {
            std::lock_guard<std::mutex> lock(plan->mutex);
            if (plan->epoch != epoch_before) {
                // A reset raced the reload: re-enter with the new state.
                if (!stop && !abort) Sleep(1);
                continue;
            }
            part_epoch = epoch_before;
        }
        if (part.current > part.end) {
            {
                std::lock_guard<std::mutex> lock(plan->mutex);
                if (plan->epoch == part_epoch) {
                    plan->slots[slot].seg = part;
                    plan->slots[slot].complete = true;
                }
            }
            return SegmentResult::done;
        }
        long long attempt_start = part.current;
        long long progress_before = progress_counter.load();
        (void)progress_before; // committed baseline kept for the audit trail
        // "Made progress" for retry/reconnect decisions is about bytes
        // received from the network, including ones still buffered.
        long long received_before = received_counter.load();
        // Peer signal for this attempt only: a shared monotonic epoch plus
        // this worker's own byte count. It is NOT progress_counter, which
        // includes this segment's writes and is zeroed by reset_ex.
        unsigned long long peer_epoch_before =
            peer_epoch ? peer_epoch->load() : 0;
        unsigned long long own_written = 0;
        retry_after.clear();
        attempt_reset_aborted = false;
        // Set when this attempt starts reading a body; feeds the shared
        // readers count (another worker reading means a refusal is pressure).
        bool reading_this_attempt = false;
        AttemptOutcome outcome = [&]() -> AttemptOutcome {
            download_redirect::SegmentTransferRequest req{};
            req.url = row.url;
            req.segment_start = std::uint64_t(part.start);
            req.segment_current = std::uint64_t(part.current);
            req.segment_end = std::uint64_t(part.end);
            req.known_total = row.size > 0 ? std::uint64_t(row.size) : 0;
            req.has_saved_bytes = true; // another segment may already be committed
            const bool unstable = app->validators_unstable(url_host(row.url));
            // An unstable host may only be resumed by size: a synthetic
            // validator makes the transfer accept a matching total without
            // trusting (or sending) a flapping entity tag.
            std::wstring identity = row.validator;
            if (plan) {
                std::lock_guard<std::mutex> lock(plan->mutex);
                if (!plan->adopted_validator.empty())
                    identity = plan->adopted_validator;
            }
            req.saved_validator = unstable && row.size > 0
                ? http_parity::synthetic_size_validator<wchar_t>(
                      std::uint64_t(row.size))
                : identity;
            req.ignore_last_modified = app->ignore_last_modified;
            req.suppress_if_range = unstable;
            req.headers = headers_with_site_login(
                app, row.url, parse_replay_headers(row.headers));
            req.user_agent = app->user_agent;
            req.access_type = WINHTTP_ACCESS_TYPE_DEFAULT_PROXY;
            req.pinned_transport = true;
            req.barrier = barrier;
            req.expected_barrier_generation = expected_generation;
            req.allow_private_validation_skip = allow_private_validation_skip();
            req.allow_private_manual = row.origin == L"manual";
            req.timeout_resolve_ms = 5000;
            req.timeout_connect_ms = 10000;
            req.timeout_send_ms = 5000;
            req.timeout_receive_ms = 15000;
            auto& cb = req.callbacks;
            cb.stop = &stop;
            cb.configure_session = [&](HINTERNET session) {
                return apply_proxy(session, app);
            };
            cb.proxy_route = [&](HINTERNET session,
                                        const std::wstring& url) {
                return download_route(session, url, app);
            };
            cb.acquire = [&](std::size_t wanted) {
                return app->limiter.acquire(row.id, static_cast<long long>(wanted), &stop);
            };
            ULONGLONG last_save = GetTickCount64();
            // H2/H3: coalesce 64 KiB network reads into large sequential
            // writes. The buffer is per attempt; buffer-full, pause, handoff
            // and finish flush it, so the committed cursor never runs ahead.
            std::vector<char> pending;
            pending.reserve(download_tuning::kWriteCoalesceBytes);
            long long pending_offset = part.current;
            ULONGLONG last_write = GetTickCount64();
            auto write_pending_locked = [&]() -> bool {
                if (pending.empty()) return true;
                DynamicSlot& state = plan->slots[slot];
                if (plan->epoch != part_epoch) { pending.clear(); return false; }
                if (state.handoff == Handoff::acked ||
                    state.handoff == Handoff::done) {
                    pending.clear();
                    return false;
                }
                LARGE_INTEGER seek{};
                seek.QuadPart = pending_offset;
                DWORD written = 0;
                const std::size_t size = pending.size();
                if (!SetFilePointerEx(file.h, seek, nullptr, FILE_BEGIN) ||
                    !WriteFile(file.h, pending.data(), DWORD(size), &written,
                               nullptr) ||
                    written != size) {
                    pending.clear();
                    return false;
                }
                part.current = pending_offset + static_cast<long long>(size);
                state.live = part.current;
                // Persisted cursors come from committed bytes only.
                state.committed = part.current;
                pending_offset = part.current;
                pending.clear();
                last_write = GetTickCount64();
                if (trace) trace->note_commit(last_write);
                progress_counter += static_cast<long long>(size);
                own_written += size;
                if (peer_epoch) peer_epoch->fetch_add(size);
                return true;
            };
            auto flush_pending = [&]() -> bool {
                std::lock_guard<std::mutex> lock(plan->mutex);
                return write_pending_locked();
            };
            // Best-effort drain on every exit path (fatal, abort, retry,
            // connect-loop restart). Normal pause/finish already drained.
            struct PendingGuard {
                std::vector<char>& data;
                std::function<bool()> flush;
                ~PendingGuard() { if (!data.empty()) flush(); }
            } pending_guard{pending, flush_pending};
            cb.sink = [&, last_save](const void* data, std::size_t size,
                                     std::uint64_t offset) mutable {
                // State checks and the coalesced write share plan->mutex, so
                // a split can never overlap a donor write and a reset can
                // never truncate underneath one.
                bool pause_now = false, save_now = false;
                const ULONGLONG wait_start = trace ? GetTickCount64() : 0;
                {
                    std::lock_guard<std::mutex> lock(plan->mutex);
                    if (trace)
                        trace->mutex_wait_ms.fetch_add(static_cast<long long>(
                            GetTickCount64() - wait_start));
                    DynamicSlot& state = plan->slots[slot];
                    // Never write for a representation reset underneath us.
                    if (plan->epoch != part_epoch) {
                        pending.clear();
                        return false;
                    }
                    if (state.handoff == Handoff::acked ||
                        state.handoff == Handoff::done) {
                        pending.clear();
                        return false;
                    }
                    if (state.handoff == Handoff::requested) {
                        pause_now = true;
                    } else {
                        const long long buffered_end =
                            pending_offset + static_cast<long long>(pending.size());
                        if (part.current < part.start ||
                            buffered_end > part.end ||
                            offset != std::uint64_t(buffered_end) ||
                            size > std::uint64_t(part.end - buffered_end + 1))
                            return false;
                        pending.insert(pending.end(),
                            static_cast<const char*>(data),
                            static_cast<const char*>(data) + size);
                        // Published for split decisions; the handoff pause
                        // flushes this buffer before acknowledging it.
                        state.live = pending_offset +
                                     static_cast<long long>(pending.size());
                        // Received includes buffered bytes: UI/speed,
                        // split-rate and reconnect decisions use it.
                        received_counter += static_cast<long long>(size);
                        // A1: keep the whole-download stall clock on the
                        // received-bytes path (a cheap relaxed store).
                        if (plan) {
                            if (!reading_this_attempt) {
                                reading_this_attempt = true;
                                plan->readers.fetch_add(1);
                            }
                            plan->clock.on_data(GetTickCount64());
                        }
                        if (trace) {
                            trace->worker_bytes[slot].fetch_add(
                                static_cast<long long>(size));
                            trace->add_live(static_cast<long long>(size));
                            trace->note_buffered(
                                static_cast<long long>(pending.size()));
                        }
                        // Fast workers coalesce to 1 MiB; a slow trickle is
                        // written at least every kWriteDrainMs.
                        if (download_tuning::should_drain(
                                pending.size(),
                                GetTickCount64() - last_write) &&
                            !write_pending_locked())
                            return false;
                        save_now = GetTickCount64() - last_save >= 400;
                    }
                }
                if (pause_now) {
                    // Yield only at a committed cursor: write the buffered
                    // prefix, flush it and persist it before the tail moves.
                    if (!flush_pending() || !checkpoint(true)) {
                        std::lock_guard<std::mutex> lock(plan->mutex);
                        plan->slots[slot].handoff = Handoff::failed;
                        plan->cv.notify_all();
                        return false;
                    }
                    std::lock_guard<std::mutex> lock(plan->mutex);
                    DynamicSlot& state = plan->slots[slot];
                    if (plan->epoch != part_epoch ||
                        state.handoff != Handoff::requested ||
                        state.handoff_epoch != plan->epoch) {
                        if (state.handoff == Handoff::requested)
                            state.handoff = Handoff::failed;
                        plan->cv.notify_all();
                        return false;
                    }
                    state.ack = part.current;
                    state.seg.current = part.current;
                    state.handoff = Handoff::acked;
                    plan->cv.notify_all();
                    return false;
                }
                if (save_now) {
                    if (!checkpoint()) return false;
                    app->post_updated();
                    last_save = GetTickCount64();
                }
                return true;
            };
            cb.checkpoint = [&](std::uint64_t offset) {
                return flush_pending() &&
                       offset == std::uint64_t(part.current) &&
                       checkpoint(true);
            };
            cb.finish_segment = [&]() {
                return flush_pending() && checkpoint(true);
            };
            // Reset the committed cursors before any destructive file change.
            // Without a trustworthy re-probe, or with a different layout,
            // keep the old file and refuse to splice the representations.
            cb.reset_ex = [&](std::uint64_t& new_start,
                              const download_redirect::ReprobeResult& hint,
                              bool have_hint) {
                if (!have_hint || !hint.total || hint.total != std::uint64_t(row.size) ||
                    !http_parity::saved_validator(std::wstring_view(hint.validator)))
                    return false;
                unsigned long long reset_epoch = 0;
                {
                    // The persisted reset and the in-memory invalidation are
                    // one critical section: no donor can checkpoint or ack an
                    // old cursor between them, and every pending handoff is
                    // discarded with an epoch bump.
                    std::lock_guard<std::mutex> lock(plan->mutex);
                    if (!db.reset_segments(row.id, hint.validator)) return false;
                    reset_epoch = ++plan->epoch;
                    for (DynamicSlot& state : plan->slots) {
                        state.seg.current = state.seg.start;
                        state.live = state.seg.start;
                        state.committed = state.seg.start;
                        state.complete = state.seg.current > state.seg.end;
                        state.handoff = Handoff::none;
                        state.handoff_epoch = 0;
                        state.ack = -1;
                        state.no_steal_through = -1;
                        state.fetch_closed = false;
                    }
                    plan->cv.notify_all();
                }
                // Same-size file: every range must be overwritten from its
                // start. Truncating would only introduce a crash window.
                row.validator = hint.validator;
                row.done = 0;
                progress_counter = 0;
                received_counter = 0;
                part.current = part.start;
                part_epoch = reset_epoch;
                pending.clear();
                pending_offset = part.start;
                if (trace) trace->reset_live();
                new_start = std::uint64_t(part.start);
                return true;
            };
            cb.reprobe = [&](const std::wstring& target) {
                return reprobe_target(app, row, target);
            };
            if (trace) trace->connects.fetch_add(1);
            download_redirect::TransferOutcome out =
                download_redirect::fetch_for_segment(req);
            if (trace)
                trace->record_status(out.fetch.http_status, out.fetch.win32_error);
            retry_after = out.retry_after;
            // B3: a 200 answer to a bounded If-Range request means the file
            // changed or the server ignored the range. Never splice it.
            // Resolve at most once per run with a plain Range sampling probe:
            // equal bytes mean a mirror with a different date (adopt it and
            // retry the same part); different bytes are a real change.
            {
                const auto saved_identity = http_parity::saved_validator(
                    std::wstring_view(req.saved_validator));
                const bool bounded_if_range =
                    out.fetch.http_status == 200 && part.end >= part.start &&
                    !req.suppress_if_range &&
                    http_parity::send_if_range(saved_identity,
                                               req.ignore_last_modified);
                if (bounded_if_range && plan) {
                    bool peer_adopted = false;
                    {
                        std::lock_guard<std::mutex> lock(plan->mutex);
                        peer_adopted = !plan->adopted_validator.empty() &&
                            plan->adopted_validator != row.validator;
                    }
                    if (peer_adopted) return AttemptOutcome::retry;
                    if (!plan->if_range_resolved.exchange(true)) {
                        std::wstring mirror;
                        const Segment sample{part.index, part.start, part.end,
                                             part.current};
                        const SampleVerdict verdict = verify_saved_bytes(
                            app, row, app->partial_path(row), {sample}, &mirror);
                        if (verdict == SampleVerdict::mismatch) {
                            attempt_failure = {L"INTEGRITY",
                                L"the source changed since the partial download"};
                            return AttemptOutcome::fatal;
                        }
                        if (verdict == SampleVerdict::verified &&
                            !mirror.empty()) {
                            std::wstring adopted = mirror;
                            if (db.update(row.id, "downloading", row.done,
                                          row.size, &adopted)) {
                                std::lock_guard<std::mutex> lock(plan->mutex);
                                plan->adopted_validator = adopted;
                                return AttemptOutcome::retry;
                            }
                        }
                    }
                }
            }
            download_tuning::RefusalAction refusal_action =
                download_tuning::RefusalAction::none;
            if (out.outcome != download_redirect::CallerOutcome::done &&
                out.outcome != download_redirect::CallerOutcome::paused) {
                // Peer progress since this attempt began proves the server is
                // limiting connections rather than the link expiring. Other
                // workers only: this attempt's own writes are excluded.
                bool peer_progress = peer_epoch &&
                    http_parity::peer_advanced(peer_epoch_before,
                                               peer_epoch->load(), own_written);
                FailureInfo info = classify_transfer_failure(out, peer_progress);
                if (!info.empty()) {
                    const int status = out.fetch.http_status;
                    // A1/A2: decide expiry vs busy from context, not status
                    // alone. A browser-captured job counts as "ever had data":
                    // its link may expire while it waits in the queue.
                    download_tuning::RefusalInput refusal;
                    refusal.status = status;
                    refusal.has_retry_after = !out.retry_after.empty();
                    refusal.stalled = plan &&
                        plan->clock.stalled(GetTickCount64());
                    refusal.another_worker_reading = plan &&
                        plan->readers.load(std::memory_order_relaxed) >
                            (reading_this_attempt ? 1 : 0);
                    refusal.ever_received_data_or_captured =
                        row.origin == L"captured" || row.done > 0 ||
                        (plan && plan->clock.has_data());
                    refusal.login_challenge =
                        download_tuning::login_challenge_scheme(
                            out.fetch.auth_challenge);
                    refusal_action =
                        download_tuning::classify_refusal(refusal);
                    int active_connections = 0;
                    {
                        std::lock_guard<std::mutex> lock(plan->mutex);
                        for (const DynamicSlot& state : plan->slots)
                            if (state.owner >= 0) ++active_connections;
                    }
                    // A4: a wait_busy refusal is connection pressure; an
                    // expired one is not. Transport errors keep their
                    // existing counting.
                    const bool busy_class =
                        refusal_action == download_tuning::RefusalAction::wait_busy ||
                        info.code == L"SERVER_BUSY";
                    const bool expiry_class =
                        refusal_action == download_tuning::RefusalAction::expired ||
                        (!busy_class && (info.code == L"NEEDS_REFRESH" ||
                                         info.code == L"AUTH_REQUIRED"));
                    app->note_host_pressure(
                        row.url, status, out.fetch.win32_error,
                        busy_class, expiry_class, active_connections,
                        plan->host_configured);
                    if (refusal_action ==
                            download_tuning::RefusalAction::wait_busy &&
                        http_parity::classify_http(status, false) ==
                            http_parity::HttpDisposition::needs_refresh) {
                        // 403/410-family answered while the job is moving:
                        // report it as busy so this part retries.
                        info.code = L"SERVER_BUSY";
                        info.reason = L"HTTP " + std::to_wstring(status) +
                                      L" (server busy)";
                    } else if (refusal_action ==
                               download_tuning::RefusalAction::invalid_response) {
                        // No byte ever arrived and this is not a captured
                        // job: refreshing the page cannot help.
                        info.code = L"HTTP_FATAL";
                        info.reason = L"HTTP " + std::to_wstring(status) +
                                      L" (refused before any data)";
                    }
                    attempt_failure = std::move(info);
                }
            }
            if (out.was_reset_aborted) {
                attempt_reset_aborted = true;
                return AttemptOutcome::retry;
            }
            switch (out.outcome) {
                case download_redirect::CallerOutcome::done:
                    return AttemptOutcome::done;
                case download_redirect::CallerOutcome::paused:
                    return AttemptOutcome::paused;
                case download_redirect::CallerOutcome::retryable:
                    return AttemptOutcome::retry;
                case download_redirect::CallerOutcome::error:
                default:
                    if (refusal_action ==
                        download_tuning::RefusalAction::wait_busy) {
                        // A busy refusal keeps this part alive. While the
                        // whole job is stalled the 5-minute no-data budget is
                        // the bound; while peers are moving it is not
                        // consumed at all.
                        const unsigned long long quiet = plan
                            ? plan->clock.quiet_for_ms(GetTickCount64()) : 0;
                        if (download_tuning::busy_budget_exhausted(quiet))
                            return AttemptOutcome::fatal;
                        return AttemptOutcome::retry;
                    }
                    // C2: a stalled refusal is expiry -- hand it to the
                    // owner's gated refresh instead of failing the job.
                    if (refusal_action ==
                        download_tuning::RefusalAction::expired)
                        return AttemptOutcome::refresh;
                    // Python's _download_segment retries a 403/410 refusal
                    // classified "busy" (backoff, MAX_ATTEMPTS). The fetch
                    // layer cannot see peer progress, so it reports error;
                    // recover the retry here. Without peer progress the code
                    // stays NEEDS_REFRESH and remains fatal for refresh.
                    if (attempt_failure.code == L"SERVER_BUSY" &&
                        ++busy_attempts <= 12)
                        return AttemptOutcome::retry;
                    return AttemptOutcome::fatal;
            }
        }();
        if (reading_this_attempt) {
            reading_this_attempt = false;
            if (plan) plan->readers.fetch_sub(1);
        }
        if (outcome == AttemptOutcome::refresh) {
            if (plan) plan->refresh_requested = true;
            if (failure) *failure = attempt_failure;
            return SegmentResult::refresh;
        }

        if (plan) {
            std::lock_guard<std::mutex> lock(plan->mutex);
            const Handoff state = plan->slots[slot].handoff;
            if (state == Handoff::acked || state == Handoff::done ||
                state == Handoff::failed)
                return SegmentResult::done;
        }
        if (outcome == AttemptOutcome::done) {
            if (plan) {
                std::lock_guard<std::mutex> lock(plan->mutex);
                if (plan->epoch == part_epoch) {
                    DynamicSlot& state = plan->slots[slot];
                    state.seg.current = part.current;
                    if (state.seg.current > state.seg.end)
                        state.complete = true;
                }
            }
            return SegmentResult::done;
        }
        if (outcome == AttemptOutcome::fatal) {
            if (failure) *failure = attempt_failure;
            return SegmentResult::error;
        }
        if (outcome == AttemptOutcome::paused || stop) {
            return SegmentResult::paused;
        }
        if (attempt_reset_aborted) {
            // Peer reset / lost claim / stale snapshot: reload on re-entry.
            // Retry WITHOUT counting attempts_without_progress and without
            // the long backoff.
            if (!stop && !abort) Sleep(10);
            continue;
        }
        if (abort) return SegmentResult::error;
        // Retryable (503/429/5xx, stall, transient network): persist progress,
        // then back off. Attempts only count when nobody is progressing
        // (mirrors Python's _classify_refusal "busy" logic), so a segment
        // rejected by a per-connection-limiting CDN waits for a free slot
        // instead of failing while its peers download. The signed-MP4
        // 503-retry behaviour is preserved: fetch_for_segment surfaces the
        // raw Retry-After, consumed by retry_delay below exactly as before.
        bool any_progress = part.current > attempt_start ||
                            received_counter.load() > received_before;
        if (part.current > attempt_start) busy_attempts = 0;
        // While the job as a whole is receiving data elsewhere, a refused or
        // failed part must not consume its retry budget.
        const bool job_progressing =
            plan && !plan->clock.stalled(GetTickCount64());
        if (part.current > attempt_start || any_progress) {
            attempts_without_progress = 0;
        } else if (!job_progressing &&
                   ++attempts_without_progress >= 12) {
            if (failure) *failure = attempt_failure;
            return SegmentResult::error;
        }
        double unit = double((GetTickCount64() ^
                              (ULONGLONG(part.index + 1) * 2654435761ULL)) % 1000) / 1000.0;
        std::chrono::sys_seconds now =
            std::chrono::time_point_cast<std::chrono::seconds>(
                std::chrono::system_clock::now());
        int retry_after_seconds = 0;
        if (!retry_after.empty())
            retry_after_seconds = int(http_parity::retry_delay(
                0, 0.0, std::wstring_view(retry_after), now,
                download_tuning::kRefusalRetryAfterCapSeconds));
        // A3: 1, 2, 4, 8 then 10 s plus <=25% jitter, honouring Retry-After.
        const int delay_ms = download_tuning::refusal_backoff_ms(
            attempts_without_progress, unit, retry_after_seconds);
        ULONGLONG slept_until = GetTickCount64() + ULONGLONG(delay_ms);
        bool wait_shown = false;
        int shown = download_tuning::wait_seconds_remaining(
            slept_until, GetTickCount64());
        if (shown > 0) {
            app->set_connect_phase(row.id, 4, shown, 0, part.current);
            wait_shown = true;
        }
        while (!stop && !abort && GetTickCount64() < slept_until) {
            Sleep(50);
            const int left = download_tuning::wait_seconds_remaining(
                slept_until, GetTickCount64());
            if (left != shown) {
                shown = left;
                if (shown > 0)
                    app->set_connect_phase(row.id, 4, shown, 0, part.current);
            }
        }
        if (wait_shown) app->set_connect_phase(row.id, 0);
    }
    if (stop) return SegmentResult::paused;
    if (failure) *failure = attempt_failure;
    return SegmentResult::error;
}

// S8 64-bit disk guard (GetDiskFreeSpaceExW): remaining bytes plus 5%
// headroom, checked on the destination volume AND on the temp volume when
// they differ. A failed query never blocks a download; an insufficient
// volume reports DISK BEFORE any partial is opened or truncated.
bool s8_same_volume(const std::wstring& a, const std::wstring& b) {
    if (a.size() >= 3 && b.size() >= 3 && a[1] == L':' && b[1] == L':')
        return towlower(a[0]) == towlower(b[0]);
    return _wcsicmp(a.c_str(), b.c_str()) == 0;
}
bool s8_disk_space_for(App* app, const Row& row,
                       unsigned long long remaining) {
    const std::wstring dest =
        row.path.substr(0, row.path.find_last_of(L'\\'));
    const std::wstring temp = app->temp_dir;
    const bool same = temp.empty() || s8_same_volume(dest, temp);
    ULARGE_INTEGER free_dest{}, free_temp{};
    const bool dest_known = GetDiskFreeSpaceExW(
        dest.empty() ? L"." : dest.c_str(), &free_dest, nullptr,
        nullptr) != FALSE;
    const bool temp_known = same || GetDiskFreeSpaceExW(
        temp.c_str(), &free_temp, nullptr, nullptr) != FALSE;
    return queue_persistence::disk_guard_ok(
        dest_known ? free_dest.QuadPart : ~0ULL,
        same ? (dest_known ? free_dest.QuadPart : ~0ULL)
             : (temp_known ? free_temp.QuadPart : ~0ULL),
        remaining, same);
}
unsigned long long s8_existing_file_size(const std::wstring& path) {
    WIN32_FILE_ATTRIBUTE_DATA data{};
    if (!GetFileAttributesExW(path.c_str(), GetFileExInfoStandard, &data))
        return 0;
    return (static_cast<unsigned long long>(data.nFileSizeHigh) << 32) |
           data.nFileSizeLow;
}
// S8: persist the raw Last-Modified header (the server date is applied only
// when the setting is enabled). An ETag-selected probe still passes it, so
// the date is not hidden by ETag precedence.
void s8_remember_last_modified(Store& db, long long id,
                               const std::wstring& last_modified) {
    if (!last_modified.empty()) db.set_last_modified(id, last_modified);
}

// Part 3: resolve a soft validator mismatch by comparing bytes. For up to K
// segments (spread across the file, always including the one closest to its
// cursor) read the committed prefix just before the cursor from the partial
// and request exactly that range from the source with Range (no If-Range).
SampleVerdict verify_saved_bytes(const App* app, const Row& row,
                                 const std::wstring& partial,
                                 const std::vector<Segment>& parts,
                                 std::wstring* validator_out) {
    std::vector<Segment> eligible;
    for (const Segment& part : parts)
        if (part.current > part.start) eligible.push_back(part);
    if (eligible.empty()) return SampleVerdict::unverifiable;
    std::sort(eligible.begin(), eligible.end(),
              [](const Segment& a, const Segment& b) { return a.start < b.start; });
    std::vector<std::size_t> chosen;
    auto add = [&](std::size_t index) {
        if (std::find(chosen.begin(), chosen.end(), index) == chosen.end())
            chosen.push_back(index);
    };
    const int wanted = download_tuning::kResumeSampleSegments;
    for (int k = 0; k < wanted; ++k) {
        if (wanted == 1) { add(0); break; }
        add(std::size_t((eligible.size() - 1) * std::size_t(k) /
                        std::size_t(wanted - 1)));
    }
    // Always include the segment closest to its cursor (least work left).
    std::size_t closest = 0;
    for (std::size_t i = 1; i < eligible.size(); ++i)
        if (eligible[i].end - eligible[i].current <
            eligible[closest].end - eligible[closest].current)
            closest = i;
    add(closest);

    FileHandle read;
    read.h = CreateFileW(partial.c_str(), GENERIC_READ,
                         FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                         nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (read.h == INVALID_HANDLE_VALUE) return SampleVerdict::unverifiable;
    for (std::size_t index : chosen) {
        const Segment& part = eligible[index];
        const long long available = part.current - part.start;
        if (available <= 0) continue;
        const long long length = std::min(
            download_tuning::kResumeSampleBytes, available);
        const long long offset = part.current - length;
        LARGE_INTEGER seek{};
        seek.QuadPart = offset;
        if (!SetFilePointerEx(read.h, seek, nullptr, FILE_BEGIN))
            return SampleVerdict::unverifiable;
        std::vector<char> saved(static_cast<std::size_t>(length));
        DWORD got = 0;
        if (!ReadFile(read.h, saved.data(), DWORD(saved.size()), &got, nullptr) ||
            got != saved.size())
            return SampleVerdict::unverifiable;
        long long total = 0;
        std::wstring validator;
        int status = 0;
        std::vector<char> fresh;
        if (!pinned_transfer_probe(app, row, row.url, total, validator, &status,
                                   nullptr, true, nullptr, offset, length,
                                   &fresh) ||
            status != 206 ||
            (row.size > 0 && total != row.size))
            return SampleVerdict::unverifiable;
        if (validator_out) *validator_out = validator;
        if (fresh != saved) return SampleVerdict::mismatch;
    }
    return SampleVerdict::verified;
}

// S8 destructive-path resolution. A stored identity is provably owned. With
// no identity, the legacy computed path may be shared by another job with
// the same filename (temp_dir drops folders), so it is usable only while no
// other row has claimed it. Empty means ownership cannot be proven.
std::wstring s8_operable_partial(App* app, Store& db, const Row& row) {
    if (!row.partial_path.empty()) return row.partial_path;
    const std::wstring legacy = app->legacy_partial_path(row);
    if (!app->temp_dir.empty() && db.partial_path_taken(row.id, legacy))
        return L"";
    return legacy;
}

// Declared before its definition so the mid-run refresh can call it; the
// trailing return keeps declarations and definitions textually distinct.
auto refresh_expired_link(App* app, Row& row, Store& db,
                          std::atomic<bool>& stop) -> bool;

bool try_segmented(App* app, Row row, Store& db, std::atomic<bool>& stop,
                   int refresh_depth = 0) {
    auto parts = db.segments(row.id);
    std::wstring partial = app->partial_path(row);
    // Terminal failures carry a bounded machine code + display reason, never
    // an exception string or request detail.
    auto fail = [&](long long done, long long size, const wchar_t* code,
                    const wchar_t* reason) {
        db.fail(row.id, done, size, reason, code);
        return true;
    };
    if (parts.empty()) {
        // A previous single-stream job retains its original resume semantics.
        if (GetFileAttributesW(partial.c_str()) != INVALID_FILE_ATTRIBUTES) return false;
        long long total = 0;
        std::wstring validator;
        std::wstring last_modified;
        int probe_status = 0;
        if (!probe_segment_source(app, row, total, validator, &probe_status,
                                  nullptr, &last_modified))
            return false;
        // Segmentation needs a proven ranged answer. A 200 to the Range probe
        // means the server ignored the range: enable no segments and let the
        // ordinary single-stream path download it.
        if (probe_status != 206) return false;
        s8_remember_last_modified(db, row.id, last_modified);
        if (total < 512 * 1024 || total > 100LL * 1024 * 1024 * 1024 ||
            validator.empty()) return false;
        ULARGE_INTEGER free{};
        std::wstring folder = row.path.substr(0, row.path.find_last_of(L'\\'));
        if (!GetDiskFreeSpaceExW(folder.c_str(), &free, nullptr, nullptr) ||
            free.QuadPart < ULONGLONG(total))
            return fail(0, total, L"DISK", L"not enough free disk space");
        // No per-host rule means no artificial cap: row.threads wins. A
        // learned safe ceiling may only lower it.
        int host_ceiling = download_tuning::connection_ceiling(
            host_thread_limit(db, row.url, 32),
            app->adaptive_host_limit(url_host(row.url)));
        const auto learned = db.host_profile_for(url_host(row.url));
        if (learned.safe_connections > 0)
            host_ceiling = std::min(host_ceiling, learned.safe_connections);
        long long allowed = std::min<long long>(host_ceiling,
                                                total / (256 * 1024));
        int count = int(std::min<long long>(std::clamp(row.threads, 1, 32), allowed));
        if (count < 2) return false;
        if (!s8_disk_space_for(app, row,
                               static_cast<unsigned long long>(total)))
            return fail(0, total, L"DISK", L"not enough free disk space");
        FileHandle target;
        target.h = CreateFileW(partial.c_str(), GENERIC_READ | GENERIC_WRITE,
                               FILE_SHARE_READ | FILE_SHARE_WRITE, nullptr,
                               CREATE_NEW, FILE_ATTRIBUTE_NORMAL, nullptr);
        if (target.h == INVALID_HANDLE_VALUE) return false;
        LARGE_INTEGER length{};
        length.QuadPart = total;
        if (!SetFilePointerEx(target.h, length, nullptr, FILE_BEGIN) ||
            !SetEndOfFile(target.h) || !FlushFileBuffers(target.h))
            return fail(0, total, L"IO", L"could not prepare the partial file");
        if (!db.create_segments(row.id, total, count, validator))
            return fail(0, total, L"IO", L"could not save segment checkpoints");
        row.size = total;
        row.validator = validator;
        row.done = 0;
        parts = db.segments(row.id);
    } else {
        // Fast path: every segment is checked out and the partial holds the
        // saved total, so only assembly/publish can be outstanding. An
        // interrupted assembly must retry assembly -- never reconnect or
        // refresh the address -- so the source probe is skipped entirely.
        const bool all_complete = std::all_of(
            parts.begin(), parts.end(), [](const Segment& part) {
                return part.current == part.end + 1;
            });
        if (all_complete) {
            const unsigned long long have = s8_existing_file_size(partial);
            const unsigned long long expected = row.size > 0
                ? static_cast<unsigned long long>(row.size) : 0;
            // A missing/short partial is a bounded, retryable integrity
            // error: keep the segments so the next resume retries assembly.
            if (expected == 0 || have != expected)
                return fail(row.done, row.size, L"INTEGRITY",
                            L"the completed partial is missing or has the wrong size");
        } else {
            // An incomplete checkpoint still needs a live version check
            // before resuming. A failed probe says nothing about identity:
            // retry it through the bounded connect loop, IDM-style.
            SourceProbeResult probe;
            int attempt = 1;
            for (;;) {
                app->set_connect_phase(row.id, attempt == 1 ? 1 : 2, attempt,
                                       http_parity::kConnectAttempts, row.done);
                probe = probe_segment_source_result(app, row);
                if (probe.ok) break;
                const auto action = http_parity::classify_connect_attempt(
                    probe.http_status, probe.transport_error, false,
                    row.size > 0, probe.http_status == 200, false);
                if (action == http_parity::ConnectRetry::refresh)
                    return fail(row.done, row.size, L"NEEDS_REFRESH",
                                L"the source link needs refresh");
                if (action == http_parity::ConnectRetry::fail ||
                    attempt >= http_parity::kConnectAttempts)
                    return fail(row.done, row.size, L"HTTP_RETRYABLE",
                                L"could not reach the source");
                const int delay = http_parity::connect_backoff_ms(attempt - 1);
                const ULONGLONG until = GetTickCount64() + ULONGLONG(delay);
                while (!stop && GetTickCount64() < until) Sleep(50);
                if (stop) {
                    db.update(row.id, "paused", row.done, row.size);
                    return true;
                }
                ++attempt;
            }
            app->set_connect_phase(row.id, 0);
            s8_remember_last_modified(db, row.id, probe.last_modified);
            app->remember_host_validator(url_host(row.url), probe.validator);
            const auto saved = http_parity::saved_validator(
                std::wstring_view(row.validator));
            const auto fresh = http_parity::saved_validator(
                std::wstring_view(probe.validator));
            const auto identity = http_parity::compare_saved_source(
                std::uint64_t(std::max(0LL, row.size)),
                std::uint64_t(std::max(0LL, probe.total)),
                std::wstring_view(saved.value), std::wstring_view(fresh.value),
                app->ignore_last_modified);
            if (identity == http_parity::SourceIdentity::hard_changed) {
                trace_io::append("resume job=" + std::to_string(row.id) +
                                 " reason=total_differs\n");
                return fail(row.done, row.size, L"INTEGRITY",
                            L"the source changed since the partial download");
            }
            if (identity == http_parity::SourceIdentity::soft_mismatch) {
                // A second probe distinguishes an unstable edge/mirror tag
                // from a genuinely changed representation.
                const SourceProbeResult second =
                    probe_segment_source_result(app, row);
                if (second.ok)
                    app->remember_host_validator(url_host(row.url),
                                                 second.validator);
                const auto verdict = verify_saved_bytes(
                    app, row, partial, parts);
                if (verdict == SampleVerdict::mismatch) {
                    trace_io::append("resume job=" + std::to_string(row.id) +
                                     " reason=sample_mismatch\n");
                    return fail(row.done, row.size, L"INTEGRITY",
                                L"the source changed since the partial download");
                }
                if (verdict == SampleVerdict::unverifiable) {
                    trace_io::append("resume job=" + std::to_string(row.id) +
                                     " reason=sample_unverifiable\n");
                    return fail(row.done, row.size, L"INTEGRITY",
                                L"the source's version could not be verified");
                }
                trace_io::append("resume job=" + std::to_string(row.id) +
                                 " reason=validator_differs\n");
            }
            // A verified match adopts the fresh validator so the transfer
            // layer does not restart on the next attempt.
            if (!probe.validator.empty() &&
                probe.validator != row.validator) {
                std::wstring adopted = probe.validator;
                if (!db.update(row.id, "paused", row.done, row.size, &adopted))
                    return fail(row.done, row.size, L"IO",
                                L"could not save the verified source version");
                row.validator = adopted;
            }
        }
    }
    if (!segment_layout(parts, row.size) || row.validator.empty())
        return fail(row.done, row.size, L"INTEGRITY",
                    L"segment layout does not match the saved size");
    {
        const unsigned long long have = s8_existing_file_size(partial);
        const unsigned long long expected = row.size > 0
            ? static_cast<unsigned long long>(row.size) : 0;
        if (expected > have && !s8_disk_space_for(app, row, expected - have))
            return fail(row.done, row.size, L"DISK",
                        L"not enough free disk space");
    }
    FileHandle check;
    check.h = CreateFileW(partial.c_str(), GENERIC_READ | GENERIC_WRITE,
                          FILE_SHARE_READ | FILE_SHARE_WRITE, nullptr,
                          OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (check.h == INVALID_HANDLE_VALUE)
        return fail(row.done, row.size, L"IO", L"could not open the partial file");
    LARGE_INTEGER length{};
    if (!GetFileSizeEx(check.h, &length))
        return fail(row.done, row.size, L"IO", L"could not read the partial file size");
    if (length.QuadPart != row.size) {
        LARGE_INTEGER zero{}, full{};
        full.QuadPart = row.size;
        if (!db.reset_segments(row.id, row.validator) ||
            !SetFilePointerEx(check.h, zero, nullptr, FILE_BEGIN) ||
            !SetEndOfFile(check.h) ||
            !SetFilePointerEx(check.h, full, nullptr, FILE_BEGIN) ||
            !SetEndOfFile(check.h) || !FlushFileBuffers(check.h))
            return fail(db.find(row.id).done, row.size, L"IO",
                        L"could not reset the partial file");
        parts = db.segments(row.id);
        row.done = 0;
    }
    // Each worker opens its own file handle and SQLite connection. Closing
    // this handle before renaming allows Windows to move the finished file.
    CloseHandle(check.h);
    check.h = INVALID_HANDLE_VALUE;
    std::atomic<bool> abort{false};
    // progress_counter is committed-to-file bytes; received_counter also
    // includes bytes still in a worker's write buffer.
    std::atomic<long long> progress_counter{row.done};
    std::atomic<long long> received_counter{row.done};
    // Monotonic peer-progress epoch for this segmented attempt: every worker
    // adds its committed bytes, so a 403 can tell another segment's progress
    // from its own. Never reset (reset_ex only resets progress_counter).
    std::atomic<unsigned long long> peer_epoch{0};
    // One barrier for the whole segmented attempt: declared BEFORE workers
    // spawn and passed into every transfer_segment; its lifetime spans all
    // worker joins below, so a restart_zero reset quiesces peers safely.
    download_redirect::ResetBarrier barrier;
    // S7: one plan owns the in-memory segment table for this attempt. Every
    // handoff and in-memory mutation runs under plan.mutex; persisted changes
    // go through Store::split_segment's single transaction. The worker count
    // is fixed up front (configured threads bounded by the per-host cap), so a
    // helper is always an existing idle worker, never a new thread.
    DynamicPlan plan;
    for (const Segment& part : parts) {
        DynamicSlot state;
        state.seg = part;
        state.live = part.current;
        state.committed = part.current;
        state.complete = part.current > part.end;
        plan.slots.push_back(state);
    }
    // H5: the configured/per-host count wins; only a session step-down lowers
    // it, and there is no fixed cap for captured jobs.
    const int host_configured = host_thread_limit(db, row.url, 32);
    int host_ceiling = download_tuning::connection_ceiling(
        host_configured, app->adaptive_host_limit(url_host(row.url)));
    const auto learned = db.host_profile_for(url_host(row.url));
    if (learned.safe_connections > 0)
        host_ceiling = std::min(host_ceiling, learned.safe_connections);
    plan.host_configured = host_configured;
    plan.host_ceiling = host_ceiling;
    // A1: one run start for this whole segmented attempt; every worker's
    // received bytes feed the same clock.
    plan.clock.start_run(GetTickCount64());
    const int allowed = int(std::min<long long>(
        host_ceiling,
        std::max<long long>(1, row.size / (256 * 1024))));
    const int desired = std::max(
        1, std::min(std::clamp(row.threads, 1, 32), allowed));
    JobTrace* trace = app->trace_for(row.id);
    if (trace) {
        trace->begin_live(row.done);
        trace->worker_count.store(desired);
    }
    // Every worker failure is kept (bounded by the segment count); the
    // terminal persisted result is chosen after the join, not first-writer.
    std::vector<FailureInfo> failures;
    std::mutex failure_mutex;
    db.update(row.id, "downloading", row.done, row.size);
    std::vector<std::thread> workers;
    try {
        for (int w = 0; w < desired; ++w) workers.emplace_back([&, w] {
            for (;;) {
                int work = -1;
                Segment part;
                {
                    std::unique_lock<std::mutex> lock(plan.mutex);
                    for (;;) {
                        if (abort || stop || plan.abort) return;
                        bool pending = false;
                        int free_slot = -1;
                        for (size_t i = 0; i < plan.slots.size(); ++i) {
                            const DynamicSlot& state = plan.slots[i];
                            if (state.complete) continue;
                            pending = true;
                            if (state.owner < 0 &&
                                state.handoff == Handoff::none) {
                                free_slot = int(i);
                                break;
                            }
                        }
                        if (!pending) return;
                        if (free_slot >= 0) {
                            plan.slots[free_slot].owner = w;
                            plan.slots[free_slot].fetch_closed = false;
                            work = free_slot;
                            break;
                        }
                        // No unowned row: help the largest remaining span by
                        // stealing its tail at the donor's committed cursor.
                        int donor = -1;
                        long long best = 0;
                        const ULONGLONG split_now = GetTickCount64();
                        double per_worker_rate = 0.0;
                        if (plan.last_split_tick != 0) {
                            const double seconds =
                                double(split_now - plan.last_split_tick) / 1000.0;
                            // Split-rate is about bytes received, not the
                            // lagging committed cursor.
                            const long long moved =
                                received_counter.load() - plan.last_split_bytes;
                            if (seconds > 0.0 && moved > 0)
                                per_worker_rate = (double(moved) / seconds) /
                                                  double(std::max(1, desired));
                        }
                        if (plan.slots.size() < kMaxSegments &&
                            download_tuning::split_allowed_now(
                                split_now, plan.last_split_tick))
                            for (size_t i = 0; i < plan.slots.size(); ++i) {
                                DynamicSlot& state = plan.slots[i];
                                if (state.complete || state.owner == w ||
                                    state.handoff != Handoff::none) continue;
                                const long long from =
                                    std::max(state.seg.current, state.live);
                                // Only split a donor that has a non-empty
                                // prefix and has moved since its last failed
                                // handoff; otherwise the pause could repeat at
                                // the same cursor forever without progress.
                                if (from <= state.seg.start ||
                                    from <= state.no_steal_through)
                                    continue;
                                const long long remaining =
                                    state.seg.end - from + 1;
                                // This worker has no slot: it is idle, so any
                                // tail above the floor is worth taking.
                                if (download_tuning::split_worthwhile(
                                        remaining, per_worker_rate, true) &&
                                    remaining >= best) {
                                    // Ties go to the later segment: its tail
                                    // is the end of the file and is the most
                                    // useful span for an idle worker.
                                    best = remaining;
                                    donor = int(i);
                                }
                            }
                        if (donor < 0) {
                            plan.cv.wait(lock);
                            continue;
                        }
                        const int donor_index = plan.slots[donor].seg.index;
                        const long long old_end = plan.slots[donor].seg.end;
                        const long long seek_from = std::max(
                            plan.slots[donor].seg.current, plan.slots[donor].live);
                        const unsigned long long request_epoch = plan.epoch;
                        plan.slots[donor].handoff_epoch = request_epoch;
                        plan.slots[donor].handoff = Handoff::requested;
                        plan.cv.notify_all();
                        plan.cv.wait_for(lock, std::chrono::seconds(30), [&] {
                            return plan.slots[donor].handoff !=
                                       Handoff::requested ||
                                   abort || stop || plan.abort;
                        });
                        // A reset between request and ack invalidates both the
                        // donor's cursor and this handoff.
                        if (plan.slots[donor].handoff != Handoff::acked ||
                            plan.epoch != request_epoch) {
                            if (plan.slots[donor].handoff ==
                                Handoff::requested)
                                plan.slots[donor].handoff = Handoff::failed;
                            plan.slots[donor].no_steal_through = std::max(
                                plan.slots[donor].no_steal_through, seek_from);
                            continue;
                        }
                        const long long cursor = plan.slots[donor].ack;
                        int new_index = -1;
                        // The CAS transaction and the in-memory table update
                        // are one critical section: a reset either precedes
                        // (epoch check above aborts) or follows the split.
                        const bool split = db.split_segment(
                            row.id, donor_index, old_end, cursor, new_index);
                        if (!split) {
                            plan.slots[donor].no_steal_through = std::max(
                                plan.slots[donor].no_steal_through, seek_from);
                            plan.slots[donor].handoff = Handoff::failed;
                            plan.slots[donor].owner = -1;
                            plan.cv.notify_all();
                            continue;
                        }
                        plan.slots[donor].seg.end = cursor - 1;
                        plan.slots[donor].seg.current = cursor;
                        plan.slots[donor].complete = true;
                        plan.slots[donor].owner = -1;
                        plan.slots[donor].handoff = Handoff::done;
                        DynamicSlot tail;
                        tail.seg = Segment{new_index, cursor, old_end, cursor};
                        tail.live = cursor;
                        tail.committed = cursor;
                        tail.owner = w;
                        plan.slots.push_back(tail);
                        plan.last_split_tick = split_now;
                        plan.last_split_bytes = received_counter.load();
                        if (trace) trace->splits.fetch_add(1);
                        work = int(plan.slots.size()) - 1;
                        // Let the donor's connection finish winding down
                        // before the helper dials the same range: per-host
                        // connection accounting stays exact.
                        plan.cv.wait_for(lock, std::chrono::seconds(5), [&] {
                            return plan.slots[donor].fetch_closed ||
                                   abort || stop || plan.abort;
                        });
                        plan.cv.notify_all();
                        break;
                    }
                    part = plan.slots[work].seg;
                    plan.slots[work].live = part.current;
                }
                FailureInfo mine;
                const SegmentResult result = transfer_segment(
                    app, row, part, abort, stop, progress_counter,
                    received_counter, &barrier, &mine, &peer_epoch, &plan,
                    work);
                {
                    std::unique_lock<std::mutex> lock(plan.mutex);
                    if (plan.slots[work].handoff == Handoff::acked)
                        plan.cv.wait(lock, [&] {
                            return plan.slots[work].handoff != Handoff::acked ||
                                   abort || stop || plan.abort;
                        });
                    DynamicSlot& state = plan.slots[work];
                    const bool handoff_failed =
                        state.handoff == Handoff::failed;
                    state.handoff = Handoff::none;
                    // Completion is only trusted when the committed table
                    // already proves it (a reset may have invalidated the
                    // attempt that reported done).
                    if (result == SegmentResult::done && !handoff_failed &&
                        state.seg.current > state.seg.end)
                        state.complete = true;
                    state.owner = -1;
                    state.fetch_closed = true;
                    plan.cv.notify_all();
                }
                if (result == SegmentResult::error ||
                    result == SegmentResult::refresh) {
                    abort = true; // stop peers; their outcomes are recorded too
                    plan.abort = true;
                    {
                        std::lock_guard<std::mutex> lock(failure_mutex);
                        failures.push_back(std::move(mine));
                    }
                    plan.cv.notify_all();
                    return;
                }
                if (result == SegmentResult::paused) return;
            }
        });
    } catch (...) {
        abort = true;
        plan.abort = true;
        plan.cv.notify_all();
    }
    for (auto& worker : workers) worker.join();
    // Aggregate: a refreshable link error from any segment wins over a
    // concurrent disk/HTTP/generic failure (same priority order as
    // http_parity::failure_priority). Ties keep the first recorded failure.
    FailureInfo failure;
    for (const FailureInfo& candidate : failures) {
        if (http_parity::failure_priority(std::wstring_view(candidate.code)) >
            http_parity::failure_priority(std::wstring_view(failure.code)))
            failure = candidate;
    }
    // C2: an expiry-class refusal mid-transfer refreshes once through the
    // in-memory gate and continues the same run from the committed cursors.
    // A refused gate (or a failed refresh) keeps the NEEDS_REFRESH error.
    if (plan.refresh_requested && !stop &&
        refresh_depth < download_tuning::kMaxMidRunRefreshes) {
        const Row committed = db.find(row.id);
        if (app->allow_refresh(row.id, committed.done)) {
            app->note_refresh(row.id, committed.done);
            trace_io::mid_run_refreshes.fetch_add(1);
            Row fresh = committed;
            // A durable origin leg's replay headers/cookies are local-only;
            // re-apply them before the refresh probe and the next attempt.
            replay_origin_leg_evidence(db, fresh);
            if (refresh_expired_link(app, fresh, db, stop))
                return try_segmented(app, fresh, db, stop, refresh_depth + 1);
        }
    }
    if (stop || abort) {
        long long done = db.find(row.id).done;
        if (stop) db.update(row.id, "paused", done, row.size);
        else if (failure.empty())
            db.fail(row.id, done, row.size, L"download failed", L"ERROR");
        else db.fail(row.id, done, row.size, failure.reason, failure.code);
        app->post_updated(true);
        return true;
    }
    parts = db.segments(row.id);
    if (!segment_layout(parts, row.size) ||
        !std::all_of(parts.begin(), parts.end(), [](const Segment& part) {
            return part.current == part.end + 1;
        }) ||
        db.find(row.id).done != row.size)
        return fail(db.find(row.id).done, row.size, L"INTEGRITY",
                    L"the downloaded size does not match the expected size");
    std::wstring publish_detail, publish_code;
    if (!publish_completed_partial(partial, row.path, publish_detail,
                                   &publish_code))
        return fail(row.size, row.size,
                    publish_code.empty() ? L"IO" : publish_code.c_str(),
                    publish_detail.c_str());
    std::wstring routed = route_output(app, db, row.id,
        row.path.substr(0, row.path.find_last_of(L'\\')), row.filename);
    std::wstring route_detail;
    if (routed != row.path &&
        move_file_across_volumes(row.path, routed, route_detail))
        db.update_path(row.id, routed);
    stamp_finalize_checksum(db, row.id, db.find(row.id).path);
    s8_apply_server_file_date(db, row.id, db.find(row.id).path,
                              app->use_server_date);
    db.update(row.id, "completed", row.size, row.size);
    app->post_updated(true);
    return true;
}

std::wstring resolve_url(const std::wstring& base, const std::wstring& rel);

// ---------------------------------------------------------------------------
// HLS / DASH media download, mirroring core/media.py: pick the best variant,
// fetch segments in parallel with retries, decrypt AES-128 when present,
// then concatenate (with the init segment first) into a single file.
// ---------------------------------------------------------------------------

bool ends_with_ci(const std::wstring& value, const wchar_t* suffix) {
    size_t n = std::char_traits<wchar_t>::length(suffix);
    if (value.size() < n) return false;
    std::wstring tail = value.substr(value.size() - n);
    for (wchar_t& ch : tail) ch = towlower(ch);
    std::wstring want = suffix;
    for (wchar_t& ch : want) ch = towlower(ch);
    return tail == want;
}

bool fetch_bytes_app(App* app, const Row& row, const std::wstring& url,
                      const std::wstring& range_header, std::vector<char>& out,
                      std::atomic<bool>& stop,
                       size_t max_bytes = 512ULL * 1024 * 1024,
                       std::wstring* final_url = nullptr,
                       int* status_out = nullptr) {
    // Manifests, keys, segments, live reloads and refreshed-link pages all
    // enter here. A fresh pinned hop validates ALL DNS answers after the
    // production direct-route gate, then dials only the validated literal.
    media_parity::Resource expected_range;
    if (!range_header.empty()) {
        if (!range_header.starts_with(L"bytes=")) return false;
        size_t dash = range_header.find(L'-', 6);
        if (dash == std::wstring::npos) return false;
        auto begin = http_parity::parse_content_length(
            std::wstring_view(range_header).substr(6, dash - 6));
        auto end = http_parity::parse_content_length(
            std::wstring_view(range_header).substr(dash + 1));
        if (!begin || !end || *end < *begin ||
            *end == std::numeric_limits<std::uint64_t>::max()) return false;
        expected_range.range = {*begin, *end - *begin + 1, true};
        if (expected_range.range.length > max_bytes) return false;
    }
    out.clear();
    std::wstring current = url;
    for (std::size_t hop = 0; hop <= http_parity::kMaxDownloadRedirectHops;
          ++hop) {
        if (stop) return false;
        download_pinned_hop::Request req;
        req.url = current;
        req.trusted_manual = row.origin == L"manual" ||
                             allow_private_validation_skip();
        req.user_agent = app->user_agent;
        req.configure_session = [&](HINTERNET session) {
            return apply_proxy(session, app);
        };
        req.proxy_route = [&](HINTERNET session, const std::wstring& target) {
            return download_route(session, target, app);
        };
        if (!range_header.empty()) req.headers.emplace_back(L"Range", range_header);
        // Only replay the capture and its site login on the ORIGINAL origin.
        // Range is generated for this resource, never taken from the capture.
        if (capture_parity::same_origin(utf8(row.url), utf8(current))) {
            for (const auto& [name, value] : headers_with_site_login(
                     app, current, parse_replay_headers(row.headers))) {
                if (!download_redirect::detail::droppable_header(name) &&
                    download_redirect::detail::ascii_lower(name) != L"accept-encoding" &&
                    download_redirect::detail::header_token_ok(name, value))
                    req.headers.emplace_back(name, value);
            }
        }
        req.options.stop_flag = &stop;
        req.options.timeouts = {5000, 5000, 10000};
        // Redirects and rejected responses must be assessed at headers even
        // when their advertised body is enormous. The callback below enforces
        // the actual cap for successful responses, before storing any bytes.
        req.options.max_body_bytes = std::numeric_limits<size_t>::max();
        unsigned status = 0;
        std::map<std::string, std::string> fields;
        req.on_headers = [&](unsigned code, const auto& headers) {
            status = code;
            if (status_out) *status_out = int(code);
            fields = headers;
            auto it = headers.find("content-range");
            const std::string content_range = it == headers.end() ? "" : it->second;
            return media_parity::valid_range_response(
                expected_range, int(code), content_range,
                expected_range.range.present ? expected_range.range.length : 0);
        };
        req.on_body = [&](const char* data, std::size_t count) {
            if (stop || count > max_bytes - out.size() ||
                !app->limiter.acquire(row.id, static_cast<long long>(count), &stop))
                return false;
            out.insert(out.end(), data, data + count);
            return true;
        };
        auto response = download_pinned_hop::fetch(req);
        if (!response.refusal.empty()) return false;
        if (status == 301 || status == 302 || status == 303 || status == 307 ||
            status == 308) {
            auto location = fields.find("location");
            if (location == fields.end() ||
                hop == http_parity::kMaxDownloadRedirectHops) return false;
            capture_parity::RedirectResolution resolved =
                capture_parity::resolve_redirect_target(
                    utf8(current), location->second);
            if (!resolved.ok) return false;
            const std::string from = capture_parity::lower(utf8(current));
            const std::string to = capture_parity::lower(resolved.url);
            if (from.rfind("https://", 0) == 0 && to.rfind("http://", 0) == 0)
                return false;
            current = wide(resolved.url);
            if (current.empty()) return false;
            continue;
        }
        if (!response.transport.ok() || stop) return false;
        auto range = fields.find("content-range");
        if (!media_parity::valid_range_response(
                expected_range, int(status),
                range == fields.end() ? "" : range->second,
                std::uint64_t(out.size()))) return false;
        if (final_url) *final_url = current;
        return true;
    }
    return false;  // redirect budget exhausted
}

bool fetch_text_app(App* app, const Row& row, const std::wstring& url,
                     std::string& text, std::atomic<bool>& stop,
                     size_t max_bytes = 512ULL * 1024 * 1024,
                     std::wstring* final_url = nullptr) {
    std::vector<char> bytes;
    if (!fetch_bytes_app(app, row, url, L"", bytes, stop, max_bytes, final_url))
        return false;
    text.assign(bytes.begin(), bytes.end());
    return true;
}

// D3: fetch one media assembly item. A segment requested from its start is
// fetched without a Range header (some CDNs reject any Range on segments); a
// refused Range is retried once from the start and the wanted slice is cut
// locally. A body shorter than the wanted slice is never used.
bool fetch_media_item(App* app, const Row& row,
                      const media_parity::AssemblyItem& item,
                      std::vector<char>& data, std::atomic<bool>& stop) {
    const media_parity::ByteRange range = item.resource.range;
    const std::wstring url = wide(item.resource.url);
    auto from_start = [&](std::size_t needed) -> bool {
        std::vector<char> whole;
        // A little slack so a chunk crossing the wanted end is not lost to
        // the callback cap; only the wanted prefix is kept.
        const std::size_t slack = 64 * 1024;
        const std::size_t cap =
            needed > std::numeric_limits<std::size_t>::max() - slack
                ? needed : needed + slack;
        if (!fetch_bytes_app(app, row, url, L"", whole, stop, cap))
            return false;
        if (whole.size() < needed) return false;
        data.assign(whole.begin(),
                    whole.begin() + static_cast<std::ptrdiff_t>(needed));
        return true;
    };
    if (!range.present)
        return fetch_bytes_app(app, row, url, L"", data, stop);
    if (range.offset > std::numeric_limits<std::size_t>::max() ||
        range.length > std::numeric_limits<std::size_t>::max())
        return false;
    const std::size_t offset = static_cast<std::size_t>(range.offset);
    const std::size_t length = static_cast<std::size_t>(range.length);
    if (offset > std::numeric_limits<std::size_t>::max() - length)
        return false;
    const std::size_t needed = offset + length;
    if (!media_parity::range_needed(item.resource) && from_start(length))
        return true;
    int last_status = 0;
    if (fetch_bytes_app(app, row, url,
                        wide(media_parity::range_header(item.resource)),
                        data, stop, 512ULL * 1024 * 1024, nullptr,
                        &last_status))
        return true;
    // Only an explicit refusal of the Range is retried from the start. A 200
    // (server ignored Range) stays a failure: splicing a whole body into a
    // ranged assembly is exactly what the range checks exist to prevent.
    if (last_status != 403 && last_status != 404 && last_status != 410 &&
        last_status != 416)
        return false;
    if (!from_start(needed)) return false;
    data.erase(data.begin(), data.begin() + static_cast<std::ptrdiff_t>(offset));
    data.resize(length);
    return true;
}

std::string hls_attr(const std::string& line, const std::string& key) {
    size_t pos = line.find(key + "=");
    if (pos == std::string::npos) return "";
    pos += key.size() + 1;
    if (pos < line.size() && line[pos] == '"') {
        size_t end = line.find('"', pos + 1);
        return line.substr(pos + 1, end == std::string::npos
            ? std::string::npos : end - pos - 1);
    }
    size_t end = line.find_first_of(",\r\n", pos);
    return line.substr(pos, end == std::string::npos ? std::string::npos : end - pos);
}

struct MediaSegment {
    std::wstring url;
    long long range_len = -1, range_off = 0;
};
struct MediaPlan {
    std::vector<MediaSegment> segments;
    std::wstring init;
    std::string key_uri, key_iv;
    long long media_sequence = 0;
    bool has_key = false, drm = false;
};

bool parse_media_playlist(const std::string& text, const std::wstring& base,
                           MediaPlan& plan) {
    std::vector<std::string> lines;
    size_t pos = 0;
    while (pos < text.size()) {
        size_t end = text.find('\n', pos);
        std::string line = text.substr(pos, end == std::string::npos
            ? std::string::npos : end - pos);
        if (!line.empty() && line.back() == '\r') line.pop_back();
        if (!line.empty()) lines.push_back(line);
        pos = end == std::string::npos ? text.size() : end + 1;
    }
    long long pending_range_len = -1, pending_range_off = 0;
    bool end_list = false;
    std::string active_key, active_iv;
    for (const std::string& line : lines) {
        if (line == "#EXT-X-ENDLIST") end_list = true;
        else if (line.starts_with("#EXT-X-MEDIA-SEQUENCE:"))
            plan.media_sequence = std::strtoll(line.c_str() + 22, nullptr, 10);
        else if (line.starts_with("#EXT-X-KEY:")) {
            std::string method = hls_attr(line, "METHOD");
            if (method == "AES-128") {
                std::string key = hls_attr(line, "URI");
                std::string iv = hls_attr(line, "IV");
                // The execution path currently uses one key/IV for the
                // entire file; do not silently decrypt rotated keys with it.
                if (!active_key.empty() &&
                    (active_key != key || active_iv != iv)) return false;
                active_key = key;
                active_iv = iv;
                plan.has_key = true;
                plan.key_uri = key;
                plan.key_iv = iv;
            } else if (method == "NONE" && !active_key.empty()) {
                return false;
            } else if (method != "NONE" && !method.empty()) {
                plan.drm = true;
            }
        } else if (line.starts_with("#EXT-X-MAP:")) {
            std::string uri = hls_attr(line, "URI");
            if (!uri.empty()) {
                std::wstring next = resolve_url(base, wide(uri));
                if (!plan.init.empty() && plan.init != next) return false;
                plan.init = next;
            }
        } else if (line.starts_with("#EXT-X-BYTERANGE:")) {
            std::string value = line.substr(17);
            size_t at = value.find('@');
            if (at == std::string::npos) return false; // implicit offset unsupported
            pending_range_len = std::strtoll(value.c_str(), nullptr, 10);
            if (pending_range_len <= 0) return false;
            pending_range_off = std::strtoll(value.c_str() + at + 1, nullptr, 10);
        } else if (!line.starts_with("#")) {
            MediaSegment segment;
            segment.url = resolve_url(base, wide(line));
            segment.range_len = pending_range_len;
            segment.range_off = pending_range_off;
            pending_range_len = -1;
            pending_range_off = 0;
            plan.segments.push_back(std::move(segment));
        }
    }
    // A snapshot of a live playlist is not a completed recording. The richer
    // planner supports identifying it, but execution still needs reloads.
    return end_list && !plan.segments.empty();
}

bool decrypt_aes128(std::vector<char>& data, const std::vector<unsigned char>& key,
                    const unsigned char iv[16]) {
    if (key.size() != 16 || data.empty() || data.size() % 16) return false;
    BCRYPT_ALG_HANDLE alg = nullptr;
    BCRYPT_KEY_HANDLE handle = nullptr;
    bool ok = BCryptOpenAlgorithmProvider(&alg, BCRYPT_AES_ALGORITHM, nullptr, 0) == 0 &&
        BCryptSetProperty(alg, BCRYPT_CHAINING_MODE,
                          reinterpret_cast<PUCHAR>(const_cast<wchar_t*>(L"ChainingModeCBC")),
                          ULONG(sizeof(L"ChainingModeCBC")), 0) == 0 &&
        BCryptGenerateSymmetricKey(alg, &handle, nullptr, 0,
                                   const_cast<PUCHAR>(key.data()), 16, 0) == 0;
    std::vector<char> plain(data.size());
    unsigned char iv_copy[16];
    std::memcpy(iv_copy, iv, 16);
    ULONG written = 0;
    if (ok) ok = BCryptDecrypt(handle, reinterpret_cast<PUCHAR>(data.data()),
                               ULONG(data.size()), nullptr, iv_copy, 16,
                               reinterpret_cast<PUCHAR>(plain.data()),
                               ULONG(plain.size()), &written, 0) == 0 &&
                     written > 0;
    if (handle) BCryptDestroyKey(handle);
    if (alg) BCryptCloseAlgorithmProvider(alg, 0);
    if (!ok || !written) return false;
    plain.resize(written);
    unsigned char pad = static_cast<unsigned char>(plain.back());
    if (pad >= 1 && pad <= 16 && plain.size() >= pad) {
        for (size_t i = 0; i < pad; ++i)
            if (static_cast<unsigned char>(plain[plain.size() - 1 - i]) != pad)
                return false;
        plain.resize(plain.size() - pad);
    }
    data = std::move(plain);
    return true;
}

bool hex_bytes(const std::string& hex, std::vector<unsigned char>& out) {
    std::string text = hex;
    if (text.starts_with("0x") || text.starts_with("0X")) text = text.substr(2);
    if (text.size() % 2 || text.size() > 32) return false;
    auto nibble = [](char ch) {
        if (ch >= '0' && ch <= '9') return ch - '0';
        if (ch >= 'a' && ch <= 'f') return ch - 'a' + 10;
        if (ch >= 'A' && ch <= 'F') return ch - 'A' + 10;
        return -1;
    };
    out.clear();
    for (size_t i = 0; i < text.size(); i += 2) {
        int hi = nibble(text[i]), lo = nibble(text[i + 1]);
        if (hi < 0 || lo < 0) return false;
        out.push_back(static_cast<unsigned char>(hi * 16 + lo));
    }
    return true;
}

std::string dash_substitute(std::string templ, const std::string& number,
                            const std::string& time_value, const std::string& bandwidth) {
    auto replace = [&](const std::string& token, const std::string& value) {
        size_t pos;
        while ((pos = templ.find(token)) != std::string::npos)
            templ.replace(pos, token.size(), value);
    };
    // $Number%05d$ / $Time%05d$ style width specs: replace the whole token.
    size_t pos = 0;
    while ((pos = templ.find('%', pos)) != std::string::npos) {
        size_t end = templ.find('d', pos);
        if (end == std::string::npos || end == pos + 1) break;
        size_t dollar = templ.rfind('$', pos);
        if (dollar == std::string::npos || end + 1 >= templ.size() ||
            templ[end + 1] != '$') { ++pos; continue; }
        std::string token = templ.substr(dollar + 1, pos - dollar - 1);
        const std::string& raw = token == "Time" ? time_value : number;
        int width = int(std::strtol(templ.c_str() + pos + 1, nullptr, 10));
        std::string padded = raw;
        const bool negative = !padded.empty() && padded[0] == '-';
        while (static_cast<int>(padded.size()) - (negative ? 1 : 0) < width)
            padded.insert(negative ? 1 : 0, "0");
        templ.replace(dollar, end + 2 - dollar, padded);
        pos = dollar + padded.size();
    }
    replace("$Number$", number);
    replace("$Time$", time_value);
    replace("$Bandwidth$", bandwidth);
    return templ;
}

bool parse_dash_plan(const std::string& text, const std::wstring& base,
                     MediaPlan& plan) {
    // Best Representation by bandwidth.
    size_t best_pos = std::string::npos, rep_end = 0, best_bw = 0;
    size_t pos = 0;
    while ((pos = text.find("<Representation", pos)) != std::string::npos) {
        size_t close = text.find('>', pos);
        std::string head = text.substr(pos, close == std::string::npos
            ? std::string::npos : close - pos);
        long long bw = std::strtoll(hls_attr(head, "bandwidth").c_str(), nullptr, 10);
        if (bw >= static_cast<long long>(best_bw)) {
            best_bw = size_t(bw < 0 ? 0 : bw);
            best_pos = pos;
            rep_end = text.find("</Representation>", pos);
            if (rep_end == std::string::npos) rep_end = text.size();
        }
        pos = close == std::string::npos ? text.size() : close + 1;
    }
    if (best_pos == std::string::npos) return false;
    std::string block = text.substr(best_pos, rep_end - best_pos);
    std::string head = block.substr(0, block.find('>') == std::string::npos
        ? block.size() : block.find('>'));
    std::string bandwidth = hls_attr(head, "bandwidth");
    std::wstring base_url = base;
    auto base_of = [&](const std::string& scope) {
        size_t b = scope.find("<BaseURL>");
        if (b == std::string::npos) return;
        size_t e = scope.find("</BaseURL>", b);
        if (e != std::string::npos)
            base_url = resolve_url(base_url, wide(scope.substr(b + 9, e - b - 9)));
    };
    base_of(block);
    if (base_url == base) base_of(text);
    size_t spos = 0;
    while ((spos = block.find("<SegmentURL", spos)) != std::string::npos) {
        size_t tag_close = block.find('>', spos);
        std::string tag = block.substr(spos, tag_close == std::string::npos
            ? std::string::npos : tag_close - spos);
        std::string media = hls_attr(tag, "media");
        if (!media.empty()) {
            MediaSegment segment;
            segment.url = resolve_url(base_url, wide(media));
            plan.segments.push_back(std::move(segment));
        }
        spos = tag_close == std::string::npos ? block.size() : tag_close + 1;
    }
    if (!plan.segments.empty()) return true;
    std::string templ = hls_attr(block, "media");
    if (templ.empty()) templ = hls_attr(text, "media");
    if (templ.empty()) return false;
    long long timescale = std::strtoll(hls_attr(block, "timescale").c_str(), nullptr, 10);
    if (!timescale) timescale = 1;
    long long duration_attr = std::strtoll(hls_attr(block, "duration").c_str(), nullptr, 10);
    long long start_number = std::strtoll(hls_attr(block, "startNumber").c_str(), nullptr, 10);
    if (!start_number) start_number = 1;
    std::vector<long long> times;
    size_t tpos = block.find("<SegmentTimeline>");
    if (tpos == std::string::npos) tpos = text.find("<SegmentTimeline>");
    std::string timeline = tpos == std::string::npos
        ? std::string() : (block.find("<SegmentTimeline>") != std::string::npos
            ? block.substr(block.find("<SegmentTimeline>"))
            : text.substr(tpos));
    long long current = 0;
    size_t epos = 0;
    bool saw_s = false;
    while ((epos = timeline.find("<S", epos)) != std::string::npos) {
        if (epos + 2 >= timeline.size() ||
            (timeline[epos + 2] != ' ' && timeline[epos + 2] != '/' &&
             timeline[epos + 2] != '>')) { epos += 2; continue; }
        size_t close = timeline.find('>', epos);
        std::string entry = timeline.substr(epos, close == std::string::npos
            ? std::string::npos : close - epos);
        long long t = std::strtoll(hls_attr(entry, "t").c_str(), nullptr, 10);
        if (!hls_attr(entry, "t").empty()) current = t;
        long long r = std::strtoll(hls_attr(entry, "r").c_str(), nullptr, 10);
        long long d = std::strtoll(hls_attr(entry, "d").c_str(), nullptr, 10);
        if (d <= 0 || r < 0) return false;
        saw_s = true;
        for (long long i = 0; i <= r; ++i) {
            times.push_back(current);
            current += d;
        }
        epos = close == std::string::npos ? timeline.size() : close + 1;
    }
    if (!saw_s) {
        if (!duration_attr) return false;
        double period = 0;
        size_t dpos = text.find("duration=\"PT");
        if (dpos != std::string::npos)
            period = std::strtod(text.c_str() + dpos + 12, nullptr);
        if (!period) return false;
        long long count = static_cast<long long>(period * double(timescale) / duration_attr);
        if (count <= 0 || count > 100000) return false;
        for (long long i = 0; i < count; ++i) times.push_back(i * duration_attr);
    }
    long long number = start_number;
    for (long long t : times) {
        MediaSegment segment;
        std::string media = dash_substitute(templ, std::to_string(number),
                                            std::to_string(t), bandwidth);
        segment.url = resolve_url(base_url, wide(media));
        plan.segments.push_back(std::move(segment));
        ++number;
    }
    return !plan.segments.empty();
}

std::string run_media_job(App* app, const Row& row, Store& db,
                          std::atomic<bool>& stop, long long& done_out,
                          long long& total_out) {
    done_out = row.done;
    total_out = row.size;
    // Build an executable assembly plan with media_parity: per-segment keys
    // (rotation-safe), init items interleaved in fetch order, resolved byte
    // ranges, and explicit live/complete state. The fetch callback preserves
    // the job's replayed headers/proxy/limiter via fetch_bytes_app and
    // reports the final (post-redirect) URL for relative resolution.
    std::string manifest;
    std::wstring manifest_final = row.url;
    if (!fetch_text_app(app, row, row.url, manifest, stop, 512ULL * 1024 * 1024,
                        &manifest_final)) return "error";
    // DRM refusal right after the manifest fetch, before any assembly plan
    // (remux.h mirrors core/media.py:247-254; media_parity parse-time DRM
    // rejection remains the backstop).
    try {
        remux::refuse_if_drm(manifest);
    } catch (const remux::Error&) {
        return "error";
    }
    media_parity::AssemblyPlan plan;
    auto fetch_manifest = [&](const std::string& url)
        -> std::pair<std::string, std::string> {
        std::string text;
        std::wstring final_url = wide(url);
        if (!fetch_text_app(app, row, wide(url), text, stop,
                            512ULL * 1024 * 1024, &final_url))
            throw media_parity::Error("manifest fetch failed");
        return {text, utf8(final_url)};
    };
    // Optional "max_resolution" setting (height in pixels; empty/0 = no cap).
    // Only lowers the picked variant/representation; default behaviour is
    // unchanged when the setting is absent.
    unsigned max_height = 0;
    {
        std::wstring cap = db.setting("max_resolution");
        if (!cap.empty()) max_height = unsigned(_wtoi(cap.c_str()));
    }
    try {
        plan = media_parity::build_assembly_plan(
            manifest, utf8(manifest_final), fetch_manifest, max_height);
    } catch (const media_parity::Error&) {
        // Dynamic DASH fails closed in build_assembly_plan; retry through
        // the dedicated live-plan entry point (still fail-closed for HLS
        // errors, DRM, multi-period, and A/V manifests).
        try {
            plan = media_parity::build_dash_live_plan(
                manifest, utf8(manifest_final));
        } catch (const media_parity::Error&) {
            return "error";
        }
    }
    // Live HLS playlists and dynamic DASH are driven through session reload
    // loops below; a live snapshot is never marked complete until its
    // terminal snapshot is ingested. Static plans must be complete.
    bool live_mode = plan.live_snapshot;
    bool dash_live_mode = live_mode && plan.kind == "dash";
    media_parity::LiveSession live_session;
    media_parity::DashLiveSession dash_live_session;
    std::vector<media_parity::AssemblyItem> all_fetches;
    try {
        if (live_mode) {
            all_fetches = dash_live_mode ? dash_live_session.ingest(plan).fetches
                                         : live_session.ingest(plan).fetches;
        } else {
            if (!plan.complete || plan.fetches.empty()) return "error";
            all_fetches = plan.fetches;
        }
    } catch (const media_parity::Error&) {
        return "error";
    }
    bool is_dash = plan.kind == "dash";

    // Per-URI AES key cache (rotation: each item carries its own key/IV).
    std::mutex key_mutex;
    std::unordered_map<std::string, std::vector<unsigned char>> key_cache;
    auto fetch_key = [&](const std::string& uri) -> bool {
        {
            std::lock_guard<std::mutex> lock(key_mutex);
            if (key_cache.count(uri)) return true;
        }
        std::vector<char> key_bytes;
        if (!fetch_bytes_app(app, row, wide(uri), L"", key_bytes, stop))
            return false;
        if (key_bytes.size() != 16) return false;
        std::lock_guard<std::mutex> lock(key_mutex);
        key_cache.emplace(
            uri, std::vector<unsigned char>(key_bytes.begin(), key_bytes.end()));
        return true;
    };

    std::wstring dest_folder = row.path.substr(0, row.path.find_last_of(L'\\'));
    std::wstring work_base = app->temp_dir.empty() ? dest_folder : app->temp_dir;
    std::wstring workdir = work_base + L"\\" + row.filename + app->work_suffix(row) + L".media";
    CreateDirectoryW(workdir.c_str(), nullptr);
    auto seg_path = [&](size_t index) {
        std::wstring name = L"seg_" + std::to_wstring(index);
        while (name.size() < 10) name.insert(5, L"0");
        return workdir + L"\\" + name;
    };

    // Sequential per-item fetch used by the live loop (global assembly order
    // is preserved across reload batches; decrypt uses the item's own key/IV).
    long long fetched_live = 0;
    auto fetch_one_live = [&](const media_parity::AssemblyItem& item,
                              size_t index) -> bool {
        for (int attempt = 0; attempt < 3 && !stop; ++attempt) {
            std::vector<char> data;
            if (!fetch_media_item(app, row, item, data, stop)) {
                Sleep(200);
                continue;
            }
            if (item.encrypted()) {
                if (!fetch_key(item.key.uri)) return false;
                std::vector<unsigned char> item_key;
                {
                    std::lock_guard<std::mutex> lock(key_mutex);
                    auto found = key_cache.find(item.key.uri);
                    if (found == key_cache.end()) return false;
                    item_key = found->second;
                }
                if (!decrypt_aes128(data, item_key, item.iv.data())) return false;
            }
            if (!s8_disk_space_for(app, row, data.size())) return false;
            HANDLE out = CreateFileW(seg_path(index).c_str(), GENERIC_WRITE, 0,
                nullptr, CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
            if (out == INVALID_HANDLE_VALUE) return false;
            DWORD written = 0;
            BOOL wrote = data.empty() || (WriteFile(out, data.data(),
                DWORD(data.size()), &written, nullptr) && written == data.size());
            CloseHandle(out);
            if (!wrote) return false;
            fetched_live += static_cast<long long>(data.size());
            return true;
        }
        return false;
    };

    if (live_mode) {
        size_t global_index = 0;
        auto run_batch = [&](const std::vector<media_parity::AssemblyItem>& items) -> bool {
            for (const auto& item : items) {
                if (!fetch_one_live(item, global_index++)) return false;
                if (stop) return false;
            }
            return true;
        };
        if (!run_batch(all_fetches)) {
            done_out = fetched_live;
            total_out = 0;
            // Publish the terminal state with bounded detail: the caller's
            // later classification update must never be the only reason an
            // error row has.
            if (stop) db.update(row.id, "paused", done_out, total_out);
            else db.fail(row.id, done_out, total_out,
                         L"media download failed", L"ERROR");
            return stop ? "paused" : "error";
        }
        done_out = fetched_live;
        total_out = 0;
        db.update(row.id, "downloading", done_out, total_out);
        while (!(dash_live_mode ? dash_live_session.is_complete()
                                : live_session.is_complete())) {
            if (stop) return "paused";
            ULONGLONG delay_ms = ULONGLONG(
                (dash_live_mode ? dash_live_session.next_poll_delay_seconds()
                                : live_session.next_poll_delay_seconds()) *
                1000ULL);
            ULONGLONG until = GetTickCount64() + delay_ms;
            while (!stop && GetTickCount64() < until) Sleep(100);
            if (stop) return "paused";
            std::string reload_url = dash_live_mode
                ? dash_live_session.reload_url : live_session.reload_url;
            std::string fresh_text;
            std::wstring fresh_final = wide(reload_url);
            if (!fetch_text_app(app, row, wide(reload_url),
                                fresh_text, stop, 512ULL * 1024 * 1024,
                                &fresh_final)) return "error";
            std::vector<media_parity::AssemblyItem> new_items;
            try {
                if (dash_live_mode) {
                    auto fresh = media_parity::build_dash_live_plan(
                        fresh_text, utf8(fresh_final));
                    new_items = dash_live_session.ingest(fresh).fetches;
                } else {
                    auto fresh = media_parity::build_assembly_plan(
                        fresh_text, utf8(fresh_final), fetch_manifest);
                    new_items = live_session.ingest(fresh).fetches;
                }
            } catch (const media_parity::Error&) {
                return "error";
            }
            if (!run_batch(new_items)) {
                done_out = fetched_live;
                if (stop) db.update(row.id, "paused", done_out, 0);
                else db.fail(row.id, done_out, 0,
                             L"media download failed", L"ERROR");
                return stop ? "paused" : "error";
            }
            all_fetches.insert(all_fetches.end(), new_items.begin(), new_items.end());
            done_out = fetched_live;
            total_out = 0;
            db.update(row.id, "downloading", done_out, total_out);
            app->post_updated();
        }
    }

    int workers = std::clamp(host_thread_limit(db, row.url, 8), 1, 8);
    std::atomic<size_t> next{0};
    std::atomic<long long> fetched{0};
    std::atomic<bool> failed{false};
    std::vector<std::thread> pool;
    auto worker = [&] {
        for (;;) {
            if (stop || failed.load()) return;
            size_t index = next.fetch_add(1);
            if (index >= all_fetches.size()) return;
            const media_parity::AssemblyItem& item = all_fetches[index];
            std::wstring target = seg_path(index);
            DWORD attrs = GetFileAttributesW(target.c_str());
            if (attrs != INVALID_FILE_ATTRIBUTES && !(attrs & FILE_ATTRIBUTE_DIRECTORY)) {
                LARGE_INTEGER size{};
                HANDLE existing = CreateFileW(target.c_str(), GENERIC_READ,
                    FILE_SHARE_READ, nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
                if (existing != INVALID_HANDLE_VALUE) {
                    GetFileSizeEx(existing, &size);
                    CloseHandle(existing);
                    if (size.QuadPart > 0) { fetched += size.QuadPart; continue; }
                }
            }
            bool done_seg = false;
            for (int attempt = 0; attempt < 3 && !stop && !done_seg; ++attempt) {
                std::vector<char> data;
                if (!fetch_media_item(app, row, item, data, stop)) {
                    Sleep(200);
                    continue;
                }
                if (item.encrypted()) {
                    if (!fetch_key(item.key.uri)) {
                        failed = true;
                        return;
                    }
                    std::vector<unsigned char> item_key;
                    {
                        std::lock_guard<std::mutex> lock(key_mutex);
                        auto found = key_cache.find(item.key.uri);
                        if (found == key_cache.end()) {
                            failed = true;
                            return;
                        }
                        item_key = found->second;
                    }
                    if (!decrypt_aes128(data, item_key, item.iv.data())) {
                        failed = true;
                        return;
                    }
                }
                if (!s8_disk_space_for(app, row, data.size())) {
                    failed = true;
                    return;
                }
                HANDLE out = CreateFileW(target.c_str(), GENERIC_WRITE, 0, nullptr,
                    CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
                if (out == INVALID_HANDLE_VALUE) { failed = true; return; }
                DWORD written = 0;
                BOOL wrote = data.empty() || (WriteFile(out, data.data(),
                    DWORD(data.size()), &written, nullptr) && written == data.size());
                CloseHandle(out);
                if (!wrote) { failed = true; return; }
                fetched += static_cast<long long>(data.size());
                done_seg = true;
            }
            if (!done_seg) failed = true;
        }
    };
    if (!live_mode) {
        for (int i = 0; i < workers; ++i) pool.emplace_back(worker);
        for (auto& thread : pool) thread.join();
    }
    done_out = live_mode ? fetched_live : fetched.load();
    total_out = done_out;
    if (stop)
        db.update(row.id, "paused", done_out, total_out);
    else if (failed.load())
        db.fail(row.id, done_out, total_out, L"media download failed", L"ERROR");
    else
        db.update(row.id, "downloading", done_out, total_out);
    if (stop) return "paused";
    if (failed.load()) return "error";
    if (done_out == 0 && !plan.segments.empty()) return "error";

    // Merge init + segments in order into the final container.
    size_t dot = row.filename.find_last_of(L'.');
    std::wstring stem = dot == std::wstring::npos ? row.filename
        : row.filename.substr(0, dot);
    if (stem.empty()) stem = L"stream";
    bool has_init_item = false;
    for (const auto& fetch_item : all_fetches)
        if (fetch_item.initialization) has_init_item = true;
    bool fmp4 = is_dash || has_init_item ||
        (!plan.segments.empty() &&
         ends_with_ci(wide(plan.segments[0].media.url), L".m4s"));
    std::wstring output = dest_folder + L"\\" + stem + (fmp4 ? L".mp4" : L".ts");
    for (int i = 1; GetFileAttributesW(output.c_str()) != INVALID_FILE_ATTRIBUTES &&
         i < 1000; ++i)
        output = dest_folder + L"\\" + stem + L" (" + std::to_wstring(i) + L")" +
                 (fmp4 ? L".mp4" : L".ts");
    // S8: the merge rewrites every fetched byte into the destination; check
    // both volumes before creating anything, keeping the segments on DISK
    // failure (the old file is never touched).
    {
        unsigned long long assembly_bytes = 0;
        for (size_t i = 0; i < all_fetches.size(); ++i)
            assembly_bytes += s8_existing_file_size(seg_path(i));
        if (!s8_disk_space_for(app, row, assembly_bytes)) {
            db.fail(row.id, done_out, total_out,
                    L"not enough free disk space", L"DISK");
            return "error";
        }
    }
    HANDLE merged = CreateFileW(output.c_str(), GENERIC_WRITE, 0, nullptr,
        CREATE_NEW, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (merged == INVALID_HANDLE_VALUE) return "error";
    auto append_file = [&](const std::wstring& path) {
        HANDLE in = CreateFileW(path.c_str(), GENERIC_READ, FILE_SHARE_READ, nullptr,
            OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
        if (in == INVALID_HANDLE_VALUE) return false;
        char buffer[65536];
        bool ok = true;
        for (;;) {
            DWORD count = 0;
            if (!ReadFile(in, buffer, sizeof(buffer), &count, nullptr)) { ok = false; break; }
            if (!count) break;
            DWORD written = 0;
            if (!WriteFile(merged, buffer, count, &written, nullptr) || written != count) {
                ok = false;
                break;
            }
        }
        CloseHandle(in);
        return ok;
    };
    // Init/map items are interleaved fetches in exact assembly order; do not
    // hoist one global init, which would break init changes mid-stream.
    bool ok = true;
    for (size_t i = 0; ok && i < all_fetches.size(); ++i)
        ok = append_file(seg_path(i));
    CloseHandle(merged);
    if (!ok) {
        DeleteFileW(output.c_str());
        return "error";
    }
    {
        WIN32_FILE_ATTRIBUTE_DATA info{};
        if (GetFileAttributesExW(output.c_str(), GetFileExInfoStandard, &info))
            total_out = (static_cast<long long>(info.nFileSizeHigh) << 32) |
                        static_cast<long long>(info.nFileSizeLow);
        done_out = total_out;
    }
    // Post-assembly ffmpeg remux (remux.h; core/media.py:325-335): planned
    // on the closed/sized merged file, run as an argv array via
    // CreateProcessW (never a shell), polled in 100 ms slices honoring the
    // job stop flag until plan.timeout_ms. Failure keeps the .ts.
    {
        std::wstring ffmpeg_path = db.setting("ffmpeg_path");
        if (ffmpeg_path.empty()) {
            wchar_t buffer[MAX_PATH]{};
            DWORD found = SearchPathW(nullptr, L"ffmpeg.exe", nullptr,
                                      MAX_PATH, buffer, nullptr);
            if (found && found < MAX_PATH) ffmpeg_path = buffer;
        }
        auto remux_plan = remux::plan_remux(
            utf8(output), utf8(ffmpeg_path),
            [](const std::string& candidate) {
                return GetFileAttributesW(wide(candidate).c_str()) !=
                       INVALID_FILE_ATTRIBUTES;
            });
        if (remux_plan.needed) {
            remux::Attempt attempt;
            std::wstring command_line =
                wide(remux::join_command_line(remux_plan.argv));
            STARTUPINFOW startup{};
            startup.cb = sizeof(startup);
            PROCESS_INFORMATION process{};
            std::vector<wchar_t> mutable_command(command_line.begin(),
                                                 command_line.end());
            mutable_command.push_back(L'\0');
            BOOL launched = CreateProcessW(nullptr, mutable_command.data(),
                nullptr, nullptr, FALSE, CREATE_NO_WINDOW, nullptr, nullptr,
                &startup, &process);
            if (launched) {
                attempt.spawned = true;
                ULONGLONG deadline = GetTickCount64() + remux_plan.timeout_ms;
                for (;;) {
                    DWORD waited = WaitForSingleObject(process.hProcess, 100);
                    if (waited == WAIT_OBJECT_0) {
                        DWORD code = 0;
                        GetExitCodeProcess(process.hProcess, &code);
                        attempt.has_exit_code = true;
                        attempt.exit_code = long(code);
                        break;
                    }
                    if (stop.load() || GetTickCount64() >= deadline) {
                        TerminateProcess(process.hProcess, 1);
                        WaitForSingleObject(process.hProcess, 5000);
                        attempt.timed_out = true;
                        break;
                    }
                }
                CloseHandle(process.hThread);
                CloseHandle(process.hProcess);
            }
            std::wstring planned_output = wide(remux_plan.output);
            WIN32_FILE_ATTRIBUTE_DATA info{};
            if (GetFileAttributesExW(planned_output.c_str(),
                                     GetFileExInfoStandard, &info)) {
                attempt.output_exists = true;
                attempt.output_size =
                    (static_cast<uint64_t>(info.nFileSizeHigh) << 32) |
                    info.nFileSizeLow;
            }
            remux::Result result =
                remux::classify_remux_result(remux_plan, attempt);
            if (result.remuxed) {
                DeleteFileW(output.c_str());
                output = wide(result.final_path);
                total_out = static_cast<long long>(attempt.output_size);
                done_out = total_out;
            } else {
                DeleteFileW(planned_output.c_str());
            }
        }
    }
    db.update_path(row.id, output);
    stamp_finalize_checksum(db, row.id, output);
    s8_apply_server_file_date(db, row.id, output, app->use_server_date);
    // Remove the segment workdir.
    for (size_t i = 0; i < all_fetches.size(); ++i) DeleteFileW(seg_path(i).c_str());
    RemoveDirectoryW(workdir.c_str());
    return stop ? "paused" : "completed";
}

void prepare_transfer_metadata(App* app, Row& row, Store& db,
                               std::atomic<bool>& stop);

// url_override is the fresh signed-link hint for this attempt only: it is a
// local row copy, never persisted as the job URL. Every fetch still goes
// through the normal route/DNS/pinning gates with the row's real provenance.
void run_download_once(App* app, long long id, std::atomic<bool>& stop,
                       const std::wstring& url_override = L"") {
    Store db(app->native_path);
    Row row = db.find(id);
    if (row.id != id) return;
    JobTrace* trace = app->trace_for(id);
    if (!url_override.empty()) row.url = url_override;
    // Durable attempt (no hint): replay the origin-leg evidence if it was
    // stored. Hint attempts keep the final-leg evidence. The transfer's own
    // cross-origin filter still drops Cookie/Authorization on later hops.
    if (url_override.empty()) {
        const std::wstring stored =
            db.setting(capture_parity::origin_headers_key(id).c_str());
        const std::wstring cookies =
            db.setting(capture_parity::origin_cookies_key(id).c_str());
        apply_origin_leg_headers(row, stored, cookies);
    }
    {
        std::wstring url_path = row.url.substr(0, row.url.find_first_of(L"?#"));
        if (ends_with_ci(row.filename, L".m3u8") || ends_with_ci(row.filename, L".mpd") ||
            ends_with_ci(url_path, L".m3u8") || ends_with_ci(url_path, L".mpd")) {
            long long done = row.done, total = row.size;
            std::string outcome = run_media_job(app, row, db, stop, done, total);
            if (stop && outcome != "completed") outcome = "paused";
            if (outcome == "error")
                db.fail(id, done, total, L"media download failed", L"ERROR");
            else
                db.update(id, outcome.c_str(), done, total);
            return;
        }
    }
    // S8: the durable work-file identity is persisted before any transfer
    // can open or truncate a partial.
    if (!app->ensure_partial_path(row, db)) {
        db.fail(id, row.done, row.size,
                L"could not prepare the partial file", L"IO");
        return;
    }
    // Python DownloadTask.prepare(): resolve the server name and a known
    // total before any transfer opens or truncates a file.
    prepare_transfer_metadata(app, row, db, stop);
    if (try_segmented(app, row, db, stop)) return;
    long long done = row.done, total = row.size;
    if (trace) trace->begin_live(done);
    bool resume = false;
    std::string outcome = "error";
    // Terminal failure detail for the finish path (sanitized by Store::fail).
    FailureInfo failure;
    std::wstring partial = app->partial_path(row);
    FileHandle file;
    {
        const unsigned long long have = s8_existing_file_size(partial);
        const unsigned long long expected = total > 0
            ? static_cast<unsigned long long>(total) : 0;
        // A partial that already holds the full expected size (a publish
        // failed after the transfer completed) is republished, not
        // re-downloaded. This also retries the move through the cross-volume
        // helper on Resume.
        if (expected > 0 && have == expected && done == total) {
            std::wstring publish_detail, publish_code;
            if (!publish_completed_partial(partial, row.path, publish_detail,
                                           &publish_code)) {
                failure = {publish_code.empty() ? L"IO" : publish_code,
                           publish_detail};
                goto finish;
            }
            std::wstring routed = route_output(app, db, id,
                row.path.substr(0, row.path.find_last_of(L'\\')), row.filename,
                done);
            std::wstring route_detail;
            if (routed != row.path &&
                move_file_across_volumes(row.path, routed, route_detail))
                db.update_path(id, routed);
            stamp_finalize_checksum(db, id, db.find(id).path);
            s8_apply_server_file_date(db, id, db.find(id).path,
                                      app->use_server_date);
            outcome = "completed";
            goto finish;
        }
        if (expected > have && !s8_disk_space_for(app, row, expected - have)) {
            failure = {L"DISK", L"not enough free disk space"};
            goto finish;
        }
    }
    file.h = CreateFileW(partial.c_str(), GENERIC_READ | GENERIC_WRITE, FILE_SHARE_READ,
                         nullptr, OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (file.h == INVALID_HANDLE_VALUE) {
        failure = {L"IO", L"could not open the partial file"};
        goto finish;
    }
    {
        LARGE_INTEGER length{};
        if (!GetFileSizeEx(file.h, &length)) {
            failure = {L"IO", L"could not read the partial file size"};
            goto finish;
        }
        // File length is not a checkpoint. Unflushed tails, orphaned files
        // and partials without a saved total must never become a prefix.
        resume = done > 0 && done < total && length.QuadPart == done &&
                 http_parity::saved_validator(std::wstring_view(row.validator));
    }
    // B2: a legacy row may still store an ETag. An ETag is not an identity, so
    // resolve it once before resuming: probe the source, compare the bytes
    // immediately before the saved cursor with a plain Range request, and
    // adopt the fresh Last-Modified only when they match. A byte mismatch
    // keeps the partial and fails as changed; an unverifiable sample keeps it
    // too and reports that plainly.
    if (resume && http_parity::saved_validator(
                      std::wstring_view(row.validator)).kind ==
                      http_parity::ValidatorKind::strong_etag) {
        long long probe_total = 0;
        std::wstring probe_validator;
        int probe_status = 0;
        if (pinned_transfer_probe(app, row, row.url, probe_total,
                                  probe_validator, &probe_status, nullptr,
                                  true) &&
            probe_status == 206 && probe_total == total &&
            !probe_validator.empty()) {
            Segment whole{0, 0, total - 1, done};
            const SampleVerdict verdict =
                verify_saved_bytes(app, row, partial, {whole});
            if (verdict == SampleVerdict::mismatch) {
                failure = {L"INTEGRITY",
                           L"the source changed since the partial download"};
                goto finish;
            }
            if (verdict == SampleVerdict::unverifiable) {
                failure = {L"INTEGRITY",
                           L"the source's version could not be verified"};
                goto finish;
            }
            std::wstring adopted = probe_validator;
            if (!db.update(id, "paused", done, total, &adopted)) {
                failure = {L"IO",
                           L"could not save the verified source version"};
                goto finish;
            }
            row.validator = adopted;
        }
    }
    if (!db.update(id, "downloading", done, total)) {
        failure = {L"IO", L"could not save the download state"};
        goto finish;
    }
    {
        download_redirect::ResetBarrier barrier;
        download_redirect::SingleStreamTransferRequest req{};
        req.url = row.url;
        if (resume) {
            req.done_offset = std::uint64_t(done);
            req.known_total = std::uint64_t(total);
            req.has_saved_bytes = true;
            const bool unstable = app->validators_unstable(url_host(row.url));
            req.saved_validator = unstable && total > 0
                ? http_parity::synthetic_size_validator<wchar_t>(
                      std::uint64_t(total))
                : row.validator;
            req.ignore_last_modified = app->ignore_last_modified;
            req.suppress_if_range = unstable;
        }
        req.headers = headers_with_site_login(
            app, row.url, parse_replay_headers(row.headers));
        req.user_agent = app->user_agent;
        req.access_type = WINHTTP_ACCESS_TYPE_DEFAULT_PROXY;
        req.pinned_transport = true;
        req.barrier = &barrier;
        req.expected_barrier_generation = barrier.generation();
        req.allow_private_validation_skip = allow_private_validation_skip();
        req.allow_private_manual = row.origin == L"manual";
        req.timeout_resolve_ms = 5000;
        req.timeout_connect_ms = 5000;
        req.timeout_send_ms = 5000;
        req.timeout_receive_ms = 5000;
        auto& cb = req.callbacks;
        cb.stop = &stop;
        cb.configure_session = [&](HINTERNET session) {
            return apply_proxy(session, app);
        };
        cb.proxy_route = [&](HINTERNET session,
                                    const std::wstring& url) {
            return download_route(session, url, app);
        };
        cb.acquire = [&](std::size_t wanted) {
            return app->limiter.acquire(id, static_cast<long long>(wanted), &stop);
        };
        // Wait for an accepted 200 before discarding an old prefix. A
        // refused route, failed TLS handshake or redirect cannot erase it.
        bool disk_full = false;
        cb.begin_full = [&](std::uint64_t length, const std::wstring& validator) {
            // S8: a representation switch truncates the old partial and
            // rewrites the FULL new length; check that requirement before
            // any truncate and keep the old bytes on failure.
            if (!s8_disk_space_for(app, row, length)) {
                disk_full = true;
                return false;
            }
            if (!validator.empty() &&
                sync_parity::looks_like_http_date(utf8(validator)))
                db.set_last_modified(id, validator);
            LARGE_INTEGER zero{};
            if (stop || length > INT64_MAX ||
                !SetFilePointerEx(file.h, zero, nullptr, FILE_BEGIN) ||
                !SetEndOfFile(file.h) || !FlushFileBuffers(file.h))
                return false;
            done = 0;
            total = static_cast<long long>(length);
            if (trace) trace->reset_live();
            return db.update(id, "downloading", 0, total, &validator);
        };
        ULONGLONG last_save = GetTickCount64();
        cb.sink = [&, last_save](const void* data, std::size_t size,
                                 std::uint64_t offset) mutable {
            LARGE_INTEGER seek{};
            seek.QuadPart = static_cast<long long>(offset);
            DWORD written = 0;
            if (!SetFilePointerEx(file.h, seek, nullptr, FILE_BEGIN) ||
                !WriteFile(file.h, data, DWORD(size), &written, nullptr) ||
                written != size)
                return false;
            done = static_cast<long long>(offset + size);
            if (trace) trace->add_live(static_cast<long long>(size));
            if (GetTickCount64() - last_save >= 400) {
                // Checkpoint only after flush.
                if (!FlushFileBuffers(file.h) ||
                    !db.update(id, "downloading", done, total)) return false;
                app->post_updated();
                last_save = GetTickCount64();
            }
            return true;
        };
        cb.checkpoint = [&](std::uint64_t offset) {
            // A fresh GET redirect precedes begin_full; its zero offset
            // must not overwrite the old representation's checkpoint.
            return offset == 0 || (FlushFileBuffers(file.h) &&
                db.update(id, "downloading", static_cast<long long>(offset), total));
        };
        cb.reset_ex = [&](std::uint64_t& new_start,
                          const download_redirect::ReprobeResult&,
                          bool have_hint) {
            if (!have_hint && !reset_restart_allowed(app, row)) return false;
            // Only this worker owns the file. Defer truncation and the new
            // identity until the actual full response, not its probe.
            new_start = 0;
            return true;
        };
        cb.reprobe = [&](const std::wstring& target) {
            return reprobe_target(app, row, target);
        };
        if (trace) trace->connects.fetch_add(1);
        download_redirect::TransferOutcome out =
            download_redirect::fetch_for_single_stream(req);
        if (trace)
            trace->record_status(out.fetch.http_status, out.fetch.win32_error);
        if (disk_full) {
            failure = {L"DISK", L"not enough free disk space"};
            goto finish;
        }
        if (out.outcome == download_redirect::CallerOutcome::done) {
            done = static_cast<long long>(out.fetch.sink_offset);
            if (out.fetch.total) total = static_cast<long long>(out.fetch.total);
            if (total && done != total) {
                failure = {L"INTEGRITY",
                           L"the downloaded size does not match the expected size"};
                goto finish;
            }
            if (!FlushFileBuffers(file.h)) {
                failure = {L"IO", L"could not flush downloaded data to disk"};
                goto finish;
            }
            // Close the file before renaming; never overwrite an unrelated download.
            CloseHandle(file.h);
            file.h = INVALID_HANDLE_VALUE;
            {
                std::wstring publish_detail, publish_code;
                if (!publish_completed_partial(partial, row.path,
                                               publish_detail, &publish_code)) {
                    failure = {publish_code.empty() ? L"IO" : publish_code,
                               publish_detail};
                    goto finish;
                }
            }
            std::wstring routed = route_output(app, db, id,
                row.path.substr(0, row.path.find_last_of(L'\\')), row.filename, done);
            std::wstring route_detail;
            if (routed != row.path &&
                move_file_across_volumes(row.path, routed, route_detail))
                db.update_path(id, routed);
            stamp_finalize_checksum(db, id, db.find(id).path);
            s8_apply_server_file_date(db, id, db.find(id).path,
                                      app->use_server_date);
            outcome = "completed";
        } else if (out.outcome == download_redirect::CallerOutcome::paused) {
            outcome = "paused";
        } else {
            // No concurrent peers for a single stream: 403/410 stays
            // NEEDS_REFRESH, and 401/407 AUTH_REQUIRED, for link recovery.
            failure = classify_transfer_failure(out, false);
        }
    }
finish:
    if (file.h != INVALID_HANDLE_VALUE && !FlushFileBuffers(file.h)) {
        // Never advance to bytes that did not reach disk.
        const Row committed = db.find(id);
        done = committed.done;
        total = committed.size;
        outcome = "error";
        failure = {L"IO", L"could not flush downloaded data to disk"};
    }
    if (stop && outcome != "completed") outcome = "paused";
    if (outcome == "error")
        db.fail(id, done, total,
                failure.reason.empty() ? L"download failed" : failure.reason,
                failure.code.empty() ? L"ERROR" : failure.code);
    else
        db.update(id, outcome.c_str(), done, total);
}

// Signed-link refresh, mirroring core/linkrefresh.py + the Python task's
// refresh_from_source: revisit the captured page (the Referer header), find
// candidate media URLs, probe them, and install the best match so the
// preserved partial file can resume.

std::wstring header_value(const std::wstring& headers, const wchar_t* name) {
    std::wstring lower = headers;
    for (wchar_t& ch : lower) ch = towlower(ch);
    std::wstring needle = name;
    for (wchar_t& ch : needle) ch = towlower(ch);
    needle += L":";
    size_t pos = lower.find(needle);
    if (pos == std::string::npos) return L"";
    pos += needle.size();
    while (pos < headers.size() && headers[pos] == L' ') ++pos;
    size_t end = headers.find_first_of(L"\r\n", pos);
    return headers.substr(pos, end == std::wstring::npos
        ? std::wstring::npos : end - pos);
}

void clear_signed_hint(Store& db, long long id); // defined with the hint accessors

// Shows "Refreshing link..." in the Status column for exactly the lifetime of
// the refresh, including every early return. It is an in-memory overlay, never
// persisted, and is cleared before the refreshed attempt starts.
struct RefreshPhaseGuard {
    App* app;
    long long id;
    RefreshPhaseGuard(App* owner, long long task) : app(owner), id(task) {
        if (app) app->set_connect_phase(id, 3);
    }
    ~RefreshPhaseGuard() {
        if (app) app->set_connect_phase(id, 0);
    }
};

// True while the interactive Refresh Address wait owns this job.  The wait
// claims a browser capture or Add URL submission; the worker's silent
// source-page scan must not race it and install its own candidate.
bool refresh_wait_owns_task(App* app, long long id) {
    if (!app) return false;
    std::lock_guard<std::mutex> lock(app->refresh_wait_mutex);
    return app->refresh_wait.active && app->refresh_wait.task_id == id;
}

bool refresh_expired_link(App* app, Row& row, Store& db, std::atomic<bool>& stop) {
    RefreshPhaseGuard refreshing(app, row.id);
    // The job's captured source page wins; the Referer header is the
    // fallback for rows that only carry headers (Python refresh_from_source).
    std::wstring source = row.source_url;
    if (source.empty() || !valid_url(source))
        source = header_value(row.headers, L"Referer");
    if (source.empty() || !valid_url(source)) return false;
    std::string page;
    if (!fetch_text_app(app, row, source, page, stop, 4 * 1024 * 1024)) return false;

    // The expired job URL and the fresh page candidates may be different
    // FORMS of one resource (a durable pre-redirect link whose path stem is
    // an opaque token, versus the signed CDN link it redirects to, whose
    // token identity matches neither). Requiring fingerprint equality
    // before probing therefore rejects every fresh candidate. Like the
    // Python refresh_from_source, probe the ranked candidates (bounded)
    // and score them: fingerprint match first, then known-size match
    // (which separates quality variants), then player quality order.
    std::string expected = link_parity::fingerprint(utf8(row.url));
    auto candidates = link_parity::rank_links(
        link_parity::discover_links(page, utf8(source)), expected);

    std::wstring best_url, best_validator;
    long long best_total = 0;
    bool have_best = false;
    std::tuple<int, int, int, std::string> best_score;
    const link_parity::MediaClass expected_class =
        link_parity::media_class_from_name(utf8(row.filename));
    int tried = 0;
    for (const auto& link : candidates) {
        if (stop || tried >= 6) break;
        std::wstring candidate = wide(link.url);
        if (!valid_url(candidate)) continue;
        if (candidate == row.url) continue;
        // File details are part of the identity: a poster thumbnail or an
        // HTML error page is never an "exact" replacement for the media,
        // whatever its URL stem or byte count says.
        link_parity::MediaClass url_class =
            link_parity::media_class_from_name(link.url);
        if (!link_parity::compatible_media_class(expected_class, url_class))
            continue;
        ++tried;
        Row probe_row = row;
        probe_row.url = candidate;
        // The candidate is requested exactly as the browser requested the
        // original: with the source page as Referer (hotlink-protected
        // origins 403 without it). Credentials from the old capture are
        // kept only while the candidate stays on the job URL's origin;
        // the probe's cross-origin filter drops them beyond that.
        probe_row.headers = L"Referer: " + source + L"\r\n";
        std::wstring agent = header_value(row.headers, L"User-Agent");
        if (!agent.empty()) probe_row.headers += L"User-Agent: " + agent + L"\r\n";
        if (capture_parity::same_origin(utf8(row.url), utf8(candidate))) {
            std::wstring cookie = header_value(row.headers, L"Cookie");
            if (!cookie.empty()) probe_row.headers += L"Cookie: " + cookie + L"\r\n";
        }
        long long total = 0;
        std::wstring validator, content_type;
        if (!probe_segment_source(app, probe_row, total, validator, nullptr,
                                  nullptr, nullptr, &content_type))
            continue;
        const link_parity::MediaClass mime_class =
            link_parity::media_class_from_mime(utf8(content_type));
        if (!link_parity::compatible_media_class(expected_class, mime_class))
            continue;
        // A refreshed link must keep the known representation.  The old code
        // let a fingerprint match override this, but the poster of a video
        // shares its stem (".MP4.png" trimmed at ".mp4"), so that exception
        // installed the thumbnail over the real partial.
        if (row.size > 0 && total > 0 && total != row.size) continue;
        const bool exact = !expected.empty() &&
            link_parity::fingerprint(link.url) == expected;
        // With no known size, only the same resource identity can prove the
        // candidate is the media (never a same-looking poster or another
        // video). A known size is the other acceptable proof.
        if (row.size <= 0 && !exact) continue;
        auto score = std::make_tuple(exact ? 0 : 1, 0, link.quality, link.url);
        if (!have_best || score < best_score) {
            have_best = true;
            best_score = score;
            best_url = candidate;
            best_validator = validator;
            best_total = total;
        }
    }
    if (have_best && row.size > 0 && best_total > 0 &&
        best_total != row.size) {
        // No candidate reproduced the known representation: installing an
        // arbitrary quality would silently change the file. Fall through to
        // the durable re-probe below instead.
        have_best = false;
    }
    if (!have_best) {
        // The captured page may only repeat the durable URL (a KVS get_file
        // link). Requesting it again is itself a refresh: it re-issues a fresh
        // signed redirect. Probe it once; if it now answers with the same
        // total, the caller's retry re-requests it. No DB mutation here.
        long long total = 0;
        std::wstring validator, content_type;
        Row durable = row;
        if (probe_segment_source(app, durable, total, validator, nullptr,
                                 nullptr, nullptr, &content_type) &&
            link_parity::compatible_media_class(
                expected_class,
                link_parity::media_class_from_mime(utf8(content_type))) &&
            (!row.size || !total || total == row.size))
            return true;
        return false;
    }
    // A fingerprint is only a candidate selector, not a content validator.
    // Existing single-stream bytes and segment checkpoints can be retained
    // only if the same validator and both known lengths agree.
    auto saved_live = http_parity::saved_validator(
        std::wstring_view(row.validator));
    auto live_validator = http_parity::saved_validator(
        std::wstring_view(best_validator));
    // S8 ignore_last_modified: a date-only change is not a representation
    // change (ETag and size logic unchanged).
    if (app->ignore_last_modified &&
        saved_live.kind == http_parity::ValidatorKind::last_modified &&
        live_validator.kind == http_parity::ValidatorKind::last_modified)
        live_validator = saved_live;
    bool preserve = row.done > 0 && row.size > 0 && best_total > 0 &&
        http_parity::may_preserve_partial(
            std::uint64_t(row.size), std::uint64_t(best_total),
            saved_live, live_validator, false, true);
    // The partial is never deleted before the DB commit: move it aside, and
    // restore it if replace_refreshed_url fails (same principle as S4 accept).
    std::wstring partial = s8_operable_partial(app, db, row);
    std::wstring partial_backup;
    if (!preserve &&
        GetFileAttributesW(partial.c_str()) != INVALID_FILE_ATTRIBUTES) {
        partial_backup = partial + L".refresh-" +
            std::to_wstring(GetCurrentProcessId()) + L"-" +
            std::to_wstring(GetTickCount64());
        if (!MoveFileExW(partial.c_str(), partial_backup.c_str(), 0))
            return false; // keep old URL/segments and their bytes together
    }
    if (!db.replace_refreshed_url(row.id, best_url, !preserve)) {
        if (!partial_backup.empty())
            MoveFileExW(partial_backup.c_str(), partial.c_str(), 0);
        return false;
    }
    // The discarded representation's identity is cleared with its bytes.
    // If that write fails, restore the backup so the stored path keeps
    // pointing at real bytes instead of deleting them.
    if (!partial_backup.empty()) {
        if (db.set_partial_path(row.id, L""))
            DeleteFileW(partial_backup.c_str());
        else
            MoveFileExW(partial_backup.c_str(), partial.c_str(), 0);
    } else if (!preserve && !db.set_partial_path(row.id, L"")) {
        // Nothing existed to back up. Surface the failed identity clear
        // instead of silently resuming against unknown state.
        const Row committed = db.find(row.id);
        db.fail(row.id, committed.done, committed.size,
                L"could not clear the old partial identity", L"IO");
        return false;
    }
    row.url = best_url;
    // The old signed hint pointed at the expired link: drop it so the next
    // resume replays the refreshed durable request.
    clear_signed_hint(db, row.id);
    if (!preserve) {
        row.validator.clear();
        row.done = row.size = 0;
    }
    return true;
}

// Signed-link hint accessors. The hint is metadata only (URL + time); the
// durable row.url is never replaced by it.
void clear_signed_hint(Store& db, long long id) {
    db.set_setting(capture_parity::signed_hint_key(id).c_str(), L"");
    db.set_setting(capture_parity::signed_hint_time_key(id).c_str(), L"");
}
std::wstring fresh_signed_hint(Store& db, long long id,
                               double learned_lifetime_ms = 0.0) {
    const std::wstring url =
        db.setting(capture_parity::signed_hint_key(id).c_str());
    if (url.empty()) return L"";
    long long captured_at = 0;
    try {
        captured_at = std::stoll(
            utf8(db.setting(capture_parity::signed_hint_time_key(id).c_str())));
    } catch (...) {
        captured_at = 0;
    }
    const long long now = static_cast<long long>(epoch_seconds());
    if (!capture_parity::signed_hint_fresh(captured_at, now) ||
        !valid_url(url)) {
        clear_signed_hint(db, id); // stale/invalid hints are dropped
        return L"";
    }
    // A learned link lifetime may only make us refresh EARLIER, never reuse a
    // hint beyond the fixed TTL above.
    if (learned_lifetime_ms > 0.0 && captured_at > 0) {
        const double age_ms = double(now - captured_at) * 1000.0;
        if (age_ms > learned_lifetime_ms * 0.8) {
            clear_signed_hint(db, id);
            return L"";
        }
    }
    return url;
}
bool refreshable_error(const Row& row) {
    return row.status == L"error" &&
           (row.error_code == L"NEEDS_REFRESH" || row.error_code == L"AUTH_REQUIRED");
}

void run_download(App* app, long long id, std::atomic<bool>& stop) {
    app->start_trace(id);
    // Signed-link hint fast path: a fresh captured final URL is tried first.
    std::wstring hint;
    {
        Store db(app->native_path);
        Row row = db.find(id);
        if (row.id == id && row.origin == L"captured" && !stop) {
            const auto profile = db.host_profile_for(url_host(row.url));
            hint = fresh_signed_hint(db, id, profile.link_lifetime_ms);
        }
    }
    // Stop-aware wait: never a tight spin, and Pause/Stop interrupts <=50 ms.
    auto wait_interruptible = [&](int millis) {
        for (int waited = 0; waited < millis; waited += 50) {
            if (stop || app->shutdown) return false;
            Sleep(std::min(50, millis - waited));
        }
        return !(stop || app->shutdown);
    };

    bool run_durable = true;
    if (!hint.empty()) {
        app->set_connect_phase(id, 1, 1, http_parity::kConnectAttempts);
        run_download_once(app, id, stop, hint);
        app->set_connect_phase(id, 0);
        Store db(app->native_path);
        Row row = db.find(id);
        if (row.status == L"error") {
            // Learn the observed age-at-expiry (EWMA) for this host. Only an
            // expiry-class failure is evidence; the value can only make the
            // next hint refresh earlier.
            if (refreshable_error(row)) {
                long long captured_at = 0;
                try {
                    captured_at = std::stoll(utf8(db.setting(
                        capture_parity::signed_hint_time_key(id).c_str())));
                } catch (...) {
                    captured_at = 0;
                }
                const long long now = static_cast<long long>(epoch_seconds());
                const double age_ms = double(std::max(0LL, now - captured_at)) * 1000.0;
                const std::wstring host = url_host(row.url);
                if (captured_at > 0 && !host.empty()) {
                    auto facts = db.host_profile_for(host);
                    facts.link_lifetime_ms = host_profile::ewma(
                        facts.link_lifetime_ms, age_ms);
                    facts.failures += 1;
                    facts.updated_ms = now * 1000LL;
                    db.save_host_profile(host, facts);
                    db.prune_host_profiles(now * 1000LL,
                                           host_profile::kTtlMs,
                                           host_profile::kMaxRows);
                }
            }
            // A failed hint is dropped; only an expiry-class failure retries
            // through the durable URL (which re-resolves a fresh link).
            clear_signed_hint(db, id);
            run_durable = refreshable_error(row);
        } else {
            run_durable = false; // completed or paused
        }
    }

    if (run_durable && !stop && !app->shutdown) {
        // Connecting -> Send GET loop around the durable attempt. Each pass
        // replays the original GET so the server can mint a fresh signed link.
        // Bounded by kConnectAttempts; queue-level retry stays outside this.
        int attempt = 1;
        int progress_reconnects = 0;
        while (attempt <= http_parity::kConnectAttempts) {
            if (stop || app->shutdown) break;
            Store db(app->native_path);
            Row before = db.find(id);
            app->set_connect_phase(id, attempt == 1 ? 1 : 2, attempt,
                                   http_parity::kConnectAttempts, before.done);
            if (JobTrace* trace = app->trace_for(id))
                trace->set_phase(attempt == 1 ? 1 : 2, attempt);
            run_download_once(app, id, stop);
            if (stop || app->shutdown) break;
            Store after(app->native_path);
            Row row = after.find(id);
            if (row.status != L"error") break; // completed or paused
            const bool expiry = row.error_code == L"NEEDS_REFRESH" ||
                                row.error_code == L"AUTH_REQUIRED";
            const bool transient = row.error_code == L"HTTP_RETRYABLE" ||
                                   row.error_code == L"ERROR";
            // Fatal (disk/io/integrity/http_fatal/pinning) is not retried.
            if (!expiry && !transient) break;
            // An expiry-class failure cannot be fixed by replaying the same
            // request: leave it to the single refresh path after the loop.
            if (expiry) break;
            // H6: a failure that already moved bytes reconnects immediately
            // and does not consume the attempt budget. The independent bound
            // keeps a trickling server from retrying forever.
            if (row.done > before.done) {
                if (++progress_reconnects > download_tuning::kProgressReconnects)
                    break;
                continue;
            }
            if (attempt == http_parity::kConnectAttempts) break;
            if (!wait_interruptible(
                    http_parity::connect_backoff_ms(attempt - 1)))
                break;
            ++attempt;
        }
        app->set_connect_phase(id, 0);
    }

    // Retry once with a fresh source-page link, and ONLY for an expired link
    // or a required sign-in. Disk, fatal HTTP, range, integrity and generic
    // network errors are not recoverable this way (Python run(): error_code
    // in ("NEEDS_REFRESH", "AUTH_REQUIRED") and not _refresh_attempted).
    // run_download is one attempt, so this is at most one refresh per attempt.
    Store db(app->native_path);
    Row row = db.find(id);
    if (row.status == L"error" && !app->shutdown && !stop &&
        (row.error_code == L"NEEDS_REFRESH" || row.error_code == L"AUTH_REQUIRED") &&
        !refresh_wait_owns_task(app, id) &&
        refresh_expired_link(app, row, db, stop))
        run_download_once(app, id, stop);
    // A redownload keeps the replaced file as a recoverable backup until the
    // new transfer is safely published.
    Row final_row = db.find(id);
    if (final_row.status == L"completed")
        DeleteFileW((final_row.path + L".redownload-old").c_str());
    app->stop_trace(id);
}

void download(App* app, long long id, std::atomic<bool>& stop,
              std::atomic<bool>& done, int max_retries) {
    run_download(app, id, stop);
    done = true;
    app->limiter.remove_job(id);
    Store db(app->native_path);
    Row row = db.find(id);
    if (row.status == L"error" && !app->shutdown && !stop && max_retries > 0 &&
        row.error_code != L"NEEDS_REFRESH" &&
        row.error_code != L"AUTH_REQUIRED" &&
        row.retry_count < max_retries) {
        // Matches the Python scheduler: 30, 60, 120, 240 second backoff, capped
        // at five minutes, with the failure recorded before the job is queued.
        // Expired/auth links are excluded: retrying the same URL cannot fix
        // them, and the error plus the refresh offer must surface immediately.
        int retries = row.retry_count + 1;
        int shift = std::min(retries - 1, 3);
        double delay = 30.0;
        for (int i = 0; i < shift; ++i) delay *= 2;
        db.record_retry(id, retries, epoch_seconds() + std::min(300.0, delay));
    } else if (row.status == L"completed") {
        db.reset_retry(id);
    }
    // C1: a completed job's refresh gate is forgotten; a deleted one below.
    if (row.status == L"completed") app->forget_refresh(id);
    app->active.fetch_sub(1);
    app->post_updated(true);
}

bool App::start(long long id) {
    reap();
    if (shutdown || pending_removals.count(id)) return false;
    std::wstring job_queue;
    int max_retries = 0;
    {
        Store native(native_path);
        Row row = native.find(id);
        if (row.speed_limit > 0) limiter.set_job(id, row.speed_limit);
        job_queue = row.queue.empty() ? L"Default" : row.queue;
        for (const auto& info : native.queues())
            if (info.name == job_queue) max_retries = info.max_retries;
        limiter.wake(id);
    }
    {
        std::lock_guard<std::mutex> lock(jobs_mutex);
        if (jobs.count(id)) return false;
        if (active.load() >= max_concurrent) return false;
        auto job = std::make_unique<Job>();
        job->queue = job_queue;
        job->max_retries = max_retries;
        Job* raw = job.get();
        jobs[id] = std::move(job);
        active.fetch_add(1);
        try {
            raw->thread = std::thread([this, id, raw] {
                download(this, id, *raw->stop, raw->done, raw->max_retries);
            });
        } catch (...) {
            active.fetch_sub(1);
            jobs.erase(id);
            return false;
        }
    }
    refresh();
    return true;
}
// Progress window button seams (ui_dialogs2 ProgressDialogInput): ctx is
// the App; task_id is the decimal job id. Pause/Start mirrors Python
// toggle_pause; Cancel pauses a queued/downloading task (the header hides
// the window). WM_UPDATED drives request_start/advance_queue on the UI.
void progress_info_box(void* ctx, const std::string& title,
                       const std::string& body) {
    auto* app = static_cast<App*>(ctx);
    if (!app || !app->window) return;
    MessageBoxW(app->window, wide(body).c_str(), wide(title).c_str(),
                MB_ICONINFORMATION);
}
void progress_toggle_pause(void* ctx, const std::string& task_id) {
    auto* app = static_cast<App*>(ctx);
    if (!app || !app->window) return;
    long long id = std::stoll(task_id);
    if (app->is_running(id)) {
        app->pause_job(id);
    } else {
        Store native(app->native_path);
        Row before = native.find(id);
        if (native.request_start(id)) {
            // Any explicit resume of a non-completed row (paused, error,
            // canceled or queued) is a user action (Python _resumed_for_error):
            // the next failure may offer a refresh. Scheduler/queue starts
            // never set this, so no dialog appears unbidden.
            if (before.status == L"paused" || before.status == L"error" ||
                before.status == L"canceled" || before.status == L"queued") {
                app->resumed_for_error.insert(id);
                app->error_shown.erase(id);
            }
            Row row = native.find(id);
            bool running = false;
            for (const auto& info : native.queues())
                if (info.name == row.queue) running = info.running;
            if (!running) app->resume_override.insert(id);
            app->queue_running = true;
        }
    }
    app->post_updated(true);
}
void progress_cancel(void* ctx, const std::string& task_id) {
    auto* app = static_cast<App*>(ctx);
    if (!app || !app->window) return;
    long long id = std::stoll(task_id);
    if (app->is_running(id)) {
        app->pause_job(id);
    } else {
        Store native(app->native_path);
        Row row = native.find(id);
        if (row.id == id && (row.status == L"queued" ||
                             row.status == L"downloading"))
            native.update(id, "paused", row.done, row.size);
    }
    app->post_updated(true);
}

ui_dialogs2::ProgressSnapshot progress_snapshot_for_row(
        App* app, Store& native, const Row& row) {
    ui_dialogs2::ProgressSnapshot snap;
    snap.url = utf8(row.url);
    snap.filename = utf8(row.filename);
    snap.status = utf8(row.status);
    snap.size = row.size;
    snap.downloaded = row.done;
    snap.progress = row.size > 0
        ? double(std::min(row.done, row.size)) / double(row.size)
        : 0.0;
    long long rate = app && app->samples.count(row.id)
        ? app->samples[row.id].rate : 0;
    snap.speed = double(rate);
    snap.eta = rate > 0 && row.size > row.done
        ? double(row.size - row.done) / double(rate) : 0.0;
    snap.threads = row.threads > 0 ? row.threads : 1;
    for (const Segment& seg : native.segments(row.id)) {
        ui_dialogs2::ProgressSegmentInfo info;
        info.index = seg.index;
        info.start = seg.start;
        info.current = seg.current;
        info.status = seg.current > seg.end ? "done"
            : (seg.current > seg.start ? "active" : "pending");
        snap.segments.push_back(std::move(info));
    }
    snap.ranges = !snap.segments.empty();
    return snap;
}

bool open_progress_window_for_job(App* app, Store& native, const Row& row,
                                  bool activate, bool minimized) {
    if (!app || !app->window || row.legacy || !row.id) return false;
    ui_dialogs2::ProgressSnapshot snap =
        progress_snapshot_for_row(app, native, row);
    auto existing = app->progress_windows.find(row.id);
    if (existing != app->progress_windows.end() &&
        (!existing->second.hwnd || !IsWindow(existing->second.hwnd))) {
        app->progress_windows.erase(existing);
        existing = app->progress_windows.end();
    }
    if (existing != app->progress_windows.end()) {
        ui_dialogs2::refresh_progress_window(existing->second, snap);
        app->set_taskbar_progress(existing->second.hwnd,
                                  snap.progress * 100.0,
                                  row.status == L"paused", false);
        if (activate) {
            existing->second.visible = true;
            if (IsIconic(existing->second.hwnd))
                ShowWindow(existing->second.hwnd, SW_RESTORE);
            ShowWindow(existing->second.hwnd, SW_SHOW);
            ui_dialogs::detail::activate_owned_window(existing->second.hwnd);
        }
        return true;
    }
    // Emplace BEFORE showing: the progress proc captures &ProgressWindow as
    // GWLP_USERDATA, and std::map node references are stable across later
    // insertions.
    auto [inserted, ok] = app->progress_windows.try_emplace(row.id);
    ui_dialogs2::ProgressDialogInput input;
    input.task_id = std::to_string(row.id);
    input.initial = snap;
    input.callback_context = app;
    input.toggle_pause_callback = &progress_toggle_pause;
    input.cancel_callback = &progress_cancel;
    input.info_callback = &progress_info_box;
    if (!ui_dialogs2::show_progress_dialog(app->window, inserted->second,
                                           input)) {
        app->progress_windows.erase(inserted);
        return false;
    }
    app->set_taskbar_progress(inserted->second.hwnd, snap.progress * 100.0,
                              row.status == L"paused", false);
    if (minimized) {
        ShowWindow(inserted->second.hwnd, SW_HIDE);
        inserted->second.visible = false;
    } else if (activate) {
        inserted->second.visible = true;
        if (IsIconic(inserted->second.hwnd))
            ShowWindow(inserted->second.hwnd, SW_RESTORE);
        ShowWindow(inserted->second.hwnd, SW_SHOW);
        ui_dialogs::detail::activate_owned_window(inserted->second.hwnd);
    }
    return true;
}

void present_progress_window(App* app, long long task_id) {
    if (!app || !app->window || !task_id || app->shutdown) return;
    app->deferred_progress.erase(task_id);
    Store native(app->native_path);
    if (!native.valid()) return;
    Row row = native.find(task_id);
    if (row.id != task_id || row.legacy) return;
    if (native.setting("progress_view") == L"none") return;
    open_progress_window_for_job(app, native, row, true, false);
}

// Whether an enabled schedule currently allows the queue to run. Mirrors
// DownloadEngine._schedule_wants_running; a queue without an enabled schedule
// is governed only by its manual running flag.
bool schedule_active(const Store::QueueInfo& info, double now) {
    if (info.schedule.empty()) return true;
    Json schedule;
    if (!JsonParser(utf8(info.schedule)).parse(schedule) ||
        schedule.type != Json::Type::object) return true;
    const Json* enabled = schedule.get("enabled");
    if (enabled && enabled->type == Json::Type::boolean && !enabled->text.empty() &&
        enabled->text == "false") return true;
    std::string mode = schedule.string("mode");
    auto number_or = [&](const char* key, double fallback) {
        const Json* value = schedule.get(key);
        if (!value || (value->type != Json::Type::number &&
                       value->type != Json::Type::string)) return fallback;
        return std::strtod(value->text.c_str(), nullptr);
    };
    if (mode.empty() || mode == "once") {
        double start = number_or("start_at", 0);
        double stop = number_or("stop_at", 0);
        if (start && now < start) return false;
        return !stop || now <= stop;
    }
    auto minutes_of = [&](const std::string& value, int& out) {
        int hour = 0, minute = 0;
        if (std::sscanf(value.c_str(), "%d:%d", &hour, &minute) != 2) return false;
        out = hour * 60 + minute;
        return true;
    };
    int start_minutes = 0;
    if (!minutes_of(schedule.string("time"), start_minutes)) return false;
    std::time_t moment = static_cast<std::time_t>(now);
    std::tm local{};
    localtime_s(&local, &moment);
    int minutes = local.tm_hour * 60 + local.tm_min;
    int weekday = (local.tm_wday + 6) % 7;  // Monday=0, like Python tm_wday
    bool selected[7] = {true, true, true, true, true, true, true};
    const Json* days = schedule.get("days");
    if (days && days->type == Json::Type::array && !days->items.empty()) {
        for (int i = 0; i < 7; ++i) selected[i] = false;
        for (const Json& day : days->items) {
            if (day.type != Json::Type::number) continue;
            int index = int(std::strtod(day.text.c_str(), nullptr));
            if (index >= 0 && index < 7) selected[index] = true;
        }
    }
    std::string stop_text = schedule.string("stop_time");
    int stop_minutes = 0;
    if (stop_text.empty() || !minutes_of(stop_text, stop_minutes))
        return selected[weekday] && minutes >= start_minutes;
    if (stop_minutes >= start_minutes)
        return selected[weekday] && minutes >= start_minutes && minutes < stop_minutes;
    if (minutes >= start_minutes) return selected[weekday];
    return selected[(weekday + 6) % 7] && minutes < stop_minutes;
}

// Implemented next to the refresh waiting window; declared here because the
// queue scheduler must not auto-start a capture the wait is claiming.
bool refresh_wait_reserves(App* app, long long id, const Row& row);
// S6 periodic sync checks (defined next to http_fetch_text).
void process_sync_checks(App* app);

void advance_queue(App* app) {
    // Python's scheduler loop always ticks, so periodic sync rechecks are
    // independent of the queue-running gate; at most two run per tick. The
    // gate below is kept byte-identical for the startup queue invariants.
    if (!app->shutdown) process_sync_checks(app);
    if (!app->queue_running || app->shutdown) return;
    app->reap();
    Store db(app->native_path);
    // Snapshot both queues and queued ids first: start() refreshes the UI and
    // reloads app->queues, which would invalidate iteration over it. A
    // just-started worker may not have written its "downloading" status yet,
    // and a second query would then hand back the same row and stall the
    // remaining capacity.
    std::vector<Store::QueueInfo> snapshot = app->queues;
    // Schedule fire claims: plan from a job-row snapshot, commit start/stop
    // in single transactions (re-checked under the write lock), refresh the
    // snapshot, then signal workers for schedule stops. Manually started
    // queues are never stopped by a plan; schedule_active() below still
    // gates them by window.
    {
        bool startup = app->schedule_startup_pending;
        app->schedule_startup_pending = false;
        double now = epoch_seconds();
        std::time_t moment = static_cast<std::time_t>(now);
        std::tm local{};
        localtime_s(&local, &moment);
        std::vector<Row> all_rows = db.rows();
        bool changed = false;
        std::vector<long long> to_pause;
        for (const auto& info : snapshot) {
            if (info.schedule.empty()) continue;
            queue_persistence::QueueRow qrow;
            qrow.name = info.name;
            qrow.max_active = info.max_active;
            qrow.max_retries = info.max_retries;
            qrow.enabled = info.enabled;
            qrow.running = info.running;
            qrow.manual_stopped = info.manual_stopped;
            qrow.schedule_json = utf8(info.schedule);
            qrow.schedule_last_fired_key = info.schedule_last_fired_key;
            qrow.schedule_auto_running = info.schedule_auto_running;
            std::vector<queue_persistence::JobRow> jobs;
            for (const auto& r : all_rows) {
                if (r.queue != info.name) continue;
                queue_persistence::JobRow jr;
                jr.id = r.id;
                jr.identity.url = r.url;
                jr.identity.filename = r.filename;
                jr.identity.path = r.path;
                jr.queue = r.queue;
                if (r.queue_position >= 0) jr.queue_position = r.queue_position;
                jr.created_order = r.id;
                auto parsed_status =
                    queue_persistence::status_from_string(utf8(r.status));
                jr.status = parsed_status ? *parsed_status
                                           : queue_persistence::Status::queued;
                jr.next_retry_at = r.next_retry_at;
                jr.retry_count = r.retry_count;
                jr.resume_override = r.resume_override;
                jobs.push_back(std::move(jr));
            }
            auto plan = schedule_persistence::plan_schedule_fire(
                qrow, jobs, now, local, startup);
            if (plan.action == schedule_persistence::FireAction::start) {
                if (db.apply_schedule_start(info.name, plan.fire_key))
                    changed = true;
            } else if (plan.action == schedule_persistence::FireAction::stop) {
                std::vector<long long> ids;
                if (db.apply_schedule_stop(info.name, ids)) {
                    changed = true;
                    to_pause.insert(to_pause.end(), ids.begin(), ids.end());
                }
            }
        }
        if (changed) {
            app->queues = db.queues();
            snapshot = app->queues;
        }
        for (long long id : to_pause) app->pause_job(id);
        if (!to_pause.empty()) app->refresh();
    }
    // Python's request_resume allows exactly one explicitly requested file
    // through a stopped queue, without releasing its other paused members.
    // Overrides are persisted (resume_override=1); the in-memory set is kept
    // as a same-session supplement for paths that have not committed yet.
    {
        std::vector<long long> candidates = db.override_ids();
        for (long long id : app->resume_override)
            if (std::find(candidates.begin(), candidates.end(), id) == candidates.end())
                candidates.push_back(id);
        for (long long id : candidates) {
            Row row = db.find(id);
            if (row.status != L"queued" || row.id != id) {
                app->resume_override.erase(id);
                continue;
            }
            // A capture from the waiting page stays queued until the refresh
            // wait claims it (the override is kept for after the wait).
            if (refresh_wait_reserves(app, id, row)) continue;
            std::wstring name = row.queue.empty() ? L"Default" : row.queue;
            const Store::QueueInfo* queue_info = nullptr;
            for (const auto& info : snapshot)
                if (info.name == name) { queue_info = &info; break; }
            // Python records the one-job override only for a stopped queue
            // (request_resume). In a running queue the job must keep its
            // queue order instead of jumping ahead of older members, so drop
            // the override and let the normal loop below start it.
            if (!queue_info ||
                (queue_info->running && !queue_info->manual_stopped)) {
                app->resume_override.erase(id);
                db.clear_resume_override(id);
                continue;
            }
            int limit = queue_info ? queue_info->max_active
                                   : app->max_concurrent;
            if (app->active.load() < app->max_concurrent &&
                app->active_in_queue(name) < limit && app->start(id)) {
                app->resume_override.erase(id);
                db.clear_resume_override(id);
            }
        }
    }
    for (const auto& info : snapshot) {
        if (!info.enabled || info.manual_stopped || !info.running ||
            !schedule_active(info, epoch_seconds())) continue;
        for (long long id : db.queued_ids(&info.name)) {
            if (app->active.load() >= app->max_concurrent) return;
            if (app->active_in_queue(info.name) >= info.max_active) break;
            if (refresh_wait_reserves(app, id, db.find(id))) continue;
            if (app->start(id)) {
                app->resume_override.erase(id);
                db.clear_resume_override(id);
            }
        }
    }
    // A job whose queue was removed still runs under the default limit.
    for (long long id : db.queued_ids()) {
        if (app->active.load() >= app->max_concurrent) return;
        Row queued_row = db.find(id);
        if (refresh_wait_reserves(app, id, queued_row)) continue;
        std::wstring name = queued_row.queue;
        bool known = name.empty();
        for (const auto& info : snapshot)
            if (info.name == name) { known = true; break; }
        if (known) continue;
        if (app->active_in_queue(L"Default") >= snapshot.front().max_active) return;
        app->start(id);
    }
}

// Python _start_queue_named/_stop_queue_named (app/main.py:3807-3830):
// explicit per-queue operations through one Store transaction. Stop only
// signals that queue's active workers; other queues keep running.
bool start_queue_named(App* app, std::wstring name) {
    if (name.empty()) name = L"Default";
    Store db(app->native_path);
    if (!db.valid()) return false;
    bool known = false;
    for (const auto& info : db.queues())
        if (info.name == name) { known = true; break; }
    if (!known && !db.save_queue(name, app->max_concurrent, true)) return false;
    std::vector<long long> ignored;
    if (!db.apply_manual_queue_state(name, true, ignored)) return false;
    app->queue_running = true;
    app->refresh();
    advance_queue(app);
    return true;
}
bool stop_queue_named(App* app, std::wstring name) {
    if (name.empty()) name = L"Default";
    Store db(app->native_path);
    if (!db.valid()) return false;
    std::vector<long long> pause_ids;
    if (!db.apply_manual_queue_state(name, false, pause_ids)) return false;
    for (long long id : pause_ids) app->pause_job(id);
    for (auto it = app->resume_override.begin();
         it != app->resume_override.end();) {
        Row row = db.find(*it);
        if (row.id == *it && (row.queue == name ||
                              (row.queue.empty() && name == L"Default")))
            it = app->resume_override.erase(it);
        else
            ++it;
    }
    app->refresh();
    // The scheduler gate stays open while any queue is running; Stop All
    // remains the only path that closes it globally.
    app->queue_running = false;
    for (const auto& info : app->queues)
        if (info.running) { app->queue_running = true; break; }
    return true;
}
void show_queue_picker(App* app, HWND picker, bool start) {
    HMENU menu = CreatePopupMenu();
    if (!menu) return;
    std::vector<std::wstring> targets;
    {
        Store db(app->native_path);
        auto queues = db.queues();
        if (queues.empty()) queues.push_back({L"Default", app->max_concurrent, 0, true, L""});
        for (size_t i = 0; i < queues.size(); ++i) {
            const auto& info = queues[i];
            int first = start ? ID_START_QUEUE_FIRST : ID_STOP_QUEUE_FIRST;
            int last = start ? ID_START_QUEUE_LAST : ID_STOP_QUEUE_LAST;
            if (first + int(i) > last) break;
            // Python _queue_dropdown: "Main" for Default, plain names
            // otherwise; incompatible state disabled (1621-1633).
            bool available = start ? !info.running : info.running;
            std::wstring label = info.name == L"Default" ? L"Main" : info.name;
            AppendMenuW(menu, MF_STRING | (available ? 0 : MF_GRAYED),
                        first + int(i), label.c_str());
            targets.push_back(info.name);
        }
    }
    RECT rect{};
    GetWindowRect(picker, &rect);
    SetForegroundWindow(app->window);
    int cmd = TrackPopupMenu(menu, TPM_RETURNCMD | TPM_RIGHTBUTTON,
                             rect.left, rect.bottom, 0, app->window, nullptr);
    DestroyMenu(menu);
    if (!cmd) return;
    size_t index = size_t(cmd - (start ? ID_START_QUEUE_FIRST
                                      : ID_STOP_QUEUE_FIRST));
    if (index >= targets.size()) return;
    if (start) start_queue_named(app, targets[index]);
    else stop_queue_named(app, targets[index]);
}

std::wstring response_header(HINTERNET request, const wchar_t* name) {
    DWORD bytes = 0;
    WinHttpQueryHeaders(request, WINHTTP_QUERY_CUSTOM, name, nullptr,
                        &bytes, WINHTTP_NO_HEADER_INDEX);
    if (bytes < sizeof(wchar_t) || bytes > 8192) return L"";
    std::wstring value(bytes / sizeof(wchar_t), L'\0');
    if (!WinHttpQueryHeaders(request, WINHTTP_QUERY_CUSTOM, name, value.data(),
                             &bytes, WINHTTP_NO_HEADER_INDEX)) return L"";
    value.resize(wcslen(value.c_str()));
    return value;
}

std::wstring disposition_name(const std::wstring& value) {
    // RFC 5987 filename* takes precedence over filename. Never accept a
    // server-provided directory or a device name as an output path.
    std::wstring plain, extended;
    size_t pos = value.find(L';');
    while (pos != std::wstring::npos && pos < value.size()) {
        ++pos;
        while (pos < value.size() && iswspace(value[pos])) ++pos;
        size_t equals = value.find(L'=', pos);
        if (equals == std::wstring::npos) break;
        std::wstring key = folded(value.substr(pos, equals - pos));
        while (!key.empty() && iswspace(key.back())) key.pop_back();
        pos = equals + 1;
        std::wstring field;
        if (pos < value.size() && value[pos] == L'"') {
            ++pos;
            while (pos < value.size() && value[pos] != L'"') {
                if (value[pos] == L'\\' && pos + 1 < value.size()) ++pos;
                field.push_back(value[pos++]);
            }
            if (pos < value.size()) ++pos;
            pos = value.find(L';', pos);
        } else {
            size_t end = value.find(L';', pos);
            field = value.substr(pos, end == std::wstring::npos
                ? std::wstring::npos : end - pos);
            while (!field.empty() && iswspace(field.back())) field.pop_back();
            pos = end;
        }
        if (key == L"filename") plain = decode_url_name(field);
        if (key == L"filename*") {
            size_t first = field.find(L'\'');
            size_t second = first == std::wstring::npos ? first
                : field.find(L'\'', first + 1);
            if (second != std::wstring::npos) {
                std::wstring charset = folded(field.substr(0, first));
                if (charset == L"utf-8" || charset == L"utf8")
                    extended = decode_url_name(field.substr(second + 1));
            }
        }
    }
    if (extended.empty() && plain.empty()) return L"";
    return safe_download_name(extended.empty() ? plain : extended);
}

std::wstring mime_extension(std::wstring mime) {
    mime = folded(mime.substr(0, mime.find(L';')));
    while (!mime.empty() && iswspace(mime.back())) mime.pop_back();
    if (mime == L"application/pdf") return L".pdf";
    if (mime == L"application/zip" || mime == L"application/x-zip-compressed") return L".zip";
    if (mime == L"application/json") return L".json";
    if (mime == L"image/jpeg") return L".jpg";
    if (mime == L"image/png") return L".png";
    if (mime == L"image/webp") return L".webp";
    if (mime == L"audio/mpeg") return L".mp3";
    if (mime == L"video/mp4") return L".mp4";
    if (mime == L"video/webm") return L".webm";
    if (mime == L"application/vnd.apple.mpegurl" ||
        mime == L"application/x-mpegurl") return L".m3u8";
    if (mime == L"application/dash+xml") return L".mpd";
    if (mime == L"text/plain") return L".txt";
    if (mime == L"text/html") return L".html";
    return L"";
}
std::wstring signature_extension(const char* bytes, DWORD count) {
    if (count >= 5 && memcmp(bytes, "%PDF-", 5) == 0) return L".pdf";
    if (count >= 4 && memcmp(bytes, "PK\x03\x04", 4) == 0) return L".zip";
    if (count >= 4 && memcmp(bytes, "\x89PNG", 4) == 0) return L".png";
    if (count >= 3 && memcmp(bytes, "\xff\xd8\xff", 3) == 0) return L".jpg";
    if (count >= 4 && memcmp(bytes, "Rar!", 4) == 0) return L".rar";
    if (count >= 2 && memcmp(bytes, "MZ", 2) == 0) return L".exe";
    if (count >= 3 && memcmp(bytes, "ID3", 3) == 0) return L".mp3";
    if (count >= 8 && memcmp(bytes + 4, "ftyp", 4) == 0) return L".mp4";
    return L"";
}

struct LinkPreview {
    std::wstring url, source, filename, mime, error;
    long long size = 0;
    bool ok = false;
};

// Snapshot of the App settings the link probe needs. The probe worker is
// detached so closing the Add URL dialog never waits on a slow request;
// copying these strings keeps the worker from touching App afterwards.
struct LinkProbeSettings {
    std::wstring user_agent, proxy_url, proxy_bypass;
};
LinkProbeSettings link_probe_settings(const App* app) {
    LinkProbeSettings settings;
    if (!app) return settings;
    settings.user_agent = app->user_agent;
    settings.proxy_url = app->proxy_url;
    settings.proxy_bypass = app->proxy_bypass;
    return settings;
}

// Forward declaration (definition below, after the capture-probe helpers):
// the Add URL preview uses it to read the user-supplied source page's title.
bool http_fetch_text(const std::wstring& url, const std::wstring& referer,
                     const std::wstring& range, std::string& body,
                     DWORD* status_out, std::string* content_range,
                     std::string* content_type, size_t limit,
                     bool block_redirects, std::string* content_length,
                     bool proxy_configured,
                     const std::map<std::string, std::string>* extra_headers,
                     std::map<std::string, std::string>* response_headers_out,
                     bool trusted_manual = false,
                     bool drop_referer_cross_origin = false,
                     bool untrusted_origin = false);

// Best human title of a fetched page for filename resolution: the first
// <h1> (the player pages put the item title there), else <title>. Inner
// tags are stripped and the common entities decoded; anything unusable
// yields an empty string so callers fall back to the URL/server name.
std::wstring page_title_from_html(const std::string& html) {
    auto lowered = [&]() {
        std::string copy = html;
        for (char& ch : copy)
            if (ch >= 'A' && ch <= 'Z') ch = char(ch - 'A' + 'a');
        return copy;
    };
    std::string low = lowered();
    auto extract = [&](const char* tag) -> std::string {
        std::string open = std::string("<") + tag;
        size_t pos = low.find(open);
        if (pos == std::string::npos) return "";
        size_t start = low.find('>', pos);
        if (start == std::string::npos) return "";
        ++start;
        std::string close = std::string("</") + tag + ">";
        size_t end = low.find(close, start);
        if (end == std::string::npos || end - start > 512) return "";
        std::string text;
        for (size_t i = start; i < end;) {
            if (html[i] == '<') {
                size_t gt = html.find('>', i);
                if (gt == std::string::npos || gt >= end) break;
                i = gt + 1;
                continue;
            }
            if (html[i] == '&') {
                size_t semi = html.find(';', i);
                if (semi != std::string::npos && semi - i <= 10) {
                    std::string ent = low.substr(i + 1, semi - i - 1);
                    if (ent == "amp") text += '&';
                    else if (ent == "lt") text += '<';
                    else if (ent == "gt") text += '>';
                    else if (ent == "quot") text += '"';
                    else if (ent == "nbsp") text += ' ';
                    else if (ent == "#39" || ent == "apos") text += '\'';
                    else text += html.substr(i, semi - i + 1);
                    i = semi + 1;
                    continue;
                }
            }
            text += html[i++];
        }
        return text;
    };
    std::string title = extract("h1");
    if (title.empty()) title = extract("title");
    std::wstring wide_title = wide(title);
    std::wstring clean;
    bool last_space = true;
    for (wchar_t ch : wide_title) {
        if (ch == L' ' || ch == L'\t' || ch == L'\r' || ch == L'\n') {
            if (!last_space) clean += L' ';
            last_space = true;
        } else {
            clean += ch;
            last_space = false;
        }
    }
    while (!clean.empty() && clean.back() == L' ') clean.pop_back();
    if (clean.size() > 180) clean.resize(180);
    return clean;
}

// `trusted_manual` is provenance, not a guess: the only current caller is the
// Add URL dialog, whose URL and source fields are directly user-entered, so it
// passes true. Any capture-derived caller must leave it false and is then
// restricted to public destinations. Every redirect hop is re-resolved and
// re-validated by pinned_hop_fetch.
LinkPreview inspect_link(const std::wstring& url,
                         const LinkProbeSettings& settings,
                         const std::wstring& source = L"",
                         bool trusted_manual = false) {
    LinkPreview info;
    info.url = url;
    info.source = source;
    info.filename = filename_from_url(url);
    if (!valid_url(url)) return info;

    pinned_hop_fetch::Request req;
    req.url = url;
    req.trusted_manual = trusted_manual;
    req.user_agent = settings.user_agent;
    req.referer = source;
    // Bounded ranged probe: only the first 16 bytes feed signature detection.
    req.headers = {{L"Range", L"bytes=0-15"}};
    req.configure_session = [settings](HINTERNET session) {
        if (settings.proxy_url.empty()) return true;
        WINHTTP_PROXY_INFO proxy{};
        proxy.dwAccessType = WINHTTP_ACCESS_TYPE_NAMED_PROXY;
        proxy.lpszProxy = const_cast<wchar_t*>(settings.proxy_url.c_str());
        proxy.lpszProxyBypass = const_cast<wchar_t*>(
            settings.proxy_bypass.empty() ? L"" : settings.proxy_bypass.c_str());
        return WinHttpSetOption(session, WINHTTP_OPTION_PROXY, &proxy,
                                sizeof(proxy)) != FALSE;
    };
    req.proxy_route = [settings](HINTERNET session, const std::wstring& target) {
        const auto decision = download_proxy_route::select(
            session, target, WINHTTP_ACCESS_TYPE_DEFAULT_PROXY,
            settings.proxy_url,
            settings.proxy_url.empty()
                ? std::wstring_view{}
                : std::wstring_view(settings.proxy_bypass));
        return download_proxy_policy::plan(utf8(target), decision);
    };
    // Preserve the previous 4 s connect / 5 s send+receive bounds.
    req.options.timeouts = {4000, 5000, 5000};
    req.options.max_header_bytes = 64 * 1024;
    // The body is bounded by the callback below, which keeps only the
    // 16-byte signature sample and stops reading once it is full. The
    // transport cap is intentionally not the limiter: a Range-ignoring 200
    // declares the whole file and would otherwise be refused before its
    // headers could be assessed. No more than one socket chunk is ever read.
    req.options.max_body_bytes = std::numeric_limits<std::size_t>::max();

    unsigned status = 0;
    std::map<std::string, std::string> fields;
    bool accepted = false;
    req.on_headers = [&](unsigned code, const auto& headers) {
        status = code;
        fields = headers;
        if (code != 200 && code != 206) return false;
        auto encoding = headers.find("content-encoding");
        if (encoding != headers.end() &&
            pinned_probe::lower_ascii(
                pinned_probe::trim_ascii(encoding->second)) != "identity")
            return false;
        if (code == 206) {
            auto range = headers.find("content-range");
            if (range == headers.end() ||
                !http_parity::parse_content_range(
                    std::wstring_view(wide(range->second))))
                return false;
        }
        accepted = true;
        return true;
    };
    char sample[16]{};
    std::size_t sample_size = 0;
    req.on_body = [&](const char* data, std::size_t count) {
        std::size_t room = sizeof(sample) - sample_size;
        std::size_t take = count < room ? count : room;
        std::memcpy(sample + sample_size, data, take);
        sample_size += take;
        // Stop the transfer once the sample is full; nothing else is used.
        return sample_size < sizeof(sample);
    };
    auto response = pinned_hop_fetch::fetch(req);
    if (!accepted) {
        if (status) info.error = L"Server returned HTTP " + std::to_wstring(status);
        return info;
    }
    info.ok = true;
    auto get = [&](const char* name) {
        auto it = fields.find(name);
        return it == fields.end() ? std::wstring{} : wide(it->second);
    };
    info.mime = get("content-type");
    const std::wstring final_url =
        response.final_url.empty() ? url : response.final_url;
    if (status == 206) {
        auto range = http_parity::parse_content_range(
            std::wstring_view(get("content-range")));
        if (range) info.size = static_cast<long long>(range->total);
    } else {
        info.size = number(get("content-length"));
    }
    link_parity::FilenameInput names;
    names.content_disposition = utf8(get("content-disposition"));
    names.final_url = utf8(final_url);
    names.original_url = utf8(url);
    names.content_type = utf8(info.mime);
    names.first_bytes.assign(sample, sample + sample_size);
    std::wstring resolved = wide(link_parity::resolve_download_filename(names));
    // When the user supplied the source page and the server's own names are
    // opaque storage tokens, its title is the human name (the resolver
    // already lets a human server name win, so this fetch is only needed
    // when the preliminary resolution is opaque or empty).
    if ((resolved.empty() || link_parity::opaque_stem(utf8(resolved))) &&
        !source.empty() && source != url && valid_url(source)) {
        std::string page_html;
        std::wstring source_title;
        if (http_fetch_text(source, L"", L"", page_html, nullptr, nullptr,
                            nullptr, 512 * 1024, false, nullptr,
                            !settings.proxy_url.empty(), nullptr, nullptr))
            source_title = page_title_from_html(page_html);
        if (!source_title.empty())
            resolved = wide(link_parity::resolve_download_filename(names, utf8(source_title)));
    }
    if (!resolved.empty()) info.filename = safe_download_name(resolved);
    return info;
}

std::wstring filename_of_path(const std::wstring& path) {
    size_t slash = path.find_last_of(L"\\/");
    return slash == std::wstring::npos ? path : path.substr(slash + 1);
}
std::wstring folder_of_path(const std::wstring& path) {
    size_t slash = path.find_last_of(L"\\/");
    return slash == std::wstring::npos ? std::wstring{} : path.substr(0, slash);
}
bool same_filename_ci(const std::wstring& left, const std::wstring& right) {
    if (left.size() != right.size()) return false;
    for (size_t i = 0; i < left.size(); ++i)
        if (towlower(left[i]) != towlower(right[i])) return false;
    return true;
}

struct PreparationMetadata {
    bool ok = false;
    long long total = 0;
    std::wstring filename;
    std::wstring last_modified;  // raw Last-Modified for server_file_date
};

// Preparation probes with the same request identity as the transfer: captured
// headers plus matching site login are replayed ONLY while the hop stays
// same-origin with the job URL (pinned_hop_fetch re-sends base headers on
// every hop, so credentials must never be passed to it). Range is always this
// probe's own value -- captured Range/If-Range are dropped by
// droppable_header -- and an https->http downgrade is refused.
bool probe_preparation_metadata(App* app, const Row& row,
                                std::atomic<bool>& stop,
                                PreparationMetadata& out) {
    const std::wstring original = row.url;
    ProbeHopResult hop;
    if (!probe_hop_fetch(
            original,
            [app, &row](const std::wstring& current) {
                return probe_replay_headers(app, current, row.headers);
            },
            app->user_agent, app->proxy_url, app->proxy_bypass,
            row.origin == L"manual", L"bytes=0-15", 16, &stop,
            [](unsigned code,
               const std::map<std::string, std::string>& headers) {
                if (code != 200 && code != 206) return false;
                auto encoding = headers.find("content-encoding");
                if (encoding != headers.end() &&
                    pinned_probe::lower_ascii(pinned_probe::trim_ascii(
                        encoding->second)) != "identity")
                    return false;
                if (code == 206) {
                    auto range = headers.find("content-range");
                    if (range == headers.end() ||
                        !http_parity::parse_content_range(
                            std::wstring_view(wide(range->second))))
                        return false;
                }
                return true;
            },
            hop))
        return false;
    auto get = [&](const char* name) {
        auto it = hop.fields.find(name);
        return it == hop.fields.end() ? std::wstring{} : wide(it->second);
    };
    if (hop.status == 206) {
        auto range = http_parity::parse_content_range(
            std::wstring_view(get("content-range")));
        out.total = range ? static_cast<long long>(range->total) : 0;
    } else if (auto length = http_parity::parse_content_length(
                   std::wstring_view(get("content-length")))) {
        out.total = static_cast<long long>(*length);
    }
    link_parity::FilenameInput names;
    names.content_disposition = utf8(get("content-disposition"));
    names.final_url = utf8(hop.final_url);
    names.original_url = utf8(original);
    names.content_type = utf8(get("content-type"));
    names.first_bytes.assign(hop.body.begin(), hop.body.end());
    std::string preliminary = link_parity::resolve_download_filename(names);
    out.filename = safe_download_name(wide(preliminary));
    // Human title for opaque-token servers: the captured description
    // (tab title) wins, else the source page's own heading. Fetched only
    // when the server's own names did not already yield a human name.
    if (preliminary.empty() || link_parity::opaque_stem(preliminary)) {
        std::wstring title = row.description;
        if (title.empty()) {
            std::wstring source_page = row.source_url;
            if (source_page.empty() || !valid_url(source_page))
                source_page = header_value(row.headers, L"Referer");
            if (!source_page.empty() && valid_url(source_page) &&
                source_page != original && !stop) {
                std::string page_html;
                if (fetch_text_app(app, row, source_page, page_html, stop,
                                   512 * 1024))
                    title = page_title_from_html(page_html);
            }
        }
        if (!title.empty())
            out.filename = safe_download_name(wide(
                link_parity::resolve_download_filename(names, utf8(title))));
    }
    out.last_modified = get("last-modified");
    out.ok = true;
    return true;
}

// Python DownloadTask.prepare() owns the final name and total, not the Add
// dialog: a job started before its preview completed still gets the server's
// Content-Disposition/final-URL/MIME/magic name. Only an untouched row whose
// stored name is exactly the URL-derived placeholder is eligible -- an
// explicit name, a saved path, a validator, done bytes, segment checkpoints
// or an existing partial always win, so preparation cannot orphan resume
// state. A failed probe changes nothing and leaves the row recoverable.
void prepare_transfer_metadata(App* app, Row& row, Store& db,
                               std::atomic<bool>& stop) {
    if (stop || row.filename.empty()) return;
    if (row.size > 0 || row.done > 0 || !row.validator.empty()) return;
    if (!same_filename_ci(row.filename, filename_from_url(row.url))) return;
    if (!same_filename_ci(filename_of_path(row.path), row.filename)) return;
    if (!db.segments(row.id).empty()) return;
    if (GetFileAttributesW(app->partial_path(row).c_str()) !=
        INVALID_FILE_ATTRIBUTES) return;
    PreparationMetadata metadata;
    if (!probe_preparation_metadata(app, row, stop, metadata) || stop) return;
    if (!metadata.last_modified.empty() &&
        db.set_last_modified(row.id, metadata.last_modified))
        row.last_modified = metadata.last_modified;
    const std::wstring resolved = metadata.filename;
    const long long known = metadata.total > 0 ? metadata.total : 0;
    if (!resolved.empty() && !same_filename_ci(resolved, row.filename)) {
        const std::wstring folder = folder_of_path(row.path);
        // The partial name is shared across jobs when temp_dir is used; never
        // adopt a candidate whose partial already exists or belongs to
        // another job. Numbered auto variants ("name (1)") intentionally are
        // not recognised as placeholders: keeping a possible user choice is
        // safer than renaming it.
        bool partial_taken = false;
        if (!app->temp_dir.empty()) {
            const std::wstring candidate = app->temp_dir + L"\\" + resolved +
                app->work_suffix(row) + L".part";
            partial_taken =
                GetFileAttributesW(candidate.c_str()) != INVALID_FILE_ATTRIBUTES;
            for (const Row& other : db.rows()) {
                if (partial_taken) break;
                if (other.id == row.id) continue;
                partial_taken = same_filename_ci(app->partial_path(other),
                                                 candidate);
            }
        }
        if (!folder.empty() && !partial_taken) {
            const std::wstring path = unique_output(db, folder, resolved);
            if (!path.empty() &&
                db.set_prepared_identity(row.id, resolved, path, known)) {
                row.filename = resolved;
                row.path = path;
                if (known > 0) row.size = known;
                return;
            }
        }
    }
    if (known > 0 && db.set_known_size(row.id, known)) row.size = known;
}

void add_from_input(App* app, bool save_as) {
    int length = GetWindowTextLengthW(app->input);
    std::wstring url(size_t(length + 1), L'\0');
    GetWindowTextW(app->input, url.data(), length + 1);
    url.resize(length);
    if (!valid_url(url)) {
        // app/main.py:313 ("Enter a http:// or https:// URL.", title APP_NAME).
        MessageBoxW(app->window, L"Enter a http:// or https:// URL.",
                    L"MyDM", MB_ICONWARNING);
        return;
    }
    std::wstring filename = filename_from_url(url);
    Store store(app->native_path);
    std::wstring output;
    if (save_as) {
        std::vector<wchar_t> path(4096, L'\0');
        wcscpy_s(path.data(), path.size(), filename.c_str());
        OPENFILENAMEW chooser{};
        chooser.lStructSize = sizeof(chooser);
        chooser.hwndOwner = app->window;
        chooser.lpstrFilter = L"All files\0*.*\0";
        chooser.lpstrFile = path.data();
        chooser.nMaxFile = DWORD(path.size());
        chooser.lpstrInitialDir = app->folder.c_str();
        chooser.lpstrTitle = L"Save As";
        chooser.Flags = OFN_PATHMUSTEXIST | OFN_NOCHANGEDIR;
        if (!GetSaveFileNameW(&chooser)) return;
        output = path.data();
        if (GetFileAttributesW(output.c_str()) != INVALID_FILE_ATTRIBUTES ||
            GetFileAttributesW((output + L".part").c_str()) != INVALID_FILE_ATTRIBUTES ||
            store.path_in_use(output)) {
            MessageBoxW(app->window,
                L"A file or partial download already exists at this path.\n"
                L"Choose a different name to avoid overwriting your data.",
                L"MyDM", MB_ICONWARNING);
            return;
        }
    } else {
        std::wstring destination;
        if (!manual_destination(app, filename, url, 0, destination)) {
            MessageBoxW(app->window,
                (L"Could not create the download folder:\n" +
                 destination).c_str(), L"MyDM", MB_ICONERROR);
            return;
        }
        if (!resolve_manual_add_output(app->window, store, destination,
                                       filename, url, output))
            return;  // duplicate-dialog Cancel, or no free output name
    }
    if (output.empty()) return;
    Row row;
    row.origin = L"manual";
    row.url = url;
    row.threads = app->default_threads;
    row.filename = output.substr(output.find_last_of(L'\\') + 1);
    row.path = output;
    long long id = store.add(row);
    if (!id) {
        MessageBoxW(app->window, L"Could not save the download.",
                    L"MyDM", MB_ICONERROR);
        return;
    }
    SetWindowTextW(app->input, L"");
    // Queue admission instead of a bare queued flag (Python add_url uses
    // request_resume + start_requested): a stopped queue starts only this
    // file through its one-job override and keeps its other members paused.
    if (!store.request_start(id)) store.update(id, "queued", 0, 0);
    bool queue_is_running = false;
    for (const auto& info : store.queues())
        if (info.name == L"Default") queue_is_running = info.running;
    if (!queue_is_running) app->resume_override.insert(id);
    app->queue_running = true;
    advance_queue(app);
}

constexpr int ID_LINK_URL = 601, ID_LINK_NAME = 602, ID_LINK_SOURCE = 603,
              ID_LINK_PATH = 604, ID_LINK_START = 605, ID_LINK_LATER = 606,
              ID_LINK_BROWSE = 607, ID_LINK_INFO = 608, ID_LINK_CANCEL = 609,
              ID_LINK_THREADS = 610, ID_LINK_QUEUE = 611, ID_LINK_SPEED = 612;
constexpr UINT WM_LINK_PROBED = WM_APP + 25;
// Shared with the detached probe worker: the Add URL dialog may close while a
// slow request is still in flight, so the worker owns this through a
// shared_ptr instead of the window's AddLinkState.
struct AddLinkProbe {
    std::mutex mutex;
    LinkPreview result;
    unsigned long long generation = 0;  // latest launched probe
    bool abandoned = false;
};
struct AddLinkState {
    App* app;
    HWND url = nullptr, name = nullptr, source = nullptr, info = nullptr,
         threads = nullptr, queue = nullptr, speed = nullptr;
    std::wstring auto_name, requested_url, initial_url;
    std::shared_ptr<AddLinkProbe> probe = std::make_shared<AddLinkProbe>();
    unsigned long long generation = 0;
    bool working = false;
};
std::wstring edit_value(HWND edit) {
    int count = GetWindowTextLengthW(edit);
    std::wstring result(size_t(count + 1), L'\0');
    GetWindowTextW(edit, result.data(), count + 1);
    result.resize(count);
    return result;
}
// Globally unique so a late probe message can never match a recreated
// dialog's own generation counter.
unsigned long long next_probe_generation() {
    static std::atomic<unsigned long long> next{0};
    return ++next;
}
void reset_link_preview(AddLinkState* state) {
    // Python resets the label and bumps _preview_token on every URL edit
    // (app/main.py:251-255), so a late result for the old URL is discarded.
    if (!state) return;
    // Invalidate any in-flight probe: the worker re-checks probe->generation
    // under the mutex before publishing, so a stale result can neither refill
    // the label nor overwrite the name after the URL it described is gone.
    // Without this the old probe stays "working" and blocks the new one.
    const unsigned long long stale = next_probe_generation();
    {
        std::lock_guard<std::mutex> lock(state->probe->mutex);
        state->probe->generation = stale;
    }
    state->generation = stale;
    state->working = false;
    if (state->info) SetWindowTextW(state->info, L"Size: \u2014");
    // The auto-filled filename belongs to the previous URL: clear it so a
    // failed new probe cannot leave the old URL's metadata behind. A name the
    // user edited (different from auto_name) is preserved.
    if (state->name) {
        const std::wstring current = edit_value(state->name);
        if (current.empty() || current == state->auto_name) {
            SetWindowTextW(state->name, L"");
            state->auto_name.clear();
        }
    }
}
void schedule_link_probe(HWND hwnd) {
    KillTimer(hwnd, 1);
    // Python never disables Add while probing (app/main.py:248,302-303).
    SetTimer(hwnd, 1, 300, nullptr);
}
void launch_link_probe(HWND hwnd, AddLinkState* state) {
    if (state->working) return;
    std::wstring url = edit_value(state->url);
    if (!valid_url(url)) return;
    state->working = true;
    state->requested_url = url;
    std::wstring source = edit_value(state->source);
    LinkProbeSettings settings = link_probe_settings(state->app);
    auto probe = state->probe;
    unsigned long long generation = next_probe_generation();
    {
        std::lock_guard<std::mutex> lock(probe->mutex);
        probe->generation = generation;
    }
    state->generation = generation;
    // Detached on purpose: closing the dialog must never block the UI thread
    // on network I/O. The worker touches only `probe` (kept alive by the
    // shared_ptr) and its own copies.
    std::thread([probe, generation, hwnd, url, source, settings]() {
        // The Add URL dialog's URL/source fields are user-entered, so this
        // probe may reach an explicitly requested LAN address.
        LinkPreview preview = inspect_link(url, settings, source, true);
        {
            std::lock_guard<std::mutex> lock(probe->mutex);
            if (probe->abandoned || probe->generation != generation) return;
            probe->result = std::move(preview);
        }
        PostMessageW(hwnd, WM_LINK_PROBED, 0,
                     static_cast<LPARAM>(generation));
    }).detach();
}
// Implemented next to the refresh waiting window: discovers a newly added
// row (Add URL or capture) that belongs to the active wait.
void scan_refresh_candidates(App* app);

void submit_link(HWND hwnd, AddLinkState* state) {
    std::wstring url = edit_value(state->url);
    if (!valid_url(url)) {
        // app/main.py:313 ("Enter a http:// or https:// URL.", title APP_NAME).
        MessageBoxW(hwnd, L"Enter a http:// or https:// URL.", L"MyDM",
                    MB_ICONWARNING);
        return;
    }
    std::wstring name = safe_download_name(edit_value(state->name));
    if (edit_value(state->name).empty()) name = filename_from_url(url);
    Store store(state->app->native_path);
    if (!store.valid()) return;
    long long threads = number(edit_value(state->threads));
    wchar_t* speed_end = nullptr;
    std::wstring speed_text = edit_value(state->speed);
    double speed = wcstod(speed_text.c_str(), &speed_end);
    if (threads < 1 || threads > 32 || !speed_end || *speed_end ||
        !std::isfinite(speed) || speed < 0 || speed > 1048576) {
        MessageBoxW(hwnd, L"Threads must be 1–32 and speed must be a nonnegative KB/s value.",
                    L"Add URL", MB_ICONWARNING);
        return;
    }
    Row row;
    row.origin = L"manual";
    row.url = url;
    row.threads = int(threads);
    row.speed_limit = speed * 1024;
    int selected_queue = int(SendMessageW(state->queue, CB_GETCURSEL, 0, 0));
    if (selected_queue >= 0) {
        int length = int(SendMessageW(state->queue, CB_GETLBTEXTLEN, selected_queue, 0));
        if (length < 0 || length > 512) return;
        std::wstring queue_name(size_t(length + 1), L'\0');
        SendMessageW(state->queue, CB_GETLBTEXT, selected_queue,
                     reinterpret_cast<LPARAM>(queue_name.data()));
        row.queue = queue_name.c_str();
    }
    std::wstring source = edit_value(state->source);
    if (!source.empty()) {
        if (!valid_url(source)) {
            MessageBoxW(hwnd, L"The source page must be an HTTP(S) URL.",
                        L"MyDM", MB_ICONWARNING);
            return;
        }
        row.headers = L"Referer: " + source + L"\r\n";
        // Persisted as the refresh source (the Referer header above is the
        // fallback for rows that only carry headers).
        row.source_url = source;
    }
    // A completed preview already knows the exact total (Content-Range total
    // for a 206, full Content-Length for a 200). Persist it with the job; an
    // in-flight/stale preview is ignored and transfer preparation resolves it.
    {
        std::lock_guard<std::mutex> lock(state->probe->mutex);
        const LinkPreview& preview = state->probe->result;
        if (preview.ok && preview.url == url && preview.source == source &&
            preview.size > 0)
            row.size = preview.size;
    }
    // Duplicate resolution runs after the validation above (so an
    // Overwrite choice cannot delete rows before a bad field aborts the
    // add) and before persistence. The Add URL dialog itself is the
    // modal parent, so it is disabled while the prompt is up; it is
    // owned by app->window, which is the parent add_from_input passes.
    std::wstring destination;
    if (!manual_destination(state->app, name, url, row.size, destination)) {
        MessageBoxW(hwnd,
            (L"Could not create the download folder:\n" + destination).c_str(),
            L"MyDM", MB_ICONERROR);
        return;
    }
    std::wstring output;
    if (!resolve_manual_add_output(hwnd, store, destination, name,
                                    url, output))
        return;  // duplicate-dialog Cancel: no row added, dialog stays open
    row.path = output;
    row.filename = output.substr(output.find_last_of(L"\\/") + 1);
    long long id = store.add(row);
    if (!id) {
        MessageBoxW(hwnd, L"Could not save the download.", L"MyDM", MB_ICONERROR);
        return;
    }
    App* app = state->app;
    std::wstring queue_name = row.queue.empty() ? L"Default" : row.queue;
    SetWindowTextW(app->input, L"");
    DestroyWindow(hwnd);
    // Queue admission instead of an unrestricted worker launch:
    // request_start marks this job queued with a one-job resume override, so
    // a stopped queue starts only this file and keeps its other members
    // paused (same path as Resume/Redownload in the row menu).
    if (!store.request_start(id)) store.update(id, "queued", 0, 0);
    bool queue_is_running = false;
    for (const auto& info : store.queues())
        if (info.name == queue_name) queue_is_running = info.running;
    if (!queue_is_running) app->resume_override.insert(id);
    app->queue_running = true;
    advance_queue(app);
    // A manual Add URL is another row-creating path: let an active wait
    // discover it (reservation kept it from starting).
    scan_refresh_candidates(app);
    app->refresh();
}
LRESULT CALLBACK add_link_proc(HWND hwnd, UINT msg, WPARAM wparam, LPARAM lparam) {
    auto* state = reinterpret_cast<AddLinkState*>(GetWindowLongPtrW(hwnd, GWLP_USERDATA));
    if (msg == WM_NCCREATE) {
        state = static_cast<AddLinkState*>(
            reinterpret_cast<CREATESTRUCTW*>(lparam)->lpCreateParams);
        SetWindowLongPtrW(hwnd, GWLP_USERDATA, reinterpret_cast<LONG_PTR>(state));
        return DefWindowProcW(hwnd, msg, wparam, lparam);
    }
    if (!state) return DefWindowProcW(hwnd, msg, wparam, lparam);
    if (msg == WM_ERASEBKGND || msg == WM_CTLCOLOREDIT ||
        msg == WM_CTLCOLORLISTBOX || msg == WM_CTLCOLORSTATIC ||
        msg == WM_CTLCOLORBTN)
        return theme_popup_message(state->app, hwnd, msg, wparam, lparam);
    if (msg == WM_CREATE) {
        auto label = [hwnd](const wchar_t* text, int x, int y, int width) {
            CreateWindowW(L"STATIC", text, WS_CHILD | WS_VISIBLE, x, y, width, 20,
                          hwnd, nullptr, nullptr, nullptr);
        };
        auto edit = [hwnd](int id, int y) {
            return CreateWindowExW(WS_EX_CLIENTEDGE, L"EDIT", L"",
                WS_CHILD | WS_VISIBLE | WS_TABSTOP | ES_AUTOHSCROLL,
                18, y, 505, 25, hwnd, reinterpret_cast<HMENU>(id), nullptr, nullptr);
        };
        label(L"URL:", 18, 18, 160);
        state->url = edit(ID_LINK_URL, 40);
        label(L"File name (optional):", 18, 79, 260);
        state->name = edit(ID_LINK_NAME, 101);
        // Python's preview label starts as "Size: —" (app/main.py:219);
        // the probe then fills in type+size below (test-asserted format).
        state->info = CreateWindowW(L"STATIC", L"Size: —",
            WS_CHILD | WS_VISIBLE, 18, 135, 505, 25,
            hwnd, reinterpret_cast<HMENU>(ID_LINK_INFO), nullptr, nullptr);
        label(L"Captured from (source page, for link refresh):", 18, 173, 500);
        state->source = edit(ID_LINK_SOURCE, 195);
        label(L"Threads:", 18, 239, 100);
        std::wstring threads_default =
            std::to_wstring(std::max(1, state->app->default_threads));
        state->threads = CreateWindowExW(WS_EX_CLIENTEDGE, L"EDIT",
            threads_default.c_str(),
            WS_CHILD | WS_VISIBLE | WS_TABSTOP | ES_NUMBER,
            18, 260, 80, 25, hwnd, reinterpret_cast<HMENU>(ID_LINK_THREADS), nullptr, nullptr);
        label(L"Queue:", 220, 239, 100);
        state->queue = CreateWindowW(WC_COMBOBOXW, L"",
            WS_CHILD | WS_VISIBLE | WS_TABSTOP | CBS_DROPDOWNLIST | WS_VSCROLL,
            220, 260, 210, 140, hwnd, reinterpret_cast<HMENU>(ID_LINK_QUEUE), nullptr, nullptr);
        Store store(state->app->native_path);
        for (const auto& queue : store.queues())
            SendMessageW(state->queue, CB_ADDSTRING, 0,
                         reinterpret_cast<LPARAM>(queue.name.c_str()));
        SendMessageW(state->queue, CB_SETCURSEL, 0, 0);
        label(L"Speed limit (KB/s):", 18, 299, 180);
        state->speed = CreateWindowExW(WS_EX_CLIENTEDGE, L"EDIT", L"0",
            WS_CHILD | WS_VISIBLE | WS_TABSTOP | ES_AUTOHSCROLL,
            18, 320, 100, 25, hwnd, reinterpret_cast<HMENU>(ID_LINK_SPEED), nullptr, nullptr);
        CreateWindowW(L"BUTTON", L"Add",
            WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_DEFPUSHBUTTON,
            293, 365, 112, 31, hwnd, reinterpret_cast<HMENU>(ID_LINK_START), nullptr, nullptr);
        CreateWindowW(L"BUTTON", L"Cancel", WS_CHILD | WS_VISIBLE | WS_TABSTOP,
            409, 365, 114, 31, hwnd, reinterpret_cast<HMENU>(ID_LINK_CANCEL), nullptr, nullptr);
        SendMessageW(state->url, EM_LIMITTEXT, 4096, 0);
        SendMessageW(state->name, EM_LIMITTEXT, 180, 0);
        SendMessageW(state->source, EM_LIMITTEXT, 4096, 0);
        SetWindowTextW(state->url, state->initial_url.c_str());
        state->auto_name = filename_from_url(state->initial_url);
        SetWindowTextW(state->name, state->initial_url.empty() ? L"" : state->auto_name.c_str());
        if (!state->initial_url.empty()) schedule_link_probe(hwnd);
        for (int id : {ID_LINK_URL, ID_LINK_NAME, ID_LINK_SOURCE, ID_LINK_INFO,
                       ID_LINK_THREADS, ID_LINK_QUEUE, ID_LINK_SPEED,
                       ID_LINK_START, ID_LINK_CANCEL})
            if (HWND control = GetDlgItem(hwnd, id))
                SendMessageW(control, WM_SETFONT,
                             reinterpret_cast<WPARAM>(ui_font()), TRUE);
        SetFocus(state->url);
        return 0;
    }
    if (msg == WM_TIMER && wparam == 1) {
        KillTimer(hwnd, 1);
        launch_link_probe(hwnd, state);
        return 0;
    }
    if (msg == WM_KEYDOWN && wparam == VK_RETURN) {
        // Python binds <Return> on the whole dialog to Add.
        submit_link(hwnd, state);
        return 0;
    }
    if (msg == WM_LINK_PROBED) {
        if (static_cast<unsigned long long>(lparam) != state->generation)
            return 0;  // a later probe superseded this result
        state->working = false;
        LinkPreview preview;
        {
            std::lock_guard<std::mutex> lock(state->probe->mutex);
            preview = state->probe->result;
        }
        if (edit_value(state->url) != preview.url ||
            edit_value(state->source) != preview.source) {
            schedule_link_probe(hwnd);
            return 0;
        }
        if (preview.ok) {
            if (edit_value(state->name).empty() ||
                edit_value(state->name) == state->auto_name) {
                SetWindowTextW(state->name, preview.filename.c_str());
                state->auto_name = preview.filename;
            }
            // Python's preview label carries only the size
            // (app/main.py:302-303).
            std::wstring details = L"Size: " +
                (preview.size > 0 ? format_size_py(preview.size) : L"unknown");
            SetWindowTextW(state->info, details.c_str());
        } else {
            // Python shows "unknown" on a failed probe; keep the probe's
            // reason visible instead of silently leaving the old preview.
            std::wstring details = L"Size: unknown";
            if (!preview.error.empty())
                details += L" (" + preview.error + L")";
            SetWindowTextW(state->info, details.c_str());
        }
        return 0;
    }
    if (msg == WM_COMMAND) {
        switch (LOWORD(wparam)) {
            case ID_LINK_URL:
            case ID_LINK_SOURCE:
                if (HIWORD(wparam) == EN_CHANGE) {
                    reset_link_preview(state);
                    schedule_link_probe(hwnd);
                }
                return 0;
            case ID_LINK_START: submit_link(hwnd, state); return 0;
            case ID_LINK_CANCEL: DestroyWindow(hwnd); return 0;
            case IDCANCEL: DestroyWindow(hwnd); return 0;
        }
    }
    if (msg == WM_CLOSE) { DestroyWindow(hwnd); return 0; }
    if (msg == WM_NCDESTROY) {
        KillTimer(hwnd, 1);
        {
            std::lock_guard<std::mutex> lock(state->probe->mutex);
            state->probe->abandoned = true;
        }
        // The detached probe owns its shared state and copies, so closing
        // the dialog never waits for a slow request to finish.
        state->app->add_dialog_window = nullptr;
        delete state;
        SetWindowLongPtrW(hwnd, GWLP_USERDATA, 0);
    }
    return DefWindowProcW(hwnd, msg, wparam, lparam);
}
void open_add_link(App* app) {
    if (app->add_dialog_window && IsWindow(app->add_dialog_window)) {
        SetForegroundWindow(app->add_dialog_window);
        return;
    }
    WNDCLASSW klass{};
    klass.lpfnWndProc = add_link_proc;
    klass.hInstance = GetModuleHandleW(nullptr);
    klass.hCursor = LoadCursorW(nullptr, IDC_ARROW);
    klass.hbrBackground = reinterpret_cast<HBRUSH>(COLOR_WINDOW + 1);
    klass.lpszClassName = L"MyDMNativeAddLink";
    RegisterClassW(&klass);
    auto* state = new AddLinkState{};
    state->app = app;
    state->initial_url = edit_value(app->input);
    RECT owner{};
    GetWindowRect(app->window, &owner);
    HWND dialog = CreateWindowExW(WS_EX_DLGMODALFRAME, klass.lpszClassName,
        L"Add URL",
        WS_OVERLAPPED | WS_CAPTION | WS_SYSMENU,
        owner.left + px_for(app->window, 65), owner.top + px_for(app->window, 75),
        px_for(app->window, 556), px_for(app->window, 452),
        app->window, nullptr, klass.hInstance, state);
    if (!dialog) { delete state; return; }
    app->add_dialog_window = dialog;
    dialog_layout::fit(dialog, app->window, 541, 414, 96);
    theme_popup(dialog, app->dark_theme);
    ShowWindow(dialog, SW_SHOW);
    SetForegroundWindow(dialog);
}

bool pipe_read(HANDLE input, void* data, DWORD length) {
    auto* bytes = static_cast<char*>(data);
    while (length) {
        DWORD received = 0;
        if (!ReadFile(input, bytes, length, &received, nullptr) || !received) return false;
        bytes += received;
        length -= received;
    }
    return true;
}
bool pipe_write(HANDLE output, const void* data, DWORD length) {
    auto* bytes = static_cast<const char*>(data);
    while (length) {
        DWORD sent = 0;
        if (!WriteFile(output, bytes, length, &sent, nullptr) || !sent) return false;
        bytes += sent;
        length -= sent;
    }
    return true;
}
bool ip_is_private_text(const std::wstring& host) {
    // IPv4 dotted quad?
    unsigned a = 0, b = 0, c = 0, d = 0;
    wchar_t extra = 0;
    if (std::swscanf(host.c_str(), L"%u.%u.%u.%u%lc", &a, &b, &c, &d, &extra) == 4 &&
        a <= 255 && b <= 255 && c <= 255 && d <= 255) {
        if (a == 0 || a == 127 || b == 254 && a == 169) return true;
        if (a == 10) return true;
        if (a == 172 && b >= 16 && b <= 31) return true;
        if (a == 192 && b == 168) return true;
        if (a == 100 && b >= 64 && b <= 127) return true;
        if (a >= 224) return true;  // multicast/reserved
        return false;
    }
    // IPv6 literal via sockaddr conversion.
    in6_addr addr{};
    std::string narrow = utf8(host);
    if (inet_pton(AF_INET6, narrow.c_str(), &addr) == 1) {
        const unsigned char* p = addr.s6_addr;
        bool loopback = p[15] == 1;
        for (int i = 0; i < 15; ++i) loopback = loopback && p[i] == 0;
        if (loopback) return true;
        bool unspecified = true;
        for (int i = 0; i < 16; ++i) unspecified = unspecified && p[i] == 0;
        if (unspecified) return true;
        if ((p[0] & 0xfe) == 0xfc) return true;              // unique-local
        if (p[0] == 0xfe && (p[1] & 0xc0) == 0x80) return true;  // link-local
        if (p[0] == 0xff) return true;                      // multicast
    }
    return false;
}

// Mirrors app/capture.py is_public_url: probes refuse loopback/private hosts.
// MYDM_NATIVE_ALLOW_PRIVATE_HOSTS=1 is a local test hook only.
bool is_public_url_native(const std::wstring& url) {
    if (allow_private_validation_skip()) return true;
    if (!valid_url(url)) return false;
    std::wstring host = url_host(url);
    if (host.empty()) return false;
    URL_COMPONENTS parsed{};
    parsed.dwStructSize = sizeof(parsed);
    parsed.dwHostNameLength = DWORD(-1);
    parsed.dwUrlPathLength = DWORD(-1);
    parsed.dwExtraInfoLength = DWORD(-1);
    if (!WinHttpCrackUrl(url.c_str(), DWORD(url.size()), 0, &parsed)) return false;
    std::string service = std::to_string(parsed.nPort);
    static bool started = [] {
        WSADATA data{};
        return WSAStartup(MAKEWORD(2, 2), &data) == 0;
    }();
    if (!started) return false;
    addrinfo hints{};
    hints.ai_socktype = SOCK_STREAM;
    addrinfo* results = nullptr;
    if (getaddrinfo(utf8(host).c_str(), service.c_str(), &hints, &results) != 0)
        return false;
    std::vector<std::string> addresses;
    for (addrinfo* item = results; item; item = item->ai_next) {
        char buffer[128]{};
        if (item->ai_family == AF_INET) {
            auto* addr = reinterpret_cast<sockaddr_in*>(item->ai_addr);
            if (inet_ntop(AF_INET, &addr->sin_addr, buffer, sizeof(buffer)))
                addresses.emplace_back(buffer);
        } else if (item->ai_family == AF_INET6) {
            auto* addr = reinterpret_cast<sockaddr_in6*>(item->ai_addr);
            if (inet_ntop(AF_INET6, &addr->sin6_addr, buffer, sizeof(buffer)))
                addresses.emplace_back(buffer);
        }
    }
    if (results) freeaddrinfo(results);
    // Pure policy (capture_parity.h): rejects userinfo, localhost/alternate
    // numeric hosts, empty/mixed/non-public DNS results, and IP literals
    // absent from the resolved set. This validates the checked answers; it
    // does not by itself pin the WinHTTP connection (see PARITY_GATE.md).
    return capture_parity::is_public_target(utf8(url), addresses);
}

std::wstring resolve_url(const std::wstring& base, const std::wstring& rel) {
    if (rel.starts_with(L"http://") || rel.starts_with(L"https://")) return rel;
    URL_COMPONENTS parsed{};
    parsed.dwStructSize = sizeof(parsed);
    parsed.dwHostNameLength = DWORD(-1);
    parsed.dwUrlPathLength = DWORD(-1);
    parsed.dwExtraInfoLength = DWORD(-1);
    if (!WinHttpCrackUrl(base.c_str(), DWORD(base.size()), 0, &parsed)) return rel;
    std::wstring base_query;
    if (parsed.dwExtraInfoLength > 0) {
        std::wstring extra(parsed.lpszExtraInfo, parsed.dwExtraInfoLength);
        if (!extra.empty() && extra.front() == L'?')
            base_query = extra.substr(0, extra.find(L'#'));
    }
    std::wstring scheme = base.substr(0, base.find(L':'));
    std::wstring host(parsed.lpszHostName, parsed.dwHostNameLength);
    std::wstring authority = host;
    bool default_port = (scheme == L"http" && parsed.nPort == 80) ||
                        (scheme == L"https" && parsed.nPort == 443);
    if (!default_port) authority += L":" + std::to_wstring(parsed.nPort);
    if (rel.starts_with(L"/")) {
        std::wstring out = scheme + L"://" + authority + rel;
        // D4: same-origin child with no query of its own inherits the
        // manifest query.
        if (!base_query.empty() && rel.find(L'?') == std::wstring::npos)
            out += base_query;
        return out;
    }
    std::wstring path = parsed.dwUrlPathLength
        ? std::wstring(parsed.lpszUrlPath, parsed.dwUrlPathLength) : L"/";
    size_t slash = path.find_last_of(L'/');
    std::wstring dir = slash == std::wstring::npos ? L"/" : path.substr(0, slash + 1);
    std::wstring joined = dir + rel;
    // Resolve "." and ".." segments textually.
    std::vector<std::wstring> parts;
    size_t pos = 0;
    while (pos <= joined.size()) {
        size_t end = joined.find(L'/', pos);
        std::wstring part = joined.substr(pos, end == std::wstring::npos
            ? std::wstring::npos : end - pos);
        if (part == L"..") { if (!parts.empty()) parts.pop_back(); }
        else if (!part.empty() && part != L".") parts.push_back(part);
        if (end == std::wstring::npos) break;
        pos = end + 1;
    }
    std::wstring result = scheme + L"://" + authority + L"/";
    for (size_t i = 0; i < parts.size(); ++i) {
        if (i) result += L"/";
        result += parts[i];
    }
    if (!base_query.empty() && result.find(L'?') == std::wstring::npos)
        result += base_query;
    return result;
}

// Resolve every address for a URL host (canonical text via inet_ntop).
std::vector<std::string> resolve_host_addresses(const std::wstring& url) {
    std::vector<std::string> addresses;
    std::wstring host = url_host(url);
    if (host.empty()) return addresses;
    URL_COMPONENTS parsed{};
    parsed.dwStructSize = sizeof(parsed);
    parsed.dwHostNameLength = DWORD(-1);
    parsed.dwUrlPathLength = DWORD(-1);
    parsed.dwExtraInfoLength = DWORD(-1);
    if (!WinHttpCrackUrl(url.c_str(), DWORD(url.size()), 0, &parsed)) return addresses;
    static bool started = [] {
        WSADATA data{};
        return WSAStartup(MAKEWORD(2, 2), &data) == 0;
    }();
    if (!started) return addresses;
    addrinfo hints{};
    hints.ai_socktype = SOCK_STREAM;
    addrinfo* results = nullptr;
    if (getaddrinfo(utf8(host).c_str(), std::to_string(parsed.nPort).c_str(),
                    &hints, &results) != 0)
        return addresses;
    for (addrinfo* item = results; item; item = item->ai_next) {
        char buffer[128]{};
        if (item->ai_family == AF_INET) {
            auto* addr = reinterpret_cast<sockaddr_in*>(item->ai_addr);
            if (inet_ntop(AF_INET, &addr->sin_addr, buffer, sizeof(buffer)))
                addresses.emplace_back(buffer);
        } else if (item->ai_family == AF_INET6) {
            auto* addr = reinterpret_cast<sockaddr_in6*>(item->ai_addr);
            if (inet_ntop(AF_INET6, &addr->sin6_addr, buffer, sizeof(buffer)))
                addresses.emplace_back(buffer);
        }
    }
    if (results) freeaddrinfo(results);
    return addresses;
}

// One bounded pinned GET for the capture-triggered probe paths
// (probe_size / streamSizes / the probe action -- http_fetch_text has no
// other callers). The whole answer set for the host is resolved ONCE per
// hop (resolve_host_addresses), validated with capture_parity
// (plan_connect -> validate_public_target rejects empty/mixed/non-public
// answers), and the connection is dialed to a validated IP literal with
// the original hostname as TLS SNI + Host authority via pinned_probe
// (pinned_get_plan). Redirect hops are manual: each Location is
// absolutized, re-resolved, re-validated (validate_redirect_target,
// including the https->http downgrade rule), and re-pinned on the next
// iteration using that same validated answer set -- never re-resolved
// between validation and dialing. Certificate failures
// (pinned_probe cert_* outcomes) fail closed: this function returns false
// and never falls back to an unpinned/ignore-errors transport.
//
// Proxied plans are REFUSED explicitly: pinned_probe is direct-only by
// construction, so when the caller reports a configured proxy
// (proxy_configured, from native_settings.proxy_url) this capture-probe
// path returns false instead of dialing direct-around-the-proxy or
// silently using WinHTTP. Check the static system route per hop as well:
// an empty app setting alone does not attest a direct route.
//
// MYDM_NATIVE_ALLOW_PRIVATE_HOSTS=1 (local test hook only) skips the
// public-answer validation so 127.0.0.1 fixtures keep working; the dial
// is still pinned to the resolved loopback literal with the original
// authority. The `block_redirects` parameter is retained for call-site
// compatibility; validated manual following replaces both modes.
bool http_fetch_text(const std::wstring& url, const std::wstring& referer,
                      const std::wstring& range, std::string& body,
                      DWORD* status_out = nullptr, std::string* content_range = nullptr,
                      std::string* content_type = nullptr,
                      size_t limit = 512 * 1024,
                      bool block_redirects = false,
                      std::string* content_length = nullptr,
                      bool proxy_configured = false,
                      const std::map<std::string, std::string>* extra_headers = nullptr,
                      std::map<std::string, std::string>* response_headers_out = nullptr,
                      bool trusted_manual,
                      bool drop_referer_cross_origin,
                      bool untrusted_origin) {
    (void)block_redirects;  // validated manual following replaces both modes
    if (proxy_configured) return false;  // proxied plan: refuse pinned path
    // Private hosts are permitted only for an explicitly manual job or the
    // compile-time fixture hook. The hook never overrides browser-captured or
    // unknown provenance (untrusted_origin): those are validated public-only.
    const bool allow_private =
        trusted_manual ||
        (allow_private_validation_skip() && !untrusted_origin);
    std::wstring current = url;
    std::wstring current_referer = referer;
    std::vector<std::string> hop_addresses;  // validated answer for `current`
    for (size_t hop = 0; hop <= capture_parity::kMaxRedirectHops; ++hop) {
        HttpHandle session{WinHttpOpen(L"MyDM Native Preview/0.1",
            WINHTTP_ACCESS_TYPE_DEFAULT_PROXY, WINHTTP_NO_PROXY_NAME,
            WINHTTP_NO_PROXY_BYPASS, 0)};
        if (!session.h || !download_proxy_policy::permits_direct_only(
                utf8(current), download_proxy_route::select(
                    session.h, current, WINHTTP_ACCESS_TYPE_DEFAULT_PROXY)))
            return false;
        URL_COMPONENTS parsed{};
        parsed.dwStructSize = sizeof(parsed);
        parsed.dwHostNameLength = DWORD(-1);
        parsed.dwUrlPathLength = DWORD(-1);
        parsed.dwExtraInfoLength = DWORD(-1);
        if (!WinHttpCrackUrl(current.c_str(), DWORD(current.size()), 0, &parsed))
            return false;
        std::wstring host_w(parsed.lpszHostName, parsed.dwHostNameLength);
        std::wstring path_w = parsed.dwUrlPathLength
            ? std::wstring(parsed.lpszUrlPath, parsed.dwUrlPathLength) : L"/";
        if (parsed.dwExtraInfoLength)
            path_w.append(parsed.lpszExtraInfo, parsed.dwExtraInfoLength);
        const bool https = parsed.nScheme == INTERNET_SCHEME_HTTPS;
        const unsigned port = parsed.nPort;
        const std::string host = utf8(host_w);
        const std::string path = utf8(path_w);
        if (hop_addresses.empty()) {
            hop_addresses = resolve_host_addresses(current);
            if (hop_addresses.empty()) return false;
        }
        // Validate EVERY resolved address and build the connect plan. The
        // public path goes through capture_parity::plan_connect (which
        // rejects any non-public answer in the set); the private test hook
        // skips that policy but still pins to hop_addresses.front().
        capture_parity::ConnectPlan plan;
        bool have_plan = false;
        if (!allow_private) {
            have_plan = capture_parity::plan_connect(
                utf8(current), hop_addresses,
                capture_parity::direct_proxy_dns_decision(), plan);
            if (!have_plan || !plan.valid()) return false;
        }
        std::map<std::string, std::string> headers;
        headers["User-Agent"] = "Mozilla/5.0";
        headers["Accept-Encoding"] = "identity";
        if (!current_referer.empty())
            headers["Referer"] = utf8(current_referer);
        if (!range.empty())
            headers["Range"] = utf8(range);
        // Conditional sync-check headers (If-None-Match / If-Modified-Since).
        if (extra_headers)
            for (const auto& [name, value] : *extra_headers)
                headers[name] = value;
        pinned_probe::Options options;
        options.direct_only_attested = true;
        options.use_proxy = false;
        options.timeouts = pinned_probe::Timeouts{3000, 3000, 3000};
        options.max_header_bytes = 64 * 1024;
        options.max_body_bytes = limit;
        pinned_probe::Result res;
        if (have_plan) {
            res = pinned_probe::pinned_get_plan(plan, path, headers, options);
        } else {
            std::string authority = host.find(':') != std::string::npos
                ? "[" + host + "]:" + std::to_string(port)
                : host + ":" + std::to_string(port);
            if (https)
                res = pinned_probe::pinned_https_get(
                    hop_addresses.front(), host, authority, port, path,
                    headers, options);
            else
                res = pinned_probe::pinned_http_get(
                    hop_addresses.front(), authority, port, path, headers,
                    options);
        }
        // Certificate failures fail closed (distinct pinned_probe cert_*
        // outcomes): never retry, never fall back to WinHTTP.
        if (res.outcome == pinned_probe::Outcome::cert_expired ||
            res.outcome == pinned_probe::Outcome::cert_wrong_name ||
            res.outcome == pinned_probe::Outcome::cert_untrusted ||
            res.outcome == pinned_probe::Outcome::cert_revoked ||
            res.outcome == pinned_probe::Outcome::cert_invalid)
            return false;
        const bool too_large =
            res.outcome == pinned_probe::Outcome::response_too_large;
        if (!res.ok() && !too_large) return false;
        const unsigned status = res.http_status;
        if (status_out) *status_out = status;
        const bool is_redirect = status == 301 || status == 302 ||
                                 status == 303 || status == 307 ||
                                 status == 308;
        if (is_redirect) {
            auto location_it = res.headers.find("location");
            if (location_it == res.headers.end() || location_it->second.empty() ||
                hop >= capture_parity::kMaxRedirectHops)
                return false;
            auto resolved = capture_parity::resolve_redirect_target(
                utf8(current), location_it->second);
            if (!resolved.ok) return false;
            std::wstring target = wide(resolved.url);
            std::vector<std::string> target_addresses =
                resolve_host_addresses(target);
            if (target_addresses.empty()) return false;
            if (!allow_private) {
                auto verdict = capture_parity::validate_redirect_target(
                    utf8(current), utf8(target), target_addresses, hop);
                if (!verdict.allowed) return false;
            }
            if (!capture_parity::same_origin(utf8(current), utf8(target))) {
                if (drop_referer_cross_origin) {
                    // Anonymous probes (the extension host probe) send no
                    // captured page identity to a different origin.
                    current_referer.clear();
                } else {
                    // Captured replay: never leak the page URL cross-origin,
                    // but keep the origin (what a browser sends cross-origin):
                    // hotlink-protected CDNs reject a request with no
                    // Referer at all.
                    current_referer = wide(capture_parity::cross_origin_detail::
                        origin_only(utf8(current_referer)));
                }
            }
            current = target;
            hop_addresses = std::move(target_addresses);  // pin next hop to this answer
            continue;
        }
        if (content_range) {
            auto it = res.headers.find("content-range");
            *content_range = it == res.headers.end() ? std::string() : it->second;
        }
        if (content_type) {
            auto it = res.headers.find("content-type");
            *content_type = it == res.headers.end() ? std::string() : it->second;
        }
        if (content_length) {
            auto it = res.headers.find("content-length");
            *content_length = it == res.headers.end() ? std::string() : it->second;
        }
        if (response_headers_out) *response_headers_out = res.headers;
        body = res.body;  // truncated at `limit` when too_large, as before
        return true;
    }
    return false;
}


// A media-looking probe answered with an HTML/JSON/plain-text error body is a
// soft error page (expired signed link, login stub): its tiny Content-Length
// is not the media file's size and must not be shown or persisted as one.
bool probe_document_type(const std::string& content_type) {
    const std::string t = capture_parity::lower(capture_parity::trim(content_type));
    return t.rfind("text/html", 0) == 0 || t.rfind("application/xhtml", 0) == 0 ||
           t.rfind("application/json", 0) == 0 || t.rfind("text/plain", 0) == 0 ||
           t.rfind("application/xml", 0) == 0;
}

long long probe_size(const std::wstring& url, const std::wstring& referer,
                     bool proxy_configured = false,
                     bool anonymous_cross_origin = false) {
    // The extension's probeSizes action supplies the page it was discovered
    // on. A same-origin Referer is what the browser itself sent for the media
    // request and may be replayed; an anonymous probe never carries page
    // identity to another origin, including across redirect hops.
    std::wstring initial_referer = referer;
    if (anonymous_cross_origin &&
        !capture_parity::same_origin(utf8(url), utf8(referer)))
        initial_referer.clear();
    std::string body, range_header, length_header, content_type;
    DWORD status = 0;
    if (!http_fetch_text(url, initial_referer, L"bytes=0-0", body, &status,
                         &range_header, &content_type, 4096, true, &length_header,
                         proxy_configured, nullptr, nullptr, false,
                         anonymous_cross_origin)) return 0;
    if (probe_document_type(content_type)) return 0;
    return capture_parity::probe_response_size(status, range_header, length_header);
}

// File Info size probe (Python FileInfoDialog._probe_size): the captured
// request identity (Referer/Cookie carried in row.headers plus the matching
// site-login Basic value) is replayed only while the hop stays same-origin.
// Range 0-0 is this probe's own -- captured Range/If-Range/Host/framing
// headers never reach the request -- and a configured proxy follows the same
// route as a transfer: download_pinned_hop supports a named proxy, while an
// unsupported route refuses instead of falling back to a direct anonymous
// fetch.
long long probe_size_authenticated(
        const std::wstring& original, const ProbeReplay& replay,
        const std::wstring& user_agent, const std::wstring& proxy_url,
        const std::wstring& proxy_bypass, bool trusted_manual) {
    ProbeHopResult hop;
    if (!probe_hop_fetch(
            original, [replay](const std::wstring&) { return replay; },
            user_agent, proxy_url, proxy_bypass, trusted_manual,
            L"bytes=0-0", 1, nullptr,
            [](unsigned code, const std::map<std::string, std::string>&) {
                return code == 200 || code == 206;
            },
            hop))
        return 0;
    auto get = [&](const char* name) {
        auto it = hop.fields.find(name);
        return it == hop.fields.end() ? std::string() : it->second;
    };
    if (probe_document_type(get("content-type"))) return 0;
    return capture_parity::probe_response_size(
        hop.status, get("content-range"), get("content-length"));
}

// S6 one sync recheck. Pinned HTTP GET with Range 0-0 and the stored
// conditional validators; the decision is pure (sync_parity.h) and the
// outcome is committed in one transaction. Callers pass everything in
// (database path and settings), so no test ever opens the live app state.
struct SyncCheckSettings {
    std::wstring native_path, proxy_url, proxy_bypass;
    HWND notify = nullptr;
    bool ignore_last_modified = false;
};
enum class SyncCheckResult { none, rescheduled, changed };
SyncCheckResult run_sync_check(const SyncCheckSettings& settings, long long id) {
    Store db(settings.native_path);
    if (!db.valid()) return SyncCheckResult::none;
    Store::SyncJob job = db.sync_job(id);
    if (!job.valid || !db.queue_is_sync(job.queue)) return SyncCheckResult::none;
    const double now = epoch_seconds();
    // Due gate: also checked by the scheduler query, repeated here so a
    // second process cannot re-check a job whose next_check was just set.
    if (job.next_check > now) return SyncCheckResult::none;
    const int interval = db.queue_sync_interval(job.queue);
    std::map<std::string, std::string> extra;
    if (!job.etag.empty()) extra["If-None-Match"] = job.etag;
    // S8: ignore_last_modified suppresses the date conditional; ETag and
    // size checks still decide a change (Python downloader.py:534-537).
    if (!settings.ignore_last_modified && !job.last_modified.empty())
        extra["If-Modified-Since"] = job.last_modified;
    std::string body, content_range, content_length;
    DWORD status = 0;
    std::map<std::string, std::string> response_headers;
    const bool transport_ok = http_fetch_text(
        job.url, L"", L"bytes=0-0", body, &status, &content_range, nullptr,
        64 * 1024, false, &content_length, !settings.proxy_url.empty(),
        &extra, &response_headers, job.origin == L"manual", false,
        job.origin != L"manual");
    sync_parity::HttpResponse response;
    response.transport_ok = transport_ok;
    response.status = status;
    auto header = [&](const char* name) {
        auto it = response_headers.find(name);
        return it == response_headers.end() ? std::string() : it->second;
    };
    response.etag = header("etag");
    response.last_modified = header("last-modified");
    if (!content_range.empty())
        response.total_size = sync_parity::parse_content_range_total(content_range);
    else if (!content_length.empty())
        response.total_size = std::strtoll(content_length.c_str(), nullptr, 10);
    response.total_known = response.total_size > 0;
    sync_parity::PriorSyncState prior;
    prior.validators = {job.etag, job.last_modified};
    prior.total_size = job.size;
    prior.ignore_last_modified = settings.ignore_last_modified;
    auto decision = sync_parity::decide_sync_check(prior, response, now, interval);
    if (decision.backup) {
        // Python _reset_sync_task: dated copy of the final file; the original
        // is never deleted (a failed copy still resets the row).
        DWORD attributes = job.path.empty() ? INVALID_FILE_ATTRIBUTES :
            GetFileAttributesW(job.path.c_str());
        if (attributes != INVALID_FILE_ATTRIBUTES &&
            !(attributes & FILE_ATTRIBUTE_DIRECTORY)) {
            std::time_t moment = static_cast<std::time_t>(now);
            std::tm local{};
            localtime_s(&local, &moment);
            std::wstring backup = sync_parity::backup_path(job.path, local);
            if (!backup.empty())
                CopyFileW(job.path.c_str(), backup.c_str(), FALSE);
        }
    }
    if (!db.apply_sync_decision(id, decision, now))
        return SyncCheckResult::none;
    if (decision.action == sync_parity::CheckAction::changed) {
        if (settings.notify) PostMessageW(settings.notify, WM_UPDATED, 0, 0);
        return SyncCheckResult::changed;
    }
    return SyncCheckResult::rescheduled;
}

// Scheduler hook (Python _process_sync_checks): claim at most two due sync
// members per tick and run each on its own detached worker. The shared
// in-progress set guarantees one check per job at a time.
void process_sync_checks(App* app) {
    if (!app || app->shutdown) return;
    auto state = app->sync_state;
    Store db(app->native_path);
    if (!db.valid()) return;
    const std::vector<long long> due = db.sync_due_ids(epoch_seconds(), 2);
    if (due.empty()) return;
    SyncCheckSettings settings;
    settings.native_path = app->native_path;
    settings.proxy_url = app->proxy_url;
    settings.proxy_bypass = app->proxy_bypass;
    settings.notify = app->window;
    settings.ignore_last_modified = app->ignore_last_modified;
    for (long long id : due) {
        {
            std::lock_guard<std::mutex> lock(state->mutex);
            if (!state->in_progress.insert(id).second) continue;
        }
        std::thread([settings, id, state]() {
            run_sync_check(settings, id);
            std::lock_guard<std::mutex> lock(state->mutex);
            state->in_progress.erase(id);
        }).detach();
    }
}

double json_number(const Json& object, const char* key) {
    const Json* value = object.get(key);
    if (!value) return 0;
    if (value->type == Json::Type::number || value->type == Json::Type::string)
        return std::strtod(value->text.c_str(), nullptr);
    return 0;
}
std::string json_scalar(const Json& object, const char* key) {
    const Json* value = object.get(key);
    if (!value) return "";
    return (value->type == Json::Type::number || value->type == Json::Type::string)
        ? value->text : "";
}

struct Capture {
    // `url` is the durable pre-redirect URL; `final_url` is a signed-link hint
    // kept only as metadata (never the sole persisted job URL).
    std::wstring url, final_url, filename, headers, referer, tab_url;
    // Origin-leg replay block (durable URL), separate from `headers` (final leg).
    std::wstring origin_headers;
    // Facts surfaced for the File Info prompt (Task 4): captured source page,
    // description (explicit payload description, else tab title), category,
    // and the reported file size.
    std::wstring source_url, description, category;
    std::string cookies, origin_cookies, capture_id, method, mime_type;
    long long file_size = 0;
    bool has_file_size = false, observed = false, manual = false;
    bool has_manifest = false;
    std::map<std::string, std::string> request_headers;
};

// Persisted File Info prompt settings (capture_prompt_service.h): the four
// native_settings keys, Python defaults when absent.
capture_prompt_service::CapturePromptSettingsModel load_prompt_settings(
        Store& store) {
    std::map<std::string, std::string> values;
    for (const char* key :
         {capture_prompt_service::kShowFileInfoKey,
          capture_prompt_service::kShowQueuePanelKey,
          capture_prompt_service::kRememberCategoryKey,
          capture_prompt_service::kCategoryPathsKey})
        values[key] = utf8(store.setting(key));
    return capture_prompt_service::decode_settings(values);
}

bool save_prompt_settings(Store& store,
                          const capture_prompt_service::CapturePromptSettingsModel& model) {
    bool ok = true;
    for (const auto& entry : capture_prompt_service::encode_settings(model))
        ok = store.set_setting(entry.first.c_str(), wide(entry.second)) && ok;
    return ok;
}

// Python "<setting>".split() whitespace tokenization as a JSON string array
// (app/ipc.py _sync_payload); blocked lists first replace "," with " ".
std::string setting_tokens_json(const std::wstring& value, bool commas) {
    std::string text = utf8(value);
    if (commas)
        for (char& ch : text) if (ch == ',') ch = ' ';
    std::string out = "[";
    bool first = true;
    size_t pos = 0;
    while (pos < text.size()) {
        while (pos < text.size() &&
               std::isspace(static_cast<unsigned char>(text[pos]))) ++pos;
        size_t end = pos;
        while (end < text.size() &&
               !std::isspace(static_cast<unsigned char>(text[end]))) ++end;
        if (end > pos) {
            if (!first) out += ",";
            first = false;
            out += json_quote(text.substr(pos, end - pos));
        }
        pos = end;
    }
    return out + "]";
}

ui_parity::CaptureForPrompt make_capture_for_prompt(const Capture& capture) {
    ui_parity::CaptureForPrompt prompt;
    prompt.url = utf8(capture.url);
    prompt.filename = utf8(capture.filename);
    prompt.source_url = utf8(capture.source_url.empty()
        ? capture.referer : capture.source_url);
    prompt.referer = utf8(capture.referer);
    prompt.description = utf8(capture.description);
    prompt.tab_title = utf8(capture.description);
    prompt.category = utf8(capture.category);
    prompt.queue = "Default";
    prompt.mime_type = capture.mime_type;
    prompt.has_file_size = capture.has_file_size;
    prompt.file_size = capture.file_size;
    prompt.observed = capture.observed;
    prompt.manual = capture.manual;
    prompt.has_manifest = capture.has_manifest;
    prompt.request_headers = capture.request_headers;
    prompt.has_dedicated_cookies = !capture.cookies.empty();
    prompt.policy_allowed = true;
    return prompt;
}

// Mirrors app/capture.py normalize_capture for the subset the preview engine
// can execute. Unknown fields are ignored and credentials stay in `cookies`.
std::string normalize_capture(const Json& source, Capture& out,
                               bool allow_manifest = false,
                               bool require_capture_id = true) {
    const Json* nested = source.get("data");
    const Json& fields = nested && nested->type == Json::Type::object ? *nested : source;
    std::string requested_method = fields.string("method");
    for (char& ch : requested_method)
        ch = char(std::toupper(static_cast<unsigned char>(ch)));
    if (!requested_method.empty() && requested_method != "GET" &&
        requested_method != "HEAD" && requested_method != "POST")
        return "unsupported method";
    std::string raw_id = fields.string("captureId");
    if (raw_id.empty()) raw_id = fields.string("capture_id");
    if ((require_capture_id && raw_id.empty()) || raw_id.size() > 128)
        return "invalid capture id";
    capture_parity::Capture captured;
    std::string error;
    if (!capture_parity::normalize_capture(source, captured, error))
        return error;
    out.url = wide(captured.url);
    if (!valid_url(out.url)) return "invalid HTTP URL";
    out.final_url = wide(captured.final_url);
    out.capture_id = captured.capture_id;
    out.method = captured.method;
    out.cookies = captured.cookies;
    out.referer = wide(captured.referer);
    out.source_url = wide(captured.source_url);
    out.tab_url = wide(captured.tab_url);
    out.mime_type = captured.mime_type;
    out.file_size = captured.file_size;
    out.has_file_size = captured.has_file_size;
    out.observed = captured.observed;
    out.manual = captured.manual;
    out.has_manifest = !captured.manifest_body.empty();
    out.request_headers = captured.request_headers;
    {
        std::string explicit_description = fields.string("description");
        out.description = wide(!explicit_description.empty()
            ? explicit_description : captured.tab_title);
    }
    out.category = wide(fields.string("category"));
    out.headers = wide(capture_parity::replay_headers(
        captured.request_headers, captured.referer, captured.cookies));
    out.origin_cookies = captured.origin_cookies;
    {
        // Origin-leg block: its own Referer (the captured page), no cookie here
        // (kept separately so it is only ever sent to the durable origin).
        std::string origin_referer;
        auto referer = captured.origin_request_headers.find("referer");
        if (referer != captured.origin_request_headers.end())
            origin_referer = referer->second;
        out.origin_headers = wide(capture_parity::replay_headers(
            captured.origin_request_headers, origin_referer, ""));
    }
    if (!captured.filename.empty() && wide(captured.filename).empty())
        return "invalid file name";
    if (!captured.filename.empty()) {
        // User-chosen names are never re-derived.
        out.filename = safe_download_name(wide(captured.filename));
    } else {
        // Same precedence as Add URL / preparation: CD, original URL, file=
        // query, page title + MIME, then the existing fallbacks.
        link_parity::FilenameInput names;
        names.original_url = captured.url;
        names.final_url = captured.final_url;
        names.content_type = captured.mime_type;
        // The server's own name (Content-Disposition) outranks URL guesses.
        auto disposition = captured.response_headers.find("content-disposition");
        if (disposition != captured.response_headers.end())
            names.content_disposition = disposition->second;
        out.filename = safe_download_name(wide(
            link_parity::resolve_download_filename(names, captured.tab_title)));
    }
    std::string mime = capture_parity::lower(captured.mime_type);
    std::wstring path_part = out.url.substr(0, out.url.find_first_of(L"?#"));
    for (auto& ch : path_part) ch = towlower(ch);
    std::string manifest = captured.manifest_body;
    if (!allow_manifest &&
        (!manifest.empty() || mime.find("mpegurl") != std::string::npos ||
         mime.find("dash+xml") != std::string::npos ||
         path_part.ends_with(L".m3u8") || path_part.ends_with(L".mpd")))
        return "stream manifests are not supported";
    return "";
}

// Persist one validated capture before acknowledging it. Dedup by capture id.
// awaiting_file_info=true commits a paused 'awaiting' placeholder row
// (prompt_kind='file_info', description/source_url/category/created_at from
// `info` when given) BEFORE the host ack -- the GUI polls the DB for such
// rows and shows the File Info dialog on the UI thread; the ack never blocks
// on a dialog and an unanswered placeholder simply stays awaiting.
std::string enqueue_capture(Store& store, const Capture& capture,
                            const std::wstring& profile, std::string& task_id,
                            std::string& filename,
                            bool awaiting_file_info = false,
                            const capture_prompt_service::JobInfoFields* info = nullptr) {
    std::wstring root = profile + L"\\Downloads";
    std::wstring saved = store.setting("download_dir");
    DWORD attributes = saved.empty() ? INVALID_FILE_ATTRIBUTES :
        GetFileAttributesW(saved.c_str());
    if (attributes != INVALID_FILE_ATTRIBUTES && (attributes & FILE_ATTRIBUTE_DIRECTORY))
        root = saved;
    CreateDirectoryW(root.c_str(), nullptr);
    long long id = store.find_capture(capture.capture_id, capture.url);
    if (!id) {
        Row row;
        row.url = capture.url;
        row.headers = capture.headers;
        // Capture metadata survives into the awaiting/queued row: the File
        // Info dialog reads the reported size back from the database, and
        // the job starts with the persisted default thread count instead of
        // the struct fallback.
        if (capture.has_file_size && capture.file_size > 0)
            row.size = capture.file_size;
        row.threads = store.default_threads();
        if (info) {
            row.description = wide(info->description);
            row.source_url = wide(info->source_url);
            row.category = wide(info->category);
            row.created_at = info->created_at;
        } else {
            row.description = capture.description;
            // Capture.tab_url is the page the user was on; it is the best
            // page key for a later Refresh Address match.
            row.source_url = !capture.tab_url.empty()
                ? capture.tab_url
                : (capture.source_url.empty()
                       ? capture.referer : capture.source_url);
            row.category = capture.category;
        }
        // Same destination policy as a manual add: the category folder under
        // the download root (containment-checked, created) is where both the
        // placeholder and the eventual file live.
        const std::wstring capture_name = capture.filename.empty()
            ? filename_from_url(capture.url) : capture.filename;
        std::wstring folder;
        if (!category_destination(store, root, capture_name, row.category,
                                  capture.url, row.size, folder))
            return "could not create the download folder";
        row.path = automatic_output(store, folder, capture_name, capture.url);
        if (row.path.empty()) return "no free output name";
        row.filename = row.path.substr(row.path.find_last_of(L'\\') + 1);
        row.prompt_kind = awaiting_file_info ? L"file_info" : L"";
        id = store.add_capture(row, capture.capture_id,
                               awaiting_file_info ? L"awaiting" : L"queued");
        // A signed/final URL is only a hint: persist it as job metadata, never
        // as the job URL (row.url above stays the durable pre-redirect URL so
        // Resume/Refresh re-resolves a fresh link).
        if (id && !capture.final_url.empty()) {
            store.set_setting(
                capture_parity::signed_hint_key(id).c_str(), capture.final_url);
            // The hint is only usable for a bounded time; never persist
            // cookies or credentials with it.
            store.set_setting(
                capture_parity::signed_hint_time_key(id).c_str(),
                std::to_wstring(static_cast<long long>(epoch_seconds())));
        }
        // Origin-leg evidence is bound to the durable URL, not the hint.
        if (id && !capture.origin_headers.empty())
            store.set_setting(capture_parity::origin_headers_key(id).c_str(),
                              capture.origin_headers);
        if (id && !capture.origin_cookies.empty())
            store.set_setting(capture_parity::origin_cookies_key(id).c_str(),
                              wide(capture.origin_cookies));
    }
    if (!id) return "could not persist capture";
    Row saved_row = store.find(id);
    if (saved_row.id != id) return "could not read saved capture";
    task_id = std::to_string(id);
    filename = utf8(saved_row.filename);
    HWND window = FindWindowW(L"MyDMNativePreview", nullptr);
    if (window) PostMessageW(window, WM_UPDATED, 0, 0);
    return "";
}

// One manifest predicate for the enqueue/media routing decision. The durable
// (originalUrl) and signed (url/finalUrl) URLs are both inspected because the
// .m3u8/.mpd suffix can live on either leg of a redirect.
bool capture_looks_like_manifest(const Json& source) {
    std::wstring url = wide(source.string("url"));
    if (url.empty()) url = wide(source.string("finalUrl"));
    std::wstring original = wide(source.string("originalUrl"));
    if (original.empty()) original = wide(source.string("original_url"));
    auto manifest_path = [](const std::wstring& value) {
        std::wstring path = value.substr(0, value.find_first_of(L"?#"));
        return ends_with_ci(path, L".m3u8") || ends_with_ci(path, L".mpd");
    };
    std::string mime = capture_parity::lower(source.string("mimeType"));
    return manifest_path(url) || manifest_path(original) ||
           !source.string("manifestBody").empty() ||
           mime.find("mpegurl") != std::string::npos ||
           mime.find("dash+xml") != std::string::npos;
}

// A manifest-looking capture must be enqueued through the media path: a plain
// enqueue rejects manifests and loses the job entirely.
std::string enqueue_manifest_capture(Store& store, const std::wstring& profile,
                                     const Json& source, std::string& task,
                                     std::string& filename) {
    Capture capture;
    std::string error = normalize_capture(source, capture, true);
    if (!error.empty()) return error;
    if (!ends_with_ci(capture.filename, L".m3u8") &&
        !ends_with_ci(capture.filename, L".mpd")) {
        std::wstring path = capture.url.substr(0, capture.url.find_first_of(L"?#"));
        // The sniffed body is authoritative over the URL suffix.
        bool dash = capture_parity::manifest_body_kind(
                        source.string("manifestBody")) ==
                    capture_parity::ManifestBodyKind::dash;
        capture.filename += (dash || ends_with_ci(path, L".mpd")) ? L".mpd" : L".m3u8";
    }
    return enqueue_capture(store, capture, profile, task, filename);
}

std::string native_message(const Json& request, const std::wstring& db_path,
                           const std::wstring& profile) {
    const Json* message_id = request.get("id");
    std::string message_id_json = "null";
    if (message_id) {
        if (message_id->type == Json::Type::number) message_id_json = message_id->text;
        if (message_id->type == Json::Type::string)
            message_id_json = json_quote(message_id->text);
    }
    std::string prefix = "{\"id\":" + message_id_json + ",";
    auto fail = [&](const std::string& error) {
        return prefix + "\"ok\":false,\"error\":" + json_quote(error) + "}";
    };
    std::string action = request.string("action");
    if (action == "ping") return prefix + "\"ok\":true,\"name\":\"MyDM Native Preview\"}";

    Store store(db_path);
    if (!store.valid()) return fail("cannot open native database");
    if (action == "sync") {
        // Capture enablement is deliberately independent of the File Info
        // prompt: app/ipc.py _sync_payload advertises the host as enabled
        // while it runs, and turning File Info off must not silently disable
        // captures. `capture_enabled` (default on) is the dedicated switch;
        // the allowed/blocked lists are the stored settings tokenized exactly
        // like app/ipc.py. This host is still opt-in only and never replaces
        // the installed native host.
        return prefix + "\"ok\":true,\"enabled\":" +
            std::string(store.setting("capture_enabled") != L"0" ? "true" : "false") +
            ",\"allowed_extensions\":" +
            setting_tokens_json(store.setting("allowed_extensions"), false) +
            ",\"blocked_sites\":" +
            setting_tokens_json(store.setting("blocked_sites"), true) +
            ",\"blocked_urls\":" +
            setting_tokens_json(store.setting("blocked_urls"), true) +
            // Config-driven classification (extension/classify.js). Empty
            // arrays keep the built-in defaults, matching an older app.
            ",\"media_exts\":" + setting_tokens_json(store.setting("media_exts"), true) +
            ",\"segment_exts\":" + setting_tokens_json(store.setting("segment_exts"), true) +
            ",\"manifest_exts\":" + setting_tokens_json(store.setting("manifest_exts"), true) +
            ",\"manifest_types\":" + setting_tokens_json(store.setting("manifest_types"), true) +
            ",\"media_types\":" + setting_tokens_json(store.setting("media_types"), true) +
            ",\"url_patterns\":" + setting_tokens_json(store.setting("url_patterns"), true) +
            ",\"noise_paths\":" + setting_tokens_json(store.setting("noise_paths"), true) +
            ",\"appVersion\":\"1.0.2 Beta preview\",\"policyVersion\":1}";
    }
    if (action == "status" || action == "config") {
        int queued = 0, active = 0, done = 0;
        for (const Row& row : store.rows()) {
            if (row.status == L"queued") ++queued;
            else if (row.status == L"downloading") ++active;
            else if (row.status == L"completed") ++done;
        }
        std::wstring folder = store.setting("download_dir");
        if (folder.empty()) folder = profile + L"\\Downloads";
        return prefix + "\"ok\":true,\"queued\":" + std::to_string(queued) +
            ",\"active\":" + std::to_string(active) +
            ",\"completed\":" + std::to_string(done) +
            ",\"download_dir\":" + json_quote(utf8(folder)) +
            ",\"max_concurrent\":" +
            std::to_string(std::max(1LL, std::min(8LL,
                number(store.setting("max_concurrent"))))) + "}";
    }
    if (action == "globalSpeed") {
        double rate = json_number(request, "rate");
        if (rate < 0 || rate > 1024.0 * 1024 * 1024) return fail("invalid rate");
        store.set_setting("speed_limiter_on", rate > 0 ? L"1" : L"0");
        store.set_setting("global_speed", std::to_wstring(static_cast<long long>(rate)));
        return prefix + "\"ok\":true}";
    }
    if (action == "queues") {
        std::wstring name = wide(request.string("name"));
        if (name.empty() || name.size() > 80) return fail("invalid queue name");
        int limit = int(json_number(request, "limit"));
        if (limit <= 0) limit = 3;
        bool has_retries = request.get("max_retries") != nullptr;
        int retries = int(json_number(request, "max_retries"));
        bool running = false; // configuring a new queue must not start jobs
        for (const auto& existing : store.queues())
            if (existing.name == name) running = existing.running;
        bool saved = has_retries
            ? store.save_queue(name, limit, running, retries)
            : store.save_queue(name, limit, running);
        if (!saved) return fail("could not save queue");
        std::string schedule = request.string("schedule");
        if (!schedule.empty()) {
            Json parsed;
            if (!JsonParser(schedule).parse(parsed) ||
                parsed.type != Json::Type::object) return fail("invalid schedule");
            if (!store.set_queue_schedule(name, wide(schedule)))
                return fail("could not save schedule");
        }
        return prefix + "\"ok\":true,\"queues\":[" + json_quote(utf8(name)) + "]}";
    }
    if (action == "control") {
        std::string target = json_scalar(request, "taskId");
        if (target.empty()) target = json_scalar(request, "id");
        long long id = std::strtoll(target.c_str(), nullptr, 10);
        std::string control = request.string("command");
        if (control.empty()) control = request.string("controlAction");
        Row row = store.find(id);
        if (!id || row.id != id) return fail("unknown job");
        if (control == "speed") {
            double rate = json_number(request, "rate");
            if (!store.set_speed_limit(id, std::max(0.0, rate))) return fail("could not set rate");
            return prefix + "\"ok\":true}";
        }
        if (control == "refresh_url") {
            std::wstring url = wide(request.string("url"));
            if (!valid_url(url)) return fail("invalid URL");
            if (!store.update_url(id, url, wide(request.string("headers")),
                                  Store::UrlSource::browser))
                return fail("could not refresh URL");
            return prefix + "\"ok\":true}";
        }
        if (control == "pause") {
            store.update(id, "paused", row.done, row.size);
            return prefix + "\"ok\":true}";
        }
        if (control == "remove")
            return prefix + (store.remove(id) ? "\"ok\":true}" : "\"ok\":false}");
        return fail("control not supported by preview");
    }

    if (action == "media") {
        const Json* data = request.get("data");
        if (data && data->type != Json::Type::object) return fail("invalid capture body");
        const Json& source = data && data->type == Json::Type::object ? *data : request;
        if (!capture_looks_like_manifest(source))
            return fail("media action requires a manifest URL");
        std::string task, filename;
        std::string error = enqueue_manifest_capture(store, profile, source,
                                                     task, filename);
        if (!error.empty()) return fail(error);
        return prefix + "\"ok\":true,\"taskId\":" + json_quote(task) +
            ",\"filename\":" + json_quote(filename) + "}";
    }
    if (action == "probe") {
        const Json* urls = request.get("urls");
        std::wstring referer = wide(request.string("referer"));
        const Json* evidence = request.get("evidence");
        const std::wstring proxy_url = store.setting("proxy_url");
        const std::wstring proxy_bypass = store.setting("proxy_bypass");
        struct ProbeJob {
            std::string raw;
            std::wstring url;
            ProbeReplay replay;
            bool authenticated = false;
        };
        std::vector<ProbeJob> jobs;
        if (urls && urls->type == Json::Type::array) {
            for (const Json& item : urls->items) {
                // Bound matches the worker's 100-URL request cap; probes run
                // with a small worker pool below instead of one at a time.
                if (jobs.size() >= 100) break;
                if (item.type != Json::Type::string) continue;
                ProbeJob job;
                job.raw = item.text;
                job.url = wide(item.text);
                if (!is_public_url_native(job.url)) continue;
                // Replay the browser's observed headers/cookies when the
                // extension supplied evidence for this URL. Only browser-sent,
                // safe request headers are accepted; framing/hop-by-hop and
                // captured Range are dropped, Cookie comes from the dedicated
                // field only, and probe_hop_fetch still strips cross-origin
                // credentials on redirects.
                if (evidence && evidence->type == Json::Type::object) {
                    const Json* entry = evidence->get(item.text.c_str());
                    if (entry && entry->type == Json::Type::object) {
                        std::map<std::string, bool> seen_names;
                        const Json* headers = entry->get("headers");
                        if (headers && headers->type == Json::Type::object) {
                            for (const auto& field : headers->fields) {
                                if (field.second.type != Json::Type::string) continue;
                                std::wstring name = wide(field.first);
                                std::wstring value = wide(field.second.text);
                                const std::wstring lower =
                                    download_redirect::detail::ascii_lower(name);
                                if (lower == L"cookie" || lower == L"accept-encoding" ||
                                    lower == L"range" || lower == L"if-range")
                                    continue;
                                if (download_redirect::detail::droppable_header(name) ||
                                    !download_redirect::detail::header_token_ok(name, value))
                                    continue;
                                const std::string key = utf8(lower);
                                if (seen_names.count(key)) continue;
                                seen_names[key] = true;
                                job.replay.emplace_back(name, value);
                            }
                        }
                        const std::string cookies = entry->string("cookies");
                        if (!cookies.empty()) {
                            const std::wstring cookie_name = L"Cookie";
                            const std::wstring cookie_value = wide(cookies);
                            if (download_redirect::detail::header_token_ok(
                                    cookie_name, cookie_value))
                                job.replay.emplace_back(cookie_name, cookie_value);
                        }
                    }
                }
                if (!job.replay.empty()) {
                    bool has_agent = false;
                    for (const auto& [name, unused] : job.replay) {
                        (void)unused;
                        if (download_redirect::detail::ascii_lower(name) == L"user-agent")
                            has_agent = true;
                    }
                    if (!has_agent)
                        job.replay.emplace_back(L"User-Agent", L"Mozilla/5.0");
                    job.authenticated = true;
                }
                jobs.push_back(std::move(job));
            }
        }
        std::vector<long long> sizes(jobs.size(), 0);
        std::atomic<std::size_t> next_job{0};
        const std::size_t worker_count =
            jobs.empty() ? 0 : (std::min<std::size_t>(6, jobs.size()));
        std::vector<std::thread> workers;
        workers.reserve(worker_count);
        for (std::size_t w = 0; w < worker_count; ++w) {
            workers.emplace_back([&]() {
                for (;;) {
                    const std::size_t i = next_job.fetch_add(1);
                    if (i >= jobs.size()) break;
                    const ProbeJob& job = jobs[i];
                    if (job.authenticated) {
                        sizes[i] = probe_size_authenticated(
                            job.url, job.replay, L"", proxy_url, proxy_bypass, false);
                    } else {
                        sizes[i] = probe_size(job.url, referer, !proxy_url.empty(), true);
                    }
                }
            });
        }
        for (std::thread& worker : workers) worker.join();
        std::string result = prefix + "\"ok\":true,\"sizes\":{";
        bool first = true;
        for (std::size_t i = 0; i < jobs.size(); ++i) {
            if (!first) result += ",";
            first = false;
            result += json_quote(jobs[i].raw) + ":" + std::to_string(sizes[i]);
        }
        return result + "}}";
    }
    if (action == "fileInfo") {
        std::wstring url = wide(request.string("url"));
        if (url.empty()) url = wide(request.string("finalUrl"));
        if (!valid_url(url)) return fail("invalid HTTP URL");
        std::string capture_id = request.string("captureId");
        if (capture_id.empty()) capture_id = request.string("capture_id");
        if (!capture_id.empty()) {
            long long existing = store.find_capture(capture_id, url);
            if (existing)
                return prefix + "\"ok\":true,\"id\":" +
                    json_quote(std::to_string(existing)) +
                    ",\"accepted_for_display\":false,\"download_persisted\":true}";
        }
        // Persist-before-ack (capture_prompt_service.h): normalize the full
        // capture (extension fileInfo payloads carry no captureId, hence
        // require_capture_id=false), decide prompt vs bypass from the
        // persisted show_file_info setting, and commit the placeholder row
        // BEFORE acking. The ack never blocks on a dialog: an awaiting row
        // is shown by the GUI's DB poll; if no GUI ever answers it simply
        // stays awaiting (never auto-started, never silently deleted).
        const Json* data = request.get("data");
        const Json& source =
            data && data->type == Json::Type::object ? *data : request;
        Capture capture;
        std::string error = normalize_capture(source, capture, true, false);
        if (!error.empty()) return fail(error);
        auto prompt_settings = load_prompt_settings(store);
        ui_parity::CapturePromptDecision decision =
            ui_parity::decide_capture_prompt(
                make_capture_for_prompt(capture),
                capture_prompt_service::to_ui_parity_settings(
                    prompt_settings, utf8(profile + L"\\Downloads"), true),
                ui_parity::CaptureChannel::file_info);
        if (decision.action == ui_parity::CapturePromptAction::auto_reject)
            return fail(decision.reason ==
                        ui_parity::CaptureRejectReason::unsupported_manifest
                ? "stream manifests are not supported" : "invalid capture");
        std::string task, filename;
        if (decision.prompt_required()) {
            auto acceptance = ui_parity::apply_capture_prompt_choice(
                decision, ui_parity::CapturePromptChoice::start,
                decision.fields);
            auto info = capture_prompt_service::job_info_from_acceptance(
                acceptance, static_cast<long long>(epoch_seconds()));
            error = enqueue_capture(store, capture, profile, task, filename,
                                    true, &info);
            if (!error.empty()) return fail(error);
            return prefix + "\"ok\":true,\"id\":" + json_quote(task) +
                ",\"accepted_for_display\":true,\"download_persisted\":true,"
                "\"prompt_required\":true,\"filename\":" +
                json_quote(filename) + "}";
        }
        // show_file_info off: Python bypass auto-starts this one download.
        error = enqueue_capture(store, capture, profile, task, filename);
        if (!error.empty()) return fail(error);
        return prefix + "\"ok\":true,\"id\":" + json_quote(task) +
            ",\"accepted_for_display\":false,\"download_persisted\":true,"
            "\"filename\":" + json_quote(filename) + "}";
    }
    if (action == "streamSizes") {
        std::wstring url = wide(request.string("url"));
        if (!is_public_url_native(url))
            return prefix + "\"ok\":false,\"error\":\"private host blocked\","
                "\"items\":[]}";
        std::string text;
        DWORD status = 0;
        if (!http_fetch_text(url, L"", L"", text, &status, nullptr, nullptr,
                             512 * 1024, true, nullptr,
                             !store.setting("proxy_url").empty()) || status != 200)
            return prefix + "\"ok\":false,\"error\":\"could not fetch manifest\","
                "\"items\":[]}";
        std::string result = prefix + "\"ok\":true,\"items\":[";
        bool first = true;
        auto emit = [&](const std::wstring& item_url, const std::string& label,
                        long long size, const char* kind) {
            if (!first) result += ",";
            first = false;
            result += "{\"url\":" + json_quote(utf8(item_url)) +
                      ",\"label\":" + json_quote(label) +
                      ",\"size\":" + std::to_string(size) +
                      ",\"kind\":" + json_quote(kind) + "}";
        };
        auto attr = [](const std::string& line, const std::string& key) {
            size_t pos = line.find(key + "=");
            if (pos == std::string::npos) return std::string();
            pos += key.size() + 1;
            if (pos < line.size() && line[pos] == '"') {
                size_t end = line.find('"', pos + 1);
                return line.substr(pos + 1, end == std::string::npos
                    ? std::string::npos : end - pos - 1);
            }
            size_t end = line.find_first_of(",\r\n", pos);
            return line.substr(pos, end == std::string::npos
                ? std::string::npos : end - pos);
        };
        size_t mpd_pos = text.find("<MPD");
        bool is_mpd = (mpd_pos != std::string::npos && mpd_pos < 500) ||
                      utf8(url).find(".mpd") != std::string::npos;
        if (is_mpd) {
            double duration = 0;
            size_t pos = 0;
            while ((pos = text.find("duration=\"PT", pos)) != std::string::npos) {
                duration += std::strtod(text.c_str() + pos + 12, nullptr);
                pos += 12;
            }
            pos = 0;
            while ((pos = text.find("<Representation", pos)) != std::string::npos) {
                size_t close = text.find(">", pos);
                std::string head = text.substr(pos, close == std::string::npos
                    ? std::string::npos : close - pos);
                long long bandwidth = std::strtoll(attr(head, "bandwidth").c_str(),
                                                   nullptr, 10);
                std::string height = attr(head, "height");
                size_t base_pos = text.find("<BaseURL>", close);
                size_t base_end = base_pos == std::string::npos
                    ? std::string::npos : text.find("</BaseURL>", base_pos);
                if (bandwidth > 0 && base_pos != std::string::npos &&
                    base_end != std::string::npos) {
                    std::string base = text.substr(base_pos + 9, base_end - base_pos - 9);
                    std::wstring resolved = resolve_url(url, wide(base));
                    std::string label = height.empty()
                        ? std::to_string(bandwidth / 1000) + "k" : height + "p";
                    long long size = duration > 0
                        ? static_cast<long long>(bandwidth / 8.0 * duration) : 0;
                    emit(resolved, label, size, duration > 0 ? "PEAK" : "UNKNOWN");
                }
                pos = close == std::string::npos ? text.size() : close + 1;
            }
            return result + "]}";
        }
        // HLS: collect variants, then measure the first media playlist.
        struct Variant { long long bandwidth = 0; bool average = false;
                         std::string label; std::wstring url; };
        std::vector<Variant> variants;
        std::vector<std::string> lines;
        size_t line_pos = 0;
        while (line_pos < text.size()) {
            size_t end = text.find('\n', line_pos);
            std::string line = text.substr(line_pos, end == std::string::npos
                ? std::string::npos : end - line_pos);
            if (!line.empty() && line.back() == '\r') line.pop_back();
            lines.push_back(line);
            line_pos = end == std::string::npos ? text.size() : end + 1;
        }
        for (size_t i = 0; i < lines.size(); ++i) {
            if (!lines[i].starts_with("#EXT-X-STREAM-INF:")) continue;
            Variant variant;
            std::string average = attr(lines[i], "AVERAGE-BANDWIDTH");
            std::string peak = attr(lines[i], "BANDWIDTH");
            variant.average = !average.empty();
            variant.bandwidth = std::strtoll(
                (variant.average ? average : peak).c_str(), nullptr, 10);
            std::string resolution = attr(lines[i], "RESOLUTION");
            size_t x = resolution.find('x');
            variant.label = x == std::string::npos || x + 1 >= resolution.size()
                ? std::to_string(variant.bandwidth / 1000) + "k"
                : resolution.substr(x + 1) + "p";
            for (size_t j = i + 1; j < lines.size(); ++j) {
                if (lines[j].empty() || lines[j].starts_with("#")) continue;
                variant.url = resolve_url(url, wide(lines[j]));
                break;
            }
            if (!variant.url.empty()) variants.push_back(std::move(variant));
        }
        double duration = 0;
        long long exact = 0;
        std::wstring probe_url = variants.empty() ? url : variants.front().url;
        std::string media_text;
        DWORD media_status = 0;
        if (is_public_url_native(probe_url) &&
            http_fetch_text(probe_url, L"", L"", media_text, &media_status,
                            nullptr, nullptr, 512 * 1024, true, nullptr,
                            !store.setting("proxy_url").empty()) &&
            media_status == 200) {
            size_t pos = 0;
            while ((pos = media_text.find("#EXTINF:", pos)) != std::string::npos) {
                duration += std::strtod(media_text.c_str() + pos + 8, nullptr);
                pos += 8;
            }
            pos = 0;
            while ((pos = media_text.find("#EXT-X-BYTERANGE:", pos)) != std::string::npos) {
                exact += std::strtoll(media_text.c_str() + pos + 17, nullptr, 10);
                pos += 17;
            }
        }
        if (variants.empty()) {
            emit(url, "media", exact, exact ? "EXACT" : "UNKNOWN");
        } else {
            for (const Variant& variant : variants) {
                long long size = 0;
                const char* kind = "UNKNOWN";
                if (exact && variants.size() == 1) { size = exact; kind = "EXACT"; }
                else if (variant.bandwidth && duration > 0) {
                    size = static_cast<long long>(variant.bandwidth / 8.0 * duration);
                    kind = variant.average ? "AVERAGE" : "PEAK";
                }
                emit(variant.url, variant.label, size, kind);
            }
        }
        return result + "]}";
    }
    if (action == "batch") {
        const Json* items = request.get("items");
        if (!items || items->type != Json::Type::array) return fail("invalid items");
        std::string result = prefix + "\"ok\":true,\"items\":[";
        bool first = true;
        for (const Json& item : items->items) {
            if (result.size() > 200 * 1024) break;
            if (item.type != Json::Type::object) continue;
            std::string task, filename;
            std::string batch_error = capture_looks_like_manifest(item)
                ? enqueue_manifest_capture(store, profile, item, task, filename)
                : [&] {
                    Capture capture;
                    std::string error = normalize_capture(item, capture);
                    if (error.empty())
                        error = enqueue_capture(store, capture, profile,
                                                task, filename);
                    return error;
                }();
            if (!batch_error.empty()) continue;
            if (!first) result += ",";
            first = false;
            result += "{\"id\":" + json_quote(task) + ",\"filename\":" +
                      json_quote(filename) + "}";
        }
        return result + "]}";
    }
    if (action != "enqueue") return fail("action not supported by preview");
    const Json* data = request.get("data");
    if (data && data->type != Json::Type::object) return fail("invalid capture body");
    const Json& source = data && data->type == Json::Type::object ? *data : request;
    std::string task, filename;
    std::string error = capture_looks_like_manifest(source)
        ? enqueue_manifest_capture(store, profile, source, task, filename)
        : [&] {
            Capture capture;
            std::string result = normalize_capture(source, capture);
            if (result.empty())
                result = enqueue_capture(store, capture, profile, task, filename);
            return result;
        }();
    if (!error.empty()) return fail(error);
    return prefix + "\"ok\":true,\"taskId\":" + json_quote(task) +
        ",\"filename\":" + json_quote(filename) + "}";
}
int native_host() {
    HANDLE input = GetStdHandle(STD_INPUT_HANDLE);
    HANDLE output = GetStdHandle(STD_OUTPUT_HANDLE);
    if (!input || input == INVALID_HANDLE_VALUE ||
        !output || output == INVALID_HANDLE_VALUE) return 1;
    std::wstring local = env(L"LOCALAPPDATA"), profile = env(L"USERPROFILE");
    if (local.empty() || profile.empty()) return 1;
    CreateDirectoryW((local + L"\\MyDM").c_str(), nullptr);
    std::wstring db_path = local + L"\\MyDM\\native-preview.sqlite3";
    while (true) {
        DWORD length = 0;
        if (!pipe_read(input, &length, sizeof(length))) return 0;
        if (length == 0 || length > 256 * 1024) return 2;
        std::string body(length, '\0');
        if (!pipe_read(input, body.data(), length)) return 2;
        Json request;
        std::string answer = JsonParser(body).parse(request) &&
                             request.type == Json::Type::object
            ? native_message(request, db_path, profile)
            : "{\"id\":null,\"ok\":false,\"error\":\"invalid JSON\"}";
        DWORD response_length = DWORD(answer.size());
        if (!pipe_write(output, &response_length, sizeof(response_length)) ||
            !pipe_write(output, answer.data(), response_length)) return 3;
    }
}

WNDPROC url_edit_proc_old = nullptr;
LRESULT CALLBACK url_edit_proc(HWND hwnd, UINT msg, WPARAM wparam, LPARAM lparam) {
    // Enter in the URL box starts the download, matching the main app.
    if (msg == WM_CHAR && wparam == L'\r') {
        PostMessageW(GetParent(hwnd), WM_COMMAND, ID_ADD, 0);
        return 0;
    }
    return CallWindowProcW(url_edit_proc_old, hwnd, msg, wparam, lparam);
}

struct PromptState {
    std::wstring value;
    std::wstring caption = L"Speed limit total (KB/s, 0 = unlimited):";
    std::wstring title = L"Speed Limiter";
    HWND edit = nullptr;
    bool accepted = false;
    bool password = false;
};

LRESULT CALLBACK prompt_proc(HWND hwnd, UINT msg, WPARAM wparam, LPARAM lparam) {
    auto* state = reinterpret_cast<PromptState*>(
        GetWindowLongPtrW(hwnd, GWLP_USERDATA));
    if (msg == WM_CREATE) {
        state = reinterpret_cast<PromptState*>(
            reinterpret_cast<CREATESTRUCTW*>(lparam)->lpCreateParams);
        SetWindowLongPtrW(hwnd, GWLP_USERDATA, reinterpret_cast<LONG_PTR>(state));
        HFONT font = ui_font(false, dpi_for_window(hwnd));
        HWND label = CreateWindowW(L"STATIC", state->caption.c_str(),
            WS_CHILD | WS_VISIBLE, 12, 12, 306, 20,
            hwnd, nullptr, nullptr, nullptr);
        state->edit = CreateWindowExW(WS_EX_CLIENTEDGE, L"EDIT", state->value.c_str(),
            WS_CHILD | WS_VISIBLE | WS_TABSTOP | (state->password ? ES_PASSWORD : 0),
            12, 38, 306, 24,
            hwnd, reinterpret_cast<HMENU>(ID_PROMPT_EDIT), nullptr, nullptr);
        HWND ok = CreateWindowW(L"BUTTON", L"OK", WS_CHILD | WS_VISIBLE | WS_TABSTOP,
            12, 72, 84, 26, hwnd, reinterpret_cast<HMENU>(ID_PROMPT_OK), nullptr, nullptr);
        HWND cancel = CreateWindowW(L"BUTTON", L"Cancel",
            WS_CHILD | WS_VISIBLE | WS_TABSTOP, 104, 72, 84, 26,
            hwnd, reinterpret_cast<HMENU>(ID_PROMPT_CANCEL), nullptr, nullptr);
        for (HWND control : {label, state->edit, ok, cancel})
            SendMessageW(control, WM_SETFONT, reinterpret_cast<WPARAM>(font), TRUE);
        SetFocus(state->edit);
        SendMessageW(state->edit, EM_SETSEL, 0, -1);
        return 0;
    }
    if (msg == WM_COMMAND) {
        if (LOWORD(wparam) == ID_PROMPT_OK || LOWORD(wparam) == IDOK) {
            wchar_t text[1024]{};
            GetWindowTextW(state->edit, text, 1024);
            state->value = text;
            if (state->password) SecureZeroMemory(text, sizeof(text));
            state->accepted = true;
            DestroyWindow(hwnd);
            return 0;
        }
        if (LOWORD(wparam) == ID_PROMPT_CANCEL || LOWORD(wparam) == IDCANCEL) {
            DestroyWindow(hwnd);
            return 0;
        }
    }
    if (msg == WM_CLOSE) {
        DestroyWindow(hwnd);
        return 0;
    }
    if (msg == WM_DESTROY) {
        // The modal loop consumes this WM_QUIT; the outer app loop never sees it.
        PostQuitMessage(0);
        return 0;
    }
    return DefWindowProcW(hwnd, msg, wparam, lparam);
}

// --- Refresh waiting window (Python RefreshWaitingWindow, main.py:659) ---
struct RefreshWaitingState {
    App* app;
    ULONGLONG started = GetTickCount64();
};

// Abandons the active wait (Stop waiting, window close, timeout or browser
// failure), drains a parked capture into a normal download and, when asked,
// explicitly reports that no replacement was found.  Implemented below.
void stop_refresh_wait(App* app, bool report);
LRESULT CALLBACK refresh_waiting_proc(HWND hwnd, UINT msg, WPARAM wparam,
                                      LPARAM lparam) {
    auto* state = reinterpret_cast<RefreshWaitingState*>(
        GetWindowLongPtrW(hwnd, GWLP_USERDATA));
    if (msg == WM_NCCREATE) {
        state = static_cast<RefreshWaitingState*>(
            reinterpret_cast<CREATESTRUCTW*>(lparam)->lpCreateParams);
        SetWindowLongPtrW(hwnd, GWLP_USERDATA,
                          reinterpret_cast<LONG_PTR>(state));
        return DefWindowProcW(hwnd, msg, wparam, lparam);
    }
    if (state && (msg == WM_ERASEBKGND || msg == WM_CTLCOLOREDIT ||
                  msg == WM_CTLCOLORLISTBOX || msg == WM_CTLCOLORSTATIC ||
                  msg == WM_CTLCOLORBTN))
        return theme_popup_message(state->app, hwnd, msg, wparam, lparam);
    if (msg == WM_CREATE) {
        auto add_static = [&](const wchar_t* text, int y, HFONT font) {
            HWND control = CreateWindowW(L"STATIC", text,
                WS_CHILD | WS_VISIBLE, 16, y, 328, 20, hwnd, nullptr,
                nullptr, nullptr);
            SendMessageW(control, WM_SETFONT,
                         reinterpret_cast<WPARAM>(font), TRUE);
        };
        add_static(L"Waiting for a new address to resume the file:", 14,
                   ui_font());
        // Filename rides in the window creation params via USERDATA at
        // CREATE time: state carries it through a thread_local-free path —
        // the caller sets the second static's text after creation instead.
        HWND name = CreateWindowW(L"STATIC", L"", WS_CHILD | WS_VISIBLE,
                                  16, 38, 328, 20, hwnd,
                                  reinterpret_cast<HMENU>(901), nullptr,
                                  nullptr);
        SendMessageW(name, WM_SETFONT,
                     reinterpret_cast<WPARAM>(ui_font(true)), TRUE);
        CreateWindowW(L"BUTTON", L"Stop waiting",
                      WS_CHILD | WS_VISIBLE | WS_TABSTOP, 125, 72, 110, 26,
                      hwnd, reinterpret_cast<HMENU>(902), nullptr, nullptr);
        // A wait cannot scan forever: the old silent HTML refresh is gone, so
        // an unanswered browser wait times out and reports honestly.
        SetTimer(hwnd, 1, static_cast<UINT>(refresh_wait::kTimeoutMs), nullptr);
        return 0;
    }
    if (!state) return DefWindowProcW(hwnd, msg, wparam, lparam);
    if ((msg == WM_COMMAND && LOWORD(wparam) == 902) || msg == WM_CLOSE) {
        if (state->app && state->app->refresh_offer_active) {
            SetForegroundWindow(hwnd);
            return 0;
        }
        stop_refresh_wait(state->app, true);
        return 0;
    }
    if (msg == WM_TIMER && wparam == 1) {
        if (state->app && state->app->refresh_offer_active) {
            SetTimer(hwnd, 1, 1000, nullptr);
            return 0;
        }
        if (refresh_wait::timeout_expired(state->started, GetTickCount64()))
            stop_refresh_wait(state->app, true);
        else
            SetTimer(hwnd, 1, 1000, nullptr);
        return 0;
    }
    if (msg == WM_DESTROY) {
        KillTimer(hwnd, 1);
        if (state->app && state->app->refresh_wait_window == hwnd)
            state->app->refresh_wait_window = nullptr;
        delete state;
        SetWindowLongPtrW(hwnd, GWLP_USERDATA, 0);
        return 0;
    }
    return DefWindowProcW(hwnd, msg, wparam, lparam);
}
void show_refresh_waiting_window(App* app, const std::wstring& filename) {
    if (!app || !app->window) return;
    if (app->refresh_wait_window && IsWindow(app->refresh_wait_window)) {
        SetForegroundWindow(app->refresh_wait_window);
        return;
    }
    static bool registered = [] {
        WNDCLASSW klass{};
        klass.lpfnWndProc = refresh_waiting_proc;
        klass.hInstance = GetModuleHandleW(nullptr);
        klass.hCursor = LoadCursorW(nullptr, IDC_ARROW);
        klass.hbrBackground = reinterpret_cast<HBRUSH>(COLOR_WINDOW + 1);
        klass.lpszClassName = L"MyDMNativeRefreshWaiting";
        return RegisterClassW(&klass) != 0;
    }();
    if (!registered) return;
    auto* state = new RefreshWaitingState{app};
    const int width = px_for(app->window, 360), height = px_for(app->window, 122);
    int x = 0, y = 0;
    ui_dialogs::detail::centered_position(app->window, width, height, x, y);
    // Topmost and unowned: the wait stays visible above the main GUI (and
    // other windows) until the user stops it or closes it.
    HWND window = CreateWindowExW(
        WS_EX_TOPMOST | WS_EX_APPWINDOW, L"MyDMNativeRefreshWaiting",
        L"Waiting for new data",
        WS_OVERLAPPED | WS_CAPTION | WS_SYSMENU,
        x, y, width, height, nullptr, nullptr, GetModuleHandleW(nullptr),
        state);
    if (!window) {
        delete state;
        return;
    }
    app->refresh_wait_window = window;
    dialog_layout::fit(window, app->window, 360, 112, 96);
    if (HWND name = GetDlgItem(window, 901))
        SetWindowTextW(name, filename.c_str());
    theme_popup(window, app->dark_theme);
    ShowWindow(window, SW_SHOW);
    SetForegroundWindow(window);
}

// --- New-link receipt window ------------------------------------------------
// Shown after an exact refresh capture replaces the waiting window.  The job
// resumes in the background; dismissing the receipt opens its progress window.
struct RefreshReceivedState {
    App* app = nullptr;
    long long task_id = 0;
    std::wstring filename;
    bool post_progress = true;
};

LRESULT CALLBACK refresh_received_proc(HWND hwnd, UINT msg, WPARAM wparam,
                                       LPARAM lparam) {
    auto* state = reinterpret_cast<RefreshReceivedState*>(
        GetWindowLongPtrW(hwnd, GWLP_USERDATA));
    if (msg == WM_NCCREATE) {
        state = static_cast<RefreshReceivedState*>(
            reinterpret_cast<CREATESTRUCTW*>(lparam)->lpCreateParams);
        SetWindowLongPtrW(hwnd, GWLP_USERDATA,
                          reinterpret_cast<LONG_PTR>(state));
        return DefWindowProcW(hwnd, msg, wparam, lparam);
    }
    if (state && (msg == WM_ERASEBKGND || msg == WM_CTLCOLOREDIT ||
                  msg == WM_CTLCOLORLISTBOX || msg == WM_CTLCOLORSTATIC ||
                  msg == WM_CTLCOLORBTN))
        return theme_popup_message(state->app, hwnd, msg, wparam, lparam);
    if (msg == WM_CREATE) {
        auto add_static = [&](const wchar_t* text, int y, HFONT font) {
            HWND control = CreateWindowW(L"STATIC", text,
                WS_CHILD | WS_VISIBLE, 16, y, 328, 20, hwnd, nullptr,
                nullptr, nullptr);
            SendMessageW(control, WM_SETFONT,
                         reinterpret_cast<WPARAM>(font), TRUE);
            return control;
        };
        add_static(L"New link received for:", 14, ui_font());
        HWND name = CreateWindowW(L"STATIC", L"", WS_CHILD | WS_VISIBLE,
                                  16, 38, 328, 20, hwnd,
                                  reinterpret_cast<HMENU>(911), nullptr,
                                  nullptr);
        SendMessageW(name, WM_SETFONT,
                     reinterpret_cast<WPARAM>(ui_font(true)), TRUE);
        add_static(L"The download is continuing in the background.", 60,
                   ui_font());
        CreateWindowW(L"BUTTON", L"OK",
                      WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_DEFPUSHBUTTON,
                      125, 86, 110, 26, hwnd,
                      reinterpret_cast<HMENU>(912), nullptr, nullptr);
        return 0;
    }
    if (!state) return DefWindowProcW(hwnd, msg, wparam, lparam);
    if ((msg == WM_COMMAND && (LOWORD(wparam) == 912 ||
                               LOWORD(wparam) == IDOK)) ||
        msg == WM_CLOSE) {
        DestroyWindow(hwnd);
        return 0;
    }
    if (msg == WM_DESTROY) {
        App* app = state->app;
        const long long task_id = state->task_id;
        const bool post_progress = state->post_progress;
        if (app && app->refresh_received_window == hwnd) {
            app->refresh_received_window = nullptr;
            if (post_progress && app->window && !app->shutdown) {
                PostMessageW(app->window, WM_REFRESH_RECEIPT_DONE,
                             static_cast<WPARAM>(task_id), 0);
            }
        }
        delete state;
        SetWindowLongPtrW(hwnd, GWLP_USERDATA, 0);
        return 0;
    }
    return DefWindowProcW(hwnd, msg, wparam, lparam);
}

bool show_refresh_received_window(App* app, long long task_id,
                                  const std::wstring& filename) {
    if (!app || !app->window) return false;
    if (app->refresh_received_window && IsWindow(app->refresh_received_window)) {
        DestroyWindow(app->refresh_received_window);
        app->refresh_received_window = nullptr;
    }
    static bool registered = [] {
        WNDCLASSW klass{};
        klass.lpfnWndProc = refresh_received_proc;
        klass.hInstance = GetModuleHandleW(nullptr);
        klass.hCursor = LoadCursorW(nullptr, IDC_ARROW);
        klass.hbrBackground = reinterpret_cast<HBRUSH>(COLOR_WINDOW + 1);
        klass.lpszClassName = L"MyDMNativeRefreshReceived";
        return RegisterClassW(&klass) != 0;
    }();
    if (!registered) return false;
    auto* state = new RefreshReceivedState{app, task_id, filename, true};
    const int width = px_for(app->window, 360), height = px_for(app->window, 134);
    int x = 0, y = 0;
    ui_dialogs::detail::centered_position(app->window, width, height, x, y);
    HWND window = CreateWindowExW(
        WS_EX_TOPMOST | WS_EX_APPWINDOW, L"MyDMNativeRefreshReceived",
        L"New link received", WS_OVERLAPPED | WS_CAPTION | WS_SYSMENU,
        x, y, width, height, nullptr, nullptr, GetModuleHandleW(nullptr),
        state);
    if (!window) {
        delete state;
        return false;
    }
    app->refresh_received_window = window;
    dialog_layout::fit(window, app->window, 360, 124, 96);
    if (HWND name = GetDlgItem(window, 911))
        SetWindowTextW(name, filename.c_str());
    theme_popup(window, app->dark_theme);
    ShowWindow(window, SW_SHOW);
    SetForegroundWindow(window);
    return true;
}

// Forwards for the smart refresh handlers that use the File Info overlay.
enum class RefreshOfferPromptAnswer { none, accepted, declined };
struct AwaitingPromptOutcome {
    bool dialog_shown = false;
    bool auto_started = false;
    RefreshOfferPromptAnswer answer = RefreshOfferPromptAnswer::none;
};
AwaitingPromptOutcome prompt_awaiting_file_info_row(
    App* app, Store& store, const Row& row,
    const RefreshProbeResult* offer);

// --- Interactive Refresh Address claim (S4, Python RefreshWait) ------------
// The wait is UI-only and in memory.  The capture host inserts captures
// normally (atomic row insert; headers stay in native_jobs), and this UI
// discovers NEW rows from the waiting page and claims one into the EXISTING
// job.  advance_queue reserves matching queued rows meanwhile.  Nothing about
// a wait is persisted, so a process restart cannot resurrect it and no
// credential is ever copied into native_settings.

// Legacy keys from the removed mailbox/wait draft are cleared at startup.
void clear_refresh_wait_settings(Store& store) {
    for (const char* key :
         {refresh_wait::kActiveKey, refresh_wait::kTaskKey,
          refresh_wait::kPageKey, refresh_wait::kFilenameKey,
          refresh_wait::kSizeKey, refresh_wait::kMaxIdKey})
        store.set_setting(key, L"");
    for (const char* key : refresh_wait::kLegacyOfferKeys)
        store.set_setting(key, L"");
}

// A row id alone is not an identity (see RefreshIdentity).  A rejection is
// remembered only for the exact row version it was decided on: once the row's
// URL, size, name or timestamp changes -- or the id is reused by a new capture
// -- the old answer no longer applies and the row may be evaluated again.
bool refresh_row_rejected(App* app, const Row& row) {
    if (!app) return false;
    auto it = app->refresh_rejected.find(row.id);
    if (it == app->refresh_rejected.end()) return false;
    if (it->second == refresh_identity(row)) return true;
    app->refresh_rejected.erase(it);
    return false;
}

void reject_refresh_row(App* app, const Row& row) {
    if (!app) return;
    app->refresh_rejected[row.id] = refresh_identity(row);
}

// true when a queued row belongs to the waiting page and must stay queued
// until the wait claims or rejects it.
bool refresh_wait_reserves(App* app, long long id, const Row& row) {
    if (!app) return false;
    std::lock_guard<std::mutex> lock(app->refresh_wait_mutex);
    if (!app->refresh_wait.active) return false;
    if (refresh_row_rejected(app, row)) return false;
    return refresh_wait::reserve_from_auto_start(
        app->refresh_wait, id, utf8(row.source_url),
        utf8(header_value(row.headers, L"Referer")), std::string_view{},
        utf8(row.filename), row.size > 0 ? row.size : -1);
}

bool confirm_refresh_capture(App* app, const refresh_wait::Wait& wait,
                             const std::wstring& received,
                             long long received_size = -1,
                             bool different_page = false) {
    std::wstring expected = wait.expected_filename.empty()
        ? std::wstring(L"(unknown name)") : wide(wait.expected_filename);
    auto size_text = [](long long size) {
        return size > 0 ? format_size_py(size) : std::wstring(L"unknown");
    };
    std::wstring text =
        L"Is this the new address for your expired download?\n\n"
        L"Expected: " + expected + L" (" + size_text(wait.expected_size) +
        L")\nReceived: " +
        (received.empty() ? std::wstring(L"(unknown name)") : received) +
        L" (" + size_text(received_size) + L")";
    if (different_page)
        text += L"\n\nThe new capture comes from a different web page.";
    text += L"\n\nYes starts the download with this address. "
            L"No keeps waiting for another capture.";
    return MessageBoxW(app->window, text.c_str(), L"Waiting for new data",
                       MB_YESNO | MB_ICONQUESTION) == IDYES;
}

// Claim an existing capture row into the waiting job.  The capture row is
// removed ONLY after the waiting job has been updated and queued; every
// failure leaves it in place as a normal separate download and reports so.
bool accept_refresh_offer(App* app, const Row& capture) {
    if (!app) return false;
    refresh_wait::Wait wait;
    {
        std::lock_guard<std::mutex> lock(app->refresh_wait_mutex);
        if (!app->refresh_wait.active) return false;
        wait = app->refresh_wait;
    }
    Store db(app->native_path);
    auto fail = [&](const std::wstring& detail, bool stop) {
        reject_refresh_row(app, capture);
        if (stop) stop_refresh_wait(app, false);
        else advance_queue(app);
        app->refresh();
        SetWindowTextW(app->status,
            L"Refresh failed: the capture was kept as a separate download.");
        MessageBoxW(app->window, detail.c_str(), L"Refresh address",
                    MB_OK | MB_ICONERROR);
        return false;
    };
    Row task = db.find(wait.task_id);
    if (task.id != wait.task_id)
        return fail(L"The download is no longer in the list.", true);
    // Move the old partial aside first.  The atomic acceptance below can
    // then fail without destroying bytes, and a committed acceptance never
    // leaves stale bytes at the live partial path.
    std::wstring partial = s8_operable_partial(app, db, task);
    std::wstring backup = partial + L".refresh-old";
    bool moved = false;
    DWORD attributes = GetFileAttributesW(partial.c_str());
    if (attributes != INVALID_FILE_ATTRIBUTES) {
        DeleteFileW(backup.c_str());
        if (!MoveFileExW(partial.c_str(), backup.c_str(),
                         MOVEFILE_REPLACE_EXISTING))
            return fail(L"The old partial file is in use. Close any program "
                        L"using it and try again.", false);
        moved = true;
    }
    if (!db.accept_refreshed_capture(task.id, capture.id, capture.url,
                                    capture.headers)) {
        if (moved)
            MoveFileExW(backup.c_str(), partial.c_str(),
                        MOVEFILE_REPLACE_EXISTING);
        return fail(L"The new address could not be saved atomically. The "
                    L"existing download was left unchanged.", false);
    }
    if (!db.set_partial_path(task.id, L""))
        MessageBoxW(app->window,
            (L"The new address was saved, but the old partial path could "
             L"not be cleared:\n" + partial).c_str(),
            L"Refresh address", MB_OK | MB_ICONWARNING);
    else if (moved && !DeleteFileW(backup.c_str()))
        MessageBoxW(app->window,
            (L"The new address was saved, but the old partial backup could "
             L"not be removed:\n" + backup).c_str(),
            L"Refresh address", MB_OK | MB_ICONWARNING);
    {
        std::lock_guard<std::mutex> lock(app->refresh_wait_mutex);
        app->refresh_wait = refresh_wait::Wait{};
    }
    app->refresh_rejected.clear();
    if (app->refresh_wait_window && IsWindow(app->refresh_wait_window))
        DestroyWindow(app->refresh_wait_window);
    app->queue_running = true;
    advance_queue(app);
    app->refresh();
    SetWindowTextW(app->status,
                   L"New address accepted. Resuming the download.");
    return true;
}

// --- Smart refresh offers (classification, adoption, restart) --------------

bool active_refresh_wait(App* app, refresh_wait::Wait& out) {
    if (!app) return false;
    std::lock_guard<std::mutex> lock(app->refresh_wait_mutex);
    if (!app->refresh_wait.active) return false;
    out = app->refresh_wait;
    return true;
}

// Prompts are real message boxes; the --ui-test harness answers them from
// MYDM_UI_TEST_REFRESH_ANSWER ("yes" for Yes, anything else is No; errors are
// acknowledged) so the whole wait can be driven without blocking a test.
int refresh_message(App* app, const std::wstring& text,
                    const std::wstring& title, UINT flags,
                    HWND owner = nullptr) {
    if (app && app->ui_test_mode) {
        const std::wstring answer = env(L"MYDM_UI_TEST_REFRESH_ANSWER");
        if ((flags & MB_YESNO) == MB_YESNO)
            return answer == L"yes" ? IDYES : IDNO;
        return IDOK;
    }
    const UINT box_flags = flags | (owner ? MB_SYSTEMMODAL : 0);
    return MessageBoxW(owner ? owner : (app ? app->window : nullptr),
                       text.c_str(), title.c_str(), box_flags);
}

std::wstring refresh_size_text(long long size) {
    return size > 0 ? format_size_py(size) : std::wstring(L"unknown");
}

bool refresh_prompt_name(App* app, const RefreshProbeResult& result,
                         HWND owner = nullptr) {
    const std::wstring text =
        L"Different file name\n\n"
        L"The server sent a different file name.\nCurrent: " +
        (result.job_name.empty() ? std::wstring(L"(unknown)")
                                : result.job_name) +
        L"\nServer: " + result.server_name +
        L"\n\nRename the download to the server's name?";
    return refresh_message(app, text, L"Refresh address",
                           MB_YESNO | MB_ICONQUESTION, owner) == IDYES;
}

// A capture that is probably the replacement but is not an exact match (for
// example the browser numbered the duplicate name).  Per the feature spec:
// Yes continues the download with the new address under the name it already
// had; No keeps waiting and lets the capture become its own download.
bool refresh_prompt_new_link(App* app, const RefreshProbeResult& result,
                             HWND owner = nullptr) {
    std::wstring text =
        L"Is this the new link for your download?\n\n"
        L"Download: " +
        (result.job_name.empty() ? std::wstring(L"(unknown)")
                                 : result.job_name) +
        L" (" + refresh_size_text(result.job_size) + L")\n"
        L"New link: " +
        (result.server_name.empty() ? std::wstring(L"(unknown)")
                                    : result.server_name) +
        L" (" + refresh_size_text(result.capture_size) + L")\n\n"
        L"Yes continues the download with this link and keeps the current "
        L"name. No keeps waiting and opens the new file as its own download.";
    return refresh_message(app, text, L"Refresh address",
                           MB_YESNO | MB_ICONQUESTION, owner) == IDYES;
}

bool refresh_prompt_restart(App* app, const RefreshProbeResult& result,
                            HWND owner = nullptr) {
    std::wstring text = L"Different file size\n\n";
    if (result.capture_size != result.job_size) {
        text += L"This link's file is " + refresh_size_text(result.capture_size) +
            L"; your download is " + refresh_size_text(result.job_size) +
            L" (" + refresh_size_text(result.job_done) + L" downloaded).";
    } else {
        text += L"This link's file is " + refresh_size_text(result.capture_size) +
            L", the same size as your download, but MyDM could not verify "
            L"that your existing bytes match.";
    }
    text += L"\n\nMyDM cannot reuse your progress. The download will start "
            L"from scratch and your existing partial file will be deleted."
            L"\n\nStart over with this link?";
    return refresh_message(app, text, L"Refresh address",
                           MB_YESNO | MB_ICONWARNING, owner) == IDYES;
}

void refresh_show_error(App* app, const RefreshProbeResult& result) {
    std::wstring reason;
    switch (result.decision.reason) {
    case refresh_offer::ErrorReason::extension_differs:
        reason = L"The file type changed. Expected " +
            (result.job_extension.empty() ? std::wstring(L"unknown")
                                          : result.job_extension) +
            L", found " + (result.capture_extension.empty()
                               ? std::wstring(L"unknown")
                               : result.capture_extension) + L".";
        break;
    case refresh_offer::ErrorReason::media_class_differs:
        reason = L"The link is a different kind of file than the download";
        if (!result.job_extension.empty() || !result.capture_extension.empty())
            reason += L" (expected " +
                (result.job_extension.empty() ? std::wstring(L"unknown")
                                              : result.job_extension) +
                L", found " + (result.capture_extension.empty()
                                   ? std::wstring(L"unknown")
                                   : result.capture_extension) + L")";
        reason += L".";
        break;
    case refresh_offer::ErrorReason::html_response:
        reason = L"The link returned a web page instead of a file.";
        break;
    case refresh_offer::ErrorReason::too_small:
        reason = L"The file is too small to be this download (found " +
            refresh_size_text(result.capture_size) + L", expected about " +
            refresh_size_text(result.job_size) + L").";
        break;
    case refresh_offer::ErrorReason::kind_differs:
        reason = L"The link is a stream instead of a file (or the reverse).";
        break;
    case refresh_offer::ErrorReason::size_unknown:
        reason = L"The size of the new link could not be determined.";
        break;
    case refresh_offer::ErrorReason::probe_failed:
    default:
        reason = L"The link could not be reached.";
        break;
    }
    refresh_message(app, L"This link isn't the same file\n\n" + reason,
                    L"Refresh address", MB_OK | MB_ICONERROR);
}

// Journal of a restart swap: written before the replacement is created and
// cleared after the old job and partial are gone.  A crash is recovered at the
// next startup (refresh_swap::recover decides drop vs finish).
void write_refresh_swap(Store& db, long long old_id, long long new_id,
                        int phase) {
    db.set_setting(refresh_swap::kOldKey, std::to_wstring(old_id));
    db.set_setting(refresh_swap::kNewKey, std::to_wstring(new_id));
    db.set_setting(refresh_swap::kPhaseKey, std::to_wstring(phase));
}
void clear_refresh_swap(Store& db) {
    db.set_setting(refresh_swap::kOldKey, L"");
    db.set_setting(refresh_swap::kNewKey, L"");
    db.set_setting(refresh_swap::kPhaseKey, L"");
}
// Returns true when no journal remains.  Deletes the old partial BEFORE the old
// row (the row is the only place its identity is stored), then starts the
// committed replacement.
bool finish_refresh_swap(App* app, Store& db, bool start_new) {
    const long long old_id = number(db.setting(refresh_swap::kOldKey));
    const long long new_id = number(db.setting(refresh_swap::kNewKey));
    if (old_id <= 0 && new_id <= 0) return true;
    Row old_row = old_id > 0 ? db.find(old_id) : Row{};
    Row new_row = new_id > 0 ? db.find(new_id) : Row{};
    const refresh_swap::Recovery decision = refresh_swap::recover(
        old_row.id == old_id, new_row.id == new_id);
    if (decision == refresh_swap::Recovery::none ||
        decision == refresh_swap::Recovery::drop) {
        clear_refresh_swap(db);
        return true;
    }
    if (old_row.id == old_id) {
        std::wstring partial = s8_operable_partial(app, db, old_row);
        if (!partial.empty() &&
            GetFileAttributesW(partial.c_str()) != INVALID_FILE_ATTRIBUTES &&
            !DeleteFileW(partial.c_str()))
            return false;  // keep the journal; retry later/at startup
        if (!db.remove(old_id)) return false;
    }
    if (start_new && new_row.id == new_id && new_row.status != L"completed")
        db.request_start(new_id);
    clear_refresh_swap(db);
    return true;
}

std::wstring extension_kept_name(const std::wstring& server,
                                 const std::wstring& current) {
    std::wstring clean = safe_download_name(server);
    const size_t old_dot = current.find_last_of(L'.');
    if (old_dot == std::wstring::npos) return clean;
    const std::wstring wanted = current.substr(old_dot);
    const size_t dot = clean.find_last_of(L'.');
    std::wstring stem = dot == std::wstring::npos ? clean : clean.substr(0, dot);
    if (stem.empty()) stem = L"download";
    return stem + wanted;
}

// Clear the per-job refresh gate and the per-host memory that could make the
// next resume distrust an adopted link (validator instability, no-range flag).
void forget_refresh_memory(App* app, Store& db, long long id,
                           const std::wstring& url) {
    app->forget_refresh(id);
    const std::wstring host = url_host(url);
    if (host.empty()) return;
    app->forget_host_memory(host);
    auto facts = db.host_profile_for(host);
    if (facts.range_supported != host_profile::Tri::unknown) {
        facts.range_supported = host_profile::Tri::unknown;
        if (facts.updated_ms <= 0)
            facts.updated_ms =
                static_cast<long long>(epoch_seconds() * 1000.0);
        db.save_host_profile(host, facts);
    }
}

// Adopt the capture's link/evidence into the waiting job.  Progress identity
// (done/size/validator/segments/partial_path) is untouched; only an approved
// rename changes filename/path.
bool adopt_refresh_capture(App* app, const Row& capture,
                           const RefreshProbeResult& result, bool rename) {
    refresh_wait::Wait wait;
    if (!active_refresh_wait(app, wait)) return false;
    Store db(app->native_path);
    if (!db.valid()) return false;
    Row task = db.find(wait.task_id);
    if (task.id != wait.task_id) return false;
    std::wstring name = task.filename;
    std::wstring path = task.path;
    if (rename) {
        const std::wstring folder =
            task.path.substr(0, task.path.find_last_of(L'\\'));
        // A numbered capture name is a collision artifact, never a proposed
        // rename: fall back to its un-numbered base when the server is silent.
        const std::wstring fallback = wide(
            refresh_wait::strip_numbered_suffix(utf8(capture.filename)));
        std::wstring wanted = extension_kept_name(
            result.server_name.empty() ? fallback : result.server_name,
            task.filename);
        const std::wstring base = folder + L"\\" + wanted;
        // The capture row is retired by this adoption, so its own reservation
        // of the server's name must not force a numbered rename.
        if (folded(base) == folded(task.path) ||
            db.id_for_path(base) == capture.id) {
            path = base;
            name = wanted;
        } else {
            path = unique_output(db, folder, wanted);
            if (path.empty()) {
                MessageBoxW(app->window,
                    L"The new name cannot be used. Keeping the current name.",
                    L"Refresh address", MB_ICONWARNING);
                rename = false;
                name = task.filename;
                path = task.path;
            } else {
                name = path.substr(path.find_last_of(L'\\') + 1);
            }
        }
    }
    const std::wstring source = !capture.source_url.empty()
        ? capture.source_url : task.source_url;
    if (!db.adopt_refreshed_capture(task.id, capture.id, capture.url,
                                    capture.headers,
                                    db.capture_id_of(capture.id),
                                    source, rename, name, path)) {
        MessageBoxW(app->window,
            L"The new address could not be saved. The existing download was "
            L"left unchanged.", L"Refresh address", MB_ICONERROR);
        return false;
    }
    forget_refresh_memory(app, db, task.id, capture.url);
    stop_refresh_wait(app, false);
    app->queue_running = true;
    advance_queue(app);
    app->refresh();
    SetWindowTextW(app->status,
                   L"New address accepted. Resuming the download.");
    return true;
}

// Replace the waiting job with a new job made from the capture (explicit Yes).
bool restart_refresh_capture(App* app, const Row& capture,
                             const RefreshProbeResult& result,
                             long long* accepted_id = nullptr) {
    refresh_wait::Wait wait;
    if (!active_refresh_wait(app, wait)) return false;
    Store db(app->native_path);
    if (!db.valid()) return false;
    Row old = db.find(wait.task_id);
    if (old.id != wait.task_id) return false;
    const std::wstring folder =
        old.path.substr(0, old.path.find_last_of(L'\\'));
    // Destination and temp volumes must hold the NEW file before anything is
    // changed (5% headroom is inside s8_disk_space_for).
    if (!s8_disk_space_for(app, old,
            static_cast<unsigned long long>(std::max(0LL, result.capture_size)))) {
        MessageBoxW(app->window,
            L"Not enough free disk space for the new file. Nothing was changed.",
            L"Refresh address", MB_ICONERROR);
        return false;
    }
    Row replacement;
    replacement.url = capture.url;
    replacement.headers = capture.headers;
    replacement.filename = old.filename;
    replacement.path = old.path;
    replacement.size = result.capture_size;
    replacement.threads = old.threads;
    replacement.queue = old.queue;
    replacement.speed_limit = old.speed_limit;
    replacement.description = old.description;
    replacement.category = old.category;
    replacement.source_url = !capture.source_url.empty()
        ? capture.source_url : old.source_url;
    replacement.origin = L"captured";
    replacement.created_at = static_cast<long long>(epoch_seconds());
    write_refresh_swap(db, old.id, 0, 0);
    const long long new_id = db.swap_in_replacement(
        old.id, replacement, capture.id, db.capture_id_of(capture.id),
        capture.source_url);
    if (!new_id) {
        clear_refresh_swap(db);
        MessageBoxW(app->window,
            L"The replacement could not be created. The existing download "
            L"was left unchanged.", L"Refresh address", MB_ICONERROR);
        return false;
    }
    write_refresh_swap(db, old.id, new_id, 1);
    if (accepted_id) *accepted_id = new_id;
    if (!finish_refresh_swap(app, db, true)) {
        MessageBoxW(app->window,
            L"The replacement was created, but the old partial file could "
            L"not be deleted. It will be retried when MyDM restarts.",
            L"Refresh address", MB_ICONERROR);
        stop_refresh_wait(app, false);
        app->refresh();
        return true;
    }
    // Part 4.2: the restart is committed; the name is a separate decision and
    // defaults to keeping the old name.
    if (!result.server_name.empty() &&
        folded(result.server_name) != folded(old.filename) &&
        refresh_prompt_name(app, result)) {
        Row fresh = db.find(new_id);
        const std::wstring folder =
            old.path.substr(0, old.path.find_last_of(L'\\'));
        const std::wstring wanted =
            extension_kept_name(result.server_name, old.filename);
        const std::wstring new_path = unique_output(db, folder, wanted);
        bool renamed = !new_path.empty() &&
            db.set_job_info(new_id, fresh.description, fresh.source_url,
                            fresh.category, fresh.created_at, L"",
                            new_path.substr(new_path.find_last_of(L'\\') + 1),
                            new_path, L"", L"");
        if (!renamed)
            MessageBoxW(app->window,
                L"The new name could not be used. Keeping the old name.",
                L"Refresh address", MB_ICONWARNING);
    }
    forget_refresh_memory(app, db, old.id, capture.url);
    stop_refresh_wait(app, false);
    app->queue_running = true;
    advance_queue(app);
    app->refresh();
    SetWindowTextW(app->status,
                   L"Restarted the download with the new link.");
    return true;
}

// One bounded probe per capture, off the UI thread: normal gated transfer path
// using the capture's OWN evidence, then classification.  Sampling proves the
// saved bytes only when the size/class/extension already agree and the names
// differ.  Both the "probe running" marker and the result are tagged with the
// row identity, so a capture that is replaced while its probe runs can never
// inherit that probe's answer.
void start_refresh_probe(App* app, const Row& candidate) {
    if (!app) return;
    const long long capture_id = candidate.id;
    const RefreshIdentity identity = refresh_identity(candidate);
    {
        std::lock_guard<std::mutex> lock(app->refresh_probe_mutex);
        auto running = app->refresh_probing.find(capture_id);
        if (running != app->refresh_probing.end() &&
            running->second == identity)
            return;
        auto done = app->refresh_probe_results.find(capture_id);
        if (done != app->refresh_probe_results.end() &&
            done->second.identity == identity)
            return;
        app->refresh_probing[capture_id] = identity;
    }
    HWND window = app->window;
    std::thread([app, capture_id, identity, window] {
        struct Done {
            App* app;
            long long id;
            RefreshIdentity identity;
            ~Done() {
                std::lock_guard<std::mutex> lock(app->refresh_probe_mutex);
                auto it = app->refresh_probing.find(id);
                if (it != app->refresh_probing.end() &&
                    it->second == identity)
                    app->refresh_probing.erase(it);
            }
        } done{app, capture_id, identity};
        RefreshProbeResult result;
        result.capture_id = capture_id;
        result.identity = identity;
        Store db(app->native_path);
        if (!db.valid()) return;
        refresh_wait::Wait wait;
        if (!active_refresh_wait(app, wait)) return;
        Row capture = db.find(capture_id);
        Row task = db.find(wait.task_id);
        if (capture.id != capture_id || task.id != wait.task_id) return;
        // The row changed since the probe was scheduled: its answer would be
        // about different bytes.
        if (!(refresh_identity(capture) == identity)) return;

        SourceProbeResult probe = probe_segment_source_result(app, capture);
        refresh_offer::JobFacts job;
        job.filename = utf8(task.filename);
        job.size = task.size;
        job.done = task.done;
        refresh_offer::CaptureFacts facts;
        facts.probe_ok = probe.ok;
        facts.size = probe.ok ? probe.total : -1;
        facts.content_type = utf8(probe.content_type);
        facts.identity_equal = link_parity::same_resource_candidate(
            utf8(task.url), utf8(capture.url));
        {
            link_parity::FilenameInput names;
            names.original_url = utf8(capture.url);
            names.final_url = utf8(probe.final_url);
            names.content_type = utf8(probe.content_type);
            names.content_disposition = utf8(probe.content_disposition);
            facts.filename = utf8(safe_download_name(wide(
                link_parity::resolve_download_filename(
                    names, utf8(capture.description)))));
        }
        result.server_name = wide(facts.filename);
        result.job_name = task.filename;
        result.wait_task = wait.task_id;
        result.capture_size = facts.size;
        result.job_size = task.size;
        result.job_done = task.done;
        result.content_type = probe.content_type;
        result.job_extension = wide(refresh_offer::extension_of(job.filename));
        result.capture_extension = wide(refresh_offer::extension_of(facts.filename));

        const bool may_sample = probe.ok && job.size > 0 &&
            facts.size == job.size && !facts.identity_equal &&
            refresh_offer::lower(job.filename) !=
                refresh_offer::lower(facts.filename);
        if (may_sample && task.done == 0) {
            // Nothing saved to conflict: the equal-size capture is safe.
            facts.bytes_verified = true;
        } else if (may_sample) {
            Row sample = capture;
            sample.size = task.size;
            std::wstring partial = s8_operable_partial(app, db, task);
            auto parts = db.segments(task.id);
            if (!partial.empty()) {
                const SampleVerdict verdict =
                    verify_saved_bytes(app, sample, partial, parts);
                facts.bytes_verified = verdict == SampleVerdict::verified;
            }
        }
        result.decision = refresh_offer::classify(job, facts);
        {
            std::lock_guard<std::mutex> lock(app->refresh_probe_mutex);
            // Only the probe that still owns this row version may publish:
            // a newer probe for a replaced row would otherwise be overwritten
            // by this older answer.
            auto it = app->refresh_probing.find(capture_id);
            if (it == app->refresh_probing.end() ||
                !(it->second == identity))
                return;
            app->refresh_probe_results[capture_id] = result;
        }
        if (window) PostMessageW(window, WM_UPDATED, 0, 0);
    }).detach();
}

// Returns false when the wait ended, true to keep scanning.
bool handle_refresh_probe_result(App* app, const RefreshProbeResult& result) {
    refresh_wait::Wait wait;
    if (!active_refresh_wait(app, wait)) return false;
    // A probe that finished for an older wait is never applied to this one.
    if (result.wait_task != wait.task_id) return true;
    Store db(app->native_path);
    if (!db.valid()) return false;
    Row capture = db.find(result.capture_id);
    if (capture.id != result.capture_id ||
        !(result.identity == refresh_identity(capture)) ||
        refresh_row_rejected(app, capture))
        return true;
    bool accepted = false;
    switch (result.decision.kind) {
    case refresh_offer::Kind::same_resource: {
        // Hold the automatic progress window until the receipt is dismissed;
        // the download worker still starts immediately in the background.
        app->deferred_progress.insert(result.wait_task);
        accepted = adopt_refresh_capture(app, capture, result, false);
        if (accepted) {
            const std::wstring received = result.server_name.empty()
                ? capture.filename : result.server_name;
            if (!show_refresh_received_window(app, result.wait_task, received))
                present_progress_window(app, result.wait_task);
        } else {
            app->deferred_progress.erase(result.wait_task);
        }
        break;
    }
    case refresh_offer::Kind::name_differs:
    case refresh_offer::Kind::size_differs: {
        if (capture.status == L"awaiting" &&
            capture.prompt_kind == L"file_info") {
            // Show the captured file's File Info dialog underneath the
            // new-link prompt. The prompt disables File Info until answered.
            app->refresh_offer_active = true;
            AwaitingPromptOutcome outcome =
                prompt_awaiting_file_info_row(app, db, capture, &result);
            app->refresh_offer_active = false;
            if (outcome.answer == RefreshOfferPromptAnswer::declined) return true;
            if (outcome.answer != RefreshOfferPromptAnswer::accepted) break;
        } else if (result.decision.kind == refresh_offer::Kind::name_differs) {
            if (!refresh_prompt_new_link(app, result)) break;
        } else {
            if (!refresh_prompt_restart(app, result)) break;
        }
        if (result.decision.kind == refresh_offer::Kind::name_differs) {
            accepted = adopt_refresh_capture(app, capture, result, false);
            if (accepted) present_progress_window(app, result.wait_task);
        } else {
            long long replacement_id = 0;
            accepted = restart_refresh_capture(app, capture, result,
                                               &replacement_id);
            if (accepted) present_progress_window(app, replacement_id);
        }
        break;
    }
    case refresh_offer::Kind::error:
        refresh_show_error(app, result);
        break;
    }
    if (accepted) return false;
    // Never match this capture again; its normal File Info/start flow handles
    // it as a separate download while the wait keeps running.  The rejection
    // is tied to this row version, so a replaced capture is re-evaluated.
    reject_refresh_row(app, capture);
    return true;
}

// UI-thread discovery of captures added after the wait began.  Each candidate
// is probed once off-thread and then classified; only same_resource is adopted
// silently.  Every other outcome keeps the wait alive (unless the user
// approved a restart) and releases the capture to the normal flow.
void scan_refresh_candidates(App* app) {
    if (!app || app->refresh_wait_scanning) return;
    app->refresh_wait_scanning = true;
    for (;;) {
        refresh_wait::Wait wait;
        if (!active_refresh_wait(app, wait)) break;
        Store db(app->native_path);
        if (!db.valid()) break;
        // The token is released when the target disappears or finishes by
        // any other path (delete, completion, external control).
        Row target = db.find(wait.task_id);
        if (target.id != wait.task_id || target.status == L"completed") {
            stop_refresh_wait(app, false);
            break;
        }
        Row candidate;
        refresh_wait::Offer offer;
        bool found = false;
        for (const Row& row : db.rows()) {
            if (refresh_row_rejected(app, row)) continue;
            // A File Info placeholder owned by the prompt queue is never
            // claimed by the refresh wait.
            if (row.status == L"awaiting" &&
                (app->prompting_ids.count(row.id) ||
                 app->prompt_queue.contains(row.id)))
                continue;
            if (row.status != L"queued" && row.status != L"awaiting") continue;
            offer = refresh_wait::Offer{};
            offer.filename = utf8(row.filename);
            offer.source_url = utf8(row.source_url);
            offer.referer = utf8(header_value(row.headers, L"Referer"));
            offer.file_size = row.size > 0 ? row.size : -1;
            offer.row_id = row.id;
            offer.created_at = row.created_at;
            offer.manual = row.origin == L"manual";
            if (refresh_wait::match(wait, offer) == refresh_wait::Match::reject)
                continue;
            candidate = row;
            found = true;
            break;
        }
        if (!found) break;
        const RefreshIdentity identity = refresh_identity(candidate);
        RefreshProbeResult probe;
        bool ready = false, need_probe = false;
        {
            std::lock_guard<std::mutex> lock(app->refresh_probe_mutex);
            auto it = app->refresh_probe_results.find(candidate.id);
            if (it != app->refresh_probe_results.end()) {
                probe = it->second;
                app->refresh_probe_results.erase(it);
                // A result for an earlier version of this row says nothing
                // about the capture that exists now.
                ready = probe.identity == identity;
            }
            if (!ready) {
                auto running = app->refresh_probing.find(candidate.id);
                need_probe = running == app->refresh_probing.end() ||
                             !(running->second == identity);
            }
        }
        if (!ready) {
            // Keep the capture reserved while its one bounded probe runs.
            if (need_probe) start_refresh_probe(app, candidate);
            break;
        }
        if (!handle_refresh_probe_result(app, probe)) break;
    }
    app->refresh_wait_scanning = false;
}

void stop_refresh_wait(App* app, bool report) {
    if (!app) return;
    bool was_active = false;
    {
        std::lock_guard<std::mutex> lock(app->refresh_wait_mutex);
        was_active = app->refresh_wait.active;
        app->refresh_wait = refresh_wait::Wait{};
        app->refresh_rejected.clear();
    }
    if (was_active && app->refresh_wait_window &&
        IsWindow(app->refresh_wait_window))
        DestroyWindow(app->refresh_wait_window);
    {
        std::lock_guard<std::mutex> lock(app->refresh_probe_mutex);
        app->refresh_probe_results.clear();
    }
    // Reserved rows must not be stranded when the wait ends for any reason.
    advance_queue(app);
    app->refresh();
    if (was_active && report) {
        SetWindowTextW(app->status,
            L"Refresh stopped: no replacement address was found.");
        MessageBoxW(app->window,
            L"No replacement address was found. The download was not resumed.",
            L"Refresh address", MB_OK | MB_ICONINFORMATION);
    }
}

// --- Remove confirmation (Python _confirm_remove, main.py:3090-3127) ---
struct RemoveConfirmState {
    int count = 0;
    bool can_recycle = false;
    bool recycle = false;
    bool yes = false;
    HWND check = nullptr;
};
LRESULT CALLBACK remove_confirm_proc(HWND hwnd, UINT msg, WPARAM wparam,
                                     LPARAM lparam) {
    auto* state = reinterpret_cast<RemoveConfirmState*>(
        GetWindowLongPtrW(hwnd, GWLP_USERDATA));
    if (msg == WM_NCCREATE) {
        state = static_cast<RemoveConfirmState*>(
            reinterpret_cast<CREATESTRUCTW*>(lparam)->lpCreateParams);
        SetWindowLongPtrW(hwnd, GWLP_USERDATA,
                          reinterpret_cast<LONG_PTR>(state));
        return DefWindowProcW(hwnd, msg, wparam, lparam);
    }
    if (msg == WM_CREATE) {
        HFONT font = ui_font();
        std::wstring text = L"Remove " + std::to_wstring(state->count) +
                            L" selected download(s) from the list?";
        HWND label = CreateWindowW(L"STATIC", text.c_str(),
            WS_CHILD | WS_VISIBLE, 16, 14, 340, 20, hwnd, nullptr, nullptr,
            nullptr);
        SendMessageW(label, WM_SETFONT, reinterpret_cast<WPARAM>(font), TRUE);
        state->check = CreateWindowW(L"BUTTON",
            L"Also send native download files to the Recycle Bin",
            WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_AUTOCHECKBOX,
            16, 42, 300, 22, hwnd, reinterpret_cast<HMENU>(501), nullptr,
            nullptr);
        SendMessageW(state->check, WM_SETFONT,
                     reinterpret_cast<WPARAM>(font), TRUE);
        EnableWindow(state->check, state->can_recycle);
        HWND hint = CreateWindowW(L"STATIC",
            L"Files from the previous version always stay on disk.",
            WS_CHILD | WS_VISIBLE, 16, 68, 340, 20, hwnd, nullptr, nullptr,
            nullptr);
        SendMessageW(hint, WM_SETFONT, reinterpret_cast<WPARAM>(font), TRUE);
        HWND yes = CreateWindowW(L"BUTTON", L"Yes",
            WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_DEFPUSHBUTTON,
            162, 98, 90, 26, hwnd, reinterpret_cast<HMENU>(502), nullptr,
            nullptr);
        SendMessageW(yes, WM_SETFONT, reinterpret_cast<WPARAM>(font), TRUE);
        HWND no = CreateWindowW(L"BUTTON", L"No",
            WS_CHILD | WS_VISIBLE | WS_TABSTOP, 260, 98, 90, 26, hwnd,
            reinterpret_cast<HMENU>(503), nullptr, nullptr);
        SendMessageW(no, WM_SETFONT, reinterpret_cast<WPARAM>(font), TRUE);
        return 0;
    }
    if (!state) return DefWindowProcW(hwnd, msg, wparam, lparam);
    if (msg == WM_COMMAND) {
        if (LOWORD(wparam) == 502) {
            state->yes = true;
            state->recycle = state->check &&
                SendMessageW(state->check, BM_GETCHECK, 0, 0) == BST_CHECKED;
            DestroyWindow(hwnd);
            return 0;
        }
        if (LOWORD(wparam) == 503 || LOWORD(wparam) == IDCANCEL) {
            DestroyWindow(hwnd);
            return 0;
        }
    }
    if (msg == WM_CLOSE) {
        DestroyWindow(hwnd);
        return 0;
    }
    return DefWindowProcW(hwnd, msg, wparam, lparam);
}
bool show_remove_confirm(HWND parent, int count, bool can_recycle, bool& recycle) {
    static bool registered = [] {
        WNDCLASSW klass{};
        klass.lpfnWndProc = remove_confirm_proc;
        klass.hInstance = GetModuleHandleW(nullptr);
        klass.hCursor = LoadCursorW(nullptr, IDC_ARROW);
        klass.hbrBackground = reinterpret_cast<HBRUSH>(COLOR_WINDOW + 1);
        klass.lpszClassName = L"MyDMNativeRemoveConfirm";
        return RegisterClassW(&klass) != 0;
    }();
    recycle = false;
    if (!registered) return false;
    RemoveConfirmState state;
    state.count = count;
    state.can_recycle = can_recycle;
    RECT area{};
    GetWindowRect(parent, &area);
    const int width = px_for(parent, 372), height = px_for(parent, 142);
    HWND dialog = CreateWindowExW(
        WS_EX_DLGMODALFRAME, L"MyDMNativeRemoveConfirm",
        L"Remove downloads",
        WS_POPUPWINDOW | WS_DLGFRAME | WS_CLIPSIBLINGS | WS_SYSMENU,
        area.left + ((area.right - area.left) - width) / 2,
        area.top + ((area.bottom - area.top) - height) / 3,
        width, height, parent, nullptr, GetModuleHandleW(nullptr), &state);
    if (!dialog) return false;
    dialog_layout::fit(dialog, parent, 372, 138, 96);
    theme_popup(dialog, native_theme_controls::current_dark(parent));
    EnableWindow(parent, FALSE);
    ShowWindow(dialog, SW_SHOW);
    SetForegroundWindow(dialog);
    MSG message{};
    while (IsWindow(dialog)) {
        BOOL received = GetMessageW(&message, nullptr, 0, 0);
        if (received <= 0) {
            if (received == 0) PostQuitMessage(static_cast<int>(message.wParam));
            DestroyWindow(dialog);
            break;
        }
        if (!IsDialogMessageW(dialog, &message)) {
            TranslateMessage(&message);
            DispatchMessageW(&message);
        }
    }
    if (IsWindow(parent)) {
        EnableWindow(parent, TRUE);
        SetForegroundWindow(parent);
    }
    recycle = state.recycle;
    return state.yes;
}
bool recycle_file_to_bin(HWND owner, const std::wstring& path) {
    if (path.empty()) return false;
    DWORD attributes = GetFileAttributesW(path.c_str());
    if (attributes == INVALID_FILE_ATTRIBUTES) {
        DWORD error = GetLastError();
        return error == ERROR_FILE_NOT_FOUND || error == ERROR_PATH_NOT_FOUND;
    }
    if (attributes & FILE_ATTRIBUTE_DIRECTORY) return false;
    std::wstring from = path + L'\0' + L'\0';
    SHFILEOPSTRUCTW op{};
    op.hwnd = owner;
    op.wFunc = FO_DELETE;
    op.pFrom = from.c_str();
    op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT |
                FOF_NOERRORUI | FOF_WANTNUKEWARNING;
    return SHFileOperationW(&op) == 0 && !op.fAnyOperationsAborted &&
           GetFileAttributesW(path.c_str()) == INVALID_FILE_ATTRIBUTES;
}

void finish_download_removals(App* app) {
    if (app->pending_removals.empty() || app->finishing_removals) return;
    app->finishing_removals = true;
    Store native(app->native_path);
    bool failed = false;
    bool recycle_failed = false;
    for (auto it = app->pending_removals.begin(); it != app->pending_removals.end();) {
        const auto [id, recycle] = *it;
        if (app->is_running(id)) {
            ++it;
            continue;
        }
        Row row = native.find(id);
        const std::wstring recyclable = row.status == L"completed"
            ? row.path : s8_operable_partial(app, native, row);
        if (!native.valid()) {
            failed = true;
        } else if (row.id && recycle && row.legacy_key.empty() &&
                   !recyclable.empty() &&
                   !recycle_file_to_bin(app->window, recyclable)) {
            recycle_failed = true;
        } else if (row.id && !native.remove(id, true)) {
            failed = true;
        }
        app->resume_override.erase(id);
        app->forget_refresh(id);
        it = app->pending_removals.erase(it);
    }
    if (failed || recycle_failed)
        MessageBoxW(app->window, recycle_failed
            ? L"Could not send a file to the Recycle Bin. Its entry was kept."
            : L"Could not remove a download entry.",
            L"MyDM", MB_ICONERROR);
    app->finishing_removals = false;
}

bool prompt_number(HWND parent, const std::wstring& current, std::wstring& result,
                   const std::wstring& caption = L"Speed limit total (KB/s, 0 = unlimited):",
                   const std::wstring& title = L"Speed Limiter",
                   bool password = false) {
    static bool registered = [] {
        WNDCLASSW klass{};
        klass.lpfnWndProc = prompt_proc;
        klass.hInstance = GetModuleHandleW(nullptr);
        klass.hCursor = LoadCursorW(nullptr, IDC_ARROW);
        klass.hbrBackground = reinterpret_cast<HBRUSH>(COLOR_WINDOW + 1);
        klass.lpszClassName = L"MyDMNativePrompt";
        return RegisterClassW(&klass) != 0;
    }();
    if (!registered) return false;
    PromptState state;
    state.value = current;
    state.caption = caption;
    state.title = title;
    state.password = password;
    RECT parent_area{};
    GetWindowRect(parent, &parent_area);
    int width = px_for(parent, 330), height = px_for(parent, 128);
    HWND dialog = CreateWindowW(L"MyDMNativePrompt", title.c_str(),
        WS_POPUPWINDOW | WS_DLGFRAME | WS_CLIPSIBLINGS,
        parent_area.left + (parent_area.right - parent_area.left - width) / 2,
        parent_area.top + (parent_area.bottom - parent_area.top - height) / 3,
        width, height, parent, nullptr, GetModuleHandleW(nullptr), &state);
    if (!dialog) return false;
    dialog_layout::fit(dialog, parent, 330, 110, 96);
    theme_popup(dialog, native_theme_controls::current_dark(parent));
    EnableWindow(parent, FALSE);
    ShowWindow(dialog, SW_SHOW);
    SetForegroundWindow(dialog);
    MSG message;
    while (GetMessageW(&message, nullptr, 0, 0) > 0) {
        if (!IsDialogMessageW(dialog, &message)) {
            TranslateMessage(&message);
            DispatchMessageW(&message);
        }
    }
    EnableWindow(parent, TRUE);
    SetForegroundWindow(parent);
    if (state.accepted) result = state.value;
    if (password && !state.value.empty())
        SecureZeroMemory(state.value.data(), state.value.size() * sizeof(wchar_t));
    return state.accepted;
}

// ---------------------------------------------------------------------------
// Site grabber, mirroring core/grabber.py: bounded BFS over pages collecting
// downloadable links, shown in a dialog for selective download.
// ---------------------------------------------------------------------------

struct GrabItem {
    std::wstring url, title, source;
};

struct GrabberState {
    App* app = nullptr;
    HWND url_edit = nullptr, depth_edit = nullptr, list = nullptr, scan_button = nullptr;
    HWND max_edit = nullptr, project_edit = nullptr, progress_static = nullptr;
    HWND stop_button = nullptr;
    std::atomic<bool> cancel{false};
    std::thread scan;
    std::vector<std::wstring> urls;
    // Stage-L project wiring (grabber_projects.h): display files mirror the
    // list rows; the accumulator is created on the UI thread before the
    // scan thread starts and cancelled via cancel()/the atomic above.
    std::vector<grabber_projects::GrabberFile> files;
    std::shared_ptr<grabber_projects::ScanAccumulator> accumulator;
    std::vector<std::string> initial_visited;
    std::wstring initial_url, initial_project;
    int initial_depth = 0;
    long long initial_max_files = 200;
    bool scanning = false;
};

std::wstring grab_html_attr_value(const std::string& html, size_t pos) {
    // pos is just past '='; returns the attribute value (UTF-8).
    while (pos < html.size() && (html[pos] == ' ' || html[pos] == '\t')) ++pos;
    if (pos >= html.size()) return L"";
    if (html[pos] == '"' || html[pos] == '\'') {
        char quote = html[pos++];
        size_t end = html.find(quote, pos);
        if (end == std::string::npos) end = html.size();
        return wide(html.substr(pos, end - pos));
    }
    size_t end = pos;
    while (end < html.size() && html[end] != ' ' && html[end] != '>' &&
           html[end] != '\t' && html[end] != '\r' && html[end] != '\n') ++end;
    return wide(html.substr(pos, end - pos));
}

std::wstring grab_extension(const std::wstring& url) {
    std::wstring path = url.substr(0, url.find_first_of(L"?#"));
    size_t slash = path.find_last_of(L'/');
    std::wstring name = slash == std::wstring::npos ? path : path.substr(slash + 1);
    size_t dot = name.find_last_of(L'.');
    if (dot == std::wstring::npos) return L"";
    std::wstring ext = name.substr(dot + 1);
    for (wchar_t& ch : ext) ch = towlower(ch);
    return ext;
}

bool grab_is_page(const std::wstring& url) {
    std::wstring ext = grab_extension(url);
    return ext.empty() || ext == L"html" || ext == L"htm" || ext == L"shtml" ||
           ext == L"php" || ext == L"asp" || ext == L"aspx" || ext == L"jsp";
}

bool grab_public(const std::wstring& url) {
    std::wstring host = url_host(url);
    return !host.empty() && host != L"localhost" && host != L"127.0.0.1" &&
           host != L"::1";
}

void grab_extract(const std::string& html, const std::wstring& base,
                  std::vector<std::wstring>& files, std::vector<std::wstring>& pages,
                  std::vector<std::pair<std::wstring, std::wstring>>& titles) {
    std::string lower = html;
    for (char& ch : lower) ch = char(std::tolower(static_cast<unsigned char>(ch)));
    std::unordered_set<std::wstring> seen_files, seen_pages;
    auto consider = [&](const std::wstring& raw) {
        std::wstring value = raw;
        size_t begin = 0, end = value.size();
        while (begin < end && (value[begin] == L' ' || value[begin] == L'\t')) ++begin;
        while (end > begin && (value[end - 1] == L' ' || value[end - 1] == L'\t')) --end;
        value = value.substr(begin, end - begin);
        if (value.empty() || value.starts_with(L"#") ||
            value.starts_with(L"javascript:") || value.starts_with(L"mailto:") ||
            value.starts_with(L"data:")) return;
        std::wstring absolute = resolve_url(base, value);
        size_t hash = absolute.find(L'#');
        if (hash != std::wstring::npos) absolute.erase(hash);
        if (!grab_public(absolute)) return;
        if (grab_is_page(absolute)) {
            if (seen_pages.insert(absolute).second) pages.push_back(absolute);
        } else if (seen_files.insert(absolute).second) {
            files.push_back(absolute);
        }
    };
    const char* attrs[] = {"href", "src", "poster", "data", "srcset"};
    for (const char* attr : attrs) {
        std::string needle = std::string(attr) + "=";
        size_t pos = 0;
        while ((pos = lower.find(needle, pos)) != std::string::npos) {
            if (pos > 0 && (std::isalnum(static_cast<unsigned char>(lower[pos - 1])) ||
                            lower[pos - 1] == '-' || lower[pos - 1] == '_')) {
                pos += needle.size();
                continue;
            }
            std::wstring value = grab_html_attr_value(html, pos + needle.size());
            if (std::string(attr) == "srcset") {
                size_t comma = 0;
                while (comma < value.size()) {
                    size_t next = value.find(L',', comma);
                    std::wstring part = value.substr(comma, next == std::wstring::npos
                        ? std::wstring::npos : next - comma);
                    size_t space = part.find_first_of(L" \t");
                    consider(space == std::wstring::npos ? part : part.substr(0, space));
                    if (next == std::wstring::npos) break;
                    comma = next + 1;
                }
            } else {
                consider(value);
            }
            pos += needle.size();
        }
    }
    // Anchor titles: text between <a ...> and </a>, tags stripped.
    size_t pos = 0;
    while ((pos = lower.find("<a", pos)) != std::string::npos) {
        size_t tag_close = html.find('>', pos);
        if (tag_close == std::string::npos) break;
        size_t close = lower.find("</a", tag_close);
        if (close == std::string::npos) break;
        std::string href_part = lower.substr(pos, tag_close - pos);
        size_t eq = href_part.find("href=");
        if (eq != std::string::npos) {
            std::wstring href = grab_html_attr_value(html, pos + eq + 5);
            std::wstring absolute = resolve_url(base, href);
            size_t hash = absolute.find(L'#');
            if (hash != std::wstring::npos) absolute.erase(hash);
            std::string inner = html.substr(tag_close + 1, close - tag_close - 1);
            std::string text;
            bool tag = false;
            for (char ch : inner) {
                if (ch == '<') tag = true;
                else if (ch == '>') tag = false;
                else if (!tag) text.push_back(ch);
            }
            while (!text.empty() && std::isspace(static_cast<unsigned char>(text.front())))
                text.erase(text.begin());
            while (!text.empty() && std::isspace(static_cast<unsigned char>(text.back())))
                text.pop_back();
            if (text.size() > 200) text.resize(200);
            titles.emplace_back(absolute, wide(text));
        }
        pos = close + 4;
    }
}

// The grabber starts from a URL the user typed and intentionally allows LAN
// targets, so provenance is manual here. Every hop still passes the effective
// direct-route gate, a complete fresh DNS validation and a literal-only dial.
bool grab_fetch(const std::wstring& url, App* app, std::string& text,
                const std::atomic<bool>& cancel) {
    if (!valid_url(url)) return false;
    pinned_hop_fetch::Request req;
    req.url = url;
    req.trusted_manual = true;
    req.user_agent =
        L"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        L"(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36";
    req.configure_session = [&](HINTERNET session) {
        return apply_proxy(session, app);
    };
    req.proxy_route = [&](HINTERNET session, const std::wstring& target) {
        return download_route(session, target, app);
    };
    req.options.stop_flag = &cancel;
    // Preserve the previous 5 s resolve/connect, 10 s send, 15 s receive bounds.
    req.options.timeouts = {5000, 10000, 15000};
    req.options.max_body_bytes = 2 * 1024 * 1024;
    req.on_headers = [&](unsigned code, const auto&) {
        return code >= 200 && code < 300 && code != 206;
    };
    text.clear();
    req.on_body = [&](const char* data, std::size_t count) {
        if (cancel.load()) return false;
        text.append(data, count);
        return true;
    };
    auto response = pinned_hop_fetch::fetch(req);
    return response.ok && !cancel.load();
}

constexpr UINT WM_GRABBER_FILE = WM_APP + 20;
constexpr UINT WM_GRABBER_DONE = WM_APP + 21;
constexpr UINT WM_GRABBER_STATUS = WM_APP + 22;
void refresh_grabber_tree(App* app);

// Grabber project persistence (grabber_projects_v1 setting via
// ProjectStoreCallbacks over Store::setting/set_setting).
grabber_projects::ProjectStoreCallbacks grabber_callbacks(Store& store) {
    grabber_projects::ProjectStoreCallbacks callbacks;
    callbacks.load_blob = [&store] {
        return utf8(store.setting("grabber_projects_v1"));
    };
    callbacks.save_blob = [&store](const std::string& blob) {
        return store.set_setting("grabber_projects_v1", wide(blob));
    };
    return callbacks;
}
grabber_projects::ProjectList load_grabber_projects(Store& store) {
    grabber_projects::ProjectList projects;
    std::string error;
    grabber_projects::load_projects(grabber_callbacks(store), projects, error);
    return projects;
}
bool save_grabber_projects(Store& store,
                           const grabber_projects::ProjectList& projects) {
    std::string error;
    return grabber_projects::persist_projects(
        projects, grabber_callbacks(store), error);
}
void grabber_sync_checks(GrabberState* state) {
    int count = ListView_GetItemCount(state->list);
    for (int i = 0; i < count && size_t(i) < state->files.size(); ++i)
        state->files[size_t(i)].selected =
            ListView_GetCheckState(state->list, i) != FALSE;
}
void grabber_insert_row(GrabberState* state,
                        const grabber_projects::GrabberFile& item) {
    auto row = grabber_projects::display_row(item);
    int index = ListView_GetItemCount(state->list);
    LVITEMW entry{};
    entry.mask = LVIF_TEXT;
    entry.iItem = index;
    std::wstring glyph = wide(row.use_glyph);
    entry.pszText = glyph.empty() ? const_cast<wchar_t*>(L"") : glyph.data();
    ListView_InsertItem(state->list, &entry);
    // Columns: Use(checkbox)/File/Type/Category/Found on (display_row()).
    std::wstring name = wide(row.name), type = wide(row.type),
                 category = wide(row.category), source = wide(row.source);
    ListView_SetItemText(state->list, index, 1, name.data());
    ListView_SetItemText(state->list, index, 2, type.data());
    ListView_SetItemText(state->list, index, 3, category.data());
    ListView_SetItemText(state->list, index, 4, source.data());
    ListView_SetCheckState(state->list, index, item.selected ? TRUE : FALSE);
}
void grabber_set_progress(GrabberState* state, const std::string& text) {
    if (state->progress_static)
        SetWindowTextW(state->progress_static, wide(text).c_str());
}

LRESULT CALLBACK grabber_proc(HWND hwnd, UINT msg, WPARAM wparam, LPARAM lparam) {
    auto* state = reinterpret_cast<GrabberState*>(
        GetWindowLongPtrW(hwnd, GWLP_USERDATA));
    if (state && (msg == WM_ERASEBKGND || msg == WM_CTLCOLOREDIT ||
                  msg == WM_CTLCOLORLISTBOX || msg == WM_CTLCOLORSTATIC ||
                  msg == WM_CTLCOLORBTN))
        return theme_popup_message(state->app, hwnd, msg, wparam, lparam);
    if (msg == WM_CREATE) {
        state = reinterpret_cast<GrabberState*>(
            reinterpret_cast<CREATESTRUCTW*>(lparam)->lpCreateParams);
        SetWindowLongPtrW(hwnd, GWLP_USERDATA, reinterpret_cast<LONG_PTR>(state));
        HFONT font = ui_font();
        auto add_static = [&](const wchar_t* text, int x, int y, int w) {
            HWND control = CreateWindowW(L"STATIC", text,
                WS_CHILD | WS_VISIBLE, x, y, w, 20, hwnd, nullptr, nullptr, nullptr);
            SendMessageW(control, WM_SETFONT, reinterpret_cast<WPARAM>(font), TRUE);
        };
        auto add_button = [&](const wchar_t* text, int id, int x, int y, int w) {
            HWND control = CreateWindowW(L"BUTTON", text,
                WS_CHILD | WS_VISIBLE | WS_TABSTOP, x, y, w, 28,
                hwnd, reinterpret_cast<HMENU>(id), nullptr, nullptr);
            SendMessageW(control, WM_SETFONT, reinterpret_cast<WPARAM>(font), TRUE);
            return control;
        };
        add_static(L"Start page:", 12, 12, 70);
        state->url_edit = CreateWindowExW(WS_EX_CLIENTEDGE, L"EDIT",
            state->initial_url.c_str(),
            WS_CHILD | WS_VISIBLE | WS_TABSTOP, 84, 8, 520, 26,
            hwnd, reinterpret_cast<HMENU>(401), nullptr, nullptr);
        add_static(L"Page levels:", 612, 12, 86);
        state->depth_edit = CreateWindowExW(WS_EX_CLIENTEDGE, L"EDIT",
            std::to_wstring(state->initial_depth).c_str(),
            WS_CHILD | WS_VISIBLE | WS_TABSTOP, 700, 8, 40, 26,
            hwnd, reinterpret_cast<HMENU>(402), nullptr, nullptr);
        state->scan_button = add_button(L"Scan", 403, 748, 6, 80);
        state->stop_button = add_button(L"Stop", 411, 748, 38, 80);
        EnableWindow(state->stop_button, FALSE);  // Python starts Stop disabled
        add_static(L"Max files:", 12, 44, 70);
        state->max_edit = CreateWindowExW(WS_EX_CLIENTEDGE, L"EDIT",
            std::to_wstring(state->initial_max_files).c_str(),
            WS_CHILD | WS_VISIBLE | WS_TABSTOP, 84, 40, 80, 26,
            hwnd, reinterpret_cast<HMENU>(409), nullptr, nullptr);
        add_static(L"Project:", 176, 44, 56);
        state->project_edit = CreateWindowExW(WS_EX_CLIENTEDGE, L"EDIT",
            state->initial_project.c_str(),
            WS_CHILD | WS_VISIBLE | WS_TABSTOP, 234, 40, 260, 26,
            hwnd, reinterpret_cast<HMENU>(410), nullptr, nullptr);
        add_button(L"Save project", 412, 502, 38, 110);
        add_button(L"Delete project", 413, 620, 38, 120);
        for (HWND control : {state->url_edit, state->depth_edit,
                             state->max_edit, state->project_edit})
            SendMessageW(control, WM_SETFONT, reinterpret_cast<WPARAM>(font), TRUE);
        state->progress_static = CreateWindowW(L"STATIC",
            wide(grabber_projects::progress_no_scan()).c_str(),
            WS_CHILD | WS_VISIBLE, 12, 70, 816, 20, hwnd, nullptr, nullptr, nullptr);
        SendMessageW(state->progress_static, WM_SETFONT,
                     reinterpret_cast<WPARAM>(font), TRUE);
        state->list = CreateWindowExW(WS_EX_CLIENTEDGE, WC_LISTVIEWW, L"",
            WS_CHILD | WS_VISIBLE | LVS_REPORT | LVS_SINGLESEL,
            12, 94, 816, 300, hwnd, reinterpret_cast<HMENU>(404), nullptr, nullptr);
        ListView_SetExtendedListViewStyle(state->list,
            LVS_EX_FULLROWSELECT | LVS_EX_CHECKBOXES | LVS_EX_DOUBLEBUFFER);
        const wchar_t* labels[] = {L"Use", L"File", L"Type", L"Category",
                                   L"Found on"};
        int widths[] = {52, 230, 70, 120, 300};
        for (int i = 0; i < 5; ++i) {
            LVCOLUMNW col{};
            col.mask = LVCF_TEXT | LVCF_WIDTH;
            col.pszText = const_cast<wchar_t*>(labels[i]);
            col.cx = widths[i];
            ListView_InsertColumn(state->list, i, &col);
        }
        SendMessageW(state->list, WM_SETFONT, reinterpret_cast<WPARAM>(font), TRUE);
        for (const auto& item : state->files) {
            grabber_insert_row(state, item);
            state->urls.push_back(wide(item.url));
        }
        if (!state->initial_project.empty())
            grabber_set_progress(state,
                grabber_projects::progress_loaded(
                    utf8(state->initial_project), state->files.size()));
        add_button(L"Check all", 406, 12, 402, 110);
        add_button(L"Uncheck all", 408, 130, 402, 110);
        add_button(L"Add selected", 405, 248, 402, 140);
        add_button(L"Cancel", 407, 708, 402, 120);
        return 0;
    }
    if (!state) return DefWindowProcW(hwnd, msg, wparam, lparam);
    switch (msg) {
        case WM_GRABBER_FILE: {
            auto* item = reinterpret_cast<GrabItem*>(lparam);
            grabber_projects::GrabberFile file =
                grabber_projects::make_discovered_file(
                    utf8(item->url), utf8(item->title), utf8(item->source));
            file.category = grabber_projects::category_for(
                file.url, file.title);
            grabber_insert_row(state, file);
            state->files.push_back(file);
            state->urls.push_back(item->url);
            delete item;
            return 0;
        }
        case WM_GRABBER_STATUS: {
            auto* text = reinterpret_cast<std::wstring*>(lparam);
            SetWindowTextW(state->progress_static, text->c_str());
            delete text;
            return 0;
        }
        case WM_GRABBER_DONE:
            state->scanning = false;
            EnableWindow(state->scan_button, TRUE);
            EnableWindow(state->stop_button, FALSE);
            {
                size_t visited = state->accumulator
                    ? state->accumulator->visited().size()
                    : state->initial_visited.size();
                grabber_set_progress(state,
                    grabber_projects::progress_done(
                        state->files.size(), visited));
            }
            return 0;
        case WM_COMMAND:
            if (LOWORD(wparam) == 411) {  // Stop
                state->cancel = true;
                if (state->accumulator) state->accumulator->cancel();
                grabber_set_progress(state,
                                     grabber_projects::progress_stopping());
                return 0;
            }
            if (LOWORD(wparam) == 403) {  // Scan
                auto window_text = [](HWND control) {
                    int length = GetWindowTextLengthW(control);
                    std::wstring text(size_t(length + 1), L'\0');
                    GetWindowTextW(control, text.data(), length + 1);
                    text.resize(size_t(length));
                    return text;
                };
                std::wstring start_url = window_text(state->url_edit);
                grabber_projects::GrabberSettings settings;
                std::string settings_error;
                if (!grabber_projects::parse_settings_ui(
                        utf8(start_url),
                        utf8(window_text(state->depth_edit)),
                        utf8(window_text(state->max_edit)), "",
                        settings, settings_error)) {
                    MessageBoxW(hwnd, wide(settings_error).c_str(),
                                L"Site grabber", MB_ICONWARNING);
                    return 0;
                }
                if (!valid_url(start_url)) {
                    MessageBoxW(hwnd,
                        wide(grabber_projects::kEnterUrlError).c_str(),
                        L"Site grabber", MB_ICONWARNING);
                    return 0;
                }
                settings.url = utf8(start_url);
                ListView_DeleteAllItems(state->list);
                state->urls.clear();
                state->files.clear();
                state->cancel = false;
                state->scanning = true;
                EnableWindow(state->scan_button, FALSE);
                EnableWindow(state->stop_button, TRUE);
                grabber_set_progress(state,
                                     grabber_projects::progress_scanning_start());
                auto plan = grabber_projects::make_scan_plan(settings);
                state->accumulator =
                    std::make_shared<grabber_projects::ScanAccumulator>(plan);
                HWND dialog = hwnd;
                GrabberState* captured = state;
                auto accumulator = state->accumulator;
                state->scan = std::thread([captured, dialog, plan,
                                           accumulator] {
                    auto post_status = [](HWND target, std::string text) {
                        PostMessageW(target, WM_GRABBER_STATUS, 0,
                            reinterpret_cast<LPARAM>(
                                new std::wstring(wide(text))));
                    };
                    std::vector<std::pair<std::wstring, int>> queue{
                        {wide(plan.url), 0}};
                    size_t qpos = 0;
                    ULONGLONG started = GetTickCount64();
                    while (qpos < queue.size() &&
                           !captured->cancel.load() &&
                           !accumulator->is_cancelled()) {
                        auto [page_url, level] = queue[qpos++];
                        double elapsed = double(GetTickCount64() - started) / 1000.0;
                        auto begin = accumulator->begin_page(
                            utf8(page_url), elapsed);
                        if (begin == grabber_projects::PageBegin::cancelled)
                            break;
                        if (begin == grabber_projects::PageBegin::time_limit_reached) {
                            post_status(dialog,
                                grabber_projects::kScanTimeLimitText);
                            break;
                        }
                        if (begin != grabber_projects::PageBegin::proceed)
                            continue;
                        post_status(dialog,
                            grabber_projects::progress_scanning_page(
                                utf8(page_url)));
                        std::string html;
                        if (!grab_fetch(page_url, captured->app, html,
                                        captured->cancel))
                            continue;
                        std::vector<std::wstring> files, pages;
                        std::vector<std::pair<std::wstring, std::wstring>> titles;
                        grab_extract(html, page_url, files, pages, titles);
                        for (const std::wstring& file : files) {
                            std::wstring title;
                            for (const auto& pair : titles)
                                if (pair.first == file && !pair.second.empty()) {
                                    title = pair.second;
                                    break;
                                }
                            auto accepted = accumulator->accept_discovered(
                                utf8(file), utf8(title), utf8(page_url));
                            if (accepted != grabber_projects::FileAccept::added) {
                                if (accepted == grabber_projects::FileAccept::limit_reached ||
                                    accepted == grabber_projects::FileAccept::cancelled)
                                    break;
                                continue;
                            }
                            post_status(dialog,
                                grabber_projects::progress_found_files(
                                    accumulator->files().size()));
                            auto* item = new GrabItem{file, title, page_url};
                            if (!PostMessageW(dialog, WM_GRABBER_FILE, 0,
                                              reinterpret_cast<LPARAM>(item)))
                                delete item;
                        }
                        if (accumulator->limit_reached()) break;
                        if (accumulator->should_enqueue_child(
                                utf8(page_url), level) ||
                            grabber_projects::can_follow_links(level, plan.depth)) {
                            for (const std::wstring& page : pages)
                                if (accumulator->should_enqueue_child(
                                        utf8(page), level))
                                    queue.emplace_back(page, level + 1);
                        }
                    }
                    PostMessageW(dialog, WM_GRABBER_DONE, 0, 0);
                });
                return 0;
            }
            if (LOWORD(wparam) == 406) {  // Check all
                int count = ListView_GetItemCount(state->list);
                for (int i = 0; i < count; ++i)
                    ListView_SetCheckState(state->list, i, TRUE);
                grabber_projects::check_all(state->files, true);
                return 0;
            }
            if (LOWORD(wparam) == 408) {  // Uncheck all
                int count = ListView_GetItemCount(state->list);
                for (int i = 0; i < count; ++i)
                    ListView_SetCheckState(state->list, i, FALSE);
                grabber_projects::check_all(state->files, false);
                return 0;
            }
            if (LOWORD(wparam) == 412 || LOWORD(wparam) == 413) {
                // Save/Delete project (grabber_projects.h settings key
                // grabber_projects_v1). Delete removes by exact name.
                wchar_t name_buffer[512]{};
                GetWindowTextW(state->project_edit, name_buffer, 512);
                std::string project_name = utf8(name_buffer);
                Store store(state->app->native_path);
                auto projects = load_grabber_projects(store);
                if (LOWORD(wparam) == 413) {
                    if (grabber_projects::delete_project(projects, project_name) &&
                        save_grabber_projects(store, projects)) {
                        grabber_set_progress(state,
                            grabber_projects::progress_project_saved(
                                project_name));
                        refresh_grabber_tree(state->app);
                    } else {
                        MessageBoxW(hwnd, L"Project not found.",
                                    L"Site grabber", MB_ICONWARNING);
                    }
                    return 0;
                }
                auto window_text = [](HWND control) {
                    int length = GetWindowTextLengthW(control);
                    std::wstring text(size_t(length + 1), L'\0');
                    GetWindowTextW(control, text.data(), length + 1);
                    text.resize(size_t(length));
                    return text;
                };
                grabber_projects::GrabberSettings settings;
                std::string settings_error;
                if (!grabber_projects::parse_settings_ui(
                        utf8(window_text(state->url_edit)),
                        utf8(window_text(state->depth_edit)),
                        utf8(window_text(state->max_edit)), "",
                        settings, settings_error)) {
                    MessageBoxW(hwnd, wide(settings_error).c_str(),
                                L"Site grabber", MB_ICONWARNING);
                    return 0;
                }
                grabber_sync_checks(state);
                grabber_projects::GrabberProject project;
                project.name = project_name;
                project.settings = settings;
                project.files = state->files;
                project.visited = state->accumulator
                    ? state->accumulator->visited()
                    : state->initial_visited;
                std::string error;
                if (!grabber_projects::save_project(
                        projects, project, epoch_seconds(), error) ||
                    !save_grabber_projects(store, projects)) {
                    MessageBoxW(hwnd,
                        wide(error.empty()
                                 ? "Could not save the project."
                                 : error).c_str(),
                        L"Site grabber", MB_ICONWARNING);
                    return 0;
                }
                grabber_set_progress(state,
                    grabber_projects::progress_project_saved(project.name));
                refresh_grabber_tree(state->app);
                return 0;
            }
            if (LOWORD(wparam) == 405) {  // Download selected
                // Duplicate dialog on this remaining path (Task 5): this is
                // the UI thread, so resolve_manual_add_output shows the
                // modal directly (parent = grabber window) and keeps
                // unique_output safety (.part/path_in_use) for every name.
                // Paths within this batch take extra_taken_paths so a
                // numbered suggestion never reuses an earlier batch pick
                // whose row is already persisted.
                Store store(state->app->native_path);
                int added = 0;
                grabber_sync_checks(state);
                auto candidates =
                    grabber_projects::candidates_for_add(state->files);
                std::vector<std::string> batch_taken;
                for (const auto& candidate : candidates) {
                    Row row;
                    row.origin = L"manual";
                    row.url = wide(candidate.url);
                    row.threads = state->app->default_threads;
                    row.category = wide(candidate.category.empty()
                        ? "General" : candidate.category);
                    row.source_url = wide(candidate.source_page);
                    row.filename = filename_from_url(row.url);
                    // Duplicate checks run in the FINAL category folder
                    // (same policy as manual adds), never the download root.
                    std::wstring folder;
                    if (!category_destination(store, state->app->folder,
                                              row.filename, row.category,
                                              row.url, 0, folder))
                        continue;
                    std::wstring output;
                    if (!resolve_manual_add_output(hwnd, store, folder,
                                                   row.filename, row.url,
                                                   output, 0, batch_taken))
                        continue;  // duplicate-dialog Cancel: skip this file
                    row.path = output;
                    if (row.path.empty()) continue;
                    batch_taken.push_back(utf8(row.path));
                    batch_taken.push_back(utf8(row.path + L".part"));
                    row.filename = row.path.substr(row.path.find_last_of(L'\\') + 1);
                    if (store.add(row)) ++added;
                }
                // Auto-save the project on add when named (Python parity:
                // _save_project on OK with a project name set).
                {
                    wchar_t name_buffer[512]{};
                    GetWindowTextW(state->project_edit, name_buffer, 512);
                    std::string project_name = utf8(name_buffer);
                    if (!grabber_projects::detail::trim(project_name).empty()) {
                        auto projects = load_grabber_projects(store);
                        grabber_projects::GrabberProject project;
                        project.name = project_name;
                        project.files = state->files;
                        project.visited = state->accumulator
                            ? state->accumulator->visited()
                            : state->initial_visited;
                        std::string error;
                        if (grabber_projects::save_project(
                                projects, project, epoch_seconds(), error))
                            save_grabber_projects(store, projects);
                        refresh_grabber_tree(state->app);
                    }
                }
                state->app->refresh();
                if (added) advance_queue(state->app);
                return 0;
            }
            if (LOWORD(wparam) == 407) {
                DestroyWindow(hwnd);
                return 0;
            }
            break;
        case WM_DESTROY:
            state->cancel = true;
            if (state->scan.joinable()) state->scan.join();
            state->app->grabber_window = nullptr;
            delete state;
            return 0;
    }
    return DefWindowProcW(hwnd, msg, wparam, lparam);
}

// Sidebar "Grabber projects" group (lParam -2) with one child per saved
// project (lParam 100000+index into the summaries order).
// Bundled sidebar icons (app/generate_icons.py art), embedded as RCDATA
// at 16/20/24 px (ids 1000+, three per name in this order).
const wchar_t* bundled_icon_names[13] = {
    L"folder", L"archive", L"documents", L"music", L"programs", L"video",
    L"unfinished", L"finished", L"grabber", L"queues", L"file", L"image",
    L"audio"};
int bundled_icon_category(const std::wstring& category) {
    if (category == L"Compressed") return 1;   // archive
    if (category == L"Documents") return 2;
    if (category == L"Music") return 3;
    if (category == L"Programs") return 4;
    if (category == L"Video") return 5;
    if (category == L"Images") return 11;      // image
    return 10;                                 // file (custom categories)
}
HICON bundled_icon(int index, int pixel) {
    int slot = pixel <= 16 ? 0 : pixel <= 20 ? 1 : 2;
    int id = 1000 + index * 3 + slot;
    HRSRC res = FindResourceW(GetModuleHandleW(nullptr),
                              MAKEINTRESOURCEW(id), RT_RCDATA);
    if (!res) return nullptr;
    HGLOBAL data = LoadResource(GetModuleHandleW(nullptr), res);
    if (!data) return nullptr;
    DWORD size = SizeofResource(GetModuleHandleW(nullptr), res);
    void* bytes = LockResource(data);
    if (!bytes || !size) return nullptr;
    HGLOBAL buffer = GlobalAlloc(GMEM_MOVEABLE, size);
    if (!buffer) return nullptr;
    void* dest = GlobalLock(buffer);
    memcpy(dest, bytes, size);
    GlobalUnlock(buffer);
    IStream* stream = nullptr;
    HICON icon = nullptr;
    if (CreateStreamOnHGlobal(buffer, TRUE, &stream) == S_OK && stream) {
        Gdiplus::Bitmap* bitmap =
            Gdiplus::Bitmap::FromStream(stream, FALSE);
        if (bitmap) {
            bitmap->GetHICON(&icon);
            delete bitmap;
        }
        stream->Release();
    }
    return icon;
}
HIMAGELIST make_bundled_image_list(int pixel) {
    int sz = pixel <= 16 ? 16 : pixel <= 20 ? 20 : 24;
    HIMAGELIST list = ImageList_Create(sz, sz, ILC_COLOR32 | ILC_MASK, 13, 0);
    if (!list) return nullptr;
    ULONG_PTR token = 0;
    Gdiplus::GdiplusStartupInput input;
    Gdiplus::GdiplusStartup(&token, &input, nullptr);
    for (int i = 0; i < 13; ++i) {
        HICON icon = bundled_icon(i, sz);
        if (icon) {
            ImageList_AddIcon(list, icon);
            DestroyIcon(icon);
        } else {
            // Transparent placeholder keeps indexes aligned.
            BITMAPINFO info{};
            info.bmiHeader.biSize = sizeof(BITMAPINFOHEADER);
            info.bmiHeader.biWidth = sz;
            info.bmiHeader.biHeight = -sz;
            info.bmiHeader.biPlanes = 1;
            info.bmiHeader.biBitCount = 32;
            void* bits = nullptr;
            HBITMAP dib = CreateDIBSection(nullptr, &info, DIB_RGB_COLORS,
                                           &bits, nullptr, 0);
            if (dib) {
                memset(bits, 0, size_t(sz) * size_t(sz) * 4);
                ICONINFO icon_info{};
                icon_info.fIcon = TRUE;
                icon_info.hbmColor = dib;
                icon_info.hbmMask = dib;
                HICON blank = CreateIconIndirect(&icon_info);
                if (blank) {
                    ImageList_AddIcon(list, blank);
                    DestroyIcon(blank);
                }
                DeleteObject(dib);
            }
        }
    }
    if (token) Gdiplus::GdiplusShutdown(token);
    return list;
}
void refresh_icon_lists(App* app) {
    if (!app) return;
    // Use the DPI the window is laid out at (WM_DPICHANGED updates app->dpi
    // before calling this), not a fresh GetDpiForWindow query, so the list
    // is rebuilt deterministically for the new scale.
    int dpi = app->dpi > 0 ? app->dpi : 96;
    int pixel = icon_px_for_dpi(dpi);
    if (app->tree_images && app->list_images &&
        app->icon_pixel_size == pixel) return;
    if (app->tree) TreeView_SetImageList(app->tree, nullptr, TVSIL_NORMAL);
    if (app->list) ListView_SetImageList(app->list, nullptr, LVSIL_SMALL);
    if (app->tree_images) ImageList_Destroy(app->tree_images);
    if (app->list_images) ImageList_Destroy(app->list_images);
    app->tree_images = make_bundled_image_list(pixel);
    app->list_images = make_bundled_image_list(pixel);
    app->icon_pixel_size = pixel;
    app->row_icon_cache.clear();
    if (app->tree && app->tree_images)
        TreeView_SetImageList(app->tree, app->tree_images, TVSIL_NORMAL);
    if (app->list && app->list_images)
        ListView_SetImageList(app->list, app->list_images, LVSIL_SMALL);
}
// Row file icons (app/main.py _file_icon): the shell association icon for
// the extension, or the real file for existing .exe/.ico/.lnk, cached.
// Packaged (MSIX/UWP) associations first (app/windows_icons.py
// _packaged_icon_png), then SHGetFileInfoW, then the bundled category art
// (app/main.py _file_icon groups, indices into bundled_icon_names above).
// Effective extension for a row: strip a trailing temporary-download
// suffix (.crdownload/.part/.download, at most twice -- a deliberate
// improvement over Python, which keeps it) and treat a leading-dot-only
// name as extensionless (Python splitext parity).
std::wstring row_effective_extension(const std::wstring& filename) {
    std::wstring name = folded(filename);
    static const wchar_t* temp_suffixes[] = {
        L".crdownload", L".part", L".download"};
    for (int pass = 0; pass < 2; ++pass) {
        bool stripped = false;
        for (const wchar_t* suffix : temp_suffixes) {
            size_t len = wcslen(suffix);
            if (name.size() > len &&
                name.compare(name.size() - len, len, suffix) == 0) {
                name.resize(name.size() - len);
                stripped = true;
                break;
            }
        }
        if (!stripped) break;
    }
    size_t dot = name.find_last_of(L'.');
    if (dot == std::wstring::npos || dot == 0) return std::wstring();
    return name.substr(dot);
}
// Python destination_for resolves General before _visible compares the
// category. Native adds and older rows can still be General even after the
// file has been routed. Resolve those rows here without changing the job.
std::wstring SidebarCategories::for_row(const Row& row) const {
    if (!row.category.empty() && row.category != L"General") {
        auto selected = ui_parity::trim(utf8(row.category));
        if (!selected.empty() && selected != "General")
            return wide(ui_parity::map_archives_category(selected));
    }
    auto ext = row_effective_extension(row.filename.empty()
        ? filename_from_url(row.url) : row.filename);
    std::optional<std::wstring> host;
    for (const auto& rule : rules) {
        if (!rule.extensions.empty() && !rule.extensions.count(ext)) continue;
        if (rule.min_size && row.size < rule.min_size) continue;
        if (rule.max_size && row.size > rule.max_size) continue;
        if (!rule.domains.empty()) {
            if (!host) host = url_host(row.url);
            if (std::none_of(rule.domains.begin(), rule.domains.end(),
                    [&](const auto& domain) {
                        return *host == domain || host->ends_with(L"." + domain);
                    })) continue;
        }
        return rule.name;
    }
    return L"General";
}
int bundled_fallback_icon_index(const std::wstring& ext) {
    // app/main.py _file_icon groups; indices are bundled_icon_names order
    // (archive=1, documents=2, programs=4, video=5, file=10, image=11,
    // audio=12).
    static const wchar_t* video[] = {
        L".mp4", L".mkv", L".webm", L".avi", L".mov", L".m4v", L".flv",
        L".m3u8", L".mpd", L".ts", L".wmv"};
    static const wchar_t* audio[] = {
        L".mp3", L".m4a", L".wav", L".flac", L".ogg", L".aac", L".opus"};
    static const wchar_t* archive[] = {
        L".zip", L".rar", L".7z", L".tar", L".gz", L".bz2", L".xz", L".iso"};
    static const wchar_t* programs[] = {
        L".exe", L".msi", L".apk", L".deb", L".rpm", L".dmg"};
    static const wchar_t* documents[] = {
        L".pdf", L".doc", L".docx", L".xls", L".xlsx", L".ppt", L".pptx",
        L".txt", L".csv", L".rtf", L".epub"};
    static const wchar_t* image[] = {
        L".jpg", L".jpeg", L".png", L".gif", L".webp", L".bmp", L".svg"};
    struct Group { const wchar_t** exts; size_t count; int index; };
    static const Group groups[] = {
        {video, sizeof(video) / sizeof(video[0]), 5},
        {audio, sizeof(audio) / sizeof(audio[0]), 12},
        {archive, sizeof(archive) / sizeof(archive[0]), 1},
        {programs, sizeof(programs) / sizeof(programs[0]), 4},
        {documents, sizeof(documents) / sizeof(documents[0]), 2},
        {image, sizeof(image) / sizeof(image[0]), 11}};
    for (const auto& group : groups)
        for (size_t i = 0; i < group.count; ++i)
            if (ext == group.exts[i]) return group.index;
    return 10;  // file
}
// Port of app/windows_icons.py _packaged_icon_png: SHGetFileInfoW returns
// the generic blank-page icon for MSIX/UWP associations (e.g. Windows
// Media Player for .mp4/.mp3), while AssocQueryStringW flag 15 yields an
// "@{...}" indirect string resolving to the app's PNG resource. Loaded
// from shlwapi.dll at runtime so no extra link library is needed (the
// build does not link -lshlwapi). Returns a caller-owned HICON scaled to
// pixel, or nullptr on any failure (caller falls through to the shell).
HICON packaged_icon_for_extension(const std::wstring& ext, int pixel) {
    using AssocQueryStringW_t = HRESULT(WINAPI*)(DWORD, int, LPCWSTR,
        LPCWSTR, LPWSTR, DWORD*);
    using SHLoadIndirectString_t = HRESULT(WINAPI*)(LPCWSTR, LPWSTR, UINT,
        void**);
    static AssocQueryStringW_t assoc_query = nullptr;
    static SHLoadIndirectString_t load_indirect = nullptr;
    static bool resolved = false;
    if (!resolved) {
        resolved = true;
        HMODULE shlwapi = GetModuleHandleW(L"shlwapi.dll");
        if (!shlwapi) shlwapi = LoadLibraryW(L"shlwapi.dll");
        if (shlwapi) {
            assoc_query = reinterpret_cast<AssocQueryStringW_t>(
                GetProcAddress(shlwapi, "AssocQueryStringW"));
            load_indirect = reinterpret_cast<SHLoadIndirectString_t>(
                GetProcAddress(shlwapi, "SHLoadIndirectString"));
        }
    }
    if (!assoc_query || !load_indirect) return nullptr;
    DWORD len = 0;
    HRESULT sizing = assoc_query(0, 15, ext.c_str(), nullptr, nullptr, &len);
    if ((sizing != S_OK && sizing != S_FALSE) || len == 0) return nullptr;
    std::vector<wchar_t> buffer(size_t(len) + 1);
    DWORD capacity = DWORD(buffer.size());
    if (assoc_query(0, 15, ext.c_str(), nullptr, buffer.data(),
                    &capacity) != S_OK)
        return nullptr;
    std::wstring indirect(buffer.data());
    if (indirect.rfind(L"@{", 0) != 0) return nullptr;
    std::wstring png_path;
    for (DWORD cap : {2048u, 8192u}) {
        std::vector<wchar_t> resolved_buf(cap);
        if (load_indirect(indirect.c_str(), resolved_buf.data(), cap,
                          nullptr) == S_OK) {
            png_path.assign(resolved_buf.data());
            break;
        }
    }
    if (png_path.empty()) return nullptr;
    std::wstring lowered = folded(png_path);
    if (lowered.size() < 4 ||
        lowered.compare(lowered.size() - 4, 4, L".png") != 0)
        return nullptr;
    int size_px = pixel > 0 ? pixel : 16;
    ULONG_PTR token = 0;
    Gdiplus::GdiplusStartupInput input;
    if (Gdiplus::GdiplusStartup(&token, &input, nullptr) != Gdiplus::Ok ||
        !token)
        return nullptr;
    HICON icon = nullptr;
    Gdiplus::Bitmap* bitmap =
        Gdiplus::Bitmap::FromFile(png_path.c_str(), FALSE);
    if (bitmap && bitmap->GetLastStatus() == Gdiplus::Ok) {
        if (int(bitmap->GetWidth()) != size_px ||
            int(bitmap->GetHeight()) != size_px) {
            Gdiplus::Bitmap* scaled = new Gdiplus::Bitmap(
                size_px, size_px, PixelFormat32bppPARGB);
            if (scaled && scaled->GetLastStatus() == Gdiplus::Ok) {
                Gdiplus::Graphics graphics(scaled);
                graphics.SetSmoothingMode(
                    Gdiplus::SmoothingModeHighQuality);
                graphics.SetPixelOffsetMode(
                    Gdiplus::PixelOffsetModeHighQuality);
                graphics.Clear(Gdiplus::Color(0, 0, 0, 0));
                graphics.DrawImage(bitmap, 0, 0, size_px, size_px);
                delete bitmap;
                bitmap = scaled;
            } else {
                delete scaled;
            }
        }
        if (bitmap) bitmap->GetHICON(&icon);
    }
    delete bitmap;
    Gdiplus::GdiplusShutdown(token);
    return icon;
}
int row_icon_index(App* app, const Row& row) {
    if (!app || !app->list_images) return -1;
    std::wstring ext = row_effective_extension(row.filename);
    bool real_file = (ext == L".exe" || ext == L".ico" || ext == L".lnk") &&
        GetFileAttributesW(row.path.c_str()) != INVALID_FILE_ATTRIBUTES;
    std::wstring key = real_file ? folded(row.path) : L"file" + ext;
    auto cached = app->row_icon_cache.find(key);
    if (cached != app->row_icon_cache.end() && cached->second >= 0)
        return cached->second;
    int index = -1;
    // Packaged (MSIX/UWP) associations before SHGetFileInfoW, which
    // returns the generic blank-page icon for them (windows_icons.py).
    if (!real_file && !ext.empty()) {
        HICON packaged =
            packaged_icon_for_extension(ext, app->icon_pixel_size);
        if (packaged) {
            index = ImageList_AddIcon(app->list_images, packaged);
            DestroyIcon(packaged);
            if (index >= 0) {
                app->row_icon_cache[key] = index;
                return index;
            }
        }
    }
    std::wstring query = real_file ? row.path : L"file" + ext;
    SHFILEINFOW info{};
    UINT flags = SHGFI_ICON | SHGFI_SMALLICON |
                 (real_file ? 0 : SHGFI_USEFILEATTRIBUTES);
    DWORD attributes = real_file ? 0 : DWORD(FILE_ATTRIBUTE_NORMAL);
    if (SHGetFileInfoW(query.c_str(), attributes, &info, sizeof(info),
                       flags) &&
        info.hIcon) {
        index = ImageList_AddIcon(app->list_images, info.hIcon);
        DestroyIcon(info.hIcon);
        if (index >= 0) {
            app->row_icon_cache[key] = index;
            return index;
        }
    }
    // Bundled category art instead of a permanently cached -1
    // (app/main.py _file_icon fallback); caching the fallback index is
    // fine and avoids retrying the failed shell query every refresh.
    int fallback = bundled_fallback_icon_index(ext);
    if (fallback >= 0 &&
        fallback < ImageList_GetImageCount(app->list_images)) {
        app->row_icon_cache[key] = fallback;
        return fallback;
    }
    return -1;
}

// Sidebar tree (Python _build_ui/_rebuild_queue_nodes/
// _rebuild_project_nodes): All Downloads with the configured category
// children, then Unfinished, Finished, Grabber projects and Queues
// roots. Each item's lParam indexes this tree's typed entries.
std::wstring sidebar_queue_label(const std::wstring& name, size_t count,
                                 bool running) {
    std::wstring display = name == L"Default" ? L"Main" : name;
    return display + L" (" + std::to_wstring(count) + L") · " +
           (running ? L"Running" : L"Stopped");
}
void refresh_sidebar_dynamic(App* app, Store& store, const std::vector<Row>& rows) {
    if (!app || !app->tree || app->sidebar_rebuilding) return;
    auto setting = store.setting("categories");
    auto& categories = app->sidebar_categories;
    if (categories.names.empty() || categories.setting != setting)
        categories.load(setting);

    using Kind = SidebarFilter::Kind;
    std::vector<SidebarEntry> entries;
    auto root = [&](Kind kind, int image) {
        SidebarFilter filter{kind, {}};
        entries.push_back({filter, sidebar_filter_label(filter), image});
    };
    root(Kind::all, 0);
    for (const auto& name : categories.names)
        entries.push_back({{Kind::category, name}, name, bundled_icon_category(name)});
    root(Kind::unfinished, 6);
    root(Kind::finished, 7);
    root(Kind::grabber_projects, 8);
    auto summaries =
        grabber_projects::list_project_summaries(load_grabber_projects(store));
    for (const auto& summary : summaries) {
        auto name = wide(summary.name);
        entries.push_back({{Kind::project, name},
            name + L" (" + std::to_wstring(summary.file_count) + L")", 8});
    }
    root(Kind::queues, 9);
    for (const auto& info : app->queues) {
        size_t count = 0;
        for (const auto& row : rows)
            if (row.queue == info.name) ++count;
        entries.push_back({{Kind::queue, info.name},
            sidebar_queue_label(info.name, count, info.running), 9});
    }
    if (entries == app->sidebar_entries) return;

    // A changed queue count or reordered category list can invalidate every
    // handle and index. Restore the actual filter, not its old position.
    app->sidebar_rebuilding = true;
    TreeView_DeleteAllItems(app->tree);
    app->sidebar_entries = std::move(entries);
    HTREEITEM all = nullptr, grabber = nullptr, queues_root = nullptr, chosen = nullptr;
    for (size_t i = 0; i < app->sidebar_entries.size(); ++i) {
        auto& node = app->sidebar_entries[i];
        Kind kind = node.filter.kind;
        TVINSERTSTRUCTW entry{};
        entry.hParent = kind == Kind::category ? all :
                        kind == Kind::project ? grabber :
                        kind == Kind::queue ? queues_root : TVI_ROOT;
        entry.hInsertAfter = TVI_LAST;
        entry.item.mask = TVIF_TEXT | TVIF_PARAM | TVIF_IMAGE | TVIF_SELECTEDIMAGE;
        entry.item.pszText = node.label.data();
        entry.item.lParam = LPARAM(i);
        entry.item.iImage = entry.item.iSelectedImage = node.image;
        HTREEITEM item = TreeView_InsertItem(app->tree, &entry);
        if (kind == Kind::all) all = item;
        if (kind == Kind::grabber_projects) grabber = item;
        if (kind == Kind::queues) queues_root = item;
        if (node.filter == app->filter) chosen = item;
    }
    if (!chosen) {
        app->filter = {};
        chosen = all;
    }
    if (all) TreeView_Expand(app->tree, all, TVE_EXPAND);
    if (grabber) TreeView_Expand(app->tree, grabber, TVE_EXPAND);
    if (queues_root) TreeView_Expand(app->tree, queues_root, TVE_EXPAND);
    if (chosen) TreeView_SelectItem(app->tree, chosen);
    app->sidebar_rebuilding = false;
}
void refresh_grabber_tree(App* app) {
    if (app) app->refresh();
}

void open_grabber(App* app, const std::string& project_name = "") {
    static bool registered = [] {
        WNDCLASSW klass{};
        klass.lpfnWndProc = grabber_proc;
        klass.hInstance = GetModuleHandleW(nullptr);
        klass.hCursor = LoadCursorW(nullptr, IDC_ARROW);
        klass.hbrBackground = reinterpret_cast<HBRUSH>(COLOR_WINDOW + 1);
        klass.lpszClassName = L"MyDMNativeGrabber";
        return RegisterClassW(&klass) != 0;
    }();
    if (!registered) return;
    auto* state = new GrabberState();
    state->app = app;
    if (!project_name.empty()) {
        Store store(app->native_path);
        auto projects = load_grabber_projects(store);
        if (const auto* project =
                grabber_projects::find_project(projects, project_name)) {
            state->initial_project = wide(project->name);
            state->initial_url = wide(project->settings.url);
            state->initial_depth =
                grabber_projects::clamp_depth(project->settings.depth);
            state->initial_max_files =
                grabber_projects::normalize_max_files(
                    project->settings.max_files);
            state->files = project->files;
            state->initial_visited = project->visited;
        }
    }
    RECT area{};
    GetWindowRect(app->window, &area);
    HWND dialog = CreateWindowW(L"MyDMNativeGrabber", L"Site grabber",
        WS_OVERLAPPEDWINDOW, area.left + px_for(app->window, 40),
        area.top + px_for(app->window, 40), px_for(app->window, 856),
        px_for(app->window, 500),
        app->window, nullptr, GetModuleHandleW(nullptr), state);
    if (!dialog) {
        delete state;
        return;
    }
    // Track for tests/observability without keeping a strong reference.
    state->app->grabber_window = dialog;
    dialog_layout::fit(dialog, app->window, 840, 442, 96);
    theme_popup(dialog, app->dark_theme);
    ShowWindow(dialog, SW_SHOW);
}

// GUI poll for persisted File Info placeholders (Task 4): the native-host
// process commits 'awaiting' rows (prompt_kind='file_info') before acking;
// this UI thread polls the DB (WM_TIMER / WM_UPDATED), posts each row to the
// capture_prompt_service PromptRequestQueue, drains one, probes its size,
// and shows ui_dialogs::show_file_info_dialog. Outcomes apply through
// apply_prompt_outcome callbacks: start queues + starts THIS job only
// (request_start override), later persists paused, cancel deletes the
// placeholder. Remember persists category_paths. A duplicate check (the
// placeholder excluded, extra_taken_paths carrying its reservation) runs
// on the UI thread for start/later exactly as Python _check_duplicate runs
// after the File Info dialog.
// Name-keyed category folder resolution for the File Info dialog,
// mirroring Python _folder() (app/main.py:421-438): remembered path,
// then the category rule's folder under the base folder, with unsafe
// folders rejected to the base. (category_folder() routes by extension
// and is the wrong shape here.)
// Name-keyed folder for the File Info dialog, mirroring Python _folder()
// (app/main.py:421-438): a remembered path wins, then the category rule's
// folder (or the category name) under the base, and finally -- for an
// unknown or unsafe custom folder -- base\category. Every candidate is
// containment-checked against the download root.
std::string prompt_folder_for_category(
        App* app,
        const capture_prompt_service::CapturePromptSettingsModel& model,
        const std::string& category) {
    std::string cat = ui_parity::trim(category);
    if (auto remembered =
            capture_prompt_service::remembered_folder_for(model, cat);
        remembered && !remembered->empty()) {
        DWORD attributes = GetFileAttributesW(wide(*remembered).c_str());
        if (attributes != INVALID_FILE_ATTRIBUTES &&
            (attributes & FILE_ATTRIBUTE_DIRECTORY))
            return *remembered;
    }
    const std::wstring base = app->folder;
    if (cat.empty() || cat == "General") return utf8(base);
    Store store(app->native_path);
    std::wstring folder = category_named_folder(store, wide(cat));
    if (folder.empty()) folder = wide(cat);
    auto resolve = [&](const std::wstring& sub) -> std::wstring {
        if (sub.empty()) return L"";
        const bool absolute = (sub.size() > 2 && sub[1] == L':' &&
                               (sub[2] == L'\\' || sub[2] == L'/')) ||
                              sub.starts_with(L"\\\\");
        std::wstring resolved;
        if (!path_under_root(base, absolute ? sub : base + L"\\" + sub,
                             &resolved))
            return L"";
        return resolved;
    };
    std::wstring target = resolve(folder);
    if (!target.empty()) return utf8(target);
    target = resolve(wide(cat));
    return utf8(target.empty() ? base : target);
}

AwaitingPromptOutcome prompt_awaiting_file_info_row(
        App* app, Store& store, const Row& row,
        const RefreshProbeResult* offer) {
    AwaitingPromptOutcome outcome;
    auto model = load_prompt_settings(store);
    std::wstring dest_dir =
        row.path.substr(0, row.path.find_last_of(L'\\'));
    if (dest_dir.empty()) dest_dir = app->folder;
    if (auto remembered = capture_prompt_service::remembered_folder_for(
            model, utf8(row.category));
        remembered && !remembered->empty()) {
        std::wstring remembered_wide = wide(*remembered);
        DWORD attributes = GetFileAttributesW(remembered_wide.c_str());
        if (attributes != INVALID_FILE_ATTRIBUTES &&
            (attributes & FILE_ATTRIBUTE_DIRECTORY))
            dest_dir = remembered_wide;
    }
    ui_parity::CaptureForPrompt prompt;
    prompt.url = utf8(row.url);
    prompt.filename = utf8(row.filename);
    prompt.source_url = utf8(!row.source_url.empty()
        ? row.source_url : referer_from_headers(row.headers));
    prompt.referer = utf8(referer_from_headers(row.headers));
    prompt.description = utf8(row.description);
    prompt.tab_title = utf8(row.description);
    prompt.category = utf8(row.category);
    prompt.queue = utf8(row.queue.empty() ? L"Default" : row.queue);
    prompt.has_file_size = row.size > 0;
    prompt.file_size = row.size;
    prompt.has_dedicated_cookies =
        folded(row.headers).find(L"cookie:") != std::wstring::npos;
    ui_parity::CapturePromptDecision decision =
        ui_parity::decide_capture_prompt(
            prompt,
            capture_prompt_service::to_ui_parity_settings(
                model, utf8(app->folder), true),
            ui_parity::CaptureChannel::file_info,
            utf8(dest_dir), utf8(category_folder(store, row)));
    if (decision.action == ui_parity::CapturePromptAction::auto_reject) {
        // Never loop on a row the prompt cannot handle: park it paused
        // with the prompt cleared (still visible in the list).
        store.set_job_info(row.id, row.description, row.source_url,
                           row.category, row.created_at, L"paused",
                           L"", L"", L"", L"");
        return outcome;
    }
    if (!decision.prompt_required()) {
        // show_file_info was turned off after the placeholder was
        // committed: Python bypass auto-starts this one download.
        if (store.set_job_info(row.id, row.description, row.source_url,
                               row.category, row.created_at, L"queued",
                               L"", L"", L"", L"") &&
            store.request_start(row.id))
            outcome.auto_started = true;
        return outcome;
    }
    std::vector<std::string> category_choices = {
        "General", "Video", "Music", "Compressed", "Programs",
        "Documents", "Images"};
    if (std::find_if(category_choices.begin(), category_choices.end(),
                     [&](const std::string& value) {
                         return value == utf8(row.category);
                     }) == category_choices.end())
        category_choices.push_back(utf8(row.category));
    std::vector<std::string> queue_choices;
    for (const auto& info : store.queues())
        queue_choices.push_back(utf8(info.name));
    auto request_opt = capture_prompt_service::make_prompt_request(
        row.id, decision, category_choices, queue_choices);
    if (!request_opt) return outcome;
    if (!app->prompt_queue.post(
            *request_opt, static_cast<long long>(epoch_seconds())))
        return outcome;
    auto drained = app->prompt_queue.drain_one();
    if (!drained) return outcome;
    app->prompting_file_info = true;
    app->prompting_ids.insert(row.id);
    // The size is probed on a worker, never on the UI thread: the dialog
    // polls the service's result slot while it runs (Python does the
    // same with a thread + after(), app/main.py:464-499).
    std::shared_ptr<capture_prompt_service::ProbeResultSlot> probe_slot;
    if (drained->decision.fields.probe_size_on_prompt) {
        probe_slot =
            std::make_shared<capture_prompt_service::ProbeResultSlot>();
        ui_parity::PromptFields probe_fields = drained->decision.fields;
        std::wstring probe_url = row.url;
        // Size probe identity (Python FileInfoDialog._probe_size): the
        // job's captured Referer/Cookie plus the matching site login,
        // replayed same-origin only by probe_size_authenticated. Values
        // are copied so the detached worker never touches App or Row;
        // run_probe_callback invokes its callback synchronously in this
        // worker, so the by-reference captures below stay valid for the
        // whole call.
        ProbeReplay probe_replay =
            probe_replay_headers(app, row.url, row.headers);
        std::wstring probe_agent = app->user_agent;
        std::wstring probe_proxy_url = app->proxy_url;
        std::wstring probe_proxy_bypass = app->proxy_bypass;
        bool probe_trusted_manual = row.origin == L"manual";
        std::thread([probe_slot, probe_fields, probe_url, probe_replay,
                     probe_agent, probe_proxy_url, probe_proxy_bypass,
                     probe_trusted_manual] {
            capture_prompt_service::run_probe_callback(
                [&](const ui_parity::PromptFields&) {
                    capture_prompt_service::ProbeFacts facts;
                    long long probed = probe_size_authenticated(
                        probe_url, probe_replay, probe_agent,
                        probe_proxy_url, probe_proxy_bypass,
                        probe_trusted_manual);
                    if (probed > 0) {
                        facts.completed = true;
                        facts.size_bytes = probed;
                        facts.size_display =
                            ui_dialogs::format_size_display(probed);
                    }
                    return facts;
                },
                probe_fields, probe_slot);
        }).detach();
    }
    ui_dialogs::FileInfoDialogInput dialog_input =
        ui_dialogs::make_file_info_dialog_input(
            drained->decision, category_choices, queue_choices);
    dialog_input.show_queue_panel = model.show_queue_panel;
    dialog_input.poll_probed_size = [probe_slot](std::int64_t& bytes) {
        if (!probe_slot || !probe_slot->ready()) return false;
        bytes = probe_slot->get().size_bytes;
        return true;
    };
    dialog_input.folder_for_category =
        [app, model](const std::string& cat) {
            return prompt_folder_for_category(app, model, cat);
        };
    dialog_input.prompt_for_string =
        [](HWND parent, std::wstring& out) {
            return prompt_number(parent, L"", out, L"Category name:",
                                 L"New category");
        };
    if (dialog_input.fields.size_known &&
        dialog_input.fields.supplied_file_size > 0)
        dialog_input.size_display = ui_dialogs::format_size_display(
            dialog_input.fields.supplied_file_size);
    if (offer) {
        dialog_input.prompt_over_self =
            [app, offer, row, &outcome](HWND owner) {
                const bool yes =
                    offer->decision.kind == refresh_offer::Kind::name_differs
                    ? refresh_prompt_new_link(app, *offer, owner)
                    : refresh_prompt_restart(app, *offer, owner);
                if (yes) {
                    outcome.answer = RefreshOfferPromptAnswer::accepted;
                    return true;
                }
                outcome.answer = RefreshOfferPromptAnswer::declined;
                reject_refresh_row(app, row);
                return false;
            };
    }
    ui_dialogs::FileInfoDialogResult dialog_result =
        ui_dialogs::show_file_info_dialog(app->window, dialog_input);
    outcome.dialog_shown = true;
    if (dialog_result.overlay_handled) {
        app->prompt_queue.abandon(drained->sequence);
        app->prompting_file_info = false;
        app->prompting_ids.erase(row.id);
        return outcome;
    }
    if (probe_slot && probe_slot->ready()) {
        auto facts = probe_slot->get();
        if (facts.size_bytes > 0) {
            // Keep the probed size on the decision even though the
            // current Store API cannot persist it (see report).
            drained->decision.fields.size_known = true;
            drained->decision.fields.supplied_file_size =
                facts.size_bytes;
        }
    }
    ui_parity::CapturePromptChoice choice = dialog_result.choice;
    bool applied_start = false;
    if (choice == ui_parity::CapturePromptChoice::start ||
        choice == ui_parity::CapturePromptChoice::later) {
        auto preview = ui_dialogs::file_info_acceptance(
            drained->decision, dialog_result);
        std::wstring want_dir = wide(preview.dest_dir);
        if (want_dir.empty()) want_dir = dest_dir;
        std::wstring want_name =
            safe_download_name(wide(preview.final_filename));
        if (want_name.empty()) want_name = row.filename;
        std::wstring candidate = want_dir + L"\\" + want_name;
        std::vector<std::string> extra_taken = {
            utf8(row.path), utf8(row.path + L".part"),
            utf8(candidate + L".part")};
        std::wstring output;
        if (!resolve_manual_add_output(app->window, store, want_dir,
                                       want_name, row.url, output,
                                       row.id, extra_taken)) {
            choice = ui_parity::CapturePromptChoice::cancel;
        } else {
            dialog_result.edited.dest_path = utf8(output);
            dialog_result.edited.filename = utf8(output.substr(
                output.find_last_of(L"\\/") + 1));
        }
    }
    auto completed = app->prompt_queue.complete(
        drained->sequence, choice, dialog_result.edited,
        dialog_result.remember_checked);
    app->prompting_file_info = false;
    app->prompting_ids.erase(row.id);
    if (completed) {
        auto resolve_final_path =
            [&](const ui_parity::CaptureAcceptance& acceptance) {
                std::wstring fn = safe_download_name(
                    wide(acceptance.final_filename));
                if (fn.empty()) fn = row.filename;
                std::wstring dir = wide(acceptance.dest_dir);
                if (dir.empty()) dir = dest_dir;
                std::wstring candidate = dir + L"\\" + fn;
                if (candidate == row.path ||
                    (GetFileAttributesW(candidate.c_str()) ==
                         INVALID_FILE_ATTRIBUTES &&
                     GetFileAttributesW(
                         (candidate + L".part").c_str()) ==
                         INVALID_FILE_ATTRIBUTES &&
                     !store.path_in_use(candidate)))
                    return std::pair<std::wstring, std::wstring>{fn, candidate};
                std::wstring unique = unique_output(store, dir, fn);
                if (!unique.empty())
                    return std::pair<std::wstring, std::wstring>{
                        unique.substr(unique.find_last_of(L'\\') + 1),
                        unique};
                return std::pair<std::wstring, std::wstring>{fn, candidate};
            };
        capture_prompt_service::PromptOutcomeCallbacks callbacks;
        callbacks.on_start =
            [&](long long id,
                const ui_parity::CaptureAcceptance& acceptance) {
                auto [fn, path] = resolve_final_path(acceptance);
                bool ok = store.set_job_info(
                    id, wide(acceptance.description),
                    wide(acceptance.source_url_to_store),
                    wide(acceptance.category), 0, L"queued", fn, path,
                    wide(acceptance.queue), L"");
                // Stored headers (incl. dedicated cookies) are kept:
                // the dialog never edits them into a credential field.
                if (ok) ok = store.request_start(id);
                return ok;
            };
        callbacks.on_later =
            [&](long long id,
                const ui_parity::CaptureAcceptance& acceptance) {
                auto [fn, path] = resolve_final_path(acceptance);
                return store.set_job_info(
                    id, wide(acceptance.description),
                    wide(acceptance.source_url_to_store),
                    wide(acceptance.category), 0, L"paused", fn, path,
                    wide(acceptance.queue), L"");
            };
        callbacks.on_cancel = [&](long long id) {
            return store.remove(id);
        };
        callbacks.on_remember_category_path =
            [&](const std::string& category,
                const std::string& folder) {
                auto fresh = load_prompt_settings(store);
                if (!capture_prompt_service::store_remembered_path(
                        fresh, category, folder))
                    return false;
                return save_prompt_settings(store, fresh);
            };
        auto applied = capture_prompt_service::apply_prompt_outcome(
            *completed, callbacks);
        applied_start = choice ==
                        ui_parity::CapturePromptChoice::start &&
                    applied.callback_ok;
    }
    app->refresh();
    if (applied_start) app->queue_running = true;
    advance_queue(app);
    return outcome;
}

void prompt_for_awaiting_rows(App* app) {
    if (!app || app->prompting_file_info || !app->window) return;
    Store store(app->native_path);
    if (!store.valid()) return;
    std::vector<Row> awaiting = store.awaiting_prompt_rows();
    bool started_any = false;
    for (const Row& row : awaiting) {
        if (app->prompt_queue.contains(row.id) ||
            app->prompting_ids.count(row.id)) continue;
        // A refresh capture waits for its Yes/No claim, never a File Info
        // dialog that would start it as a separate download.
        if (refresh_wait_reserves(app, row.id, row)) continue;
        AwaitingPromptOutcome outcome =
            prompt_awaiting_file_info_row(app, store, row, nullptr);
        if (outcome.dialog_shown) return;  // one dialog per poll
        if (outcome.auto_started) started_any = true;
    }
    if (started_any) {
        app->refresh();
        advance_queue(app);
    }
}

// --- ui_windows wiring (Task 6): Options / Scheduler / Queues dialogs ----
// All three are shown from the UI thread (window_proc handlers / toolbar).
std::string json_object_text(const Json& object) {
    std::string out = "{";
    bool first = true;
    for (const auto& field : object.fields) {
        if (!first) out += ",";
        first = false;
        out += json_quote(field.first) + ":";
        out += field.second.type == Json::Type::string
            ? json_quote(field.second.text) : field.second.text;
        if (field.second.type == Json::Type::array) {
            out = "{invalid}";  // nested values are not expected in logins
            break;
        }
    }
    return out + "}";
}

// Python OptionsDialog._get_system_proxy (dialogs.py:284-300): read the
// per-user WinINET proxy and use it only when ProxyEnable is on. Never
// logs the value.
bool read_system_proxy(std::string& proxy_url) {
    HKEY key = nullptr;
    if (RegOpenKeyExW(HKEY_CURRENT_USER,
            L"Software\\Microsoft\\Windows\\CurrentVersion\\Internet Settings",
            0, KEY_READ, &key) != ERROR_SUCCESS)
        return false;
    DWORD enabled = 0, size = sizeof(enabled), type = 0;
    bool on = RegQueryValueExW(key, L"ProxyEnable", nullptr, &type,
                              reinterpret_cast<LPBYTE>(&enabled),
                              &size) == ERROR_SUCCESS && type == REG_DWORD &&
                              size == sizeof(enabled) && enabled != 0;
    wchar_t server[2048]{};
    DWORD server_size = sizeof(server);
    bool has_server = RegQueryValueExW(
        key, L"ProxyServer", nullptr, &type,
        reinterpret_cast<LPBYTE>(server), &server_size) == ERROR_SUCCESS &&
        type == REG_SZ && server_size >= sizeof(wchar_t) &&
        server_size % sizeof(wchar_t) == 0 &&
        server[server_size / sizeof(wchar_t) - 1] == L'\0';
    RegCloseKey(key);
    if (!on || !has_server || !server[0]) return false;
    proxy_url = utf8(server);
    return !proxy_url.empty();
}

void open_options_dialog(App* app) {
    Store store(app->native_path);
    if (!store.valid()) return;
    auto prompt_model = load_prompt_settings(store);
    ui_windows::OptionsWindowInput input;
    auto& parity = input.parity;
    parity.max_concurrent = app->max_concurrent;
    {
        long long threads = number(store.setting("threads"));
        parity.threads = threads > 0 ? threads : app->default_threads;
    }
    parity.global_speed_bytes = number(store.setting("global_speed"));
    parity.speed_limiter_on = store.setting("speed_limiter_on") != L"0";
    {
        Json rules;
        std::string text = utf8(store.setting("host_threads"));
        if (!text.empty() && JsonParser(text).parse(rules) &&
            rules.type == Json::Type::object) {
            std::map<std::string, std::int64_t> hosts;
            for (const auto& field : rules.fields)
                hosts[field.first] = static_cast<long long>(
                    std::strtod(field.second.text.c_str(), nullptr));
            parity.host_threads = std::move(hosts);
        }
    }
    parity.download_dir = utf8(app->folder);
    parity.temp_dir = utf8(app->temp_dir);
    // The Python dialog's OK rule requires both folders (dialogs.py:362-365).
    // The native "empty temp = destination folder" option is retained as a
    // checkbox in the Advanced dialog.
    parity.temp_dir_required = store.setting("allow_empty_chunk_folder") != L"1";
    parity.proxy_url = utf8(app->proxy_url);
    parity.proxy_bypass = utf8(app->proxy_bypass.empty()
        ? std::wstring(L"localhost;127.0.0.1") : app->proxy_bypass);
    parity.manual_user_agent = utf8(store.setting("manual_user_agent"));
    if (parity.manual_user_agent.empty())
        parity.manual_user_agent = utf8(app->user_agent);
    parity.theme = app->dark_theme ? "dark" : "light";
    {
        std::wstring view = store.setting("progress_view");
        parity.progress_view = view.empty() ? "normal" : utf8(view);
    }
    parity.categories_json = utf8(store.setting("categories"));
    parity.show_file_info = prompt_model.show_file_info;
    parity.show_completion_notification = app->completion_notifications;
    input.launch_on_startup = store.setting("launch_on_startup") == L"1";
    input.clipboard_monitor = store.setting("clipboard_monitor") != L"0";
    {
        std::wstring force = store.setting("force_key");
        std::wstring prevent = store.setting("prevent_key");
        input.force_key = force.empty() ? "ctrl" : utf8(force);
        input.prevent_key = prevent.empty() ? "alt" : utf8(prevent);
    }
    input.minimize_to_tray = store.setting("minimize_to_tray") == L"1";
    input.allowed_extensions = utf8(store.setting("allowed_extensions"));
    input.blocked_sites = utf8(store.setting("blocked_sites"));
    input.blocked_urls = utf8(store.setting("blocked_urls"));
    input.remember_category = prompt_model.remember_category;
    input.server_file_date = store.setting("server_file_date") == L"1";
    input.show_queue_panel = prompt_model.show_queue_panel;
    input.ignore_last_modified =
        store.setting("ignore_last_modified") == L"1";
    {
        long long speed = number(store.setting("default_speed_limit"));
        if (speed > 0) input.per_job_default_speed_bytes = speed;
    }
    const auto sounds = resolve_sound_settings(store);
    input.sound_completed = sounds.completed;
    input.sound_error = sounds.error;
    // Site Logins: URL/user rows in the dialog; the DPAPI-backed entries
    // live in site_logins_v1. Add… prompts URL, user and a masked password
    // exactly like dialogs.py:302-318, protects the password immediately
    // and keeps it only in this local working copy. Mirror changes by row
    // index, not (url,user): removing and re-adding can change the password.
    auto entries = load_site_logins(store);
    for (const auto& entry : credential_store::list_public(entries))
        input.site_logins.emplace_back(entry.url, entry.user);
    input.system_proxy = read_system_proxy;
    input.remove_login = [&](std::size_t row) {
        if (row < entries.size()) entries.erase(entries.begin() + row);
    };
    input.prompt_login =
        [&](std::vector<std::pair<std::string, std::string>>& rows) {
            HWND owner = GetLastActivePopup(app->window);
            std::wstring url, user, password;
            if (!prompt_number(owner, L"", url,
                               L"Site URL (https://example.com):",
                               L"Site login"))
                return false;
            if (url.empty()) return false;  // dialogs.py:303-305
            if (!prompt_number(owner, L"", user, L"User name:",
                               L"Site login"))
                return false;  // dialogs.py:306-308
            if (!prompt_number(owner, L"", password, L"Password:",
                               L"Site login", true))
                return false;  // dialogs.py:309-311
            std::string user_text = utf8(user);
            std::string password_text = utf8(password);
            SecureZeroMemory(password.data(), password.size() * sizeof(wchar_t));
            auto blob = credential_store::make_blob(user_text, password_text);
            SecureZeroMemory(password_text.data(), password_text.size());
            if (!blob.ok()) {  // dialogs.py:313-316
                MessageBoxW(owner,
                    L"Credentials could not be protected on this system.",
                    L"Site login", MB_OK | MB_ICONERROR);
                return false;
            }
            entries.push_back({utf8(url), user_text, std::move(blob.value)});
            rows.emplace_back(utf8(url), user_text);
            return true;
        };
    ui_windows::OptionsDialogResult result =
        ui_windows::show_options_dialog(app->window, input);
    if (!result.accepted || !result.validation.valid()) return;
    const auto& n = result.validation.normalized;
    const auto& v = result.values;
    auto set = [&](const char* key, const std::wstring& value) {
        store.set_setting(key, value);
    };
    auto set_text = [&](const char* key, const std::string& value) {
        set(key, wide(value));
    };
    set("max_concurrent", std::to_wstring(n.max_concurrent));
    set("threads", std::to_wstring(n.threads));
    set("global_speed", std::to_wstring(n.global_speed_bytes));
    set("speed_limiter_on", n.speed_limiter_on ? L"1" : L"0");
    {
        std::string text = "{";
        bool first = true;
        for (const auto& entry : n.host_threads) {
            if (!first) text += ",";
            first = false;
            text += json_quote(entry.first) + ":" +
                    std::to_string(entry.second);
        }
        set_text("host_threads", text + "}");
    }
    set_text("download_dir", n.download_dir);
    set_text("temp_dir", n.temp_dir);
    set_text("allow_empty_chunk_folder", v.parity.temp_dir_required ? "0" : "1");
    set_text("proxy_url", n.proxy_url);
    set_text("proxy_bypass", n.proxy_bypass);
    set_text("manual_user_agent", n.manual_user_agent);
    set_text("theme", n.theme);
    set_text("progress_view", n.progress_view);
    set_text("categories", n.categories_json);
    set_text("show_file_info", n.show_file_info ? "1" : "0");
    set_text("show_completion_notifications",
             n.show_completion_notification ? "1" : "0");
    set_text("show_completion_notification",
             n.show_completion_notification ? "1" : "0");
    set_text("show_queue_panel", v.show_queue_panel ? "1" : "0");
    set_text("remember_category", v.remember_category ? "1" : "0");
    set_text("allowed_extensions", v.allowed_extensions);
    set_text("blocked_sites", v.blocked_sites);
    set_text("blocked_urls", v.blocked_urls);
    set_text("launch_on_startup", v.launch_on_startup ? "1" : "0");
    set_text("clipboard_monitor", v.clipboard_monitor ? "1" : "0");
    set_text("force_key", v.force_key);
    set_text("prevent_key", v.prevent_key);
    set_text("minimize_to_tray", v.minimize_to_tray ? "1" : "0");
    set_text("server_file_date", v.server_file_date ? "1" : "0");
    set_text("ignore_last_modified", v.ignore_last_modified ? "1" : "0");
    set_text("sound_completed", v.sound_completed);
    set_text("sound_error", v.sound_error);
    set_text("sounds", std::string("{\"completed\":") +
                 json_quote(v.sound_completed) + ",\"error\":" +
                 json_quote(v.sound_error) + "}");
    set("default_speed_limit", v.per_job_default_speed_bytes
        ? std::to_wstring(*v.per_job_default_speed_bytes) : L"");
    {
        // Commit only after OK; public metadata comes from the same rows.
        std::string public_json = "[";
        bool first = true;
        for (const auto& row : entries) {
            if (!first) public_json += ",";
            first = false;
            public_json += "{\"url\":" + json_quote(row.url) +
                           ",\"user\":" + json_quote(row.user) + "}";
        }
        set_text(credential_store::kSettingsKey,
                 credential_store::encode_entries_blob(entries));
        set_text("site_logins", public_json + "]");
        app->site_logins = entries;
    }
    {
        auto fresh = load_prompt_settings(store);
        fresh.show_file_info = n.show_file_info;
        fresh.show_queue_panel = v.show_queue_panel;
        fresh.remember_category = v.remember_category;
        save_prompt_settings(store, fresh);
    }
    // Re-apply like Python App.settings (app/main.py:3309-3344): folders,
    // proxy, limiter, theme, threads default for new jobs.
    app->folder = wide(n.download_dir);
    CreateDirectoryW(app->folder.c_str(), nullptr);
    app->temp_dir = wide(n.temp_dir);
    app->use_server_date = v.server_file_date;
    app->ignore_last_modified = v.ignore_last_modified;
    {
        DWORD attributes = app->temp_dir.empty() ? INVALID_FILE_ATTRIBUTES
            : GetFileAttributesW(app->temp_dir.c_str());
        if (attributes == INVALID_FILE_ATTRIBUTES ||
            !(attributes & FILE_ATTRIBUTE_DIRECTORY))
            app->temp_dir.clear();
    }
    app->proxy_url = wide(n.proxy_url);
    app->proxy_bypass = wide(n.proxy_bypass);
    app->user_agent = n.manual_user_agent.empty()
        ? std::wstring(L"MyDM Native Preview/0.1")
        : wide(n.manual_user_agent);
    app->limiter.set_global(double(n.effective_global_speed_bytes));
    app->limiter.wake_global();
    app->dark_theme = n.theme != "light";
    app->completion_notifications = n.show_completion_notification;
    app->max_concurrent = int(n.max_concurrent);
    app->default_threads = int(n.threads);
    if (HMENU menu = GetMenu(app->window)) {
        CheckMenuItem(menu, ID_COMPLETION_NOTIFICATIONS, MF_BYCOMMAND |
            (app->completion_notifications ? MF_CHECKED : MF_UNCHECKED));
        CheckMenuItem(menu, ID_THEME_DARK, MF_BYCOMMAND |
            (app->dark_theme ? MF_UNCHECKED : MF_CHECKED));
    }
    if (app->concurrency_menu)
        CheckMenuRadioItem(app->concurrency_menu, ID_CONCURRENCY_FIRST,
                           ID_CONCURRENCY_LAST,
                           ID_CONCURRENCY_FIRST + app->max_concurrent - 1,
                           MF_BYCOMMAND);
    apply_theme(app);
    app->refresh();
    advance_queue(app);
}

ui_windows::SchedulerDialogInput build_scheduler_input(
        App* app, const std::wstring& selected) {
    ui_windows::SchedulerDialogInput input;
    input.selected_queue = utf8(selected);
    // One read-only snapshot per tick. The main list's 2,000-row history
    // limit would omit queue members required by reorder_jobs.
    sqlite3* db = nullptr;
    if (!sql.ready() || sql.sqlite3_open_v2(utf8(app->native_path).c_str(),
            &db, SQLITE_OPEN_READONLY, nullptr) != SQLITE_OK) {
        if (db) sql.sqlite3_close(db);
        return input;
    }
    sqlite3_stmt* st = nullptr;
    const char* query =
        "SELECT q.name,q.running,q.max_active,q.max_retries,q.schedule_json,"
        "j.id,j.filename,j.status,j.size FROM native_queues q "
        "LEFT JOIN native_jobs j ON j.queue=q.name AND j.status!='completed' "
        "ORDER BY q.name,CASE WHEN j.status IN ('downloading','probing') THEN 0 "
        "WHEN j.status='error' THEN 2 ELSE 1 END,"
        "COALESCE(j.queue_position,9223372036854775807),j.id";
    auto read_queue = [&](const std::string& name) {
        std::string json = text(st, 4);
        auto data = ui_windows::scheduler_queue_from_json(
            name, sql.sqlite3_column_int64(st, 1) != 0,
            int(sql.sqlite3_column_int64(st, 2)), int(sql.sqlite3_column_int64(st, 3)), json);
        Json schedule;
        if (JsonParser(json).parse(schedule) &&
            schedule.type == Json::Type::object) {
            const Json* startup = schedule.get("start_on_startup");
            data.start_on_startup = startup &&
                startup->type == Json::Type::boolean &&
                startup->text == "true";
            const Json* sync = schedule.get("sync_enabled");
            data.sync_enabled = sync && sync->type == Json::Type::boolean &&
                                sync->text == "true";
            const Json* interval = schedule.get("sync_interval");
            if (interval) {
                long long value = static_cast<long long>(
                    std::strtod(interval->text.c_str(), nullptr));
                if (value > 0) data.sync_interval = int(value);
            }
        }
        input.queues.push_back(std::move(data));
    };
    if (sql.sqlite3_prepare_v2(db, query, -1, &st, nullptr) == SQLITE_OK) {
        int rc;
        while ((rc = sql.sqlite3_step(st)) == SQLITE_ROW) {
            auto name = text(st, 0);
            if (input.queues.empty() || input.queues.back().name != name)
                read_queue(name);
            if (sql.sqlite3_column_type(st, 5) == 5) continue; // empty queue
            input.queues.back().jobs.push_back({
                sql.sqlite3_column_int64(st, 5), text(st, 6), text(st, 7),
                utf8(format_bytes(sql.sqlite3_column_int64(st, 8)))});
        }
        if (rc != SQLITE_DONE) input.queues.clear(); // never publish a partial order
    }
    if (st) sql.sqlite3_finalize(st);
    sql.sqlite3_close(db);
    return input;
}

bool delete_queue_from_ui(App* app, Store& store, const std::wstring& name,
                          bool move_to_main) {
    if (!store.delete_queue(name, move_to_main ? L"Default" : L"")) return false;
    // Only signal workers after the move/unassignment has committed.
    std::lock_guard<std::mutex> lock(app->jobs_mutex);
    for (auto& entry : app->jobs) {
        if (entry.second->queue != name) continue;
        if (move_to_main) entry.second->queue = L"Default";
        else entry.second->stop->store(true);
    }
    return true;
}

void open_scheduler_dialog(App* app, const std::wstring& queue_name) {
    Store probe(app->native_path);
    if (!probe.valid()) return;
    std::wstring target = queue_name.empty() ? L"Default" : queue_name;
    ui_windows::SchedulerDialogInput input =
        build_scheduler_input(app, target);
    if (input.queues.empty()) return;
    input.refresh_queues = [app]() {
        return build_scheduler_input(app, L"").queues;
    };
    auto to_long_long = [](const std::vector<std::int64_t>& ids) {
        std::vector<long long> out;
        out.reserve(ids.size());
        for (std::int64_t id : ids) out.push_back(static_cast<long long>(id));
        return out;
    };
    // Scheduler removal detaches even from Main. Reassigning to Default
    // instead would make those files reappear on the next refresh.
    auto detach = [app](Store& store, const std::wstring& name,
                        const std::vector<long long>& ids) {
        for (auto id : ids) if (app->is_running(id)) return false;
        if (!store.remove_jobs_from_queue(name, ids)) return false;
        for (auto id : ids) app->resume_override.erase(id);
        return true;
    };
    // One queue apply, preserving the prior single-queue behaviour: fresh
    // running lookup, clamped save_queue, merged schedule JSON with the
    // startup/sync extras injected, then removals and reorder.
    auto apply_one = [&](const std::wstring& name, int limit, int retries,
                         const std::string& schedule_json, bool startup,
                         bool sync, int interval,
                         const std::vector<long long>& remove_ids,
                         const std::vector<long long>& reorder_ids) {
        Store store(app->native_path);
        if (!store.valid() || !store.exec("BEGIN IMMEDIATE")) return false;
        std::optional<bool> running;
        for (const auto& info : store.queues())
            if (info.name == name) running = info.running;
        if (!running || !store.save_queue(name, std::clamp(limit, 1, 16), *running,
                                           ui_windows::clamp_queue_retries(retries))) {
            store.exec("ROLLBACK");
            return false;
        }
        std::string merged = schedule_json;
        {
            std::string extra;
            if (startup) extra += ",\"start_on_startup\":true";
            if (sync) extra += ",\"sync_enabled\":true";
            if (interval != 3600)
                extra += ",\"sync_interval\":" + std::to_string(interval);
            if (!extra.empty() && merged.size() > 1 && merged.back() == '}')
                merged = merged.substr(0, merged.size() - 1) + extra + "}";
        }
        // The dialog's sync_enabled choice also persists the queue kind, so
        // the recheck engine and the UI can never disagree.
        if (!store.set_queue_schedule(name, wide(merged)) ||
            !store.set_queue_sync(name, sync) || !store.exec("COMMIT")) {
            store.exec("ROLLBACK");
            return false;
        }
        std::unordered_set<long long> removed;
        if (!remove_ids.empty()) {
            if (!detach(store, name, remove_ids)) return false;
            for (long long id : remove_ids) removed.insert(id);
        }
        if (!reorder_ids.empty()) {
            std::vector<long long> ids;
            for (long long id : reorder_ids)
                if (!removed.count(id)) ids.push_back(id);
            if (!ids.empty() && !store.reorder_jobs(name, ids)) return false;
        }
        return true;
    };
    input.start_queue = [app](const std::string& name) {
        return start_queue_named(app, wide(name));
    };
    input.stop_queue = [app](const std::string& name) {
        return stop_queue_named(app, wide(name));
    };
    input.create_queue = [app](const std::string& name, int limit,
                               int retries) {
        Store store(app->native_path);
        if (!store.valid()) return false;
        return store.save_queue(wide(name), std::clamp(limit, 1, 16), false,
                                ui_windows::clamp_queue_retries(retries));
    };
    input.delete_queue = [app](const std::string& name, bool move) {
        Store store(app->native_path);
        if (!store.valid()) return false;
        return delete_queue_from_ui(app, store, wide(name), move);
    };
    input.apply_queue = [&apply_one](const ui_windows::SchedulerQueueData& data) {
        std::string json, error;
        if (!ui_windows::build_schedule_json(data.schedule, json, error))
            return false;
        return apply_one(wide(data.name), data.limit, data.retries, json,
                         data.start_on_startup, data.sync_enabled,
                         data.sync_interval, {}, {});
    };
    input.remove_jobs = [app, &to_long_long, &detach](
                            const std::string& name,
                            const std::vector<std::int64_t>& ids) {
        Store store(app->native_path);
        if (!store.valid()) return false;
        return detach(store, wide(name), to_long_long(ids));
    };
    input.reorder_jobs = [app, &to_long_long](
                             const std::string& name,
                             const std::vector<std::int64_t>& ids) {
        Store store(app->native_path);
        if (!store.valid()) return false;
        return store.reorder_jobs(wide(name), to_long_long(ids));
    };
    input.prompt_text = [app](const std::string& caption,
                              const std::string& title, std::wstring& out) {
        return prompt_number(GetLastActivePopup(app->window), L"", out, wide(caption),
                             wide(title));
    };
    input.confirm_delete = [app](const std::string& name) {
        std::wstring body = L"Delete \x201C" + wide(name) +
            L"\x201D?\n\nYes: move its downloads to the Main download queue.\n"
            L"No: leave them paused and unassigned.\n"
            L"Cancel: keep the queue.\n\n"
            L"Files and chunks are always kept.";
        int answer = MessageBoxW(GetLastActivePopup(app->window), body.c_str(), L"Delete queue",
                                 MB_YESNOCANCEL | MB_ICONQUESTION);
        if (answer == IDYES) return 1;
        if (answer == IDNO) return 0;
        return -1;
    };
    input.confirm_remove_jobs = [app](int) {
        int answer = MessageBoxW(
            GetLastActivePopup(app->window),
            L"Remove the selected download(s) from this queue?\n"
            L"The downloads and any partial files are kept.",
            L"Remove from queue", MB_YESNO | MB_ICONQUESTION);
        return answer == IDYES;
    };
    bool callbacks_used = static_cast<bool>(input.apply_queue);
    ui_windows::SchedulerDialogResult result =
        ui_windows::show_scheduler_dialog(app->window, input);
    // Buffered intents stay empty in callback mode, so processing them
    // only when non-empty is safe either way.
    for (const auto& apply : result.queue_applies) {
        apply_one(wide(apply.name), apply.limit, apply.retries,
                  apply.schedule_json, apply.start_on_startup,
                  apply.sync_enabled, apply.sync_interval,
                  to_long_long(apply.remove_from_queue_ids),
                  to_long_long(apply.reorder_job_ids));
    }
    for (const auto& added : result.added_queues) {
        Store store(app->native_path);
        if (store.valid())
            store.save_queue(wide(added.name),
                             std::clamp(added.limit, 1, 16), false,
                             ui_windows::clamp_queue_retries(added.retries));
    }
    for (const auto& removal : result.removed_queues) {
        Store store(app->native_path);
        if (store.valid())
            delete_queue_from_ui(app, store, wide(removal.name),
                                 removal.move_members_to_default);
    }
    for (const std::string& name : result.start_requests)
        start_queue_named(app, wide(name));
    for (const std::string& name : result.stop_requests)
        stop_queue_named(app, wide(name));
    // Legacy single-queue fields remain a no-callbacks compatibility path.
    if (!callbacks_used && result.queue_applies.empty() && result.accepted) {
        std::wstring name = wide(result.queue_name);
        if (name.empty()) name = target;
        apply_one(name, result.limit, result.retries, result.schedule_json,
                  result.start_on_startup, result.sync_enabled,
                  result.sync_interval, to_long_long(result.remove_from_queue_ids),
                  to_long_long(result.reorder_job_ids));
    }
    if (result.changed) {
        app->refresh();
        advance_queue(app);
    }
}

void open_queues_manager_dialog(App* app) {
    Store store(app->native_path);
    if (!store.valid()) return;
    std::vector<Row> all_rows = store.rows();
    ui_windows::QueuesManagerInput input;
    for (const auto& info : store.queues()) {
        ui_windows::QueueManagerRow row;
        row.name = utf8(info.name);
        row.limit = info.max_active;
        row.retries = info.max_retries;
        row.running = info.running;
        Json schedule;
        if (JsonParser(utf8(info.schedule)).parse(schedule) &&
            schedule.type == Json::Type::object) {
            const Json* enabled = schedule.get("enabled");
            row.scheduled = enabled && enabled->type == Json::Type::boolean &&
                            enabled->text == "true";
        }
        for (const Row& job : all_rows)
            if (!job.legacy && job.queue == info.name) ++row.file_count;
        input.queues.push_back(std::move(row));
    }
    ui_windows::QueuesManagerResult result =
        ui_windows::show_queues_manager_dialog(app->window, input);
    if (!result.accepted) return;
    for (const auto& removal : result.removals)
        delete_queue_from_ui(app, store, wide(removal.name),
                             removal.move_members_to_default);
    for (const auto& rename : result.renames)
        store.rename_queue(wide(rename.from), wide(rename.to));
    for (const auto& added : result.added_queues)
        store.save_queue(wide(added.name), added.limit, false, added.retries);
    for (const auto& row : result.queues) {
        bool running = row.running;
        for (const auto& info : store.queues())
            if (utf8(info.name) == row.name) running = info.running;
        store.save_queue(wide(row.name), row.limit, running, row.retries);
    }
    app->refresh();
    advance_queue(app);
}

// Double-click / Return action dispatch (Task 7): persisted
// double_click_action setting ("properties" default, Python app/main.py:148;
// "file"/"folder"/"nothing" from the On Double click submenu).
void run_double_click_action(App* app) {
    if (!app || !app->window) return;
    if (app->double_click_action == L"file")
        SendMessageW(app->window, WM_COMMAND, ID_OPEN, 0);
    else if (app->double_click_action == L"folder")
        SendMessageW(app->window, WM_COMMAND, ID_FOLDER, 0);
    else if (app->double_click_action == L"properties")
        SendMessageW(app->window, WM_COMMAND, ID_PROPERTIES, 0);
    // "nothing": deliberately no action.
}

// ---------------------------------------------------------------------------
// Stage-L wiring for ui_dialogs2.h dialogs (Batch/Properties/Columns/
// Toolbar/Category/Font/Export/Import/Help) plus updater orchestration.
// ---------------------------------------------------------------------------
std::string read_file_bytes(const std::wstring& path) {
    HANDLE file = CreateFileW(path.c_str(), GENERIC_READ, FILE_SHARE_READ,
                              nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL,
                              nullptr);
    if (file == INVALID_HANDLE_VALUE) return {};
    std::string out;
    char buffer[16384];
    DWORD count = 0;
    while (ReadFile(file, buffer, sizeof(buffer), &count, nullptr) && count)
        out.append(buffer, count);
    CloseHandle(file);
    return out;
}
bool write_file_bytes(const std::wstring& path, const std::string& bytes) {
    HANDLE file = CreateFileW(path.c_str(), GENERIC_WRITE, 0, nullptr,
                              CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (file == INVALID_HANDLE_VALUE) return false;
    DWORD written = 0;
    BOOL ok = bytes.empty() ||
        (WriteFile(file, bytes.data(), DWORD(bytes.size()), &written, nullptr) &&
         written == bytes.size());
    CloseHandle(file);
    return ok != FALSE;
}
std::wstring clipboard_text() {
    if (!OpenClipboard(nullptr)) return L"";
    HANDLE handle = GetClipboardData(CF_UNICODETEXT);
    if (!handle) { CloseClipboard(); return L""; }
    const wchar_t* text = static_cast<const wchar_t*>(GlobalLock(handle));
    std::wstring out = text ? text : L"";
    if (text) GlobalUnlock(handle);
    CloseClipboard();
    return out;
}
struct BatchAddItem {
    std::string url, category = "General", queue = "Default";
    std::string source_url, description, dest_dir;
};
// Shared enqueue loop for Batch/Import/Drop: duplicate-checked via
// resolve_manual_add_output (Python _check_duplicate), paused unless
// start_now (then queued through the scheduler like add_from_input).
int add_batch_items(App* app, const std::vector<BatchAddItem>& items,
                    bool start_now) {
    Store store(app->native_path);
    int added = 0;
    std::vector<std::string> batch_taken;
    for (const auto& item : items) {
        std::wstring url = wide(item.url);
        if (!valid_url(url)) continue;
        std::wstring filename = filename_from_url(url);
        std::wstring folder;
        if (item.dest_dir.empty()) {
            // Same category destination policy as the other add paths.
            if (!category_destination(store, app->folder, filename,
                                      wide(item.category.empty()
                                          ? "General" : item.category),
                                      url, 0, folder))
                continue;
        } else {
            folder = wide(item.dest_dir);
        }
        std::wstring output;
        if (!resolve_manual_add_output(app->window, store, folder, filename,
                                       url, output, 0, batch_taken))
            continue;
        Row row;
        row.origin = L"manual";
        row.url = url;
        row.path = output;
        row.filename = output.substr(output.find_last_of(L'\\') + 1);
        row.threads = app->default_threads;
        row.queue = wide(item.queue.empty() ? "Default" : item.queue);
        row.category = wide(item.category.empty() ? "General" : item.category);
        row.source_url = wide(item.source_url);
        row.description = wide(item.description);
        store.insert_queue_ignore(utf8(row.queue),
                                  std::max(1, app->max_concurrent), false);
        long long id = store.add(row);
        if (!id) continue;
        ++added;
        batch_taken.push_back(utf8(row.path));
        batch_taken.push_back(utf8(row.path + L".part"));
        if (start_now) {
            store.update(id, "queued", 0, 0);
            app->queue_running = true;
        }
    }
    if (added) {
        app->refresh();
        if (start_now) advance_queue(app);
    }
    return added;
}
void open_batch_dialog(App* app, const std::string& clipboard = "") {
    ui_dialogs2::BatchDialogInput input;
    input.urls_text = clipboard;
    for (const auto& info : app->queues)
        input.queue_choices.push_back(utf8(info.name));
    if (input.queue_choices.empty()) input.queue_choices.push_back("Default");
    input.queue = input.queue_choices.front();
    auto result = ui_dialogs2::show_batch_dialog(app->window, input);
    if (!result.accepted) return;
    std::vector<BatchAddItem> items;
    for (const std::string& url : result.urls) {
        BatchAddItem item;
        item.url = url;
        item.category = result.category;
        item.queue = result.queue;
        items.push_back(item);
    }
    int added = add_batch_items(app, items, result.start_now);
    SetWindowTextW(app->status,
        (L"Added " + std::to_wstring(added) + L" download(s)").c_str());
}
void export_jobs_dialog(App* app, bool json_format) {
    Store store(app->native_path);
    std::vector<ui_dialogs2::ExportJob> jobs;
    for (const Row& row : store.rows()) {
        ui_dialogs2::ExportJob job;
        job.url = utf8(row.url);
        job.filename = utf8(row.filename);
        size_t slash = row.path.find_last_of(L'\\');
        job.dest_dir = utf8(slash == std::wstring::npos
            ? row.path : row.path.substr(0, slash));
        job.category = utf8(row.category);
        job.description = utf8(row.description);
        job.source_url = utf8(row.source_url);
        job.queue = utf8(row.queue.empty() ? L"Default" : row.queue);
        jobs.push_back(std::move(job));
    }
    std::vector<wchar_t> chosen(4096, L'\0');
    OPENFILENAMEW chooser{};
    chooser.lStructSize = sizeof(chooser);
    chooser.hwndOwner = app->window;
    chooser.lpstrFilter =
        L"Text files\0*.txt\0MyDM files\0*.json\0All files\0*.*\0";
    chooser.lpstrFile = chosen.data();
    chooser.nMaxFile = DWORD(chosen.size());
    chooser.lpstrInitialDir = app->folder.c_str();
    chooser.lpstrTitle = L"Export downloads";
    chooser.lpstrDefExt = json_format ? L"json" : L"txt";
    chooser.nFilterIndex = json_format ? 2 : 1;
    chooser.Flags = OFN_PATHMUSTEXIST | OFN_NOCHANGEDIR | OFN_OVERWRITEPROMPT;
    if (!GetSaveFileNameW(&chooser)) return;
    std::string text = json_format
        ? ui_dialogs2::export_jobs_json(jobs)
        : ui_dialogs2::export_jobs_text(jobs);
    if (!write_file_bytes(chosen.data(), text))
        MessageBoxW(app->window, L"Could not write the export file.",
                    L"MyDM", MB_ICONERROR);
}
void import_jobs_dialog(App* app, bool json_format) {
    std::vector<wchar_t> chosen(4096, L'\0');
    OPENFILENAMEW chooser{};
    chooser.lStructSize = sizeof(chooser);
    chooser.hwndOwner = app->window;
    chooser.lpstrFilter =
        L"Text files\0*.txt\0MyDM files\0*.json\0All files\0*.*\0";
    chooser.lpstrFile = chosen.data();
    chooser.nMaxFile = DWORD(chosen.size());
    chooser.lpstrInitialDir = app->folder.c_str();
    chooser.lpstrTitle = L"Import downloads";
    chooser.nFilterIndex = json_format ? 2 : 1;
    chooser.Flags = OFN_FILEMUSTEXIST | OFN_PATHMUSTEXIST | OFN_NOCHANGEDIR;
    if (!GetOpenFileNameW(&chooser)) return;
    std::string text = read_file_bytes(chosen.data());
    auto parsed = json_format ? ui_dialogs2::import_jobs_json(text)
                              : ui_dialogs2::import_jobs_text(text);
    if (!parsed.error.empty()) {
        MessageBoxW(app->window, wide(parsed.error).c_str(), L"MyDM",
                    MB_ICONERROR);
        return;
    }
    std::vector<BatchAddItem> items;
    for (const auto& entry : parsed.entries) {
        auto resolved = ui_dialogs2::resolve_import_entry(entry);
        BatchAddItem item;
        item.url = resolved.url;
        item.category = resolved.category;
        item.queue = resolved.queue;
        item.source_url = resolved.source_url;
        item.description = resolved.description;
        item.dest_dir = resolved.dest_dir;
        items.push_back(item);
    }
    int added = add_batch_items(app, items, false);
    SetWindowTextW(app->status,
        wide(ui_dialogs2::import_status_text(added)).c_str());
}
// File Properties move/open seams (ui_dialogs2 FilePropertiesInput).
struct PropertiesCtx {
    App* app;
    Row row;
};
bool properties_move(void* ctx, std::string& new_path) {
    auto* state = static_cast<PropertiesCtx*>(ctx);
    App* app = state->app;
    Row row = state->row;
    std::wstring dest_dir =
        row.path.substr(0, row.path.find_last_of(L'\\'));
    std::vector<wchar_t> chosen(4096, L'\0');
    std::wstring seed = row.path;
    wcscpy_s(chosen.data(), chosen.size(), seed.c_str());
    OPENFILENAMEW chooser{};
    chooser.lStructSize = sizeof(chooser);
    chooser.hwndOwner = app->window;
    chooser.lpstrFilter = L"All files\0*.*\0";
    chooser.lpstrFile = chosen.data();
    chooser.nMaxFile = DWORD(chosen.size());
    chooser.lpstrInitialDir = dest_dir.c_str();
    chooser.lpstrTitle = L"Move download";
    chooser.Flags = OFN_PATHMUSTEXIST | OFN_NOCHANGEDIR | OFN_OVERWRITEPROMPT;
    if (!GetSaveFileNameW(&chooser)) return false;
    std::wstring picked = chosen.data();
    Store store(app->native_path);
    if (folded(picked) == folded(row.path)) return false;
    if (GetFileAttributesW(picked.c_str()) != INVALID_FILE_ATTRIBUTES ||
        store.path_in_use(picked)) {
        MessageBoxW(app->window, L"The destination file already exists.",
                    L"MyDM", MB_ICONERROR);
        return false;
    }
    bool ok = true;
    if (row.status == L"completed") {
        std::wstring move_detail;
        ok = move_file_across_volumes(row.path, picked, move_detail);
    } else {
        Row moved = row;
        moved.filename = picked.substr(picked.find_last_of(L"\\/") + 1);
        moved.path = picked;
        std::wstring old_partial = s8_operable_partial(app, store, row);
        // A stored identity is per job, not per display name, so it stays.
        // Only a legacy computed path follows the rename, and the new value
        // is persisted with the moved file.
        std::wstring new_partial = row.partial_path.empty()
            ? app->legacy_partial_path(moved) : old_partial;
        if (old_partial != new_partial &&
            GetFileAttributesW(old_partial.c_str()) !=
            INVALID_FILE_ATTRIBUTES) {
            ok = MoveFileExW(old_partial.c_str(), new_partial.c_str(),
                             MOVEFILE_REPLACE_EXISTING) != FALSE;
            if (ok) store.set_partial_path(row.id, new_partial);
        }
    }
    if (!ok) {
        MessageBoxW(app->window, L"Could not move the file.", L"MyDM",
                    MB_ICONERROR);
        return false;
    }
    std::wstring name = picked.substr(picked.find_last_of(L"\\/") + 1);
    store.set_job_info(row.id, row.description, row.source_url, row.category,
                       row.created_at, L"", name, picked, L"",
                       row.prompt_kind);
    state->row = store.find(row.id);
    new_path = utf8(picked);
    return true;
}
void properties_open_link(void* ctx, const std::string& url) {
    auto* state = static_cast<PropertiesCtx*>(ctx);
    ShellExecuteW(state->app->window, L"open", wide(url).c_str(), nullptr,
                  nullptr, SW_SHOWNORMAL);
}
void open_properties_dialog(App* app, const Row& selected) {
    Row row = selected;
    if (!row.legacy) {
        Store store(app->native_path);
        Row fresh = store.find(row.id);
        if (fresh.id == row.id) row = fresh;
    }
    ui_dialogs2::FilePropertiesInput input;
    input.filename = utf8(row.filename);
    input.status = utf8(row.status);
    input.total_size = row.size;
    input.final_path = utf8(row.path);
    input.url = utf8(row.url);
    input.description = utf8(row.description);
    input.source_url = utf8(!row.source_url.empty()
        ? row.source_url
        : referer_from_headers(row.headers));
    for (const auto& pair : parse_replay_headers(row.headers))
        input.headers[utf8(pair.first)] = utf8(pair.second);
    PropertiesCtx ctx{app, row};
    input.callback_context = &ctx;
    // The source-page link is clickable for every row, legacy included: it
    // only opens the captured page in the browser and never touches the DB.
    input.open_url_callback = &properties_open_link;
    if (!row.legacy) input.move_callback = &properties_move;
    auto result = ui_dialogs2::show_file_properties_dialog(app->window, input);
    if (result.saved && result.description_changed && !row.legacy) {
        Store store(app->native_path);
        Row current = store.find(row.id);
        if (current.id == row.id)
            store.set_job_info(row.id, wide(result.description),
                               current.source_url, current.category,
                               current.created_at, L"", L"", L"", L"",
                               current.prompt_kind);
        row = store.find(row.id);
    }
    if (result.open_requested && row.status == L"completed")
        ShellExecuteW(app->window, L"open", row.path.c_str(), nullptr,
                      nullptr, SW_SHOWNORMAL);
    app->refresh();
}
// Python display always puts the name column first and description last
// (main.py _layout_columns), whatever the stored order says.
void normalize_column_order(int order[7]) {
    int middle[5];
    int count = 0;
    for (int i = 0; i < 7; ++i)
        if (order[i] != 0 && order[i] != 6 && count < 5)
            middle[count++] = order[i];
    order[0] = 0;
    for (int i = 0; i < count; ++i) order[1 + i] = middle[i];
    order[6] = 6;
}
std::wstring column_order_json(App* app) {
    std::string out = "[";
    for (int i = 0; i < 7; ++i) {
        if (i) out += ",";
        out += json_quote(utf8(python_column_keys[app->col_order[i]]));
    }
    return wide(out + "]");
}
std::wstring column_visible_json(App* app) {
    std::string out = "[";
    bool first = true;
    for (int i = 0; i < 7; ++i) {
        int key = app->col_order[i];
        if (!app->col_visible[key]) continue;
        if (!first) out += ",";
        first = false;
        out += json_quote(utf8(python_column_keys[key]));
    }
    return wide(out + "]");
}
std::wstring column_widths_json(App* app) {
    std::string out = "{";
    for (int i = 0; i < 7; ++i) {
        if (i) out += ",";
        out += json_quote(utf8(python_column_keys[i])) + ":" +
               std::to_string(app->col_widths[i]);
    }
    return wide(out + "}");
}
void persist_column_layout(App* app, Store& store) {
    store.set_setting("column_order", column_order_json(app));
    store.set_setting("column_visible", column_visible_json(app));
    store.set_setting("column_widths", column_widths_json(app));
    store.set_setting("column_layout_version", L"python7_v1");
}
void open_columns_dialog(App* app) {
    ui_dialogs2::ColumnsDialogInput input;
    for (int d = 0; d < 7; ++d) {
        int logical = app->col_order[d];
        ui_dialogs2::ColumnEntry entry;
        entry.name = utf8(python_column_keys[logical]);
        entry.heading = utf8(python_column_headings[logical]);
        entry.visible = app->col_visible[logical];
        entry.width = app->col_widths[logical];
        input.entries.push_back(std::move(entry));
    }
    auto result = ui_dialogs2::show_columns_dialog(app->window, input);
    if (!result.accepted) return;
    for (const auto& entry : result.entries) {
        int logical = python_column_key_index(wide(entry.name));
        if (logical < 0) continue;
        app->col_widths[logical] = entry.width;
        app->col_visible[logical] = entry.visible;
    }
    for (size_t i = 0; i < result.full_order.size() && i < 7; ++i) {
        int logical = python_column_key_index(wide(result.full_order[i]));
        if (logical >= 0) app->col_order[i] = logical;
    }
    normalize_column_order(app->col_order);
    if (HWND header = ListView_GetHeader(app->list)) {
        Header_SetOrderArray(header, 7, app->col_order);
        // LVM_SETCOLUMNWIDTH takes the column's original index, not its
        // display position, so address each logical key directly.
        for (int key = 0; key < 7; ++key) {
            bool shown = app->col_visible[key] || key == 0 || key == 6;
            ListView_SetColumnWidth(app->list, key,
                                    shown ? px_at(app->col_widths[key], app->dpi) : 0);
        }
    }
    update_header_sort_indicator(app);
    Store store(app->native_path);
    persist_column_layout(app, store);
    app->refresh();
}
// Toolbar customization (ui_dialogs2 ToolbarDialog + size trio).
const wchar_t* toolbar_labels[12] = {
    L"Add URL", L"Resume", L"Stop", L"Stop All", L"Delete", L"Delete C...",
    L"Options", L"Scheduler", L"Start Qu...", L"Stop Qu...", L"Grabber",
    L"Tell a Friend"};
HWND toolbar_button_for(App* app, const std::wstring& label) {
    if (label == L"Add URL") return app->add;
    if (label == L"Resume") return app->resume;
    if (label == L"Stop") return app->pause;
    if (label == L"Stop All") return app->stop_all_button;
    if (label == L"Delete") return app->remove;
    if (label == L"Delete C...") return app->clear_button;
    if (label == L"Options") return app->options_button;
    if (label == L"Scheduler") return app->scheduler_button;
    if (label == L"Start Qu...") return app->start_queue;
    if (label == L"Stop Qu...") return app->stop_queue;
    if (label == L"Grabber") return app->grabber_button;
    if (label == L"Tell a Friend") return app->friend_button;
    return nullptr;
}
void layout_toolbar(App* app) {
    if (app->toolbar_order.empty())
        for (const wchar_t* label : toolbar_labels)
            app->toolbar_order.push_back(label);
    auto PX = [&](int v) { return px_at(v, app->dpi); };
    const double scale = std::clamp(app->toolbar_scale, 0.85, 1.15);
    app->queue_picker_width = toolbar_geometry::picker_width(app->dpi);
    HDC dc = GetDC(app->window);
    HGDIOBJ old_font = SelectObject(dc, ui_font(false));
    std::map<std::wstring, int> widths;
    for (const auto& label : app->toolbar_order) {
        if (!toolbar_button_for(app, label)) continue;
        bool visible = app->toolbar_visible.empty() ||
            std::find(app->toolbar_visible.begin(),
                      app->toolbar_visible.end(), label) != app->toolbar_visible.end();
        if (!visible) continue;
        SIZE caption{};
        GetTextExtentPoint32W(dc, label.c_str(), int(label.size()), &caption);
        const bool split = label == L"Start Qu..." || label == L"Stop Qu...";
        int minimum = int(caption.cx) + PX(8) + (split ? app->queue_picker_width : 0);
        widths[label] = std::max(PX(int(70 * scale + 0.5)), minimum);
    }
    SelectObject(dc, old_font);
    ReleaseDC(app->window, dc);
    // Fixed tile widths like Python's pack(): at a narrow window the last
    // tiles are clipped by the frame, never squeezed or reordered.
    int x = 1;
    const int height = toolbar_geometry::tile_height(app->dpi, scale);
    const int top = toolbar_geometry::top(app->dpi, scale);
    for (const std::wstring& label : app->toolbar_order) {
        HWND button = toolbar_button_for(app, label);
        if (!button) continue;
        bool visible = std::find(app->toolbar_visible.begin(),
                                 app->toolbar_visible.end(), label) !=
                       app->toolbar_visible.end();
        if (app->toolbar_visible.empty()) visible = true;
        ShowWindow(button, visible ? SW_SHOW : SW_HIDE);
        if (!visible) {
            if (label == L"Start Qu..." && app->start_queue_picker)
                ShowWindow(app->start_queue_picker, SW_HIDE);
            if (label == L"Stop Qu..." && app->stop_queue_picker)
                ShowWindow(app->stop_queue_picker, SW_HIDE);
            continue;
        }
        int width = widths[label];
        if (label == L"Options" || label == L"Start Qu..." ||
            label == L"Grabber") x += 5; // one pixel plus two on each side
        HWND picker = label == L"Start Qu..." ? app->start_queue_picker
                    : label == L"Stop Qu..." ? app->stop_queue_picker
                    : nullptr;
        // Split button: the picker is a separate segment BESIDE the
        // tile, never drawn over it. (Overlapping the tile made the
        // tile's hover FillRect paint over the picker strip and clip
        // the picker's own paint, so the arrow vanished on hover.)
        // The tile+picker+gap combined width stays equal to the
        // cell width above, so the x progression and every other
        // tile are unchanged.
        int tile_width = width;
        int picker_width = 0;
        const int picker_gap = PX(2);
        if (picker) {
            picker_width = std::min(app->queue_picker_width,
                std::max(PX(8), width - picker_gap - PX(16)));
            tile_width = std::max(PX(8), width - picker_gap - picker_width);
            picker_width = std::max(0, width - picker_gap - tile_width);
        }
        MoveWindow(button, x, top, tile_width, height, TRUE);
        if (picker && picker_width > 0) {
            ShowWindow(picker, SW_SHOW);
            MoveWindow(picker, x + tile_width + picker_gap, top,
                       picker_width, height, TRUE);
        }
        x += width + 2;
    }
}
void persist_toolbar(App* app) {
    Store store(app->native_path);
    auto join = [](const std::vector<std::wstring>& items) {
        std::wstring out;
        for (const auto& item : items) {
            if (!out.empty()) out += L",";
            out += item;
        }
        return out;
    };
    store.set_setting("toolbar_buttons", join(app->toolbar_visible));
    store.set_setting("toolbar_order", join(app->toolbar_order));
    store.set_setting("toolbar_scale",
                      std::to_wstring(app->toolbar_scale));
    layout_toolbar(app);
}
std::vector<std::string> split_setting_list(const std::wstring& value) {
    std::vector<std::string> out;
    size_t pos = 0;
    while (pos < value.size()) {
        size_t comma = value.find(L',', pos);
        std::wstring token = value.substr(pos, comma == std::wstring::npos
            ? std::wstring::npos : comma - pos);
        if (!token.empty()) out.push_back(utf8(token));
        if (comma == std::wstring::npos) break;
        pos = comma + 1;
    }
    return out;
}
void load_toolbar_settings(App* app, Store& store) {
    std::vector<std::string> all, order_cfg, visible_cfg;
    for (const wchar_t* label : toolbar_labels) all.push_back(utf8(label));
    order_cfg = split_setting_list(store.setting("toolbar_order"));
    visible_cfg = split_setting_list(store.setting("toolbar_buttons"));
    auto layout = ui_dialogs2::toolbar_layout_from_config(
        all, order_cfg, visible_cfg);
    app->toolbar_order.clear();
    for (const auto& label : layout.order) app->toolbar_order.push_back(wide(label));
    app->toolbar_visible.clear();
    for (const auto& label : layout.visible)
        app->toolbar_visible.push_back(wide(label));
    double scale = _wtof(store.setting("toolbar_scale").c_str());
    app->toolbar_scale = scale > 0 ? scale : 1.0;
}
void open_toolbar_dialog(App* app) {
    if (app->toolbar_order.empty()) {
        Store store(app->native_path);
        load_toolbar_settings(app, store);
    }
    std::vector<std::string> order, visible;
    for (const auto& label : app->toolbar_order) order.push_back(utf8(label));
    for (const auto& label : app->toolbar_visible) visible.push_back(utf8(label));
    ui_dialogs2::ToolbarDialogInput input;
    input.entries = ui_dialogs2::make_toolbar_entries(order, visible);
    input.toolbar_scale = app->toolbar_scale;
    auto result = ui_dialogs2::show_toolbar_dialog(app->window, input);
    if (!result.accepted) return;
    app->toolbar_order.clear();
    for (const auto& label : result.full_order)
        app->toolbar_order.push_back(wide(label));
    app->toolbar_visible.clear();
    for (const auto& label : result.shown)
        app->toolbar_visible.push_back(wide(label));
    app->toolbar_scale = result.toolbar_scale;
    persist_toolbar(app);
}
// Category editor (View > Categories…): pick a name through the existing
// prompt, edit via CategoryDialog, persist through the Python-dict ->
// native-array conversion (category_parity).
void open_categories_dialog(App* app) {
    Store store(app->native_path);
    std::string current = utf8(store.setting("categories"));
    auto conversion = current.find('{') != std::string::npos
        ? category_parity::convert_python_categories(current)
        : category_parity::normalize_native_categories(current);
    std::map<std::string, std::pair<std::string, std::string>> custom;
    std::vector<std::string> names;
    if (conversion.ok) {
        for (const auto& rule : conversion.categories) {
            custom[rule.name] = {rule.extensions, rule.folder};
            names.push_back(rule.name);
        }
    }
    if (names.empty())
        for (const char* name : ui_dialogs2::default_category_names())
            names.push_back(name);
    std::wstring picked;
    std::wstring prompt = wide(ui_dialogs2::category_pick_prompt(names));
    prompt += L"\n\nCategory name:";
    if (!prompt_number(app->window, L"", picked, prompt,
                       L"Edit category")) return;
    std::string name = utf8(picked);
    auto input = ui_dialogs2::category_input_for(name, custom);
    auto result = ui_dialogs2::show_category_dialog(app->window, input);
    if (!result.accepted) return;
    // Build the Python dict shape (existing custom entries + this edit;
    // Python stores under the possibly-renamed name and leaves any old
    // entry in place), then convert back to the native array shape.
    std::string dict = "{";
    bool first = true;
    auto append_entry = [&](const std::string& n, const std::string& ext,
                            const std::string& folder) {
        if (!first) dict += ",";
        first = false;
        dict += json_quote(n) + ":{\"extensions\":" + json_quote(ext) +
                ",\"folder\":" + json_quote(folder) + "}";
    };
    for (const auto& entry : custom)
        append_entry(entry.first, entry.second.first, entry.second.second);
    append_entry(result.name,
                 result.extensions.empty() ? name : result.extensions,
                 result.folder.empty() ? result.name : result.folder);
    dict += "}";
    auto converted = category_parity::convert_python_categories(dict);
    if (!converted.ok) {
        MessageBoxW(app->window, L"Could not save the category.",
                    L"MyDM", MB_ICONERROR);
        return;
    }
    store.set_setting("categories", wide(converted.json));
    app->refresh();
}
void apply_font_setting(App* app, const std::string& family, int size) {
    auto normalized = ui_dialogs2::normalized_font_input(
        ui_dialogs2::FontChoiceInput{family, size});
    g_ui_font_family = wide(normalized.family);
    g_ui_font_size = normalized.size;
    Store store(app->native_path);
    store.set_setting("ui_font",
        wide("{\"family\":" + json_quote(normalized.family) +
             ",\"size\":" + std::to_string(normalized.size) + "}"));
    apply_ui_font(app);
}
void open_font_dialog(App* app) {
    ui_dialogs2::FontChoiceInput input;
    input.family = utf8(g_ui_font_family);
    input.size = g_ui_font_size;
    auto result = ui_dialogs2::show_font_dialog(app->window, input);
    if (result.accepted) apply_font_setting(app, result.family, result.size);
}
void reset_font(App* app) {
    g_ui_font_family = L"Tahoma";
    g_ui_font_size = 8;
    Store store(app->native_path);
    store.exec("DELETE FROM native_settings WHERE key='ui_font'");
    apply_ui_font(app);
}
void load_font_setting(App* app, Store& store) {
    std::string text = utf8(store.setting("ui_font"));
    if (text.empty()) return;
    Json parsed;
    if (!JsonParser(text).parse(parsed) || parsed.type != Json::Type::object)
        return;
    std::string family = parsed.string("family");
    long long size = 0;
    if (const Json* value = parsed.get("size"))
        size = static_cast<long long>(std::strtod(value->text.c_str(), nullptr));
    if (!family.empty() && size >= 6 && size <= 32) {
        g_ui_font_family = wide(family);
        g_ui_font_size = int(size);
    }
}

// ---------------------------------------------------------------------------
// Updater wiring (updater_service.h): phase A fetches only the feed and
// posts the manifest for the offer dialog BEFORE any download; phase C
// (after Install) runs run_update_check to staging+extract+backup, which
// refuses the rename while this process runs (app_not_exited), then the
// parent launches MyDMDetachedUpdater.exe elevated to finish after exit.
// ---------------------------------------------------------------------------
struct UpdateOffer {
    bool available = false;
    std::string detail;
    update_parity::Manifest manifest;
};
struct UpdateStageOutcome {
    updater_service::ServiceResult result;
};
std::wstring current_module_path() {
    wchar_t buffer[MAX_PATH]{};
    DWORD count = GetModuleFileNameW(nullptr, buffer, MAX_PATH);
    return count ? std::wstring(buffer, count) : L"";
}
updater_service::UpdateServiceConfig build_update_config(App* app) {
    updater_service::UpdateServiceConfig config;
    Store store(app->native_path);
    config.configured_feed = utf8(store.setting("update_feed"));
    config.local_app_data = utf8(env(L"LOCALAPPDATA"));
    config.home_dir = utf8(env(L"USERPROFILE"));
    std::wstring channel = store.setting("update_channel");
    if (channel.empty()) channel = store.setting("channel");
    config.expected.current_version = ui_dialogs2::kAppVersion;
    config.expected.channel = channel.empty() ? "beta" : utf8(channel);
    config.expected.architecture = "x64";
    config.expected.signature_required = false;
    config.current_exe_path = current_module_path();
    config.current_db_path = app->native_path;
    std::wstring base = env(L"LOCALAPPDATA") + L"\\MyDM";
    config.staging_dir = base + L"\\update-staging";
    config.backup_dir = base + L"\\update-backups";
    config.health_db_path = config.staging_dir + L"\\updater-health.sqlite3";
    config.install_dir_writable_checked = true;
    {
        std::wstring probe = config.current_exe_path.substr(
            0, config.current_exe_path.find_last_of(L'\\')) +
            L"\\.mydm-update-probe";
        HANDLE file = CreateFileW(probe.c_str(), GENERIC_WRITE, 0, nullptr,
                                  CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL,
                                  nullptr);
        config.install_dir_writable = file != INVALID_HANDLE_VALUE;
        if (file != INVALID_HANDLE_VALUE) {
            CloseHandle(file);
            DeleteFileW(probe.c_str());
        }
    }
    config.running_exe_path = utf8(config.current_exe_path);
    config.payload_exe_basename = "MyDM.exe";
    config.allow_nonzip_stub_package_for_tests = false;
    config.signature_callback = nullptr;
    // The parent never claims the app has exited; the service stops at
    // app_not_exited after staging/backups and the detached updater
    // finishes the rename once this process is gone.
    config.app_pid = 0;
    config.app_exited = false;
    config.current_exe_known_good = true;
    config.current_db_known_good = true;
    return config;
}
struct VacuumCtx { std::wstring db_path; };
bool vacuum_into_callback(void* ctx, const std::string& sql_text) {
    auto* vacuum = static_cast<VacuumCtx*>(ctx);
    sqlite3* handle = nullptr;
    if (sql.sqlite3_open_v2(utf8(vacuum->db_path).c_str(), &handle,
                            SQLITE_OPEN_READONLY, nullptr) != SQLITE_OK)
        return false;
    int rc = sql.sqlite3_exec(handle, sql_text.c_str(), nullptr, nullptr,
                              nullptr);
    sql.sqlite3_close(handle);
    return rc == SQLITE_OK;
}
void start_update_check(App* app, bool feed_only);
void update_phase_a(App* app) {
    auto* offer = new UpdateOffer();
    auto config = build_update_config(app);
    Store store(app->native_path);
    std::string skipped = utf8(store.setting("skipped_version"));
    auto source = updater_service::resolve_feed_source(
        config.configured_feed, config.local_app_data, config.home_dir);
    if (source.kind == update_parity::FeedSourceKind::invalid) {
        offer->detail = "feed_source_invalid";
    } else {
        auto fetch = updater_service::fetch_feed(source, config);
        if (!fetch.transport_ok) {
            offer->detail = "feed_unreachable";
        } else {
            auto feed = update_parity::evaluate_feed_fetch(fetch, config.expected);
            offer->manifest = feed.manifest;
            if (!feed.has_manifest) {
                offer->detail = "feed_not_a_manifest";
            } else if (feed.outcome ==
                           update_parity::ManifestOutcome::no_update) {
                offer->detail = "up_to_date";
            } else if (!feed.accepted) {
                offer->detail = "manifest_rejected";
            } else if (!skipped.empty() &&
                       feed.manifest.version == skipped) {
                offer->detail = "skipped";
            } else {
                offer->available = true;
            }
        }
    }
    PostMessageW(app->window, WM_UPDATE_OFFER, 0,
                 reinterpret_cast<LPARAM>(offer));
}
void update_phase_c(App* app) {
    auto config = build_update_config(app);
    VacuumCtx vacuum{app->native_path};
    config.db_exec_callback = &vacuum_into_callback;
    config.db_exec_ctx = &vacuum;
    auto* outcome = new UpdateStageOutcome();
    outcome->result = updater_service::run_update_check(config);
    PostMessageW(app->window, WM_UPDATE_STAGE_DONE, 0,
                 reinterpret_cast<LPARAM>(outcome));
}
void start_update_check(App* app, bool feed_only) {
    (void)feed_only;
    if (!app || !app->window) return;
    SetWindowTextW(app->status, L"Checking for updates…");
    std::thread(&update_phase_a, app).detach();
}
bool process_elevated_or_unknown() {
    HANDLE token = nullptr;
    if (!OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &token)) return true;
    TOKEN_ELEVATION elevation{};
    DWORD size = 0;
    bool elevated = !GetTokenInformation(token, TokenElevation, &elevation,
                                         sizeof(elevation), &size) ||
                    elevation.TokenIsElevated != 0;
    CloseHandle(token);
    return elevated;
}
bool path_has_reparse(const std::wstring& path) {
    for (size_t i = 3; i <= path.size(); ++i) {
        if (i < path.size() && path[i] != L'\\') continue;
        std::wstring part = path.substr(0, i);
        DWORD attributes = GetFileAttributesW(part.c_str());
        if (attributes != INVALID_FILE_ATTRIBUTES &&
                (attributes & FILE_ATTRIBUTE_REPARSE_POINT)) return true;
    }
    return false;
}
bool launch_detached_updater(App* app,
                             const updater_service::ServiceResult& result,
                             std::wstring& failure) {
    std::wstring exe_path = current_module_path();
    std::wstring exe_dir = exe_path.substr(
        0, exe_path.find_last_of(L'\\'));
    install_identity::Identity identity =
        install_identity::read(std::filesystem::path(exe_path));
    if (!install_identity::native(identity)) {
        failure = L"The target folder is not a recognized native MyDM installation.";
        return false;
    }
    // Decide protection before copying or launching anything. An elevated
    // caller, an uninspectable token, or a Program Files install must use the
    // setup wizard; the helper is user-writable and is never elevated.
    bool protected_install = process_elevated_or_unknown() || result.elevation_required;
    wchar_t program_files[32768]{};
    DWORD program_length = GetEnvironmentVariableW(L"ProgramFiles", program_files, 32768);
    if (program_length && program_length < 32768 &&
            !_wcsnicmp(exe_dir.c_str(), program_files, program_length))
        protected_install = true;
    if (protected_install) {
        failure = L"Use the setup wizard to update this protected installation.";
        return false;
    }
    if (path_has_reparse(exe_dir)) {
        failure = L"Refusing to update through a linked installation folder.";
        return false;
    }
    std::wstring adjacent = exe_dir + L"\\MyDMUpdater.exe";
    if (GetFileAttributesW(adjacent.c_str()) == INVALID_FILE_ATTRIBUTES) {
        failure = L"MyDMUpdater.exe was not found beside MyDM.exe.";
        return false;
    }
    wchar_t local_buffer[32768]{};
    DWORD local_length = GetEnvironmentVariableW(L"LOCALAPPDATA", local_buffer, 32768);
    if (!local_length || local_length >= 32768) {
        failure = L"The updater folder is unavailable.";
        return false;
    }
    std::wstring helper_dir = std::wstring(local_buffer) + L"\\MyDM\\updater";
    if (!exe_dir.empty() &&
            !_wcsnicmp(helper_dir.c_str(), exe_dir.c_str(), exe_dir.size())) {
        failure = L"The updater helper must run outside the installation folder.";
        return false;
    }
    if (path_has_reparse(helper_dir)) {
        failure = L"Refusing to use a linked updater folder.";
        return false;
    }
    std::wstring helper = helper_dir + L"\\MyDMUpdater.exe";
    if (GetFileAttributesW(helper.c_str()) != INVALID_FILE_ATTRIBUTES) {
        // Never clobber another installation's external helper (for example
        // a Python Beta copy): use a unique private staging folder instead.
        helper_dir += L"\\staging-" + std::to_wstring(GetCurrentProcessId()) +
                      L"-" + std::to_wstring(GetTickCount64());
        helper = helper_dir + L"\\MyDMUpdater.exe";
    }
    int created = SHCreateDirectoryExW(nullptr, helper_dir.c_str(), nullptr);
    if (created != ERROR_SUCCESS && created != ERROR_ALREADY_EXISTS &&
            created != ERROR_FILE_EXISTS) {
        failure = L"The updater staging folder could not be created.";
        return false;
    }
    if (!CopyFileW(adjacent.c_str(), helper.c_str(), FALSE)) {
        failure = L"The update helper could not be staged (Windows error " +
                  std::to_wstring(GetLastError()) + L").";
        return false;
    }
    if (GetFileAttributesW(helper.c_str()) == INVALID_FILE_ATTRIBUTES) {
        failure = L"The staged update helper is missing.";
        return false;
    }
    update_handoff::Input input;
    input.pid = GetCurrentProcessId();
    input.helper = utf8(helper);
    input.target = utf8(exe_path);
    input.staged = utf8(result.staged_path);
    input.backupExe = utf8(result.backup_exe_path);
    input.backupDb = utf8(result.backup_db_path);
    input.healthDb = utf8(result.health_db_path);
    input.targetDb = utf8(app->native_path);
    input.sha256 = result.manifest.sha256;
    input.version = result.manifest.version;
    input.cwd = helper_dir;
    input.restart = true;
    update_handoff::Result handoff = update_handoff::build(input, protected_install);
    if (!handoff.ok) {
        failure = handoff.failure;
        return false;
    }
    std::wstring parameters = wide(remux::join_command_line(handoff.args));
    SHELLEXECUTEINFOW exec{};
    exec.cbSize = sizeof(exec);
    exec.fMask = SEE_MASK_NOCLOSEPROCESS;
    exec.lpVerb = L"open";
    exec.lpFile = helper.c_str();
    exec.lpParameters = parameters.c_str();
    exec.lpDirectory = handoff.cwd.c_str();
    exec.nShow = SW_HIDE;
    if (!ShellExecuteExW(&exec)) {
        failure = L"The detached updater could not be launched (Windows "
                  L"error " + std::to_wstring(GetLastError()) + L").";
        return false;
    }
    if (exec.hProcess) CloseHandle(exec.hProcess);
    return true;
}
void handle_update_offer(App* app, UpdateOffer* offer) {
    std::unique_ptr<UpdateOffer> owned(offer);
    Store store(app->native_path);
    store.set_setting("last_update_check",
                      std::to_wstring(static_cast<long long>(epoch_seconds())));
    if (!owned->available) {
        std::wstring body;
        if (owned->detail == "up_to_date" || owned->detail == "skipped")
            body = L"MyDM is up to date.";
        else
            body = L"Could not check for updates (" +
                   wide(owned->detail) + L").";
        SetWindowTextW(app->status, body.c_str());
        MessageBoxW(app->window, body.c_str(), L"MyDM",
                    MB_OK | MB_ICONINFORMATION);
        app->refresh();
        return;
    }
    const auto& manifest = owned->manifest;
    std::wstring body = L"A newer version of MyDM is available.\n\nVersion: " +
        wide(manifest.version) +
        L"\nSize: " + format_bytes(manifest.size);
    if (!manifest.notes.empty())
        body += L"\n\n" + wide(manifest.notes);
    body += L"\n\nInstall now? (Yes = Install, No = Later, Cancel = Skip this version)";
    int choice = MessageBoxW(app->window, body.c_str(), L"MyDM update",
                             MB_YESNOCANCEL | MB_ICONINFORMATION);
    if (choice == IDCANCEL) {
        store.set_setting("skipped_version", wide(manifest.version));
        SetWindowTextW(app->status, L"Update skipped.");
    } else if (choice == IDYES) {
        SetWindowTextW(app->status, L"Downloading update…");
        std::thread(&update_phase_c, app).detach();
        return;
    } else {
        SetWindowTextW(app->status, L"Update postponed.");
    }
    app->refresh();
}
void handle_update_stage_done(App* app, UpdateStageOutcome* outcome) {
    std::unique_ptr<UpdateStageOutcome> owned(outcome);
    const auto& result = owned->result;
    if (result.reason == updater_service::ServiceReason::app_not_exited &&
        !result.staged_path.empty()) {
        std::wstring failure;
        if (launch_detached_updater(app, result, failure)) {
            app->exiting = true;
            SendMessageW(app->window, WM_CLOSE, 0, 0);
            return;
        }
        MessageBoxW(app->window, failure.c_str(), L"MyDM update",
                    MB_OK | MB_ICONWARNING);
        app->refresh();
        return;
    }
    std::wstring body = L"Update failed (" +
        wide(updater_service::to_string(result.reason)) + L").";
    if (!result.detail.empty()) body += L" " + wide(result.detail);
    SetWindowTextW(app->status, body.c_str());
    MessageBoxW(app->window, body.c_str(), L"MyDM update",
                MB_OK | MB_ICONERROR);
    app->refresh();
}

// Source page offered to link refresh: the captured source URL, else a valid
// Referer header (same preference as refresh_expired_link).
std::wstring row_source_page(const Row& row) {
    if (!row.source_url.empty() && valid_url(row.source_url)) return row.source_url;
    std::wstring referer = referer_from_headers(row.headers);
    return valid_url(referer) ? referer : L"";
}

// One interactive wait at a time (Part 1).  Returns true when a wait is
// already active; shows the notice and optionally raises its window.
bool refresh_wait_busy(App* app, HWND hwnd) {
    if (!app) return false;
    (void)hwnd;
    long long task = 0;
    {
        std::lock_guard<std::mutex> lock(app->refresh_wait_mutex);
        if (refresh_wait::can_start(app->refresh_wait)) return false;
        task = app->refresh_wait.task_id;
    }
    std::wstring name;
    Store db(app->native_path);
    if (db.valid()) name = db.find(task).filename;
    if (name.empty()) name = L"another download";
    std::wstring text = L"MyDM is already waiting for a new link for " +
        name + L".\n\nFinish or cancel that first.\n\n"
        L"Bring the waiting window to the front?";
    SetWindowTextW(app->status,
                   (L"Already waiting for a new link: " + name).c_str());
    if (refresh_message(app, text, L"Waiting for new data",
                        MB_YESNO | MB_ICONINFORMATION) == IDYES &&
        app->refresh_wait_window && IsWindow(app->refresh_wait_window)) {
        ShowWindow(app->refresh_wait_window, SW_RESTORE);
        SetForegroundWindow(app->refresh_wait_window);
    }
    return true;
}

// Shared Refresh Address command path (ID_REFRESH_ADDRESS and the error
// popup's Yes answer).  Interactive replacement of the old silent HTML scan:
// resolve/save the source page, confirm, pause a queued task, register ONE
// wait, open the page and let a browser capture or Add URL submission claim it
// (Python refresh_link / RefreshWait / _process_refresh_offers).
void request_refresh_address(App* app, HWND hwnd, Row row, bool prompt_source) {
    if (!app || !hwnd || row.legacy || app->is_running(row.id)) return;
    if (row.status != L"paused" && row.status != L"error" &&
        row.status != L"canceled" && row.status != L"queued") return;
    if (refresh_wait_busy(app, hwnd)) return;
    std::wstring source = !row.source_url.empty()
        ? row.source_url
        : referer_from_headers(row.headers);
    Store native(app->native_path);
    if (!native.valid()) return;
    if (source.empty()) {
        if (!prompt_source) return;
        if (app->ui_test_mode) {
            source = env(L"MYDM_UI_TEST_REFRESH_SOURCE");
            if (!valid_url(source)) return;
        } else {
        std::wstring page;
        if (!prompt_number(hwnd, L"", page,
                L"Enter the web page where this download was captured:",
                L"Original download page")) return;
        while (!page.empty() &&
               (page.front() == L' ' || page.front() == L'\t'))
            page.erase(page.begin());
        while (!page.empty() &&
               (page.back() == L' ' || page.back() == L'\t'))
            page.pop_back();
        if (!valid_url(page)) {
            MessageBoxW(hwnd,
                L"Enter a http:// or https:// page URL.",
                L"MyDM", MB_ICONWARNING);
            return;
        }
        source = page;
        native.set_job_info(row.id, row.description, source,
                            row.category, row.created_at, L"",
                            L"", L"", L"", row.prompt_kind);
        }
    }
    std::wstring page = wide(refresh_wait::page_key(utf8(source)));
    if (page.empty()) {
        MessageBoxW(hwnd, L"Enter a http:// or https:// page URL.",
                    L"MyDM", MB_ICONWARNING);
        return;
    }
    if (referer_from_headers(row.headers).empty()) {
        std::wstring headers = row.headers;
        if (!headers.empty() &&
            !headers.ends_with(L"\n")) headers += L"\r\n";
        headers += L"Referer: " + source + L"\r\n";
        native.update_url(row.id, row.url, headers, Store::UrlSource::local_edit);
        row.headers = headers;
    }
    row.source_url = source;
    std::wstring question =
        L"MyDM will open the page where this download was captured.\n"
        L"Start the download again in your browser. MyDM will wait for "
        L"the extension to send a new address or session data.";
    if (!app->ui_test_mode &&
        MessageBoxW(hwnd, question.c_str(), row.filename.c_str(),
                    MB_OKCANCEL | MB_ICONINFORMATION) != IDOK)
        return;
    if (row.status == L"queued")
        native.update(row.id, "paused", row.done, row.size);
    refresh_wait::Wait wait;
    wait.task_id = row.id;
    wait.page_key = utf8(page);
    wait.expected_filename = utf8(row.filename);
    wait.expected_size = row.size > 0 ? row.size : 0;
    for (const Row& other : native.rows()) {
        wait.max_id = std::max(wait.max_id, other.id);
        // INTEGER PRIMARY KEY may reuse a deleted maximum id; created_at
        // distinguishes a reused id from the row that existed at wait start.
        wait.max_created_at = std::max(wait.max_created_at, other.created_at);
    }
    wait.active = true;
    {
        std::lock_guard<std::mutex> lock(app->refresh_wait_mutex);
        app->refresh_wait = wait;
    }
    show_refresh_waiting_window(app, row.filename);
    if (!app->refresh_wait_window) {
        stop_refresh_wait(app, false);
        std::lock_guard<std::mutex> lock(app->refresh_wait_mutex);
        app->refresh_wait = refresh_wait::Wait{};
        MessageBoxW(hwnd, L"The waiting window could not be shown.",
                    L"MyDM", MB_OK | MB_ICONERROR);
        return;
    }
    HINSTANCE opened = app->ui_test_mode
        ? reinterpret_cast<HINSTANCE>(33)
        : ShellExecuteW(hwnd, L"open", source.c_str(),
                        nullptr, nullptr, SW_SHOWNORMAL);
    if (reinterpret_cast<INT_PTR>(opened) <= 32) {
        stop_refresh_wait(app, false);
        {
            std::lock_guard<std::mutex> lock(app->refresh_wait_mutex);
            app->refresh_wait = refresh_wait::Wait{};
        }
        MessageBoxW(hwnd,
            L"The page could not be opened in your browser. "
            L"The refresh was stopped.",
            L"MyDM", MB_OK | MB_ICONERROR);
        return;
    }
    SetWindowTextW(app->status,
                   L"Waiting for a new address from the original page...");
    app->refresh();
}

// One-time terminal-error presentation, matching Python _show_download_error:
// a resumed job with a source page is offered a link refresh; everything else
// gets an ordinary error box. Deduped by App::error_shown per attempt.
void show_download_error(App* app, const Row& row) {
    // A live worker still owns this row (it may be inside refresh_expired_link).
    // Defer with no side effects: the next WM_UPDATED after reap() retries.
    if (!app || !app->window || app->is_running(row.id)) return;
    if (app->error_shown.count(row.id)) return;
    app->error_shown.insert(row.id);
    std::wstring detail = row.error_message.empty()
        ? L"The download could not be completed." : row.error_message;
    bool resumed = app->resumed_for_error.erase(row.id) != 0;
    if (resumed) {
        // One wait at a time: do not offer a second browser refresh while
        // another download is waiting for its link.
        if (refresh_wait_busy(app, app->window)) return;
        // The same single flow as the context-menu command: its confirmation,
        // missing-source-page prompt, waiting window and browser launch are
        // the prompt (no extra Yes/No box first).
        request_refresh_address(app, app->window, row, true);
        return;
    }
    MessageBoxW(app->window,
        (row.filename + L" could not be downloaded.\n\n" + detail).c_str(),
        L"Download failed", MB_ICONERROR);
}

// S10b: drag-out of completed download files to Explorer (Python
// app/main.py _file_drag_init/_file_drag_end and app/windows_drag.py).
// Explorer performs the file operation; MyDM only records where the file went
// and never moves or deletes it. The drag-in path (WM_DROPFILES) is untouched.
std::wstring final_path_of(HANDLE handle) {
    if (handle == nullptr || handle == INVALID_HANDLE_VALUE) return L"";
    std::vector<wchar_t> buffer(32768, L'\0');
    const DWORD size = GetFinalPathNameByHandleW(handle, buffer.data(),
                                                DWORD(buffer.size()), 0);
    if (!size || size >= buffer.size()) return L"";
    return file_relocation::strip_extended_prefix(
        std::wstring(buffer.data(), size));
}

// CF_HDROP data object: a DROPFILES header followed by a double-NUL-terminated
// wide path list in global memory, exactly what Explorer's drop target reads.
class FileDropData final : public IDataObject {
    LONG refs_ = 1;
    std::vector<std::wstring> paths_;

    class Formats final : public IEnumFORMATETC {
        LONG refs_ = 1;
        ULONG index_ = 0;
        FORMATETC format_{};
    public:
        explicit Formats(FORMATETC format) : format_(format) {}
        HRESULT STDMETHODCALLTYPE QueryInterface(REFIID iid,
                                                 void** out) override {
            if (!out) return E_INVALIDARG;
            *out = nullptr;
            if (iid == IID_IUnknown || iid == IID_IEnumFORMATETC) {
                *out = static_cast<IEnumFORMATETC*>(this);
                AddRef();
                return S_OK;
            }
            return E_NOINTERFACE;
        }
        ULONG STDMETHODCALLTYPE AddRef() override {
            return ULONG(InterlockedIncrement(&refs_));
        }
        ULONG STDMETHODCALLTYPE Release() override {
            const LONG left = InterlockedDecrement(&refs_);
            if (!left) delete this;
            return ULONG(left);
        }
        HRESULT STDMETHODCALLTYPE Next(ULONG count, FORMATETC* out,
                                       ULONG* fetched) override {
            ULONG done = 0;
            if (index_ == 0 && count > 0 && out) {
                out[0] = format_;
                done = 1;
                index_ = 1;
            }
            if (fetched) *fetched = done;
            return done == count ? S_OK : S_FALSE;
        }
        HRESULT STDMETHODCALLTYPE Skip(ULONG count) override {
            index_ += count;
            return index_ <= 1 ? S_OK : S_FALSE;
        }
        HRESULT STDMETHODCALLTYPE Reset() override {
            index_ = 0;
            return S_OK;
        }
        HRESULT STDMETHODCALLTYPE Clone(IEnumFORMATETC** out) override {
            if (!out) return E_INVALIDARG;
            *out = new Formats(format_);
            return S_OK;
        }
    };

public:
    explicit FileDropData(std::vector<std::wstring> paths)
        : paths_(std::move(paths)) {}

    HRESULT STDMETHODCALLTYPE QueryInterface(REFIID iid,
                                             void** out) override {
        if (!out) return E_INVALIDARG;
        *out = nullptr;
        if (iid == IID_IUnknown || iid == IID_IDataObject) {
            *out = static_cast<IDataObject*>(this);
            AddRef();
            return S_OK;
        }
        return E_NOINTERFACE;
    }
    ULONG STDMETHODCALLTYPE AddRef() override {
        return ULONG(InterlockedIncrement(&refs_));
    }
    ULONG STDMETHODCALLTYPE Release() override {
        const LONG left = InterlockedDecrement(&refs_);
        if (!left) delete this;
        return ULONG(left);
    }
    HRESULT STDMETHODCALLTYPE GetData(FORMATETC* format,
                                      STGMEDIUM* medium) override {
        if (!format || !medium) return E_INVALIDARG;
        if (format->cfFormat != CF_HDROP || !(format->tymed & TYMED_HGLOBAL))
            return DV_E_FORMATETC;
        SIZE_T bytes = sizeof(DROPFILES) + sizeof(wchar_t);
        for (const std::wstring& path : paths_)
            bytes += (path.size() + 1) * sizeof(wchar_t);
        HGLOBAL memory = GlobalAlloc(GMEM_MOVEABLE | GMEM_ZEROINIT, bytes);
        if (!memory) return E_OUTOFMEMORY;
        auto* drop = static_cast<DROPFILES*>(GlobalLock(memory));
        if (!drop) {
            GlobalFree(memory);
            return E_OUTOFMEMORY;
        }
        drop->pFiles = sizeof(DROPFILES);
        drop->fWide = TRUE;
        wchar_t* cursor = reinterpret_cast<wchar_t*>(
            reinterpret_cast<char*>(drop) + sizeof(DROPFILES));
        for (const std::wstring& path : paths_) {
            memcpy(cursor, path.c_str(), (path.size() + 1) * sizeof(wchar_t));
            cursor += path.size() + 1;
        }
        *cursor = L'\0';  // double-NUL terminator (GMEM_ZEROINIT covers it)
        GlobalUnlock(memory);
        medium->tymed = TYMED_HGLOBAL;
        medium->hGlobal = memory;
        medium->pUnkForRelease = nullptr;
        return S_OK;
    }
    HRESULT STDMETHODCALLTYPE GetDataHere(FORMATETC*,
                                          STGMEDIUM*) override {
        return E_NOTIMPL;
    }
    HRESULT STDMETHODCALLTYPE QueryGetData(FORMATETC* format) override {
        if (!format) return E_INVALIDARG;
        return format->cfFormat == CF_HDROP &&
               (format->tymed & TYMED_HGLOBAL) ? S_OK : DV_E_FORMATETC;
    }
    HRESULT STDMETHODCALLTYPE GetCanonicalFormatEtc(FORMATETC*,
                                                    FORMATETC* out) override {
        if (out) out->ptd = nullptr;
        return E_NOTIMPL;
    }
    HRESULT STDMETHODCALLTYPE SetData(FORMATETC*, STGMEDIUM*,
                                      BOOL) override {
        return E_NOTIMPL;
    }
    HRESULT STDMETHODCALLTYPE EnumFormatEtc(DWORD direction,
                                            IEnumFORMATETC** out) override {
        if (!out) return E_INVALIDARG;
        *out = nullptr;
        if (direction != DATADIR_GET) return E_NOTIMPL;
        FORMATETC format{};
        format.cfFormat = CF_HDROP;
        format.ptd = nullptr;
        format.dwAspect = DVASPECT_CONTENT;
        format.lindex = -1;
        format.tymed = TYMED_HGLOBAL;
        *out = new Formats(format);
        return S_OK;
    }
    HRESULT STDMETHODCALLTYPE DAdvise(FORMATETC*, DWORD, IAdviseSink*,
                                      DWORD*) override {
        return OLE_E_ADVISENOTSUPPORTED;
    }
    HRESULT STDMETHODCALLTYPE DUnadvise(DWORD) override {
        return OLE_E_ADVISENOTSUPPORTED;
    }
    HRESULT STDMETHODCALLTYPE EnumDAdvise(IEnumSTATDATA** out) override {
        if (out) *out = nullptr;
        return OLE_E_ADVISENOTSUPPORTED;
    }
};

// Offers COPY|MOVE (Python returns ("copy", "move")); Esc cancels the OLE loop.
class FileDropSource final : public IDropSource {
    LONG refs_ = 1;
public:
    HRESULT STDMETHODCALLTYPE QueryInterface(REFIID iid,
                                             void** out) override {
        if (!out) return E_INVALIDARG;
        *out = nullptr;
        if (iid == IID_IUnknown || iid == IID_IDropSource) {
            *out = static_cast<IDropSource*>(this);
            AddRef();
            return S_OK;
        }
        return E_NOINTERFACE;
    }
    ULONG STDMETHODCALLTYPE AddRef() override {
        return ULONG(InterlockedIncrement(&refs_));
    }
    ULONG STDMETHODCALLTYPE Release() override {
        const LONG left = InterlockedDecrement(&refs_);
        if (!left) delete this;
        return ULONG(left);
    }
    HRESULT STDMETHODCALLTYPE QueryContinueDrag(BOOL escape,
                                                DWORD keys) override {
        if (escape) return DRAGDROP_S_CANCEL;
        if (!(keys & MK_LBUTTON)) return DRAGDROP_S_DROP;
        return S_OK;
    }
    HRESULT STDMETHODCALLTYPE GiveFeedback(DWORD) override {
        return DRAGDROP_S_USEDEFAULTCURSORS;
    }
};

void close_dragged_files(App* app) {
    for (DraggedFile& file : app->dragged_files)
        if (file.handle && file.handle != INVALID_HANDLE_VALUE)
            CloseHandle(file.handle);
    app->dragged_files.clear();
}

// Python _file_drag_end: read each handle's CURRENT path after the drop, adopt
// it into the task when it proves a move, warn when a vanished file cannot be
// located, then refresh the list. Handles are always closed.
void finish_file_drag(App* app) {
    std::vector<DraggedFile> entries;
    entries.swap(app->dragged_files);
    int missing = 0;
    Store native(app->native_path);
    for (const DraggedFile& entry : entries) {
        const std::wstring current = final_path_of(entry.handle);
        const bool source_exists =
            GetFileAttributesW(entry.source.c_str()) != INVALID_FILE_ATTRIBUTES;
        const DWORD current_attributes = current.empty()
            ? INVALID_FILE_ATTRIBUTES : GetFileAttributesW(current.c_str());
        const bool current_is_file =
            current_attributes != INVALID_FILE_ATTRIBUTES &&
            !(current_attributes & FILE_ATTRIBUTE_DIRECTORY);
        const std::optional<std::wstring> destination =
            file_relocation::relocated_path(entry.source, current,
                                            source_exists, current_is_file);
        if (destination) {
            if (!native.adopt_moved_file(entry.id, entry.source, *destination))
                ++missing;
        } else if (!source_exists) {
            // The file vanished and the handle could not prove where it went
            // (cross-volume move or a handle that no longer resolves).
            ++missing;
        }
    }
    close_dragged_files(app);
    if (missing) {
        const std::wstring warning = L"Could not locate " +
            std::to_wstring(missing) + L" moved file(s). "
            L"Use Move/Rename to update the saved location.";
        MessageBoxW(app->window, warning.c_str(), L"MyDM",
                    MB_ICONWARNING | MB_OK);
    }
    if (!entries.empty()) app->refresh();
}

// Python _file_drag_init: only completed jobs whose final file exists can be
// dragged, and each one gets an open FILE_SHARE_DELETE handle before the OLE
// loop so a same-volume move stays resolvable after the drop.
void begin_file_drag(App* app, int item) {
    if (!app || !app->list || item < 0 ||
        size_t(item) >= app->shown.size())
        return;
    if ((ListView_GetItemState(app->list, item, LVIS_SELECTED) &
         LVIS_SELECTED) == 0) {
        ListView_SetItemState(app->list, -1, 0, LVIS_SELECTED);
        ListView_SetItemState(app->list, item,
                              LVIS_SELECTED | LVIS_FOCUSED,
                              LVIS_SELECTED | LVIS_FOCUSED);
        app->selection_changed();
    }
    close_dragged_files(app);
    std::vector<std::wstring> paths;
    for (int index = ListView_GetNextItem(app->list, -1, LVNI_SELECTED);
         index >= 0;
         index = ListView_GetNextItem(app->list, index, LVNI_SELECTED)) {
        if (size_t(index) >= app->shown.size()) continue;
        const Row& row = app->shown[index];
        if (row.legacy || !row.id || row.status != L"completed" ||
            row.path.empty())
            continue;
        const DWORD attributes = GetFileAttributesW(row.path.c_str());
        if (attributes == INVALID_FILE_ATTRIBUTES ||
            (attributes & FILE_ATTRIBUTE_DIRECTORY))
            continue;
        const HANDLE handle = CreateFileW(
            row.path.c_str(), 0,
            FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, nullptr,
            OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
        if (handle == INVALID_HANDLE_VALUE) continue;
        app->dragged_files.push_back({row.id, row.path, handle});
        paths.push_back(row.path);
    }
    if (paths.empty()) {
        close_dragged_files(app);
        return;
    }
    auto* data = new FileDropData(std::move(paths));
    auto* source = new FileDropSource();
    DWORD effect = DROPEFFECT_NONE;
    DoDragDrop(data, source, DROPEFFECT_COPY | DROPEFFECT_MOVE, &effect);
    source->Release();
    data->Release();
    finish_file_drag(app);
}

LRESULT CALLBACK window_proc(HWND hwnd, UINT msg, WPARAM wparam, LPARAM lparam) {
    auto* app = reinterpret_cast<App*>(GetWindowLongPtrW(hwnd, GWLP_USERDATA));
    if (msg == WM_CREATE) {
        app = reinterpret_cast<App*>(reinterpret_cast<CREATESTRUCTW*>(lparam)->lpCreateParams);
        app->window = hwnd;
        app->dpi = dpi_for_window(hwnd);
        SetWindowLongPtrW(hwnd, GWLP_USERDATA, reinterpret_cast<LONG_PTR>(app));
        HFONT font = ui_font(false, app->dpi);
        HMENU menu = CreateMenu();
        HMENU tasks = CreatePopupMenu(), file = CreatePopupMenu(),
              tools = CreatePopupMenu(), view = CreatePopupMenu(),
              help = CreatePopupMenu(), registration = CreatePopupMenu();
        // Menu order/wording follow Python _make_menu (app/main.py:1835-1943).
        // Items whose Python windows are not built yet (batch, drop target,
        // export/import, Help topics) are deliberately omitted rather than
        // shown as dead entries; Scheduler…/Queues…/Options… are wired to
        // ui_windows dialogs (Task 6). See UI_PARITY_AUDIT.md.
        AppendMenuW(tasks, MF_STRING, ID_ADD, L"Add new download…");
        AppendMenuW(tasks, MF_STRING, ID_BATCH, L"Add batch download…");
        AppendMenuW(tasks, MF_STRING, ID_BATCH_CLIPBOARD,
                    L"Add batch download from clipboard");
        AppendMenuW(tasks, MF_STRING, ID_GRABBER, L"Run site grabber…");
        AppendMenuW(tasks, MF_STRING, ID_DROP_TARGET, L"Show drop target");
        AppendMenuW(tasks, MF_SEPARATOR, 0, nullptr);
        {
            HMENU export_menu = CreatePopupMenu();
            AppendMenuW(export_menu, MF_STRING, ID_EXPORT_TEXT, L"To text file");
            AppendMenuW(export_menu, MF_STRING, ID_EXPORT_JSON, L"To MyDM file");
            AppendMenuW(tasks, MF_POPUP, reinterpret_cast<UINT_PTR>(export_menu),
                        L"Export");
            HMENU import_menu = CreatePopupMenu();
            AppendMenuW(import_menu, MF_STRING, ID_IMPORT_TEXT, L"From text file");
            AppendMenuW(import_menu, MF_STRING, ID_IMPORT_JSON, L"From MyDM file");
            AppendMenuW(tasks, MF_POPUP, reinterpret_cast<UINT_PTR>(import_menu),
                        L"Import");
        }
        AppendMenuW(tasks, MF_SEPARATOR, 0, nullptr);
        AppendMenuW(tasks, MF_STRING, ID_TRAY_EXIT, L"Exit");
        AppendMenuW(file, MF_STRING, ID_RESUME, L"Download Now");
        AppendMenuW(file, MF_STRING, ID_PAUSE, L"Stop Download");
        AppendMenuW(file, MF_STRING, ID_PAUSE, L"Pause Download");
        AppendMenuW(file, MF_STRING, ID_REMOVE, L"Remove");
        AppendMenuW(file, MF_STRING, ID_REDOWLOAD, L"Redownload");
        AppendMenuW(file, MF_SEPARATOR, 0, nullptr);
        AppendMenuW(file, MF_STRING, ID_OPEN, L"Open file");
        AppendMenuW(file, MF_STRING, ID_FOLDER, L"Open folder");
        AppendMenuW(file, MF_STRING, ID_PROPERTIES, L"Properties…");
        AppendMenuW(tools, MF_STRING, ID_STOP_ALL, L"Pause All");
        AppendMenuW(tools, MF_STRING, ID_STOP_ALL, L"Stop All");
        AppendMenuW(tools, MF_STRING, ID_CLEAR_COMPLETED, L"Delete All Completed");
        AppendMenuW(tools, MF_STRING, ID_CLEAR_HOST_PROFILES,
                    L"Clear Learned Host Profiles");
        AppendMenuW(tools, MF_SEPARATOR, 0, nullptr);
        AppendMenuW(tools, MF_STRING, ID_FIND, L"Find (Ctrl-F)");
        AppendMenuW(tools, MF_STRING, ID_FIND_NEXT, L"Find Next (F3)");
        AppendMenuW(tools, MF_SEPARATOR, 0, nullptr);
        AppendMenuW(tools, MF_STRING, ID_SCHEDULER, L"Scheduler…");
        AppendMenuW(tools, MF_STRING, ID_QUEUES_MANAGER, L"Queues…");
        // Python Downloads carries Start/Stop queue cascades with raw
        // queue names (incl. "Default"), repopulated on WM_INITMENUPOPUP.
        app->start_queue_menu = CreatePopupMenu();
        app->stop_queue_menu = CreatePopupMenu();
        AppendMenuW(tools, MF_POPUP,
                    reinterpret_cast<UINT_PTR>(app->start_queue_menu),
                    L"Start queue");
        AppendMenuW(tools, MF_POPUP,
                    reinterpret_cast<UINT_PTR>(app->stop_queue_menu),
                    L"Stop queue");
        HMENU speed_limiter = CreatePopupMenu();
        AppendMenuW(speed_limiter, MF_STRING, ID_SPEED_LIMITER_ON, L"Turn on");
        AppendMenuW(speed_limiter, MF_STRING, ID_SPEED_LIMITER_OFF, L"Turn off");
        AppendMenuW(speed_limiter, MF_SEPARATOR, 0, nullptr);
        AppendMenuW(speed_limiter, MF_STRING, ID_OPTIONS, L"Settings…");
        AppendMenuW(tools, MF_POPUP, reinterpret_cast<UINT_PTR>(speed_limiter),
                    L"Speed Limiter");
        AppendMenuW(tools, MF_SEPARATOR, 0, nullptr);
        AppendMenuW(tools, MF_STRING, ID_OPTIONS, L"Options…");
        // Python's checkbutton is "Light mode", checked in light theme
        // (app/main.py:1889-1891); ID_THEME_DARK still toggles the theme.
        AppendMenuW(view, MF_STRING |
            (app->dark_theme ? MF_UNCHECKED : MF_CHECKED),
            ID_THEME_DARK, L"Light mode");
        AppendMenuW(view, MF_SEPARATOR, 0, nullptr);
        AppendMenuW(view, MF_STRING, ID_TOGGLE_CATEGORIES,
                    app->show_categories ? L"Hide categories"
                                         : L"Show categories");
        {
            HMENU arrange = CreatePopupMenu();
            const wchar_t* arrange_labels[12] = {
                L"By Order Of Addition", L"By File Name", L"By Size",
                L"By Status", L"By Time Left", L"By Transfer Rate",
                L"By Last Try Date", L"By Description", L"By Queue",
                L"By Save Path", L"By Referer", L"By Parent Web Page"};
            // Same order as arrange_sort_keys.
            for (int i = 0; i < 12; ++i)
                AppendMenuW(arrange, MF_STRING, ID_ARRANGE_FIRST + i,
                            arrange_labels[i]);
            AppendMenuW(arrange, MF_SEPARATOR, 0, nullptr);
            AppendMenuW(arrange, MF_STRING |
                (app->sort_ascending ? MF_UNCHECKED : MF_CHECKED),
                ID_ARRANGE_DESCENDING, L"Descending");
            app->arrange_menu = arrange;
            AppendMenuW(view, MF_POPUP, reinterpret_cast<UINT_PTR>(arrange),
                        L"Arrange files");
        }
        {
            HMENU toolbar_menu = CreatePopupMenu();
            AppendMenuW(toolbar_menu, MF_STRING, ID_TOOLBAR_LARGE, L"Large Buttons");
            AppendMenuW(toolbar_menu, MF_STRING, ID_TOOLBAR_SMALL, L"Small Buttons");
            AppendMenuW(toolbar_menu, MF_STRING, ID_TOOLBAR_DEFAULT, L"Default size");
            AppendMenuW(toolbar_menu, MF_SEPARATOR, 0, nullptr);
            AppendMenuW(toolbar_menu, MF_STRING, ID_TOOLBAR_CUSTOMIZE,
                        L"Show / hide buttons…");
            AppendMenuW(view, MF_POPUP, reinterpret_cast<UINT_PTR>(toolbar_menu),
                        L"Toolbar");
        }
        AppendMenuW(view, MF_STRING, ID_COLUMNS, L"Customize columns…");
        AppendMenuW(view, MF_STRING, ID_CATEGORIES, L"Categories…");
        AppendMenuW(view, MF_STRING, ID_DETAILS_TOGGLE, L"Details");
        AppendMenuW(view, MF_SEPARATOR, 0, nullptr);
        {
            HMENU fonts = CreatePopupMenu();
            AppendMenuW(fonts, MF_STRING, ID_FONT_CHOOSE, L"Choose Font…");
            AppendMenuW(fonts, MF_STRING, ID_FONT_RESET, L"Reset to default Font");
            AppendMenuW(view, MF_POPUP, reinterpret_cast<UINT_PTR>(fonts),
                        L"Font");
        }
        AppendMenuW(view, MF_STRING | MF_GRAYED, 0, L"Language: English");
        // Native-only Concurrent downloads / Queues popups removed: the
        // settings remain reachable through Options and the Queues dialog.
        {
            const wchar_t* help_labels[9] = {
                L"Help contents", L"Tutorials", L"Scheduler and queues",
                L"Grabber Help", L"Tip of the Day…", L"MyDM Home Page",
                L"Contact Support", L"About MyDM", L"Tell a Friend"};
            for (int i = 0; i < 9; ++i) {
                if (i == 5) AppendMenuW(help, MF_SEPARATOR, 0, nullptr);
                if (i == 7) {
                    AppendMenuW(help, MF_STRING, ID_CHECK_UPDATES,
                                L"Check for updates…");
                    AppendMenuW(help, MF_SEPARATOR, 0, nullptr);
                }
                AppendMenuW(help, MF_STRING, ID_HELP_FIRST + i, help_labels[i]);
            }
        }
        AppendMenuW(registration, MF_STRING, ID_HELP, L"About this build");
        AppendMenuW(registration, MF_STRING | MF_GRAYED, 0,
                    L"No registration is required for MyDM");
        AppendMenuW(menu, MF_POPUP, reinterpret_cast<UINT_PTR>(tasks), L"Tasks");
        AppendMenuW(menu, MF_POPUP, reinterpret_cast<UINT_PTR>(file), L"File");
        AppendMenuW(menu, MF_POPUP, reinterpret_cast<UINT_PTR>(tools), L"Downloads");
        AppendMenuW(menu, MF_POPUP, reinterpret_cast<UINT_PTR>(view), L"View");
        AppendMenuW(menu, MF_POPUP, reinterpret_cast<UINT_PTR>(help), L"Help");
        AppendMenuW(menu, MF_POPUP, reinterpret_cast<UINT_PTR>(registration),
                    L"Registration");
        native_theme_menus::prepare(menu, app->dark_theme, true);
        SetMenu(hwnd, menu);
        // Toolbar order/captions follow Python TOOLBAR_ACTIONS
        // (app/main.py:76-89): Add URL, Resume, Stop, Stop All, Delete,
        // Delete C..., Options, Scheduler, Start Qu..., Stop Qu..., Grabber
        // (Tell a Friend has no native handler and stays absent). Widths are
        // compressed versus the earlier layout so all eleven fit the
        // default window; the minimum track size is unchanged.
        app->add = CreateWindowW(L"BUTTON", L"Add URL",
            WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_OWNERDRAW, 8, 9, 76, 32,
            hwnd, reinterpret_cast<HMENU>(ID_ADD), nullptr, nullptr);
        app->resume = CreateWindowW(L"BUTTON", L"Resume",
            WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_OWNERDRAW, 88, 9, 64, 32,
            hwnd, reinterpret_cast<HMENU>(ID_RESUME), nullptr, nullptr);
        app->pause = CreateWindowW(L"BUTTON", L"Stop",
            WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_OWNERDRAW, 156, 9, 56, 32,
            hwnd, reinterpret_cast<HMENU>(ID_PAUSE), nullptr, nullptr);
        app->stop_all_button = CreateWindowW(L"BUTTON", L"Stop All",
            WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_OWNERDRAW, 216, 9, 64, 32,
            hwnd, reinterpret_cast<HMENU>(ID_STOP_ALL), nullptr, nullptr);
        app->open = CreateWindowW(L"BUTTON", L"Open file",
            WS_CHILD, 0, 0, 82, 32,
            hwnd, reinterpret_cast<HMENU>(ID_OPEN), nullptr, nullptr);
        app->folder_button = CreateWindowW(L"BUTTON", L"Open folder",
            WS_CHILD, 0, 0, 90, 32,
            hwnd, reinterpret_cast<HMENU>(ID_FOLDER), nullptr, nullptr);
        app->remove = CreateWindowW(L"BUTTON", L"Delete",
            WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_OWNERDRAW, 284, 9, 70, 32,
            hwnd, reinterpret_cast<HMENU>(ID_REMOVE), nullptr, nullptr);
        app->clear_button = CreateWindowW(L"BUTTON", L"Delete C...",
            WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_OWNERDRAW, 358, 9, 76, 32,
            hwnd, reinterpret_cast<HMENU>(ID_CLEAR_COMPLETED), nullptr, nullptr);
        app->options_button = CreateWindowW(L"BUTTON", L"Options",
            WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_OWNERDRAW, 438, 9, 72, 32,
            hwnd, reinterpret_cast<HMENU>(ID_OPTIONS), nullptr, nullptr);
        app->scheduler_button = CreateWindowW(L"BUTTON", L"Scheduler",
            WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_OWNERDRAW, 514, 9, 84, 32,
            hwnd, reinterpret_cast<HMENU>(ID_SCHEDULER), nullptr, nullptr);
        app->start_queue = CreateWindowW(L"BUTTON", L"Start Qu...",
            WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_OWNERDRAW, 602, 9, 78, 32,
            hwnd, reinterpret_cast<HMENU>(ID_START_QUEUE), nullptr, nullptr);
        app->stop_queue = CreateWindowW(L"BUTTON", L"Stop Qu...",
            WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_OWNERDRAW, 684, 9, 78, 32,
            hwnd, reinterpret_cast<HMENU>(ID_STOP_QUEUE), nullptr, nullptr);
        app->grabber_button = CreateWindowW(L"BUTTON", L"Grabber",
            WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_OWNERDRAW, 766, 9, 76, 32,
            hwnd, reinterpret_cast<HMENU>(ID_GRABBER), nullptr, nullptr);
        app->friend_button = CreateWindowW(L"BUTTON", L"Tell a Friend",
            WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_OWNERDRAW, 846, 9, 69, 32,
            hwnd, reinterpret_cast<HMENU>(ID_HELP_FIRST + 8), nullptr, nullptr);
        // Keep the real command IDs and handlers. Only the presentation
        // changes to match live Python's icon-over-caption toolbar.
        for (HWND button : {app->add, app->resume, app->pause,
                            app->stop_all_button, app->remove,
                            app->clear_button, app->options_button,
                            app->scheduler_button, app->start_queue,
                            app->stop_queue, app->grabber_button,
                            app->friend_button}) {
            SetWindowSubclass(button, toolbar_button_proc, 1,
                              reinterpret_cast<DWORD_PTR>(app));
        }
        // Split-button pickers (Python _tool_button): independently
        // focusable ▾ segments beside the queue tiles, positioned by
        // layout_toolbar next to (never over) each tile.
        app->start_queue_picker = CreateWindowW(L"BUTTON", L"\x25BE",
            WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_OWNERDRAW,
            0, 0, 16, 54, hwnd,
            reinterpret_cast<HMENU>(ID_START_QUEUE_PICKER), nullptr, nullptr);
        app->stop_queue_picker = CreateWindowW(L"BUTTON", L"\x25BE",
            WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_OWNERDRAW,
            0, 0, 16, 54, hwnd,
            reinterpret_cast<HMENU>(ID_STOP_QUEUE_PICKER), nullptr, nullptr);
        for (HWND picker : {app->start_queue_picker,
                            app->stop_queue_picker}) {
            SetWindowSubclass(picker, toolbar_button_proc, 1,
                              reinterpret_cast<DWORD_PTR>(app));
            SendMessageW(picker, WM_SETFONT,
                         reinterpret_cast<WPARAM>(font), TRUE);
        }
        HWND label = CreateWindowW(L"STATIC",
            app->ui_test_mode ? L"URL:" : L"Categories",
            WS_CHILD | WS_VISIBLE, 10, 83,
            app->ui_test_mode ? 36 : 178, 22,
            hwnd, nullptr, nullptr, nullptr);
        app->categories_label = label;
        app->input = CreateWindowExW(WS_EX_CLIENTEDGE, L"EDIT", L"",
            WS_CHILD | (app->ui_test_mode ? WS_VISIBLE : 0) |
            WS_TABSTOP | ES_AUTOHSCROLL, 48, 78, 546, 27,
            hwnd, reinterpret_cast<HMENU>(ID_URL), nullptr, nullptr);
        // Python has no permanent find box: Ctrl-F prompts and F3 walks
        // the selection (main.py:3539-3570). The edit stays available
        // only to --ui-test automation.
        app->search_label = CreateWindowW(L"STATIC", L"Find:",
            WS_CHILD | (app->ui_test_mode ? WS_VISIBLE : 0), 600, 83, 32, 22,
            hwnd, nullptr, nullptr, nullptr);
        app->search = CreateWindowExW(WS_EX_CLIENTEDGE, L"EDIT", L"",
            WS_CHILD | (app->ui_test_mode ? WS_VISIBLE : 0) |
            WS_TABSTOP | ES_AUTOHSCROLL, 636, 78, 158, 27,
            hwnd, reinterpret_cast<HMENU>(ID_SEARCH), nullptr, nullptr);
        SendMessageW(app->search, EM_SETCUEBANNER, TRUE,
                     reinterpret_cast<LPARAM>(L"Filter by name, URL or status"));
        SendMessageW(app->search, EM_LIMITTEXT, 256, 0);
        SendMessageW(app->input, EM_LIMITTEXT, 4096, 0);
        url_edit_proc_old = reinterpret_cast<WNDPROC>(SetWindowLongPtrW(
            app->input, GWLP_WNDPROC, reinterpret_cast<LONG_PTR>(url_edit_proc)));
        SendMessageW(app->input, EM_SETCUEBANNER, TRUE,
                     reinterpret_cast<LPARAM>(L"Paste an HTTP(S) download link, then click Add URL"));
        app->tree = CreateWindowExW(WS_EX_CLIENTEDGE, WC_TREEVIEWW, L"",
            WS_CHILD | WS_VISIBLE | WS_TABSTOP | TVS_SHOWSELALWAYS |
            TVS_HASBUTTONS | TVS_FULLROWSELECT,
            8, 116, 178, 324, hwnd, reinterpret_cast<HMENU>(ID_TREE), nullptr, nullptr);
        for (HWND control : {app->input, app->search, app->add, app->resume,
                             app->pause, app->open, app->folder_button,
                             app->remove, app->start_queue, app->stop_queue,
                             app->stop_all_button, app->clear_button, app->grabber_button,
                              app->options_button, app->scheduler_button,
                              app->friend_button,
                              app->search_label, label,
                              app->tree})
            SendMessageW(control, WM_SETFONT, reinterpret_cast<WPARAM>(font), TRUE);
        app->list = CreateWindowExW(WS_EX_CLIENTEDGE, WC_LISTVIEWW, L"",
            WS_CHILD | WS_VISIBLE | LVS_REPORT | LVS_SHOWSELALWAYS,
            194, 116, 610, 324, hwnd, reinterpret_cast<HMENU>(ID_LIST), nullptr, nullptr);
        ListView_SetExtendedListViewStyle(app->list, LVS_EX_FULLROWSELECT | LVS_EX_DOUBLEBUFFER);
        // Row height follows the list font + icon size (Win32 ListView
        // has no set-item-height message; 0x1041 is LVM_SETWORKAREAS).
        {
            // Python 7-column layout loader with one-shot translation of
            // the old native 9-index settings (column_layout_version
            // sentinel). Downgrade-safe: older binaries ignore the new
            // name-based order and fall back to their defaults.
            Store native(app->native_path);
            auto parse_names = [](const std::wstring& setting) {
                std::vector<std::wstring> names;
                Json parsed;
                if (JsonParser(utf8(setting)).parse(parsed) &&
                    parsed.type == Json::Type::array)
                    for (const auto& item : parsed.items)
                        if (item.type == Json::Type::string) {
                            std::wstring name = wide(item.text);
                            if (python_column_key_index(name) >= 0)
                                names.push_back(name);
                        }
                return names;
            };
            const bool migrated =
                native.setting("column_layout_version") == L"python7_v1";
            std::vector<std::wstring> order_names =
                parse_names(native.setting("column_order"));
            std::vector<std::wstring> visible_names =
                parse_names(native.setting("column_visible"));
            Json widths;
            bool have_widths =
                JsonParser(utf8(native.setting("column_widths"))).parse(widths) &&
                widths.type == Json::Type::object;
            auto apply_width = [&](int key, double value) {
                if (value <= 0) return;
                int w = int(value);
                app->col_widths[key] = key == 0 ? std::max(160, w)
                                                : std::max(35, w);
            };
            if (migrated) {
                if (have_widths)
                    for (int i = 0; i < 7; ++i)
                        if (const Json* v = widths.get(
                                utf8(python_column_keys[i]).c_str()))
                            apply_width(i, std::strtod(v->text.c_str(), nullptr));
                std::wstring saved = native.setting("sort_column");
                if (arrange_menu_index(saved) >= 0) app->sort_key = saved;
                app->sort_ascending = native.setting("sort_ascending") != L"0";
            } else {
                // Old native numeric layout -> Python names.
                if (order_names.empty()) {
                    static const int old_map[9] = {0, 1, 2, -1, -1, 4, 3, -1, -1};
                    std::wstring text = native.setting("column_order");
                    size_t pos = 0;
                    while (pos < text.size()) {
                        size_t comma = text.find(L',', pos);
                        int v = _wtoi(text.substr(
                            pos, comma == std::wstring::npos
                                     ? std::wstring::npos : comma - pos).c_str());
                        if (v >= 0 && v < 9 && old_map[v] >= 0) {
                            std::wstring name =
                                python_column_keys[old_map[v]];
                            if (std::find(order_names.begin(),
                                          order_names.end(), name) ==
                                order_names.end())
                                order_names.push_back(name);
                        }
                        if (comma == std::wstring::npos) break;
                        pos = comma + 1;
                    }
                }
                if (visible_names.empty()) {
                    std::wstring hidden =
                        L"," + native.setting("hidden_columns") + L",";
                    for (int i = 0; i < 7; ++i) app->col_visible[i] = true;
                    if (hidden.find(L",5,") != std::wstring::npos)
                        app->col_visible[4] = false;  // old rate -> rate
                    if (hidden.find(L",6,") != std::wstring::npos)
                        app->col_visible[3] = false;  // old eta -> eta
                }
                if (have_widths) {
                    static const int width_map[9] = {0, 1, 2, -1, -1, 4, 3, -1, -1};
                    for (int i = 0; i < 7; ++i)
                        if (const Json* v = widths.get(
                                utf8(python_column_keys[i]).c_str()))
                            apply_width(i, std::strtod(v->text.c_str(), nullptr));
                    for (int i = 0; i < 9; ++i) {
                        if (width_map[i] < 0) continue;
                        if (const Json* v = widths.get(
                                std::to_string(i).c_str()))
                            apply_width(width_map[i],
                                        std::strtod(v->text.c_str(), nullptr));
                    }
                }
                {
                    std::wstring saved = native.setting("sort_column");
                    bool numeric = !saved.empty() &&
                        saved.find_first_not_of(L"0123456789-") ==
                            std::wstring::npos;
                    if (!numeric && arrange_menu_index(saved) >= 0) {
                        app->sort_key = saved;
                    } else if (numeric) {
                        int code = _wtoi(saved.c_str());
                        // Interim arrange codes and the old column codes;
                        // old case 6 sorted by URL, so it maps to added,
                        // never silently to eta.
                        switch (code) {
                            case 0: app->sort_key = L"name"; break;
                            case 1: app->sort_key = L"size"; break;
                            case 2: app->sort_key = L"status"; break;
                            // 3 Progress has no Python key; status is the
                            // closest visible text. 4 Downloaded maps to size.
                            case 3: app->sort_key = L"status"; break;
                            case 4: app->sort_key = L"size"; break;
                            case 5: app->sort_key = L"rate"; break;
                            // 6 was labelled Time left but compared URLs.
                            case 6: app->sort_key = L"added"; break;
                            case 7: app->sort_key = L"parent"; break;  // Source
                            case 8: app->sort_key = L"added"; break;   // Category
                            case 9: app->sort_key = L"added"; break;
                            case 10: app->sort_key = L"date"; break;
                            case 11: app->sort_key = L"desc"; break;
                            case 12: app->sort_key = L"queue"; break;
                            case 13: app->sort_key = L"path"; break;
                            case 14: app->sort_key = L"referer"; break;
                            case 15: app->sort_key = L"parent"; break;
                            case 16: app->sort_key = L"eta"; break;
                            default: app->sort_key = L"added"; break;
                        }
                    }
                    app->sort_ascending =
                        native.setting("sort_ascending") != L"0";
                }
            }
            if (!order_names.empty()) {
                int pos = 0;
                for (const auto& name : order_names) {
                    int key = python_column_key_index(name);
                    bool seen = false;
                    for (int i = 0; i < pos; ++i)
                        if (app->col_order[i] == key) seen = true;
                    if (key >= 0 && !seen && pos < 7)
                        app->col_order[pos++] = key;
                }
                for (int key = 0; key < 7; ++key) {
                    bool seen = false;
                    for (int i = 0; i < pos; ++i)
                        if (app->col_order[i] == key) seen = true;
                    if (!seen) app->col_order[pos++] = key;
                }
            }
            normalize_column_order(app->col_order);
            if (!visible_names.empty()) {
                for (int i = 0; i < 7; ++i) app->col_visible[i] = false;
                for (const auto& name : visible_names)
                    app->col_visible[python_column_key_index(name)] = true;
            }
            if (!migrated) {
                // The nine-index schema is replaced, not deleted: keep the
                // original values under pre_python7_* so no preference is
                // silently lost and the old layout can be recovered. Only
                // written once (a second launch finds the sentinel above).
                for (const char* key : {"column_order", "column_visible",
                                        "column_widths", "hidden_columns",
                                        "sort_column", "sort_ascending"}) {
                    std::wstring value = native.setting(key);
                    std::string backup = std::string("pre_python7_") + key;
                    if (!value.empty() && native.setting(backup.c_str()).empty())
                        native.set_setting(backup.c_str(), value);
                }
                persist_column_layout(app, native);
                native.set_setting("sort_column", app->sort_key);
                native.set_setting("sort_ascending",
                                   app->sort_ascending ? L"1" : L"0");
            }
        }
        for (int i = 0; i < 7; ++i) {
            LVCOLUMNW col{};
            col.mask = LVCF_TEXT | LVCF_WIDTH;
            col.pszText = const_cast<wchar_t*>(python_column_headings[i]);
            bool shown = app->col_visible[i] || i == 0 || i == 6;
            col.cx = shown ? px_at(app->col_widths[i], app->dpi) : 0;
            ListView_InsertColumn(app->list, i, &col);
        }
        if (HWND header = ListView_GetHeader(app->list))
            Header_SetOrderArray(header, 7, app->col_order);
        refresh_icon_lists(app);
        SendMessageW(app->list, WM_SETFONT, reinterpret_cast<WPARAM>(font), TRUE);
        app->details = CreateWindowExW(WS_EX_CLIENTEDGE, L"EDIT", L"",
            WS_CHILD | WS_VISIBLE | ES_MULTILINE | ES_READONLY | ES_AUTOVSCROLL |
            WS_VSCROLL, 194, 446, 610, 68,
            hwnd, reinterpret_cast<HMENU>(ID_DETAILS), nullptr, nullptr);
        app->status = CreateWindowW(L"STATIC", L"Ready",
            WS_CHILD | WS_VISIBLE | SS_LEFT, 8, 520, 790, 21,
            hwnd, reinterpret_cast<HMENU>(ID_STATUS), nullptr, nullptr);
        for (HWND control : {app->details, app->status})
            SendMessageW(control, WM_SETFONT, reinterpret_cast<WPARAM>(font), TRUE);
        {
            Store native(app->native_path);
            load_toolbar_settings(app, native);
            layout_toolbar(app);
            load_font_setting(app, native);
            apply_ui_font(app);
            app->show_categories = native.setting("show_categories") != L"0";
            app->show_details = native.setting("show_details") == L"1";
            app->active_queue = native.setting("selected_queue");
            if (app->active_queue.empty()) app->active_queue = L"Default";
            if (!app->show_categories) {
                ShowWindow(app->tree, SW_HIDE);
                ShowWindow(app->categories_label, SW_HIDE);
            }
            if (!app->show_details && app->details)
                ShowWindow(app->details, SW_HIDE);
            {  // keep the View check item in sync with persisted state
                MENUITEMINFOW info{};
                info.cbSize = sizeof(info);
                info.fMask = MIIM_STRING;
                if (HMENU top = GetMenu(hwnd);
                    top && GetMenuItemInfoW(top, ID_TOGGLE_CATEGORIES,
                                            FALSE, &info)) {
                    info.dwTypeData = const_cast<wchar_t*>(
                        app->show_categories ? L"Hide categories"
                                             : L"Show categories");
                    SetMenuItemInfoW(top, ID_TOGGLE_CATEGORIES, FALSE, &info);
                }
            }
            app->site_logins = load_site_logins(native);
            for (const Row& row : native.rows())
                app->last_statuses[row.id] = row.status;
        }
        DragAcceptFiles(hwnd, TRUE);
        SetTimer(hwnd, 1, 1000, nullptr);
        app->refresh();
        apply_theme(app);
        return 0;
    }
    if (!app) return DefWindowProcW(hwnd, msg, wparam, lparam);
    switch (msg) {
        case WM_GETMINMAXINFO: {
            auto* size = reinterpret_cast<MINMAXINFO*>(lparam);
            int dpi = dpi_for_window(hwnd);
            SIZE minimum = main_window_geometry::minimum(dpi);
            size->ptMinTrackSize = {minimum.cx, minimum.cy};
            return 0;
        }
        case WM_DPICHANGED: {
            // Suggested rect is already physical at the new DPI; apply it
            // verbatim (resize drives WM_SIZE reflow), then rebuild the
            // DPI-bound resources (fonts, icons, row height).
            app->dpi = HIWORD(wparam);
            const RECT* suggested =
                reinterpret_cast<const RECT*>(lparam);
            if (suggested)
                SetWindowPos(hwnd, nullptr, suggested->left, suggested->top,
                             suggested->right - suggested->left,
                             suggested->bottom - suggested->top,
                             SWP_NOZORDER | SWP_NOACTIVATE);
            apply_ui_font(app);
            refresh_icon_lists(app);
            if (app->list) {
                // (row height follows font + icons; see WM_CREATE note)
                ListView_DeleteAllItems(app->list);
            }
            app->refresh();
            return 0;
        }
        case WM_SIZE: {
            install_header_theme(app);
            int width = LOWORD(lparam), height = HIWORD(lparam);
            auto PX = [&](int v) { return px_at(v, app->dpi); };
            layout_toolbar(app);
            int url_width = std::max(PX(120), width - PX(56) - PX(216));
            MoveWindow(app->input, PX(48), PX(78), url_width, PX(27), TRUE);
            MoveWindow(app->search_label, PX(54) + url_width, PX(83), PX(34), PX(22), TRUE);
            MoveWindow(app->search, PX(90) + url_width, PX(78),
                       std::max(PX(80), width - url_width - PX(100)), PX(27), TRUE);
            // Normal mode: no search row — the body starts under the
            // toolbar separator and padding, the Categories heading sits
            // inside the left panel, and hiding the sidebar or Details
            // lets the list reflow (Python pack/pack_forget). --ui-test
            // keeps its row. All constants are logical (96-DPI) units.
            int body_y = app->ui_test_mode ? PX(116) : toolbar_geometry::body_top(app->dpi);
            int status_y = height - PX(26);
            bool sidebar_shown = app->ui_test_mode || app->show_categories;
            int list_x = sidebar_shown ? PX(172) + 8 : 4;
            if (app->categories_label && !app->ui_test_mode)
                MoveWindow(app->categories_label, 12, body_y + PX(3), PX(172) - 8, PX(20), TRUE);
            int tree_y = app->ui_test_mode ? body_y : body_y + PX(24);
            MoveWindow(app->tree, 6, tree_y, PX(172) - 4,
                       std::max(PX(80), status_y - PX(6) - tree_y), TRUE);
            int list_bottom = app->show_details ? height - PX(108) : status_y - PX(6);
            MoveWindow(app->list, list_x, body_y,
                       std::max(PX(200), width - list_x - 4),
                       std::max(PX(100), list_bottom - body_y), TRUE);
            MoveWindow(app->details, list_x, height - PX(108),
                       std::max(PX(200), width - list_x - 4), PX(74), TRUE);
            MoveWindow(app->status, PX(8), height - PX(26), std::max(PX(200), width - PX(16)), PX(21), TRUE);
            return 0;
        }
        case WM_CTLCOLOREDIT:
        case WM_CTLCOLORLISTBOX:
        case WM_CTLCOLORSTATIC:
        case WM_CTLCOLORBTN:
        case WM_CTLCOLORDLG:
            return theme_control_color(app, msg, wparam, lparam);
        case WM_ERASEBKGND: {
            paint_main_client(app, hwnd, reinterpret_cast<HDC>(wparam));
            return 1;
        }
        case WM_PAINT: {
            // Under PerMonitorV2 the ListView may recreate its header
            // after the first paint (font DPI change), which drops our
            // subclass; reattach before children paint.
            install_header_theme(app);
            PAINTSTRUCT paint{};
            HDC dc = BeginPaint(hwnd, &paint);
            if (dc) paint_main_client(app, hwnd, dc);
            EndPaint(hwnd, &paint);
            return 0;
        }
        case WM_TIMER:
            app->refresh();
            // Modeless drop target: harvest submitted URLs here (the
            // header submits into the model on Add and destroys itself).
            if (app->drop_window.model.submitted &&
                !app->drop_window.model.submitted_urls.empty()) {
                std::vector<BatchAddItem> items;
                for (const std::string& url :
                     app->drop_window.model.submitted_urls) {
                    BatchAddItem item;
                    item.url = url;
                    items.push_back(item);
                }
                app->drop_window.model.submitted = false;
                app->drop_window.model.submitted_urls.clear();
                add_batch_items(app, items, false);
            }
            if (!app->update_check_started) {
                app->update_check_started = true;
                Store native(app->native_path);
                if (native.setting("auto_check_updates") == L"1")
                    start_update_check(app, true);
            }
            // The capture host wakes the GUI with WM_UPDATED; this timer is
            // only the bounded backstop for rows it could not announce. A
            // capture must be scanned (and claimed by an active wait) before
            // the File Info prompt or the queue touches it.
            if (!app->prompting_file_info) scan_refresh_candidates(app);
            prompt_for_awaiting_rows(app);
            advance_queue(app);
            return 0;
        case WM_UPDATE_OFFER:
            handle_update_offer(app,
                reinterpret_cast<UpdateOffer*>(lparam));
            return 0;
        case WM_UPDATE_STAGE_DONE:
            handle_update_stage_done(app,
                reinterpret_cast<UpdateStageOutcome*>(lparam));
            return 0;
        case WM_DROPFILES: {
            std::vector<BatchAddItem> items;
            UINT count = DragQueryFileW(reinterpret_cast<HDROP>(wparam),
                                        0xFFFFFFFF, nullptr, 0);
            for (UINT i = 0; i < count; ++i) {
                wchar_t path[MAX_PATH]{};
                DragQueryFileW(reinterpret_cast<HDROP>(wparam), i, path,
                               MAX_PATH);
                std::wstring file_path = path;
                DWORD attrs = GetFileAttributesW(file_path.c_str());
                if (attrs != INVALID_FILE_ATTRIBUTES &&
                    (attrs & FILE_ATTRIBUTE_DIRECTORY))
                    continue;
                std::string text;
                std::wstring lower = folded(file_path);
                if (lower.ends_with(L".url")) {
                    for (const std::string& line : ui_dialogs2::split_lines(
                             read_file_bytes(file_path))) {
                        std::string trimmed = ui_dialogs2::trim_text(line);
                        if (trimmed.starts_with("URL="))
                            text += trimmed.substr(4) + "\n";
                    }
                } else if (lower.ends_with(L".txt") ||
                           lower.ends_with(L".text")) {
                    text = read_file_bytes(file_path);
                } else {
                    text = utf8(file_path);
                }
                for (const std::string& url :
                     ui_dialogs2::parse_url_lines(text)) {
                    BatchAddItem item;
                    item.url = url;
                    items.push_back(item);
                }
            }
            DragFinish(reinterpret_cast<HDROP>(wparam));
            if (!items.empty()) add_batch_items(app, items, false);
            return 0;
        }
        case WM_REFRESH_DONE:
            stop_refresh_wait(app, false);
            return 0;
        case WM_REFRESH_RECEIPT_DONE:
            present_progress_window(app, static_cast<long long>(wparam));
            return 0;
        case WM_UPDATED:
            // Browser captures land in the shared database from the native
            // messaging host process. Claim refresh-wait rows first, then
            // surface a pending File Info prompt before the list refresh /
            // queue pass: the dialog is the user-visible result of the
            // capture and must not wait behind unrelated UI work.
            if (!app->prompting_file_info) scan_refresh_candidates(app);
            prompt_for_awaiting_rows(app);
            app->reap();
            finish_download_removals(app);
            app->refresh();
            // Let a second pending prompt through (one dialog per call) after
            // the list reflects the accepted capture.
            if (!app->prompting_file_info) prompt_for_awaiting_rows(app);
            advance_queue(app);
            // Present pending error prompts only now that refresh() and the
            // queue pass are complete. Re-read the row: its state may have
            // changed (completed, restarted or reaped) since it was queued.
            {
                std::vector<long long> prompts;
                prompts.swap(app->pending_error_prompts);
                if (!prompts.empty()) {
                    Store native(app->native_path);
                    for (long long id : prompts) {
                        Row row = native.find(id);
                        if (row.id == id && row.status == L"error")
                            show_download_error(app, row);
                    }
                }
            }
            // --ui-test hook: select one row by id so tests can drive the
            // row commands without synthesising mouse input.
            if (app->ui_test_mode) {
                const std::wstring wanted = env(L"MYDM_UI_TEST_SELECT_ID");
                const long long id = wanted.empty() ? 0 : number(wanted);
                if (id) {
                    for (size_t i = 0; i < app->shown.size(); ++i) {
                        if (app->shown[i].id != id) continue;
                        ListView_SetItemState(app->list, -1, 0, LVIS_SELECTED);
                        ListView_SetItemState(
                            app->list, int(i),
                            LVIS_SELECTED | LVIS_FOCUSED,
                            LVIS_SELECTED | LVIS_FOCUSED);
                        app->selection_changed();
                        break;
                    }
                }
            }
            return 0;
        case WM_COMMAND:
            if (LOWORD(wparam) == ID_TRAY_RESTORE) {
                ShowWindow(hwnd, SW_RESTORE);
                SetForegroundWindow(hwnd);
                tray_log(app, L"restore");
                return 0;
            }
            if (LOWORD(wparam) == ID_TRAY_EXIT) {
                tray_log(app, L"exit");
                app->exiting = true;
                SendMessageW(hwnd, WM_CLOSE, 0, 0);
                return 0;
            }
            if (LOWORD(wparam) == ID_COMPLETION_NOTIFICATIONS) {
                app->completion_notifications = !app->completion_notifications;
                Store native(app->native_path);
                native.set_setting("show_completion_notifications",
                    app->completion_notifications ? L"1" : L"0");
                CheckMenuItem(GetMenu(hwnd), ID_COMPLETION_NOTIFICATIONS,
                    MF_BYCOMMAND | (app->completion_notifications
                                    ? MF_CHECKED : MF_UNCHECKED));
                return 0;
            }
            if (LOWORD(wparam) == ID_SPEED_LIMITER_ON ||
                LOWORD(wparam) == ID_SPEED_LIMITER_OFF) {
                // Mirrors Python _speed_limiter (app/main.py:3771-3775):
                // persist the flag and apply/clear the stored global rate.
                bool on = LOWORD(wparam) == ID_SPEED_LIMITER_ON;
                Store native(app->native_path);
                native.set_setting("speed_limiter_on", on ? L"1" : L"0");
                app->limiter.set_global(on
                    ? _wtof(native.setting("global_speed").c_str()) : 0);
                app->limiter.wake_global();
                return 0;
            }
            if (LOWORD(wparam) == ID_GLOBAL_SPEED) {
                Store native(app->native_path);
                std::wstring current = native.setting("global_speed");
                if (current.empty()) current = L"0";
                std::wstring text;
                if (prompt_number(hwnd, current, text)) {
                    double rate = std::max(0.0, _wtof(text.c_str()) * 1024);
                    native.set_setting("global_speed",
                                       std::to_wstring(static_cast<long long>(rate)));
                    native.set_setting("speed_limiter_on", rate > 0 ? L"1" : L"0");
                    app->limiter.set_global(rate);
                }
                return 0;
            }
            if (LOWORD(wparam) == ID_JOB_SPEED) {
                const Row* row = app->selected();
                if (!row || row->legacy) return 0;
                std::wstring current =
                    std::to_wstring(static_cast<long long>(row->speed_limit / 1024));
                std::wstring text;
                if (prompt_number(hwnd, current, text,
                        L"Speed limit (KB/s, 0 = unlimited):", L"Speed Limiter")) {
                    double rate = std::max(0.0, _wtof(text.c_str()) * 1024);
                    Store native(app->native_path);
                    native.set_speed_limit(row->id, rate);
                    app->limiter.set_job(row->id, rate);
                    app->limiter.wake(row->id);
                    app->refresh();
                }
                return 0;
            }
            if (LOWORD(wparam) == ID_BATCH) {
                open_batch_dialog(app);
                return 0;
            }
            if (LOWORD(wparam) == ID_BATCH_CLIPBOARD) {
                open_batch_dialog(app, utf8(clipboard_text()));
                return 0;
            }
            if (LOWORD(wparam) == ID_DROP_TARGET) {
                ui_dialogs2::show_drop_target(hwnd, app->drop_window, {});
                return 0;
            }
            if (LOWORD(wparam) == ID_EXPORT_TEXT) {
                export_jobs_dialog(app, false);
                return 0;
            }
            if (LOWORD(wparam) == ID_EXPORT_JSON) {
                export_jobs_dialog(app, true);
                return 0;
            }
            if (LOWORD(wparam) == ID_IMPORT_TEXT) {
                import_jobs_dialog(app, false);
                return 0;
            }
            if (LOWORD(wparam) == ID_IMPORT_JSON) {
                import_jobs_dialog(app, true);
                return 0;
            }
            if (LOWORD(wparam) == ID_PROGRESS_SHOW) {
                const Row* row = app->selected();
                if (!row || row->legacy) return 0;
                Store native(app->native_path);
                if (native.setting("progress_view") == L"none") return 0;
                // Opening is driven by the refresh feed: mark by creating
                // through the same path the auto-open uses.
                app->progress_windows.erase(row->id);
                {
                    auto& win = app->progress_windows[row->id];
                    ui_dialogs2::ProgressDialogInput input;
                    input.task_id = std::to_string(row->id);
                    input.initial.filename = utf8(row->filename);
                    input.initial.url = utf8(row->url);
                    input.initial.status = utf8(row->status);
                    input.initial.size = row->size;
                    input.initial.downloaded = row->done;
                    input.initial.progress = row->size > 0
                        ? double(std::min(row->done, row->size)) /
                              double(row->size) : 0.0;
                    input.initial.threads = row->threads > 0 ? row->threads : 1;
                    input.callback_context = app;
                    input.toggle_pause_callback = &progress_toggle_pause;
                    input.cancel_callback = &progress_cancel;
                    input.info_callback = &progress_info_box;
                    if (!ui_dialogs2::show_progress_dialog(hwnd, win, input))
                        app->progress_windows.erase(row->id);
                }
                return 0;
            }
            if (LOWORD(wparam) == ID_COLUMNS) {
                open_columns_dialog(app);
                return 0;
            }
            if (LOWORD(wparam) == ID_TOOLBAR_CUSTOMIZE) {
                open_toolbar_dialog(app);
                return 0;
            }
            if (LOWORD(wparam) == ID_TOOLBAR_LARGE ||
                LOWORD(wparam) == ID_TOOLBAR_SMALL ||
                LOWORD(wparam) == ID_TOOLBAR_DEFAULT) {
                app->toolbar_scale =
                    LOWORD(wparam) == ID_TOOLBAR_LARGE ? 1.15
                    : LOWORD(wparam) == ID_TOOLBAR_SMALL ? 0.85 : 1.0;
                persist_toolbar(app);
                return 0;
            }
            if (LOWORD(wparam) == ID_CATEGORIES) {
                open_categories_dialog(app);
                return 0;
            }
            if (LOWORD(wparam) == ID_FONT_CHOOSE) {
                open_font_dialog(app);
                return 0;
            }
            if (LOWORD(wparam) == ID_FONT_RESET) {
                reset_font(app);
                return 0;
            }
            if (LOWORD(wparam) == ID_CHECK_UPDATES) {
                start_update_check(app, true);
                return 0;
            }
            if (LOWORD(wparam) >= ID_HELP_FIRST &&
                LOWORD(wparam) <= ID_HELP_LAST) {
                int index = LOWORD(wparam) - ID_HELP_FIRST;
                auto topic_id = ui_dialogs2::help_topic_order()[size_t(index)];
                if (topic_id == ui_dialogs2::HelpTopicId::about) {
                    Store native(app->native_path);
                    std::wstring channel = native.setting("update_channel");
                    auto topic = ui_dialogs2::make_about_topic(
                        ui_dialogs2::kAppVersion,
                        channel.empty() ? "beta" : utf8(channel),
                        "offline", utf8(app->folder));
                    ui_dialogs2::show_help_topic(hwnd, topic);
                } else {
                    ui_dialogs2::show_help_topic(hwnd, topic_id);
                }
                return 0;
            }
            if (LOWORD(wparam) == ID_GRABBER) {
                open_grabber(app);
                return 0;
            }
            if (LOWORD(wparam) == ID_OPTIONS) {
                open_options_dialog(app);
                return 0;
            }
            if (LOWORD(wparam) == ID_SCHEDULER) {
                const Row* row = app->selected();
                open_scheduler_dialog(app, row && !row->legacy
                    ? (row->queue.empty() ? L"Default" : row->queue)
                    : L"Default");
                return 0;
            }
            if (LOWORD(wparam) == ID_QUEUES_MANAGER) {
                open_queues_manager_dialog(app);
                return 0;
            }
            if (LOWORD(wparam) == ID_THEME_DARK) {
                app->dark_theme = !app->dark_theme;
                Store native(app->native_path);
                native.set_setting("theme", app->dark_theme ? L"dark" : L"light");
                // "Light mode" is checked in light theme (app/main.py:1889).
                CheckMenuItem(GetMenu(hwnd), ID_THEME_DARK,
                    MF_BYCOMMAND | (app->dark_theme ? MF_UNCHECKED : MF_CHECKED));
                apply_theme(app);
                return 0;
            }
            if (LOWORD(wparam) == ID_TOGGLE_CATEGORIES) {
                app->show_categories = !app->show_categories;
                Store native(app->native_path);
                native.set_setting("show_categories",
                                   app->show_categories ? L"1" : L"0");
                int show = app->show_categories ? SW_SHOW : SW_HIDE;
                if (app->tree) ShowWindow(app->tree, show);
                if (app->categories_label)
                    ShowWindow(app->categories_label, show);
                // Python packs/unpacks the sidebar immediately; Win32
                // ShowWindow does not reflow siblings, so re-run the band
                // layout now instead of waiting for the next resize.
                RECT area{};
                GetClientRect(hwnd, &area);
                SendMessageW(hwnd, WM_SIZE, SIZE_RESTORED,
                             MAKELPARAM(area.right, area.bottom));
                return 0;
            }
            if (LOWORD(wparam) == ID_DETAILS_TOGGLE) {
                app->show_details = !app->show_details;
                Store native(app->native_path);
                native.set_setting("show_details",
                                   app->show_details ? L"1" : L"0");
                if (app->details)
                    ShowWindow(app->details,
                               app->show_details ? SW_SHOW : SW_HIDE);
                // Same immediate reflow as the categories toggle: the list
                // must grow/shrink without a manual window resize.
                RECT area{};
                GetClientRect(hwnd, &area);
                SendMessageW(hwnd, WM_SIZE, SIZE_RESTORED,
                             MAKELPARAM(area.right, area.bottom));
                return 0;
            }
            if (LOWORD(wparam) >= ID_ARRANGE_FIRST &&
                LOWORD(wparam) <= ID_ARRANGE_LAST) {
                toggle_download_sort(app, arrange_sort_key(
                    int(LOWORD(wparam) - ID_ARRANGE_FIRST)));
                return 0;
            }
            if (LOWORD(wparam) == ID_ARRANGE_DESCENDING) {
                toggle_download_sort(app, app->sort_key);
                return 0;
            }
            if (LOWORD(wparam) == ID_HOST_THREADS) {
                Store native(app->native_path);
                std::wstring current = native.setting("host_threads");
                if (current.empty()) current = L"{}";
                std::wstring text;
                if (prompt_number(hwnd, current, text,
                        L"Per-server connection limits (host=threads, JSON), e.g. {\"slow.test\": 2}:",
                        L"Options")) {
                    Json parsed;
                    if (JsonParser(utf8(text)).parse(parsed) &&
                        parsed.type == Json::Type::object)
                        native.set_setting("host_threads", text);
                }
                return 0;
            }
            if (LOWORD(wparam) >= ID_START_QUEUE_FIRST &&
                LOWORD(wparam) <= ID_STOP_QUEUE_LAST) {
                bool start = LOWORD(wparam) <= ID_START_QUEUE_LAST;
                size_t i = size_t(LOWORD(wparam) -
                    (start ? ID_START_QUEUE_FIRST : ID_STOP_QUEUE_FIRST));
                std::wstring target;
                if (i < app->queue_menu_targets.size()) {
                    target = app->queue_menu_targets[i];
                } else {
                    // Synthetic command (tests, keyboard accelerators) with
                    // no open menu: fall back to the persisted queue order.
                    Store native(app->native_path);
                    auto queues = native.queues();
                    if (i < queues.size()) target = queues[i].name;
                }
                if (!target.empty()) {
                    if (start)
                        start_queue_named(app, target);
                    else
                        stop_queue_named(app, target);
                }
                return 0;
            }
            if (LOWORD(wparam) == ID_NEW_QUEUE) {
                Store native(app->native_path);
                int number = 2;
                for (;;) {
                    std::wstring candidate = L"Queue " + std::to_wstring(number);
                    bool used = false;
                    for (const auto& info : app->queues)
                        if (info.name == candidate) { used = true; break; }
                    if (!used) {
                        native.save_queue(candidate, app->max_concurrent, false);
                        app->queues = native.queues();
                        const Row* row = app->selected();
                        if (row && !row->legacy) native.assign_queue(row->id, candidate);
                        app->refresh();
                        advance_queue(app);
                        return 0;
                    }
                    ++number;
                }
            }
            if (LOWORD(wparam) == ID_QUEUE_LIMIT) {
                const Row* row = app->selected();
                if (!row || row->legacy) return 0;
                std::wstring name = row->queue.empty() ? L"Default" : row->queue;
                Store native(app->native_path);
                for (auto& info : app->queues) {
                    if (info.name != name) continue;
                    std::wstring text;
                    // Python QueueDialog field label (app/dialogs.py:508).
                    if (prompt_number(hwnd, std::to_wstring(info.max_active), text,
                            L"Files at once:", L"Queues")) {
                        info.max_active = std::clamp(int(_wtoi(text.c_str())), 1, 16);
                        native.save_queue(info.name, info.max_active, info.running);
                        app->refresh();
                    }
                    return 0;
                }
                return 0;
            }
            if (LOWORD(wparam) == ID_QUEUE_RETRIES) {
                const Row* row = app->selected();
                if (!row || row->legacy) return 0;
                std::wstring name = row->queue.empty() ? L"Default" : row->queue;
                Store native(app->native_path);
                for (auto& info : app->queues) {
                    if (info.name != name) continue;
                    std::wstring text;
                    // Python Scheduler field label (app/dialogs.py:820).
                    if (prompt_number(hwnd, std::to_wstring(info.max_retries), text,
                            L"Retries:", L"Scheduler")) {
                        info.max_retries = ui_windows::clamp_queue_retries(_wtoi(text.c_str()));
                        native.save_queue(info.name, info.max_active,
                                          info.running, info.max_retries);
                        app->refresh();
                    }
                    return 0;
                }
                return 0;
            }
            if (LOWORD(wparam) == ID_QUEUE_SCHEDULE) {
                // Scheduler dialog replaces the former raw-JSON prompt.
                const Row* row = app->selected();
                if (!row || row->legacy) return 0;
                open_scheduler_dialog(app,
                    row->queue.empty() ? L"Default" : row->queue);
                return 0;
            }
            if (LOWORD(wparam) == ID_SIDEBAR_START_QUEUE) {
                if (!app->sidebar_menu_target.empty())
                    start_queue_named(app, app->sidebar_menu_target);
                return 0;
            }
            if (LOWORD(wparam) == ID_SIDEBAR_STOP_QUEUE) {
                if (!app->sidebar_menu_target.empty())
                    stop_queue_named(app, app->sidebar_menu_target);
                return 0;
            }
            if (LOWORD(wparam) == ID_SIDEBAR_SCHEDULER) {
                open_scheduler_dialog(app, app->sidebar_menu_target);
                return 0;
            }
            if (LOWORD(wparam) == ID_SIDEBAR_REMOVE_QUEUE) {
                std::wstring name = app->sidebar_menu_target;
                if (name.empty() || name == L"Default") return 0;
                int choice = MessageBoxW(hwnd,
                    (L"Remove “" + name + L"”?\n\n"
                     L"Yes: move its downloads to the Main download queue.\n"
                     L"No: leave them paused and unassigned.\n"
                     L"Cancel: keep the queue.\n\n"
                     L"Files already downloaded and all chunks are kept.").c_str(),
                    L"Remove queue", MB_YESNOCANCEL | MB_ICONQUESTION);
                if (choice == IDCANCEL) return 0;
                Store store(app->native_path);
                if (!delete_queue_from_ui(app, store, name, choice == IDYES)) {
                    MessageBoxW(hwnd, L"Could not remove the queue.", L"MyDM",
                                MB_ICONERROR);
                    return 0;
                }
                if (app->active_queue == name) {
                    app->active_queue = L"Default";
                    store.set_setting("selected_queue", L"Default");
                    app->filter = {SidebarFilter::Kind::queue, L"Default"};
                }
                app->queues = store.queues();
                app->refresh();
                return 0;
            }
            if (LOWORD(wparam) == ID_SIDEBAR_OPEN_PROJECT) {
                open_grabber(app, utf8(app->sidebar_menu_target));
                return 0;
            }
            if (LOWORD(wparam) == ID_SIDEBAR_DELETE_PROJECT) {
                std::wstring name = app->sidebar_menu_target;
                std::wstring message = L"Delete grabber project “" + name +
                    L"”?\n\nFiles already downloaded by this project are kept.";
                if (MessageBoxW(hwnd, message.c_str(), L"Delete project",
                                MB_YESNO | MB_ICONQUESTION) != IDYES) return 0;
                Store store(app->native_path);
                auto projects = load_grabber_projects(store);
                if (grabber_projects::delete_project(projects, utf8(name)) &&
                    save_grabber_projects(store, projects))
                    app->refresh();
                else
                    MessageBoxW(hwnd, L"Project not found.", L"Site grabber",
                                MB_ICONWARNING);
                return 0;
            }
            if (LOWORD(wparam) == ID_REMOVE_FROM_QUEUE) {
                // Python _remove_selected_from_queue (app/main.py:2602-2616)
                // clears queue_name; native treats an empty name as the
                // Default ("Main") queue, so assign there explicitly.
                std::vector<long long> ids = app->selected_ids();
                if (!ids.empty()) {
                    Store native(app->native_path);
                    for (long long id : ids) native.assign_queue(id, L"Default");
                    app->refresh();
                    advance_queue(app);
                }
                return 0;
            }
            if (LOWORD(wparam) >= ID_ASSIGN_QUEUE_FIRST &&
                LOWORD(wparam) <= ID_ASSIGN_QUEUE_LAST) {
                size_t i = size_t(LOWORD(wparam) - ID_ASSIGN_QUEUE_FIRST);
                if (i < app->queues.size()) {
                    std::vector<long long> ids = app->selected_ids();
                    if (!ids.empty()) {
                        Store native(app->native_path);
                        for (long long id : ids) {
                            Row target = native.find(id);
                            if (target.id == id &&
                                target.status != L"completed")
                                native.assign_queue(id, app->queues[i].name);
                        }
                        app->refresh();
                        advance_queue(app);
                    }
                }
                return 0;
            }
            {
            auto find_next_walk = [&](const std::wstring& term) -> bool {
                // Python find_next (main.py:3547-3570): walk the displayed
                // rows from the current selection, wrapping; the haystack
                // is the displayed cell text plus filename/description.
                // The list is never filtered by finding.
                if (term.empty() || app->shown.empty()) return false;
                int current = ListView_GetNextItem(app->list, -1, LVNI_SELECTED);
                int count = int(app->shown.size());
                std::wstring needle = folded(term);
                for (int step = 1; step <= count; ++step) {
                    int index = (current + step) % count;
                    const Row& candidate = app->shown[size_t(index)];
                    std::wstring haystack =
                        folded(candidate.filename) + L" " +
                        folded(candidate.description) + L" " +
                        folded(candidate.status);
                    if (candidate.size > 0)
                        haystack += L" " + folded(format_size_py(candidate.size));
                    if (haystack.find(needle) == std::wstring::npos) continue;
                    ListView_SetItemState(app->list, -1, 0, LVIS_SELECTED);
                    ListView_SetItemState(app->list, index,
                                          LVIS_SELECTED | LVIS_FOCUSED,
                                          LVIS_SELECTED | LVIS_FOCUSED);
                    ListView_EnsureVisible(app->list, index, FALSE);
                    SetFocus(app->list);
                    app->selection_changed();
                    return true;
                }
                return false;
            };
            if (LOWORD(wparam) == ID_FIND) {
                if (app->ui_test_mode) {
                    SetFocus(app->search);
                    SendMessageW(app->search, EM_SETSEL, 0, -1);
                    return 0;
                }
                std::wstring term = app->find_term;
                if (!prompt_number(hwnd, term, term,
                                   L"Find in download list:", L"Find"))
                    return 0;
                if (term.empty()) return 0;  // next Ctrl-F reopens the prompt
                app->find_term = term;
                if (!find_next_walk(term))
                    MessageBoxW(hwnd, L"No further matches found.", L"MyDM",
                                MB_ICONINFORMATION);
                return 0;
            }
            if (LOWORD(wparam) == ID_FIND_NEXT) {
                if (app->ui_test_mode) {
                    if (app->query.empty() || app->shown.empty()) {
                        SetFocus(app->search);
                        return 0;
                    }
                    find_next_walk(app->query);
                    return 0;
                }
                if (app->find_term.empty()) {
                    std::wstring term;
                    if (!prompt_number(hwnd, term, term,
                                       L"Find in download list:", L"Find"))
                        return 0;
                    if (term.empty()) return 0;
                    app->find_term = term;
                }
                if (!find_next_walk(app->find_term))
                    MessageBoxW(hwnd, L"No further matches found.", L"MyDM",
                                MB_ICONINFORMATION);
                return 0;
            }
            }
            if (LOWORD(wparam) >= ID_DBLCLICK_FIRST &&
                LOWORD(wparam) <= ID_DBLCLICK_LAST) {
                const wchar_t* values[] = {L"properties", L"file",
                                           L"folder", L"nothing"};
                app->double_click_action =
                    values[LOWORD(wparam) - ID_DBLCLICK_FIRST];
                Store native(app->native_path);
                native.set_setting("double_click_action",
                                   app->double_click_action);
                return 0;
            }
            if (LOWORD(wparam) == ID_PROPERTIES) {
                const Row* selected_row = app->selected();
                if (!selected_row) return 0;
                open_properties_dialog(app, *selected_row);
                return 0;
            }
            if (LOWORD(wparam) == ID_REDOWLOAD) {
                const Row* selected_row = app->selected();
                if (!selected_row || selected_row->legacy ||
                    app->is_running(selected_row->id) ||
                    selected_row->status == L"downloading" ||
                    selected_row->status == L"awaiting" ||
                    selected_row->status == L"queued") return 0;
                Row row = *selected_row;
                Store native(app->native_path);
                if (!native.valid()) return 0;
                // Redownload is a fresh start, not a resume: a stale Refresh
                // Address wait for this job is abandoned silently and the old
                // partial cannot be adopted by the restarted job.
                stop_refresh_wait(app, false);
                std::wstring partial = s8_operable_partial(app, native, row);
                if (!partial.empty()) DeleteFileW(partial.c_str());
                // A completed file would collide when the new download is
                // published. Move it aside first; a successful redownload
                // deletes the backup, a failed one leaves it recoverable.
                std::wstring backup = row.path + L".redownload-old";
                if (GetFileAttributesW(row.path.c_str()) != INVALID_FILE_ATTRIBUTES) {
                    if (!MoveFileExW(row.path.c_str(), backup.c_str(),
                                     MOVEFILE_REPLACE_EXISTING)) {
                        MessageBoxW(hwnd,
                            L"The existing file is in use and cannot be replaced.",
                            L"MyDM", MB_ICONERROR);
                        return 0;
                    }
                }
                if (!native.restart_from_scratch(row.id)) {
                    if (GetFileAttributesW(backup.c_str()) !=
                        INVALID_FILE_ATTRIBUTES)
                        MoveFileExW(backup.c_str(), row.path.c_str(),
                                    MOVEFILE_REPLACE_EXISTING);
                    MessageBoxW(hwnd, L"Could not restart the download.",
                                L"MyDM", MB_ICONERROR);
                    return 0;
                }
                // The old signed hint may already be expired: resolve the
                // durable URL again through the normal refresh path.
                clear_signed_hint(native, row.id);
                // Same resume/refresh contract as any explicit start: a
                // failure offers to refresh the address from its page.
                app->resumed_for_error.insert(row.id);
                app->error_shown.erase(row.id);
                if (native.request_start(row.id)) {
                    bool running = false;
                    for (const auto& info : native.queues())
                        if (info.name == row.queue) running = info.running;
                    if (!running) app->resume_override.insert(row.id);
                    app->queue_running = true;
                }
                app->refresh();
                advance_queue(app);
                return 0;
            }
            if (LOWORD(wparam) == ID_REFRESH_ADDRESS) {
                const Row* selected_row = app->selected();
                if (selected_row) request_refresh_address(app, hwnd, *selected_row, true);
                return 0;
            }
            if (LOWORD(wparam) == ID_MOVE_RENAME) {
                const Row* selected_row = app->selected();
                if (!selected_row || selected_row->legacy ||
                    app->is_running(selected_row->id)) return 0;
                Row row = *selected_row;
                if (row.status != L"queued" && row.status != L"paused" &&
                    row.status != L"error" && row.status != L"canceled" &&
                    row.status != L"completed") return 0;
                std::wstring dest_dir =
                    row.path.substr(0, row.path.find_last_of(L'\\'));
                Store native(app->native_path);
                auto save_row = [&](const std::wstring& chosen) {
                    std::wstring name =
                        chosen.substr(chosen.find_last_of(L"\\/") + 1);
                    return native.set_job_info(
                        row.id, row.description, row.source_url,
                        row.category, row.created_at, L"", name, chosen,
                        L"", row.prompt_kind);
                };
                if (row.status == L"completed" &&
                    GetFileAttributesW(row.path.c_str()) ==
                        INVALID_FILE_ATTRIBUTES) {
                    std::vector<wchar_t> chosen(4096, L'\0');
                    OPENFILENAMEW chooser{};
                    chooser.lStructSize = sizeof(chooser);
                    chooser.hwndOwner = hwnd;
                    chooser.lpstrFilter = L"All files\0*.*\0";
                    chooser.lpstrFile = chosen.data();
                    chooser.nMaxFile = DWORD(chosen.size());
                    chooser.lpstrInitialDir = dest_dir.c_str();
                    chooser.lpstrTitle = L"Locate moved download";
                    chooser.Flags = OFN_PATHMUSTEXIST | OFN_NOCHANGEDIR;
                    if (!GetOpenFileNameW(&chooser)) return 0;
                    std::wstring picked = chosen.data();
                    if (row.size > 0) {
                        WIN32_FILE_ATTRIBUTE_DATA data{};
                        if (!GetFileAttributesExW(picked.c_str(),
                                                  GetFileExInfoStandard,
                                                  &data) ||
                            ((static_cast<long long>(data.nFileSizeHigh) << 32) |
                             data.nFileSizeLow) != row.size) {
                            MessageBoxW(hwnd,
                                L"The selected file size does not match.",
                                L"MyDM", MB_ICONERROR);
                            return 0;
                        }
                    }
                    if (native.path_in_use(picked)) {
                        MessageBoxW(hwnd,
                            L"The destination file already exists.",
                            L"MyDM", MB_ICONERROR);
                        return 0;
                    }
                    save_row(picked);
                    app->refresh();
                    return 0;
                }
                std::vector<wchar_t> chosen(4096, L'\0');
                wcscpy_s(chosen.data(), chosen.size(),
                         row.filename.c_str());
                OPENFILENAMEW chooser{};
                chooser.lStructSize = sizeof(chooser);
                chooser.hwndOwner = hwnd;
                chooser.lpstrFilter = L"All files\0*.*\0";
                chooser.lpstrFile = chosen.data();
                chooser.nMaxFile = DWORD(chosen.size());
                chooser.lpstrInitialDir = dest_dir.c_str();
                chooser.lpstrTitle = L"Save As";
                chooser.Flags = OFN_PATHMUSTEXIST | OFN_NOCHANGEDIR;
                if (!GetSaveFileNameW(&chooser)) return 0;
                std::wstring picked = chosen.data();
                if (folded(picked) == folded(row.path)) return 0;
                if (GetFileAttributesW(picked.c_str()) !=
                        INVALID_FILE_ATTRIBUTES ||
                    native.path_in_use(picked)) {
                    MessageBoxW(hwnd,
                        L"The destination file already exists.",
                        L"MyDM", MB_ICONERROR);
                    return 0;
                }
                bool ok = true;
                if (row.status == L"completed") {
                    std::wstring move_detail;
                    ok = move_file_across_volumes(row.path, picked, move_detail);
                } else {
                    Row moved = row;
                    moved.filename =
                        picked.substr(picked.find_last_of(L"\\/") + 1);
                    moved.path = picked;
                    std::wstring old_partial = s8_operable_partial(app, native, row);
                    // Same rule as the context-menu move: a stored identity
                    // stays with the job; a legacy path follows the name.
                    std::wstring new_partial = row.partial_path.empty()
                        ? app->legacy_partial_path(moved) : old_partial;
                    if (old_partial != new_partial &&
                        GetFileAttributesW(old_partial.c_str()) !=
                        INVALID_FILE_ATTRIBUTES) {
                        ok = MoveFileExW(old_partial.c_str(),
                                         new_partial.c_str(),
                                         MOVEFILE_REPLACE_EXISTING) != FALSE;
                        if (ok) native.set_partial_path(row.id, new_partial);
                    }
                }
                if (!ok) {
                    MessageBoxW(hwnd, L"Could not move the file.", L"MyDM",
                                MB_ICONERROR);
                    return 0;
                }
                save_row(picked);
                app->refresh();
                return 0;
            }
            if (LOWORD(wparam) == ID_SEARCH && HIWORD(wparam) == EN_CHANGE) {
                wchar_t text[257]{};
                GetWindowTextW(app->search, text, 257);
                app->query = text;
                app->refresh();
                return 0;
            }
            if (LOWORD(wparam) == ID_ADD || LOWORD(wparam) == ID_SAVE_AS) {
                if (app->ui_test_mode)
                    add_from_input(app, LOWORD(wparam) == ID_SAVE_AS);
                else
                    open_add_link(app);
                return 0;
            }
            if (LOWORD(wparam) == ID_DOWNLOAD_FOLDER) {
                BROWSEINFOW browse{};
                browse.hwndOwner = hwnd;
                browse.lpszTitle = L"Browse For Folder";
                browse.ulFlags = BIF_RETURNONLYFSDIRS;
                LPITEMIDLIST choice = SHBrowseForFolderW(&browse);
                if (choice) {
                    wchar_t folder[MAX_PATH]{};
                    if (SHGetPathFromIDListW(choice, folder)) {
                        Store native(app->native_path);
                        if (native.set_setting("download_dir", folder))
                            app->folder = folder;
                        else
                            MessageBoxW(hwnd, L"Could not save the folder setting.",
                                        L"MyDM", MB_ICONERROR);
                    }
                    CoTaskMemFree(choice);
                }
                return 0;
            }
            if (LOWORD(wparam) >= ID_CONCURRENCY_FIRST &&
                LOWORD(wparam) <= ID_CONCURRENCY_LAST) {
                int value = int(LOWORD(wparam) - ID_CONCURRENCY_FIRST) + 1;
                Store native(app->native_path);
                if (!native.set_setting("max_concurrent", std::to_wstring(value))) {
                    MessageBoxW(hwnd, L"Could not save the concurrency setting.",
                                L"MyDM", MB_ICONERROR);
                    return 0;
                }
                app->max_concurrent = value;
                CheckMenuRadioItem(app->concurrency_menu, ID_CONCURRENCY_FIRST,
                                   ID_CONCURRENCY_LAST, LOWORD(wparam), MF_BYCOMMAND);
                advance_queue(app);
                app->refresh();
                return 0;
            }
            if (LOWORD(wparam) == ID_PAUSE) {
                const Row* row = app->selected();
                if (row && !row->legacy) {
                    app->pause_job(row->id);
                    app->refresh();
                }
                return 0;
            }
            if (LOWORD(wparam) == ID_STOP_ALL) {
                app->queue_running = false;
                app->resume_override.clear();
                { Store native(app->native_path); native.clear_all_resume_overrides(); }
                app->stop_all();
                app->refresh();
                return 0;
            }
            if (LOWORD(wparam) == ID_STOP_QUEUE) {
                stop_queue_named(app, app->queue_target());
                return 0;
            }
            if (LOWORD(wparam) == ID_START_QUEUE) {
                start_queue_named(app, app->queue_target());
                return 0;
            }
            if (LOWORD(wparam) == ID_START_QUEUE_PICKER) {
                show_queue_picker(app, app->start_queue_picker, true);
                return 0;
            }
            if (LOWORD(wparam) == ID_STOP_QUEUE_PICKER) {
                show_queue_picker(app, app->stop_queue_picker, false);
                return 0;
            }
            if (LOWORD(wparam) == ID_RESUME) {
                const Row* row = app->selected();
                if (row && !row->legacy && !app->is_running(row->id) &&
                    (row->status == L"paused" || row->status == L"error" ||
                     row->status == L"canceled" ||
                     row->status == L"queued")) {
                    Store native(app->native_path);
                    if (native.request_start(row->id)) {
                        // Python _resumed_for_error: every explicit user
                        // resume of a non-completed row may offer a link
                        // refresh if the next attempt fails. Auto-starts do
                        // not take this path.
                        if (row->status == L"paused" ||
                            row->status == L"error" ||
                            row->status == L"canceled" ||
                            row->status == L"queued") {
                            app->resumed_for_error.insert(row->id);
                            app->error_shown.erase(row->id);
                        }
                        bool running = false;
                        for (const auto& info : native.queues())
                            if (info.name == row->queue) running = info.running;
                        if (!running) app->resume_override.insert(row->id);
                        app->queue_running = true;
                        app->refresh();
                        advance_queue(app); // enforces both queue and global slots
                    }
                }
                return 0;
            }
            if (LOWORD(wparam) == ID_OPEN) {
                const Row* row = app->selected();
                if (row && row->status == L"completed")
                    ShellExecuteW(hwnd, L"open", row->path.c_str(), nullptr,
                                  nullptr, SW_SHOWNORMAL);
                return 0;
            }
            if (LOWORD(wparam) == ID_OPEN_WITH) {
                // Python _open_with (app/main.py:2416-2429) shows the
                // Windows Open With picker via SHOpenWithDialog
                // (app/windows_icons.py:49-64, flags 0x0001|0x0004).
                const Row* row = app->selected();
                if (row && row->status == L"completed" &&
                    GetFileAttributesW(row->path.c_str()) != INVALID_FILE_ATTRIBUTES) {
                    // OPENASINFOW is not in the zig/MinGW headers, so
                    // declare the layout (app/windows_icons.py:54-56)
                    // and resolve SHOpenWithDialog at runtime.
                    struct OpenAsInfo {
                        const wchar_t* file;
                        const wchar_t* cls;
                        DWORD flags;
                    };
                    OpenAsInfo picker{row->path.c_str(), nullptr, 0x0001 | 0x0004};
                    using OpenWithFn = HRESULT(WINAPI*)(HWND, OpenAsInfo*);
                    auto open_with = reinterpret_cast<OpenWithFn>(GetProcAddress(
                        GetModuleHandleW(L"shell32.dll"), "SHOpenWithDialog"));
                    if (open_with) open_with(hwnd, &picker);
                }
                return 0;
            }
            if (LOWORD(wparam) == ID_FOLDER) {
                const Row* row = app->selected();
                if (!row || row->path.empty()) return 0;
                std::wstring folder = row->path.substr(0, row->path.find_last_of(L'\\'));
                ShellExecuteW(hwnd, L"open", folder.c_str(), nullptr, nullptr, SW_SHOWNORMAL);
                return 0;
            }
            if (LOWORD(wparam) == ID_REMOVE) {
                if (app->finishing_removals) return 0;
                auto ids = app->selected_ids();
                std::erase_if(ids, [&](long long id) {
                    return app->pending_removals.count(id) != 0;
                });
                std::vector<std::string> history;
                for (int i = ListView_GetNextItem(app->list, -1, LVNI_SELECTED); i >= 0;
                     i = ListView_GetNextItem(app->list, i, LVNI_SELECTED)) {
                    if (size_t(i) < app->shown.size() && app->shown[i].legacy)
                        history.push_back(app->shown[i].legacy_key);
                }
                if (ids.empty() && history.empty()) return 0;
                bool recycle = false;
                if (show_remove_confirm(hwnd, int(ids.size() + history.size()),
                                        !ids.empty(), recycle) && !app->shutdown) {
                    Store native(app->native_path);
                    bool failed = false;
                    for (const auto& key : history)
                        failed = !native.hide_history_entry(key) || failed;
                    for (long long id : ids) {
                        if (refresh_wait_owns_task(app, id))
                            stop_refresh_wait(app, false);
                        app->pending_removals.emplace(id, recycle);
                        app->pause_job(id);
                    }
                    app->reap();
                    finish_download_removals(app);
                    if (failed)
                        MessageBoxW(hwnd, L"Could not remove a history entry.", L"MyDM",
                                    MB_ICONERROR);
                    app->refresh();
                }
                return 0;
            }
            if (LOWORD(wparam) == ID_CLEAR_HOST_PROFILES) {
                if (MessageBoxW(hwnd,
                        L"Forget the learned per-host download settings?",
                        L"Clear learned hosts",
                        MB_YESNO | MB_ICONQUESTION) == IDYES) {
                    Store native(app->native_path);
                    if (!native.clear_host_profiles())
                        MessageBoxW(hwnd, L"Could not clear learned hosts.",
                                    L"MyDM", MB_ICONERROR);
                }
                return 0;
            }
            if (LOWORD(wparam) == ID_CLEAR_COMPLETED) {
                if (MessageBoxW(hwnd,
                        L"Remove every completed entry from the download list?\n"
                        L"Downloaded files stay on disk.",
                        L"Clear completed entries", MB_YESNO | MB_ICONQUESTION) == IDYES) {
                    Store native(app->native_path);
                    Store legacy(app->legacy_path, true);
                    std::vector<std::string> history;
                    for (const Row& row : legacy.rows(true))
                        if (row.status == L"completed") history.push_back(row.legacy_key);
                    if (!native.remove_completed(history))
                        MessageBoxW(hwnd, L"Could not clear completed entries.",
                                    L"MyDM", MB_ICONERROR);
                    app->refresh();
                }
                return 0;
            }
            if (LOWORD(wparam) == ID_HELP) {
                // Registration > About this build: same About topic as
                // Help > About MyDM (make_about_topic), IPC offline in the
                // native preview (no IPC server in this process).
                Store native(app->native_path);
                std::wstring channel = native.setting("update_channel");
                auto topic = ui_dialogs2::make_about_topic(
                    ui_dialogs2::kAppVersion,
                    channel.empty() ? "beta" : utf8(channel),
                    "offline", utf8(app->folder));
                ui_dialogs2::show_help_topic(hwnd, topic);
                return 0;
            }
            break;
        case WM_INITMENUPOPUP: {
            HMENU popup = reinterpret_cast<HMENU>(wparam);
            // Python rebuilds menus on every click so states are current;
            // WM_INITMENUPOPUP is Win32's equivalent hook.
            if (popup == app->start_queue_menu ||
                popup == app->stop_queue_menu) {
                bool start = popup == app->start_queue_menu;
                while (RemoveMenu(popup, 0, MF_BYPOSITION)) {}
                Store db(app->native_path);
                auto queues = db.queues();
                if (queues.empty())
                    queues.push_back({L"Default", app->max_concurrent, 0, true, L""});
                int first = start ? ID_START_QUEUE_FIRST : ID_STOP_QUEUE_FIRST;
                int last = start ? ID_START_QUEUE_LAST : ID_STOP_QUEUE_LAST;
                app->queue_menu_targets.clear();
                for (size_t i = 0; i < queues.size() &&
                     first + int(i) <= last; ++i) {
                    AppendMenuW(popup, MF_STRING, first + int(i),
                                queues[i].name.c_str());
                    app->queue_menu_targets.push_back(queues[i].name);
                }
            }
            {
                HMENU top = GetMenu(hwnd);
                const Row* row = app->selected();
                bool finished = row && row->status == L"completed";
                bool stopped = row && (row->status == L"paused" ||
                                       row->status == L"error" ||
                                       row->status == L"canceled");
                bool active = row && (row->status == L"downloading" ||
                                      row->status == L"queued");
                auto enable = [&](int id, bool on) {
                    // IDs can appear more than once (Pause/Stop Download,
                    // Pause All/Stop All); EnableMenuItem by command only
                    // touches the first match, so walk every menu position.
                    auto walk = [&](auto&& self, HMENU menu) -> void {
                        int count = menu ? GetMenuItemCount(menu) : 0;
                        for (int i = 0; i < count; ++i) {
                            if (GetMenuItemID(menu, UINT(i)) == UINT(id))
                                EnableMenuItem(menu, UINT(i), MF_BYPOSITION |
                                    (on ? MF_ENABLED : MF_GRAYED));
                            if (HMENU child = GetSubMenu(menu, i))
                                self(self, child);
                        }
                    };
                    walk(walk, GetMenu(hwnd));
                };
                enable(ID_RESUME, bool(row) && (stopped || active));
                enable(ID_PAUSE, active);
                // The Stop tile is accent-colored while the selected download
                // is active, so repaint it when that state can have changed.
                if (app->pause) InvalidateRect(app->pause, nullptr, TRUE);
                enable(ID_REMOVE, app->can_remove_selection());
                enable(ID_REDOWLOAD,
                       bool(row) && !row->legacy && (finished || stopped));
                enable(ID_OPEN, finished);
                enable(ID_FOLDER, finished);
                enable(ID_PROPERTIES, bool(row) && !row->legacy);
                bool any_active = app->busy();
                if (!any_active) {
                    Store db(app->native_path);
                    for (const auto& r : db.rows())
                        if (r.status == L"downloading" ||
                            r.status == L"queued") { any_active = true; break; }
                }
                enable(ID_STOP_ALL, any_active);
                if (app->arrange_menu) {
                    int idx = arrange_menu_index(app->sort_key);
                    if (idx >= 0)
                        CheckMenuRadioItem(app->arrange_menu,
                                           ID_ARRANGE_FIRST, ID_ARRANGE_LAST,
                                           ID_ARRANGE_FIRST + idx, MF_BYCOMMAND);
                    CheckMenuItem(app->arrange_menu, ID_ARRANGE_DESCENDING,
                                  MF_BYCOMMAND | (app->sort_ascending
                                      ? MF_UNCHECKED : MF_CHECKED));
                }
                // Python rebuilds the menu per click, so "Light mode" is
                // always checked from the current theme (main.py:1888-1891).
                CheckMenuItem(top, ID_THEME_DARK, MF_BYCOMMAND |
                    (app->dark_theme ? MF_UNCHECKED : MF_CHECKED));
                MENUITEMINFOW info{};
                info.cbSize = sizeof(info);
                info.fMask = MIIM_STRING;
                if (GetMenuItemInfoW(top, ID_TOGGLE_CATEGORIES, FALSE, &info)) {
                    info.dwTypeData = const_cast<wchar_t*>(
                        app->show_categories ? L"Hide categories"
                                             : L"Show categories");
                    SetMenuItemInfoW(top, ID_TOGGLE_CATEGORIES, FALSE, &info);
                }
            }
            native_theme_menus::prepare(popup, app->dark_theme);
            return 0;
        }
        case WM_MENUCHAR:
            return native_theme_menus::mnemonic(
                wparam, reinterpret_cast<HMENU>(lparam));
        case WM_MEASUREITEM:
            if (native_theme_menus::measure(
                    hwnd, reinterpret_cast<MEASUREITEMSTRUCT*>(lparam),
                    ui_font(false)))
                return TRUE;
            break;
        case WM_DRAWITEM:
            if (native_theme_menus::draw(
                    reinterpret_cast<const DRAWITEMSTRUCT*>(lparam),
                    app->dark_theme, ui_font(false)))
                return TRUE;
            if (draw_toolbar_button(
                    app, reinterpret_cast<const DRAWITEMSTRUCT*>(lparam)))
                return TRUE;
            break;
        case WM_NOTIFY: {
            auto* notice = reinterpret_cast<NMHDR*>(lparam);
            if (notice->code == NM_CUSTOMDRAW && notice->hwndFrom == app->list)
                return draw_task_row(app, reinterpret_cast<NMLVCUSTOMDRAW*>(lparam));
            // Header custom-draw is handled by header_theme_proc on the
            // header itself; the ListView does not forward it here.
            if (notice->code == NM_CUSTOMDRAW && notice->hwndFrom == app->tree) {
                auto* draw = reinterpret_cast<NMTVCUSTOMDRAW*>(lparam);
                if (draw->nmcd.dwDrawStage == CDDS_PREPAINT)
                    return CDRF_NOTIFYITEMDRAW;
                if (draw->nmcd.dwDrawStage == CDDS_ITEMPREPAINT) {
                    Palette colors = palette_for(app->dark_theme);
                    bool selected = (draw->nmcd.uItemState & CDIS_SELECTED) != 0;
                    // Suppress the common control's system-white selection
                    // and focus fill. The palette selection/focus is painted
                    // below and at ITEMPOSTPAINT, respectively.
                    draw->nmcd.uItemState &= ~(CDIS_SELECTED | CDIS_FOCUS);
                    draw->clrText = selected ? RGB(255, 255, 255) : colors.fg;
                    draw->clrTextBk = selected ? colors.selected : colors.row;
                    return CDRF_NEWFONT | (selected ? CDRF_NOTIFYPOSTPAINT : 0);
                }
                if (draw->nmcd.dwDrawStage == CDDS_ITEMPOSTPAINT &&
                    GetFocus() == app->tree &&
                    TreeView_GetSelection(app->tree) ==
                        reinterpret_cast<HTREEITEM>(draw->nmcd.dwItemSpec)) {
                    RECT focus = draw->nmcd.rc;
                    InflateRect(&focus, -1, -1);
                    DrawFocusRect(draw->nmcd.hdc, &focus);
                    return CDRF_DODEFAULT;
                }
            }
            if (notice->hwndFrom == app->tree &&
                (notice->code == TVN_SELCHANGEDW || notice->code == TVN_SELCHANGEDA)) {
                if (app->sidebar_rebuilding) return 0;
                // Both mouse and keyboard changes carry the newly selected
                // item's lParam. Ignore the transient deselection on deletion.
                auto* change = reinterpret_cast<NMTREEVIEWW*>(lparam);
                size_t index = size_t(change->itemNew.lParam);
                if (!change->itemNew.hItem || index >= app->sidebar_entries.size()) return 0;
                using Kind = SidebarFilter::Kind;
                app->filter = app->sidebar_entries[index].filter;
                const auto& decoded = app->filter;
                if (decoded.kind == Kind::queue) {
                    app->active_queue = decoded.name;
                    Store native(app->native_path);
                    native.set_setting("selected_queue", decoded.name);
                } else if (decoded.kind != Kind::all &&
                           decoded.kind != Kind::queues) {
                    // Python clears _active_queue for every non-queue
                    // filter except All Downloads/Queues (main.py:1956-57).
                    app->active_queue.clear();
                }
                app->refresh();
                return 0;
            }
            if (notice->hwndFrom == app->tree && notice->code == NM_RCLICK) {
                // Python _queue_context_menu (app/main.py:2040-2078) for
                // Queues and Grabber project nodes.
                POINT point{};
                GetCursorPos(&point);
                POINT local = point;
                ScreenToClient(app->tree, &local);
                TVHITTESTINFO hit{};
                hit.pt = local;
                HTREEITEM item = TreeView_HitTest(app->tree, &hit);
                if (!item) return 0;
                TVITEMW info{};
                info.mask = TVIF_PARAM;
                info.hItem = item;
                if (!TreeView_GetItem(app->tree, &info)) return 0;
                size_t index = size_t(info.lParam);
                if (index >= app->sidebar_entries.size()) return 0;
                SidebarEntry entry = app->sidebar_entries[index];
                using Kind = SidebarFilter::Kind;
                HMENU popup = CreatePopupMenu();
                if (!popup) return 0;
                if (entry.filter.kind == Kind::project) {
                    AppendMenuW(popup, MF_STRING, ID_SIDEBAR_OPEN_PROJECT,
                                L"Open project…");
                    AppendMenuW(popup, MF_STRING, ID_SIDEBAR_DELETE_PROJECT,
                                L"Delete project…");
                } else if (entry.filter.kind == Kind::queue) {
                    bool running = false;
                    for (const auto& q : app->queues)
                        if (q.name == entry.filter.name) running = q.running;
                    AppendMenuW(popup, MF_STRING | (running ? MF_GRAYED : 0),
                                ID_SIDEBAR_START_QUEUE, L"Start queue");
                    AppendMenuW(popup, MF_STRING | (running ? 0 : MF_GRAYED),
                                ID_SIDEBAR_STOP_QUEUE, L"Stop queue");
                    AppendMenuW(popup, MF_SEPARATOR, 0, nullptr);
                    AppendMenuW(popup, MF_STRING, ID_SIDEBAR_SCHEDULER,
                                L"Open Scheduler…");
                    AppendMenuW(popup, MF_STRING |
                                (entry.filter.name == L"Default" ? MF_GRAYED : 0),
                                ID_SIDEBAR_REMOVE_QUEUE, L"Remove queue…");
                } else {
                    DestroyMenu(popup);
                    return 0;
                }
                app->sidebar_menu_target = entry.filter.name;
                app->sidebar_menu_kind = entry.filter.kind;
                // Selecting the node also updates the active queue before a
                // command runs, matching Python's selection_set in the menu.
                TreeView_SelectItem(app->tree, item);
                SetForegroundWindow(hwnd);
                int action = TrackPopupMenu(
                    popup, TPM_RETURNCMD | TPM_RIGHTBUTTON,
                    point.x, point.y, 0, hwnd, nullptr);
                DestroyMenu(popup);
                PostMessageW(hwnd, WM_NULL, 0, 0);
                if (action) SendMessageW(hwnd, WM_COMMAND, action, 0);
                return 0;
            }
            if (notice->idFrom == ID_LIST && notice->code == HDN_ENDDRAG) {
                HWND header = ListView_GetHeader(app->list);
                int order[7];
                if (header && Header_GetOrderArray(header, 7, order)) {
                    for (int i = 0; i < 7; ++i) app->col_order[i] = order[i];
                    // File Name and Description are pinned first/last.
                    normalize_column_order(app->col_order);
                    Header_SetOrderArray(header, 7, app->col_order);
                    Store native(app->native_path);
                    persist_column_layout(app, native);
                    update_header_sort_indicator(app);
                    app->refresh();
                }
                return 0;
            }
            if (notice->idFrom == ID_LIST && notice->code == HDN_ENDTRACK) {
                // Column widths are stored per original column index; the
                // header order array does not renumber them.
                for (int key = 0; key < 7; ++key) {
                    int w = ListView_GetColumnWidth(app->list, key);
                    if (w > 0)
                        app->col_widths[key] = MulDiv(w, 96, app->dpi);
                }
                Store native(app->native_path);
                persist_column_layout(app, native);
                return 0;
            }
            if (notice->idFrom == ID_LIST && notice->code == LVN_COLUMNCLICK) {
                int display = reinterpret_cast<NMLISTVIEW*>(lparam)->iSubItem;
                int key = display >= 0 && display < 7
                    ? app->col_order[display] : -1;
                if (key >= 0) toggle_download_sort(app, python_column_keys[key]);
                return 0;
            }
            if (notice->idFrom == ID_LIST && notice->code == LVN_KEYDOWN) {
                // Multi-select keys (Task 7): Delete removes the selection,
                // Return runs the double-click action, Ctrl-A selects all,
                // Esc clears, Ctrl-M is Move/Rename (Python pane bindings).
                auto* key = reinterpret_cast<NMLVKEYDOWN*>(lparam);
                bool ctrl = (GetKeyState(VK_CONTROL) & 0x8000) != 0;
                if (key->wVKey == VK_DELETE) {
                    SendMessageW(hwnd, WM_COMMAND, ID_REMOVE, 0);
                    return TRUE;
                }
                if (key->wVKey == VK_RETURN) {
                    run_double_click_action(app);
                    return TRUE;
                }
                if (key->wVKey == VK_ESCAPE) {
                    ListView_SetItemState(app->list, -1, 0, LVIS_SELECTED);
                    app->selection_changed();
                    return TRUE;
                }
                if (ctrl && key->wVKey == 'A') {
                    int count = ListView_GetItemCount(app->list);
                    for (int i = 0; i < count; ++i)
                        ListView_SetItemState(app->list, i, LVIS_SELECTED,
                                              LVIS_SELECTED);
                    app->selection_changed();
                    return TRUE;
                }
                if (ctrl && key->wVKey == 'M') {
                    SendMessageW(hwnd, WM_COMMAND, ID_MOVE_RENAME, 0);
                    return TRUE;
                }
                return 0;
            }
            if (notice->idFrom == ID_LIST && notice->code == LVN_BEGINDRAG) {
                auto* drag = reinterpret_cast<NMLISTVIEW*>(lparam);
                begin_file_drag(app, drag->iItem);
                return 0;
            }
            if (notice->idFrom == ID_LIST && notice->code == LVN_ITEMCHANGED) {
                app->selection_changed();
                return 0;
            }
            if (notice->idFrom == ID_LIST && notice->code == NM_RCLICK) {
                POINT point{};
                GetCursorPos(&point);
                POINT local = point;
                ScreenToClient(app->list, &local);
                LVHITTESTINFO hit{};
                hit.pt = local;
                int index = ListView_HitTest(app->list, &hit);
                if (index < 0) return 0;
                if ((ListView_GetItemState(app->list, index, LVIS_SELECTED) &
                     LVIS_SELECTED) == 0) {
                    // Right-clicking an unselected row selects only it;
                    // right-clicking inside a multi-selection keeps it.
                    ListView_SetItemState(app->list, -1, 0, LVIS_SELECTED);
                    ListView_SetItemState(app->list, index,
                                          LVIS_SELECTED | LVIS_FOCUSED,
                                          LVIS_SELECTED | LVIS_FOCUSED);
                } else {
                    ListView_SetItemState(app->list, index, LVIS_FOCUSED,
                                          LVIS_FOCUSED);
                }
                const Row* row = app->selected();
                if (!row) return 0;
                // Order/labels/enabled states follow Python _context_menu
                // (app/main.py:2344-2392). Native-only commands stay out of
                // that hierarchy: Speed limit lives in the trailing Preview
                // cascade after Properties. Every item has a handler.
                HMENU popup = CreatePopupMenu();
                bool completed = row->status == L"completed";
                bool running = !row->legacy && app->is_running(row->id);
                bool stopped = row->status == L"paused" ||
                               row->status == L"error" ||
                               row->status == L"canceled";
                bool movable = !row->legacy && !running &&
                    (row->status == L"queued" || stopped || completed);
                bool redownloadable = !row->legacy && !running &&
                    (completed || stopped);
                AppendMenuW(popup, MF_STRING | (completed ? 0 : MF_GRAYED),
                            ID_OPEN, L"Open");
                AppendMenuW(popup, MF_STRING | (completed ? 0 : MF_GRAYED),
                            ID_OPEN_WITH, L"Open with...");
                AppendMenuW(popup, MF_STRING | (completed ? 0 : MF_GRAYED),
                            ID_FOLDER, L"Open folder");
                AppendMenuW(popup, MF_SEPARATOR, 0, nullptr);
                AppendMenuW(popup, MF_STRING | (movable ? 0 : MF_GRAYED),
                            ID_MOVE_RENAME, L"Move/Rename (Ctrl-M)");
                AppendMenuW(popup, MF_SEPARATOR, 0, nullptr);
                AppendMenuW(popup, MF_STRING |
                            (redownloadable ? 0 : MF_GRAYED),
                            ID_REDOWLOAD, L"Redownload");
                AppendMenuW(popup, MF_STRING | (app->can_remove_selection() ? 0 : MF_GRAYED),
                            ID_REMOVE, L"Remove");
                AppendMenuW(popup, MF_STRING |
                    (row->legacy || !stopped ? MF_GRAYED : 0),
                    ID_REFRESH_ADDRESS, L"Refresh download address");
                if (stopped)
                    AppendMenuW(popup, MF_STRING | (row->legacy ? MF_GRAYED : 0),
                                ID_RESUME, L"Resume Download");
                else if (row->status == L"downloading" || row->status == L"queued")
                    AppendMenuW(popup, MF_STRING | (row->legacy ? MF_GRAYED : 0),
                                ID_PAUSE, L"Stop Download");
                AppendMenuW(popup, MF_SEPARATOR, 0, nullptr);
                bool assignable = false;
                for (int selected_index =
                         ListView_GetNextItem(app->list, -1, LVNI_SELECTED);
                     selected_index >= 0;
                     selected_index = ListView_GetNextItem(
                         app->list, selected_index, LVNI_SELECTED)) {
                    if (size_t(selected_index) < app->shown.size() &&
                        !app->shown[selected_index].legacy &&
                        app->shown[selected_index].status != L"completed")
                        assignable = true;
                }
                auto make_assign_menu = [&]() {
                    HMENU assign = CreatePopupMenu();
                    for (size_t i = 0; i < app->queues.size() &&
                         i < size_t(ID_ASSIGN_QUEUE_LAST - ID_ASSIGN_QUEUE_FIRST + 1); ++i) {
                        std::wstring label = app->queues[i].name;
                        if (label == (row->queue.empty() ? L"Default" : row->queue))
                            label.insert(0, L"\u2713 ");
                        AppendMenuW(assign, MF_STRING | (assignable ? 0 : MF_GRAYED),
                                    ID_ASSIGN_QUEUE_FIRST + int(i), label.c_str());
                    }
                    return assign;
                };
                HMENU add_to_queue = make_assign_menu();
                HMENU move_to_queue = make_assign_menu();
                AppendMenuW(popup, MF_POPUP | (assignable ? 0 : MF_GRAYED),
                            reinterpret_cast<UINT_PTR>(add_to_queue), L"Add to queue");
                AppendMenuW(popup, MF_POPUP | (assignable ? 0 : MF_GRAYED),
                            reinterpret_cast<UINT_PTR>(move_to_queue), L"Move to queue");
                AppendMenuW(popup, MF_STRING |
                    (row->legacy || row->queue.empty() ? MF_GRAYED : 0),
                    ID_REMOVE_FROM_QUEUE, L"Remove from queue");
                AppendMenuW(popup, MF_SEPARATOR, 0, nullptr);
                HMENU double_click_menu = CreatePopupMenu();
                {
                    const wchar_t* labels[] = {L"Properties", L"Open file",
                                               L"Open folder", L"Nothing"};
                    for (int i = 0; i < 4; ++i)
                        AppendMenuW(double_click_menu, MF_STRING,
                            ID_DBLCLICK_FIRST + i, labels[i]);
                }
                AppendMenuW(popup, MF_POPUP,
                            reinterpret_cast<UINT_PTR>(double_click_menu),
                            L"On Double click");
                AppendMenuW(popup, MF_SEPARATOR, 0, nullptr);
                AppendMenuW(popup, MF_STRING, ID_PROPERTIES, L"Properties");
                // Native-only commands stay out of the Python-facing
                // hierarchy; this separate cascade keeps them reachable
                // without interspersing them with Python's items.
                HMENU preview_menu = CreatePopupMenu();
                AppendMenuW(preview_menu, MF_STRING |
                    (row->legacy ? MF_GRAYED : 0),
                    ID_JOB_SPEED, L"Speed limit…");
                AppendMenuW(popup, MF_SEPARATOR, 0, nullptr);
                AppendMenuW(popup, MF_POPUP,
                            reinterpret_cast<UINT_PTR>(preview_menu),
                            L"Preview");
                int action = TrackPopupMenu(popup, TPM_RETURNCMD | TPM_RIGHTBUTTON,
                                             point.x, point.y, 0, hwnd, nullptr);
                DestroyMenu(double_click_menu);
                DestroyMenu(add_to_queue);
                DestroyMenu(move_to_queue);
                DestroyMenu(preview_menu);
                DestroyMenu(popup);
                if (action) SendMessageW(hwnd, WM_COMMAND, action, 0);
                return 0;
            }
            if (notice->idFrom == ID_LIST && notice->code == NM_DBLCLK) {
                run_double_click_action(app);
            }
            return 0;
        }
        case WM_TRAY:
            if (lparam == WM_RBUTTONUP || lparam == WM_CONTEXTMENU) {
                POINT point{};
                GetCursorPos(&point);
                HMENU popup = CreatePopupMenu();
                if (popup) {
                    AppendMenuW(popup, MF_STRING, ID_TRAY_RESTORE, L"Restore");
                    AppendMenuW(popup, MF_SEPARATOR, 0, nullptr);
                    AppendMenuW(popup, MF_STRING, ID_TRAY_EXIT, L"Exit");
                    SetForegroundWindow(hwnd);
                    int action = TrackPopupMenu(popup, TPM_RETURNCMD | TPM_RIGHTBUTTON,
                                                point.x, point.y, 0, hwnd, nullptr);
                    DestroyMenu(popup);
                    // Dismiss the menu when focus returns to the tray.
                    PostMessageW(hwnd, WM_NULL, 0, 0);
                    if (action) SendMessageW(hwnd, WM_COMMAND, action, 0);
                }
                tray_log(app, L"menu");
                return 0;
            }
            if (lparam == WM_LBUTTONDBLCLK) {
                SendMessageW(hwnd, WM_COMMAND, ID_TRAY_RESTORE, 0);
                return 0;
            }
            return 0;
        case WM_CLOSE:
            {
                WINDOWPLACEMENT placement{};
                placement.length = sizeof(placement);
                if (GetWindowPlacement(hwnd, &placement)) {
                    const RECT& normal = placement.rcNormalPosition;
                    std::wstring value =
                        std::to_wstring(normal.left) + L"," +
                        std::to_wstring(normal.top) + L"," +
                        std::to_wstring(normal.right - normal.left) + L"," +
                        std::to_wstring(normal.bottom - normal.top) + L"," +
                        (placement.showCmd == SW_SHOWMAXIMIZED ? L"1" : L"0");
                    Store native(app->native_path);
                    native.set_setting("window_rect", value);
                }
            }
            if (!app->exiting && app->tray_ok) {
                // Close-to-tray, like the Python app: downloads keep running
                // and the tray menu's Exit command is the way out.
                ShowWindow(hwnd, SW_HIDE);
                tray_log(app, L"hide");
                return 0;
            }
            app->shutdown = true;
            app->stop_all();
            app->join_all();
            finish_download_removals(app);
            DestroyWindow(hwnd);
            return 0;
        case WM_DESTROY:
            KillTimer(hwnd, 1);
            // A drag is synchronous, but never leak a handle if the window is
            // destroyed while one is still held.
            close_dragged_files(app);
            // Release the DPI-bound image lists (and their cached shell
            // icon indexes) with the window instead of at process exit.
            if (app->tree)
                TreeView_SetImageList(app->tree, nullptr, TVSIL_NORMAL);
            if (app->list)
                ListView_SetImageList(app->list, nullptr, LVSIL_SMALL);
            if (app->tree_images) {
                ImageList_Destroy(app->tree_images);
                app->tree_images = nullptr;
            }
            if (app->list_images) {
                ImageList_Destroy(app->list_images);
                app->list_images = nullptr;
            }
            app->row_icon_cache.clear();
            app->icon_pixel_size = 0;
            if (app->tray.hWnd) {
                NOTIFYICONDATAW notice = app->tray;
                notice.uFlags = 0;
                Shell_NotifyIconW(NIM_DELETE, &notice);
                app->tray.hWnd = nullptr;
                tray_log(app, L"delete");
            }
            PostQuitMessage(0);
            return 0;
    }
    return DefWindowProcW(hwnd, msg, wparam, lparam);
}

// Hidden CLI: --migrate-python-config <config.json>
//   [--python-downloads <downloads.sqlite3>] [--dry-run]
// Read-only Python DB, append-only/idempotent transactional apply into the
// native preview DB (%LOCALAPPDATA%\MyDM\native-preview.sqlite3). Prints
// counts + warnings (never secret values); exit non-zero when !ok.
int run_python_migration(int argc, wchar_t** argv) {
    std::wstring config_path, downloads_path;
    bool dry_run = false;
    for (int i = 2; i < argc; ++i) {
        if (wcscmp(argv[i], L"--dry-run") == 0) dry_run = true;
        else if (wcscmp(argv[i], L"--python-downloads") == 0 && i + 1 < argc)
            downloads_path = argv[++i];
        else if (config_path.empty()) config_path = argv[i];
    }
    if (config_path.empty()) {
        printf("usage: --migrate-python-config <config.json> "
               "[--python-downloads <db>] [--dry-run]\n");
        return 2;
    }
    std::string config_text = read_file_bytes(config_path);
    auto config_plan =
        python_migration::convert_python_config_text(config_text);
    std::vector<python_migration::PythonDownloadRow> py_rows;
    if (!downloads_path.empty()) {
        Store legacy(downloads_path, true);
        auto rows = legacy.python_rows();
        if (!rows) {
            printf("migration failed: Python downloads database could not be read\n");
            return 1;
        }
        py_rows = std::move(*rows);
    }
    std::wstring native_path =
        env(L"LOCALAPPDATA") + L"\\MyDM\\native-preview.sqlite3";
    Store store(native_path);
    if (!store.valid()) {
        printf("migration failed: native database unavailable\n");
        return 1;
    }
    auto existing_keys = store.existing_identity_keys();
    auto existing_paths = store.existing_paths();
    auto downloads_plan = python_migration::plan_download_rows(
        py_rows, existing_keys, existing_paths);
    python_migration::MigrationReport report;
    if (dry_run) {
        python_migration::NativeSinkModel sink;
        sink.identity_keys = existing_keys;
        sink.paths = existing_paths;
        for (const auto& entry : config_plan.settings)
            sink.settings[entry.first] =
                utf8(store.setting(entry.first.c_str()));
        for (const auto& queue : store.queues())
            sink.queue_names.insert(utf8(queue.name));
        report = python_migration::apply_migration_plan(
            sink, config_plan, downloads_plan, true);
    } else {
        report.ok = config_plan.ok && downloads_plan.ok;
        report.dry_run = false;
        bool ok = report.ok && store.exec("BEGIN IMMEDIATE");
        if (ok) {
            for (const auto& entry : config_plan.settings) {
                std::wstring current = store.setting(entry.first.c_str());
                if (current == wide(entry.second)) {
                    ++report.settings_unchanged;
                } else {
                    if (!store.set_setting(entry.first.c_str(),
                                           wide(entry.second))) ok = false;
                    else ++report.settings_written;
                }
                if (!ok) break;
            }
        }
        if (ok) {
            for (const auto& queue : config_plan.queues) {
                bool existed = false;
                for (const auto& info : store.queues())
                    if (utf8(info.name) == queue.name) existed = true;
                if (existed) {
                    ++report.queues_skipped_existing;
                } else if (store.insert_queue_ignore(
                               queue.name, queue.max_active, queue.running)) {
                    ++report.queues_inserted;
                } else ok = false;
                if (!ok) break;
            }
        }
        if (ok) {
            for (const auto& planned : downloads_plan.rows) {
                if (planned.rejected) {
                    ++report.downloads_rejected;
                    continue;
                }
                if (planned.duplicate) {
                    ++report.downloads_skipped_duplicate;
                    continue;
                }
                if (store.insert_migrated_job(planned.plan))
                    ++report.downloads_inserted;
                else
                    ok = false;
                if (!ok) break;
            }
        }
        if (!ok || !store.exec("COMMIT")) {
            store.exec("ROLLBACK");
            report.ok = false;
        }
        report.warnings = config_plan.warnings;
        report.warnings.insert(report.warnings.end(),
                               downloads_plan.warnings.begin(),
                               downloads_plan.warnings.end());
        report.unknowns_preserved = config_plan.preserved_unknown.size();
    }
    printf("migration %s ok=%d settings_written=%zu settings_unchanged=%zu "
           "queues_inserted=%zu queues_skipped=%zu downloads_inserted=%zu "
           "downloads_skipped_duplicate=%zu downloads_rejected=%zu "
           "unknowns_preserved=%zu\n",
           dry_run ? "dry-run" : "apply", report.ok ? 1 : 0,
           report.settings_written, report.settings_unchanged,
           report.queues_inserted, report.queues_skipped_existing,
           report.downloads_inserted, report.downloads_skipped_duplicate,
           report.downloads_rejected, report.unknowns_preserved);
    for (const auto& warning : report.warnings) {
        // Warning texts carry field names/kinds only -- never values, so
        // credentials and other secrets cannot leak through the report.
        printf("warning [%s] %s: %s\n",
               python_migration::warning_kind_name(warning.kind),
               warning.field.c_str(), warning.message.c_str());
    }
    fflush(stdout);
    return report.ok ? 0 : 1;
}

int WINAPI wWinMain(HINSTANCE instance, HINSTANCE, wchar_t*, int show) {
    // Per-monitor DPI awareness (the manifest also declares it; this is
    // belt-and-braces for loudly-processed launches). Dynamically
    // resolved to avoid a shcore link dependency.
    {
        using SetContextFn = BOOL(WINAPI*)(DPI_AWARENESS_CONTEXT);
        if (HMODULE user32 = GetModuleHandleW(L"user32.dll")) {
            if (auto fn = reinterpret_cast<SetContextFn>(
                    GetProcAddress(user32, "SetProcessDpiAwarenessContext")))
                fn(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
        }
    }
    if (!sql.ready()) {
        MessageBoxW(nullptr, L"Windows SQLite is unavailable.", L"MyDM", MB_ICONERROR);
        return 1;
    }
    int argc = 0;
    wchar_t** argv = CommandLineToArgvW(GetCommandLineW(), &argc);
    if (argv && argc == 2 && wcscmp(argv[1], L"--native-host") == 0) {
        LocalFree(argv);
        return native_host();
    }
    // Chrome/Edge/Firefox launch a registered host with the manifest path as
    // the only argument. Treat that exact shape as native messaging so the
    // manifest can point at this executable directly.
    if (argv && argc == 2 && wcslen(argv[1]) > 5 &&
        _wcsicmp(argv[1] + wcslen(argv[1]) - 5, L".json") == 0) {
        LocalFree(argv);
        return native_host();
    }
    if (argv && argc == 3 && wcscmp(argv[1], L"--self-test") == 0) {
        Store test(argv[2]);
        Row row; row.url = L"https://example.test/file.bin";
        row.origin = L"manual";
        row.filename = L"file.bin"; row.path = L"C:\\test\\file.bin";
        long long id = test.add(row);
        test.update(id, "paused", 25, 100);
        bool settings_ok = test.set_setting("download_dir", L"C:\\test\\Downloads") &&
                           test.setting("download_dir") == L"C:\\test\\Downloads";
        bool speed_ok = test.set_speed_limit(id, 131072) &&
                         test.find(id).speed_limit == 131072;
        Row queued = row;
        queued.filename = L"selected.bin";
        queued.path = L"C:\\test\\selected.bin";
        queued.queue = L"Stopped";
        queued.size = 77;
        long long selected = test.add(queued);
        // A known size supplied by the Add URL preview must reach the insert.
        bool size_ok = selected && test.find(selected).size == 77;
        bool queue_ok = test.save_queue(L"Stopped", 1, false) &&
                        selected && test.request_start(selected) &&
                        test.find(selected).status == L"queued" &&
                        test.find(selected).resume_override &&
                        test.find(selected).queue_position >= 0 &&
                        test.find(id).status == L"paused";
        bool remains_stopped = false;
        for (const auto& info : test.queues())
            if (info.name == L"Stopped") remains_stopped = !info.running;
        // Terminal error detail: persisted code/message are sanitized (no
        // URL path/query, credentials or header secrets), and a retry/start
        // clears them again.
        bool error_ok = selected &&
            test.fail(selected, 0, 0,
                      L"HTTP 403 https://user:pw@example.test/x?token=secret",
                      L"NEEDS_REFRESH") &&
            test.find(selected).error_code == L"NEEDS_REFRESH" &&
            test.find(selected).error_message.find(L"secret") == std::wstring::npos &&
            test.find(selected).error_message.find(L"token=") == std::wstring::npos &&
            test.find(selected).error_message.find(L"user:pw") == std::wstring::npos &&
            test.request_start(selected) &&
            test.find(selected).error_code.empty() &&
            test.find(selected).error_message.empty();
        Row restored = test.find(id);
        int result = settings_ok && speed_ok && queue_ok && remains_stopped &&
                      error_ok && size_ok && id && restored.done == 25 &&
                     restored.size == 100 && restored.path == row.path &&
                     restored.speed_limit == 131072 ? 0 : 2;
        LocalFree(argv);
        return result;
    }
    if (argv && argc >= 3 &&
        wcscmp(argv[1], L"--migrate-python-config") == 0) {
        int result = run_python_migration(argc, argv);
        LocalFree(argv);
        return result;
    }
    // Test hook: run exactly one sync recheck synchronously against the given
    // database (local HTTP fixtures only) and exit 3 when the job was not a
    // due sync member, 0 otherwise.
    if (argv && argc == 4 && wcscmp(argv[1], L"--sync-check") == 0) {
        SyncCheckSettings settings;
        settings.native_path = argv[2];
        Store store(settings.native_path);
        settings.proxy_url = store.setting("proxy_url");
        settings.proxy_bypass = store.setting("proxy_bypass");
        settings.ignore_last_modified =
            store.setting("ignore_last_modified") == L"1";
        SyncCheckResult result = run_sync_check(settings, number(argv[3]));
        LocalFree(argv);
        return result == SyncCheckResult::none ? 3 : 0;
    }
    // Test hook: S8 partial identity/ownership against a scratch database
    // (never the live app state). Exit 0 only when every expectation holds.
    if (argv && argc == 4 && wcscmp(argv[1], L"--s8-partial") == 0) {
        App probe;
        probe.native_path = argv[2];
        const std::wstring sentinel = argv[3];
        probe.temp_dir = sentinel + L"\\temp";
        CreateDirectoryW(probe.temp_dir.c_str(), nullptr);
        Store store(probe.native_path);
        int result = 0;
        auto expect = [&](bool condition) { if (!condition) result = 1; };
        auto make_row = [&](const std::wstring& folder,
                            const std::wstring& name) {
            CreateDirectoryW((sentinel + L"\\" + folder).c_str(), nullptr);
            Row row;
            row.url = L"https://example.test/" + folder + L"/" + name;
            row.filename = name;
            row.path = sentinel + L"\\" + folder + L"\\" + name;
            row.queue = L"Default";
            row.id = store.add(row);
            return row;
        };
        Row a = make_row(L"one", L"a.bin");
        Row b = make_row(L"two", L"a.bin");
        const std::wstring owned = probe.temp_dir + L"\\a.bin.part";
        expect(store.set_partial_path(a.id, owned));
        {
            HANDLE handle = CreateFileW(owned.c_str(), GENERIC_WRITE, 0,
                nullptr, CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
            DWORD written = 0;
            if (handle != INVALID_HANDLE_VALUE) {
                WriteFile(handle, "resume", 6, &written, nullptr);
                CloseHandle(handle);
            }
        }
        // B has no identity: it must never resolve to A's owned file.
        expect(probe.partial_path(store.find(b.id)).empty());
        // An unowned legacy partial is adopted with its bytes intact.
        Row c = make_row(L"three", L"c.bin");
        const std::wstring legacy_c =
            probe.legacy_partial_path(store.find(c.id));
        {
            HANDLE handle = CreateFileW(legacy_c.c_str(), GENERIC_WRITE, 0,
                nullptr, CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
            DWORD written = 0;
            if (handle != INVALID_HANDLE_VALUE) {
                WriteFile(handle, "legacy", 6, &written, nullptr);
                CloseHandle(handle);
            }
        }
        Row fresh_c = store.find(c.id);
        expect(probe.ensure_partial_path(fresh_c, store));
        expect(store.find(c.id).partial_path == legacy_c);
        expect(s8_existing_file_size(legacy_c) == 6);
        // A legacy file owned by another row is never adopted.
        Row d = make_row(L"four", L"d.bin");
        Row e = make_row(L"five", L"d.bin");
        const std::wstring owned_d = probe.temp_dir + L"\\d.bin.part";
        expect(store.set_partial_path(d.id, owned_d));
        {
            HANDLE handle = CreateFileW(owned_d.c_str(), GENERIC_WRITE, 0,
                nullptr, CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
            if (handle != INVALID_HANDLE_VALUE) CloseHandle(handle);
        }
        Row fresh_e = store.find(e.id);
        expect(probe.ensure_partial_path(fresh_e, store));
        expect(store.find(e.id).partial_path != owned_d);
        // Persistence plus idempotent re-open (migration probes run again).
        expect(store.set_last_modified(a.id,
            L"Sun, 06 Nov 1994 08:49:37 GMT"));
        {
            Store again(probe.native_path);
            expect(again.valid());
            expect(again.find(a.id).partial_path == owned);
            expect(again.find(a.id).last_modified ==
                   L"Sun, 06 Nov 1994 08:49:37 GMT");
        }
        LocalFree(argv);
        return result;
    }
    // Test hook: S9 shared destination / thread default / duplicate
    // classifier against a scratch database and sentinel directory (never
    // the live app state). Exit 0 only when every expectation holds.
    if (argv && argc == 4 && wcscmp(argv[1], L"--s9-unify") == 0) {
        App probe;
        probe.native_path = argv[2];
        const std::wstring sentinel = argv[3];
        CreateDirectoryW(sentinel.c_str(), nullptr);
        Store store(probe.native_path);
        int result = 0;
        auto expect = [&](bool condition) { if (!condition) result = 1; };
        // Unset threads resolve to the configured default (never the SQL
        // column default) on both insert paths, and clamp 1..32.
        {
            expect(store.set_setting("threads", L"5"));
            Row unset;
            unset.url = L"https://example.test/threads.bin";
            unset.filename = L"threads.bin";
            unset.path = sentinel + L"\\threads.bin";
            long long unset_id = store.add(unset);
            Row capture_unset = unset;
            capture_unset.filename = L"threads-capture.bin";
            capture_unset.path = sentinel + L"\\threads-capture.bin";
            long long capture_id =
                store.add_capture(capture_unset, "s9-threads");
            Row explicit_choice = unset;
            explicit_choice.filename = L"threads-choice.bin";
            explicit_choice.path = sentinel + L"\\threads-choice.bin";
            explicit_choice.threads = 3;
            long long choice_id = store.add(explicit_choice);
            expect(unset_id && capture_id && choice_id);
            expect(store.find(unset_id).threads == 5);
            expect(store.find(capture_id).threads == 5);
            expect(store.find(choice_id).threads == 3);
            expect(store.set_setting("threads", L"99"));
            Row high = unset;
            high.filename = L"threads-high.bin";
            high.path = sentinel + L"\\threads-high.bin";
            long long high_id = store.add(high);
            expect(high_id && store.find(high_id).threads == 32);
            expect(store.set_setting("threads", L"8"));
        }
        // One category destination policy; unsafe/absolute folders fall
        // back to the root exactly like the manual add, and the same name
        // in different categories does not collide.
        {
            const std::wstring base = sentinel + L"\\root";
            CreateDirectoryW(base.c_str(), nullptr);
            expect(store.set_setting("categories", L""));
            std::wstring video, music, general, unsafe_folder, absolute_folder;
            expect(category_destination(store, base, L"clip.mp4", L"Video",
                L"https://example.test/clip.mp4", 0, video));
            expect(category_destination(store, base, L"clip.mp4", L"Music",
                L"https://example.test/clip.mp4", 0, music));
            expect(category_destination(store, base, L"file.mp4", L"General",
                L"https://example.test/file.mp4", 0, general));
            expect(store.set_setting("categories",
                L"[{\"name\":\"Evil\",\"folder\":\"..\\\\escape\"},"
                L"{\"name\":\"Abs\",\"folder\":\"C:\\\\Windows\"}]"));
            expect(category_destination(store, base, L"x.bin", L"Evil",
                L"https://example.test/x.bin", 0, unsafe_folder));
            expect(category_destination(store, base, L"x.bin", L"Abs",
                L"https://example.test/x.bin", 0, absolute_folder));
            std::wstring base_resolved;
            path_under_root(base, base, &base_resolved);
            expect(folded(video) == folded(base_resolved + L"\\Video"));
            expect(folded(music) == folded(base_resolved + L"\\Music"));
            expect(folded(video) != folded(music));
            expect(folded(general) == folded(base_resolved + L"\\Video"));
            expect(folded(unsafe_folder) == folded(base_resolved));
            expect(folded(absolute_folder) == folded(base_resolved));
            expect(store.set_setting("categories", L""));
        }
        // One shared duplicate classifier: same name+dir decides in_list
        // regardless of URL, URL only selects same_url, a different folder is
        // not a duplicate, automatic paths number instead of prompting and
        // never overwrite an existing file.
        {
            const std::wstring dir = sentinel + L"\\dups";
            CreateDirectoryW(dir.c_str(), nullptr);
            Row first;
            first.url = L"https://example.test/same.bin";
            first.filename = L"same.bin";
            first.path = dir + L"\\same.bin";
            first.origin = L"manual";
            long long first_id = store.add(first);
            auto same = classify_output(store, dir, L"same.bin", first.url);
            auto other_url = classify_output(store, dir, L"same.bin",
                                             L"https://example.test/other.bin");
            auto other_dir = classify_output(store, sentinel + L"\\elsewhere",
                                             L"same.bin", first.url);
            std::wstring numbered = automatic_output(store, dir, L"same.bin",
                                                     first.url);
            expect(first_id != 0);
            expect(same.kind == ui_parity::DuplicateKind::in_list_duplicate);
            expect(same.same_url);
            expect(same.prompt_kind == ui_parity::DuplicatePromptKind::same_url);
            expect(other_url.kind ==
                   ui_parity::DuplicateKind::in_list_duplicate);
            expect(!other_url.same_url);
            expect(other_dir.kind == ui_parity::DuplicateKind::none);
            expect(folded(numbered) == folded(dir + L"\\same (1).bin"));
            expect(GetFileAttributesW(numbered.c_str()) ==
                   INVALID_FILE_ATTRIBUTES);
            HANDLE handle = CreateFileW((dir + L"\\disk.bin").c_str(),
                GENERIC_WRITE, 0, nullptr, CREATE_ALWAYS,
                FILE_ATTRIBUTE_NORMAL, nullptr);
            if (handle != INVALID_HANDLE_VALUE) CloseHandle(handle);
            std::wstring disk_pick = automatic_output(
                store, dir, L"disk.bin", L"https://example.test/disk.bin");
            expect(folded(disk_pick) == folded(dir + L"\\disk (1).bin"));
            expect(GetFileAttributesW(disk_pick.c_str()) ==
                   INVALID_FILE_ATTRIBUTES);
        }
        LocalFree(argv);
        return result;
    }
    // Test hook: run the File Info dialog size probe for one persisted row
    // against a local fixture and print only the byte count. No header,
    // cookie or authorization value is ever echoed to stdout.
    // Test hook: adopt a moved completed file into a scratch database through
    // the same guarded Store transaction the Explorer drag-out uses. Exit 0
    // when adopted, 4 when nothing changed (wrong row/path, active job or a
    // file pair that cannot be verified). Prints the outcome only.
    if (argv && argc == 6 && wcscmp(argv[1], L"--s10b-adopt") == 0) {
        Store native(argv[2]);
        const bool adopted = native.adopt_moved_file(
            number(argv[3]), argv[4], argv[5]);
        printf("%s\n", adopted ? "adopted" : "no-change");
        fflush(stdout);
        LocalFree(argv);
        return adopted ? 0 : 4;
    }
    if (argv && argc == 4 && wcscmp(argv[1], L"--file-info-probe") == 0) {
        Store store(argv[3]);
        Row row = store.find(number(argv[2]));
        if (!row.id) {
            LocalFree(argv);
            return 3;
        }
        App probe;
        probe.native_path = argv[3];
        probe.site_logins = load_site_logins(store);
        probe.proxy_url = store.setting("proxy_url");
        probe.proxy_bypass = store.setting("proxy_bypass");
        const std::wstring agent = store.setting("manual_user_agent");
        probe.user_agent = agent.empty()
            ? std::wstring(L"MyDM Native Preview/0.1") : agent;
        const long long size = probe_size_authenticated(
            row.url, probe_replay_headers(&probe, row.url, row.headers),
            probe.user_agent, probe.proxy_url, probe.proxy_bypass,
            row.origin == L"manual");
        printf("%lld\n", size);
        fflush(stdout);
        LocalFree(argv);
        return 0;
    }
    if (argv && argc == 5 && wcscmp(argv[1], L"--download") == 0) {
        App probe;
        probe.native_path = argv[4];
        Row row;
        row.origin = L"manual";
        row.url = argv[2]; row.path = argv[3];
        row.filename = row.path.substr(row.path.find_last_of(L'\\') + 1);
        if (!valid_url(row.url) ||
            GetFileAttributesW(row.path.c_str()) != INVALID_FILE_ATTRIBUTES) {
            LocalFree(argv);
            return 3;
        }
        Store store(probe.native_path);
        probe.site_logins = load_site_logins(store);
        probe.proxy_url = store.setting("proxy_url");
        probe.proxy_bypass = store.setting("proxy_bypass");
        probe.use_server_date = store.setting("server_file_date") == L"1";
        probe.ignore_last_modified =
            store.setting("ignore_last_modified") == L"1";
        long long id = store.add(row);
        if (id) {
            std::atomic<bool> stop{false};
            run_download(&probe, id, stop);
        }
        int result = id && store.find(id).status == L"completed" ? 0 : 4;
        LocalFree(argv);
        return result;
    }
    if (argv && argc == 4 && wcscmp(argv[1], L"--resume") == 0) {
        App probe;
        probe.native_path = argv[3];
        long long id = number(argv[2]);
        Store store(probe.native_path);
        probe.site_logins = load_site_logins(store);
        probe.proxy_url = store.setting("proxy_url");
        probe.proxy_bypass = store.setting("proxy_bypass");
        probe.use_server_date = store.setting("server_file_date") == L"1";
        probe.ignore_last_modified =
            store.setting("ignore_last_modified") == L"1";
        Row row = store.find(id);
        if (!id || row.id != id ||
            (row.status != L"paused" && row.status != L"error")) {
            LocalFree(argv);
            return 3;
        }
        // Only a real configured download root may re-route a finished file.
        // Faking one from the row's parent made finalize append the category
        // to an already-routed path (Downloads\Video\Video).
        probe.folder = store.setting("download_dir");
        // GUI startup applies every persisted per-job limit; a CLI resume
        // must do the same so the transfer can be throttled/interrupted.
        if (row.speed_limit > 0) probe.limiter.set_job(id, row.speed_limit);
        std::atomic<bool> stop{false};
        run_download(&probe, id, stop);
        int result = store.find(id).status == L"completed" ? 0 : 4;
        LocalFree(argv);
        return result;
    }
    if (argv && argc == 3 && wcscmp(argv[1], L"--clear-completed") == 0) {
        Store native(argv[2]);
        bool ok = native.remove_completed();
        LocalFree(argv);
        return ok ? 0 : 7;
    }
    if (argv && argc == 4 && wcscmp(argv[1], L"--legacy-check") == 0) {
        Store legacy(argv[2], true);
        bool found = false;
        for (const Row& row : legacy.rows(true))
            if (row.filename == argv[3]) found = true;
        LocalFree(argv);
        return found ? 0 : 5;
    }
    if (argv && argc == 3 && wcscmp(argv[1], L"--recover") == 0) {
        Store native(argv[2]);
        bool ok = native.recover_interrupted();
        LocalFree(argv);
        return ok ? 0 : 6;
    }
    bool ui_test = argv && argc == 2 && wcscmp(argv[1], L"--ui-test") == 0;
    bool ui_dialog_test = argv && argc == 2 &&
        wcscmp(argv[1], L"--ui-dialog-test") == 0;
    if (argv) LocalFree(argv);
    // Layout tests need the normal window layout but must not collide with a
    // developer's already-running preview. This is an isolation hook only;
    // it does not relax any download/provenance gate.
    bool isolated_instance =
        env(L"MYDM_NATIVE_ISOLATED_INSTANCE") == L"1";
    HANDLE single = (ui_test || ui_dialog_test || isolated_instance) ? nullptr :
        CreateMutexW(nullptr, TRUE, L"Local\\MyDMNativePreview");
    bool already_running = single && GetLastError() == ERROR_ALREADY_EXISTS;
    if (!ui_test && !ui_dialog_test && !isolated_instance &&
        (!single || already_running)) {
        if (already_running) {
            // Relaunching while the first instance sits hidden in the
            // tray must bring it back, not silently exit (the window
            // otherwise looks like it "starts minimized to tray").
            if (HWND existing = FindWindowW(L"MyDMNativePreview", nullptr))
                PostMessageW(existing, WM_COMMAND, ID_TRAY_RESTORE, 0);
        }
        if (single) CloseHandle(single);
        return 0;
    }
    std::wstring local = env(L"LOCALAPPDATA"), roaming = env(L"APPDATA");
    std::wstring profile = env(L"USERPROFILE");
    if (local.empty() || profile.empty()) return 1;
    CreateDirectoryW((local + L"\\MyDM").c_str(), nullptr);
    App app;
    app.ui_test_mode = ui_test;
    app.native_path = local + L"\\MyDM\\native-preview.sqlite3";
    app.legacy_path = roaming + L"\\MyDM\\downloads.sqlite3";
    app.folder = profile + L"\\Downloads";
    RECT work{0, 0, GetSystemMetrics(SM_CXSCREEN), GetSystemMetrics(SM_CYSCREEN)};
    SystemParametersInfoW(SPI_GETWORKAREA, 0, &work, 0);
    const RECT initial = main_window_geometry::placement(work, dpi_system());
    int window_x = initial.left, window_y = initial.top;
    int window_width = initial.right - initial.left,
        window_height = initial.bottom - initial.top;
    bool start_maximized = false;
    {
        Store native(app.native_path);
        native.recover_interrupted();
        app.completion_notifications =
            native.setting("show_completion_notifications") != L"0";
        load_font_setting(&app, native);
        app.site_logins = load_site_logins(native);
        app.dark_theme = native.setting("theme") != L"light";
        bool limiter_on = native.setting("speed_limiter_on") != L"0";
        app.limiter.set_global(limiter_on
            ? _wtof(native.setting("global_speed").c_str()) : 0);
        // Announcing finished jobs again on every launch would be noise.
        for (const Row& row : native.rows()) {
            if (row.status == L"completed") app.notified.insert(row.id);
            if (row.speed_limit > 0) app.limiter.set_job(row.id, row.speed_limit);
        }
        app.queues = native.queues();
        // Python DownloadEngine.__init__ restores every queue's persisted
        // running flag and its scheduler loop always ticks afterwards. Open
        // the native scheduler gate here for the same state: a queue left
        // running resumes, and a queue with a schedule stays eligible for an
        // in-window or start_on_startup fire. An explicit manual Stop still
        // wins, and schedule_active() keeps gating downloads by window.
        for (const auto& info : app.queues)
            if (!info.manual_stopped &&
                (info.running || !info.schedule.empty())) {
                app.queue_running = true;
                break;
            }
        if (app.queues.empty())
            app.queues.push_back({L"Default", app.max_concurrent, true});
        std::wstring agent = native.setting("manual_user_agent");
        if (!agent.empty()) app.user_agent = agent;
        app.proxy_url = native.setting("proxy_url");
        app.proxy_bypass = native.setting("proxy_bypass");
        app.temp_dir = native.setting("temp_dir");
        app.use_server_date = native.setting("server_file_date") == L"1";
        app.ignore_last_modified =
            native.setting("ignore_last_modified") == L"1";
        // sort_key is loaded (with 9-index translation) by the main
        // window's column-layout loader in WM_CREATE.
        app.sort_ascending = native.setting("sort_ascending") != L"0";
        DWORD temp_attributes = app.temp_dir.empty() ? INVALID_FILE_ATTRIBUTES :
            GetFileAttributesW(app.temp_dir.c_str());
        if (temp_attributes == INVALID_FILE_ATTRIBUTES ||
            !(temp_attributes & FILE_ATTRIBUTE_DIRECTORY))
            app.temp_dir.clear();
        std::wstring saved = native.setting("download_dir");
        DWORD attributes = saved.empty() ? INVALID_FILE_ATTRIBUTES :
            GetFileAttributesW(saved.c_str());
        if (attributes != INVALID_FILE_ATTRIBUTES &&
            (attributes & FILE_ATTRIBUTE_DIRECTORY))
            app.folder = saved;
        long long limit = number(native.setting("max_concurrent"));
        app.max_concurrent = limit
            ? int(std::min(8LL, std::max(1LL, limit))) : 3;
        long long threads = number(native.setting("threads"));
        app.default_threads = threads
            ? int(std::min(32LL, std::max(1LL, threads))) : 8;
        {
            std::wstring action = native.setting("double_click_action");
            if (action == L"properties" || action == L"file" ||
                action == L"folder" || action == L"nothing")
                app.double_click_action = action;
        }
        for (auto& info : app.queues)
            if (info.name == L"Default" && info.max_active == 3)
                info.max_active = app.max_concurrent;
        int x = 0, y = 0, width = 0, height = 0, maximized = 0;
        std::wstring rect = native.setting("window_rect");
        if (std::swscanf(rect.c_str(), L"%d,%d,%d,%d,%d",
                         &x, &y, &width, &height, &maximized) == 5 &&
            width >= px_at(620, dpi_system()) &&
            height >= px_at(330, dpi_system())) {
            RECT candidate{x, y, x + width, y + height}, overlap{};
            HMONITOR monitor = MonitorFromRect(&candidate, MONITOR_DEFAULTTONULL);
            MONITORINFO info{};
            info.cbSize = sizeof(info);
            if (monitor && GetMonitorInfoW(monitor, &info) &&
                IntersectRect(&overlap, &candidate, &info.rcWork)) {
                window_x = x;
                window_y = y;
                window_width = width;
                window_height = height;
                start_maximized = maximized != 0;
            }
        }
    }
    CreateDirectoryW(app.folder.c_str(), nullptr);
    // S10b drag-out uses OLE; initialize once on the UI thread (CLI hooks
    // return above and never need it).
    if (FAILED(OleInitialize(nullptr))) return 1;
    INITCOMMONCONTROLSEX controls{sizeof(controls), ICC_LISTVIEW_CLASSES | ICC_TREEVIEW_CLASSES};
    InitCommonControlsEx(&controls);
    WNDCLASSW klass{};
    klass.lpfnWndProc = window_proc;
    klass.hInstance = instance;
    klass.hCursor = LoadCursorW(nullptr, IDC_ARROW);
    klass.hIcon = LoadIconW(instance, MAKEINTRESOURCEW(1));
    if (!klass.hIcon) klass.hIcon = LoadIconW(nullptr, IDI_APPLICATION);
    // The preview paints both WM_ERASEBKGND and WM_PAINT; a system-white
    // class brush would briefly expose a white toolbar on invalidation.
    klass.hbrBackground = nullptr;
    klass.lpszClassName = L"MyDMNativePreview";
    if (!RegisterClassW(&klass)) {
        OleUninitialize();
        return 1;
    }
    HWND window = CreateWindowW(klass.lpszClassName, L"MyDM Beta",
        main_window_geometry::style,
        window_x, window_y, window_width, window_height,
        nullptr, nullptr, instance, &app);
    if (!window) {
        OleUninitialize();
        return 1;
    }
    HICON small_icon = static_cast<HICON>(LoadImageW(
        instance, MAKEINTRESOURCEW(1), IMAGE_ICON,
        icon_px_for_dpi(dpi_system()), icon_px_for_dpi(dpi_system()),
        LR_DEFAULTCOLOR));
    if (!small_icon) small_icon = LoadIconW(nullptr, IDI_APPLICATION);
    if (small_icon) SendMessageW(window, WM_SETICON, ICON_SMALL,
                                reinterpret_cast<LPARAM>(small_icon));
    // Interactive launches always start visible: a launcher that passes
    // SW_HIDE/SW_SHOWMINIMIZED (e.g. CreateProcess without show flags)
    // must not strand the window in the tray. (Native-host launches
    // return earlier and never reach this path.)
    int initial_show = start_maximized ? SW_SHOWMAXIMIZED : show;
    if (!start_maximized &&
        (initial_show == SW_HIDE || initial_show == SW_SHOWMINIMIZED ||
         initial_show == SW_MINIMIZE))
        initial_show = SW_SHOWNORMAL;
    ShowWindow(window, initial_show);
    UpdateWindow(window);
    NOTIFYICONDATAW tray{};
    tray.cbSize = sizeof(tray);
    tray.hWnd = window;
    tray.uID = 1;
    tray.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP;
    tray.uCallbackMessage = WM_TRAY;
    tray.hIcon = small_icon;
    wcscpy_s(tray.szTip, L"MyDM Beta");
    app.tray = tray;
    // Explorer may decline NIM_ADD (for example on a locked-down desktop or
    // right after a previous instance exited); clear any stale icon and
    // retry briefly. The callback and balloons still work either way.
    for (int attempt = 0; attempt < 6 && !app.tray_ok; ++attempt) {
        app.tray_ok = Shell_NotifyIconW(NIM_ADD, &tray) != FALSE;
        if (!app.tray_ok) Sleep(120);
    }
    tray_log(&app, app.tray_ok ? L"add" : L"add-failed");
    if (ui_test) {
        std::wstring test_url = env(L"MYDM_NATIVE_UI_TEST_URL");
        if (!test_url.empty()) {
            SetWindowTextW(app.input, test_url.c_str());
            PostMessageW(window, WM_COMMAND, ID_ADD, reinterpret_cast<LPARAM>(app.add));
        }
    }
    // Python's scheduler starts ticking during engine startup. Run the first
    // pass here (window and controls exist) instead of waiting for the 10s
    // WM_TIMER: a persisted running queue resumes immediately and the
    // one-shot start_on_startup pass is consumed exactly once per process.
    // A refresh wait is UI-only and cannot survive a restart.  Clear legacy
    // persisted keys (and stale mailbox secrets) before the queue runs.
    {
        Store store(app.native_path);
        if (store.valid()) {
            clear_refresh_wait_settings(store);
            // Finish a restart swap interrupted by a crash (drop the journal
            // when the replacement was never committed).
            finish_refresh_swap(&app, store, true);
        }
    }
    advance_queue(&app);
    MSG message;
    ACCEL accel[] = {{FVIRTKEY | FCONTROL, 'F', ID_FIND},
                     {FVIRTKEY, VK_F3, ID_FIND_NEXT},
                     {FVIRTKEY | FCONTROL, 'M', ID_MOVE_RENAME}};
    HACCEL keys = CreateAcceleratorTableW(accel, 3);
    while (GetMessageW(&message, nullptr, 0, 0) > 0) {
        if (!keys || !TranslateAcceleratorW(window, keys, &message)) {
            // The modeless Add URL window needs dialog navigation (Tab,
            // Enter = default Add) like Python's bound <Return>.
            HWND dialog = app.add_dialog_window &&
                IsWindow(app.add_dialog_window) &&
                (message.hwnd == app.add_dialog_window ||
                 IsChild(app.add_dialog_window, message.hwnd))
                ? app.add_dialog_window : nullptr;
            if (!dialog || !IsDialogMessageW(dialog, &message)) {
                TranslateMessage(&message);
                DispatchMessageW(&message);
            }
        }
    }
    if (keys) DestroyAcceleratorTable(keys);
    if (small_icon) DestroyIcon(small_icon);
    if (single) CloseHandle(single);
    OleUninitialize();
    return 0;
}
