#pragma once

// Pure migration planner: Python 1.0.2 Beta profile (config.json +
// downloads.sqlite3 rows) -> native preview settings/jobs/queues.
//
// Requires C++20 (http_parity.h uses std::chrono::sys_seconds; the native
// build in native/build.ps1 already compiles with -std=c++20, as does
// tests/test_native_http_parity.py).
//
// NO SQLite, Win32, file I/O or network calls. The caller (next wave in
// native/main.cpp) reads the Python files, builds Json / string maps, calls
// the converters here, and applies the resulting plans to native_settings /
// native_queues / native_jobs in one transaction. This header only decides
// WHAT would be written; NativeSinkModel below is an in-memory stand-in used
// to prove append-only / idempotent / dry-run apply semantics in tests.
//
// Live Python sources mirrored (read at implementation time):
//  * app/config_store.py DEFAULTS (54 keys) and validate(): threads 1..32,
//    max_concurrent 1..16, port 1..65535, global_speed >= 0, theme
//    dark|light, progress_view normal|minimized|none, host_threads/sounds/
//    categories/column_widths dicts, site_logins/toolbar_*/column_* lists,
//    toolbar_scale 0.5..2.0, pinned_*_width 80..1200, queues {name:int 1..16}.
//  * app/main.py _config_defaults(): same keys with app defaults
//    (column_order/visible = COLUMNS[1:] where COLUMNS =
//    ("id","name","size","status","eta","rate","date","desc"), i.e. without
//    "id"; sort_column is a NAME such as "added"/"name"/"size").
//  * app/main.py _apply_categories: config["categories"] is a dict
//    {name:{folder,extensions}} (app/dialogs.py CategoryDialog writes those
//    three strings; core/categories.py DEFAULT_RULES are the defaults with
//    "Archives" renamed "Compressed" for routing).
//  * app/dialogs.py Options: proxy is TWO fields, proxy_url
//    ("http://host:port") and proxy_bypass; site_logins entries are
//    {url,user,blob} where blob is a DPAPI blob for "user\npassword"
//    (core/credentials.py) and the dialog tree only shows url/user; sounds
//    is {completed,error} path strings.
//  * core/state.py downloads schema / JOB_COLUMNS (35 columns incl. id):
//    id,url,effective_url,source_url,filename,dest_dir,temp_path,chunk_dir,
//    final_path,description,category,queue_name,queue_id,queue_position,
//    scheduled_start,scheduled_end,last_attempt_at,status,total_size,
//    supports_ranges,etag,last_modified,headers_json,max_connections,
//    bytes_downloaded,error_message,error_code,capture_id,created_at,
//    updated_at,last_checked,next_check,retry_count,next_retry_at.
//    Python also has a queues TABLE (richer than config["queues"]); only the
//    config dict is converted here -- see report/integration notes.
//
// Native expectations verified in native/main.cpp (do not edit from here):
//  * native_settings keys actually read: download_dir, max_concurrent
//    (load clamps 1..8, default 3), speed_limiter_on ("0"=off, anything else
//    on), global_speed (numeric string), show_completion_notifications
//    (PLURAL; "0"=off -- note Python key is singular), theme ("light" only
//    light value), manual_user_agent, proxy_url, proxy_bypass, temp_dir,
//    sort_column (numeric 0..8), sort_ascending ("0"=desc), window_rect
//    ("x,y,w,h,maximized", requires w>=850,h>=450), categories (JSON ARRAY
//    of {name,folder,extensions,domains,mime,min_size,max_size}; a supplied
//    array REPLACES hardcoded defaults), host_threads (JSON object
//    host-pattern -> number/string, values <=0 fall back at read time),
//    hidden_columns (comma tokens; reader only honours 5,6,8), column_order
//    (comma list of exactly 9 ints 0..8 or it is ignored).
//  * Native column indexes: 0 File Name, 1 Size, 2 Status, 3 Progress,
//    4 Downloaded, 5 Transfer rate, 6 Time left, 7 Source, 8 Category.
//    (Sort case 6 compares url despite the "Time left" label -- a native
//    quirk this planner does not fix; see integration report.)
//  * native_jobs columns: id(AUTOINCREMENT),url,filename,path,status,size,
//    done,validator,capture_id,headers(CRLF lines),speed_limit,queue,
//    retry_count,next_retry_at,threads,queue_position,resume_override.
//    Unique indexes on path and on capture_id (where non-empty).
//  * native_queues: name(PK),max_active(clamped 1..16 on insert),running,
//    max_retries,schedule_json,enabled,manual_stopped,... Store inserts
//    queues with INSERT OR IGNORE semantics in practice.
//  * Resume rules that gate done/validator passthrough (run_download_once /
//    try_segmented): single-stream needs a known size, an exact checkpoint
//    length and a strong ETag / valid HTTP date; segmented resume
//    additionally requires a non-empty validator, segment_layout() validity
//    (2..32 parts forming a contiguous partition of [0,size) when sorted by
//    start, unique non-negative idx values -- idx is a stable identity, not an
//    ordering key, because a dynamic handoff appends a yielded tail -- current
//    within [start,end+1]), a live probe matching size+validator, and a partial
//    file whose length is exactly size (otherwise segments reset to 0).
//
// Segment policy (why Python segment rows are NEVER copied): Python
// segments live beside per-segment chunk files (chunk_dir) with status /
// worker_id / segment_index semantics; native segmented jobs instead use
// ONE preallocated partial file (temp_dir\<filename>.part or path.part)
// whose length must equal total size, with native_segments rows that must
// satisfy segment_layout exactly. Copying Python rows could mark byte
// ranges "done" that the native partial file does not contain at those
// offsets, and Python's current_byte may sit outside native's
// [start,end+1] invariant. Even equal lengths cannot prove that the first
// bytes_downloaded bytes form a contiguous prefix. Imported work starts
// with no native checkpoint and uses its own work files.
//
// Header sanitization mirrors capture_parity: only allowlisted headers are
// replayed (safe_headers); Cookie is extracted into the plan's dedicated
// `cookies` field and re-attached by capture_parity::replay_headers exactly
// like native captures (main.cpp normalize_capture); Authorization and
// Proxy-Authorization are dropped as secrets and never emitted anywhere;
// every other non-allowlisted header is dropped with a warning.
//
// Safety invariants enforced here:
//  * Append-only: applying a plan never overwrites an existing native job
//    (same identity key or same path) or an existing native queue row.
//    Settings are preferences and are replaced (set_setting semantics).
//  * Idempotency key: "capture:<capture_id>" when a capture_id exists,
//    else "id:<python id>". Re-applying the same plan is all-skipped.
//  * Dry run: apply_* with dry_run=true computes the same counts a real
//    apply would produce and mutates nothing.
//  * Secrets: site-login blobs/passwords/tokens and Authorization values
//    are never copied into any output string (values are not even included
//    in warning messages); each dropped secret field yields a warning.
//  * Unknown Python config keys and unknown download columns are preserved
//    verbatim (serialized JSON) in side maps, never silently dropped, and
//    yield unknown_key_preserved warnings.
//  * Every clamped / coerced / dropped / unmappable item yields a
//    structured MigrationWarning (kind + python field + message).

#include "capture_parity.h"
#include "category_parity.h"
#include "http_parity.h"
#include "json.h"

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdlib>
#include <map>
#include <optional>
#include <set>
#include <string>
#include <utility>
#include <vector>

