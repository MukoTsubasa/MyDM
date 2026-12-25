#pragma once
#include "native_theme_controls.h"

// Win32 dialogs for the M3/M4/M5 UI-parity gaps (Options, Scheduler,
// Queues manager). Header-only and self-contained, following the
// custom-window modal pattern of ui_dialogs.h: each dialog registers its
// own window class once, disables the parent for a modal message loop
// that consumes WM_QUIT (posted by the dialog WM_DESTROY handler, so the
// outer app loop never sees it), pumps IsDialogMessageW, and treats
// WM_CLOSE / Esc / Cancel identically. No persistence, networking or
// registry access happens here: callers pass plain data in and receive
// plain data out (ui_parity::OptionsInput, schedule_json text, queue
// rows and ordered job ids). Remaining integration work is tracked in
// native/UI_PARITY.md.
//
// Python behaviours mirrored (live code wins; line refs to that code):
//  * OptionsDialog (app/dialogs.py:72-410) has EIGHT tabs in this exact
//    order: General, File Types, Connection, Save To, Downloads,
//    HTTP Proxy, Site Logins, Sounds (names at dialogs.py:111,137,153,
//    171,194,216,230,250). OK (_ok, 353-396) refuses non-numeric
//    threads/speed ("Connections and speed limit must be numbers."),
//    clamps threads 1..32 and speed KB/s >= 0 then *1024, refuses empty
//    download/temp folders, and parses per-host threads with
//    _parse_hosts (host=threads lines, 1..32, bad lines skipped). The
//    Save To tab DOES carry "Remember the last folder used for each
//    category" (remember_category, dialogs.py:175,185,379), so that
//    checkbox is included. Site Logins rows here carry URL/user only:
//    deliberately no credential field of any kind is created in this
//    header; a caller preserves any existing stored login material by
//    matching URL/user (see the audit's remaining-gaps note).
//  * SchedulerWindow (app/dialogs.py:628-1368): queue list, Enable
//    schedule checkbox, One-time/Daily radios, once date+start time and
//    optional stop date+time, daily time/stop_time with Mon..Sun day
//    checkboxes, "Start this queue when MyDM starts", periodic-sync
//    fields, Files-at-once limit and Retries, files list whose
//    Up/Down moves happen inside the pending/error sections (active
//    downloading/probing rows pinned; dialogs.py:1011-1039) and a
//    remove-from-queue action (1152-1165). _schedule_values
//    (1240-1278) validates HH:MM, requires at least one day, requires
//    stop > start for once, clamps retries 0..20. The produced
//    schedule_json uses EXACTLY the schema native/main.cpp
//    schedule_active (3645-3697) parses -- once {enabled,mode,
//    start_at,stop_at} (stop_at 0 when there is no stop) and daily
//    {enabled,mode,time,stop_time,days} (Monday=0) -- because that is
//    what the native store persists today; Python's extra
//    start_on_startup/sync_interval/max_retries schedule keys are
//    returned as separate result fields for the caller to merge.
//  * QueueDialog (app/dialogs.py:482-625): rows Queue/Files/State/
//    "At once", New queue name + Files-at-once (clamped 1..16,
//    case-insensitive duplicate refused), Rename, Remove with the
//    Yes(moves to Main)/No(leave paused unassigned) choice, and
//    Apply limits over every row. The Default queue can be neither
//    renamed nor removed -- dialogs.py:577,599-602,1183-1185 and the
//    store guards core/state.py:391-394,420-421 /
//    core/downloader.py:1718,1740-1741 -- while limit edits on Default
//    are allowed. Retries have no column in Python's QueueDialog (they
//    live on the Scheduler Files tab, 0..20); the native editor and
//    persistence layer use the same range.

#ifndef NOMINMAX
#define NOMINMAX
#endif
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <commctrl.h>
#include <commdlg.h>
#include <shlobj.h>

#include "json.h"
#include "completion_actions.h"
#include "dpi_scale.h"
#include "dialog_layout.h"
#include "ui_parity.h"

#include <algorithm>
#include <array>
#include <functional>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <optional>
#include <set>
#include <string>
#include <utility>
#include <vector>