namespace python_migration {

// ------------------------------------------------------------------ //
// Warnings                                                            //
// ------------------------------------------------------------------ //

enum class WarningKind {
    none,
    malformed_input,        // unparseable / wrong root shape (plan rejected)
    clamped,                // numeric value clamped to the native range
    type_coerced,           // wrong JSON type repaired to a usable default/shape
    dropped_secret,         // credential material removed, never emitted
    dropped_field,          // value has no native column / was dropped
    unknown_key_preserved,  // unknown Python key kept in the side map
    status_mapped,          // active/pending status mapped to paused etc.
    validator_missing,      // done>0 but no usable validator -> done reset
    partial_unverified,     // Python bytes have no native checkpoint
    segments_reset,         // Python segments not copied (see header docs)
    no_native_equivalent,   // known Python setting with no native reader yet
    unsupported_value,      // enum/version outside the supported set
    category_issue,         // forwarded from category_parity conversion
    row_rejected,           // download row missing identity/url/path/etc.
    duplicate_skipped,      // identity key or path already exists
};

inline const char* warning_kind_name(WarningKind kind) {
    switch (kind) {
        case WarningKind::none: return "none";
        case WarningKind::malformed_input: return "malformed_input";
        case WarningKind::clamped: return "clamped";
        case WarningKind::type_coerced: return "type_coerced";
        case WarningKind::dropped_secret: return "dropped_secret";
        case WarningKind::dropped_field: return "dropped_field";
        case WarningKind::unknown_key_preserved: return "unknown_key_preserved";
        case WarningKind::status_mapped: return "status_mapped";
        case WarningKind::validator_missing: return "validator_missing";
        case WarningKind::partial_unverified: return "partial_unverified";
        case WarningKind::segments_reset: return "segments_reset";
        case WarningKind::no_native_equivalent: return "no_native_equivalent";
        case WarningKind::unsupported_value: return "unsupported_value";
        case WarningKind::category_issue: return "category_issue";
        case WarningKind::row_rejected: return "row_rejected";
        case WarningKind::duplicate_skipped: return "duplicate_skipped";
    }
    return "none";
}

struct MigrationWarning {
    WarningKind kind = WarningKind::none;
    std::string field;    // Python key / column (never a secret value)
    std::string message;  // human-readable; contains no credential material
};

inline bool has_warning(const std::vector<MigrationWarning>& warnings,
                        WarningKind kind) {
    for (const MigrationWarning& w : warnings)
        if (w.kind == kind) return true;
    return false;
}
inline std::size_t count_warnings(const std::vector<MigrationWarning>& warnings,
                                  WarningKind kind) {
    std::size_t n = 0;
    for (const MigrationWarning& w : warnings)
        if (w.kind == kind) ++n;
    return n;
}

// ------------------------------------------------------------------ //
// Small helpers                                                       //
// ------------------------------------------------------------------ //

namespace detail {

inline std::string trim(const std::string& s) { return capture_parity::trim(s); }
inline std::string lower(const std::string& s) { return capture_parity::lower(s); }

inline void warn(std::vector<MigrationWarning>& warnings, WarningKind kind,
                 const std::string& field, const std::string& message) {
    warnings.push_back({kind, field, message});
}

// Bounded JSON serialization of a parsed Json value (for side maps and for
// re-feeding values to category_parity). Numbers keep their source text.
inline std::string serialize_json(const Json& value, int depth = 0) {
    if (depth > 16) return "null";
    switch (value.type) {
        case Json::Type::null: return "null";
        case Json::Type::boolean: return value.text.empty() ? "false" : value.text;
        case Json::Type::number: return value.text.empty() ? "0" : value.text;
        case Json::Type::string: return json_quote(value.text);
        case Json::Type::array: {
            std::string out = "[";
            bool first = true;
            for (const Json& item : value.items) {
                if (!first) out += ',';
                first = false;
                out += serialize_json(item, depth + 1);
            }
            return out + "]";
        }
        case Json::Type::object: {
            std::string out = "{";
            bool first = true;
            for (const auto& field : value.fields) {
                if (!first) out += ',';
                first = false;
                out += json_quote(field.first) + ':' +
                       serialize_json(field.second, depth + 1);
            }
            return out + "}";
        }
    }
    return "null";
}

inline std::string format_number(double value) {
    if (!std::isfinite(value)) return "0";
    if (value == std::floor(value) && std::fabs(value) <= 9007199254740991.0)
        return std::to_string(static_cast<std::int64_t>(value));
    char buffer[64];
    std::snprintf(buffer, sizeof(buffer), "%.10g", value);
    return buffer;
}

// Strict numeric parse of a Json scalar (number, or numeric string).
inline bool json_double(const Json* value, double& out) {
    if (!value) return false;
    if (value->type != Json::Type::number && value->type != Json::Type::string)
        return false;
    std::string text = trim(value->text);
    if (text.empty()) return false;
    char* end = nullptr;
    double v = std::strtod(text.c_str(), &end);
    if (end == text.c_str() || *end != '\0' || !std::isfinite(v)) return false;
    out = v;
    return true;
}

inline std::optional<bool> json_bool(const Json* value) {
    if (!value) return std::nullopt;
    if (value->type == Json::Type::boolean) return value->text == "true";
    if (value->type == Json::Type::number) {
        double v = 0;
        return json_double(value, v) ? std::optional<bool>(v != 0.0) : std::nullopt;
    }
    if (value->type == Json::Type::string) {
        std::string t = lower(trim(value->text));
        if (t == "1" || t == "true" || t == "yes" || t == "on") return true;
        if (t == "0" || t == "false" || t == "no" || t == "off" || t.empty())
            return false;
    }
    return std::nullopt;
}

// Remove CR/LF/TAB from a single-line setting value (with a warning when
// anything was removed); paths/UAs/proxy values must never inject headers.
inline std::string clean_single_line(const std::string& raw, const char* field,
                                     std::vector<MigrationWarning>& warnings) {
    std::string out;
    bool changed = false;
    for (char ch : raw) {
        if (ch == '\r' || ch == '\n' || ch == '\t' || ch == '\0') {
            changed = true;
            out.push_back(' ');
        } else {
            out.push_back(ch);
        }
    }
    out = trim(out);
    if (changed)
        warn(warnings, WarningKind::type_coerced, field,
             std::string(field) + ": line-break characters replaced with spaces");
    return out;
}

// Python config keys handled explicitly (DEFAULTS in app/config_store.py +
// app/main.py _config_defaults) plus migration-only proxy aliases. Anything
// else is preserved into the side map.
inline bool python_config_key_known(const std::string& key) {
    static const char* known[] = {
        "schema_version", "download_dir", "threads", "max_concurrent", "port",
        "global_speed", "temp_dir", "show_completion_notification",
        "show_file_info", "progress_view", "show_queue_panel",
        "clipboard_monitor", "launch_on_startup", "force_key", "prevent_key",
        "allowed_extensions", "blocked_sites", "blocked_urls", "host_threads",
        "remember_category", "server_file_date", "ignore_last_modified",
        "manual_user_agent", "proxy_url", "proxy_bypass", "site_logins",
        "sounds", "queues", "categories", "sort_column", "sort_ascending",
        "show_categories", "theme", "column_order", "column_visible",
        "column_widths", "pinned_name_width", "pinned_desc_width",
        "toolbar_scale", "toolbar_buttons", "toolbar_order", "show_details",
        "window_geometry", "selected_queue", "speed_limiter_on",
        "show_drop_target", "double_click_action", "update_feed",
        "update_channel", "auto_check_updates", "last_update_check",
        "skipped_version",
        // Migration-only aliases (not Python DEFAULTS keys): assembled into
        // proxy_url only when proxy_url itself is absent/empty.
        "proxy_host", "proxy_port", "proxy_scheme",
    };
    for (const char* k : known)
        if (key == k) return true;
    return false;
}

inline bool secret_field_name(const std::string& key) {
    static const char* names[] = {"blob", "password", "pass", "pwd", "token",
                                  "secret", "credential", "credentials",
                                  "auth", "authorization", "api_key", "apikey",
                                  "cookie", "cookies", "private_key"};
    std::string k = lower(trim(key));
    for (const char* n : names)
        if (k == n) return true;
    return false;
}

// Native column indexes match the Python 7-column model directly
// (main.cpp python_column_keys): name/size/status/eta/rate/date/desc.
// The hidden Python "id" data column has no native equivalent.
inline std::optional<int> python_column_to_native(const std::string& name) {
    if (name == "name") return 0;
    if (name == "size") return 1;
    if (name == "status") return 2;
    if (name == "eta") return 3;
    if (name == "rate") return 4;
    if (name == "date") return 5;
    if (name == "desc") return 6;
    return std::nullopt;
}
inline bool python_sort_key_valid(const std::string& key) {
    static const char* keys[] = {"added", "name", "size", "status", "eta",
                                 "rate", "date", "desc", "queue", "path",
                                 "referer", "parent"};
    for (const char* k : keys)
        if (key == k) return true;
    return false;
}

} // namespace detail

// ------------------------------------------------------------------ //
// Config conversion                                                   //
// ------------------------------------------------------------------ //

struct QueuePlanRow {
    std::string name;
    int max_active = 1;    // native_queues.max_active (insert clamps 1..16)
    bool running = false;  // migration NEVER auto-starts a queue
};

struct ConfigPlan {
    bool ok = false;
    // native_settings key -> value (all strings, native formats).
    std::map<std::string, std::string> settings;
    // Queue rows derived from Python config["queues"] {name: limit}. The
    // richer Python queues TABLE is out of scope for this header (next wave
    // may feed it through the same QueuePlanRow shape).
    std::vector<QueuePlanRow> queues;
    // Unknown Python keys, key -> serialized JSON text. Never dropped.
    std::map<std::string, std::string> preserved_unknown;
    std::vector<MigrationWarning> warnings;
};

namespace detail {

struct ConfigCtx {
    const Json& root;
    ConfigPlan& plan;
    ConfigCtx(const Json& r, ConfigPlan& p) : root(r), plan(p) {}
    void warn(WarningKind kind, const std::string& field,
              const std::string& message) const {
        python_migration::detail::warn(plan.warnings, kind, field, message);
    }
    const Json* get(const char* key) const { return root.get(key); }
    bool present(const char* key) const { return root.get(key) != nullptr; }

    // String setting: absent -> default; string -> cleaned; other scalar ->
    // its text with a coercion warning; object/array -> default + warning.
    std::string str_field(const char* key, const std::string& fallback) const {
        const Json* v = get(key);
        if (!v) return fallback;
        if (v->type == Json::Type::string)
            return clean_single_line(v->text, key, plan.warnings);
        if (v->type == Json::Type::number || v->type == Json::Type::boolean) {
            warn(WarningKind::type_coerced, key,
                 std::string(key) + ": non-string value coerced to text");
            return clean_single_line(v->text, key, plan.warnings);
        }
        warn(WarningKind::type_coerced, key,
             std::string(key) + ": non-scalar value replaced with default");
        return fallback;
    }

    bool bool_field(const char* key, bool fallback) const {
        const Json* v = get(key);
        if (!v) return fallback;
        std::optional<bool> b = json_bool(v);
        if (!b) {
            warn(WarningKind::type_coerced, key,
                 std::string(key) + ": unusable boolean replaced with default");
            return fallback;
        }
        return *b;
    }

    // Integer setting clamped to [lo,hi]; python_validate "<key> outside
    // native range" clamps warn. `clamp_note` explains a native-only clamp.
    long long int_field(const char* key, long long fallback, long long lo,
                        long long hi, const char* clamp_note = nullptr) const {
        const Json* v = get(key);
        if (!v) return fallback;
        double d = 0;
        if (!json_double(v, d)) {
            warn(WarningKind::type_coerced, key,
                 std::string(key) + ": non-numeric value replaced with default");
            return fallback;
        }
        long long value = static_cast<long long>(d);
        if (value < lo || value > hi) {
            long long clamped = std::max(lo, std::min(hi, value));
            warn(WarningKind::clamped, key,
                 std::string(key) + " clamped from " + std::to_string(value) +
                     (clamp_note ? clamp_note : std::string(" to native range")));
            return clamped;
        }
        return value;
    }

    double num_field(const char* key, double fallback) const {
        const Json* v = get(key);
        if (!v) return fallback;
        double d = 0;
        if (!json_double(v, d)) {
            warn(WarningKind::type_coerced, key,
                 std::string(key) + ": non-numeric value replaced with default");
            return fallback;
        }
        return d;
    }