namespace ui_windows {

// ---------------------------------------------------------------------------
// Pure helpers (also exercised by the compile harness without opening
// windows; the show_* functions below are the only Win32 entry points).
// ---------------------------------------------------------------------------

inline std::string trim_text(const std::string& s) {
    return ui_parity::trim(s);
}

// Strict whole-text integer parse (surrounding whitespace ignored).
inline bool parse_int_text(const std::string& raw, std::int64_t& out) {
    std::string s = trim_text(raw);
    if (s.empty()) return false;
    char* end = nullptr;
    long long v = std::strtoll(s.c_str(), &end, 10);
    if (!end || *end != '\0') return false;
    out = static_cast<std::int64_t>(v);
    return true;
}

// ---------------------------------------------------------------------------
// Options dialog (M3)
// ---------------------------------------------------------------------------

// Exact Python tab names, in order (app/dialogs.py:111-250).
inline const std::array<const char*, 8>& options_tab_names() {
    static const std::array<const char*, 8> names = {
        "General", "File Types", "Connection", "Save To",
        "Downloads", "HTTP Proxy", "Site Logins", "Sounds"};
    return names;
}

// Everything the dialog edits. `parity` is the ui_parity model the OK
// path validates; the remaining members are the Python Options fields
// that model does not carry, plus two native-only extensions
// (minimize_to_tray, per_job_default_speed_bytes) flagged as such.
// Site-login rows are URL/user pairs only -- by design there is no
// credential-shaped member anywhere in this struct.
struct OptionsWindowInput {
    ui_parity::OptionsInput parity;
    // General tab (dialogs.py:113-116). clipboard/force/prevent keys are
    // shown disabled in Python ("not available"/not wired), hence
    // carried through untouched.
    bool launch_on_startup = false;
    bool clipboard_monitor = true;
    std::string force_key = "ctrl";
    std::string prevent_key = "alt";
    bool minimize_to_tray = false;  // native extension (no Python field)
    // File Types tab (dialogs.py:139-149).
    std::string allowed_extensions;
    std::string blocked_sites;
    std::string blocked_urls;
    // Save To tab (dialogs.py:175-176).
    bool remember_category = true;  // "Remember the last folder used
                                    // for each category" (185)
    bool server_file_date = false;
    // Downloads tab (dialogs.py:197-201).
    bool show_queue_panel = false;
    bool ignore_last_modified = false;
    // Connection tab, native extension: Python has no per-job default
    // speed field in Options (per-job speed is a row prompt in the
    // native app); nullopt = field left blank.
    std::optional<std::int64_t> per_job_default_speed_bytes;
    // Sounds tab (dialogs.py:252-254).
    std::string sound_completed;
    std::string sound_error;
    // Site Logins tab (dialogs.py:231-246): URL/user display rows only.
    std::vector<std::pair<std::string, std::string>> site_logins;
    // Live actions the caller wires in (main.cpp). This header itself never
    // reads the registry or touches credential storage.
    //  * system_proxy backs "Get from Windows settings" (dialogs.py:222,
    //    284-300): true + `proxy_url` when the Windows proxy is enabled.
    //  * prompt_login backs Add… (dialogs.py:302-318): prompts for the site
    //    URL, user name and a masked password, then appends the URL/user
    //    row. Password protection and persistence stay with the caller.
    std::function<bool(std::string& proxy_url)> system_proxy;
    std::function<bool(std::vector<std::pair<std::string, std::string>>& rows)>
        prompt_login;
    // Mirror the exact row removal in the caller's isolated working copy.
    // Two rows can share URL and user while containing different logins.
    std::function<void(std::size_t)> remove_login;
};

// Raw control texts, mirroring what the Win32 controls hold. Numeric
// fields stay as text so the Python _ok refusal ("must be numbers")
// can happen at collect time exactly like dialogs.py:356-361.
struct OptionsWindowValues {
    std::string download_dir;
    std::string temp_dir;
    bool temp_dir_required = true;  // Python Options OK: true
    std::string threads_text = "8";
    std::string max_concurrent_text = "3";
    std::string global_speed_kb_text = "0";
    std::string per_job_speed_kb_text;
    bool speed_limiter_on = false;
    std::string host_threads_text;
    std::string proxy_url;
    std::string proxy_bypass = "localhost;127.0.0.1";
    std::string manual_user_agent;
    std::string theme = "dark";
    std::string progress_view = "normal";
    std::string categories_json;
    bool show_file_info = true;
    bool show_queue_panel = false;
    bool show_completion_notification = true;
    bool ignore_last_modified = false;
    bool launch_on_startup = false;
    bool clipboard_monitor = true;
    std::string force_key = "ctrl";
    std::string prevent_key = "alt";
    bool minimize_to_tray = false;
    std::string allowed_extensions;
    std::string blocked_sites;
    std::string blocked_urls;
    bool remember_category = true;
    bool server_file_date = false;
    std::string sound_completed;
    std::string sound_error;
    std::vector<std::pair<std::string, std::string>> site_logins;
};

// Preload values from a model: speed bytes -> KB text via the Python
// round-half-even display rule (dialogs.py:158-159), host map -> lines.
inline std::string host_threads_to_text(
        const std::map<std::string, std::int64_t>& hosts) {
    std::string out;
    for (const auto& entry : hosts) {
        if (!out.empty()) out += "\n";
        out += entry.first + "=" + std::to_string(entry.second);
    }
    return out;
}

inline OptionsWindowValues options_values_from_input(
        const OptionsWindowInput& in) {
    OptionsWindowValues v;
    const ui_parity::OptionsInput& p = in.parity;
    v.download_dir = p.download_dir;
    v.temp_dir = p.temp_dir;
    v.temp_dir_required = p.temp_dir_required;
    v.threads_text = std::to_string(p.threads.value_or(8));
    v.max_concurrent_text = std::to_string(p.max_concurrent.value_or(3));
    v.global_speed_kb_text = std::to_string(
        ui_parity::global_speed_bytes_to_kb(p.global_speed_bytes.value_or(0)));
    if (in.per_job_default_speed_bytes)
        v.per_job_speed_kb_text = std::to_string(
            ui_parity::global_speed_bytes_to_kb(*in.per_job_default_speed_bytes));
    v.speed_limiter_on = p.speed_limiter_on;
    if (p.host_threads)
        v.host_threads_text = host_threads_to_text(*p.host_threads);
    v.proxy_url = p.proxy_url;
    v.proxy_bypass = p.proxy_bypass;
    v.manual_user_agent = p.manual_user_agent;
    v.theme = p.theme.empty() ? std::string("dark") : p.theme;
    v.progress_view = p.progress_view.empty()
                          ? std::string("normal")
                          : p.progress_view;
    v.categories_json = p.categories_json;
    v.show_file_info = p.show_file_info;
    v.show_completion_notification = p.show_completion_notification;
    v.launch_on_startup = in.launch_on_startup;
    v.clipboard_monitor = in.clipboard_monitor;
    v.force_key = in.force_key;
    v.prevent_key = in.prevent_key;
    v.minimize_to_tray = in.minimize_to_tray;
    v.allowed_extensions = in.allowed_extensions;
    v.blocked_sites = in.blocked_sites;
    v.blocked_urls = in.blocked_urls;
    v.show_queue_panel = in.show_queue_panel;
    v.ignore_last_modified = in.ignore_last_modified;
    v.remember_category = in.remember_category;
    v.server_file_date = in.server_file_date;
    v.sound_completed = in.sound_completed;
    v.sound_error = in.sound_error;
    v.site_logins = in.site_logins;
    return v;
}

// Collect raw values into the model. Numeric refusals mirror
// dialogs.py:356-361 (empty text means the Python default: threads 8,
// speed 0); host lines go through parse_host_threads_text verbatim.
// Returns false with `error` set when a numeric field is not a number.
inline bool options_input_from_values(const OptionsWindowValues& v,
                                      OptionsWindowInput& out,
                                      std::string& error) {
    error.clear();
    std::int64_t threads = 8, speed_kb = 0;
    if (!trim_text(v.threads_text).empty() &&
        !parse_int_text(v.threads_text, threads)) {
        error = "Connections and speed limit must be numbers.";
        return false;
    }
    if (!trim_text(v.global_speed_kb_text).empty() &&
        !parse_int_text(v.global_speed_kb_text, speed_kb)) {
        error = "Connections and speed limit must be numbers.";
        return false;
    }
    std::int64_t concurrent = 3;
    if (!trim_text(v.max_concurrent_text).empty() &&
        !parse_int_text(v.max_concurrent_text, concurrent)) {
        error = "Maximum simultaneous downloads must be a number.";
        return false;
    }
    std::optional<std::int64_t> per_job;
    if (!trim_text(v.per_job_speed_kb_text).empty()) {
        std::int64_t kb = 0;
        if (!parse_int_text(v.per_job_speed_kb_text, kb)) {
            error = "Default per-job speed limit must be a number.";
            return false;
        }
        per_job = ui_parity::global_speed_kb_to_bytes(kb);
    }
    ui_parity::OptionsInput& p = out.parity;
    p.max_concurrent = trim_text(v.max_concurrent_text).empty()
                           ? std::optional<std::int64_t>()
                           : concurrent;
    p.threads = threads;
    p.global_speed_bytes = ui_parity::global_speed_kb_to_bytes(speed_kb);
    p.speed_limiter_on = v.speed_limiter_on;
    p.host_threads = ui_parity::parse_host_threads_text(v.host_threads_text);
    p.download_dir = trim_text(v.download_dir);
    p.temp_dir = trim_text(v.temp_dir);
    p.temp_dir_required = v.temp_dir_required;
    p.proxy_url = trim_text(v.proxy_url);
    p.proxy_bypass = trim_text(v.proxy_bypass);
    p.manual_user_agent = trim_text(v.manual_user_agent);
    p.theme = v.theme;
    p.progress_view = v.progress_view;
    p.categories_json = v.categories_json;
    p.show_file_info = v.show_file_info;
    p.show_completion_notification = v.show_completion_notification;
    out.launch_on_startup = v.launch_on_startup;
    out.clipboard_monitor = v.clipboard_monitor;
    out.force_key = v.force_key;
    out.prevent_key = v.prevent_key;
    out.minimize_to_tray = v.minimize_to_tray;
    out.allowed_extensions = trim_text(v.allowed_extensions);
    out.blocked_sites = trim_text(v.blocked_sites);
    out.blocked_urls = trim_text(v.blocked_urls);
    out.remember_category = v.remember_category;
    out.server_file_date = v.server_file_date;
    out.show_queue_panel = v.show_queue_panel;
    out.ignore_last_modified = v.ignore_last_modified;
    out.per_job_default_speed_bytes = per_job;
    out.sound_completed = trim_text(v.sound_completed);
    out.sound_error = trim_text(v.sound_error);
    out.site_logins = v.site_logins;
    return true;
}

// One-shot collect + validate used by the dialog OK path (and tests).
// `error_text` receives either the numeric refusal or every validation
// issue message joined with "; ".
inline std::string options_issues_text(const ui_parity::OptionsResult& r) {
    std::string out;
    for (const ui_parity::OptionIssue& issue : r.issues) {
        if (!out.empty()) out += "; ";
        out += issue.message;
    }
    return out;
}

inline bool collect_and_validate_options(const OptionsWindowValues& v,
                                         OptionsWindowInput& input_out,
                                         ui_parity::OptionsResult& result_out,
                                         std::string& error_text) {
    input_out = OptionsWindowInput{};
    if (!options_input_from_values(v, input_out, error_text)) {
        result_out = ui_parity::OptionsResult{};
        return false;
    }
    result_out = ui_parity::validate_options(input_out.parity);
    error_text = options_issues_text(result_out);
    return result_out.valid();
}

struct OptionsDialogResult {
    bool accepted = false;  // OK pressed with valid values
    OptionsWindowInput values;  // collected model (input, on cancel)
    ui_parity::OptionsResult validation;
    bool reset_hidden_prompts = false;  // reset all remove-confirm "don't show" state
    bool valid() const { return validation.valid(); }
};

// ---------------------------------------------------------------------------
// Scheduler dialog (M4)
// ---------------------------------------------------------------------------

// The subset of a queue's schedule that native/main.cpp
// schedule_active() reads. Epochs are seconds (local time).
struct ScheduleInput {
    bool enabled = false;
    bool daily = false;              // false: once; true: daily
    std::int64_t start_at = 0;       // once: epoch seconds
    std::optional<std::int64_t> stop_at;  // once: nullopt -> 0 in JSON
    std::string time = "09:00";      // daily: "HH:MM"
    std::string stop_time;           // daily: "" = no stop
    std::array<bool, 7> days = {true, true, true, true, true, true, true};
                         // Monday=0 (dialogs.py:785, main.cpp:3678)
};

// "HH:MM" parse like Python _time_value (dialogs.py:970-975) plus the
// range check; single-digit fields accepted, output zero-padded.
inline bool parse_hhmm(const std::string& raw, int& minutes_out) {
    std::string s = trim_text(raw);
    int hour = -1, minute = -1;
    char extra = '\0';
    if (std::sscanf(s.c_str(), "%d:%d%c", &hour, &minute, &extra) != 2)
        return false;
    if (hour < 0 || hour > 23 || minute < 0 || minute > 59) return false;
    minutes_out = hour * 60 + minute;
    return true;
}

inline std::string format_hhmm(int minutes) {
    char buf[16];
    std::snprintf(buf, sizeof(buf), "%02d:%02d", minutes / 60, minutes % 60);
    return buf;
}

inline bool normalize_hhmm(const std::string& raw, std::string& out) {
    int minutes = 0;
    if (!parse_hhmm(raw, minutes)) return false;
    out = format_hhmm(minutes);
    return true;
}

// Build the exact schedule_json text main.cpp schedule_active parses:
//   disabled: {"enabled":false}
//   once:     {"enabled":true,"mode":"once","start_at":N,"stop_at":N}
//   daily:    {"enabled":true,"mode":"daily","time":"HH:MM",
//              "stop_time":"HH:MM","days":[0,...]}
// Errors mirror dialogs.py _schedule_values (1240-1278): HH:MM format,
// at least one day, once stop strictly after start.
inline bool build_schedule_json(const ScheduleInput& in, std::string& out,
                                std::string& error) {
    error.clear();
    out.clear();
    if (!in.enabled) {
        out = "{\"enabled\":false}";
        return true;
    }
    if (!in.daily) {
        if (in.start_at <= 0) {
            error = "Enter a valid start date and time.";
            return false;
        }
        std::int64_t stop = in.stop_at.value_or(0);
        if (stop && stop <= in.start_at) {
            error = "The stop time must be after the start time.";
            return false;
        }
        out = "{\"enabled\":true,\"mode\":\"once\",\"start_at\":" +
              std::to_string(in.start_at) +
              ",\"stop_at\":" + std::to_string(stop) + "}";
        return true;
    }
    std::string start_text, stop_text;
    if (!normalize_hhmm(in.time, start_text)) {
        error = "Use HH:MM for the time.";
        return false;
    }
    stop_text = "";
    if (!trim_text(in.stop_time).empty() &&
        !normalize_hhmm(in.stop_time, stop_text)) {
        error = "Use HH:MM for the time.";
        return false;
    }
    std::string days;
    for (int i = 0; i < 7; ++i) {
        if (!in.days[static_cast<size_t>(i)]) continue;
        if (!days.empty()) days += ",";
        days += std::to_string(i);
    }
    if (days.empty()) {
        error = "Select at least one day.";
        return false;
    }
    out = "{\"enabled\":true,\"mode\":\"daily\",\"time\":" +
          json_quote(start_text) + ",\"stop_time\":" +
          json_quote(stop_text) + ",\"days\":[" + days + "]}";
    return true;
}

// Parse schedule_json back into editable fields, accepting the same
// number-or-numeric-string epochs main.cpp's number_or accepts.
inline bool parse_schedule_json(const std::string& text, ScheduleInput& out) {
    out = ScheduleInput{};
    if (trim_text(text).empty()) return true;
    Json root;
    if (!JsonParser(text).parse(root) || root.type != Json::Type::object)
        return false;
    const Json* enabled = root.get("enabled");
    // The store's default is {}. Editing a queue limit must not turn
    // that into an enabled one-time schedule.
    if (!enabled || enabled->type != Json::Type::boolean ||
        enabled->text != "true") {
        out.enabled = false;
        return true;
    }
    out.enabled = true;
    auto number = [&](const char* key, std::int64_t& dst) {
        const Json* v = root.get(key);
        if (!v || (v->type != Json::Type::number &&
                    v->type != Json::Type::string))
            return;
        char* end = nullptr;
        long long parsed = std::strtoll(v->text.c_str(), &end, 10);
        if (end && end != v->text.c_str()) dst = static_cast<std::int64_t>(parsed);
    };
    std::string mode = root.string("mode");
    if (mode == "daily") {
        out.daily = true;
        std::string t = root.string("time");
        out.time = t.empty() ? std::string("09:00") : t;
        out.stop_time = root.string("stop_time");
        out.days = {false, false, false, false, false, false, false};
        const Json* days = root.get("days");
        if (!days || days->type != Json::Type::array || days->items.empty()) {
            out.days = {true, true, true, true, true, true, true};
        } else {
            for (const Json& day : days->items) {
                if (day.type != Json::Type::number) continue;
                int index = static_cast<int>(
                    std::strtod(day.text.c_str(), nullptr));
                if (index >= 0 && index < 7)
                    out.days[static_cast<size_t>(index)] = true;
            }
        }
        return true;
    }
    out.daily = false;
    number("start_at", out.start_at);
    std::int64_t stop = 0;
    number("stop_at", stop);
    if (stop > 0) out.stop_at = stop;
    return true;
}

// Datetime text "YYYY-MM-DD HH:MM" (a 'T' separator is also accepted)
// <-> local epoch seconds. Validation round-trips through mktime/
// localtime so impossible dates (2026-02-30) are refused like
// Python's dt.date constructor (dialogs.py:962-968).
inline bool parse_datetime_text(const std::string& raw,
                                std::int64_t& epoch_out) {
    std::string s = trim_text(raw);
    for (char& c : s)
        if (c == 'T') c = ' ';
    int year = 0, month = 0, day = 0, hour = 0, minute = 0;
    char extra = '\0';
    if (std::sscanf(s.c_str(), "%d-%d-%d %d:%d%c", &year, &month, &day,
                    &hour, &minute, &extra) != 5)
        return false;
    if (year < 1970 || month < 1 || month > 12 || day < 1 || day > 31 ||
        hour < 0 || hour > 23 || minute < 0 || minute > 59)
        return false;
    std::tm local{};
    local.tm_year = year - 1900;
    local.tm_mon = month - 1;
    local.tm_mday = day;
    local.tm_hour = hour;
    local.tm_min = minute;
    local.tm_sec = 0;
    local.tm_isdst = -1;
    std::time_t epoch = std::mktime(&local);
    if (epoch == static_cast<std::time_t>(-1)) return false;
    std::tm back{};
#if defined(_WIN32)
    if (localtime_s(&back, &epoch) != 0) return false;
#else
    if (!localtime_r(&epoch, &back)) return false;
#endif
    if (back.tm_year != year - 1900 || back.tm_mon != month - 1 ||
        back.tm_mday != day || back.tm_hour != hour ||
        back.tm_min != minute)
        return false;  // mktime normalized an impossible date/time
    epoch_out = static_cast<std::int64_t>(epoch);
    return true;
}

inline std::string format_datetime_text(std::int64_t epoch) {
    std::time_t moment = static_cast<std::time_t>(epoch);
    std::tm local{};
#if defined(_WIN32)
    if (localtime_s(&local, &moment) != 0) return "";
#else
    if (!localtime_r(&moment, &local)) return "";
#endif
    char buf[32];
    std::snprintf(buf, sizeof(buf), "%04d-%02d-%02d %02d:%02d",
                  local.tm_year + 1900, local.tm_mon + 1, local.tm_mday,
                  local.tm_hour, local.tm_min);
    return buf;
}

struct SchedulerJobRow {
    std::int64_t id = 0;
    std::string filename;
    std::string status;       // downloading/probing are pinned active
    std::string size_display; // caller formatted
    std::string time_left;    // caller formatted ETA, empty when not running
};

inline bool job_status_is_active(const std::string& status) {
    std::string s = ui_parity::lower_ascii(trim_text(status));
    return s == "downloading" || s == "probing";
}

enum class SchedulerSection { pinned, pending, error };

inline SchedulerSection scheduler_section(const SchedulerJobRow& row) {
    std::string status = ui_parity::lower_ascii(trim_text(row.status));
    if (status == "completed" || job_status_is_active(status))
        return SchedulerSection::pinned;
    return status == "error" ? SchedulerSection::error : SchedulerSection::pending;
}

// Python SchedulerWindow._move (dialogs.py:1020-1039) with _sections
// (1011-1018): active rows never move, pending and error rows swap
// only inside their own section, each selected row swapping with the
// neighbour in `offset` direction unless that neighbour is selected.
inline std::vector<SchedulerJobRow> move_jobs_in_queue(
        const std::vector<SchedulerJobRow>& rows,
        const std::set<std::int64_t>& selected, int offset) {
    std::vector<SchedulerJobRow> pending, errors;
    for (const SchedulerJobRow& row : rows) {
        auto section = scheduler_section(row);
        if (section == SchedulerSection::pinned) continue;
        if (section == SchedulerSection::error) errors.push_back(row);
        else pending.push_back(row);
    }
    auto move_section = [&](std::vector<SchedulerJobRow>& section) {
        if (offset < 0) {
            for (size_t i = 0; i < section.size(); ++i) {
                if (!selected.count(section[i].id) || i == 0) continue;
                if (selected.count(section[i - 1].id)) continue;
                std::swap(section[i], section[i - 1]);
            }
        } else if (offset > 0) {
            for (size_t i = section.size(); i-- > 0;) {
                if (!selected.count(section[i].id) ||
                    i + 1 >= section.size())
                    continue;
                if (selected.count(section[i + 1].id)) continue;
                std::swap(section[i], section[i + 1]);
            }
        }
    };
    move_section(pending);
    move_section(errors);
    std::vector<SchedulerJobRow> out;
    size_t p = 0, e = 0;
    for (const SchedulerJobRow& row : rows) {
        auto section = scheduler_section(row);
        if (section == SchedulerSection::pinned) out.push_back(row);
        else if (section == SchedulerSection::error) out.push_back(errors[e++]);
        else out.push_back(pending[p++]);
    }
    return out;
}

// Ids in the order the native reorder must persist: movable pending
// rows first, then error rows (dialogs.py:1034 pending + errors).
inline std::vector<std::int64_t> reorderable_job_ids(
        const std::vector<SchedulerJobRow>& rows) {
    std::vector<std::int64_t> out;
    for (const SchedulerJobRow& row : rows)
        if (scheduler_section(row) == SchedulerSection::pending)
            out.push_back(row.id);
    for (const SchedulerJobRow& row : rows)
        if (scheduler_section(row) == SchedulerSection::error)
            out.push_back(row.id);
    return out;
}

// Sidebar label (dialogs.py _queue_label, 847-850).
inline std::string scheduler_queue_label(const std::string& name,
                                         std::size_t count, bool running,
                                         bool plain = false) {
    std::string display = name == "Default" ? "Main" : name;
    if (plain) return name == "Default" ? "Main download queue" : display;
    return display + " (" + std::to_string(count) + ") \xC2\xB7 " +
           (running ? "Running" : "Stopped");
}

// Drag-drop order (dialogs.py _drop_order, 1096-1119): the source block
// may only land inside its own section (active pinned, pending, errors)
// and never on itself. Returns false without touching `out` on rejection.
inline bool scheduler_drop_order(
        const std::vector<SchedulerJobRow>& rows,
        const std::set<std::int64_t>& source_ids, std::int64_t target_id,
        bool after, std::vector<SchedulerJobRow>& out) {
    if (source_ids.empty() || source_ids.count(target_id)) return false;
    auto target = std::find_if(rows.begin(), rows.end(),
        [&](const SchedulerJobRow& row) { return row.id == target_id; });
    if (target == rows.end()) return false;
    auto section = scheduler_section(*target);
    if (section == SchedulerSection::pinned) return false;
    std::vector<SchedulerJobRow> remaining;
    std::vector<SchedulerJobRow> moving;
    size_t at = 0;
    for (const SchedulerJobRow& row : rows) {
        if (scheduler_section(row) != section) continue;
        if (row.id == target_id) at = remaining.size() + (after ? 1 : 0);
        (source_ids.count(row.id) ? moving : remaining).push_back(row);
    }
    if (moving.size() != source_ids.size()) return false;
    remaining.insert(remaining.begin() + static_cast<std::ptrdiff_t>(at),
                     moving.begin(), moving.end());
    out = rows;
    size_t next = 0;
    for (auto& row : out)
        if (scheduler_section(row) == section)
            row = std::move(remaining[next++]);
    return true;
}

// Y/M/D + HH:MM <-> epoch parts (dialogs.py _date_value/_time_value and
// _set_date, 956-975), with the same round-trip date validation as
// parse_datetime_text.
inline bool scheduler_epoch_from_parts(int year, int month, int day,
                                       int hour, int minute,
                                       std::int64_t& epoch_out) {
    if (year < 2000 || year > 2100 || month < 1 || month > 12 || day < 1 ||
        day > 31 || hour < 0 || hour > 23 || minute < 0 || minute > 59)
        return false;
    std::tm local{};
    local.tm_year = year - 1900;
    local.tm_mon = month - 1;
    local.tm_mday = day;
    local.tm_hour = hour;
    local.tm_min = minute;
    local.tm_sec = 0;
    local.tm_isdst = -1;
    std::time_t epoch = std::mktime(&local);
    if (epoch == static_cast<std::time_t>(-1)) return false;
    std::tm back{};
#if defined(_WIN32)
    if (localtime_s(&back, &epoch) != 0) return false;
#else
    if (!localtime_r(&epoch, &back)) return false;
#endif
    if (back.tm_year != year - 1900 || back.tm_mon != month - 1 ||
        back.tm_mday != day || back.tm_hour != hour ||
        back.tm_min != minute)
        return false;  // mktime normalized an impossible date/time
    epoch_out = static_cast<std::int64_t>(epoch);
    return true;
}
inline void scheduler_parts_from_epoch(std::int64_t epoch, int& year,
                                       int& month, int& day, int& hour,
                                       int& minute) {
    std::time_t moment = static_cast<std::time_t>(epoch);
    std::tm local{};
#if defined(_WIN32)
    localtime_s(&local, &moment);
#else
    localtime_r(&moment, &local);
#endif
    year = local.tm_year + 1900;
    month = local.tm_mon + 1;
    day = local.tm_mday;
    hour = local.tm_hour;
    minute = local.tm_min;
}

// One queue's editable state as supplied by the caller.
struct SchedulerQueueData {
    std::string name = "Default";
    bool running = false;
    int limit = 3;    // Files at once (Python clamp 1..16)
    int retries = 10; // per-file retry count when limit_retries is ticked
    bool limit_retries = true;  // unticked = unlimited automatic retries
    ScheduleInput schedule;
    std::string start_at_text;  // once start, "YYYY-MM-DD HH:MM"
    std::string stop_at_text;   // once stop (when stop_enabled)
    bool stop_enabled = false;
    bool start_on_startup = false;
    bool sync_enabled = false;
    int sync_interval = 3600;
    // Completion actions (schedule_json additive keys).
    bool exit_when_done = false;
    std::string power_when_done;       // UTF-8: "", "shutdown", "sleep", "hibernate"
    bool force_terminate = false;
    std::string open_file_when_done;   // UTF-8 path
    std::vector<SchedulerJobRow> jobs;
};

inline std::string scheduler_status_text(const SchedulerQueueData& data) {
    std::string text = std::string(data.running ? "Running" : "Stopped") +
        " \xC2\xB7 " + std::to_string(data.limit) + " files at once" +
        (data.schedule.enabled ? " \xC2\xB7 Scheduled" : "");
    return text;
}
inline bool scheduler_queue_name_taken(
        const std::vector<SchedulerQueueData>& queues,
        const std::string& name) {
    std::string wanted = ui_parity::lower_ascii(trim_text(name));
    for (const auto& queue : queues)
        if (ui_parity::lower_ascii(trim_text(queue.name)) == wanted)
            return true;
    return false;
}

// Build queue data from stored schedule_json, deriving the once-mode
// datetime texts from its epochs when the caller supplies none.
inline SchedulerQueueData scheduler_queue_from_json(
        const std::string& name, bool running, int limit, int retries,
        const std::string& schedule_json,
        std::vector<SchedulerJobRow> jobs = {},
        bool limit_retries = true) {
    SchedulerQueueData data;
    data.name = name;
    data.running = running;
    data.limit = limit;
    data.retries = retries;
    data.limit_retries = limit_retries;
    parse_schedule_json(schedule_json, data.schedule);
    if (!data.schedule.daily) {
        if (data.schedule.start_at > 0)
            data.start_at_text = format_datetime_text(data.schedule.start_at);
        if (data.schedule.stop_at) {
            data.stop_enabled = true;
            data.stop_at_text = format_datetime_text(*data.schedule.stop_at);
        }
    }
    data.jobs = std::move(jobs);
    return data;
}

struct RemovedQueue {
    std::string name;
    bool move_members_to_default = true;  // false: leave paused/unassigned
};

struct SchedulerQueueApply {
    std::string name;
    ScheduleInput schedule;
    std::string schedule_json;
    int limit = 1;
    int retries = 10;
    bool limit_retries = true;
    bool start_on_startup = false;
    bool sync_enabled = false;
    int sync_interval = 3600;
    bool exit_when_done = false;
    std::string power_when_done;
    bool force_terminate = false;
    std::string open_file_when_done;
    std::vector<std::int64_t> ordered_job_ids;    // full display order
    std::vector<std::int64_t> reorder_job_ids;    // pending + errors, completed-filtered
    std::vector<std::int64_t> remove_from_queue_ids;
};

struct SchedulerDialogInput {
    std::vector<SchedulerQueueData> queues;
    std::string selected_queue;  // empty -> first queue
    // Optional live actions; see scheduler_apply_current / scheduler proc.
    std::function<bool(const std::string& name)> start_queue;
    std::function<bool(const std::string& name)> stop_queue;
    std::function<bool(const std::string& name, int limit, int retries)>
        create_queue;
    std::function<bool(const std::string& name, bool move_to_default)>
        delete_queue;
    std::function<bool(const SchedulerQueueData& data)> apply_queue;
    std::function<bool(const std::string& queue,
                       const std::vector<std::int64_t>& ids)> remove_jobs;
    std::function<bool(const std::string& queue,
                       const std::vector<std::int64_t>& ids)> reorder_jobs;
    std::function<bool(const std::string& caption, const std::string& title,
                       std::wstring& out)> prompt_text;
    std::function<int(const std::string& name)> confirm_delete;
    std::function<bool(int count)> confirm_remove_jobs;
    std::function<std::vector<SchedulerQueueData>()> refresh_queues;
    // Bottom-bar Help: the caller opens the Scheduler help topic.
    std::function<void()> show_help;
    // Probed once by the caller; unavailable power choices are listed with a
    // suffix and map to none when collected (same rule as the progress tab).
    bool sleep_available = true;
    bool hibernate_available = true;
};

struct SchedulerDialogResult {
    bool accepted = false;
    std::string queue_name;
    ScheduleInput schedule;
    std::string schedule_json;  // exact text for the native store
    int limit = 1;
    int retries = 10;
    bool limit_retries = true;
    bool start_on_startup = false;
    bool sync_enabled = false;
    int sync_interval = 3600;
    bool exit_when_done = false;
    std::string power_when_done;
    bool force_terminate = false;
    std::string open_file_when_done;
    std::vector<std::int64_t> ordered_job_ids;    // full display order
    std::vector<std::int64_t> reorder_job_ids;    // pending + errors
    std::vector<std::int64_t> remove_from_queue_ids;
    std::vector<SchedulerQueueApply> queue_applies;
    std::vector<SchedulerQueueData> added_queues;
    std::vector<RemovedQueue> removed_queues;
    std::vector<std::string> start_requests, stop_requests;
    bool changed = false;
};

// ---------------------------------------------------------------------------
// Queues manager dialog (M5)
// ---------------------------------------------------------------------------

struct QueueManagerRow {
    std::string name = "Default";
    int limit = 3;    // "At once" (Python clamp 1..16)
    int retries = 10; // retry count when limit_retries is true
    bool running = false;
    bool scheduled = false;
    int file_count = 0;
    bool limit_retries = true;  // false = unlimited automatic retries
};

inline bool queue_name_is_default(const std::string& name) {
    return name == "Default";  // exact, like dialogs.py:577/599
}
inline bool can_rename_queue(const std::string& name) {
    return !trim_text(name).empty() && !queue_name_is_default(name);
}
inline bool can_remove_queue(const std::string& name) {
    return !trim_text(name).empty() && !queue_name_is_default(name);
}
inline std::string queue_state_text(const QueueManagerRow& row) {
    std::string out = row.running ? "running" : "stopped";
    if (row.scheduled) out += " scheduled";
    return out;
}
inline const QueueManagerRow* find_queue(
        const std::vector<QueueManagerRow>& rows, const std::string& name) {
    for (const QueueManagerRow& row : rows)
        if (row.name == name) return &row;
    return nullptr;
}
inline bool queue_name_taken(const std::vector<QueueManagerRow>& rows,
                             const std::string& name) {
    std::string key = ui_parity::lower_ascii(trim_text(name));
    for (const QueueManagerRow& row : rows)
        if (ui_parity::lower_ascii(row.name) == key) return true;
    return false;
}
inline int clamp_queue_limit(int limit) {
    return limit < 1 ? 1 : limit > 16 ? 16 : limit;  // dialogs.py:561
}
inline constexpr int kMaxQueueRetries = 1000;
inline int clamp_queue_retries(int retries) {
    return std::clamp(retries, 0, kMaxQueueRetries);
}

inline bool try_add_queue(std::vector<QueueManagerRow>& rows,
                          const std::string& raw_name, int limit,
                          int retries, std::string& error,
                          bool limit_retries = true) {
    std::string name = trim_text(raw_name);
    if (name.empty()) {
        error = "Queue name cannot be empty.";
        return false;
    }
    if (queue_name_taken(rows, name)) {
        error = "A queue with that name already exists.";
        return false;
    }
    QueueManagerRow row;
    row.name = name;
    row.limit = clamp_queue_limit(limit);
    row.retries = clamp_queue_retries(retries);
    row.limit_retries = limit_retries;
    rows.push_back(row);
    error.clear();
    return true;
}

inline bool try_rename_queue(std::vector<QueueManagerRow>& rows,
                             const std::string& old_name,
                             const std::string& raw_new, std::string& error) {
    if (queue_name_is_default(old_name)) {
        error = "The Main download queue cannot be renamed.";
        return false;
    }
    std::string name = trim_text(raw_new);
    if (name.empty() || name == old_name) return false;
    if (queue_name_taken(rows, name)) {
        error = "A queue with that name already exists.";
        return false;
    }
    for (QueueManagerRow& row : rows) {
        if (row.name == old_name) {
            row.name = name;
            error.clear();
            return true;
        }
    }
    error = "Queue not found.";
    return false;
}

inline bool try_remove_queue(std::vector<QueueManagerRow>& rows,
                             const std::string& name,
                             bool move_to_default, std::string& error,
                             RemovedQueue* removed_out = nullptr) {
    if (queue_name_is_default(name)) {
        error = "The Main download queue cannot be removed.";
        return false;
    }
    for (size_t i = 0; i < rows.size(); ++i) {
        if (rows[i].name == name) {
            if (removed_out)
                *removed_out = RemovedQueue{name, move_to_default};
            rows.erase(rows.begin() + static_cast<std::ptrdiff_t>(i));
            error.clear();
            return true;
        }
    }
    error = "Queue not found.";
    return false;
}

inline bool try_set_queue_limit(std::vector<QueueManagerRow>& rows,
                                const std::string& name, int limit,
                                std::string& error) {
    for (QueueManagerRow& row : rows) {
        if (row.name == name) {
            row.limit = clamp_queue_limit(limit);
            error.clear();
            return true;
        }
    }
    error = "Queue not found.";
    return false;
}

inline bool try_set_queue_retries(std::vector<QueueManagerRow>& rows,
                                  const std::string& name, int retries,
                                  std::string& error) {
    for (QueueManagerRow& row : rows) {
        if (row.name == name) {
            row.retries = clamp_queue_retries(retries);
            error.clear();
            return true;
        }
    }
    error = "Queue not found.";
    return false;
}

struct QueueRename {
    std::string from;
    std::string to;
};

struct QueuesManagerInput {
    std::vector<QueueManagerRow> queues;
};

struct QueuesManagerResult {
    bool accepted = false;
    std::vector<QueueManagerRow> queues;  // final rows (limits/retries too)
    std::vector<QueueManagerRow> added_queues;
    std::vector<QueueRename> renames;
    std::vector<RemovedQueue> removals;
};

// ---------------------------------------------------------------------------
// Win32 implementation (custom-window modal pattern, as in ui_dialogs.h)
// ---------------------------------------------------------------------------

OptionsDialogResult show_options_dialog(HWND parent,
                                        const OptionsWindowInput& input);
SchedulerDialogResult show_scheduler_dialog(HWND parent,
                                            const SchedulerDialogInput& input);
QueuesManagerResult show_queues_manager_dialog(HWND parent,
                                                const QueuesManagerInput& input);

namespace detail {

inline std::wstring to_wide(const std::string& value) {
    if (value.empty()) return L"";
    int n = MultiByteToWideChar(CP_UTF8, 0, value.data(),
                                static_cast<int>(value.size()), nullptr, 0);
    if (!n) return L"";
    std::wstring out(static_cast<size_t>(n), L'\0');
    MultiByteToWideChar(CP_UTF8, 0, value.data(),
                        static_cast<int>(value.size()), out.data(), n);
    return out;
}

inline std::string to_utf8(const std::wstring& value) {
    if (value.empty()) return {};
    int n = WideCharToMultiByte(CP_UTF8, 0, value.data(),
                                static_cast<int>(value.size()), nullptr, 0,
                                nullptr, nullptr);
    if (!n) return {};
    std::string out(static_cast<size_t>(n), '\0');
    WideCharToMultiByte(CP_UTF8, 0, value.data(),
                        static_cast<int>(value.size()), out.data(), n,
                        nullptr, nullptr);
    return out;
}

inline std::wstring edit_wide(HWND control) {
    if (!control) return L"";
    int count = GetWindowTextLengthW(control);
    if (count < 0) return L"";
    std::wstring out(static_cast<size_t>(count) + 1, L'\0');
    GetWindowTextW(control, out.data(), count + 1);
    out.resize(static_cast<size_t>(count));
    return out;
}

inline std::string edit_text(HWND control) {
    return to_utf8(edit_wide(control));
}

inline HMENU menu_id(int id) {
    return reinterpret_cast<HMENU>(static_cast<INT_PTR>(id));
}

inline HWND create_dialog(HWND parent, const wchar_t* klass, const wchar_t* title,
                          SIZE client, void* state) {
    RECT owner{};
    if (!parent || !GetWindowRect(parent, &owner))
        SystemParametersInfoW(SPI_GETWORKAREA, 0, &owner, 0);
    int width = px_for(parent, client.cx), height = px_for(parent, client.cy);
    HWND dialog = CreateWindowExW(WS_EX_DLGMODALFRAME, klass, title,
        WS_POPUPWINDOW | WS_DLGFRAME | WS_CLIPSIBLINGS | WS_CLIPCHILDREN |
            WS_SYSMENU,
        owner.left + (owner.right - owner.left - width) / 2,
        owner.top + (owner.bottom - owner.top - height) / 3,
        width, height, parent, nullptr, GetModuleHandleW(nullptr), state);
    if (dialog) {
        dialog_layout::fit(dialog, parent, client.cx, client.cy);
        native_theme_controls::apply(dialog, native_theme_controls::current_dark(parent));
    }
    return dialog;
}

constexpr SIZE options_client{524, 324};
// The Options notebook is a two-row TCS_MULTILINE tab strip, so page
// controls start below both rows instead of under the second one.
constexpr int kOptionsPageShift = 20;
constexpr SIZE scheduler_client{700, 430};
constexpr SIZE queues_client{688, 390};

inline void run_modal(HWND parent, HWND dialog) {
    if (parent && IsWindow(parent)) EnableWindow(parent, FALSE);
    ShowWindow(dialog, SW_SHOW);
    SetForegroundWindow(dialog);
    MSG message{};
    while (GetMessageW(&message, nullptr, 0, 0) > 0) {
        if (!IsDialogMessageW(dialog, &message)) {
            TranslateMessage(&message);
            DispatchMessageW(&message);
        }
    }
    if (parent && IsWindow(parent)) {
        EnableWindow(parent, TRUE);
        SetForegroundWindow(parent);
        SetFocus(parent);
    }
}

inline void init_common_controls() {
    INITCOMMONCONTROLSEX init{};
    init.dwICC = ICC_TAB_CLASSES | ICC_LISTVIEW_CLASSES |
                 ICC_UPDOWN_CLASS | ICC_TREEVIEW_CLASSES;
    InitCommonControlsEx(&init);
}

inline HWND add_control(const wchar_t* klass, const wchar_t* text,
                        DWORD style, int x, int y, int width, int height,
                        HWND parent, int id, HFONT font) {
    HWND control = CreateWindowExW(
        0, klass, text, WS_CHILD | WS_VISIBLE | style,
        px_for(parent, x), px_for(parent, y), px_for(parent, width),
        px_for(parent, height),
        parent, menu_id(id), GetModuleHandleW(nullptr), nullptr);
    if (control && font)
        SendMessageW(control, WM_SETFONT, reinterpret_cast<WPARAM>(font),
                     TRUE);
    return control;
}

inline HWND add_edit(HWND parent, const std::string& text, DWORD extra,
                     int x, int y, int width, int height, int id,
                     HFONT font) {
    HWND control = CreateWindowExW(
        WS_EX_CLIENTEDGE, L"EDIT", to_wide(text).c_str(),
        WS_CHILD | WS_VISIBLE | WS_TABSTOP | extra, px_for(parent, x),
        px_for(parent, y), px_for(parent, width), px_for(parent, height),
        parent, menu_id(id), GetModuleHandleW(nullptr), nullptr);
    if (control && font)
        SendMessageW(control, WM_SETFONT, reinterpret_cast<WPARAM>(font),
                     TRUE);
    return control;
}

inline HWND add_check(HWND parent, const wchar_t* text, int x, int y,
                      int width, bool checked, DWORD extra, int id,
                      HFONT font) {
    HWND control = add_control(L"BUTTON", text,
                               WS_TABSTOP | BS_AUTOCHECKBOX | extra, x, y,
                               width, 20, parent, id, font);
    if (control && checked)
        SendMessageW(control, BM_SETCHECK, BST_CHECKED, 0);
    return control;
}

inline bool check_state(HWND control) {
    return control &&
           SendMessageW(control, BM_GETCHECK, 0, 0) == BST_CHECKED;
}

inline HWND add_combo(HWND parent, const std::vector<std::string>& choices,
                      const std::string& current, bool dropdown_list,
                      int x, int y, int width, int id, HFONT font) {
    DWORD style = CBS_DROPDOWN | WS_TABSTOP | WS_VSCROLL;
    if (dropdown_list) style |= CBS_DROPDOWNLIST;
    HWND combo = CreateWindowExW(
        0, L"COMBOBOX", L"", WS_CHILD | WS_VISIBLE | style, px_for(parent, x), px_for(parent, y),
        px_for(parent, width), px_for(parent, 120), parent, menu_id(id), GetModuleHandleW(nullptr), nullptr);
    if (!combo) return nullptr;
    if (font)
        SendMessageW(combo, WM_SETFONT, reinterpret_cast<WPARAM>(font), TRUE);
    for (const std::string& choice : choices)
        SendMessageW(combo, CB_ADDSTRING, 0,
                     reinterpret_cast<LPARAM>(to_wide(choice).c_str()));
    std::wstring text = to_wide(current);
    int found = CB_ERR;
    if (!text.empty())
        found = static_cast<int>(SendMessageW(
            combo, CB_FINDSTRINGEXACT, 0, reinterpret_cast<LPARAM>(text.c_str())));
    if (found != CB_ERR)
        SendMessageW(combo, CB_SETCURSEL, static_cast<WPARAM>(found), 0);
    else
        SetWindowTextW(combo, text.c_str());
    return combo;
}

inline std::string combo_text(HWND combo) {
    return edit_text(combo);
}

inline void add_list_column(HWND list, int index, const wchar_t* title,
                            int width) {
    LVCOLUMNW column{};
    column.mask = LVCF_TEXT | LVCF_WIDTH;
    column.pszText = const_cast<LPWSTR>(title);
    column.cx = px_for(list, width);
    ListView_InsertColumn(list, index, &column);
}

inline void list_insert_row(HWND list, int row, const std::string& first) {
    LVITEMW item{};
    item.mask = LVIF_TEXT;
    item.iItem = row;
    std::wstring text = to_wide(first);
    item.pszText = text.data();
    ListView_InsertItem(list, &item);
}

inline void list_set_sub(HWND list, int row, int sub,
                         const std::string& value) {
    // Sent explicitly as LVITEMW: the ListView_SetItemText macro binds
    // to the ANSI LV_ITEM typedef unless UNICODE is defined.
    std::wstring wide = to_wide(value);
    LVITEMW item{};
    item.mask = LVIF_TEXT;
    item.iItem = row;
    item.iSubItem = sub;
    item.pszText = wide.data();
    SendMessageW(list, LVM_SETITEMTEXTW, static_cast<WPARAM>(row),
                 reinterpret_cast<LPARAM>(&item));
}

inline int list_selected(HWND list) {
    return ListView_GetNextItem(list, -1, LVNI_SELECTED);
}

inline std::vector<wchar_t> text_buffer(const std::string& value) {
    std::vector<wchar_t> buffer(4096, L'\0');
    std::wstring wide = to_wide(value);
    if (wide.size() + 1 <= buffer.size())
        std::memcpy(buffer.data(), wide.c_str(),
                    (wide.size() + 1) * sizeof(wchar_t));
    return buffer;
}

inline bool browse_folder(HWND owner, const std::string& current,
                          std::string& chosen) {
    wchar_t display[MAX_PATH]{};
    BROWSEINFOW info{};
    info.hwndOwner = owner;
    info.pszDisplayName = display;
    info.ulFlags = BIF_RETURNONLYFSDIRS | BIF_NEWDIALOGSTYLE;
    std::wstring initial = to_wide(ui_parity::dirname_of(current));
    info.lpszTitle = L"Select folder";
    PIDLIST_ABSOLUTE root = nullptr;
    if (!initial.empty())
        SHParseDisplayName(initial.c_str(), nullptr, &root, 0, nullptr);
    info.pidlRoot = root;
    PIDLIST_ABSOLUTE picked = SHBrowseForFolderW(&info);
    if (root) ILFree(root);
    if (!picked) return false;
    wchar_t path[MAX_PATH]{};
    bool ok = SHGetPathFromIDListW(picked, path) != FALSE;
    ILFree(picked);
    if (ok) chosen = to_utf8(path);
    return ok;
}

inline bool browse_wav(HWND owner, const std::string& current,
                       std::string& chosen) {
    std::vector<wchar_t> buffer = text_buffer(current);
    OPENFILENAMEW chooser{};
    chooser.lStructSize = sizeof(chooser);
    chooser.hwndOwner = owner;
    chooser.lpstrFilter = L"WAV files\0*.wav\0All files\0*.*\0";
    chooser.lpstrFile = buffer.data();
    chooser.nMaxFile = static_cast<DWORD>(buffer.size());
    chooser.Flags = OFN_FILEMUSTEXIST | OFN_NOCHANGEDIR;
    if (!GetOpenFileNameW(&chooser)) return false;
    chosen = to_utf8(buffer.data());
    return true;
}

// --- Options dialog ---------------------------------------------------------

constexpr int kOptTab = 5001;
constexpr int kOptDownloadDir = 5002;
constexpr int kOptTempDir = 5003;
constexpr int kOptBrowseDownload = 5004;
constexpr int kOptBrowseTemp = 5005;
constexpr int kOptThreads = 5006;
constexpr int kOptConcurrent = 5007;
constexpr int kOptGlobalSpeed = 5008;
constexpr int kOptPerJobSpeed = 5009;
constexpr int kOptHostThreads = 5010;
constexpr int kOptProxyUrl = 5011;
constexpr int kOptProxyBypass = 5012;
constexpr int kOptUserAgent = 5013;
constexpr int kOptTheme = 5014;
constexpr int kOptProgressView = 5015;
constexpr int kOptCategories = 5016;
constexpr int kOptAllowed = 5017;
constexpr int kOptBlockedSites = 5018;
constexpr int kOptBlockedUrls = 5019;
constexpr int kOptSoundDone = 5020;
constexpr int kOptSoundError = 5021;
constexpr int kOptBrowseSoundDone = 5022;
constexpr int kOptBrowseSoundError = 5023;
constexpr int kOptLoginList = 5024;
constexpr int kOptLoginUrl = 5025;   // retained for layout compatibility
constexpr int kOptLoginUser = 5026;  // retained for layout compatibility
constexpr int kOptLoginAdd = 5027;
constexpr int kOptLoginRemove = 5028;
constexpr int kOptOK = 5029;
constexpr int kOptCancel = 5030;
constexpr int kOptStatus = 5031;
constexpr int kOptSystemProxy = 5032;
constexpr int kOptAdvanced = 5033;
// Advanced (native-only) dialog ids.
constexpr int kAdvConcurrent = 5201;
constexpr int kAdvPerJob = 5202;
constexpr int kAdvTheme = 5203;
constexpr int kAdvCategories = 5204;
constexpr int kAdvLimiter = 5205;
constexpr int kAdvTray = 5206;
constexpr int kAdvOK = 5207;
constexpr int kAdvCancel = 5208;
constexpr int kAdvTempOptional = 5209;
constexpr int kAdvResetPrompts = 5210;
// Checkboxes (ids are only for tab-order uniqueness).
constexpr int kOptChkStartup = 5101;
constexpr int kOptChkClipboard = 5102;
constexpr int kOptChkTray = 5103;
constexpr int kOptChkShowInfo = 5104;
constexpr int kOptChkShowDone = 5105;
constexpr int kOptChkQueuePanel = 5106;
constexpr int kOptChkIgnoreModified = 5107;
constexpr int kOptChkLimiter = 5108;
constexpr int kOptChkRemember = 5109;
constexpr int kOptChkServerDate = 5110;
constexpr int kOptForceKey = 5111;
constexpr int kOptPreventKey = 5112;

struct OptionsState {
    OptionsWindowInput input;
    // Snapshot the dialog edits. The eight Python-facing tabs overwrite
    // their fields from the live controls; the native-only fields are
    // edited by the separate Advanced dialog and kept here so nothing is
    // lost from the form model.
    OptionsWindowValues values;
    OptionsDialogResult result;
    bool reset_hidden_prompts = false;
    HWND tab = nullptr;
    std::vector<std::vector<HWND>> pages;  // per-tab controls
    HWND download_dir = nullptr, temp_dir = nullptr, threads = nullptr;
    HWND global_speed = nullptr;
    HWND host_threads = nullptr, proxy_url = nullptr, proxy_bypass = nullptr;
    HWND user_agent = nullptr, progress_view = nullptr;
    HWND allowed = nullptr, blocked_sites = nullptr;
    HWND blocked_urls = nullptr, sound_done = nullptr, sound_error = nullptr;
    HWND login_list = nullptr;
    HWND status = nullptr;
    HWND chk_startup = nullptr, chk_clipboard = nullptr;
    HWND chk_show_info = nullptr, chk_show_done = nullptr;
    HWND chk_queue_panel = nullptr, chk_ignore = nullptr;
    HWND chk_remember = nullptr, chk_server_date = nullptr;
    HWND force_key = nullptr, prevent_key = nullptr;
    std::vector<std::pair<std::string, std::string>> logins;
};

inline void options_show_page(OptionsState* state, int page) {
    for (size_t i = 0; i < state->pages.size(); ++i)
        for (HWND control : state->pages[i])
            if (control && IsWindow(control))
                ShowWindow(control,
                           static_cast<int>(i) == page ? SW_SHOW : SW_HIDE);
}

inline OptionsWindowValues collect_options_controls(OptionsState* state) {
    // Start from the dialog snapshot so Advanced-only fields (theme,
    // concurrent limit, per-job speed, limiter, tray, categories JSON)
    // survive an OK on the Python-facing pages.
    OptionsWindowValues v = state->values;
    v.download_dir = edit_text(state->download_dir);
    v.temp_dir = edit_text(state->temp_dir);
    v.threads_text = edit_text(state->threads);
    v.global_speed_kb_text = edit_text(state->global_speed);
    v.host_threads_text = edit_text(state->host_threads);
    v.proxy_url = edit_text(state->proxy_url);
    v.proxy_bypass = edit_text(state->proxy_bypass);
    v.manual_user_agent = edit_text(state->user_agent);
    v.progress_view = combo_text(state->progress_view);
    v.allowed_extensions = edit_text(state->allowed);
    v.blocked_sites = edit_text(state->blocked_sites);
    v.blocked_urls = edit_text(state->blocked_urls);
    v.sound_completed = edit_text(state->sound_done);
    v.sound_error = edit_text(state->sound_error);
    v.show_file_info = check_state(state->chk_show_info);
    v.show_completion_notification = check_state(state->chk_show_done);
    v.show_queue_panel = check_state(state->chk_queue_panel);
    v.ignore_last_modified = check_state(state->chk_ignore);
    v.launch_on_startup = check_state(state->chk_startup);
    v.clipboard_monitor = check_state(state->chk_clipboard);
    v.remember_category = check_state(state->chk_remember);
    v.server_file_date = check_state(state->chk_server_date);
    v.force_key = combo_text(state->force_key);
    v.prevent_key = combo_text(state->prevent_key);
    v.site_logins = state->logins;
    return v;
}

inline void options_set_status(OptionsState* state, const std::string& text) {
    if (state->status)
        SetWindowTextW(state->status, to_wide(text).c_str());
}

inline void options_refresh_logins(OptionsState* state) {
    if (!state->login_list) return;
    ListView_DeleteAllItems(state->login_list);
    for (const auto& login : state->logins) {
        int row = ListView_GetItemCount(state->login_list);
        list_insert_row(state->login_list, row, login.first);
        list_set_sub(state->login_list, row, 1, login.second);
    }
}

// --- Advanced (native-only) options dialog -------------------------------
// Python's OptionsDialog has no page for these fields, but the native build
// persists them (theme, simultaneous downloads, per-job speed, limiter,
// tray, raw categories JSON). They live here, one click away from the
// eight Python-facing tabs, instead of altering that form.

constexpr SIZE advanced_client{440, 430};

struct OptionsAdvancedState {
    OptionsWindowValues* values = nullptr;
    HWND max_concurrent = nullptr, per_job = nullptr, theme = nullptr;
    HWND categories = nullptr, chk_limiter = nullptr, chk_tray = nullptr;
    HWND chk_temp_optional = nullptr;
    HWND chk_reset_prompts = nullptr;
    bool accepted = false;
};

inline LRESULT CALLBACK advanced_options_proc(HWND hwnd, UINT msg,
                                              WPARAM wparam, LPARAM lparam) {
    auto* state = reinterpret_cast<OptionsAdvancedState*>(
        GetWindowLongPtrW(hwnd, GWLP_USERDATA));
    if (msg == WM_NCCREATE) {
        state = static_cast<OptionsAdvancedState*>(
            reinterpret_cast<CREATESTRUCTW*>(lparam)->lpCreateParams);
        SetWindowLongPtrW(hwnd, GWLP_USERDATA,
                          reinterpret_cast<LONG_PTR>(state));
        return DefWindowProcW(hwnd, msg, wparam, lparam);
    }
    if (!state) return DefWindowProcW(hwnd, msg, wparam, lparam);
    if (msg == WM_CREATE) {
        HFONT font = static_cast<HFONT>(GetStockObject(DEFAULT_GUI_FONT));
        OptionsWindowValues v = *state->values;
        constexpr int px = 18;
        const int pw = advanced_client.cx - 2 * px;
        add_control(L"STATIC",
            L"Additional download and appearance settings",
            SS_LEFT, px, 12, pw, 36, hwnd, 0, font);
        add_control(L"STATIC", L"Maximum simultaneous downloads:", SS_LEFT,
                    px, 58, 260, 20, hwnd, 0, font);
        state->max_concurrent = add_edit(hwnd, v.max_concurrent_text, 0, 290,
                                         54, 90, 24, kAdvConcurrent, font);
        state->chk_limiter = add_check(hwnd, L"Apply total speed limit", px,
                                       90, 320, v.speed_limiter_on, 0,
                                       kAdvLimiter, font);
        add_control(L"STATIC",
                    L"Default per-job speed limit (KB/s, 0 = unlimited):",
                    SS_LEFT, px, 118, 360, 20, hwnd, 0, font);
        state->per_job = add_edit(hwnd, v.per_job_speed_kb_text, 0, px, 140,
                                  90, 24, kAdvPerJob, font);
        add_control(L"STATIC", L"Theme:", SS_LEFT, px, 174, 60, 20, hwnd, 0,
                    font);
        state->theme = add_combo(hwnd, {"dark", "light"}, v.theme, true, 90,
                                 170, 120, kAdvTheme, font);
        state->chk_tray = add_check(hwnd, L"Minimise to tray when closed", px,
                                    200, 320, v.minimize_to_tray, 0, kAdvTray,
                                    font);
        state->chk_temp_optional = add_check(
            hwnd, L"Allow an empty chunk folder (use the download folder)",
            px, 224, 380, !v.temp_dir_required, 0, kAdvTempOptional, font);
        add_control(L"STATIC", L"Categories (JSON array):", SS_LEFT, px, 252,
                    300, 20, hwnd, 0, font);
        state->categories = add_edit(hwnd, v.categories_json,
            ES_MULTILINE | ES_AUTOVSCROLL | WS_VSCROLL, px, 274, pw, 64,
            kAdvCategories, font);
        // Options reset for the remove-confirmation "Don't show this
        // again" choices (completed-only and mixed prompts store separately).
        state->chk_reset_prompts = add_check(hwnd,
            L"Show remove-confirmation prompts again (reset hidden prompts)",
            px, 346, pw, false, 0, kAdvResetPrompts, font);
        add_control(L"BUTTON", L"OK", WS_TABSTOP | BS_DEFPUSHBUTTON,
                    advanced_client.cx - 152, advanced_client.cy - 36, 64, 26,
                    hwnd, kAdvOK, font);
        add_control(L"BUTTON", L"Cancel", WS_TABSTOP,
                    advanced_client.cx - 80, advanced_client.cy - 36, 64, 26,
                    hwnd, kAdvCancel, font);
        return 0;
    }
    if (msg == WM_COMMAND) {
        int id = LOWORD(wparam);
        if (id == kAdvOK || id == IDOK) {
            OptionsWindowValues& v = *state->values;
            v.max_concurrent_text = edit_text(state->max_concurrent);
            v.per_job_speed_kb_text = edit_text(state->per_job);
            v.speed_limiter_on = check_state(state->chk_limiter);
            v.theme = combo_text(state->theme);
            v.minimize_to_tray = check_state(state->chk_tray);
            v.temp_dir_required = !check_state(state->chk_temp_optional);
            v.categories_json = edit_text(state->categories);
            state->accepted = true;
            DestroyWindow(hwnd);
            return 0;
        }
        if (id == kAdvCancel || id == IDCANCEL) {
            DestroyWindow(hwnd);
            return 0;
        }
    }
    if (msg == WM_CLOSE) {
        DestroyWindow(hwnd);
        return 0;
    }
    if (msg == WM_DESTROY) {
        PostQuitMessage(0);
        return 0;
    }
    return DefWindowProcW(hwnd, msg, wparam, lparam);
}

inline bool ensure_advanced_options_class() {
    static bool registered = [] {
        WNDCLASSW klass{};
        klass.lpfnWndProc = advanced_options_proc;
        klass.hInstance = GetModuleHandleW(nullptr);
        klass.hCursor = LoadCursorW(nullptr, MAKEINTRESOURCEW(32512));
        klass.hbrBackground = reinterpret_cast<HBRUSH>(COLOR_WINDOW + 1);
        klass.lpszClassName = L"MyDMNativeAdvancedOptions";
        if (RegisterClassW(&klass)) return true;
        return GetLastError() == ERROR_CLASS_ALREADY_EXISTS;
    }();
    return registered;
}

inline void show_advanced_options(HWND parent, OptionsState* state) {
    if (!ensure_advanced_options_class()) return;
    OptionsAdvancedState advanced;
    advanced.values = &state->values;
    HWND dialog = create_dialog(parent, L"MyDMNativeAdvancedOptions",
                                L"Advanced Options", advanced_client,
                                &advanced);
    if (!dialog) return;
    run_modal(parent, dialog);
    if (advanced.accepted && advanced.chk_reset_prompts &&
        check_state(advanced.chk_reset_prompts))
        state->reset_hidden_prompts = true;
}

inline LRESULT CALLBACK options_proc(HWND hwnd, UINT msg, WPARAM wparam,
                                     LPARAM lparam) {
    auto* state = reinterpret_cast<OptionsState*>(
        GetWindowLongPtrW(hwnd, GWLP_USERDATA));
    if (msg == WM_NCCREATE) {
        state = static_cast<OptionsState*>(
            reinterpret_cast<CREATESTRUCTW*>(lparam)->lpCreateParams);
        SetWindowLongPtrW(hwnd, GWLP_USERDATA,
                          reinterpret_cast<LONG_PTR>(state));
        return DefWindowProcW(hwnd, msg, wparam, lparam);
    }
    if (!state) return DefWindowProcW(hwnd, msg, wparam, lparam);
    if (msg == WM_CREATE) {
        HFONT font = static_cast<HFONT>(GetStockObject(DEFAULT_GUI_FONT));
        state->values = options_values_from_input(state->input);
        OptionsWindowValues v = state->values;
        state->logins = state->input.site_logins;
        state->pages.assign(8, {});
        auto reg = [&](int page, HWND control) {
            if (control) {
                state->pages[static_cast<size_t>(page)].push_back(control);
                RECT frame{};
                if (GetWindowRect(control, &frame)) {
                    MapWindowPoints(HWND_DESKTOP, hwnd,
                                    reinterpret_cast<POINT*>(&frame), 2);
                    SetWindowPos(control, nullptr, frame.left,
                                 frame.top + px_for(hwnd, kOptionsPageShift),
                                 0, 0, SWP_NOSIZE | SWP_NOZORDER |
                                           SWP_NOACTIVATE);
                }
            }
            return control;
        };
        auto label = [&](int page, const wchar_t* text, int x, int y,
                         int width, int height = 20) {
            return reg(page, add_control(L"STATIC", text, SS_LEFT, x, y,
                                         width, height, hwnd, 0, font));
        };
        constexpr int px = 18, pw = options_client.cx - 2 * px;
        constexpr int browse_x = px + pw - 76;
        // Tab control with the exact Python tab names.
        state->tab = CreateWindowExW(
            0, WC_TABCONTROLW, L"", WS_CHILD | WS_VISIBLE | WS_TABSTOP |
                                   WS_CLIPSIBLINGS | TCS_MULTILINE |
                                   TCS_FIXEDWIDTH,
            px_for(hwnd, 8), px_for(hwnd, 8), px_for(hwnd, options_client.cx - 16),
            px_for(hwnd, 280), hwnd, menu_id(kOptTab),
            GetModuleHandleW(nullptr), nullptr);
        if (state->tab) {
            SendMessageW(state->tab, WM_SETFONT, reinterpret_cast<WPARAM>(font),
                         TRUE);
            const auto& names = options_tab_names();
            for (size_t i = 0; i < names.size(); ++i) {
                TCITEMW item{};
                item.mask = TCIF_TEXT;
                // The wide buffer must outlive the call: copy per item.
                std::wstring wide = to_wide(names[i]);
                item.pszText = wide.data();
                TabCtrl_InsertItem(state->tab, static_cast<int>(i), &item);
            }
            // Four equal tabs per row: exactly two rows for the eight pages.
            SendMessageW(state->tab, TCM_SETITEMSIZE, 0,
                         MAKELPARAM(px_for(hwnd, 124), px_for(hwnd, 22)));
        }
        // -- General (0)
        state->chk_startup = reg(0, add_check(
            hwnd, L"Launch MyDM on Windows startup", px, 40, 360,
            v.launch_on_startup, 0, kOptChkStartup, font));
        state->chk_clipboard = reg(0, add_check(
            hwnd, L"Monitor clipboard for download URLs (not available)",
            px, 62, 440, v.clipboard_monitor, 0, kOptChkClipboard, font));
        if (state->chk_clipboard) EnableWindow(state->chk_clipboard, FALSE);
        label(0, L"Key to force capture:", px, 90, 110);
        state->force_key = reg(0, add_combo(
            hwnd, {"ctrl", "shift", "alt", "none"}, v.force_key, true, 134,
            86, 94, kOptForceKey, font));
        if (state->force_key) EnableWindow(state->force_key, FALSE);
        label(0, L"Key to bypass capture:", px, 118, 114);
        state->prevent_key = reg(0, add_combo(
            hwnd, {"alt", "shift", "ctrl", "none"}, v.prevent_key, true, 134,
            114, 94, kOptPreventKey, font));
        if (state->prevent_key) EnableWindow(state->prevent_key, FALSE);
        reg(0, add_control(L"STATIC",
            L"Capture shortcuts and clipboard monitoring are not wired\n"
            L"to the browser extensions in this build.",
            SS_LEFT, px, 154, pw, 40, hwnd, 0, font));
        // -- File Types (1)
        label(1, L"Extensions captured from browsers (space separated):", px,
              40, pw);
        state->allowed = reg(1, add_edit(hwnd, v.allowed_extensions,
            ES_MULTILINE | ES_AUTOVSCROLL | WS_VSCROLL, px, 62, pw, 64,
            kOptAllowed, font));
        label(1, L"Excluded sites (* wildcards):", px, 136, 300);
        state->blocked_sites = reg(1, add_edit(hwnd, v.blocked_sites, 0, px,
            156, pw, 24, kOptBlockedSites, font));
        label(1, L"Excluded URL patterns:", px, 190, 300);
        state->blocked_urls = reg(1, add_edit(hwnd, v.blocked_urls, 0, px, 210,
            pw, 24, kOptBlockedUrls, font));
        // -- Connection (2)
        label(2, L"Default connections per download:", px, 44, 270);
        state->threads = reg(2, add_edit(hwnd, v.threads_text, 0, 300, 40,
            90, 24, kOptThreads, font));
        label(2, L"Speed limit total (KB/s, 0 = unlimited):", px, 74, 270);
        state->global_speed = reg(2, add_edit(hwnd, v.global_speed_kb_text, 0,
            300, 70, 90, 24, kOptGlobalSpeed, font));
        label(2, L"Per-server connection limits (host=threads, one per line):",
              px, 108, pw);
        state->host_threads = reg(2, add_edit(hwnd, v.host_threads_text,
            ES_MULTILINE | ES_AUTOVSCROLL | WS_VSCROLL, px, 130, pw, 134,
            kOptHostThreads, font));
        // -- Save To (3)
        constexpr int folder_x = 152, folder_width = browse_x - folder_x - 6;
        label(3, L"Base download folder:", px, 44, folder_x - px);
        state->download_dir = reg(3, add_edit(hwnd, v.download_dir, 0, folder_x,
            40, folder_width, 24, kOptDownloadDir, font));
        reg(3, add_control(L"BUTTON", L"Browse…", WS_TABSTOP, browse_x, 40, 76,
                           24, hwnd, kOptBrowseDownload, font));
        label(3, L"Chunk temporary folder:", px, 74, folder_x - px);
        state->temp_dir = reg(3, add_edit(hwnd, v.temp_dir, 0, folder_x, 70, folder_width,
            24, kOptTempDir, font));
        reg(3, add_control(L"BUTTON", L"Browse…", WS_TABSTOP, browse_x, 70, 76,
                           24, hwnd, kOptBrowseTemp, font));
        state->chk_remember = reg(3, add_check(
            hwnd, L"Remember the last folder used for each category", px, 104,
            440, v.remember_category, 0, kOptChkRemember, font));
        state->chk_server_date = reg(3, add_check(
            hwnd, L"Set file date from the server's Last-Modified", px, 126,
            440, v.server_file_date, 0, kOptChkServerDate, font));
        label(3, L"Category folders live under the base folder and can be "
                 L"edited with View \x2192 Categories \x2192 Properties.",
              px, 158, pw, 36);
        // -- Downloads (4)
        state->chk_show_info = reg(4, add_check(
            hwnd, L"Show Download File Info dialog", px, 40, 360,
            v.show_file_info, 0, kOptChkShowInfo, font));
        state->chk_show_done = reg(4, add_check(
            hwnd, L"Show Download Complete notification", px, 62, 400,
            v.show_completion_notification, 0, kOptChkShowDone, font));
        state->chk_queue_panel = reg(4, add_check(
            hwnd, L"Show queue selector in File Info", px, 84, 360,
            v.show_queue_panel, 0, kOptChkQueuePanel, font));
        state->chk_ignore = reg(4, add_check(
            hwnd, L"Ignore Last-Modified changes when resuming", px, 106, 440,
            v.ignore_last_modified, 0, kOptChkIgnoreModified, font));
        label(4, L"Download Progress window:", px, 138, 176);
        state->progress_view = reg(4, add_combo(
            hwnd, {"normal", "minimized", "none"}, v.progress_view, true,
            200, 134, 160, kOptProgressView, font));
        label(4, L"User agent for manual URLs:", px, 172, 176);
        state->user_agent = reg(4, add_edit(hwnd, v.manual_user_agent, 0, 200,
            168, px + pw - 200, 24, kOptUserAgent, font));
        // -- HTTP Proxy (5)
        label(5, L"Proxy URL (http://host:port):", px, 40, 300);
        state->proxy_url = reg(5, add_edit(hwnd, v.proxy_url, 0, px, 62, pw,
            24, kOptProxyUrl, font));
        label(5, L"Bypass patterns:", px, 98, 300);
        state->proxy_bypass = reg(5, add_edit(hwnd, v.proxy_bypass, 0, px,
            120, pw, 24, kOptProxyBypass, font));
        reg(5, add_control(L"BUTTON", L"Get from Windows settings",
                           WS_TABSTOP, px, 152, 200, 24, hwnd,
                           kOptSystemProxy, font));
        label(5, L"Leave blank for a direct connection.", px, 186, 400);
        // -- Site Logins (6): URL/user rows only; Add… prompts credentials.
        state->login_list = reg(6, CreateWindowExW(
            WS_EX_CLIENTEDGE, WC_LISTVIEWW, L"",
            WS_CHILD | WS_VISIBLE | WS_TABSTOP | LVS_REPORT | LVS_SINGLESEL,
            px_for(hwnd, px), px_for(hwnd, 40), px_for(hwnd, pw),
            px_for(hwnd, 160), hwnd, menu_id(kOptLoginList),
            GetModuleHandleW(nullptr), nullptr));
        if (state->login_list) {
            SendMessageW(state->login_list, WM_SETFONT,
                         reinterpret_cast<WPARAM>(font), TRUE);
            add_list_column(state->login_list, 0, L"Site URL", 300);
            add_list_column(state->login_list, 1, L"User", 166);
            options_refresh_logins(state);
        }
        reg(6, add_control(L"BUTTON", L"Add…", WS_TABSTOP, px, 208, 76, 24,
                           hwnd, kOptLoginAdd, font));
        reg(6, add_control(L"BUTTON", L"Remove", WS_TABSTOP, px + 82, 208,
                           76, 24, hwnd, kOptLoginRemove, font));
        label(6, L"Passwords are encrypted for this Windows user account.",
              px, 240, pw);
        // -- Sounds (7)
        label(7, L"Download complete:", px, 44, folder_x - px);
        state->sound_done = reg(7, add_edit(hwnd, v.sound_completed, 0, folder_x,
            40, folder_width, 24, kOptSoundDone, font));
        reg(7, add_control(L"BUTTON", L"Browse…", WS_TABSTOP, browse_x, 40, 76,
                           24, hwnd, kOptBrowseSoundDone, font));
        label(7, L"Download error:", px, 74, folder_x - px);
        state->sound_error = reg(7, add_edit(hwnd, v.sound_error, 0, folder_x, 70,
            folder_width, 24, kOptSoundError, font));
        reg(7, add_control(L"BUTTON", L"Browse…", WS_TABSTOP, browse_x, 70, 76,
                           24, hwnd, kOptBrowseSoundError, font));
        label(7, L"Select short .wav files. Sounds are optional.", px, 106,
              440);
        // Native-only fields live in the Advanced dialog; this footer
        // keeps them one click away without altering the Python form.
        add_control(L"BUTTON", L"Advanced…", WS_TABSTOP, 8, 292, 90, 24, hwnd,
                    kOptAdvanced, font);
        state->status = add_control(L"STATIC", L"", SS_LEFT, 104, 292, 246,
                                    24, hwnd, kOptStatus, font);
        add_control(L"BUTTON", L"OK", WS_TABSTOP | BS_DEFPUSHBUTTON, 358,
                    292, 76, 24, hwnd, kOptOK, font);
        add_control(L"BUTTON", L"Cancel", WS_TABSTOP, 440, 292, 76, 24, hwnd,
                    kOptCancel, font);
        options_show_page(state, 0);
        return 0;
    }
    if (msg == WM_NOTIFY) {
        auto* header = reinterpret_cast<LPNMHDR>(lparam);
        if (header && header->hwndFrom == state->tab &&
            header->code == TCN_SELCHANGE) {
            int page = state->tab ? TabCtrl_GetCurSel(state->tab) : 0;
            options_show_page(state, page < 0 ? 0 : page);
            return 0;
        }
    }
    if (msg == WM_SHOWWINDOW && wparam && state->tab)
        SetFocus(state->tab);
    if (msg == WM_COMMAND) {
        int id = LOWORD(wparam);
        if (id == kOptOK || id == IDOK) {
            OptionsWindowValues values = collect_options_controls(state);
            OptionsWindowInput collected;
            ui_parity::OptionsResult validation;
            std::string error;
            if (!collect_and_validate_options(values, collected, validation,
                                              error)) {
                // Refuse OK while invalid (Python _ok refusal,
                // dialogs.py:359-365; this header is MessageBox-free by
                // contract, so the refusal shows on the status line).
                options_set_status(state, error.empty()
                    ? std::string("Options are invalid.") : error);
                return 0;
            }
            state->result.accepted = true;
            state->result.values = collected;
            state->result.validation = validation;
            state->result.reset_hidden_prompts = state->reset_hidden_prompts;
            DestroyWindow(hwnd);
            return 0;
        }
        if (id == kOptCancel || id == IDCANCEL) {
            state->result.accepted = false;
            state->result.values = state->input;
            DestroyWindow(hwnd);
            return 0;
        }
        if (id == kOptBrowseDownload || id == kOptBrowseTemp) {
            HWND target = id == kOptBrowseDownload ? state->download_dir
                                                   : state->temp_dir;
            std::string chosen;
            if (browse_folder(hwnd, edit_text(target), chosen))
                SetWindowTextW(target, to_wide(chosen).c_str());
            return 0;
        }
        if (id == kOptBrowseSoundDone || id == kOptBrowseSoundError) {
            HWND target = id == kOptBrowseSoundDone ? state->sound_done
                                                    : state->sound_error;
            std::string chosen;
            if (browse_wav(hwnd, edit_text(target), chosen))
                SetWindowTextW(target, to_wide(chosen).c_str());
            return 0;
        }
        if (id == kOptSystemProxy) {
            if (state->input.system_proxy) {
                std::string url;
                if (state->input.system_proxy(url) && !url.empty())
                    SetWindowTextW(state->proxy_url, to_wide(url).c_str());
            }
            return 0;
        }
        if (id == kOptAdvanced) {
            show_advanced_options(hwnd, state);
            return 0;
        }
        if (id == kOptLoginAdd) {
            if (!state->input.prompt_login) {
                options_set_status(
                    state, "Adding site logins is unavailable in this build.");
                return 0;
            }
            if (state->input.prompt_login(state->logins))
                options_refresh_logins(state);
            return 0;
        }
        if (id == kOptLoginRemove && state->login_list) {
            int row = list_selected(state->login_list);
            if (row >= 0 &&
                row < static_cast<int>(state->logins.size())) {
                if (state->input.remove_login) state->input.remove_login(row);
                state->logins.erase(state->logins.begin() +
                                    static_cast<std::ptrdiff_t>(row));
                ListView_DeleteItem(state->login_list, row);
            }
            return 0;
        }
    }
    if (msg == WM_CLOSE) {
        state->result.accepted = false;
        state->result.values = state->input;
        DestroyWindow(hwnd);
        return 0;
    }
    if (msg == WM_DESTROY) {
        PostQuitMessage(0);
        return 0;
    }
    return DefWindowProcW(hwnd, msg, wparam, lparam);
}

inline bool ensure_options_class() {
    static bool registered = [] {
        WNDCLASSW klass{};
        klass.lpfnWndProc = options_proc;
        klass.hInstance = GetModuleHandleW(nullptr);
        klass.hCursor = LoadCursorW(nullptr, MAKEINTRESOURCEW(32512));
        klass.hbrBackground = reinterpret_cast<HBRUSH>(COLOR_WINDOW + 1);
        klass.lpszClassName = L"MyDMNativeOptionsDialog";
        if (RegisterClassW(&klass)) return true;
        return GetLastError() == ERROR_CLASS_ALREADY_EXISTS;
    }();
    return registered;
}

// --- Scheduler dialog -------------------------------------------------------

constexpr int kSchQueue = 6001;
constexpr int kSchEnabled = 6002;
constexpr int kSchOnce = 6003;
constexpr int kSchDaily = 6004;
constexpr int kSchStartAt = 6005;
constexpr int kSchStopEnabled = 6006;
constexpr int kSchStopAt = 6007;
constexpr int kSchTime = 6008;
constexpr int kSchStopTime = 6009;
constexpr int kSchDayBase = 6010;  // +0..6 Mon..Sun
constexpr int kSchStartup = 6017;
constexpr int kSchSync = 6018;  // now the "Periodic synchronization" radio
constexpr int kSchSyncInterval = 6019;
constexpr int kSchLimit = 6020;
constexpr int kSchRetries = 6021;
constexpr int kSchJobs = 6022;
constexpr int kSchUp = 6023;
constexpr int kSchDown = 6024;
constexpr int kSchRemoveJob = 6025;
constexpr int kSchSave = 6026;
constexpr int kSchCancel = 6027;
constexpr int kSchStatus = 6028;
constexpr int kSchQueueStatus = 6029;
constexpr int kSchTab = 6030;
constexpr int kSchNewQueue = 6031;
constexpr int kSchDeleteQueue = 6032;
constexpr int kSchStartNow = 6033;
constexpr int kSchStopBtn = 6034;
constexpr int kSchOnceTime = 6035;
constexpr int kSchDailyStopTime = 6036;
constexpr int kSchHint = 6043;
constexpr int kSchOnceStopTime = 6044;
constexpr UINT_PTR kSchRefreshTimer = 6045;
constexpr int kSchOpenFileCheck = 6046;
constexpr int kSchOpenFileEdit = 6047;
constexpr int kSchOpenFileBrowse = 6048;
constexpr int kSchExitCheck = 6049;
constexpr int kSchPowerCheck = 6050;
constexpr int kSchPowerCombo = 6051;
constexpr int kSchForceCheck = 6052;
constexpr int kSchStartDate = 6053;
constexpr int kSchHelp = 6054;
constexpr int kSchLimitRetries = 6055;

struct SchedulerDrag {
    std::set<std::int64_t> ids;
    SchedulerSection section = SchedulerSection::pinned;
    int target = -1;
    bool after = false;
};

struct SchedulerState {
    SchedulerDialogInput input;
    std::vector<SchedulerQueueData> working;
    SchedulerDialogResult result;
    size_t current = 0;
    bool loading = false;
    bool dirty = false;
    int tab_page = 0;
    std::vector<SchedulerJobRow> jobs;         // display order, this queue
    std::vector<std::int64_t> removed_ids;     // buffered until Apply
    std::set<std::string> buffered_jobs;       // queues with local file edits
    SchedulerDrag drag;
    bool confirming_removal = false;
    HWND queue_tree = nullptr, tab = nullptr, queue_caption = nullptr;
    HWND enabled = nullptr;
    HWND radio_once = nullptr, radio_daily = nullptr, radio_sync = nullptr;
    HWND start_at = nullptr, stop_enabled = nullptr, stop_at = nullptr;
    HWND start_date = nullptr;
    HWND time_edit = nullptr, stop_time_edit = nullptr;
    std::array<HWND, 7> day_checks{};
    HWND startup = nullptr, sync_interval = nullptr;
    HWND limit_edit = nullptr, retries_edit = nullptr;
    HWND limit_retries_check = nullptr;
    HWND jobs_list = nullptr, status_line = nullptr, queue_status = nullptr;
    HWND apply_button = nullptr, btn_start = nullptr, btn_stop = nullptr;
    HWND open_file_check = nullptr, open_file_edit = nullptr,
         open_file_browse = nullptr, exit_check = nullptr,
         power_check = nullptr, power_combo = nullptr, force_check = nullptr;
    HWND job_tooltip = nullptr;  // names the glyph buttons, see kSchUp/Down/Remove
    HIMAGELIST tree_images = nullptr;  // queue icons (open/closed folder)
    std::vector<HTREEITEM> tree_items;
    std::vector<std::vector<HWND>> pages;  // per-tab controls
    std::vector<HWND> once_controls, daily_controls, sync_controls,
        stop_controls;
};

inline void scheduler_set_status(SchedulerState* state,
                                 const std::string& text) {
    if (state->status_line)
        SetWindowTextW(state->status_line, to_wide(text).c_str());
}

inline std::vector<std::int64_t> scheduler_selected_ids(SchedulerState* state) {
    std::vector<std::int64_t> out;
    if (!state->jobs_list) return out;
    int row = ListView_GetNextItem(state->jobs_list, -1, LVNI_SELECTED);
    while (row >= 0) {
        if (row < static_cast<int>(state->jobs.size()))
            out.push_back(state->jobs[static_cast<size_t>(row)].id);
        row = ListView_GetNextItem(state->jobs_list, row, LVNI_SELECTED);
    }
    return out;
}

// Update cells in place. Only remap list state when row identities change;
// focus and the Shift-click anchor are independent of actual selection.
inline void scheduler_sync_jobs(SchedulerState* state,
                                const std::vector<SchedulerJobRow>& jobs,
                                bool reset = false) {
    HWND list = state->jobs_list;
    if (!list) {
        state->jobs = jobs;
        return;
    }
    const auto& old = state->jobs;
    bool remap = reset || !std::equal(old.begin(), old.end(), jobs.begin(), jobs.end(),
        [](const auto& a, const auto& b) { return a.id == b.id; });
    std::set<std::int64_t> selected;
    auto old_id = [&](int index) -> std::optional<std::int64_t> {
        if (reset || index < 0 || static_cast<size_t>(index) >= old.size())
            return std::nullopt;
        return old[index].id;
    };
    const int top = reset ? 0 : ListView_GetTopIndex(list);
    const int left = reset ? 0 : GetScrollPos(list, SB_HORZ);
    const auto focus = old_id(ListView_GetNextItem(list, -1, LVNI_FOCUSED));
    const auto anchor = old_id(ListView_GetSelectionMark(list));
    const bool freeze = remap && IsWindowVisible(list);
    if (freeze) SendMessageW(list, WM_SETREDRAW, FALSE, 0);
    if (remap) {
        if (!reset) {
            auto ids = scheduler_selected_ids(state);
            selected.insert(ids.begin(), ids.end());
        }
        ListView_SetItemState(list, -1, 0, LVIS_SELECTED | LVIS_FOCUSED);
        ListView_SetSelectionMark(list, -1);
        for (int count = ListView_GetItemCount(list);
             count > static_cast<int>(jobs.size()); --count)
            ListView_DeleteItem(list, count - 1);
    }
    for (size_t i = 0; i < jobs.size(); ++i) {
        int index = static_cast<int>(i);
        const auto& job = jobs[i];
        if (i >= old.size()) {
            // The main column is the file name (screenshot order).
            auto filename = to_wide(job.filename);
            LVITEMW item{};
            item.mask = LVIF_TEXT;
            item.iItem = index;
            item.pszText = filename.data();
            SendMessageW(list, LVM_INSERTITEMW, 0, reinterpret_cast<LPARAM>(&item));
        } else if (job.filename != old[i].filename) {
            list_set_sub(list, index, 0, job.filename);
        }
        if (i >= old.size() || job.size_display != old[i].size_display)
            list_set_sub(list, index, 1, job.size_display);
        if (i >= old.size() || job.status != old[i].status)
            list_set_sub(list, index, 2, job.status);
        if (i >= old.size() || job.time_left != old[i].time_left)
            list_set_sub(list, index, 3, job.time_left);
        if (!remap) continue;
        UINT flags = selected.count(job.id) ? LVIS_SELECTED : 0;
        if (focus == job.id) flags |= LVIS_FOCUSED;
        if (flags) {
            ListView_SetItemState(list, index, flags, LVIS_SELECTED | LVIS_FOCUSED);
        }
        if (anchor == job.id) ListView_SetSelectionMark(list, index);
    }
    state->jobs = jobs;
    if (freeze) SendMessageW(list, WM_SETREDRAW, TRUE, 0);
    if (remap && !jobs.empty()) {
        RECT bounds{};
        if (ListView_GetItemRect(list, 0, &bounds, LVIR_BOUNDS))
            ListView_Scroll(list, left - GetScrollPos(list, SB_HORZ),
                (top - ListView_GetTopIndex(list)) * (bounds.bottom - bounds.top));
    }
    if (freeze) InvalidateRect(list, nullptr, FALSE);
}

// Exact Python quirk (dialogs.py _update_apply_state, 1218-1221): Apply is
// enabled only when the stripped Files-at-once TEXT differs from the stored
// limit rendered as text ("01" != "1", "" != "1"), not when the numbers are
// equal. Other edits mark dirty but do not by themselves enable Apply.
inline void scheduler_update_apply_state(SchedulerState* state) {
    if (!state->apply_button) return;
    if (state->working.empty() || state->current >= state->working.size()) {
        EnableWindow(state->apply_button, FALSE);
        return;
    }
    const std::string typed = trim_text(edit_text(state->limit_edit));
    const std::string stored =
        std::to_string(state->working[state->current].limit);
    EnableWindow(state->apply_button, typed != stored ? TRUE : FALSE);
}

inline void scheduler_mark_dirty(SchedulerState* state) {
    if (state->loading) return;
    state->dirty = true;
    scheduler_update_apply_state(state);
}

inline void scheduler_update_run_buttons(SchedulerState* state) {
    // Buttons follow the CURRENT queue's running flag; with no queue both
    // actions are unavailable instead of staying enabled forever.
    const bool has_queue = !state->working.empty() &&
                           state->current < state->working.size();
    const bool running = has_queue && state->working[state->current].running;
    if (state->btn_start) EnableWindow(state->btn_start, running ? FALSE : TRUE);
    if (state->btn_stop) EnableWindow(state->btn_stop, running ? TRUE : FALSE);
}

inline void scheduler_sync_queue_status(SchedulerState* state) {
    if (!state->queue_status || state->working.empty() ||
        state->current >= state->working.size())
        return;
    std::string text = scheduler_status_text(state->working[state->current]);
    if (edit_text(state->queue_status) != text)
        SetWindowTextW(state->queue_status, to_wide(text).c_str());
}

// "Force processes to terminate" is a child of "Turn off computer": both it
// and the power combo are enabled only while that box is checked.
inline void scheduler_sync_completion_controls(SchedulerState* state) {
    const bool power = state->power_check &&
        SendMessageW(state->power_check, BM_GETCHECK, 0, 0) == BST_CHECKED;
    if (state->power_combo)
        EnableWindow(state->power_combo, power ? TRUE : FALSE);
    if (state->force_check)
        EnableWindow(state->force_check, power ? TRUE : FALSE);
}

inline void scheduler_update_label(SchedulerState* state, size_t index) {
    if (!state->queue_tree || index >= state->tree_items.size()) return;
    const auto& queue = state->working[index];
    auto label = to_wide(scheduler_queue_label(queue.name, queue.jobs.size(),
                                                queue.running, true));
    TVITEMW item{};
    item.mask = TVIF_TEXT;
    item.hItem = state->tree_items[index];
    item.pszText = label.data();
    SendMessageW(state->queue_tree, TVM_SETITEMW, 0, reinterpret_cast<LPARAM>(&item));
}

// Like _refresh_status: keep the editor and tree handles intact, including
// partially typed values and the selection in the queue sidebar.
inline void scheduler_refresh_status(SchedulerState* state) {
    if (!state->input.refresh_queues || state->loading || state->confirming_removal)
        return;
    auto snapshot = state->input.refresh_queues();
    for (size_t i = 0; i < state->working.size(); ++i) {
        auto& queue = state->working[i];
        auto fresh = std::find_if(snapshot.begin(), snapshot.end(),
            [&](const auto& q) { return q.name == queue.name; });
        if (fresh == snapshot.end()) continue;
        bool running_changed = queue.running != fresh->running;
        bool update_jobs = !state->buffered_jobs.count(queue.name);
        bool label_changed = running_changed ||
            (update_jobs && queue.jobs.size() != fresh->jobs.size());
        queue.running = fresh->running;
        queue.limit = fresh->limit;
        queue.schedule.enabled = fresh->schedule.enabled;
        if (update_jobs) queue.jobs = std::move(fresh->jobs);
        if (label_changed) scheduler_update_label(state, i);
        if (i != state->current) continue;
        scheduler_sync_queue_status(state);
        scheduler_update_run_buttons(state);
        if (state->drag.ids.empty()) scheduler_sync_jobs(state, queue.jobs);
    }
}

inline void scheduler_rebuild_tree(SchedulerState* state) {
    if (!state->queue_tree) return;
    bool was_loading = state->loading;
    state->loading = true;
    TreeView_DeleteAllItems(state->queue_tree);
    state->tree_items.clear();
    for (size_t i = 0; i < state->working.size(); ++i) {
        const SchedulerQueueData& queue = state->working[i];
        std::string text = scheduler_queue_label(queue.name, queue.jobs.size(),
                                                  queue.running, true);
        std::wstring wide = to_wide(text);
        TVINSERTSTRUCTW item{};
        item.hParent = TVI_ROOT;
        item.hInsertAfter = TVI_LAST;
        item.item.mask = TVIF_TEXT | TVIF_PARAM;
        if (state->tree_images) {
            const int image = queue.name == "Default" ? 0 : 1;
            item.item.mask |= TVIF_IMAGE | TVIF_SELECTEDIMAGE;
            item.item.iImage = image;
            item.item.iSelectedImage = image;
        }
        item.item.pszText = wide.data();
        item.item.lParam = static_cast<LPARAM>(i);
        HTREEITEM handle = reinterpret_cast<HTREEITEM>(SendMessageW(
            state->queue_tree, TVM_INSERTITEMW, 0,
            reinterpret_cast<LPARAM>(&item)));
        state->tree_items.push_back(handle);
    }
    if (state->current < state->tree_items.size() &&
        state->tree_items[state->current])
        TreeView_SelectItem(state->queue_tree,
                            state->tree_items[state->current]);
    state->loading = was_loading;
}

inline HWND add_spin(HWND parent, const std::string& text, int x, int y,
                     int width, int height, int id, HFONT font, int low,
                     int high, HWND* updown_out) {
    constexpr int arrows = 16;
    HWND edit = add_edit(parent, text, ES_AUTOHSCROLL, x, y, width - arrows,
                         height, id, font);
    HWND updown = nullptr;
    if (edit) {
        updown = CreateWindowExW(
            0, L"msctls_updown32", L"", WS_CHILD | WS_VISIBLE |
                UDS_SETBUDDYINT | UDS_ARROWKEYS | UDS_NOTHOUSANDS,
            px_for(parent, x + width - arrows), px_for(parent, y), px_for(parent, arrows),
            px_for(parent, height), parent, menu_id(0),
            GetModuleHandleW(nullptr), nullptr);
        if (updown) {
            SendMessageW(updown, UDM_SETRANGE32, static_cast<WPARAM>(low),
                         static_cast<LPARAM>(high));
            SendMessageW(updown, UDM_SETBUDDY,
                         reinterpret_cast<WPARAM>(edit), 0);
            if (font)
                SendMessageW(updown, WM_SETFONT, reinterpret_cast<WPARAM>(font),
                             TRUE);
        }
    }
    if (updown_out) *updown_out = updown;
    return edit;
}

inline void scheduler_sync_mode(SchedulerState* state) {
    const bool sync = check_state(state->radio_sync);
    const bool daily = check_state(state->radio_daily);
    const bool page_visible = state->tab_page == 0;
    for (HWND control : state->once_controls)
        if (control)
            ShowWindow(control,
                       (!sync && !daily && page_visible) ? SW_SHOW : SW_HIDE);
    for (HWND control : state->daily_controls)
        if (control)
            ShowWindow(control,
                       (!sync && daily && page_visible) ? SW_SHOW : SW_HIDE);
    for (HWND control : state->sync_controls)
        if (control)
            ShowWindow(control, (sync && page_visible) ? SW_SHOW : SW_HIDE);
    bool stop_on = check_state(state->stop_enabled);
    if (state->stop_enabled)
        ShowWindow(state->stop_enabled,
                   (!sync && page_visible) ? SW_SHOW : SW_HIDE);
    for (HWND control : state->stop_controls)
        if (control) EnableWindow(control, stop_on ? TRUE : FALSE);
}

inline void scheduler_show_page(SchedulerState* state, int page) {
    if (page < 0 || page > 1) page = 0;
    state->tab_page = page;
    for (size_t i = 0; i < state->pages.size(); ++i)
        for (HWND control : state->pages[i])
            if (control && IsWindow(control))
                ShowWindow(control,
                           static_cast<int>(i) == page ? SW_SHOW : SW_HIDE);
    if (page == 0) scheduler_sync_mode(state);
}

// "DD Month YYYY" (month name, case-insensitive) or "YYYY-MM-DD"; the once
// start date field accepts both so stored epochs can be shown IDM-style.
inline bool parse_scheduler_date(const std::string& raw, int& year, int& month,
                                 int& day) {
    static const char* months[] = {"January", "February", "March", "April",
        "May", "June", "July", "August", "September", "October", "November",
        "December"};
    const std::string text = trim_text(raw);
    int y = 0, m = 0, d = 0;
    if (std::sscanf(text.c_str(), "%d-%d-%d", &y, &m, &d) == 3) {
        if (m < 1 || m > 12 || d < 1 || d > 31) return false;
        year = y; month = m; day = d;
        return true;
    }
    char name[32]{};
    if (std::sscanf(text.c_str(), "%d %31s %d", &d, name, &y) != 3)
        return false;
    const std::string folded = ui_parity::lower_ascii(name);
    for (int i = 0; i < 12; ++i)
        if (folded == ui_parity::lower_ascii(months[i])) { m = i + 1; break; }
    if (m == 0 || d < 1 || d > 31) return false;
    year = y; month = m; day = d;
    return true;
}
inline std::string format_scheduler_date(int year, int month, int day) {
    static const char* months[] = {"January", "February", "March", "April",
        "May", "June", "July", "August", "September", "October", "November",
        "December"};
    char buffer[48];
    std::snprintf(buffer, sizeof(buffer), "%02d %s %04d", day,
                  months[(month < 1 || month > 12 ? 1 : month) - 1], year);
    return buffer;
}

inline void scheduler_load_queue(SchedulerState* state, size_t index) {
    if (state->working.empty()) return;
    scheduler_set_status(state, "");
    if (index >= state->working.size()) index = 0;
    state->loading = true;
    state->current = index;
    const SchedulerQueueData& data = state->working[index];
    state->removed_ids.clear();
    auto set_check = [](HWND control, bool on) {
        if (control)
            SendMessageW(control, BM_SETCHECK, on ? BST_CHECKED : BST_UNCHECKED,
                         0);
    };
    auto set_text = [](HWND control, const std::string& text) {
        if (control) SetWindowTextW(control, to_wide(text).c_str());
    };
    auto epoch_for = [](std::int64_t epoch, const std::string& text,
                        std::int64_t fallback) {
        if (epoch > 0) return epoch;
        std::int64_t parsed = 0;
        if (parse_datetime_text(text, parsed)) return parsed;
        return fallback;
    };
    std::int64_t now = static_cast<std::int64_t>(std::time(nullptr));
    std::int64_t start_epoch = epoch_for(data.schedule.start_at,
                                         data.start_at_text, now + 600);
    int sy = 0, smo = 0, sd = 0, sh = 0, smin = 0;
    scheduler_parts_from_epoch(start_epoch, sy, smo, sd, sh, smin);
    std::int64_t stop_epoch = start_epoch;
    if (data.schedule.stop_at)
        stop_epoch = epoch_for(*data.schedule.stop_at, data.stop_at_text,
                               start_epoch);
    else if (data.stop_enabled)
        stop_epoch = epoch_for(0, data.stop_at_text, start_epoch);
    int ey = 0, emo = 0, ed = 0, eh = 0, emin = 0;
    scheduler_parts_from_epoch(stop_epoch, ey, emo, ed, eh, emin);
    set_check(state->enabled, data.schedule.enabled);
    set_check(state->radio_daily, data.schedule.daily);
    set_check(state->radio_sync, data.sync_enabled);
    set_check(state->radio_once, !data.schedule.daily && !data.sync_enabled);
    set_text(state->start_at, format_hhmm(sh * 60 + smin));
    set_text(state->start_date, format_scheduler_date(sy, smo, sd));
    set_check(state->stop_enabled, data.schedule.daily
        ? !data.schedule.stop_time.empty() : data.stop_enabled);
    set_text(state->stop_at, data.schedule.stop_at || data.stop_enabled
        ? format_hhmm(eh * 60 + emin) : std::string());
    set_text(state->time_edit, data.schedule.time.empty()
        ? std::string("00:00") : data.schedule.time);
    set_text(state->stop_time_edit, data.schedule.stop_time);
    for (int i = 0; i < 7; ++i)
        set_check(state->day_checks[static_cast<size_t>(i)],
                  data.schedule.days[static_cast<size_t>(i)]);
    set_check(state->startup, data.start_on_startup);
    set_text(state->sync_interval, std::to_string(data.sync_interval));
    set_check(state->open_file_check, !data.open_file_when_done.empty());
    set_text(state->open_file_edit, data.open_file_when_done);
    set_check(state->exit_check, data.exit_when_done);
    auto power = completion_actions::power_action_from_name(
        to_wide(data.power_when_done));
    set_check(state->power_check,
              power != completion_actions::PowerAction::none);
    if (state->power_combo) {
        int chosen = 0;
        const int count = int(SendMessageW(state->power_combo, CB_GETCOUNT, 0, 0));
        for (int i = 0; i < count; ++i)
            if (SendMessageW(state->power_combo, CB_GETITEMDATA, i, 0) ==
                static_cast<LPARAM>(power)) {
                chosen = i;
                break;
            }
        SendMessageW(state->power_combo, CB_SETCURSEL, chosen, 0);
    }
    set_check(state->force_check, data.force_terminate);
    scheduler_sync_completion_controls(state);
    set_text(state->limit_edit, std::to_string(data.limit));
    set_text(state->retries_edit, std::to_string(data.retries));
    set_check(state->limit_retries_check, data.limit_retries);
    if (state->retries_edit)
        EnableWindow(state->retries_edit, data.limit_retries ? TRUE : FALSE);
    if (state->queue_tree && index < state->tree_items.size() &&
        state->tree_items[index])
        TreeView_SelectItem(state->queue_tree, state->tree_items[index]);
    scheduler_sync_jobs(state, data.jobs, true);
    if (state->queue_caption)
        SetWindowTextW(state->queue_caption,
            to_wide(scheduler_queue_label(data.name, 0, false, true)).c_str());
    scheduler_sync_queue_status(state);
    scheduler_update_run_buttons(state);
    scheduler_sync_mode(state);
    state->dirty = false;
    state->loading = false;
    scheduler_update_apply_state(state);
}

inline bool scheduler_collect_current(SchedulerState* state,
                                      SchedulerQueueData& out,
                                      std::string& error) {
    error.clear();
    if (state->working.empty() || state->current >= state->working.size()) {
        error = "No queue is selected.";
        return false;
    }
    out = state->working[state->current];
    ScheduleInput schedule = out.schedule;
    schedule.enabled = check_state(state->enabled);
    schedule.daily = check_state(state->radio_daily);
    out.start_on_startup = check_state(state->startup);
    out.sync_enabled = check_state(state->radio_sync);
    std::int64_t interval = 3600;
    if (!parse_int_text(edit_text(state->sync_interval), interval)) {
        interval = 3600;  // dialogs.py:1242-1245 default
    }
    out.sync_interval = static_cast<int>(std::clamp<std::int64_t>(interval, 60, INT_MAX));
    // Completion actions: an enabled open-file box requires a path; power
    // choices that the OS cannot do map to none (same rule as the progress
    // window's progress_completion_options).
    out.open_file_when_done =
        SendMessageW(state->open_file_check, BM_GETCHECK, 0, 0) == BST_CHECKED
            ? trim_text(edit_text(state->open_file_edit)) : std::string();
    if (SendMessageW(state->open_file_check, BM_GETCHECK, 0, 0) ==
            BST_CHECKED && out.open_file_when_done.empty()) {
        error = "Choose a file to open when the queue finishes.";
        return false;
    }
    out.exit_when_done =
        SendMessageW(state->exit_check, BM_GETCHECK, 0, 0) == BST_CHECKED;
    out.force_terminate =
        SendMessageW(state->power_check, BM_GETCHECK, 0, 0) == BST_CHECKED &&
        SendMessageW(state->force_check, BM_GETCHECK, 0, 0) == BST_CHECKED;
    out.power_when_done.clear();
    if (SendMessageW(state->power_check, BM_GETCHECK, 0, 0) == BST_CHECKED &&
        state->power_combo) {
        int index = int(SendMessageW(state->power_combo, CB_GETCURSEL, 0, 0));
        if (index >= 0) {
            auto action = static_cast<completion_actions::PowerAction>(
                SendMessageW(state->power_combo, CB_GETITEMDATA, index, 0));
            if ((action == completion_actions::PowerAction::sleep &&
                 !state->input.sleep_available) ||
                (action == completion_actions::PowerAction::hibernate &&
                 !state->input.hibernate_available))
                action = completion_actions::PowerAction::none;
            out.power_when_done =
                to_utf8(completion_actions::power_action_name(action));
        }
    }
    std::int64_t retries = 0;
    if (!parse_int_text(edit_text(state->retries_edit), retries))
        retries = 0;  // dialogs.py:1246-1249 default
    out.retries = static_cast<int>(
        retries < 0 ? 0 : retries > kMaxQueueRetries ? kMaxQueueRetries
                                                      : retries);
    out.limit_retries = check_state(state->limit_retries_check);
    std::int64_t limit = 0;
    if (!parse_int_text(edit_text(state->limit_edit), limit)) {
        error = "The simultaneous-file limit must be a number.";
        return false;
    }
    out.limit = static_cast<int>(limit < 1 ? 1 : limit > 16 ? 16 : limit);
    if (!schedule.daily) {
        int year = 0, month = 0, day = 0;
        int minutes = 0;
        const bool date_ok = parse_scheduler_date(
            edit_text(state->start_date), year, month, day);
        bool ok = date_ok &&
                  parse_hhmm(edit_text(state->start_at), minutes) &&
                  scheduler_epoch_from_parts(year, month, day, minutes / 60,
                                             minutes % 60,
                                             schedule.start_at);
        if (!ok && schedule.enabled) {
            error = date_ok ? "Enter a valid start date and time."
                            : "Enter a valid start date (DD Month YYYY).";
            return false;
        }
        bool stop_on = check_state(state->stop_enabled);
        out.stop_enabled = stop_on;
        if (stop_on) {
            int sminutes = 0;
            std::int64_t stop_epoch = 0;
            // Same day as the start: the dialog only offers a stop TIME.
            bool stop_ok =
                parse_hhmm(edit_text(state->stop_at), sminutes) &&
                scheduler_epoch_from_parts(year, month, day, sminutes / 60,
                                           sminutes % 60, stop_epoch);
            if (stop_ok) {
                schedule.stop_at = stop_epoch;
            } else if (schedule.enabled) {
                error = "Enter a valid stop time.";
                return false;
            } else {
                schedule.stop_at.reset();
            }
        } else {
            schedule.stop_at.reset();
        }
    } else {
        schedule.time = edit_text(state->time_edit);
        schedule.stop_time = edit_text(state->stop_time_edit);
        for (int i = 0; i < 7; ++i)
            schedule.days[static_cast<size_t>(i)] =
                check_state(state->day_checks[static_cast<size_t>(i)]);
        out.stop_enabled = false;
    }
    out.schedule = schedule;
    out.start_at_text =
        (!schedule.daily && schedule.start_at > 0)
            ? format_datetime_text(schedule.start_at)
            : std::string();
    out.stop_at_text = (out.stop_enabled && schedule.stop_at)
        ? format_datetime_text(*schedule.stop_at)
        : std::string();
    out.jobs = state->jobs;
    std::string json, json_error;
    if (!build_schedule_json(schedule, json, json_error)) {
        error = json_error;
        return false;
    }
    return true;
}

inline bool scheduler_apply_current(SchedulerState* state) {
    if (state->working.empty() || state->current >= state->working.size())
        return false;
    SchedulerQueueData collected;
    std::string error;
    if (!scheduler_collect_current(state, collected, error)) {
        scheduler_set_status(state, error);
        return false;
    }
    std::string json;
    if (!build_schedule_json(collected.schedule, json, error)) {
        scheduler_set_status(state, error);
        return false;
    }
    SchedulerQueueApply apply;
    apply.name = collected.name;
    apply.schedule = collected.schedule;
    apply.schedule_json = json;
    apply.limit = collected.limit;
    apply.retries = collected.retries;
    apply.limit_retries = collected.limit_retries;
    apply.start_on_startup = collected.start_on_startup;
    apply.sync_enabled = collected.sync_enabled;
    apply.sync_interval = collected.sync_interval;
    apply.exit_when_done = collected.exit_when_done;
    apply.power_when_done = collected.power_when_done;
    apply.force_terminate = collected.force_terminate;
    apply.open_file_when_done = collected.open_file_when_done;
    for (const SchedulerJobRow& job : state->jobs)
        apply.ordered_job_ids.push_back(job.id);
    apply.reorder_job_ids = reorderable_job_ids(state->jobs);
    apply.remove_from_queue_ids = state->removed_ids;
    if (state->input.apply_queue) {
        if (!state->input.apply_queue(collected)) {
            scheduler_set_status(state, "The queue limit could not be saved.");
            return false;
        }
    }
    if (!state->input.apply_queue || state->buffered_jobs.count(apply.name)) {
        bool replaced = false;
        for (SchedulerQueueApply& entry : state->result.queue_applies) {
            if (entry.name == apply.name) {
                apply.remove_from_queue_ids.insert(apply.remove_from_queue_ids.begin(),
                    entry.remove_from_queue_ids.begin(), entry.remove_from_queue_ids.end());
                entry = apply;
                replaced = true;
                break;
            }
        }
        if (!replaced) state->result.queue_applies.push_back(apply);
    }
    state->working[state->current] = collected;
    state->removed_ids.clear();
    scheduler_set_status(state, "");
    state->loading = true;
    auto normalize = [](HWND edit, int value) {
        std::wstring text = std::to_wstring(value);
        if (edit && edit_wide(edit) != text) SetWindowTextW(edit, text.c_str());
    };
    normalize(state->limit_edit, collected.limit);
    normalize(state->retries_edit, collected.retries);
    normalize(state->sync_interval, collected.sync_interval);
    state->loading = false;
    state->dirty = false;
    SchedulerDialogResult& result = state->result;
    result.changed = true;
    result.queue_name = apply.name;
    result.schedule = apply.schedule;
    result.schedule_json = json;
    result.limit = apply.limit;
    result.retries = apply.retries;
    result.limit_retries = apply.limit_retries;
    result.start_on_startup = apply.start_on_startup;
    result.sync_enabled = apply.sync_enabled;
    result.sync_interval = apply.sync_interval;
    result.exit_when_done = apply.exit_when_done;
    result.power_when_done = apply.power_when_done;
    result.force_terminate = apply.force_terminate;
    result.open_file_when_done = apply.open_file_when_done;
    result.ordered_job_ids = apply.ordered_job_ids;
    result.reorder_job_ids = apply.reorder_job_ids;
    result.remove_from_queue_ids = apply.remove_from_queue_ids;
    scheduler_update_label(state, state->current);
    scheduler_sync_queue_status(state);
    scheduler_update_run_buttons(state);
    scheduler_update_apply_state(state);
    return true;
}

inline void scheduler_set_running(SchedulerState* state, bool running) {
    if (state->working.empty() || state->current >= state->working.size())
        return;
    std::string name = state->working[state->current].name;
    if (running) {
        if (state->input.start_queue && !state->input.start_queue(name)) {
            scheduler_set_status(state, "The queue could not be started.");
            return;
        }
        if (!state->input.start_queue) {
            auto& opposite = state->result.stop_requests;
            opposite.erase(std::remove(opposite.begin(), opposite.end(), name),
                           opposite.end());
            if (std::find(state->result.start_requests.begin(),
                          state->result.start_requests.end(), name) ==
                state->result.start_requests.end())
                state->result.start_requests.push_back(name);
        }
    } else {
        if (state->input.stop_queue && !state->input.stop_queue(name)) {
            scheduler_set_status(state, "The queue could not be stopped.");
            return;
        }
        if (!state->input.stop_queue) {
            auto& opposite = state->result.start_requests;
            opposite.erase(std::remove(opposite.begin(), opposite.end(), name),
                           opposite.end());
            if (std::find(state->result.stop_requests.begin(),
                          state->result.stop_requests.end(), name) ==
                state->result.stop_requests.end())
                state->result.stop_requests.push_back(name);
        }
    }
    state->working[state->current].running = running;
    state->result.changed = true;
    scheduler_update_label(state, state->current);
    scheduler_sync_queue_status(state);
    scheduler_update_run_buttons(state);
    scheduler_refresh_status(state);
}

inline void scheduler_new_queue(SchedulerState* state) {
    if (state->dirty && !scheduler_apply_current(state)) return;
    if (!state->input.prompt_text) return;
    std::wstring entered;
    if (!state->input.prompt_text("Enter queue name:", "New queue", entered))
        return;
    std::string name = trim_text(to_utf8(entered));
    if (name.empty()) return;
    if (scheduler_queue_name_taken(state->working, name)) {
        // Python's store.create_queue returns the EXISTING row for a duplicate
        // name (core/state.py:351-354), so _new (dialogs.py:1167-1178) never
        // reaches its "The queue could not be created." error in that case.
        // The native dialog keeps the guard so a callback that also dedupes
        // cannot append a second local row, and reports Python's creation
        // failure text rather than inventing a new message.
        scheduler_set_status(state, "The queue could not be created.");
        return;
    }
    if (state->input.create_queue &&
        !state->input.create_queue(name, 1, 10)) {
        scheduler_set_status(state, "The queue could not be created.");
        return;
    }
    SchedulerQueueData entry;
    entry.name = name;
    entry.running = false;
    entry.limit = 1;
    entry.retries = 10;
    entry.schedule.start_at =
        static_cast<std::int64_t>(std::time(nullptr)) + 600;
    entry.schedule.time = "00:00";
    state->working.push_back(entry);
    if (!state->input.create_queue)
        state->result.added_queues.push_back(entry);
    state->result.changed = true;
    size_t index = state->working.size() - 1;
    scheduler_rebuild_tree(state);
    scheduler_load_queue(state, index);
}

inline void scheduler_delete_queue(SchedulerState* state) {
    if (state->working.empty() || state->current >= state->working.size())
        return;
    std::string name = state->working[state->current].name;
    if (name == "Default") {
        scheduler_set_status(state,
                             "The Main download queue cannot be deleted.");
        return;
    }
    if (!state->input.confirm_delete) return;
    int choice = state->input.confirm_delete(name);
    if (choice < 0) return;
    bool move_to_default = choice == 1;
    if (state->input.delete_queue) {
        if (!state->input.delete_queue(name, move_to_default)) {
            scheduler_set_status(state, "The queue could not be deleted.");
            return;
        }
    } else {
        state->result.removed_queues.push_back(RemovedQueue{name, move_to_default});
    }
    state->result.queue_applies.erase(
        std::remove_if(state->result.queue_applies.begin(),
                       state->result.queue_applies.end(),
                       [&](const SchedulerQueueApply& entry) {
                           return entry.name == name;
                       }),
        state->result.queue_applies.end());
    state->result.added_queues.erase(
        std::remove_if(state->result.added_queues.begin(),
                       state->result.added_queues.end(),
                       [&](const SchedulerQueueData& entry) {
                           return entry.name == name;
                       }),
        state->result.added_queues.end());
    state->working.erase(state->working.begin() +
                         static_cast<std::ptrdiff_t>(state->current));
    state->buffered_jobs.erase(name);
    state->result.changed = true;
    if (state->working.empty()) {
        state->removed_ids.clear();
        state->dirty = false;
        scheduler_rebuild_tree(state);
        scheduler_sync_jobs(state, {}, true);
        return;
    }
    size_t index = 0;
    for (size_t i = 0; i < state->working.size(); ++i)
        if (state->working[i].name == "Default") index = i;
    scheduler_rebuild_tree(state);
    scheduler_load_queue(state, index);
}

inline void scheduler_save_jobs(SchedulerState* state,
                               std::vector<SchedulerJobRow> jobs,
                               const std::vector<std::int64_t>& removed = {}) {
    if (state->current >= state->working.size()) return;
    auto& queue = state->working[state->current];
    auto& save = removed.empty() ? state->input.reorder_jobs : state->input.remove_jobs;
    if (removed.empty() && std::equal(jobs.begin(), jobs.end(),
            state->jobs.begin(), state->jobs.end(),
            [](const auto& a, const auto& b) { return a.id == b.id; }))
        return;
    if (save) {
        if (!save(queue.name, removed.empty() ? reorderable_job_ids(jobs) : removed)) {
            scheduler_set_status(state, removed.empty()
                ? "The new order could not be saved."
                : "The files could not be removed from the queue.");
            scheduler_refresh_status(state);
            return;
        }
        state->result.changed = true;
    } else {
        state->buffered_jobs.insert(queue.name);
        state->removed_ids.insert(state->removed_ids.end(), removed.begin(), removed.end());
        scheduler_mark_dirty(state);
    }
    queue.jobs = std::move(jobs);
    scheduler_sync_jobs(state, queue.jobs);
    if (!removed.empty()) scheduler_update_label(state, state->current);
    scheduler_set_status(state, "");
    if (save) scheduler_refresh_status(state);
}

inline void scheduler_remove_selected(SchedulerState* state) {
    if (state->confirming_removal || state->current >= state->working.size()) return;
    auto ids = scheduler_selected_ids(state);
    if (ids.empty()) return;
    auto jobs = state->jobs;
    std::set<std::int64_t> selected(ids.begin(), ids.end());
    ids.clear();
    jobs.erase(std::remove_if(jobs.begin(), jobs.end(), [&](const auto& job) {
        if (!selected.count(job.id) || scheduler_section(job) == SchedulerSection::pinned)
            return false;
        ids.push_back(job.id);
        return true;
    }), jobs.end());
    if (ids.empty()) return;
    if (!state->input.confirm_remove_jobs) return;
    state->confirming_removal = true;
    bool confirmed = state->input.confirm_remove_jobs(static_cast<int>(ids.size()));
    state->confirming_removal = false;
    if (!confirmed) return;
    scheduler_save_jobs(state, std::move(jobs), ids);
}

inline void scheduler_begin_drag(HWND hwnd, SchedulerState* state, int index) {
    if (index < 0 || static_cast<size_t>(index) >= state->jobs.size() ||
        !state->drag.ids.empty()) return;
    const auto& source = state->jobs[index];
    SchedulerDrag drag;
    drag.section = scheduler_section(source);
    if (drag.section == SchedulerSection::pinned) return;
    auto ids = scheduler_selected_ids(state);
    drag.ids.insert(ids.begin(), ids.end());
    if (!drag.ids.count(source.id)) drag.ids = {source.id};
    for (const auto& job : state->jobs)
        if (drag.ids.count(job.id) && scheduler_section(job) != drag.section)
            return;
    SetCapture(hwnd);
    if (GetCapture() == hwnd) state->drag = std::move(drag);
}

inline void scheduler_drag_motion(HWND hwnd, SchedulerState* state, LPARAM pos) {
    auto& drag = state->drag;
    HWND list = state->jobs_list;
    LVHITTESTINFO hit{};
    hit.pt = {static_cast<short>(LOWORD(pos)), static_cast<short>(HIWORD(pos))};
    MapWindowPoints(hwnd, list, &hit.pt, 1);
    int index = ListView_SubItemHitTest(list, &hit);
    RECT bounds{}, client{};
    GetClientRect(list, &client);
    if (index < 0 || static_cast<size_t>(index) >= state->jobs.size() ||
        !PtInRect(&client, hit.pt) || drag.ids.count(state->jobs[index].id) ||
        scheduler_section(state->jobs[index]) != drag.section ||
        !ListView_GetItemRect(list, index, &bounds, LVIR_BOUNDS))
        index = -1;
    bool after = index >= 0 && hit.pt.y >= (bounds.top + bounds.bottom) / 2;
    if (index == drag.target && after == drag.after) return;
    if (drag.target >= 0) {
        ListView_SetItemState(list, drag.target, 0, LVIS_DROPHILITED);
    }
    drag.target = index;
    drag.after = after;
    if (index >= 0) {
        ListView_SetItemState(list, index, LVIS_DROPHILITED, LVIS_DROPHILITED);
        scheduler_set_status(state, std::string(after ? "Move after " : "Move before ") +
                                    state->jobs[index].filename);
    } else {
        scheduler_set_status(state, "");
    }
}

inline void scheduler_end_drag(HWND hwnd, SchedulerState* state, bool drop = false) {
    if (state->drag.ids.empty()) return;
    auto drag = std::exchange(state->drag, SchedulerDrag{});
    if (drag.target >= 0) {
        ListView_SetItemState(state->jobs_list, drag.target, 0, LVIS_DROPHILITED);
        scheduler_set_status(state, "");
    }
    if (GetCapture() == hwnd) ReleaseCapture();
    if (state->current >= state->working.size()) return;
    // The timer may have seen a completion, reassignment or status change
    // during capture. Resolve the target by id in the latest queue snapshot.
    auto& latest = state->working[state->current].jobs;
    std::vector<SchedulerJobRow> moved;
    if (drop && drag.target >= 0 && static_cast<size_t>(drag.target) < state->jobs.size() &&
        scheduler_drop_order(latest, drag.ids, state->jobs[drag.target].id,
                             drag.after, moved)) {
        scheduler_sync_jobs(state, latest);
        scheduler_save_jobs(state, std::move(moved));
    } else {
        scheduler_sync_jobs(state, latest);
    }
}

// Python's Files-tab actions are compact glyphs (dialogs.py:836-844:
// "\u2191" Up, "\u2193" Down, "\u2715" Remove, each width 3). The native
// dialog keeps those captions and adds a tooltip per button so the action
// stays discoverable/announced instead of being an unlabelled arrow.
inline HWND scheduler_create_tooltip(HWND owner) {
    HWND tip = CreateWindowExW(
        WS_EX_TOPMOST, TOOLTIPS_CLASSW, nullptr,
        WS_POPUP | TTS_ALWAYSTIP | TTS_NOPREFIX, CW_USEDEFAULT,
        CW_USEDEFAULT, CW_USEDEFAULT, CW_USEDEFAULT, owner, nullptr,
        GetModuleHandleW(nullptr), nullptr);
    if (tip)
        SetWindowPos(tip, HWND_TOPMOST, 0, 0, 0, 0,
                     SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE);
    return tip;
}

inline void scheduler_add_tooltip(HWND tip, HWND owner, HWND tool,
                                  const wchar_t* text) {
    if (!tip || !owner || !tool) return;
    TOOLINFOW info{};
    info.cbSize = sizeof(TOOLINFOW);
    info.uFlags = TTF_IDISHWND | TTF_SUBCLASS;
    info.hwnd = owner;
    info.uId = reinterpret_cast<UINT_PTR>(tool);
    info.lpszText = const_cast<LPWSTR>(text);
    SendMessageW(tip, TTM_ADDTOOLW, 0, reinterpret_cast<LPARAM>(&info));
}

inline LRESULT CALLBACK scheduler_proc(HWND hwnd, UINT msg, WPARAM wparam,
                                       LPARAM lparam) {
    auto* state = reinterpret_cast<SchedulerState*>(
        GetWindowLongPtrW(hwnd, GWLP_USERDATA));
    if (msg == WM_NCCREATE) {
        state = static_cast<SchedulerState*>(
            reinterpret_cast<CREATESTRUCTW*>(lparam)->lpCreateParams);
        SetWindowLongPtrW(hwnd, GWLP_USERDATA,
                          reinterpret_cast<LONG_PTR>(state));
        return DefWindowProcW(hwnd, msg, wparam, lparam);
    }
    if (!state) return DefWindowProcW(hwnd, msg, wparam, lparam);
    auto try_close = [&]() {
        if (state->dirty && !scheduler_apply_current(state)) return;
        state->result.accepted = state->result.changed;
        DestroyWindow(hwnd);
    };
    if (msg == WM_CREATE) {
        HFONT font = static_cast<HFONT>(GetStockObject(DEFAULT_GUI_FONT));
        state->working = state->input.queues;
        state->pages.assign(2, {});
        auto reg = [&](int page, HWND control) {
            if (control) state->pages[static_cast<size_t>(page)].push_back(control);
            return control;
        };
        auto label_page = [&](int page, const wchar_t* text, int x, int y,
                              int width, int height = 20,
                              DWORD style = SS_LEFT) {
            return reg(page, add_control(L"STATIC", text, style, x, y, width,
                                         height, hwnd, 0, font));
        };
        auto bag_once = [&](HWND control) {
            if (control) state->once_controls.push_back(control);
            return control;
        };
        auto bag_daily = [&](HWND control) {
            if (control) state->daily_controls.push_back(control);
            return control;
        };
        auto bag_sync = [&](HWND control) {
            if (control) state->sync_controls.push_back(control);
            return control;
        };
        // Left panel: app icon + centered "Queues" caption, queue tree with
        // folder icons, New/Delete pinned at the bottom of the panel.
        HWND queue_icon = add_control(L"STATIC", L"", SS_ICON, 10, 10, 20, 20,
                                      hwnd, 0, font);
        if (queue_icon) {
            HICON icon = LoadIconW(GetModuleHandleW(nullptr),
                                   MAKEINTRESOURCEW(1));
            if (!icon) icon = LoadIconW(nullptr, MAKEINTRESOURCEW(32512));
            if (icon)
                SendMessageW(queue_icon, STM_SETICON,
                             reinterpret_cast<WPARAM>(icon), 0);
        }
        add_control(L"STATIC", L"Queues", SS_CENTER, 8, 12, 178, 18, hwnd, 0,
                    font);
        state->queue_tree = CreateWindowExW(
            WS_EX_CLIENTEDGE, WC_TREEVIEWW, L"",
            WS_CHILD | WS_VISIBLE | WS_TABSTOP | TVS_SHOWSELALWAYS |
                TVS_HASBUTTONS | TVS_FULLROWSELECT,
            px_for(hwnd, 8), px_for(hwnd, 32), px_for(hwnd, 178),
            px_for(hwnd, 326), hwnd, menu_id(kSchQueue),
            GetModuleHandleW(nullptr), nullptr);
        if (state->queue_tree) {
            SendMessageW(state->queue_tree, WM_SETFONT,
                         reinterpret_cast<WPARAM>(font), TRUE);
            // System folder icons: open for the Main queue, closed for the
            // others. Synchronization queues reuse the closed folder (their
            // state is already shown by the "Periodic synchronization" radio).
            const int icon_size = GetSystemMetrics(SM_CXSMICON);
            state->tree_images = ImageList_Create(icon_size, icon_size,
                                                  ILC_COLOR32 | ILC_MASK, 2, 1);
            if (state->tree_images) {
                auto add_folder = [&](UINT extra) {
                    SHFILEINFOW info{};
                    if (SHGetFileInfoW(L"C:\\", FILE_ATTRIBUTE_DIRECTORY,
                            &info, sizeof(info), SHGFI_ICON | SHGFI_SMALLICON |
                            SHGFI_USEFILEATTRIBUTES | extra) && info.hIcon) {
                        ImageList_AddIcon(state->tree_images, info.hIcon);
                        DestroyIcon(info.hIcon);
                    } else {
                        ImageList_AddIcon(state->tree_images,
                            LoadIconW(nullptr, MAKEINTRESOURCEW(32512)));
                    }
                };
                add_folder(SHGFI_OPENICON);
                add_folder(0);
                TreeView_SetImageList(state->queue_tree, state->tree_images,
                                      TVSIL_NORMAL);
            }
        }
        add_control(L"BUTTON", L"New queue", WS_TABSTOP, 8, 362, 84, 24, hwnd,
                    kSchNewQueue, font);
        add_control(L"BUTTON", L"Delete", WS_TABSTOP, 98, 362, 84, 24, hwnd,
                    kSchDeleteQueue, font);
        // Right area: centered queue-name caption with the run state at its
        // right edge, then the tab strip.
        state->queue_caption = add_control(L"STATIC", L"", SS_CENTER, 194, 8,
                                           482, 20, hwnd, 0, font);
        state->queue_status = add_control(L"STATIC", L"", SS_RIGHT, 500, 10,
                                          176, 18, hwnd, kSchQueueStatus, font);
        state->tab = CreateWindowExW(
            0, WC_TABCONTROLW, L"",
            WS_CHILD | WS_VISIBLE | WS_TABSTOP | WS_CLIPSIBLINGS,
            px_for(hwnd, 194), px_for(hwnd, 32), px_for(hwnd, 482),
            px_for(hwnd, 356), hwnd, menu_id(kSchTab),
            GetModuleHandleW(nullptr), nullptr);
        if (state->tab) {
            SendMessageW(state->tab, WM_SETFONT, reinterpret_cast<WPARAM>(font),
                         TRUE);
            const wchar_t* names[] = {L"Schedule", L"Files in the queue"};
            for (int i = 0; i < 2; ++i) {
                TCITEMW item{};
                item.mask = TCIF_TEXT;
                item.pszText = const_cast<LPWSTR>(names[i]);
                TabCtrl_InsertItem(state->tab, i, &item);
            }
        }
        // -- Schedule page (0), x origin 204.
        // Mode mapping (IDM reference adapted):
        //   "One-time downloading"   -> once fields (date + start/stop time)
        //   "Daily / selected days"  -> daily fields (times + weekday grid)
        //   "Periodic synchronization" -> recheck interval row only; it
        //   persists sync_enabled exactly like the old checkbox did, and the
        //   once/daily base schedule stays untouched (same as before).
        state->radio_once = reg(0, add_control(
            L"BUTTON", L"One-time downloading",
            WS_TABSTOP | BS_AUTORADIOBUTTON | WS_GROUP, 204, 58, 170, 20,
            hwnd, kSchOnce, font));
        state->radio_sync = reg(0, add_control(
            L"BUTTON", L"Periodic synchronization",
            WS_TABSTOP | BS_AUTORADIOBUTTON, 510, 58, 160, 20,
            hwnd, kSchSync, font));
        state->radio_daily = reg(0, add_control(
            L"BUTTON", L"Daily / selected days", WS_TABSTOP | BS_AUTORADIOBUTTON,
            204, 80, 200, 20, hwnd, kSchDaily, font));
        state->startup = reg(0, add_check(
            hwnd, L"Start download on MyDM startup", 204, 104, 340, false,
            0, kSchStartup, font));
        reg(0, add_control(L"STATIC", L"", SS_ETCHEDHORZ, 204, 128, 472, 2,
                           hwnd, 0, font));
        state->enabled = reg(0, add_check(
            hwnd, L"Start download at", 204, 136, 110, false, 0,
            kSchEnabled, font));
        auto spin = [&](int page, int x, int y, int width, int id, int low, int high,
                        std::vector<HWND>* bag = nullptr,
                        std::vector<HWND>* also = nullptr) {
            HWND arrows = nullptr;
            HWND edit = add_spin(hwnd, "", x, y, width, 24, id, font, low, high, &arrows);
            reg(page, arrows);
            for (std::vector<HWND>* target : {bag, also}) {
                if (!target) continue;
                if (edit) target->push_back(edit);
                if (arrows) target->push_back(arrows);
            }
            return reg(page, edit);
        };
        // Once/daily start times share one slot; only one is visible.
        state->start_at = spin(0, 318, 134, 76, kSchOnceTime, 0,
                               23 * 60 + 59, &state->once_controls);
        state->time_edit = spin(0, 318, 134, 76, kSchTime, 0, 23 * 60 + 59,
                                &state->daily_controls);
        // Once: a single "DD Month YYYY" field (also accepts YYYY-MM-DD).
        (void)bag_once(label_page(0, L"Once at", 204, 162, 60));
        state->start_date = reg(0, add_edit(hwnd, "", 0, 270, 162, 140, 22,
                                            kSchStartDate, font));
        (void)bag_once(state->start_date);
        // Daily: caption + weekday grid in three columns (Sunday first like
        // the reference). Internal order stays Monday=0 in the JSON.
        (void)bag_daily(label_page(0, L"Daily", 204, 162, 60));
        static const wchar_t* day_names[] = {L"Monday", L"Tuesday", L"Wednesday",
                                             L"Thursday", L"Friday",
                                             L"Saturday", L"Sunday"};
        // Display slot (column, row) for internal Monday=0..Sunday=6.
        static const int day_column[] = {0, 0, 1, 1, 1, 2, 0};
        static const int day_row[] = {1, 2, 0, 1, 2, 0, 0};
        for (int i = 0; i < 7; ++i) {
            int x = 270 + day_column[i] * 110;
            int y = 162 + day_row[i] * 20;
            HWND box = add_check(hwnd, day_names[i], x, y, 100, true, 0,
                                 kSchDayBase + i, font);
            state->day_checks[static_cast<size_t>(i)] = reg(0, box);
            (void)bag_daily(box);
        }
        // Periodic synchronization: only the recheck interval is editable.
        (void)bag_sync(label_page(0, L"Recheck every (seconds):", 204, 162, 140));
        (void)bag_sync(spin(0, 350, 158, 90, kSchSyncInterval, 60, 604800,
                            &state->sync_controls));
        reg(0, add_control(L"STATIC", L"", SS_ETCHEDHORZ, 204, 206, 472, 2,
                           hwnd, 0, font));
        // Stop: time only, shared by once/daily. In once mode it applies to
        // the start date's day (same-day stop).
        state->stop_enabled = reg(0, add_check(hwnd, L"Stop download at",
                                               204, 214, 110, false, 0,
                                               kSchStopEnabled, font));
        state->stop_at = spin(0, 318, 212, 76, kSchOnceStopTime, 0,
                              23 * 60 + 59, &state->stop_controls,
                              &state->once_controls);
        state->stop_time_edit = spin(0, 318, 212, 76, kSchDailyStopTime, 0,
                                     23 * 60 + 59, &state->stop_controls,
                                     &state->daily_controls);
        // Retries moved here from the Files tab.
        (void)label_page(0,
                         L"Number of retries for each file if downloading failed :",
                         204, 240, 380);
        state->retries_edit = spin(0, 590, 238, 60, kSchRetries, 0,
                                   kMaxQueueRetries);
        state->limit_retries_check = reg(0, add_check(hwnd,
            L"Limit retries", 204, 258, 150, true, 0,
            kSchLimitRetries, font));
        reg(0, add_control(L"STATIC", L"", SS_ETCHEDHORZ, 204, 282, 472, 2,
                           hwnd, 0, font));
        // Completion actions, restacked per scheduler 1.png: each option is
        // its own row, with the path/browse and power/combo sharing a row.
        state->open_file_check = reg(0, add_check(hwnd,
            L"Open the following file when done:", 204, 290, 220, false, 0,
            kSchOpenFileCheck, font));
        state->open_file_edit = reg(0, add_edit(hwnd, "", 0, 424, 288, 156, 22,
                                               kSchOpenFileEdit, font));
        state->open_file_browse = reg(0, add_control(L"BUTTON", L"...",
            WS_TABSTOP, 584, 288, 42, 22, hwnd, kSchOpenFileBrowse, font));
        state->exit_check = reg(0, add_check(hwnd, L"Exit MyDM when done",
            204, 314, 200, false, 0, kSchExitCheck, font));
        state->power_check = reg(0, add_check(hwnd,
            L"Turn off computer when done", 204, 338, 180, false, 0,
            kSchPowerCheck, font));
        state->power_combo = reg(0, add_control(L"COMBOBOX", L"",
            WS_TABSTOP | CBS_DROPDOWNLIST | WS_VSCROLL, 390, 336, 120, 120,
            hwnd, kSchPowerCombo, font));
        if (state->power_combo) {
            struct { const wchar_t* text;
                     completion_actions::PowerAction action; } items[] = {
                {L"Shut down", completion_actions::PowerAction::shutdown},
                {L"Sleep", completion_actions::PowerAction::sleep},
                {L"Hibernate", completion_actions::PowerAction::hibernate}};
            for (const auto& item : items) {
                std::wstring label = item.text;
                if ((item.action == completion_actions::PowerAction::sleep &&
                     !state->input.sleep_available) ||
                    (item.action ==
                         completion_actions::PowerAction::hibernate &&
                     !state->input.hibernate_available))
                    label += L" (not available)";
                int index = int(SendMessageW(state->power_combo, CB_ADDSTRING,
                    0, reinterpret_cast<LPARAM>(label.c_str())));
                SendMessageW(state->power_combo, CB_SETITEMDATA, index,
                             static_cast<LPARAM>(item.action));
            }
            SendMessageW(state->power_combo, CB_SETCURSEL, 0, 0);
        }
        state->force_check = reg(0, add_check(hwnd,
            L"Force processes to terminate", 224, 362, 240, false, 0,
            kSchForceCheck, font));
        // -- Files page (1): "Download [n] files at the same time" + list.
        (void)label_page(1, L"Download", 204, 64, 60);
        state->limit_edit = spin(1, 268, 60, 60, kSchLimit, 1, 16);
        (void)label_page(1, L"files at the same time", 336, 64, 140);
        state->jobs_list = reg(1, CreateWindowExW(
            WS_EX_CLIENTEDGE, WC_LISTVIEWW, L"",
            WS_CHILD | WS_VISIBLE | WS_TABSTOP | LVS_REPORT | LVS_SHOWSELALWAYS,
            px_for(hwnd, 204), px_for(hwnd, 92), px_for(hwnd, 462),
            px_for(hwnd, 244), hwnd, menu_id(kSchJobs),
            GetModuleHandleW(nullptr), nullptr));
        if (state->jobs_list) {
            SendMessageW(state->jobs_list, WM_SETFONT,
                         reinterpret_cast<WPARAM>(font), TRUE);
            ListView_SetExtendedListViewStyle(state->jobs_list,
                LVS_EX_FULLROWSELECT | LVS_EX_DOUBLEBUFFER);
            add_list_column(state->jobs_list, 0, L"File Name", 250);
            add_list_column(state->jobs_list, 1, L"Size", 70);
            add_list_column(state->jobs_list, 2, L"Status", 70);
            add_list_column(state->jobs_list, 3, L"Time left", 72);
        }
        // Screenshot order: down-arrow, up-arrow, remove (red X). The ids
        // keep their semantics: kSchDown moves down, kSchUp moves up.
        HWND down_button = reg(1, add_control(L"BUTTON", L"\u2193", WS_TABSTOP,
                                             204, 342, 36, 30, hwnd, kSchDown,
                                             font));
        HWND up_button = reg(1, add_control(L"BUTTON", L"\u2191", WS_TABSTOP,
                                           246, 342, 36, 30, hwnd, kSchUp,
                                           font));
        HWND remove_button = reg(1, add_control(L"BUTTON", L"\u2715",
            WS_TABSTOP, 288, 342, 36, 30, hwnd, kSchRemoveJob, font));
        state->job_tooltip = scheduler_create_tooltip(hwnd);
        if (state->job_tooltip) {
            scheduler_add_tooltip(state->job_tooltip, hwnd, up_button, L"Move up");
            scheduler_add_tooltip(state->job_tooltip, hwnd, down_button,
                                  L"Move down");
            scheduler_add_tooltip(state->job_tooltip, hwnd, remove_button,
                                  L"Remove from queue");
        }
        // Bottom bar: Start now/Stop on the left, status text, then
        // Help/Apply/Close on the right (queue run state lives in the caption).
        state->status_line = add_control(L"STATIC", L"", SS_LEFT, 170, 400,
                                          250, 18, hwnd, kSchStatus, font);
        state->btn_start = add_control(L"BUTTON", L"Start now", WS_TABSTOP,
                                       8, 394, 90, 26, hwnd, kSchStartNow,
                                       font);
        state->btn_stop = add_control(L"BUTTON", L"Stop", WS_TABSTOP, 102, 394,
                                      70, 26, hwnd, kSchStopBtn, font);
        add_control(L"BUTTON", L"Help", WS_TABSTOP, 430, 394, 70, 26, hwnd,
                    kSchHelp, font);
        state->apply_button = add_control(L"BUTTON", L"Apply",
            WS_TABSTOP | BS_DEFPUSHBUTTON, 506, 394, 76, 26, hwnd, kSchSave,
            font);
        if (state->apply_button) EnableWindow(state->apply_button, FALSE);
        add_control(L"BUTTON", L"Close", WS_TABSTOP, 588, 394, 80, 26, hwnd,
                    kSchCancel, font);
        size_t selected = 0;
        for (size_t i = 0; i < state->working.size(); ++i)
            if (state->working[i].name == state->input.selected_queue)
                selected = i;
        state->current = selected;
        scheduler_rebuild_tree(state);
        scheduler_load_queue(state, selected);
        scheduler_show_page(state, 0);
        if (state->input.refresh_queues) SetTimer(hwnd, kSchRefreshTimer, 700, nullptr);
        return 0;
    }
    if (msg == WM_TIMER && wparam == kSchRefreshTimer) {
        scheduler_refresh_status(state);
        return 0;
    }
    if (!state->drag.ids.empty()) {
        if (msg == WM_MOUSEMOVE || msg == WM_LBUTTONUP) {
            scheduler_drag_motion(hwnd, state, lparam);
            if (msg == WM_LBUTTONUP) scheduler_end_drag(hwnd, state, true);
            return 0;
        }
        if (msg == WM_CANCELMODE || msg == WM_CAPTURECHANGED ||
            (msg == WM_KEYDOWN && wparam == VK_ESCAPE) ||
            (msg == WM_COMMAND && LOWORD(wparam) == IDCANCEL)) {
            scheduler_end_drag(hwnd, state);
            return 0;
        }
        if (msg == WM_COMMAND) return 0;
    }
    if (msg == WM_NOTIFY) {
        auto* header = reinterpret_cast<LPNMHDR>(lparam);
        if (header && header->hwndFrom == state->jobs_list) {
            if (header->code == LVN_BEGINDRAG) {
                scheduler_begin_drag(hwnd, state, reinterpret_cast<NMLISTVIEW*>(lparam)->iItem);
                return 0;
            }
            if (header->code == LVN_KEYDOWN &&
                reinterpret_cast<NMLVKEYDOWN*>(lparam)->wVKey == VK_ESCAPE) {
                scheduler_end_drag(hwnd, state);
                return 0;
            }
        }
        if (header && state->tab && header->hwndFrom == state->tab &&
            header->code == TCN_SELCHANGE) {
            scheduler_end_drag(hwnd, state);
            int page = TabCtrl_GetCurSel(state->tab);
            scheduler_show_page(state, page < 0 ? 0 : page);
            return 0;
        }
        if (header && state->queue_tree &&
            header->hwndFrom == state->queue_tree &&
            (header->code == TVN_SELCHANGEDW || header->code == TVN_SELCHANGEDA)) {
            if (state->loading) return 0;
            scheduler_end_drag(hwnd, state);
            HTREEITEM selected = TreeView_GetSelection(state->queue_tree);
            if (!selected) return 0;
            TVITEMW selected_item{};
            selected_item.mask = TVIF_PARAM;
            selected_item.hItem = selected;
            SendMessageW(state->queue_tree, TVM_GETITEMW, 0,
                         reinterpret_cast<LPARAM>(&selected_item));
            size_t index = static_cast<size_t>(selected_item.lParam);
            if (index >= state->working.size() || index == state->current)
                return 0;
            if (state->dirty && !scheduler_apply_current(state)) {
                state->loading = true;
                if (state->current < state->tree_items.size() &&
                    state->tree_items[state->current])
                    TreeView_SelectItem(state->queue_tree,
                                        state->tree_items[state->current]);
                state->loading = false;
                return 0;
            }
            scheduler_load_queue(state, index);
            return 0;
        }
        if (header && header->code == UDN_DELTAPOS) {
            scheduler_mark_dirty(state);
            return 0;
        }
    }
    if (msg == WM_COMMAND) {
        int id = LOWORD(wparam);
        int code = HIWORD(wparam);
        auto is_edit_id = [](int candidate) {
            return candidate == kSchLimit || candidate == kSchRetries ||
                   candidate == kSchSyncInterval || candidate == kSchTime ||
                   candidate == kSchDailyStopTime ||
                   candidate == kSchOnceTime || candidate == kSchOnceStopTime ||
                   candidate == kSchStartDate ||
                   candidate == kSchStartAt || candidate == kSchStopAt ||
                   candidate == kSchStopTime || candidate == kSchOpenFileEdit;
        };
        auto is_check_id = [](int candidate) {
            return candidate == kSchEnabled || candidate == kSchOnce ||
                   candidate == kSchDaily || candidate == kSchStopEnabled ||
                   candidate == kSchStartup || candidate == kSchSync ||
                   candidate == kSchOpenFileCheck || candidate == kSchExitCheck ||
                   candidate == kSchPowerCheck || candidate == kSchForceCheck ||
                   candidate == kSchLimitRetries ||
                   (candidate >= kSchDayBase && candidate < kSchDayBase + 7);
        };
        if (code == EN_CHANGE && is_edit_id(id)) {
            scheduler_mark_dirty(state);
            return 0;
        }
        if (code == BN_CLICKED && is_check_id(id)) {
            scheduler_mark_dirty(state);
            // Python binds both modes to the same pair of time values.
            if ((id == kSchDaily || id == kSchOnce) && state->tab_page == 0) {
                bool daily = id == kSchDaily;
                HWND from = daily ? state->start_at : state->time_edit;
                HWND to = daily ? state->time_edit : state->start_at;
                // Clicking the already active radio must not overwrite edits.
                if (GetWindowLongW(from, GWL_STYLE) & WS_VISIBLE) {
                    SetWindowTextW(to, edit_wide(from).c_str());
                    SetWindowTextW(daily ? state->stop_time_edit : state->stop_at,
                        edit_wide(daily ? state->stop_at : state->stop_time_edit).c_str());
                }
            }
            if (id == kSchOnce || id == kSchDaily || id == kSchSync ||
                id == kSchStopEnabled)
                scheduler_sync_mode(state);
            if (id == kSchPowerCheck) scheduler_sync_completion_controls(state);
            if (id == kSchLimitRetries && state->retries_edit)
                EnableWindow(state->retries_edit,
                    check_state(state->limit_retries_check) ? TRUE : FALSE);
            return 0;
        }
        if (id == kSchOpenFileBrowse) {
            wchar_t file[MAX_PATH]{};
            std::wstring current = edit_wide(state->open_file_edit);
            if (!current.empty())
                wcsncpy(file, current.c_str(), MAX_PATH - 1);
            OPENFILENAMEW chooser{};
            chooser.lStructSize = sizeof(chooser);
            chooser.hwndOwner = hwnd;
            chooser.lpstrFile = file;
            chooser.nMaxFile = MAX_PATH;
            chooser.lpstrTitle = L"Open the following file when done";
            chooser.Flags = OFN_FILEMUSTEXIST | OFN_PATHMUSTEXIST;
            if (GetOpenFileNameW(&chooser))
                SetWindowTextW(state->open_file_edit, file);
            return 0;
        }
        if (id == kSchHelp) {
            if (state->input.show_help) state->input.show_help();
            return 0;
        }
        if (id == kSchStartNow) {
            scheduler_set_running(state, true);
            return 0;
        }
        if (id == kSchStopBtn) {
            scheduler_set_running(state, false);
            return 0;
        }
        if (id == kSchNewQueue) {
            scheduler_new_queue(state);
            return 0;
        }
        if (id == kSchDeleteQueue) {
            scheduler_delete_queue(state);
            return 0;
        }
        if ((id == kSchUp || id == kSchDown) && state->jobs_list) {
            std::vector<std::int64_t> ids = scheduler_selected_ids(state);
            if (ids.empty()) return 0;
            std::set<std::int64_t> selected(ids.begin(), ids.end());
            scheduler_save_jobs(state, move_jobs_in_queue(
                state->jobs, selected, id == kSchUp ? -1 : 1));
            return 0;
        }
        if (id == kSchRemoveJob && state->jobs_list) {
            scheduler_remove_selected(state);
            return 0;
        }
        if (id == kSchSave || id == IDOK) {
            scheduler_apply_current(state);
            return 0;
        }
        if (id == kSchCancel || id == IDCANCEL) {
            try_close();
            return 0;
        }
    }
    if (msg == WM_CLOSE) {
        scheduler_end_drag(hwnd, state);
        try_close();
        return 0;
    }
    if (msg == WM_DESTROY) {
        KillTimer(hwnd, kSchRefreshTimer);
        if (state->tree_images) {
            ImageList_Destroy(state->tree_images);
            state->tree_images = nullptr;
        }
        scheduler_end_drag(hwnd, state);
        PostQuitMessage(0);
        return 0;
    }
    return DefWindowProcW(hwnd, msg, wparam, lparam);
}

inline bool ensure_scheduler_class() {
    static bool registered = [] {
        WNDCLASSW klass{};
        klass.lpfnWndProc = scheduler_proc;
        klass.hInstance = GetModuleHandleW(nullptr);
        klass.hCursor = LoadCursorW(nullptr, MAKEINTRESOURCEW(32512));
        klass.hbrBackground = reinterpret_cast<HBRUSH>(COLOR_WINDOW + 1);
        klass.lpszClassName = L"MyDMNativeSchedulerDialog";
        if (RegisterClassW(&klass)) return true;
        return GetLastError() == ERROR_CLASS_ALREADY_EXISTS;
    }();
    return registered;
}

// --- Queues manager dialog --------------------------------------------------

constexpr int kQueList = 7001;
constexpr int kQueName = 7002;
constexpr int kQueLimit = 7003;
constexpr int kQueRetries = 7004;
constexpr int kQueNew = 7005;
constexpr int kQueRename = 7006;
constexpr int kQueRemove = 7007;
constexpr int kQueSetLimit = 7008;
constexpr int kQueSetRetries = 7009;
constexpr int kQueMoveToDefault = 7010;
constexpr int kQueApply = 7011;
constexpr int kQueCancel = 7012;
constexpr int kQueStatus = 7013;
constexpr int kQueLimitRetries = 7014;

struct QueuesState {
    std::vector<QueueManagerRow> rows;
    QueuesManagerResult result;
    HWND list = nullptr, name_edit = nullptr, limit_edit = nullptr;
    HWND retries_edit = nullptr, status_line = nullptr;
    HWND rename_button = nullptr, remove_button = nullptr;
    HWND move_default = nullptr, limit_retries_check = nullptr;
};

inline void queues_set_status(QueuesState* state, const std::string& text) {
    if (state->status_line)
        SetWindowTextW(state->status_line, to_wide(text).c_str());
}

inline void queues_rebuild(QueuesState* state) {
    if (!state->list) return;
    ListView_DeleteAllItems(state->list);
    for (size_t i = 0; i < state->rows.size(); ++i) {
        const QueueManagerRow& row = state->rows[i];
        list_insert_row(state->list, static_cast<int>(i), row.name);
        list_set_sub(state->list, static_cast<int>(i), 1,
                     std::to_string(row.file_count));
        list_set_sub(state->list, static_cast<int>(i), 2,
                     queue_state_text(row));
        list_set_sub(state->list, static_cast<int>(i), 3,
                     std::to_string(row.limit));
        list_set_sub(state->list, static_cast<int>(i), 4,
                     row.limit_retries ? std::to_string(row.retries)
                                       : std::string("Unlimited"));
    }
}

inline int queues_selected_index(QueuesState* state) {
    if (!state->list) return -1;
    int row = list_selected(state->list);
    if (row < 0 || row >= static_cast<int>(state->rows.size())) return -1;
    return row;
}

inline void queues_sync_buttons(QueuesState* state) {
    int row = queues_selected_index(state);
    bool locked = row < 0 ||
                  queue_name_is_default(
                      state->rows[static_cast<size_t>(row)].name);
    if (state->rename_button)
        EnableWindow(state->rename_button, locked ? FALSE : TRUE);
    if (state->remove_button)
        EnableWindow(state->remove_button, locked ? FALSE : TRUE);
    if (row >= 0) {
        const QueueManagerRow& selected = state->rows[static_cast<size_t>(row)];
        if (state->name_edit)
            SetWindowTextW(state->name_edit, to_wide(selected.name).c_str());
        if (state->limit_edit)
            SetWindowTextW(state->limit_edit,
                           to_wide(std::to_string(selected.limit)).c_str());
        if (state->retries_edit)
            SetWindowTextW(state->retries_edit,
                           to_wide(std::to_string(selected.retries)).c_str());
        if (state->limit_retries_check)
            SendMessageW(state->limit_retries_check, BM_SETCHECK,
                         selected.limit_retries ? BST_CHECKED : BST_UNCHECKED,
                         0);
        if (state->retries_edit)
            EnableWindow(state->retries_edit,
                         selected.limit_retries ? TRUE : FALSE);
    } else if (state->limit_retries_check) {
        SendMessageW(state->limit_retries_check, BM_SETCHECK,
                     BST_UNCHECKED, 0);
    }
}

inline LRESULT CALLBACK queues_proc(HWND hwnd, UINT msg, WPARAM wparam,
                                    LPARAM lparam) {
    auto* state = reinterpret_cast<QueuesState*>(
        GetWindowLongPtrW(hwnd, GWLP_USERDATA));
    if (msg == WM_NCCREATE) {
        state = static_cast<QueuesState*>(
            reinterpret_cast<CREATESTRUCTW*>(lparam)->lpCreateParams);
        SetWindowLongPtrW(hwnd, GWLP_USERDATA,
                          reinterpret_cast<LONG_PTR>(state));
        return DefWindowProcW(hwnd, msg, wparam, lparam);
    }
    if (!state) return DefWindowProcW(hwnd, msg, wparam, lparam);
    if (msg == WM_CREATE) {
        HFONT font = static_cast<HFONT>(GetStockObject(DEFAULT_GUI_FONT));
        auto label = [&](const wchar_t* text, int x, int y, int width) {
            return add_control(L"STATIC", text, SS_LEFT, x, y, width, 20,
                               hwnd, 0, font);
        };
        state->list = CreateWindowExW(
            WS_EX_CLIENTEDGE, WC_LISTVIEWW, L"",
            WS_CHILD | WS_VISIBLE | WS_TABSTOP | LVS_REPORT |
                LVS_SINGLESEL | LVS_SHOWSELALWAYS,
            px_for(hwnd, 14), px_for(hwnd, 12), px_for(hwnd, 660),
            px_for(hwnd, 168), hwnd, menu_id(kQueList),
            GetModuleHandleW(nullptr), nullptr);
        if (state->list) {
            SendMessageW(state->list, WM_SETFONT,
                         reinterpret_cast<WPARAM>(font), TRUE);
            ListView_SetExtendedListViewStyle(state->list, LVS_EX_FULLROWSELECT);
            add_list_column(state->list, 0, L"Queue", 264);
            add_list_column(state->list, 1, L"Files", 70);
            add_list_column(state->list, 2, L"State", 130);
            add_list_column(state->list, 3, L"At once", 90);
            add_list_column(state->list, 4, L"Retries", 80);
        }
        label(L"Name:", 14, 192, 60);
        state->name_edit = add_edit(hwnd, "", 0, 80, 188, 180, 24, kQueName,
                                    font);
        label(L"Files at once:", 270, 192, 100);
        state->limit_edit = add_edit(hwnd, "3", 0, 376, 188, 60, 24,
                                     kQueLimit, font);
        label(L"Retries:", 446, 192, 60);
        state->retries_edit = add_edit(hwnd, "10", 0, 512, 188, 60, 24,
                                       kQueRetries, font);
        add_control(L"BUTTON", L"New queue", WS_TABSTOP, 14, 222, 110, 28,
                    hwnd, kQueNew, font);
        state->rename_button = add_control(L"BUTTON", L"Rename", WS_TABSTOP,
            132, 222, 110, 28, hwnd, kQueRename, font);
        state->remove_button = add_control(L"BUTTON", L"Remove", WS_TABSTOP,
            250, 222, 110, 28, hwnd, kQueRemove, font);
        add_control(L"BUTTON", L"Set limit", WS_TABSTOP, 368, 222, 110, 28,
                    hwnd, kQueSetLimit, font);
        add_control(L"BUTTON", L"Set retries", WS_TABSTOP, 486, 222, 110, 28,
                    hwnd, kQueSetRetries, font);
        state->move_default = add_check(hwnd,
            L"Move downloads to the Default queue on remove",
            14, 264, 440, true, 0, kQueMoveToDefault, font);
        state->limit_retries_check = add_check(hwnd,
            L"Limit retries (unticked = unlimited)", 14, 290, 360, true, 0,
            kQueLimitRetries, font);
        label(L"Completed files are never deleted with a queue.",
              14, 326, 440);
        state->status_line = add_control(L"STATIC", L"", SS_LEFT, 14, 354,
                                         460, 20, hwnd, kQueStatus, font);
        add_control(L"BUTTON", L"Apply limits", WS_TABSTOP | BS_DEFPUSHBUTTON, 486,
                    350, 90, 28, hwnd, kQueApply, font);
        add_control(L"BUTTON", L"Close", WS_TABSTOP, 584, 350, 90, 28, hwnd,
                    kQueCancel, font);
        queues_rebuild(state);
        if (!state->rows.empty() && state->list)
            ListView_SetItemState(state->list, 0,
                LVIS_SELECTED | LVIS_FOCUSED, LVIS_SELECTED | LVIS_FOCUSED);
        queues_sync_buttons(state);
        return 0;
    }
    if (msg == WM_NOTIFY) {
        auto* header = reinterpret_cast<LPNMHDR>(lparam);
        if (header && header->hwndFrom == state->list &&
            header->code == LVN_ITEMCHANGED)
            queues_sync_buttons(state);
    }
    if (msg == WM_COMMAND) {
        int id = LOWORD(wparam);
        std::string error;
        if (id == kQueLimitRetries) {
            int row = queues_selected_index(state);
            if (row >= 0) {
                state->rows[static_cast<size_t>(row)].limit_retries =
                    check_state(state->limit_retries_check);
                if (state->retries_edit)
                    EnableWindow(state->retries_edit,
                        check_state(state->limit_retries_check) ? TRUE : FALSE);
                queues_rebuild(state);
            }
            return 0;
        }
        auto number_field = [&](HWND control, int fallback, int& out) {
            std::int64_t value = 0;
            if (!parse_int_text(edit_text(control), value)) {
                out = fallback;
                return false;
            }
            out = static_cast<int>(value);
            return true;
        };
        if (id == kQueNew) {
            int limit = 3, retries = 0;
            if (!number_field(state->limit_edit, 3, limit)) {
                queues_set_status(state,
                                  "The simultaneous-file limit must be a number.");
                return 0;
            }
            number_field(state->retries_edit, 0, retries);
            QueueManagerRow added;
            added.name = trim_text(edit_text(state->name_edit));
            added.limit = clamp_queue_limit(limit);
            added.retries = clamp_queue_retries(retries);
            added.limit_retries = state->limit_retries_check
                ? check_state(state->limit_retries_check) : true;
            if (!try_add_queue(state->rows, added.name, limit, retries,
                               error, added.limit_retries)) {
                queues_set_status(state, error);
                return 0;
            }
            const QueueManagerRow* row = find_queue(state->rows, added.name);
            if (row) state->result.added_queues.push_back(*row);
            queues_rebuild(state);
            queues_set_status(state, "");
            return 0;
        }
        if (id == kQueRename) {
            int row = queues_selected_index(state);
            if (row < 0) return 0;
            std::string old_name =
                state->rows[static_cast<size_t>(row)].name;
            std::string fresh = edit_text(state->name_edit);
            if (!try_rename_queue(state->rows, old_name, fresh, error)) {
                if (!error.empty()) queues_set_status(state, error);
                return 0;
            }
            state->result.renames.push_back({old_name, trim_text(fresh)});
            queues_rebuild(state);
            queues_sync_buttons(state);
            return 0;
        }
        if (id == kQueRemove) {
            int row = queues_selected_index(state);
            if (row < 0) return 0;
            std::string name = state->rows[static_cast<size_t>(row)].name;
            RemovedQueue removed;
            if (!try_remove_queue(state->rows, name,
                                  check_state(state->move_default), error,
                                  &removed)) {
                queues_set_status(state, error);
                return 0;
            }
            state->result.removals.push_back(removed);
            queues_rebuild(state);
            queues_sync_buttons(state);
            return 0;
        }
        if (id == kQueSetLimit || id == kQueSetRetries) {
            int row = queues_selected_index(state);
            if (row < 0) return 0;
            std::string name = state->rows[static_cast<size_t>(row)].name;
            int value = 0;
            if (!number_field(id == kQueSetLimit ? state->limit_edit
                                                 : state->retries_edit,
                              0, value)) {
                queues_set_status(state, id == kQueSetLimit
                    ? "The simultaneous-file limit must be a number."
                    : "Retries must be a number.");
                return 0;
            }
            bool ok = id == kQueSetLimit
                ? try_set_queue_limit(state->rows, name, value, error)
                : try_set_queue_retries(state->rows, name, value, error);
            if (!ok) {
                queues_set_status(state, error);
                return 0;
            }
            queues_rebuild(state);
            return 0;
        }
        if (id == kQueApply || id == IDOK) {
            state->result.accepted = true;
            state->result.queues = state->rows;
            DestroyWindow(hwnd);
            return 0;
        }
        if (id == kQueCancel || id == IDCANCEL) {
            state->result.accepted = false;
            DestroyWindow(hwnd);
            return 0;
        }
    }
    if (msg == WM_CLOSE) {
        state->result.accepted = false;
        DestroyWindow(hwnd);
        return 0;
    }
    if (msg == WM_DESTROY) {
        PostQuitMessage(0);
        return 0;
    }
    return DefWindowProcW(hwnd, msg, wparam, lparam);
}

inline bool ensure_queues_class() {
    static bool registered = [] {
        WNDCLASSW klass{};
        klass.lpfnWndProc = queues_proc;
        klass.hInstance = GetModuleHandleW(nullptr);
        klass.hCursor = LoadCursorW(nullptr, MAKEINTRESOURCEW(32512));
        klass.hbrBackground = reinterpret_cast<HBRUSH>(COLOR_WINDOW + 1);
        klass.lpszClassName = L"MyDMNativeQueuesDialog";
        if (RegisterClassW(&klass)) return true;
        return GetLastError() == ERROR_CLASS_ALREADY_EXISTS;
    }();
    return registered;
}

}  // namespace detail

inline OptionsDialogResult show_options_dialog(HWND parent,
                                               const OptionsWindowInput& input) {
    OptionsDialogResult fallback;
    fallback.values = input;
    if (!detail::ensure_options_class()) return fallback;
    detail::init_common_controls();
    detail::OptionsState state;
    state.input = input;
    state.result = fallback;
    HWND dialog = detail::create_dialog(parent, L"MyDMNativeOptionsDialog",
        L"Options", detail::options_client, &state);
    if (!dialog) return fallback;
    detail::run_modal(parent, dialog);
    return state.result;
}

inline SchedulerDialogResult show_scheduler_dialog(
        HWND parent, const SchedulerDialogInput& input) {
    SchedulerDialogResult fallback;
    if (!detail::ensure_scheduler_class()) return fallback;
    detail::init_common_controls();
    detail::SchedulerState state;
    state.input = input;
    state.result = fallback;
    HWND dialog = detail::create_dialog(parent, L"MyDMNativeSchedulerDialog",
        L"Scheduler", detail::scheduler_client, &state);
    if (!dialog) return fallback;
    detail::run_modal(parent, dialog);
    return state.result;
}

inline QueuesManagerResult show_queues_manager_dialog(
        HWND parent, const QueuesManagerInput& input) {
    QueuesManagerResult fallback;
    fallback.queues = input.queues;
    if (!detail::ensure_queues_class()) return fallback;
    detail::init_common_controls();
    detail::QueuesState state;
    state.rows = input.queues;
    state.result = fallback;
    HWND dialog = detail::create_dialog(parent, L"MyDMNativeQueuesDialog",
        L"Queues", detail::queues_client, &state);
    if (!dialog) return fallback;
    detail::run_modal(parent, dialog);
    return state.result;
}

}  // namespace ui_windows