    void put_bool(const char* native_key, const char* python_key,
                  bool fallback) const {
        plan.settings[native_key] =
            bool_field(python_key, fallback) ? "1" : "0";
    }
};

inline std::vector<std::string> string_list_field(
        const ConfigCtx& ctx, const char* key) {
    std::vector<std::string> out;
    const Json* v = ctx.get(key);
    if (!v) return out;
    if (v->type != Json::Type::array) {
        ctx.warn(WarningKind::type_coerced, key,
                 std::string(key) + ": expected a list; treated as empty");
        return out;
    }
    for (const Json& item : v->items) {
        if (item.type != Json::Type::string) {
            ctx.warn(WarningKind::dropped_field, key,
                     std::string(key) + ": non-string entry dropped");
            continue;
        }
        std::string text = trim(item.text);
        if (!text.empty()) out.push_back(text);
    }
    return out;
}

inline std::string string_array_json(const std::vector<std::string>& items) {
    std::string out = "[";
    bool first = true;
    for (const std::string& item : items) {
        if (!first) out += ',';
        first = false;
        out += json_quote(item);
    }
    return out + "]";
}

} // namespace detail

inline ConfigPlan convert_python_config(const Json& root) {
    ConfigPlan plan;
    if (root.type != Json::Type::object) {
        detail::warn(plan.warnings, WarningKind::malformed_input, "",
                     "Python config root is not a JSON object; rejected");
        return plan;
    }
    detail::ConfigCtx ctx(root, plan);
    plan.ok = true;
    auto& settings = plan.settings;

    // schema_version: preserved (not a native setting); !=1 is unsupported
    // but known keys are still migrated.
    if (const Json* v = root.get("schema_version")) {
        plan.preserved_unknown["schema_version"] =
            detail::serialize_json(*v);
        double d = 0;
        if (detail::json_double(v, d) && d != 1.0)
            ctx.warn(WarningKind::unsupported_value, "schema_version",
                     "schema_version is not 1; migrating known keys anyway");
    }

    // Unknown keys first (order does not matter; map is sorted).
    for (const auto& field : root.fields) {
        if (detail::python_config_key_known(field.first)) continue;
        plan.preserved_unknown[field.first] =
            detail::serialize_json(field.second);
        ctx.warn(WarningKind::unknown_key_preserved, field.first,
                 "unknown Python key '" + field.first + "' preserved");
    }

    // --- Directories / identity strings ------------------------------- //
    settings["download_dir"] = ctx.str_field("download_dir", "");
    settings["temp_dir"] = ctx.str_field("temp_dir", "");
    settings["manual_user_agent"] = ctx.str_field("manual_user_agent", "");

    // --- Concurrency --------------------------------------------------- //
    // threads: Python 1..32; native per-job threads also clamp 1..32.
    settings["threads"] =
        std::to_string(ctx.int_field("threads", 8, 1, 32));
    // max_concurrent: Python validate allows 1..16 but native load clamps
    // 1..8 -- the difference is a warning, never silent.
    const long long max_concurrent =
        ctx.int_field("max_concurrent", 3, 1, 8,
                      " to native range 1..8 (Python allows 1..16)");
    settings["max_concurrent"] = std::to_string(max_concurrent);
    settings["port"] = std::to_string(ctx.int_field("port", 20260, 1, 65535));
    if (ctx.present("port"))
        ctx.warn(WarningKind::no_native_equivalent, "port",
                 "port has no native reader yet; stored for the future host");

    // --- Speed ---------------------------------------------------------- //
    double speed = ctx.num_field("global_speed", 0.0);
    if (speed < 0) {
        ctx.warn(WarningKind::clamped, "global_speed",
                 "global_speed clamped from negative to 0");
        speed = 0;
    }
    settings["global_speed"] = detail::format_number(speed);
    ctx.put_bool("speed_limiter_on", "speed_limiter_on", false);

    // --- Booleans (native "0" is the only off spelling that reads back) - //
    // NOTE the plural native key for the singular Python key.
    ctx.put_bool("show_completion_notifications",
                 "show_completion_notification", true);
    ctx.put_bool("show_file_info", "show_file_info", true);
    ctx.put_bool("show_queue_panel", "show_queue_panel", false);
    ctx.put_bool("remember_category", "remember_category", true);
    ctx.put_bool("server_file_date", "server_file_date", false);
    ctx.put_bool("ignore_last_modified", "ignore_last_modified", false);
    ctx.put_bool("clipboard_monitor", "clipboard_monitor", true);
    ctx.put_bool("launch_on_startup", "launch_on_startup", false);
    ctx.put_bool("sort_ascending", "sort_ascending", true);
    ctx.put_bool("show_categories", "show_categories", true);
    ctx.put_bool("show_details", "show_details", false);
    ctx.put_bool("show_drop_target", "show_drop_target", false);
    ctx.put_bool("auto_check_updates", "auto_check_updates", false);
    for (const char* key : {"show_file_info", "show_queue_panel",
                            "remember_category", "server_file_date",
                            "ignore_last_modified", "clipboard_monitor",
                            "launch_on_startup", "show_categories",
                            "show_details", "show_drop_target"})
        if (ctx.present(key))
            ctx.warn(WarningKind::no_native_equivalent, key,
                     std::string(key) +
                         " has no native reader yet; stored for parity");

    // --- Enums ---------------------------------------------------------- //
    {
        std::string theme = ctx.str_field("theme", "dark");
        if (theme != "dark" && theme != "light") {
            if (ctx.present("theme"))
                ctx.warn(WarningKind::unsupported_value, "theme",
                         "theme '" + theme + "' unsupported; using dark");
            theme = "dark";
        }
        settings["theme"] = theme;
    }
    {
        std::string view = ctx.str_field("progress_view", "normal");
        if (view != "normal" && view != "minimized" && view != "none") {
            if (ctx.present("progress_view"))
                ctx.warn(WarningKind::unsupported_value, "progress_view",
                         "progress_view '" + view +
                             "' unsupported; using normal");
            view = "normal";
        }
        settings["progress_view"] = view;
        ctx.warn(WarningKind::no_native_equivalent, "progress_view",
                 "progress_view has no native reader yet; stored for parity");
    }
    {
        std::string action =
            ctx.str_field("double_click_action", "properties");
        if (action != "properties" && action != "file" && action != "folder") {
            ctx.warn(WarningKind::unsupported_value, "double_click_action",
                     "double_click_action '" + action +
                         "' unsupported; using properties");
            action = "properties";
        }
        settings["double_click_action"] = action;
        ctx.warn(WarningKind::no_native_equivalent, "double_click_action",
                 "double_click_action has no native reader yet "
                 "(native double-click always opens); stored for parity");
    }

    // --- Free-form strings ---------------------------------------------- //
    settings["force_key"] = ctx.str_field("force_key", "ctrl");
    settings["prevent_key"] = ctx.str_field("prevent_key", "alt");
    settings["allowed_extensions"] =
        ctx.str_field("allowed_extensions", "");
    settings["blocked_sites"] = ctx.str_field("blocked_sites", "");
    settings["blocked_urls"] = ctx.str_field("blocked_urls", "");
    settings["update_feed"] = ctx.str_field("update_feed", "");
    settings["update_channel"] = ctx.str_field("update_channel", "beta");
    settings["skipped_version"] = ctx.str_field("skipped_version", "");
    settings["selected_queue"] = ctx.str_field("selected_queue", "Default");
    for (const char* key : {"force_key", "prevent_key", "allowed_extensions",
                            "blocked_sites", "blocked_urls", "update_feed",
                            "update_channel", "skipped_version",
                            "selected_queue"})
        if (ctx.present(key))
            ctx.warn(WarningKind::no_native_equivalent, key,
                     std::string(key) +
                         " has no native reader yet; stored for parity");
    {
        double last = ctx.num_field("last_update_check", 0.0);
        if (last < 0) {
            ctx.warn(WarningKind::clamped, "last_update_check",
                     "last_update_check clamped from negative to 0");
            last = 0;
        }
        settings["last_update_check"] = detail::format_number(last);
    }

    // --- Proxy: proxy_url (+ proxy_bypass); host/port assembly fallback - //
    {
        std::string proxy_url = ctx.str_field("proxy_url", "");
        std::string host = ctx.str_field("proxy_host", "");
        if (!proxy_url.empty() && !host.empty())
            ctx.warn(WarningKind::dropped_field, "proxy_host",
                     "proxy_host ignored because proxy_url is set");
        if (proxy_url.empty() && !host.empty()) {
            std::string scheme = ctx.str_field("proxy_scheme", "http");
            if (scheme != "http" && scheme != "https") {
                ctx.warn(WarningKind::unsupported_value, "proxy_scheme",
                         "proxy_scheme unsupported; using http");
                scheme = "http";
            }
            proxy_url = scheme + "://" + host;
            double p = 0;
            if (ctx.present("proxy_port") &&
                detail::json_double(ctx.get("proxy_port"), p)) {
                long long port = static_cast<long long>(p);
                if (port < 1 || port > 65535) {
                    ctx.warn(WarningKind::clamped, "proxy_port",
                             "proxy_port clamped to native range");
                    port = std::max(1LL, std::min(65535LL, port));
                }
                proxy_url += ":" + std::to_string(port);
            } else if (ctx.present("proxy_port")) {
                ctx.warn(WarningKind::type_coerced, "proxy_port",
                         "proxy_port non-numeric; omitted");
            }
        }
        // Strip any userinfo ("user:pass@") -- credentials are never copied.
        if (!proxy_url.empty()) {
            std::size_t scheme_end = proxy_url.find("://");
            std::size_t authority_begin =
                scheme_end == std::string::npos ? 0 : scheme_end + 3;
            std::size_t authority_end =
                proxy_url.find_first_of("/?#", authority_begin);
            std::string authority = proxy_url.substr(
                authority_begin,
                authority_end == std::string::npos
                    ? std::string::npos
                    : authority_end - authority_begin);
            std::size_t at = authority.rfind('@');
            if (at != std::string::npos) {
                proxy_url = proxy_url.substr(0, authority_begin) +
                            authority.substr(at + 1) +
                            (authority_end == std::string::npos
                                 ? ""
                                 : proxy_url.substr(authority_end));
                ctx.warn(WarningKind::dropped_secret, "proxy_url",
                         "proxy_url userinfo removed (credentials are "
                         "never migrated)");
            }
        }
        settings["proxy_url"] = proxy_url;
        std::string bypass;
        if (const Json* v = ctx.get("proxy_bypass")) {
            if (v->type == Json::Type::string) {
                bypass = detail::clean_single_line(v->text, "proxy_bypass",
                                                   plan.warnings);
            } else if (v->type == Json::Type::array) {
                for (const Json& item : v->items) {
                    if (item.type != Json::Type::string) continue;
                    if (!bypass.empty()) bypass += ';';
                    bypass += detail::trim(item.text);
                }
            } else {
                ctx.warn(WarningKind::type_coerced, "proxy_bypass",
                         "proxy_bypass has unexpected shape; using empty");
            }
        }
        settings["proxy_bypass"] = bypass;
    }

    // --- host_threads: JSON object string, values clamped 1..32 --------- //
    {
        std::string out = "{";
        bool first = true;
        if (const Json* v = ctx.get("host_threads")) {
            if (v->type != Json::Type::object) {
                ctx.warn(WarningKind::type_coerced, "host_threads",
                         "host_threads is not an object; treated as empty");
            } else {
                for (const auto& field : v->fields) {
                    std::string host = detail::trim(field.first);
                    if (host.empty()) continue;
                    double d = 0;
                    if (!detail::json_double(&field.second, d)) {
                        ctx.warn(WarningKind::dropped_field, "host_threads",
                                 "host_threads entry for '" + host +
                                     "' dropped (non-numeric)");
                        continue;
                    }
                    long long count = static_cast<long long>(d);
                    if (count <= 0) {
                        ctx.warn(WarningKind::dropped_field, "host_threads",
                                 "host_threads entry for '" + host +
                                     "' dropped (non-positive)");
                        continue;
                    }
                    if (count > 32) {
                        ctx.warn(WarningKind::clamped, "host_threads",
                                 "host_threads entry for '" + host +
                                     "' clamped to 32");
                        count = 32;
                    }
                    if (!first) out += ',';
                    first = false;
                    out += json_quote(host) + ':' + std::to_string(count);
                }
            }
        }
        settings["host_threads"] = out + "}";
    }

    // --- sounds: JSON object string of string paths --------------------- //
    {
        std::string out = "{";
        bool first = true;
        if (const Json* v = ctx.get("sounds")) {
            if (v->type != Json::Type::object) {
                ctx.warn(WarningKind::type_coerced, "sounds",
                         "sounds is not an object; treated as empty");
            } else {
                for (const auto& field : v->fields) {
                    if (field.second.type != Json::Type::string) {
                        ctx.warn(WarningKind::dropped_field, "sounds",
                                 "sounds entry '" + field.first +
                                     "' dropped (non-string)");
                        continue;
                    }
                    if (!first) out += ',';
                    first = false;
                    out += json_quote(field.first) + ':' +
                           json_quote(detail::trim(field.second.text));
                }
            }
        }
        settings["sounds"] = out + "}";
        ctx.warn(WarningKind::no_native_equivalent, "sounds",
                 "sounds has no native reader yet; stored for parity");
    }

    // --- site_logins: {url,user} ONLY; secrets counted and dropped ----- //
    {
        std::string out = "[";
        bool first = true;
        if (const Json* v = ctx.get("site_logins")) {
            if (v->type != Json::Type::array) {
                ctx.warn(WarningKind::type_coerced, "site_logins",
                         "site_logins is not a list; treated as empty");
            } else {
                std::size_t index = 0;
                for (const Json& entry : v->items) {
                    std::string where =
                        "site_logins[" + std::to_string(index++) + "]";
                    if (entry.type != Json::Type::object) {
                        ctx.warn(WarningKind::dropped_field, "site_logins",
                                 where + ": non-object entry dropped");
                        continue;
                    }
                    for (const auto& field : entry.fields) {
                        std::string fname = detail::lower(field.first);
                        if (fname == "url" || fname == "user") continue;
                        if (detail::secret_field_name(fname)) {
                            ctx.warn(WarningKind::dropped_secret, where,
                                     where + ": credential field '" +
                                         field.first +
                                         "' dropped (never migrated)");
                        } else {
                            ctx.warn(WarningKind::dropped_field, where,
                                     where + ": field '" + field.first +
                                         "' dropped (only url/user kept)");
                        }
                    }
                    std::string url = entry.string("url");
                    std::string user = entry.string("user");
                    if (detail::trim(url).empty()) {
                        ctx.warn(WarningKind::dropped_field, "site_logins",
                                 where + ": entry without a URL dropped");
                        continue;
                    }
                    if (!first) out += ',';
                    first = false;
                    out += "{\"url\":" + json_quote(detail::trim(url)) +
                           ",\"user\":" + json_quote(detail::trim(user)) + "}";
                }
            }
        }
        settings["site_logins"] = out + "]";
        ctx.warn(WarningKind::no_native_equivalent, "site_logins",
                 "site_logins has no native reader yet (DPAPI blobs are not "
                 "migrated); url/user stored for parity");
    }

    // --- categories: Python dict -> native array (category_parity) ----- //
    {
        std::string source;
        if (const Json* v = ctx.get("categories"))
            source = detail::serialize_json(*v);
        category_parity::CategoryConversion converted =
            category_parity::convert_python_categories(source);
        for (const ui_parity::OptionIssue& issue : converted.issues)
            ctx.warn(WarningKind::category_issue, "categories",
                     issue.message);
        if (converted.ok) {
            settings["categories"] = converted.json;
        } else {
            // Fall back to the Python-default expansion; never store a
            // broken value that would suppress native default routing.
            category_parity::CategoryConversion fallback =
                category_parity::convert_python_categories("{}");
            settings["categories"] = fallback.json;
            ctx.warn(WarningKind::category_issue, "categories",
                     "categories conversion failed; Python defaults used");
        }
    }

    // --- Queues: config dict -> queue rows (append-only, never running) - //
    {
        std::map<std::string, long long> limits;
        if (const Json* v = ctx.get("queues")) {
            if (v->type != Json::Type::object) {
                ctx.warn(WarningKind::type_coerced, "queues",
                         "queues is not an object; treated as empty");
            } else {
                for (const auto& field : v->fields) {
                    std::string name = detail::trim(field.first);
                    if (name.empty()) continue;
                    double d = 0;
                    if (!detail::json_double(&field.second, d)) {
                        ctx.warn(WarningKind::type_coerced, "queues",
                                 "queue '" + name +
                                     "' limit non-numeric; using 1");
                        limits[name] = 1;
                        continue;
                    }
                    long long limit = static_cast<long long>(d);
                    if (limit < 1 || limit > 16) {
                        ctx.warn(WarningKind::clamped, "queues",
                                 "queue '" + name + "' limit clamped to 1..16");
                        limit = std::max(1LL, std::min(16LL, limit));
                    }
                    limits[name] = limit;
                }
            }
        }
        if (!limits.count("Default"))
            limits["Default"] = max_concurrent;
        // Default first, then alphabetical (map order for the rest).
        plan.queues.push_back({"Default",
                               static_cast<int>(limits["Default"]), false});
        for (const auto& entry : limits)
            if (entry.first != "Default")
                plan.queues.push_back({entry.first,
                                       static_cast<int>(entry.second), false});
    }

    // --- Sort ------------------------------------------------------------ //
    {
        // The native preview now stores Python sort-key names directly.
        std::string key = "added";
        if (ctx.present("sort_column")) {
            const Json* v = ctx.get("sort_column");
            if (v && v->type == Json::Type::string) {
                std::string lowered = detail::lower(v->text);
                if (detail::python_sort_key_valid(lowered)) {
                    key = lowered;
                } else {
                    ctx.warn(WarningKind::no_native_equivalent, "sort_column",
                             "sort_column '" + v->text +
                                 "' is not a known sort key; using added");
                }
            } else if (v && v->type == Json::Type::number) {
                ctx.warn(WarningKind::clamped, "sort_column",
                         "numeric sort_column has no key meaning; using added");
            } else {
                ctx.warn(WarningKind::type_coerced, "sort_column",
                         "sort_column is not a string; using added");
            }
        }
        settings["sort_column"] = key;
    }

    // --- Columns --------------------------------------------------------- //
    {
        // Emit the Python 7-column layout in its native name-keyed shape;
        // the main window reads it directly (column_layout_version).
        static const char* canonical[7] = {"name", "size", "status", "eta",
                                           "rate", "date", "desc"};
        std::vector<std::string> order;
        std::set<std::string> seen;
        bool order_present = ctx.present("column_order");
        std::vector<std::string> names =
            detail::string_list_field(ctx, "column_order");
        for (const std::string& name : names) {
            std::string lowered = detail::lower(name);
            if (!detail::python_column_to_native(lowered)) {
                ctx.warn(WarningKind::dropped_field, "column_order",
                         "column_order entry '" + name +
                             "' has no native column; dropped");
                continue;
            }
            if (seen.insert(lowered).second) order.push_back(lowered);
        }
        for (const char* key : canonical)
            if (seen.insert(key).second) order.push_back(key);
        settings["column_order"] = detail::string_array_json(order);
        settings["column_layout_version"] = "python7_v1";
        if (!order_present)
            ctx.warn(WarningKind::no_native_equivalent, "column_order",
                     "default column order emitted");

        if (ctx.present("column_visible")) {
            std::vector<std::string> visible =
                detail::string_list_field(ctx, "column_visible");
            std::set<std::string> visible_set;
            for (const std::string& name : visible) {
                std::string lowered = detail::lower(name);
                if (!detail::python_column_to_native(lowered)) {
                    ctx.warn(WarningKind::dropped_field, "column_visible",
                             "column_visible entry '" + name +
                                 "' has no native column; dropped");
                    continue;
                }
                visible_set.insert(lowered);
            }
            std::vector<std::string> visible_ordered;
            for (const std::string& name : order)
                if (visible_set.count(name)) visible_ordered.push_back(name);
            settings["column_visible"] =
                detail::string_array_json(visible_ordered);
        }

        std::map<std::string, long long> width_by_name;
        if (const Json* v = ctx.get("column_widths")) {
            if (v->type != Json::Type::object) {
                ctx.warn(WarningKind::type_coerced, "column_widths",
                         "column_widths is not an object; treated as empty");
            } else {
                for (const auto& field : v->fields) {
                    std::string lowered = detail::lower(field.first);
                    if (!detail::python_column_to_native(lowered)) {
                        ctx.warn(WarningKind::dropped_field, "column_widths",
                                 "column_widths entry '" + field.first +
                                     "' has no native column; dropped");
                        continue;
                    }
                    double d = 0;
                    if (!detail::json_double(&field.second, d) || d <= 0) {
                        ctx.warn(WarningKind::dropped_field, "column_widths",
                                 "column_widths entry '" + field.first +
                                     "' dropped (non-positive/non-numeric)");
                        continue;
                    }
                    width_by_name[lowered] = static_cast<long long>(d);
                }
            }
        }
        const long long pinned_name =
            ctx.int_field("pinned_name_width", 210, 80, 1200);
        settings["pinned_name_width"] = std::to_string(pinned_name);
        if (!width_by_name.count("name")) width_by_name["name"] = pinned_name;
        const long long pinned_desc =
            ctx.int_field("pinned_desc_width", 180, 80, 1200);
        settings["pinned_desc_width"] = std::to_string(pinned_desc);
        if (!width_by_name.count("desc")) width_by_name["desc"] = pinned_desc;
        if (!width_by_name.empty()) {
            std::string out = "{";
            bool first = true;
            for (const char* key : canonical) {
                auto it = width_by_name.find(key);
                if (it == width_by_name.end()) continue;
                if (!first) out += ',';
                first = false;
                out += json_quote(it->first) + ':' + std::to_string(it->second);
            }
            settings["column_widths"] = out + "}";
        }
    }

    // --- Toolbar --------------------------------------------------------- //
    settings["toolbar_buttons"] = detail::string_array_json(
        detail::string_list_field(ctx, "toolbar_buttons"));
    settings["toolbar_order"] = detail::string_array_json(
        detail::string_list_field(ctx, "toolbar_order"));
    {
        double scale = ctx.num_field("toolbar_scale", 1.0);
        if (scale < 0.5 || scale > 2.0) {
            ctx.warn(WarningKind::clamped, "toolbar_scale",
                     "toolbar_scale clamped to 0.5..2.0");
            scale = std::max(0.5, std::min(2.0, scale));
        }
        settings["toolbar_scale"] = detail::format_number(scale);
    }
    ctx.warn(WarningKind::no_native_equivalent, "toolbar_buttons",
             "toolbar layout has no native reader yet; stored for parity");

    // --- Window geometry: passthrough + derived native window_rect ------- //
    {
        std::string geometry = ctx.str_field("window_geometry", "");
        settings["window_geometry"] = geometry;
        if (!geometry.empty()) {
            // Tk "WxH+X+Y" (offsets may be negative / signed with '-').
            long long w = 0, h = 0, x = 0, y = 0;
            bool parsed = false;
            const char* p = geometry.c_str();
            char* end = nullptr;
            long long wv = std::strtoll(p, &end, 10);
            if (end != p && end && *end == 'x') {
                long long hv = std::strtoll(end + 1, &end, 10);
                if (end && (*end == '+' || *end == '-')) {
                    long long xv = std::strtoll(end, &end, 10);
                    if (end && (*end == '+' || *end == '-')) {
                        long long yv = std::strtoll(end, &end, 10);
                        if (end && *end == '\0') {
                            w = wv; h = hv; x = xv; y = yv; parsed = true;
                        }
                    }
                }
            }
            if (parsed && w >= 850 && h >= 450) {
                settings["window_rect"] = std::to_string(x) + "," +
                                         std::to_string(y) + "," +
                                         std::to_string(w) + "," +
                                         std::to_string(h) + ",0";
            } else {
                ctx.warn(WarningKind::dropped_field, "window_geometry",
                         "window_geometry '" + geometry +
                             "' cannot become a native window_rect "
                             "(needs WxH+X+Y with W>=850,H>=450); "
                             "raw value kept in window_geometry");
            }
        }
    }

    // info: threads has no global native reader (per-job threads column is
    // what exists); surface once so the report is honest.
    ctx.warn(WarningKind::no_native_equivalent, "threads",
             "threads has no global native reader yet (per-job threads "
             "column exists); stored for parity");

    return plan;
}

inline ConfigPlan convert_python_config_text(const std::string& text) {
    Json root;
    if (!JsonParser(text).parse(root)) {
        ConfigPlan plan;
        detail::warn(plan.warnings, WarningKind::malformed_input, "",
                     "Python config is not valid JSON; rejected");
        return plan;
    }
    return convert_python_config(root);
}

// ------------------------------------------------------------------ //
// Downloads conversion                                                //
// ------------------------------------------------------------------ //

// One Python downloads row as text columns (SQLite NULL = key absent).
// Column names are exactly core/state.py's schema/JOB_COLUMNS (see header).
using PythonDownloadRow = std::map<std::string, std::string>;

// Field mapping table (python column -> native target / transform). Kept as
// data so main.cpp and tests can enumerate exactly what happens to every
// Python column; `native` is "" for carried-for-report / dropped columns.
struct DownloadFieldMapping {
    const char* python;
    const char* native;
    const char* transform;
};

inline const std::vector<DownloadFieldMapping>& download_field_mappings() {
    static const std::vector<DownloadFieldMapping> mappings = {
        {"id", "", "identity only (id:<id>); native id is AUTOINCREMENT"},
        {"url", "url", "used when effective_url is empty"},
        {"effective_url", "url", "preferred download URL"},
        {"source_url", "", "referer candidate; carried in plan only"},
        {"filename", "filename", "basename, unsafe chars -> '_'"},
        {"dest_dir", "path", "dest_dir + filename when final_path empty"},
        {"temp_path", "", "dropped (native derives its partial path)"},
        {"chunk_dir", "", "dropped (Python per-segment chunks; see segments)"},
        {"final_path", "path", "preferred full output path"},
        {"description", "", "carried in plan only; no native column"},
        {"category", "", "carried in plan only; native routes by filename/url"},
        {"queue_name", "queue", "empty -> Default"},
        {"queue_id", "", "dropped (native queues are by name)"},
        {"queue_position", "queue_position", ">=0 passthrough, else NULL"},
        {"scheduled_start", "", "dropped; no native column"},
        {"scheduled_end", "", "dropped; no native column"},
        {"last_attempt_at", "", "dropped; no native column"},
        {"status", "status", "downloading/probing/queued -> paused (never auto-resume)"},
        {"total_size", "size", "<=0 -> 0 (unknown)"},
        {"supports_ranges", "", "dropped (native probes ranges)"},
        {"etag", "validator", "strong quoted ETag preferred (http_parity)"},
        {"last_modified", "validator", "valid HTTP date when no strong ETag"},
        {"headers_json", "headers", "allowlist only; Cookie -> dedicated field"},
        {"max_connections", "threads", "<=0 -> 8, clamped 1..32"},
        {"bytes_downloaded", "done", "only with size>0, done<=size, valid validator"},
        {"error_message", "", "carried in plan only; no native column"},
        {"error_code", "", "carried in plan only; no native column"},
        {"capture_id", "capture_id", "idempotency key capture:<id>, clipped 128"},
        {"created_at", "", "batch insertion order only"},
        {"updated_at", "", "dropped; no native column"},
        {"last_checked", "", "dropped (sync queues not migrated here)"},
        {"next_check", "", "dropped (sync queues not migrated here)"},
        {"retry_count", "retry_count", ">=0 passthrough, else 0"},
        {"next_retry_at", "next_retry_at", ">=0 passthrough, else 0"},
    };
    return mappings;
}

inline bool python_download_column_known(const std::string& column) {
    for (const DownloadFieldMapping& m : download_field_mappings())
        if (column == m.python) return true;
    return false;
}

enum class SegmentPlanKind {
    reset_single_partial,  // always: no native segment rows are planned
};

struct DownloadInsertPlan {
    std::string source_id;      // Python downloads.id
    std::string capture_id;     // Python capture_id ("" when none)
    std::string identity_key;   // capture:<id> or id:<source_id>
    std::string url;            // effective_url || url (validated http/https)
    std::string source_url;     // carried for report/referer (no column)
    std::string filename;       // sanitized basename
    std::string path;           // final_path || dest_dir\filename
    std::string status;         // native status (never downloading/probing)
    std::int64_t size = 0;      // total_size, 0 = unknown
    std::int64_t done = 0;      // bytes_downloaded subject to resume rules
    std::string validator;      // strong ETag or HTTP date, else ""
    std::string headers;        // CRLF lines (capture_parity replay format)
    std::string cookies;        // dedicated Cookie value ("" when none)
    std::string queue = "Default";
    bool has_queue_position = false;
    std::int64_t queue_position = 0;
    int threads = 8;            // max_connections clamped 1..32
    int retry_count = 0;
    double next_retry_at = 0;
    double created_at = 0;      // insertion-order key (no native column)
    // Carried-for-report only (no native columns exist for these):
    std::string category;
    std::string description;
    std::string error_message;
    std::string error_code;
    SegmentPlanKind segment_plan = SegmentPlanKind::reset_single_partial;
    std::map<std::string, std::string> preserved_unknown;
    std::vector<std::string> dropped_fields;
};

struct PlannedDownload {
    bool rejected = false;
    bool duplicate = false;  // identity key or path already claimed
    DownloadInsertPlan plan; // valid when !rejected
    std::string reject_reason;
};

struct DownloadsPlan {
    bool ok = true;
    std::vector<PlannedDownload> rows;  // created_at order (stable by id)
    std::vector<MigrationWarning> warnings;
    std::size_t rejected_count = 0;
    std::size_t duplicate_count = 0;
    std::size_t insert_count = 0;
};

inline std::string download_identity_key(const std::string& capture_id,
                                         const std::string& source_id) {
    if (!capture_id.empty()) return "capture:" + capture_id;
    return "id:" + source_id;
}

namespace detail {

inline bool row_has(const PythonDownloadRow& row, const char* key) {
    auto it = row.find(key);
    return it != row.end() && !trim(it->second).empty();
}
inline std::string row_get(const PythonDownloadRow& row, const char* key) {
    auto it = row.find(key);
    return it == row.end() ? std::string() : it->second;
}
inline bool row_double(const PythonDownloadRow& row, const char* key,
                       double& out) {
    auto it = row.find(key);
    if (it == row.end()) return false;
    std::string text = trim(it->second);
    if (text.empty()) return false;
    char* end = nullptr;
    double v = std::strtod(text.c_str(), &end);
    if (end == text.c_str() || *end != '\0' || !std::isfinite(v)) return false;
    out = v;
    return true;
}
inline std::int64_t row_int(const PythonDownloadRow& row, const char* key,
                            bool& ok) {
    double v = 0;
    ok = row_double(row, key, v);
    return ok ? static_cast<std::int64_t>(v) : 0;
}

inline std::string row_basename(const std::string& raw) {
    std::string s = trim(raw);
    std::size_t cut = s.find_last_of("\\/");
    if (cut != std::string::npos) s = s.substr(cut + 1);
    return capture_parity::filename(s);
}

} // namespace detail

inline PlannedDownload plan_download_row(
        const PythonDownloadRow& row,
        std::vector<MigrationWarning>& warnings) {
    PlannedDownload result;
    DownloadInsertPlan& plan = result.plan;
    auto reject = [&](const std::string& field, const std::string& message) {
        result.rejected = true;
        result.reject_reason = message;
        detail::warn(warnings, WarningKind::row_rejected, field, message);
    };
    auto dropped = [&](const char* field) {
        plan.dropped_fields.push_back(field);
        detail::warn(warnings, WarningKind::dropped_field, field,
                     std::string("download field '") + field +
                         "' has no native column; dropped");
    };

    plan.source_id = detail::trim(detail::row_get(row, "id"));
    plan.capture_id = detail::trim(detail::row_get(row, "capture_id"));
    if (plan.capture_id.size() > 128) {
        detail::warn(warnings, WarningKind::clamped, "capture_id",
                     "capture_id clipped to 128 characters");
        plan.capture_id.resize(128);
    }

    for (const auto& field : row) {
        if (python_download_column_known(field.first)) continue;
        plan.preserved_unknown[field.first] = field.second;
        detail::warn(warnings, WarningKind::unknown_key_preserved,
                     field.first,
                     "unknown download column '" + field.first +
                         "' preserved");
    }

    // URL (effective preferred), validated like native captures.
    std::string url = detail::trim(detail::row_get(row, "effective_url"));
    if (url.empty()) url = detail::trim(detail::row_get(row, "url"));
    plan.source_url = detail::trim(detail::row_get(row, "source_url"));
    {
        capture_parity::Url parsed_url;
        if (url.empty() || !capture_parity::parse_url(url, parsed_url)) {
            reject("url", "download has no valid http/https URL; rejected");
            return result;
        }
    }
    plan.url = url;

    // Filename (basename + capture_parity sanitization).
    plan.filename = detail::row_basename(detail::row_get(row, "filename"));
    if (plan.filename.empty()) {
        reject("filename", "download has no usable filename; rejected");
        return result;
    }

    // Output path.
    std::string final_path = detail::trim(detail::row_get(row, "final_path"));
    std::string dest_dir = detail::trim(detail::row_get(row, "dest_dir"));
    if (!final_path.empty()) {
        plan.path = final_path;
    } else if (!dest_dir.empty()) {
        plan.path = dest_dir;
        if (plan.path.back() != '\\' && plan.path.back() != '/')
            plan.path += '\\';
        plan.path += plan.filename;
    } else {
        reject("dest_dir",
               "download has neither final_path nor dest_dir; rejected");
        return result;
    }

    if (plan.source_id.empty() && plan.capture_id.empty()) {
        reject("id", "download has neither id nor capture_id; rejected");
        return result;
    }
    plan.identity_key =
        download_identity_key(plan.capture_id, plan.source_id);

    // Status: never auto-resume. Active/pending -> paused.
    {
        std::string status = detail::lower(
            detail::trim(detail::row_get(row, "status")));
        if (status == "completed") {
            plan.status = "completed";
        } else if (status == "error") {
            plan.status = "error";
        } else if (status == "canceled" || status == "cancelled") {
            plan.status = "canceled";
        } else if (status == "paused") {
            plan.status = "paused";
        } else if (status == "downloading" || status == "probing" ||
                   status == "queued") {
            plan.status = "paused";
            detail::warn(warnings, WarningKind::status_mapped, "status",
                         "status '" + status +
                             "' mapped to 'paused' (migration never "
                             "auto-resumes downloads)");
        } else if (status.empty()) {
            plan.status = "paused";
            detail::warn(warnings, WarningKind::status_mapped, "status",
                         "missing status mapped to 'paused'");
        } else {
            plan.status = "paused";
            detail::warn(warnings, WarningKind::unsupported_value, "status",
                         "unknown status '" + status +
                             "' mapped to 'paused'");
        }
    }

    // Size / validator / done under native resume rules.
    bool size_ok = false;
    std::int64_t total = detail::row_int(row, "total_size", size_ok);
    if (total < 0) {
        detail::warn(warnings, WarningKind::clamped, "total_size",
                     "total_size clamped from negative to 0 (unknown)");
        total = 0;
    }
    plan.size = total;
    {
        std::string etag = detail::trim(detail::row_get(row, "etag"));
        std::string modified =
            detail::trim(detail::row_get(row, "last_modified"));
        plan.validator =
            http_parity::select_validator<char>(etag, modified).value;
        if ((!etag.empty() || !modified.empty()) && plan.validator.empty())
            detail::warn(warnings, WarningKind::validator_missing,
                         "etag/last_modified",
                         "no strong ETag or valid HTTP date; validator "
                         "empty (partial bytes cannot be trusted)");
    }
    {
        bool done_ok = false;
        std::int64_t done = detail::row_int(row, "bytes_downloaded", done_ok);
        if (done < 0) {
            detail::warn(warnings, WarningKind::clamped, "bytes_downloaded",
                         "bytes_downloaded clamped from negative to 0");
            done = 0;
        }
        if (done > 0) {
            if (plan.size <= 0) {
                detail::warn(warnings, WarningKind::dropped_field,
                             "bytes_downloaded",
                             "bytes_downloaded dropped: total size unknown");
                done = 0;
            } else if (done > plan.size) {
                detail::warn(warnings, WarningKind::dropped_field,
                             "bytes_downloaded",
                             "bytes_downloaded dropped: exceeds total size");
                done = 0;
            } else if (plan.validator.empty()) {
                detail::warn(warnings, WarningKind::validator_missing,
                             "bytes_downloaded",
                             "bytes_downloaded reset to 0: native resume "
                             "requires a validator");
                done = 0;
            }
        }
        if (done > 0 && plan.status == "completed" && done == plan.size) {
            plan.done = done; // history only, never a resume offset
        } else if (done > 0) {
            detail::warn(warnings, WarningKind::partial_unverified,
                         "bytes_downloaded",
                         "Python partial preserved separately; native transfer "
                         "will start at zero");
        }
    }
    if (plan.size > 0)
        detail::warn(warnings, WarningKind::segments_reset, "segments",
                     "Python segment rows are not copied; native segments "
                     "start reset (see header docs)");

    // Threads from max_connections.
    {
        bool ok = false;
        std::int64_t threads = detail::row_int(row, "max_connections", ok);
        if (!ok || threads <= 0) {
            plan.threads = 8;
            if (ok && threads == 0)
                detail::warn(warnings, WarningKind::clamped,
                             "max_connections",
                             "max_connections 0 replaced with default 8");
        } else if (threads > 32) {
            plan.threads = 32;
            detail::warn(warnings, WarningKind::clamped, "max_connections",
                         "max_connections clamped to 32");
        } else {
            plan.threads = static_cast<int>(threads);
        }
    }

    // Queue membership (completed rows are detached, like both engines).
    plan.queue = detail::trim(detail::row_get(row, "queue_name"));
    if (plan.queue.empty()) plan.queue = "Default";
    if (plan.status == "completed") {
        plan.queue = "Default"; // native detached rows use the column default
        plan.has_queue_position = false;
    } else {
        bool ok = false;
        std::int64_t pos = detail::row_int(row, "queue_position", ok);
        if (ok && pos >= 0) {
            plan.has_queue_position = true;
            plan.queue_position = pos;
        }
    }

    // Retry state.
    {
        bool ok = false;
        std::int64_t retries = detail::row_int(row, "retry_count", ok);
        if (ok && retries < 0) {
            detail::warn(warnings, WarningKind::clamped, "retry_count",
                         "retry_count clamped from negative to 0");
            retries = 0;
        }
        plan.retry_count = ok ? static_cast<int>(retries) : 0;
        double next = 0;
        if (detail::row_double(row, "next_retry_at", next)) {
            if (next < 0) {
                detail::warn(warnings, WarningKind::clamped, "next_retry_at",
                             "next_retry_at clamped from negative to 0");
                next = 0;
            }
            plan.next_retry_at = next;
        }
    }

    double created = 0;
    if (detail::row_double(row, "created_at", created))
        plan.created_at = created;

    // Carried-for-report fields (no native columns) + dropped columns.
    plan.category = detail::trim(detail::row_get(row, "category"));
    plan.description = detail::row_get(row, "description");
    plan.error_message = detail::row_get(row, "error_message");
    plan.error_code = detail::trim(detail::row_get(row, "error_code"));
    if (!plan.description.empty()) dropped("description");
    if (!plan.category.empty() && plan.category != "General")
        dropped("category");
    if (!plan.error_message.empty()) dropped("error_message");
    if (!plan.error_code.empty()) dropped("error_code");
    for (const char* field : {"temp_path", "chunk_dir", "queue_id",
                              "scheduled_start", "scheduled_end",
                              "last_attempt_at", "supports_ranges",
                              "updated_at", "last_checked", "next_check"}) {
        if (!detail::row_has(row, field)) continue;
        std::string value = detail::trim(detail::row_get(row, field));
        if (value == "0" || value == "0.0") continue; // carries no information
        dropped(field);
    }

    // Headers: allowlist replay + dedicated cookies; secrets never emitted.
    {
        std::string raw = detail::row_get(row, "headers_json");
        if (!detail::trim(raw).empty()) {
            Json headers;
            if (!JsonParser(raw).parse(headers) ||
                headers.type != Json::Type::object) {
                detail::warn(warnings, WarningKind::dropped_field,
                             "headers_json",
                             "headers_json is not a JSON object; dropped");
            } else {
                for (const auto& field : headers.fields) {
                    std::string name = detail::lower(detail::trim(field.first));
                    bool scalar = field.second.type == Json::Type::string ||
                                  field.second.type == Json::Type::number ||
                                  field.second.type == Json::Type::boolean ||
                                  field.second.type == Json::Type::array;
                    std::string value =
                        scalar ? field.second.text : std::string();
                    if (field.second.type == Json::Type::array) {
                        value.clear();
                        for (const Json& item : field.second.items) {
                            if (item.type != Json::Type::string) continue;
                            if (!value.empty()) value += ", ";
                            value += item.text;
                        }
                    }
                    if (name == "cookie") {
                        if (value.size() <= 8192 &&
                            value.find_first_of("\r\n") == std::string::npos &&
                            value.find('\0') == std::string::npos) {
                            plan.cookies = value;
                        } else {
                            detail::warn(warnings,
                                         WarningKind::dropped_secret, "cookie",
                                         "Cookie header unusable (too large "
                                         "or control characters); dropped");
                        }
                        continue;
                    }
                    if (name == "authorization" ||
                        name == "proxy-authorization") {
                        detail::warn(warnings, WarningKind::dropped_secret,
                                     name,
                                     "Authorization header dropped "
                                     "(credentials are never migrated)");
                        continue;
                    }
                    if (!capture_parity::safe_header(name)) {
                        detail::warn(warnings, WarningKind::dropped_field,
                                     "headers_json",
                                     "header '" + field.first +
                                         "' not allowlisted; dropped");
                        continue;
                    }
                }
                std::map<std::string, std::string> safe =
                    capture_parity::safe_headers(&headers);
                std::string referer;
                {
                    capture_parity::Url parsed_source;
                    if (capture_parity::parse_url(plan.source_url,
                                                  parsed_source))
                        referer = plan.source_url;
                }
                plan.headers = capture_parity::replay_headers(
                    safe, referer, plan.cookies);
            }
        }
    }

    return result;
}

// Batch planner: orders rows by (created_at, source_id) so native
// AUTOINCREMENT ids preserve Python creation order, and marks rows whose
// identity key or output path is already claimed (existing native state or
// an earlier row in this batch) as duplicates. Duplicates are NEVER
// planned as inserts -- the applier refuses to overwrite native rows.
inline DownloadsPlan plan_download_rows(
        std::vector<PythonDownloadRow> rows,
        const std::set<std::string>& existing_identity_keys = {},
        const std::set<std::string>& existing_paths = {}) {
    DownloadsPlan batch;
    std::sort(rows.begin(), rows.end(),
              [](const PythonDownloadRow& a, const PythonDownloadRow& b) {
                  double ca = 0, cb = 0;
                  detail::row_double(a, "created_at", ca);
                  detail::row_double(b, "created_at", cb);
                  if (ca != cb) return ca < cb;
                  return detail::row_get(a, "id") < detail::row_get(b, "id");
              });
    std::set<std::string> seen_keys = existing_identity_keys;
    std::set<std::string> seen_paths = existing_paths;
    for (const PythonDownloadRow& row : rows) {
        PlannedDownload planned = plan_download_row(row, batch.warnings);
        if (planned.rejected) {
            ++batch.rejected_count;
            batch.rows.push_back(std::move(planned));
            continue;
        }
        const DownloadInsertPlan& plan = planned.plan;
        if (seen_keys.count(plan.identity_key) ||
            seen_paths.count(plan.path)) {
            planned.duplicate = true;
            ++batch.duplicate_count;
            detail::warn(batch.warnings, WarningKind::duplicate_skipped,
                         "identity",
                         "duplicate download skipped (" +
                             plan.identity_key +
                             "); native rows are never overwritten");
        } else {
            seen_keys.insert(plan.identity_key);
            seen_paths.insert(plan.path);
            ++batch.insert_count;
        }
        batch.rows.push_back(std::move(planned));
    }
    return batch;
}

// ------------------------------------------------------------------ //
// Safety / policy layer: append-only sink, dry run, report            //
// ------------------------------------------------------------------ //

struct MigrationReport {
    bool ok = true;
    bool dry_run = false;
    std::size_t settings_written = 0;
    std::size_t settings_unchanged = 0;
    std::size_t queues_inserted = 0;
    std::size_t queues_skipped_existing = 0;
    std::size_t downloads_inserted = 0;
    std::size_t downloads_skipped_duplicate = 0;
    std::size_t downloads_rejected = 0;
    std::size_t unknowns_preserved = 0;
    std::vector<MigrationWarning> warnings;  // plan warnings, forwarded
};

// In-memory stand-in for native_settings / native_queues / native_jobs
// identity state. main.cpp's Store methods (setting/set_setting, queue
// insert-or-ignore, add/add_capture keyed by identity+path) are the real
// equivalents; this model exists so apply semantics are testable purely.
struct NativeSinkModel {
    std::map<std::string, std::string> settings;
    std::set<std::string> queue_names;
    std::set<std::string> identity_keys;
    std::set<std::string> paths;

    bool operator==(const NativeSinkModel& other) const {
        return settings == other.settings && queue_names == other.queue_names &&
               identity_keys == other.identity_keys && paths == other.paths;
    }
};

// Apply a config plan. Settings replace (set_setting semantics); queue rows
// are insert-or-ignore (existing native queues keep their running state).
inline MigrationReport apply_config_plan(NativeSinkModel& sink,
                                         const ConfigPlan& plan, bool dry_run) {
    MigrationReport report;
    report.ok = plan.ok;
    report.dry_run = dry_run;
    report.warnings = plan.warnings;
    report.unknowns_preserved = plan.preserved_unknown.size();
    for (const auto& entry : plan.settings) {
        auto existing = sink.settings.find(entry.first);
        if (existing != sink.settings.end() && existing->second == entry.second) {
            ++report.settings_unchanged;
            continue;
        }
        ++report.settings_written;
        if (!dry_run) sink.settings[entry.first] = entry.second;
    }
    for (const QueuePlanRow& queue : plan.queues) {
        if (sink.queue_names.count(queue.name)) {
            ++report.queues_skipped_existing;
            continue;
        }
        ++report.queues_inserted;
        if (!dry_run) sink.queue_names.insert(queue.name);
    }
    return report;
}

// Apply a downloads plan. Defense in depth: identity keys and paths are
// re-checked against the sink here, so even a stale plan cannot overwrite.
inline MigrationReport apply_downloads_plan(NativeSinkModel& sink,
                                            const DownloadsPlan& batch,
                                            bool dry_run) {
    MigrationReport report;
    report.ok = batch.ok;
    report.dry_run = dry_run;
    report.warnings = batch.warnings;
    std::set<std::string> keys = sink.identity_keys;
    std::set<std::string> paths = sink.paths;
    for (const PlannedDownload& row : batch.rows) {
        if (row.rejected) {
            ++report.downloads_rejected;
            continue;
        }
        const DownloadInsertPlan& inserted = row.plan;
        if (row.duplicate || keys.count(inserted.identity_key) ||
            paths.count(inserted.path)) {
            ++report.downloads_skipped_duplicate;
            continue;
        }
        keys.insert(inserted.identity_key);
        paths.insert(inserted.path);
        ++report.downloads_inserted;
        if (!dry_run) {
            sink.identity_keys.insert(inserted.identity_key);
            sink.paths.insert(inserted.path);
        }
    }
    return report;
}

// Full migration (config + downloads) against one sink. In dry-run mode the
// sink is returned untouched and the counts describe what WOULD happen.
inline MigrationReport apply_migration_plan(NativeSinkModel& sink,
                                            const ConfigPlan& config,
                                            const DownloadsPlan& downloads,
                                            bool dry_run) {
    MigrationReport report = apply_config_plan(sink, config, dry_run);
    MigrationReport jobs = apply_downloads_plan(sink, downloads, dry_run);
    report.ok = report.ok && jobs.ok;
    report.downloads_inserted = jobs.downloads_inserted;
    report.downloads_skipped_duplicate = jobs.downloads_skipped_duplicate;
    report.downloads_rejected = jobs.downloads_rejected;
    report.warnings.insert(report.warnings.end(), jobs.warnings.begin(),
                           jobs.warnings.end());
    return report;
}

} // namespace python_migration
